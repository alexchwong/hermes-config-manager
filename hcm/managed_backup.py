"""Create and verify private backups of quiescent, identified installation state."""
from contextlib import ExitStack, contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import time
import zipfile
import zlib

from hcm.managed_guard import durable_record, private_record
from hcm.publication import atomic_rename, descriptor, mount_identity, signature
from hcm.store_files import DIRECTORY


class BackupRejected(ValueError):
    """The chosen backup could not be verified before activation."""

    def __init__(self, message, code="backup-rejected"):
        super().__init__(message)
        self.code = code


def tree_digest(root):
    """Hash content and ownership without opening links or crossing mounts."""
    digest = hashlib.sha256()
    def record(value):
        digest.update(json.dumps(value, ensure_ascii=True).encode("ascii") + b"\n")

    def visit(fd, mount, depth):
        if depth > 128 or mount_identity(fd) != mount:
            raise ValueError("The maintenance tree crosses a mount or exceeds the depth limit. Check for nested mounts or deep folders before requesting a new backup.")
        before = os.fstat(fd)
        record((before.st_mode, before.st_uid, before.st_gid, before.st_mtime_ns))
        for name in sorted(os.listdir(fd)):
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            record((name, info.st_mode, info.st_uid, info.st_gid, info.st_mtime_ns))
            if stat.S_ISDIR(info.st_mode):
                with descriptor(name, DIRECTORY, fd) as child:
                    visit(child, mount, depth + 1)
            elif stat.S_ISLNK(info.st_mode):
                record(os.readlink(name, dir_fd=fd))
            elif stat.S_ISREG(info.st_mode):
                with descriptor(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, fd) as source:
                    if mount_identity(source) != mount or signature(info) != signature(os.fstat(source)):
                        raise ValueError("A maintenance object changed. Stop writes to the affected data and request a fresh backup plan.")
                    with os.fdopen(source, "rb", closefd=False) as stream:
                        record(hashlib.file_digest(stream, "sha256").hexdigest())
                    if signature(info) != signature(os.fstat(source)):
                        raise ValueError("A maintenance file changed. Stop writes to the affected data and request a fresh backup plan.")
            else:
                raise ValueError("Stop open services and review special objects before maintenance.")
        if signature(before) != signature(os.fstat(fd)):
            raise ValueError("A maintenance directory changed. Stop writes to the affected data and request a fresh backup plan.")
        record(None)

    with descriptor(root, DIRECTORY) as source:
        visit(source, mount_identity(source), 0)
    return digest.hexdigest()


