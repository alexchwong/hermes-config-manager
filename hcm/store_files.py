"""File Browser operations for use inside the protected store service."""
from contextlib import contextmanager, ExitStack
import ctypes
import errno
import os
import stat
import struct
import tempfile
import time
import unicodedata
import zipfile

from hcm.publication import atomic_rename, descriptor, mount_identity, safe_name, signature


MAX_UPLOAD = 256 * 1024**2
MAX_ARCHIVE = MAX_UPLOAD + 16 * 1024**2
MAX_PREVIEW = 512 * 1024
MAX_LISTING = 5000
DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
MAX_MOVED_ENTRIES = 100_000
UPLOAD_PREFIX = "hcm-upload-"


class FileRequestError(ValueError):
    """Public File Browser guidance. Never include paths, credentials or exception text."""


class MoveDeadline(FileRequestError):
    """The work budget expired before any rename of this item."""


class FileConflict(FileRequestError):
    """A destination is already occupied."""


class UploadReviewRequired(FileRequestError):
    """The reviewed upload may proceed only after a new decision."""


class FileCommitUncertain(OSError):
    """A directory change occurred before durability could be confirmed."""


def directory_identity(fd):
    # Read birth time on the open descriptor, including for renamed directories.
    # Linux UAPI struct statx is 256 bytes, with stx_mask at 0 and stx_btime at 80.
    info = os.fstat(fd)
    data = ctypes.create_string_buffer(256)
    AT_EMPTY_PATH, STATX_BTIME = 0x1000, 0x800
    if ctypes.CDLL(None).statx(fd, b"", AT_EMPTY_PATH, STATX_BTIME, data):
        raise FileRequestError("The folder identity is unavailable. Verify that the store uses supported Linux storage.")
    if not struct.unpack_from("=I", data)[0] & STATX_BTIME:
        raise FileRequestError("This store cannot identify folder creation times. Check storage in Agents before writing.")
    seconds, nanos = struct.unpack_from("=qI", data, 80)
    # Preserve the exact local GNU stat %w representation in existing boundary.json.
    stamp = time.strftime(f"%Y-%m-%d %H:%M:%S.{nanos:09d} %z\n", time.localtime(seconds))
    return [info.st_dev, info.st_ino, stamp]


def sync_parents(*directories):
    try:
        for directory in set(directories):
            os.fsync(directory)
    except OSError as error:
        raise FileCommitUncertain("The directory changed, but the write could not be confirmed on storage.") from error


