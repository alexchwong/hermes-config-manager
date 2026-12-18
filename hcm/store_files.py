"""File Browser operations for use inside the protected store service."""
from contextlib import contextmanager, ExitStack
import os
from pathlib import PurePosixPath
import stat
import tempfile

from hcm.publication import atomic_rename, descriptor, mount_identity, safe_name, signature


MAX_UPLOAD = 256 * 1024**2
MAX_PREVIEW = 512 * 1024
MAX_LISTING = 5000
DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
UPLOAD_PREFIX = "hcm-upload-"


def components(relative):
    if not isinstance(relative, str) or len(relative) > 4096:
        raise ValueError("Invalid store path.")
    parts = relative.split("/") if relative else []
    if len(parts) > 32 or not all(safe_name(part) for part in parts):
        raise ValueError("Invalid store path.")
    return parts


def regular_file(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


class StoreFiles:
    """An open store root and a private staging directory on the same volume.

    The service decides the roots and holds the descriptors. For upload commit,
    the service must exclusively control all writers until the operation returns.
    """

    def __init__(self, root_fd, staging_fd):
        self.root = root_fd
        self.staging = staging_fd
        self.mount = mount_identity(root_fd)
        stage = os.fstat(staging_fd)
        if (mount_identity(staging_fd) != self.mount or not stat.S_ISDIR(stage.st_mode)
                or stage.st_uid != os.geteuid() or stat.S_IMODE(stage.st_mode) != 0o700):
            raise ValueError("Invalid private staging directory.")

    @contextmanager
    def directory(self, parts):
        with ExitStack() as stack:
            directory = self.root
            for part in parts:
                directory = stack.enter_context(descriptor(part, DIRECTORY, directory))
                if mount_identity(directory) != self.mount:
                    raise ValueError("The store path crosses a mount.")
            yield directory

    def list(self, relative=""):
        with self.directory(components(relative)) as directory, os.scandir(directory) as entries:
            result = []
            for index, entry in enumerate(entries):
                if index >= MAX_LISTING:
                    raise ValueError("This directory exceeds the browsing limit.")
                if not safe_name(entry.name):
                    continue
                try:
                    with descriptor(entry.name, os.O_PATH | os.O_NOFOLLOW, directory) as handle:
                        info = os.fstat(handle)
                        if mount_identity(handle) != self.mount:
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            result.append({"name": entry.name, "directory": True})
                        elif regular_file(info):
                            result.append({"name": entry.name, "directory": False, "size": info.st_size})
                except FileNotFoundError:
                    continue
            return sorted(result, key=lambda entry: (not entry["directory"], entry["name"].casefold(), entry["name"]))

    @contextmanager
    def download(self, relative):
        parts = components(relative)
        if not parts:
            raise ValueError("Choose a file.")
        with self.directory(parts[:-1]) as directory:
            with descriptor(parts[-1], os.O_PATH | os.O_NOFOLLOW, directory) as handle:
                before = os.fstat(handle)
                if mount_identity(handle) != self.mount or not regular_file(before):
                    raise ValueError("Only ordinary unlinked store files may be opened.")
                with open(f"/proc/self/fd/{handle}", "rb") as source:
                    if signature(before) != signature(os.fstat(source.fileno())):
                        raise ValueError("The file changed. Try again.")
                    yield source, before.st_size

    def preview(self, relative):
        if not isinstance(relative, str) or PurePosixPath(relative).suffix.lower() not in {".md", ".markdown"}:
            raise ValueError("Choose a Markdown file.")
        with self.download(relative) as (source, size):
            if size > MAX_PREVIEW:
                raise ValueError("This file exceeds the preview limit.")
            before = signature(os.fstat(source.fileno()))
            text = source.read(MAX_PREVIEW + 1)
            if len(text) != size or before != signature(os.fstat(source.fileno())):
                raise ValueError("The file changed. Try again.")
            return text.decode("utf-8")

    def target_signature(self, directory, name):
        try:
            with descriptor(name, os.O_PATH | os.O_NOFOLLOW, directory) as handle:
                info = os.fstat(handle)
                if mount_identity(handle) != self.mount or not regular_file(info):
                    raise ValueError("Only ordinary unlinked files may be replaced.")
                return signature(info)
        except FileNotFoundError:
            return None

    def review_upload(self, relative):
        parts = components(relative)
        if not parts:
            raise ValueError("Choose a destination file.")
        with self.directory(parts[:-1]) as directory:
            parent = os.fstat(directory)
            return relative, (parent.st_dev, parent.st_ino), self.target_signature(directory, parts[-1])

    @contextmanager
    def stage_upload(self, source, length):
        if type(length) is not int or not 0 <= length <= MAX_UPLOAD:
            raise ValueError("This file exceeds the upload limit.")
        with tempfile.NamedTemporaryFile(prefix=UPLOAD_PREFIX, dir=f"/proc/self/fd/{self.staging}",
                                         delete=False) as destination:
            try:
                remaining = length
                while remaining:
                    block = source.read(min(remaining, 1024 * 1024))
                    if not block:
                        raise ValueError("The upload ended before it was complete.")
                    destination.write(block)
                    remaining -= len(block)
                destination.flush()
                os.fsync(destination.fileno())
                yield destination
            finally:
                try:
                    os.unlink(destination.name)
                except FileNotFoundError:
                    pass

    def discard_interrupted_uploads(self):
        # The service calls this before accepting any transfers.
        with os.scandir(self.staging) as entries:
            for entry in entries:
                if not entry.name.startswith(UPLOAD_PREFIX):
                    continue
                info = entry.stat(follow_symlinks=False)
                if not regular_file(info):
                    raise ValueError("The private upload area contains an unexpected entry.")
                os.unlink(entry.name, dir_fd=self.staging)
        os.fsync(self.staging)

    def commit_upload(self, relative, staged, expected, owner):
        """Commit a reviewed upload while the protected caller holds writers stopped."""
        parts = components(relative)
        if not parts:
            raise ValueError("Choose a destination file.")
        if self.review_upload(relative) != expected:
            raise ValueError("The destination changed. Review the upload again.")
        staged_name = os.path.basename(staged.name)
        saved = os.stat(staged_name, dir_fd=self.staging, follow_symlinks=False)
        if not regular_file(saved) or signature(saved) != signature(os.fstat(staged.fileno())):
            raise ValueError("The staged file changed.")
        # The in-container owner can access finished files. No inherited mode,
        # owner, special bits, capability or extended attributes are copied.
        os.fchown(staged.fileno(), *owner)
        os.fchmod(staged.fileno(), 0o600)
        os.fsync(staged.fileno())
        with self.directory(parts[:-1]) as parent:
            info = os.fstat(parent)
            if (relative, (info.st_dev, info.st_ino), self.target_signature(parent, parts[-1])) != expected:
                raise ValueError("The destination changed. Review the upload again.")
            if expected[2] is None:
                # The kernel refuses a racing replacement even if another writer
                # reaches a destination expected to be absent.
                atomic_rename(staged_name, parts[-1], self.staging, parent, 1)
            else:
                os.replace(staged_name, parts[-1], src_dir_fd=self.staging, dst_dir_fd=parent)
            os.fsync(parent)
            os.fsync(self.staging)