def checked_copy(source, destination, expected):
    if os.path.lexists(destination):
        raise FileExistsError("The snapshot destination is already occupied. Preserve the existing snapshot and review interrupted maintenance in Agents.")
    subprocess.run(["/usr/bin/cp", "-a", "--one-file-system", "--reflink=auto", "--", source, destination],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
    if tree_digest(destination) != expected or tree_digest(source) != expected:
        raise ValueError("The private copy does not match its reviewed source. Do not rely on this copy. Choose another verified backup or create a fresh one from a trusted source.")
    subprocess.run(["/usr/bin/sync", "-f", destination], check=True, timeout=120)


def snapshot(state, roots, boundary):
    parent = state / "backups"
    parent.mkdir(mode=0o700, exist_ok=True)
    info = parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise PermissionError("The backup directory is unsafe. Preserve the recovery files and have your administrator verify the original protected storage layout.")
    token = secrets.token_hex(16)
    target = parent / token
    target.mkdir(mode=0o700)
    digests = {}
    for name, source in roots.items():
        if not name.isascii() or not name.replace("-", "").isalnum():
            raise ValueError("Invalid maintenance target. Preserve the recovery files and have your administrator verify the original protected storage layout.")
        digests[name] = tree_digest(source)
        checked_copy(source, target / name, digests[name])
    durable_record(target / "complete.json", {"boundary": boundary, "digests": digests})
    with descriptor(parent, DIRECTORY) as directory:
        os.fsync(directory)
    return target


def stage_recovery(backup, boundary, destinations):
    """Verify every store before staging. Leave active data untouched on any failure."""
    record = private_record(backup / "complete.json")
    if record["boundary"] != boundary or record["digests"].keys() != destinations.keys():
        raise ValueError("The backup belongs to another installation or storage format. Choose a complete backup from this installation with a compatible storage format.")
    for name, expected in record["digests"].items():
        if tree_digest(backup / name) != expected:
            raise ValueError("The private backup has changed. Do not rely on this copy. Choose another verified backup or create a fresh one from a trusted source.")
    for name, destination in destinations.items():
        checked_copy(backup / name, destination, record["digests"][name])


def private_directory(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise PermissionError("The recovery directory is outside the protected boundary. Preserve the recovery files and have your administrator verify the original protected storage layout.")
    return path


def backup_record(state, name):
    if not isinstance(name, str) or not re.fullmatch(r"[0-9a-f]{32}", name):
        raise ValueError("Choose an exact private backup.")
    return private_record(private_directory(private_directory(state / "backups") / name) / "complete.json")


def compatible(snapshot_boundary, current):
    """Read v1 storage across service updates in the same installation."""
    def storage_identity(boundary):
        # Restoring data never replaces the network. A reviewed reinstall can
        # have recreated the bridge without changing the saved storage format.
        identity = {name: boundary[name] for name in ("schema", "installation", "owner", "image")}
        identity["files"] = {name: digest for name, digest in boundary["files"].items()
                             if Path(name).name in {"owner.json", "hermes-config-manager.service"}}
        return identity

    return current["schema"] == 1 and storage_identity(snapshot_boundary) == storage_identity(current)


def identity(path):
    from hcm.managed_runtime import directory_identity
    with descriptor(path, DIRECTORY) as fd:
        return directory_identity(fd)


def exchange_generation(live, held):
    with descriptor(live.parent, DIRECTORY) as active, descriptor(held.parent, DIRECTORY) as stage:
        if mount_identity(active) != mount_identity(stage):
            raise PermissionError("A storage generation must be staged on the same mount. Verify free space and restore the original filesystem layout before retrying.")
        atomic_rename(live.name, held.name, active, stage, 2)
        os.fsync(active)
        os.fsync(stage)


def stage_generations(backup, record, roots, transaction):
    """Verify the whole snapshot before creating generations beside live roots."""
    if set(record["digests"]) != {*roots, "installation"}:
        raise BackupRejected("The selected backup does not contain every protected store.")
    try:
        for key, expected in record["digests"].items():
            if tree_digest(backup / key) != expected:
                raise BackupRejected("The private backup does not match its recorded contents.", "backup-changed")
    except FileNotFoundError:
        raise BackupRejected("A required backup file is missing.", "backup-missing") from None
    volumes = {}
    for key, root in roots.items():
        wrapper = root.parent / (".hcm-" + transaction)
        wrapper.mkdir(mode=0o700)
        staged = wrapper / "generation"
        checked_copy(backup / key, staged, record["digests"][key])
        with descriptor(root.parent, DIRECTORY) as parent:
            os.fsync(parent)
        volumes[key] = {"before": identity(root), "after": identity(staged)}
    return volumes


def activate_generations(roots, transaction, volumes, *, rollback=False):
    """Idempotently exchange known generations, including a partially applied switch."""
    exchanges = []
    for key, root in roots.items():
        held = private_directory(root.parent / (".hcm-" + transaction)) / "generation"
        entry = volumes[key]
        before, after = entry["before"], entry["after"]
        current, staged = identity(root), identity(held)
        if (current, staged) not in ((before, after), (after, before)):
            raise PermissionError("A recovery generation changed identity. Preserve the recovery files and have your administrator verify the original protected storage layout.")
        if current != (before if rollback else after):
            exchanges.append((root, held))
    for root, held in exchanges:
        exchange_generation(root, held)


# Home archives. Each ZIP holds both Hermes homes for one purpose and is trusted
# only through its protected record. Members are numbered, so no stored name can
# select a path. The manifest carries the names and metadata.
HOMES = ("cloud-home", "local-home")
ARCHIVE_FORMAT = 1
PURPOSES = {"uninstall": "hermes", "update": "update"}
MAX_ENTRIES = 1_000_000
SPACE_MARGIN = 64 * 1024**2
ARCHIVE_ID = re.compile(r"[0-9a-f]{32}")
ARCHIVE_NAME = re.compile(r"(hermes|update)-[0-9]{8}T[0-9]{6}Z-([0-9a-f]{32})\.zip")
GENERATION = re.compile(r"\.hcm-([0-9a-f]{32})")
KEPT_ATTRIBUTES = ("user.", "system.posix_acl_")


def rejected(message):
    return BackupRejected(message, "archive-rejected")


def attributes(handle):
    """Record restorable attributes. Refuse any others before data is removed."""
    result = {}
    for name in sorted(os.listxattr(handle)):
        if name == "security.selinux":
            continue
        if not name.startswith(KEPT_ATTRIBUTES):
            raise ValueError("A Hermes home uses file attributes that a backup cannot restore. Review special permissions in both homes before retrying.")
        result[name] = os.getxattr(handle, name).hex()
    return result


def describe_tree(root):
    """List a quiescent home in restore order without following links or crossing mounts."""
    entries, links = [], {}

    def add(path, info, kind, **fields):
        if len(entries) >= MAX_ENTRIES:
            raise ValueError("A Hermes home exceeds the backup entry limit. Remove unused files in Hermes before retrying.")
        entries.append({"path": path, "type": kind, "mode": stat.S_IMODE(info.st_mode), "uid": info.st_uid,
                        "gid": info.st_gid, "mtime": info.st_mtime_ns, **fields})

    def visit(fd, mount, path, depth):
        if depth > 128 or mount_identity(fd) != mount:
            raise ValueError("A Hermes home crosses a mount or exceeds the depth limit. Check for nested mounts or deep folders before retrying.")
        before = os.fstat(fd)
        add(path, before, "directory", attributes=attributes(fd))
        for name in sorted(os.listdir(fd)):
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            child_path = path + "/" + name if path else name
            if stat.S_ISDIR(info.st_mode):
                with descriptor(name, DIRECTORY, fd) as child:
                    visit(child, mount, child_path, depth + 1)
            elif stat.S_ISLNK(info.st_mode):
                add(child_path, info, "link", target=os.readlink(name, dir_fd=fd))
            elif stat.S_ISREG(info.st_mode):
                original = links.setdefault((info.st_dev, info.st_ino), child_path)
                if original != child_path:
                    add(child_path, info, "same", target=original)
                    continue
                with descriptor(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, fd) as source:
                    if mount_identity(source) != mount or signature(info) != signature(os.fstat(source)):
                        raise ValueError("A Hermes home changed during backup. Stop its writers before retrying.")
                    with os.fdopen(source, "rb", closefd=False) as stream:
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    add(child_path, info, "file", size=info.st_size, sha256=digest, attributes=attributes(source))
                    if signature(info) != signature(os.fstat(source)):
                        raise ValueError("A Hermes home changed during backup. Stop its writers before retrying.")
            else:
                raise ValueError("A Hermes home contains a socket, device or pipe. Close its services before retrying.")
        if signature(before) != signature(os.fstat(fd)):
            raise ValueError("A Hermes home changed during backup. Stop its writers before retrying.")

    with descriptor(root, DIRECTORY) as source:
        visit(source, mount_identity(source), "", 0)
    return entries


def entries_digest(entries):
    digest = hashlib.sha256()
    for entry in entries:
        digest.update(json.dumps(entry, sort_keys=True, ensure_ascii=True).encode("ascii") + b"\n")
    return digest.hexdigest()


def home_digest(root):
    return entries_digest(describe_tree(root))


def tree_bytes(root):
    """Estimate required space. Each file may need its own filesystem block."""
    total = 0
    for directory, folders, files in os.walk(root):
        for name in (*folders, *files):
            try:
                info = os.lstat(os.path.join(directory, name))
            except FileNotFoundError:
                continue
            total += max(info.st_size, 4096)
    return total


def require_space(needs):
    """Check (directory, bytes) needs together where they share a filesystem."""
    totals = {}
    for directory, size in needs:
        device = os.stat(directory).st_dev
        place, previous = totals.get(device, (directory, 0))
        totals[device] = place, previous + size
    for directory, size in totals.values():
        if shutil.disk_usage(directory).free < size + SPACE_MARGIN:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


def archive_parent(state):
    parent = state / "backups"
    try:
        parent.mkdir(mode=0o700)
    except FileExistsError:
        pass
    return private_directory(parent)


def reserve_archive(state, purpose):
    """Choose an unused name. The caller records it before any bytes are written."""
    parent = archive_parent(state)
    while True:
        identity = secrets.token_hex(16)
        name = time.strftime(PURPOSES[purpose] + "-%Y%m%dT%H%M%SZ-", time.gmtime()) + identity + ".zip"
        if not any(os.path.lexists(parent / item) for item in (name, name + ".json", ".partial-" + identity)):
            return {"id": identity, "name": name, "purpose": purpose}


def archive_paths(state, target):
    """Rebuild every archive path from a checked identifier, never from a caller's path."""
    name, identity = target["name"], target["id"]
    found = ARCHIVE_NAME.fullmatch(name) if isinstance(name, str) else None
    if not found or found[2] != identity or found[1] != PURPOSES.get(target["purpose"]):
        raise rejected("The archive identity is invalid.")
    parent = private_directory(state / "backups")
    return parent / name, parent / (name + ".json"), parent / (".partial-" + identity)


def file_digest(handle):
    os.lseek(handle, 0, os.SEEK_SET)
    with os.fdopen(handle, "rb", closefd=False) as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def file_identity(handle):
    """Birth time distinguishes a later file that reuses the same inode."""
    from hcm.managed_runtime import directory_identity
    return directory_identity(handle)


def write_archive(output, roots, trees):
    manifest = {"format": ARCHIVE_FORMAT, "homes": trees}
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=True, sort_keys=True))
        for home in HOMES:
            with descriptor(roots[home], DIRECTORY) as root:
                for index, entry in enumerate(trees[home]):
                    if entry["type"] != "file":
                        continue
                    with walk(root, entry["path"].split("/")[:-1]) as folder, \
                            descriptor(entry["path"].rsplit("/", 1)[-1],
                                       os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, folder) as source, \
                            os.fdopen(source, "rb", closefd=False) as stream, \
                            archive.open(f"{home}/{index:08d}", "w", force_zip64=True) as member:
                        shutil.copyfileobj(stream, member, 1024 * 1024)