def components(relative):
    if not isinstance(relative, str) or len(relative) > 4096:
        raise FileRequestError("Invalid store path. Navigate from the store root and choose a shorter relative path without parent references.")
    parts = relative.split("/") if relative else []
    if len(parts) > 32 or not all(safe_name(part) for part in parts):
        raise FileRequestError("Invalid store path. Navigate from the store root and choose a shorter relative path without parent references.")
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
            raise ValueError("Invalid private staging directory. Stop uploads and review protected storage recovery in Agents. Preserve the staging files.")

    @contextmanager
    def directory(self, parts):
        with ExitStack() as stack:
            directory = self.root
            for part in parts:
                directory = stack.enter_context(descriptor(part, DIRECTORY, directory))
                if mount_identity(directory) != self.mount:
                    raise FileRequestError("The store path crosses a mount. Choose a folder directly inside this store.")
            yield directory

    def list(self, relative="", *, reference=None):
        with self.directory(components(relative)) as directory, os.scandir(directory) as entries:
            result = []
            folder = directory_identity(directory) if reference else None
            for index, entry in enumerate(entries):
                if index >= MAX_LISTING:
                    raise FileRequestError(f"This directory exceeds the browsing limit. Reorganise it through this store’s Hermes into folders of at most {MAX_LISTING:,} entries and refresh. If Hermes cannot open it, preserve a backup and review recovery in Agents.")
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
                        else:
                            continue
                        if reference:
                            path = f"{relative}/{entry.name}" if relative else entry.name
                            result[-1]["sourceRef"] = reference("source", path, signature(info))
                except FileNotFoundError:
                    continue
            result.sort(key=lambda entry: (not entry["directory"], entry["name"].casefold(), entry["name"]))
            if reference:
                return (result, reference("folder", relative, folder),
                        reference("source", relative, signature(os.fstat(directory))))
            return result

    @contextmanager
    def download(self, relative):
        parts = components(relative)
        if not parts:
            raise FileRequestError("Choose a file.")
        with ExitStack() as stack:
            try:
                directory = stack.enter_context(self.directory(parts[:-1]))
                handle = stack.enter_context(descriptor(parts[-1], os.O_PATH | os.O_NOFOLLOW, directory))
            except FileNotFoundError as error:
                raise FileRequestError("The file moved or was removed. Refresh and select it again.") from error
            before = os.fstat(handle)
            if mount_identity(handle) != self.mount or not regular_file(before):
                raise FileRequestError("Only ordinary unlinked store files may be opened. Select a regular file stored directly in this folder, not a link.")
            with open(f"/proc/self/fd/{handle}", "rb") as source:
                if signature(before) != signature(os.fstat(source.fileno())):
                    raise FileRequestError("The file changed. Try again.")
                yield source, before.st_size

    def selected_tree(self, item, reference, deadline, budget):
        """Yield pinned entries in postorder. Descriptors live only until the next yield."""
        def visit(parent, name, path):
            budget[0] -= 1
            if budget[0] < 0 or time.monotonic() >= deadline:
                raise FileRequestError("The selection exceeds the work limit. Select smaller folders.")
            with descriptor(name, os.O_PATH | os.O_NOFOLLOW, parent) as handle:
                info = os.fstat(handle)
                expected = signature(info)
                if mount_identity(handle) != self.mount or not (regular_file(info) or stat.S_ISDIR(info.st_mode)):
                    raise FileRequestError("Select ordinary files and folders without links, mounts or special entries.")
                if path == item["path"] and reference("source", path, expected) != item["sourceRef"]:
                    raise FileRequestError("The selection changed. Refresh and select it again.")
                if stat.S_ISDIR(info.st_mode):
                    with descriptor(f"/proc/self/fd/{handle}", os.O_RDONLY | os.O_DIRECTORY) as child:
                        # Finish enumeration before any caller can remove children.
                        names = []
                        with os.scandir(child) as entries:
                            for entry in entries:
                                if len(names) >= MAX_LISTING:
                                    raise FileRequestError("A folder exceeds the browsing limit. Choose a smaller folder.")
                                components(path + "/" + entry.name)
                                names.append(entry.name)
                        for child_name in names:
                            yield from visit(child, child_name, path + "/" + child_name)
                    if signature(os.fstat(handle)) != expected:
                        raise FileRequestError("A folder changed. Refresh and select it again.")
                yield path, handle, info

        parts = components(item["path"])
        if not parts:
            raise FileRequestError("Select entries inside the store, not its root.")
        with self.directory(parts[:-1]) as parent:
            yield from visit(parent, parts[-1], item["path"])

    @contextmanager
    def archive(self, items, reference):
        deadline = time.monotonic() + 20
        budget = [MAX_MOVED_ENTRIES]
        remaining = MAX_UPLOAD
        overhead = 22  # End record, plus local and central headers per entry.
        with tempfile.TemporaryFile(dir=f"/proc/self/fd/{self.staging}") as output:
            with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
                for item in items:
                    for path, handle, info in self.selected_tree(item, reference, deadline, budget):
                        overhead += 80 + 2 * len(path.encode())
                        if overhead > MAX_ARCHIVE - MAX_UPLOAD - 1024**2:
                            raise FileRequestError("ZIP directory information is too large. Select fewer entries.")
                        if stat.S_ISDIR(info.st_mode):
                            archive.mkdir(path)
                            continue
                        remaining -= info.st_size
                        if remaining < 0:
                            raise FileRequestError("Select fewer files or folders totalling at most 256 MiB.")
                        with open(f"/proc/self/fd/{handle}", "rb") as source, archive.open(path, "w") as target:
                            left = info.st_size
                            while left:
                                block = source.read(min(left, 65536))
                                if not block or time.monotonic() >= deadline:
                                    raise FileRequestError("The download changed or timed out. Refresh and select a smaller group.")
                                target.write(block)
                                left -= len(block)
                            if signature(os.fstat(source.fileno())) != signature(info):
                                raise FileRequestError("A file changed. Refresh and select it again.")
            size = output.tell()
            if size > MAX_ARCHIVE:
                raise FileRequestError("The ZIP is too large. Select fewer entries.")
            output.seek(0)
            yield output, size

    def delete(self, item, reference, reserved, deadline, verify_write):
        # The caller holds the mutation lock and keeps the store writer paused.
        parts = components(item["path"])
        if not parts or (len(parts) == 1 and parts[0].casefold() in reserved):
            raise FileRequestError("Select files inside the store or profile, not its protected root.")
        plan = [(path, signature(info)) for path, _, info in
                self.selected_tree(item, reference, deadline, [MAX_MOVED_ENTRIES])]
        verify_write()
        changed = False
        try:
            for path, expected in plan:
                parts = components(path)
                with self.directory(parts[:-1]) as parent:
                    with descriptor(parts[-1], os.O_PATH | os.O_NOFOLLOW, parent) as handle:
                        info = os.fstat(handle)
                        folder = stat.S_ISDIR(info.st_mode)
                        # Removing children changes directory timestamps, size and link count.
                        actual = signature(info)
                        if mount_identity(handle) != self.mount or (actual[:3] != expected[:3] if folder else actual != expected):
                            raise FileRequestError("The selection changed. Refresh and select it again.")
                    if time.monotonic() >= deadline:
                        raise FileRequestError("Deletion timed out. Refresh and select a smaller group.")
                    (os.rmdir if folder else os.unlink)(parts[-1], dir_fd=parent)
                    changed = True
                    sync_parents(parent)
        except (OSError, ValueError) as error:
            if changed:
                raise FileCommitUncertain("Some entries may already be deleted. Refresh and check the folder before continuing.") from error
            raise

    def preview(self, relative):
        if not isinstance(relative, str) or not relative.lower().endswith((".md", ".markdown", ".txt")):
            raise FileRequestError("Preview supports compatible Markdown and plain text. Download the original to read other files.")
        with self.download(relative) as (source, size):
            if size > MAX_PREVIEW:
                raise FileRequestError(f"This file exceeds the preview limit. Download it or split it into documents of at most {MAX_PREVIEW // 1024} KiB.")
            before = signature(os.fstat(source.fileno()))
            text = source.read(MAX_PREVIEW + 1)
            if len(text) != size or before != signature(os.fstat(source.fileno())):
                raise FileRequestError("The file changed. Try again.")
            try:
                decoded = text.decode("utf-8-sig")
            except UnicodeError as error:
                raise FileRequestError("This file is not compatible UTF-8 text. Download the original instead.") from error
            for char in decoded:
                code = ord(char)
                if ((unicodedata.category(char) == "Cc" and char not in "\t\r\n")
                        or 0x202a <= code <= 0x202e or 0x2066 <= code <= 0x2069):
                    raise FileRequestError("This text contains unsupported control characters. Download the original instead.")
            return decoded

    def target_signature(self, directory, name):
        try:
            with descriptor(name, os.O_PATH | os.O_NOFOLLOW, directory) as handle:
                info = os.fstat(handle)
                if mount_identity(handle) != self.mount or not regular_file(info):
                    raise FileRequestError("Only ordinary unlinked files may be replaced. Choose a new filename instead of replacing a link or special file.")
                return signature(info)
        except FileNotFoundError:
            return None

    def review_upload(self, relative, *, library=False, reserved=()):
        parts = components(relative)
        if not parts:
            raise FileRequestError("Choose a destination file.")
        if reserved and len(parts) == 1 and parts[0].casefold() in reserved:
            raise FileRequestError("Choose a name outside the assigned or reserved profile folders.")
        with self.directory(parts[:-1]) as directory:
            self.check_capacity(directory, parts[-1], library, replacing=True)
            return relative, directory_identity(directory), self.target_signature(directory, parts[-1])

    @contextmanager
    def stage_upload(self, source, length):
        if type(length) is not int or not 0 <= length <= MAX_UPLOAD:
            raise FileRequestError(f"This file exceeds the upload limit. Choose a file of at most {MAX_UPLOAD // 1024**2} MiB or split it first.")
        with tempfile.NamedTemporaryFile(prefix=UPLOAD_PREFIX, dir=f"/proc/self/fd/{self.staging}",
                                         delete=False) as destination:
            try:
                remaining = length
                while remaining:
                    block = source.read(min(remaining, 1024 * 1024))
                    if not block:
                        raise FileRequestError("The upload ended before it was complete. Check the destination and select the original file again for a fresh upload.")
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
                    raise ValueError("The private upload area contains an unexpected entry. Stop uploads and review protected storage recovery in Agents. Preserve the staging files.")
                os.unlink(entry.name, dir_fd=self.staging)
        os.fsync(self.staging)

    def commit_upload(self, relative, staged, expected, owner, *, library=False, reserved=(), before_rename=None):
        """Commit a reviewed upload while the protected caller holds writers stopped."""
        parts = components(relative)
        if not parts:
            raise FileRequestError("Choose a destination file.")
        if self.review_upload(relative, library=library, reserved=reserved) != expected:
            raise UploadReviewRequired("The destination changed. Review the upload again.")
        staged_name = os.path.basename(staged.name)
        saved = os.stat(staged_name, dir_fd=self.staging, follow_symlinks=False)
        if not regular_file(saved) or signature(saved) != signature(os.fstat(staged.fileno())):
            raise FileRequestError("The staged file changed. Check the destination and select the original file again for a fresh upload.")
        # The in-container owner can access finished files. No inherited mode,
        # owner, special bits, capability or extended attributes are copied.
        os.fchown(staged.fileno(), *owner)
        os.fchmod(staged.fileno(), 0o600)
        os.fsync(staged.fileno())
        with self.directory(parts[:-1]) as parent:
            self.check_capacity(parent, parts[-1], library, replacing=True)
            if (relative, directory_identity(parent), self.target_signature(parent, parts[-1])) != expected:
                raise UploadReviewRequired("The destination changed. Review the upload again.")
            if before_rename:
                before_rename()
            if expected[2] is None:
                # The kernel refuses a racing replacement even if another writer
                # reaches a destination expected to be absent.
                try:
                    atomic_rename(staged_name, parts[-1], self.staging, parent, 1)
                except FileExistsError as error:
                    raise UploadReviewRequired("The destination changed. Review the upload again.") from error
            else:
                os.replace(staged_name, parts[-1], src_dir_fd=self.staging, dst_dir_fd=parent)
            sync_parents(parent, self.staging)

    def check_capacity(self, directory, name, library, *, replacing=False, deadline=None):
        count = 0
        exact = False
        with os.scandir(directory) as entries:
            for entry in entries:
                count += 1
                if deadline is not None and time.monotonic() >= deadline:
                    raise MoveDeadline("The move reached its work limit. Try moving a smaller selection.")
                if count > MAX_LISTING and not replacing:
                    raise FileRequestError("The destination folder is at its limit. Choose another folder.")
                if library and entry.name.casefold() == name.casefold() and entry.name != name:
                    raise FileConflict("The destination already has a name that differs only in case. Choose another folder.")
                exact = exact or entry.name == name
                if count > MAX_LISTING:
                    raise FileRequestError("The destination exceeds the folder limit. Reorganise it in Hermes before writing.")
        if count >= MAX_LISTING and not (replacing and exact):
            raise FileRequestError("The destination folder is at its limit. Choose another folder.")

    def inspect_move_tree(self, fd, parts, deadline, budget, library):
        if len(parts) > 31:
            raise FileRequestError("The destination would put a folder below the supported depth.")
        seen = set()
        with os.scandir(fd) as entries:
            for count, entry in enumerate(entries):
                budget[0] -= 1
                if count >= MAX_LISTING or budget[0] < 0 or time.monotonic() >= deadline:
                    raise FileRequestError("The folder exceeds the move inspection limit. Move smaller folders separately.")
                if not safe_name(entry.name):
                    raise FileRequestError("The moved folder contains an unsupported name.")
                if library:
                    name = entry.name.casefold()
                    if name in seen:
                        raise FileRequestError("The moved folder contains conflicting Library names.")
                    seen.add(name)
                path = parts + [entry.name]
                components("/".join(path))
                with descriptor(entry.name, os.O_PATH | os.O_NOFOLLOW, fd) as item:
                    info = os.fstat(item)
                    if mount_identity(item) != self.mount:
                        raise FileRequestError("The moved folder contains a mounted entry.")
                    if stat.S_ISDIR(info.st_mode):
                        with descriptor(f"/proc/self/fd/{item}", os.O_DIRECTORY | os.O_RDONLY) as child:
                            self.inspect_move_tree(child, path, deadline, budget, library)
                    elif not regular_file(info):
                        raise FileRequestError("The moved folder contains a link or special entry.")

    def move(self, relative, reviewed, destination, folder_ref, reference, library, reserved, deadline, before_rename):
        parts = components(relative)
        target = components(destination)
        if (not parts or (len(parts) == 1 and parts[0].casefold() in reserved)
                or (not target and parts[-1].casefold() in reserved)):
            raise FileRequestError("Store roots and assigned or reserved profile folders cannot be moved.")
        if target[:len(parts)] == parts:
            raise FileRequestError("A folder cannot be moved into itself.")
        components("/".join(target + parts[-1:]))
        with self.directory(parts[:-1]) as source, self.directory(target) as folder:
            if reference("folder", destination, directory_identity(folder)) != folder_ref:
                raise FileRequestError("The destination folder changed. Select it again.")
            with descriptor(parts[-1], os.O_PATH | os.O_NOFOLLOW, source) as entry:
                info = os.fstat(entry)
                if mount_identity(entry) != self.mount or reference("source", relative, signature(info)) != reviewed:
                    raise FileRequestError("The source changed. Refresh the explorer and select it again.")
                if parts[:-1] == target:
                    return False
                if stat.S_ISDIR(info.st_mode):
                    with descriptor(f"/proc/self/fd/{entry}", os.O_DIRECTORY | os.O_RDONLY) as subtree:
                        self.inspect_move_tree(subtree, target + parts[-1:], deadline, [MAX_MOVED_ENTRIES], library)
                elif not regular_file(info):
                    raise FileRequestError("Only ordinary files and folders can be moved.")
                self.check_capacity(folder, parts[-1], library, deadline=deadline)
                before_rename()
                if time.monotonic() >= deadline:
                    raise MoveDeadline("The move reached its work limit. Try moving a smaller selection.")
                try:
                    atomic_rename(parts[-1], parts[-1], source, folder, 1)
                except OSError as error:
                    if error.errno != errno.EEXIST:
                        raise
                    return False
                sync_parents(source, folder)
                return True


