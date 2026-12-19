"""Publish complete, independent Library generations on Linux."""
from contextlib import contextmanager
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import time
import unicodedata


class PublicationError(RuntimeError):
    """The last published generation must remain available."""


def safe_name(name):
    return (0 < len(os.fsencode(name)) <= 255 and name not in {".", ".."}
            and unicodedata.normalize("NFC", name) == name
            and not any(char in '/\\:' or unicodedata.category(char).startswith("C") for char in name))


@contextmanager
def descriptor(name, flags, parent=None):
    fd = os.open(name, flags | os.O_CLOEXEC, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def mount_identity(fd):
    # st_dev does not distinguish a bind mount of another path on the same file system.
    for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines():
        if line.startswith("mnt_id:"):
            return int(line.partition(":")[2])
    raise PublicationError("The Library mount could not be verified. Stop transfers and restore separate, protected Library and publication directories before refreshing.")


def signature(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def atomic_rename(source, target, from_directory, to_directory, flags):
    renameat2 = ctypes.CDLL(None, use_errno=True).renameat2
    renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    renameat2.restype = ctypes.c_int
    if renameat2(from_directory, os.fsencode(source), to_directory, os.fsencode(target), flags):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def exchange(source, target, parent):
    atomic_rename(source, target, parent, parent, 2)


class Scan:
    def __init__(self, source_mount, max_entries, max_bytes, max_seconds):
        self.source_mount = source_mount
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.max_seconds = max_seconds
        self.entries_left = max_entries
        self.bytes_left = max_bytes
        self.deadline = time.monotonic() + max_seconds

    def check_time(self):
        if time.monotonic() >= self.deadline:
            raise PublicationError(f"The Library refresh exceeded its time limit ({self.max_seconds:g} seconds). "
                                   "Wait for other transfers to finish or publish a smaller Library.")

    def names(self, fd):
        names = {}
        with os.scandir(fd) as listing:
            for entry in listing:
                self.check_time()
                self.entries_left -= 1
                if self.entries_left < 0:
                    raise PublicationError(f"The Library refresh exceeded its entry limit ({self.max_entries:,}). "
                                           "Archive unused files outside the published Library before refreshing.")
                if not safe_name(entry.name):
                    continue
                key = entry.name.casefold()
                names[key] = None if key in names else entry.name
        return sorted(name for name in names.values() if name is not None)

    def tree(self, directory, destination=None, depth=0):
        if depth >= 32:
            raise PublicationError("The Library refresh exceeded its directory depth limit. Reduce nesting to fewer than 32 levels below the Library root.")
        before = signature(os.fstat(directory))
        entries = {}
        for name in self.names(directory):
            target = destination / name if destination is not None else None
            with descriptor(name, os.O_PATH | os.O_NOFOLLOW, directory) as handle:
                info = os.fstat(handle)
                if mount_identity(handle) != self.source_mount:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if target is not None:
                        target.mkdir(mode=0o755)
                    with descriptor(f"/proc/self/fd/{handle}", os.O_DIRECTORY | os.O_RDONLY) as child:
                        entries[name] = self.tree(child, target, depth + 1)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not info.st_mode & 0o111:
                    if target is not None:
                        self.copy_file(handle, info, target)
                    entries[name] = signature(info)
                if signature(os.stat(name, dir_fd=directory, follow_symlinks=False)) != signature(info):
                    raise PublicationError("The Library changed during refresh. Stop edits and synchronization, then refresh again before using the copy.")
        if before != signature(os.fstat(directory)):
            raise PublicationError("The Library changed during refresh. Stop edits and synchronization, then refresh again before using the copy.")
        if destination is not None:
            with descriptor(destination, os.O_DIRECTORY | os.O_RDONLY) as fd:
                os.fchmod(fd, 0o755)
                os.fsync(fd)
        return before, entries

    def copy_file(self, handle, info, destination):
        self.bytes_left -= info.st_size
        if self.bytes_left < 0:
            limit = f"{self.max_bytes // 1024**3} GiB" if self.max_bytes % 1024**3 == 0 else f"{self.max_bytes:,} bytes"
            raise PublicationError(f"The Library refresh exceeded its byte limit ({limit}). Move large files outside the published Library.")
        digest = hashlib.sha256()
        with open(f"/proc/self/fd/{handle}", "rb", buffering=0) as source, destination.open("x+b") as copied:
            remaining = info.st_size
            while remaining:
                self.check_time()
                block = source.read(min(remaining, 1024 * 1024))
                if not block:
                    raise PublicationError("A Library file changed during refresh. Stop edits and synchronization, then refresh again before using the copy.")
                digest.update(block)
                copied.write(block)
                remaining -= len(block)
            if source.read(1) or signature(os.fstat(source.fileno())) != signature(info):
                raise PublicationError("A Library file changed during refresh. Stop edits and synchronization, then refresh again before using the copy.")
            copied.flush()
            copied.seek(0)
            if hashlib.file_digest(copied, "sha256").digest() != digest.digest():
                raise PublicationError("The copied file did not match the Library. Stop edits and synchronization, then refresh again before using the copy.")
            os.fchmod(copied.fileno(), 0o644)
            os.fsync(copied.fileno())


def refresh(library, publication, *, previous=None, max_entries=100_000,
            max_bytes=2 * 1024**3, max_seconds=120):
    """Publish to `current` under a dedicated, copier-owned volume root.

    The deployment gives this process only a read-only Library mount and a
    writable copy mount. Local sees a read-only view of the latter. The private
    staging directory and former generation are inaccessible to its agents.
    """
    options = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with descriptor(library, options) as source, descriptor(publication, options) as target:
        source_path = Path(os.readlink(f"/proc/self/fd/{source}"))
        target_path_name = Path(os.readlink(f"/proc/self/fd/{target}"))
        if (source_path.is_relative_to(target_path_name)
                or target_path_name.is_relative_to(source_path)):
            raise PublicationError("The Library and its copy must have separate roots. Stop transfers and restore separate, protected Library and publication directories before refreshing.")
        fcntl.flock(target, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Pin the destination path so a replacement cannot retarget the final rename.
        target_path = Path(f"/proc/self/fd/{target}")
        staging = target_path / ".staging"
        staging.mkdir(mode=0o700, exist_ok=True)
        staging_info = staging.lstat()
        if (not stat.S_ISDIR(staging_info.st_mode) or staging_info.st_uid != os.geteuid()
                or stat.S_IMODE(staging_info.st_mode) != 0o700):
            raise PublicationError("The publication staging directory is not private. Stop transfers and restore separate, protected Library and publication directories before refreshing.")
        current = target_path / "current"
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            raise PublicationError("The existing publication is invalid. Stop transfers and restore separate, protected Library and publication directories before refreshing.")
        mount = mount_identity(source)
        scan = Scan(mount, max_entries, max_bytes, max_seconds)
        if current.exists() and previous is not None:
            before = scan.tree(source)
            if previous == (before, signature(current.lstat())):
                return previous
            scan.entries_left = max_entries
        for prior in staging.iterdir():
            if prior.name.startswith("generation-"):
                shutil.rmtree(prior)
        candidate = Path(tempfile.mkdtemp(prefix="generation-", dir=staging))
        published = False
        try:
            snapshot = scan.tree(source, candidate)
            scan.entries_left = max_entries
            if snapshot != scan.tree(source):
                raise PublicationError("The Library changed during refresh.")
            name = str(candidate.relative_to(target_path))
            with descriptor(staging, options) as staging_fd:
                os.fsync(staging_fd)
            if current.exists():
                exchange(name, "current", target)
            else:
                os.rename(name, "current", src_dir_fd=target, dst_dir_fd=target)
            published = True
            with descriptor(staging, options) as staging_fd:
                os.fsync(staging_fd)
            os.fsync(target)
            return snapshot, signature(current.lstat())
        finally:
            if not published:
                shutil.rmtree(candidate, ignore_errors=True)


def supervise(library="/library", publication="/copy"):
    """Run as the copier, with only the two fixed store mounts."""
    previous = None
    last_success = None
    while True:
        try:
            previous = refresh(library, publication, previous=previous)
            last_success = int(time.time())
            result = "fresh"
        except (OSError, PublicationError, ValueError):
            result = "stale" if last_success is not None else "unverified"
        # The supervisor collects only freshness, never exception strings or
        # paths supplied by the Library's writers.
        print(json.dumps({"publication": result, "lastVerified": last_success}), flush=True)
        time.sleep(5)


if __name__ == "__main__":
    supervise()