@contextmanager
def walk(root, parts):
    """Open a nested directory one component at a time without following links."""
    with ExitStack() as stack:
        folder = root
        for part in parts:
            folder = stack.enter_context(descriptor(part, DIRECTORY, folder))
        if mount_identity(folder) != mount_identity(root):
            raise PermissionError("A Hermes home crosses a mount.")
        yield folder


def create_archive(state, target, roots, binding):
    """Publish one verified ZIP and its protected record, or leave neither."""
    final, record_path, partial = archive_paths(state, target)
    if set(roots) != set(HOMES):
        raise ValueError("A home archive needs both Hermes homes.")
    require_space([(final.parent, sum(tree_bytes(root) for root in roots.values()))])
    trees = {home: describe_tree(roots[home]) for home in HOMES}
    published = False
    handle = os.open(partial, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(handle, "w+b") as output:
            write_archive(output, roots, trees)
            output.flush()
            os.fsync(output.fileno())
            digest, info = file_digest(output.fileno()), os.fstat(output.fileno())
            created = file_identity(output.fileno())
        record = {**binding, **target, "schema": 1, "format": ARCHIVE_FORMAT, "created": int(time.time()),
                  "size": info.st_size, "digest": digest, "file": created,
                  "trees": {home: entries_digest(trees[home]) for home in HOMES}}
        with open_archive(partial, record) as (archive, manifest):
            check_members(archive, manifest)
        for home in HOMES:
            if home_digest(roots[home]) != record["trees"][home]:
                raise ValueError("A Hermes home changed during backup. Stop its writers before retrying.")
        with descriptor(final.parent, DIRECTORY) as parent:
            # The kernel refuses to replace an existing archive.
            atomic_rename(partial.name, final.name, parent, parent, 1)
            published = True
            os.fsync(parent)
        durable_record(record_path, record)
        return record
    except BaseException:
        partial.unlink(missing_ok=True)
        if published:
            final.unlink(missing_ok=True)
            record_path.unlink(missing_ok=True)
        raise


def discard_partial(state, target):
    """Remove output from an archive that never gained a protected record."""
    final, record_path, partial = archive_paths(state, target)
    if os.path.lexists(record_path):
        return
    for path in (partial, final):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
            raise PermissionError("An incomplete archive changed. Preserve it for review.")
        path.unlink()
    with descriptor(final.parent, DIRECTORY) as parent:
        os.fsync(parent)


def archive_record(state, target):
    record = private_record(archive_paths(state, target)[1])
    if any(record.get(key) != target[key] for key in ("id", "name", "purpose")):
        raise rejected("The archive record does not match its archive.")
    return record


@contextmanager
def open_archive(path, record):
    """Check the whole file against its protected record before parsing it."""
    with descriptor(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK) as handle:
        info = os.fstat(handle)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size != record["size"]
                or file_digest(handle) != record["digest"]):
            raise rejected("The archive differs from its protected record.")
        os.lseek(handle, 0, os.SEEK_SET)
        try:
            with os.fdopen(handle, "rb", closefd=False) as source, zipfile.ZipFile(source) as archive:
                yield archive, read_manifest(archive, record)
        except (zipfile.BadZipFile, zipfile.LargeZipFile, KeyError, TypeError, UnicodeError, EOFError, zlib.error) as error:
            raise rejected("The archive contents are invalid.") from error


