"""Create and verify private snapshots of quiescent, identified installation state."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess

from hcm.managed_guard import durable_record, private_record
from hcm.publication import descriptor, mount_identity, signature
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
    from hcm.publication import atomic_rename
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
