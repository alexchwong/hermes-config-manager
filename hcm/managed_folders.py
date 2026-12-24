"""Owner-only operations on verified profile roots, never arbitrary browser paths."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import tempfile
import time
import zipfile

from hcm import managed_guard, managed_runtime as runtime
from hcm.publication import atomic_rename, descriptor, mount_identity, signature
from hcm.store_files import (DIRECTORY, MAX_ARCHIVE, MAX_MOVED_ENTRIES, MAX_UPLOAD,
                             FileRequestError, components, directory_identity, regular_file, sync_parents)


ROLES = {"library": "cloud", "safe": "local"}
CHANGED = "The folder or its assignment changed. Refresh the File Browser and review it again."
ARCHIVE = re.compile(r"folder-([a-z][a-z0-9-]{0,63})-([0-9]{10})-([0-9a-f]{64})\.zip")


def bindings(records, role):
    prefix = role + "/"
    result = {key[len(prefix):]: {"folder": value} for key, value in records.get(runtime.CANDIDATES, {}).items()
              if key.startswith(prefix)}
    result.update((key[len(prefix):], value) for key, value in records.items() if key.startswith(prefix))
    return result


def classify(files, name, profiles, known):
    record = known.get(name)
    if not record:
        return "review" if name in profiles else "unassigned"
    if not runtime.PROFILE_NAME.fullmatch(name):
        return "review"
    try:
        with files.directory([name]) as folder:
            info = os.fstat(folder)
            if ((info.st_uid, info.st_gid) != runtime.AGENT or stat.S_IMODE(info.st_mode) != 0o700
                    or directory_identity(folder) != record["folder"]):
                return "review"
    except (OSError, ValueError):
        return "review"
    if name not in profiles:
        return "retained"
    return "active" if record.get("profile") == profiles[name] else "review"


def remove_guides(files, profiles, records):
    """Called only while gated and stopped during the first reviewed upgrade."""
    known = bindings(records, "cloud")
    guide = runtime.LEGACY_CLOUD_GUIDE
    for name in known:
        if classify(files, name, profiles, known) not in ("active", "retained"):
            continue
        with files.directory([name]) as folder:
            if directory_identity(folder) != known[name]["folder"] or not runtime.agent_folder(folder, files.root):
                continue
            try:
                with descriptor("README.md", os.O_PATH | os.O_NOFOLLOW, folder) as entry:
                    info = os.fstat(entry)
                    if (not regular_file(info) or mount_identity(entry) != files.mount
                            or (info.st_uid, info.st_gid) != runtime.AGENT or info.st_size != len(guide)):
                        continue
                    with descriptor(f"/proc/self/fd/{entry}", os.O_RDONLY) as source:
                        if os.read(source, len(guide) + 1) != guide:
                            continue
                    if signature(os.stat("README.md", dir_fd=folder, follow_symlinks=False)) != signature(info):
                        continue
                    os.unlink("README.md", dir_fd=folder)
                    os.fsync(folder)
            except FileNotFoundError:
                continue


def archives(files):
    with os.scandir(files.staging) as entries:
        return sorted(({"id": entry.name, "name": match[1], "created": int(match[2])}
                       for entry in entries if (match := ARCHIVE.fullmatch(entry.name))
                       and regular_file(entry.stat(follow_symlinks=False))), key=lambda row: -row["created"])


@contextmanager
def verified_zip(files, identifier):
    match = ARCHIVE.fullmatch(identifier)
    if not match:
        raise FileRequestError("Select an archive from this store’s archive list.")
    with descriptor(identifier, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, files.staging) as fd:
        info = os.fstat(fd)
        if (not regular_file(info) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600
                or mount_identity(fd) != files.mount or info.st_size > MAX_ARCHIVE):
            raise FileRequestError("Archive protection changed. Preserve the archive for administrator review.")
        with os.fdopen(fd, "rb", closefd=False) as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != match[3]:
                raise FileRequestError("Archive verification failed. Preserve the archive for administrator review.")
            source.seek(0)
            yield source, info.st_size


def checked_folder_members(identifier, archive):
    name = ARCHIVE.fullmatch(identifier)[1]
    entries = archive.infolist()
    if not entries or len(entries) > MAX_MOVED_ENTRIES or entries[-1].filename != name + "/":
        raise FileRequestError("Unexpected folder archive layout.")
    remaining = MAX_UPLOAD
    directories = {()}
    seen = set()
    for member in reversed(entries):
        parts = tuple(components(member.filename.removesuffix("/")))
        remaining -= member.file_size
        if (not parts or parts[0] != name or remaining < 0 or parts in seen or (member.is_dir() and member.file_size)
                or parts[:-1] not in directories or member.flag_bits & 1
                or member.orig_filename != member.filename
                or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or stat.S_IFMT(member.external_attr >> 16) not in
                (0, stat.S_IFDIR if member.is_dir() else stat.S_IFREG)):
            raise FileRequestError("Unexpected folder archive member.")
        seen.add(parts)
        if member.is_dir():
            directories.add(parts)
    if archive.testzip() is not None:
        raise FileRequestError("Folder archive contents changed.")
    return entries


@contextmanager
def portable_folder(files, store, identifier, scratch):
    """Rebuild a verified private copy without source metadata or excluded members."""
    from hcm.managed_backup import portable_policy, portable_settings

    with verified_zip(files, identifier) as (source, _), zipfile.ZipFile(source) as archive:
        entries = checked_folder_members(identifier, archive)
        folder, timestamp, _ = ARCHIVE.fullmatch(identifier).groups()
        paths = [member.filename.removesuffix("/") for member in entries]
        decisions = portable_policy(store, paths, folder_archive=True, directories={
            path for path, entry in zip(paths, entries, strict=True) if entry.is_dir()})
        if decisions[folder] == "exclude":
            raise FileRequestError("Folder identity conflicts with a private path. Review the archive before export.")
        with tempfile.TemporaryFile(dir=scratch) as output:
            with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as rebuilt:
                for member, path in zip(entries, paths, strict=True):
                    if decisions[path] == "exclude":
                        continue
                    # Rebuilding strips comments, extra fields and unsupported permissions.
                    info = zipfile.ZipInfo(member.filename)
                    if member.is_dir():
                        info.external_attr = (stat.S_IFDIR | 0o700) << 16
                        rebuilt.writestr(info, b"")
                    else:
                        info.external_attr = (stat.S_IFREG | 0o600) << 16
                        info.compress_type = zipfile.ZIP_DEFLATED
                        with archive.open(member) as src, rebuilt.open(info, "w") as dst:
                            if decisions[path] == "settings":
                                clean, dropped = portable_settings(src.read(512 * 1024 + 1))
                                dst.write(clean)
                                decisions[path] = {"dropped": dropped}
                            else:
                                shutil.copyfileobj(src, dst, 1024 * 1024)
                    if output.tell() > MAX_ARCHIVE:
                        raise FileRequestError("Filtered folder archive exceeds the supported size. Review storage.")
            size = output.tell()
            if size > MAX_ARCHIVE:
                raise FileRequestError("Filtered folder archive exceeds the supported size. Review storage.")
            output.seek(0)
            digest = hashlib.file_digest(output, "sha256").hexdigest()
            new_id = f"folder-{folder}-{timestamp}-{digest}.zip"
            with zipfile.ZipFile(output) as check:
                checked_folder_members(new_id, check)
            output.seek(0)
            yield output, {"store": store, "folder": folder, "time": int(timestamp), "id": new_id,
                           "size": size, "sha256": digest}, decisions


def archive_usage(files):
    """Verify the private subtotal independently of normal File Browser listings."""
    total = count = unknown = 0
    for identifier in os.listdir(files.staging):
        try:
            with verified_zip(files, identifier) as (source, size), zipfile.ZipFile(source) as archive:
                checked_folder_members(identifier, archive)
                total += size
                count += 1
        except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, EOFError):
            unknown += 1
    return {"bytes": total, "count": count, "unverified": unknown}


def save_zip(files, item, reference):
    with files.archive([item], reference) as (source, size):
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        source.seek(0)
        identifier = f"folder-{item['path']}-{int(time.time())}-{digest}.zip"
        with tempfile.NamedTemporaryFile(dir=f"/proc/self/fd/{files.staging}") as output:
            shutil.copyfileobj(source, output)
            output.flush()
            os.fsync(output.fileno())
            if output.tell() != size:
                raise FileRequestError("Incomplete archive. Check free disk space before retrying.")
            os.link(output.name, identifier, dst_dir_fd=files.staging)
    os.fsync(files.staging)
    with verified_zip(files, identifier) as (source, _), zipfile.ZipFile(source) as archive:
        if archive.testzip() is not None:
            raise FileRequestError("The archive is incomplete. Keep the original and check storage before retrying.")
    return identifier


def unpack(files, identifier, stage):
    """Only server-created ZIPs, extracted into a fresh private directory."""
    name = ARCHIVE.fullmatch(identifier)[1]
    remaining = MAX_UPLOAD
    with verified_zip(files, identifier) as (source, _), zipfile.ZipFile(source) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_MOVED_ENTRIES or not entries or entries[-1].filename != name + "/":
            raise FileRequestError("Invalid archive layout. Preserve the archive for administrator review.")
        # StoreFiles.archive writes directories after their children.
        for member in reversed(entries):
            parts = components(member.filename.removesuffix("/"))
            remaining -= member.file_size
            if not parts or parts[0] != name or remaining < 0:
                raise FileRequestError("Unexpected archive entry. Preserve the archive for administrator review.")
            path = stage.joinpath(*parts)
            if member.is_dir():
                path.mkdir(mode=0o700)
                continue
            with archive.open(member) as src, path.open("xb") as output:
                shutil.copyfileobj(src, output)
                output.flush()
                os.fchown(output.fileno(), *runtime.AGENT)
                os.fchmod(output.fileno(), 0o600)
                os.fsync(output.fileno())
        for member in entries:
            if member.is_dir():
                with descriptor(stage / member.filename, DIRECTORY) as folder:
                    os.fchown(folder, *runtime.AGENT)
                    os.fchmod(folder, 0o700)
                    os.fsync(folder)


class Lifecycle:
    """Serialized by the broker lock. Keep assignments durable across atomic moves."""

    def __init__(self, stores, profiles, records, journal):
        self.stores = stores
        self.profiles = profiles
        self.records = records
        self.journal = journal
        self.pending = journal.with_name("pending-folder.json")

    def describe(self, store, entries):
        role = ROLES[store]
        known = bindings(self.records, role)
        profiles = self.profiles(role)
        files = self.stores[store]
        for entry in entries:
            if entry["directory"]:
                entry["folderStatus"] = classify(files, entry["name"], profiles, known)
        return {"folderArchives": archives(files)}

    def recover(self):
        if not self.pending.exists():
            return
        tx = managed_guard.private_record(self.pending)
        store, name = tx["store"], tx["name"]
        files = self.stores[store]
        key = ROLES[store] + "/" + name
        try:
            with files.directory([name]) as folder:
                current = directory_identity(folder)
        except FileNotFoundError:
            current = None
        if current is not None and current != tx["identity"]:
            raise FileRequestError("A folder changed during recovery. Preserve both locations for administrator review.")
        restore = tx["action"] == "restore"
        if restore == (current is not None):
            updated = dict(self.records)
            candidates = dict(updated.get(runtime.CANDIDATES, {}))
            if restore:
                candidates[key] = current
            else:
                candidates.pop(key, None)
                updated.pop(key, None)
            updated[runtime.CANDIDATES] = candidates
            managed_guard.durable_record(self.journal, updated)
            self.records.clear()
            self.records.update(updated)
        if tx.get("trash"):
            try:
                with descriptor(tx["trash"], DIRECTORY, files.staging) as trash:
                    if directory_identity(trash) != tx["identity"] or mount_identity(trash) != files.mount:
                        raise FileRequestError("Preserve the interrupted folder for administrator review.")
                shutil.rmtree(tx["trash"], dir_fd=files.staging)
                os.fsync(files.staging)
            except FileNotFoundError:
                pass
        self.pending.unlink()
        with descriptor(self.pending.parent, DIRECTORY) as parent:
            os.fsync(parent)

    def review(self, store, name, action, target, reference):
        if (not runtime.PROFILE_NAME.fullmatch(name) or action not in ("restore", "archive", "delete", "reassign")
                or self.pending.exists()):
            raise FileRequestError("Refresh the File Browser. For interrupted maintenance, check service recovery in Agents.")
        role = ROLES[store]
        profiles = self.profiles(role)
        known = bindings(self.records, role)
        files = self.stores[store]
        if action == "restore":
            match = ARCHIVE.fullmatch(target)
            if (not match or match[1] != name or name in profiles or name in known
                    or os.path.lexists(f"/proc/self/fd/{files.root}/{name}")):
                raise FileRequestError("Restore requires the original name to be free of folders and profiles in this store.")
            policy = self.journal.with_name("restored-auth.json")
            if os.path.lexists(policy):
                held = managed_guard.private_record(policy).get("heldArchives", [])
                if managed_guard.reference(store + "/" + target) in held:
                    raise FileRequestError("This imported folder contains inactive controls. Keep the ZIP private. "
                                           "Automatic extraction is blocked until safe isolation is verified.")
            with verified_zip(files, target) as (source, size):
                return {"identity": signature(os.fstat(source.fileno())), "bytes": size}
        if classify(files, name, profiles, known) != "retained":
            raise FileRequestError(CHANGED)
        destination = None
        if action == "reassign":
            if (not runtime.PROFILE_NAME.fullmatch(target) or classify(files, target, profiles, known) != "active"):
                raise FileRequestError("Select a verified active agent in the same environment.")
            destination = known[target]
            with files.directory([target]) as folder:
                if os.path.lexists(f"/proc/self/fd/{folder}/{name}"):
                    raise FileRequestError("This destination already contains that name. Choose a different agent.")
        elif target:
            raise FileRequestError(CHANGED)
        with files.directory([name]) as folder:
            if not runtime.agent_folder(folder, files.root) or directory_identity(folder) != known[name]["folder"]:
                raise FileRequestError(CHANGED)
            item = {"path": name, "sourceRef": reference("source", name, signature(os.fstat(folder)))}
        tree = {}
        size = count = 0
        for path, _, info in files.selected_tree(item, reference, time.monotonic() + 5, [MAX_MOVED_ENTRIES]):
            tree[path] = signature(info)
            if regular_file(info):
                count += 1
                size += info.st_size
        return {"identity": known[name]["folder"], "item": item, "tree": managed_guard.reference(tree),
                "destination": destination, "bytes": size, "files": count}

    def commit(self, store, name, action, target, plan, reference, verify):
        files = self.stores[store]
        tx = {"store": store, "name": name, "action": action, "identity": plan["identity"]}
        try:
            if action == "restore":
                with tempfile.TemporaryDirectory(dir=f"/proc/self/fd/{files.staging}") as stage:
                    unpack(files, target, Path(stage))
                    with descriptor(stage, DIRECTORY) as parent, descriptor(name, DIRECTORY, parent) as folder:
                        files.check_capacity(files.root, name, store == "library")
                        tx["identity"] = directory_identity(folder)
                        verify()
                        managed_guard.durable_record(self.pending, tx)
                        atomic_rename(name, name, parent, files.root, 1)
                        sync_parents(parent, files.root)
            elif action == "reassign":
                folder_ref = reference("folder", target, plan["destination"]["folder"])
                managed_guard.durable_record(self.pending, tx)
                if not files.move(name, plan["item"]["sourceRef"], target, folder_ref, reference,
                                  store == "library", (), time.monotonic() + 5, verify):
                    raise FileRequestError("The destination is occupied. Choose another agent.")
            else:
                if action == "archive":
                    save_zip(files, plan["item"], reference)
                verify()
                tx["trash"] = "retired-" + secrets.token_hex(16)
                managed_guard.durable_record(self.pending, tx)
                atomic_rename(name, tx["trash"], files.root, files.staging, 1)
                sync_parents(files.root, files.staging)
        finally:
            self.recover()