def read_manifest(archive, record):
    """Accept only the exact documented layout, even from a file with a matching digest."""
    members = archive.infolist()
    names = {member.filename for member in members}
    if len(names) != len(members) or "manifest.json" not in names:
        raise rejected("The archive has missing or duplicate members.")
    header = archive.getinfo("manifest.json")
    if header.file_size > MAX_ENTRIES * 1024:
        raise rejected("The archive manifest is too large.")
    manifest = json.loads(archive.read(header))
    if manifest.get("format") != ARCHIVE_FORMAT or set(manifest["homes"]) != set(HOMES):
        raise rejected("The archive format is not supported.")
    expected = {"manifest.json"}
    for home, entries in manifest["homes"].items():
        if len(entries) > MAX_ENTRIES or entries_digest(entries) != record["trees"][home]:
            raise rejected("The archive manifest differs from its protected record.")
        seen = {}
        for index, entry in enumerate(entries):
            path, kind = entry["path"], entry["type"]
            parts = path.split("/")
            if index == 0:
                valid = path == "" and kind == "directory"
            else:
                valid = (path not in seen and "\0" not in path and not {"", ".", ".."} & set(parts)
                         and seen.get(path.rpartition("/")[0]) == "directory")
            valid = (valid and kind in {"directory", "file", "link", "same"}
                     and all(type(entry[key]) is int and entry[key] >= 0 for key in ("mode", "uid", "gid"))
                     and type(entry["mtime"]) is int and entry["mode"] <= 0o7777
                     and (kind not in {"link", "same"} or isinstance(entry["target"], str) and "\0" not in entry["target"])
                     and (kind != "same" or seen.get(entry["target"]) == "file")
                     and all(key.startswith(KEPT_ATTRIBUTES) for key in entry.get("attributes", {})))
            if not valid:
                raise rejected("The archive contains an unsupported entry.")
            seen[path] = kind
            if kind == "file":
                name = f"{home}/{index:08d}"
                expected.add(name)
                if name not in names or archive.getinfo(name).file_size != entry["size"]:
                    raise rejected("An archive member is missing or has the wrong size.")
    if names != expected:
        raise rejected("The archive contains unexpected members.")
    return manifest