class CloudImports(StoreFiles):
    """One request's verified profile snapshot. Never yield a home or profile as a store directory."""

    def __init__(self, home, staging, profiles):
        super().__init__(home, staging)
        self.profiles = profiles

    @contextmanager
    def profile(self, name):
        if name not in self.profiles:
            raise FileRequestError("Refresh Cloud Imports and select an available Cloud agent.")
        with super().directory([] if name == 'default' else ['profiles', name]) as fd:
            if directory_identity(fd) != self.profiles[name]:
                raise FileRequestError("The Cloud profile changed. Refresh and select the agent again.")
            yield fd

    @contextmanager
    def directory(self, parts):
        if not parts:
            raise FileRequestError("Select a location inside one Cloud agent’s imports folder.")
        with self.profile(parts[0]) as parent, ExitStack() as stack:
            current = parent
            for part in ['imports', *parts[1:]]:
                current = stack.enter_context(descriptor(part, DIRECTORY, current))
                if mount_identity(current) != self.mount:
                    raise FileRequestError("Imports cannot cross mounts. Review Cloud storage in Agents.")
            yield current

    def list(self, relative='', *, reference=None):
        parts = components(relative)
        if not parts:
            entries = [{'name': name, 'directory': True} for name in sorted(self.profiles)]
            if not reference:
                return entries
            for entry in entries:
                name = entry['name']
                entry['sourceRef'] = reference('profile', name, self.profiles[name])
            return entries, None, None
        try:
            result = super().list(relative, reference=reference)
        except FileNotFoundError:
            if len(parts) != 1:
                raise
            with self.profile(relative):
                if not reference:
                    return []
                result = [], reference('folder', relative, None), None
        if len(parts) == 1 and reference:
            return result[0], result[1], reference('profile', relative, self.profiles[relative])
        return result

    def review_upload(self, relative, **options):
        try:
            return super().review_upload(relative, **options)
        except FileNotFoundError:
            parts = components(relative)
            if len(parts) != 2:
                raise
            with self.profile(parts[0]):
                return relative, None, None

    def commit_upload(self, relative, staged, expected, owner, **options):
        # Only the confirmed commit runs with the Cloud writer stopped.
        if expected[1] is None:
            name = components(relative)[0]
            with self.profile(name) as parent:
                os.mkdir('imports', 0o700, dir_fd=parent)
                with self.directory([name]) as folder:
                    os.fchown(folder, *owner)
                    os.fchmod(folder, 0o700)
                    os.fsync(folder)
                    os.fsync(parent)
                    expected = relative, directory_identity(folder), None
        super().commit_upload(relative, staged, expected, owner, **options)
        return expected[1]