def member_blocks(archive, name, entry):
    """Stream one member and stop as soon as it exceeds its recorded size."""
    remaining, digest = entry["size"], hashlib.sha256()
    with archive.open(name) as member:
        while block := member.read(min(1024 * 1024, remaining + 1)):
            remaining -= len(block)
            if remaining < 0:
                break
            digest.update(block)
            yield block
    if remaining or digest.hexdigest() != entry["sha256"]:
        raise rejected("An archive member differs from its recorded contents.")


def check_members(archive, manifest):
    for home, entries in manifest["homes"].items():
        for index, entry in enumerate(entries):
            if entry["type"] == "file":
                for _ in member_blocks(archive, f"{home}/{index:08d}", entry):
                    pass


def empty_destination(path):
    """Require a private, unmounted, empty directory and return its identity."""
    with descriptor(private_directory(path), DIRECTORY) as root:
        with descriptor(path.parent, DIRECTORY) as parent:
            if mount_identity(root) != mount_identity(parent):
                raise PermissionError("A restore destination is a separate mount.")
        if os.listdir(root):
            raise BackupRejected("A restore destination already contains data.", "archive-destination")
        return identity(path)


def empty_home(path):
    """Check a newly created volume, which already belongs to the Hermes account."""
    with descriptor(path, DIRECTORY) as root, descriptor(path.parent, DIRECTORY) as parent:
        if os.listdir(root) or mount_identity(root) != mount_identity(parent):
            raise BackupRejected("A new Hermes home already contains data.", "archive-destination")


def restore_homes(state, target, destinations):
    """Restore both homes into two distinct empty directories and verify them."""
    record = archive_record(state, target)
    if set(destinations) != set(HOMES):
        raise ValueError("Restore both Hermes homes together.")
    # Check both destinations before writing either one.
    if len({tuple(empty_destination(path)) for path in destinations.values()}) != len(HOMES):
        raise PermissionError("The restore destinations are not distinct.")
    with open_archive(archive_paths(state, target)[0], record) as (archive, manifest):
        check_members(archive, manifest)
        require_space([(destinations[home], sum(max(entry.get("size", 0), 4096) for entry in manifest["homes"][home]))
                       for home in HOMES])
        for home in HOMES:
            empty_destination(destinations[home])
            write_tree(archive, home, manifest["homes"][home], destinations[home])
    for home in HOMES:
        if home_digest(destinations[home]) != record["trees"][home]:
            raise rejected("A restored home does not match its archive.")
        subprocess.run(["/usr/bin/sync", "-f", destinations[home]], check=True, timeout=600)
    return record


def write_tree(archive, home, entries, destination):
    def finish(handle, entry):
        os.fchown(handle, entry["uid"], entry["gid"])
        for name, value in entry["attributes"].items():
            os.setxattr(handle, name, bytes.fromhex(value))
        os.fchmod(handle, entry["mode"])
        os.utime(handle, ns=(entry["mtime"], entry["mtime"]))

    with descriptor(destination, DIRECTORY) as root:
        for index, entry in enumerate(entries[1:], 1):
            *parents, name = entry["path"].split("/")
            with walk(root, parents) as folder:
                if entry["type"] == "directory":
                    os.mkdir(name, 0o700, dir_fd=folder)
                elif entry["type"] == "link":
                    os.symlink(entry["target"], name, dir_fd=folder)
                    os.chown(name, entry["uid"], entry["gid"], dir_fd=folder, follow_symlinks=False)
                    os.utime(name, ns=(entry["mtime"], entry["mtime"]), dir_fd=folder, follow_symlinks=False)
                elif entry["type"] == "same":
                    *source_parents, source_name = entry["target"].split("/")
                    with walk(root, source_parents) as source:
                        os.link(source_name, name, src_dir_fd=source, dst_dir_fd=folder, follow_symlinks=False)
                else:
                    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                    handle = os.open(name, flags | os.O_CLOEXEC, 0o600, dir_fd=folder)
                    with os.fdopen(handle, "wb") as output:
                        for block in member_blocks(archive, f"{home}/{index:08d}", entry):
                            output.write(block)
                        output.flush()
                        finish(output.fileno(), entry)
        # Children change their parent's timestamp, so finish the deepest first.
        for entry in reversed(entries):
            if entry["type"] == "directory":
                with walk(root, entry["path"].split("/") if entry["path"] else []) as folder:
                    finish(folder, entry)


def remove_archive(state, record):
    """Delete one exact archive. A different file at the same path must survive."""
    final, record_path, _ = archive_paths(state, record)
    try:
        with descriptor(final, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK) as handle:
            if file_identity(handle) != record["file"] or os.fstat(handle).st_nlink != 1:
                raise PermissionError("Another file occupies the temporary archive path. It has been preserved.")
        final.unlink()
    except FileNotFoundError:
        pass
    record_path.unlink(missing_ok=True)
    with descriptor(final.parent, DIRECTORY) as parent:
        os.fsync(parent)
    if os.path.lexists(final) or os.path.lexists(record_path):
        raise PermissionError("The temporary archive could not be removed.")


def stage_homes(state, target, roots, transaction):
    """Restore an archive into new, empty generations beside the live homes."""
    staged = {}
    for home, root in roots.items():
        wrapper = root.parent / (".hcm-" + transaction)
        wrapper.mkdir(mode=0o700)
        staged[home] = wrapper / "generation"
        staged[home].mkdir(mode=0o700)
    restore_homes(state, target, staged)
    for root in roots.values():
        with descriptor(root.parent, DIRECTORY) as parent:
            os.fsync(parent)
    return {home: {"before": identity(root), "after": identity(staged[home])} for home, root in roots.items()}


def delete_contents(fd, mount, depth=0):
    """Empty one verified directory through handles, without following links."""
    if depth > 128 or mount_identity(fd) != mount:
        raise PermissionError("A superseded directory crosses a mount. Preserve it for administrator review.")
    for name in os.listdir(fd):
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            with descriptor(name, DIRECTORY, fd) as child:
                found = os.fstat(child)
                if (found.st_dev, found.st_ino) != (info.st_dev, info.st_ino):
                    raise PermissionError("A superseded directory changed. Preserve it for administrator review.")
                delete_contents(child, mount, depth + 1)
            os.rmdir(name, dir_fd=fd)
        elif stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            os.unlink(name, dir_fd=fd)
        else:
            raise PermissionError("A superseded directory contains a special file. Preserve it for administrator review.")


def remove_generation(root, transaction, allowed):
    """Retire one recorded generation. Never touch the live home."""
    wrapper = root.parent / (".hcm-" + transaction)
    if not os.path.lexists(wrapper):
        return
    private_directory(wrapper)
    if set(os.listdir(wrapper)) - {"generation"}:
        raise PermissionError("A storage generation contains unexpected entries. Preserve it for administrator review.")
    held = wrapper / "generation"
    if os.path.lexists(held):
        found = identity(held)
        if found == identity(root) or allowed is not None and found not in allowed:
            raise PermissionError("A storage generation changed identity. Preserve it for administrator review.")
        with descriptor(wrapper, DIRECTORY) as parent, descriptor("generation", DIRECTORY, parent) as target:
            delete_contents(target, mount_identity(parent))
        held.rmdir()
    wrapper.rmdir()
    with descriptor(root.parent, DIRECTORY) as parent:
        os.fsync(parent)


def archive_inventory(state, installation, owner, runtimes):
    """Summarise permanent archives and legacy snapshots without trusting file names."""
    result = {"archives": [], "snapshots": [], "temporary": 0, "unverified": 0}
    parent = state / "backups"
    if not os.path.lexists(parent):
        return result
    for path in sorted(private_directory(parent).iterdir()):
        name = path.name
        if name.endswith(".zip.json") or name.startswith(".partial-"):
            if name.startswith(".partial-") or not os.path.lexists(path.with_suffix("")):
                result["unverified"] += 1
            continue
        found = ARCHIVE_NAME.fullmatch(name)
        if found:
            target = {"id": found[2], "name": name, "purpose": "update" if found[1] == "update" else "uninstall"}
            entry = {"id": found[2], "created": None, "size": None, "compatible": False, "reason": "Record unavailable or changed"}
            try:
                info, record = path.lstat(), archive_record(state, target)
                if (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1
                        and stat.S_IMODE(info.st_mode) == 0o600 and info.st_size == record["size"]):
                    entry.update(created=record["created"], size=record["size"])
                    if (record["installation"], record["owner"]) != (installation, owner):
                        entry["reason"] = "Belongs to another installation"
                    elif record["format"] != ARCHIVE_FORMAT or record["runtime"] not in runtimes:
                        entry["reason"] = "Needs a different HCM version"
                    else:
                        entry.update(compatible=True, reason=None)
            except (OSError, ValueError, KeyError, TypeError):
                pass
            if target["purpose"] == "update":
                result["temporary"] += 1
            else:
                result["archives"].append(entry)
        elif ARCHIVE_ID.fullmatch(name):
            entry = {"created": None, "compatible": False}
            try:
                boundary = backup_record(state, name)["boundary"]
                entry.update(created=int(path.lstat().st_mtime),
                             compatible=(boundary["installation"], boundary["owner"]) == (installation, owner))
            except (OSError, ValueError, KeyError, TypeError):
                pass
            result["snapshots"].append(entry)
        else:
            result["unverified"] += 1
    for key in ("archives", "snapshots"):
        result[key].sort(key=lambda entry: entry["created"] or 0, reverse=True)
    return result
