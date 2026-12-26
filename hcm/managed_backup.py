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
import tempfile
import unicodedata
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


def stale_socket(fd, name, info, home):
    """Accept only quiescent runtime sockets in the exact retained home."""
    if home is None or not stat.S_ISSOCK(info.st_mode) or info.st_nlink != 1:
        return False
    from hcm import managed_runtime
    if info.st_uid != managed_runtime.AGENT[0]:
        return False
    parent = Path(os.readlink(f"/proc/self/fd/{fd}"))
    if not ((parent == home and name == "gateway.sock") or
            (parent == home / "state" and re.fullmatch(r"gateway\.loop-tick\.[1-9][0-9]{0,9}\.sock", name))):
        return False
    with open("/proc/net/unix") as sockets:
        return not any(line.rstrip().endswith("/" + name) for line in sockets)


def tree_digest(root, *, home=None):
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
            elif stale_socket(fd, name, info, home):
                record((info.st_dev, info.st_ino, info.st_ctime_ns))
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


def compatible(snapshot_boundary, current, units=()):
    """Read v1 storage across service updates in the same installation."""
    def storage_identity(boundary):
        # Restoring data never replaces the network. A reviewed reinstall can
        # have recreated the bridge without changing the saved storage format.
        identity = {name: boundary[name] for name in ("schema", "installation", "owner", "image")}
        identity["files"] = {name: digest for name, digest in boundary["files"].items()
                             if Path(name).name in {"owner.json", "hermes-config-manager.service"}}
        files = identity["files"]
        if sorted(Path(name).name for name in files) != ["hermes-config-manager.service", "owner.json"]:
            raise ValueError("Missing or duplicate backup binding")
        if units:
            unit = next(name for name in files if Path(name).name == "hermes-config-manager.service")
            supported = [hashlib.sha256(data).hexdigest() for data in units]
            if files[unit] not in supported:
                raise ValueError("Unrecognised service revision")
            # The revision marker, descriptor store and orderly shutdown mode
            # leave the storage format and network policy unchanged.
            if boundary is snapshot_boundary and current["files"].get(unit) == supported[0]:
                saved_unit = units[supported.index(files[unit])]
                neutral = rb"\A# HCM service revision [0-9]+\n|^(?:KillMode=mixed|FileDescriptorStore(?:Max=4|Preserve=yes))\n"
                if re.sub(neutral, b"", saved_unit, flags=re.M) == re.sub(neutral, b"", units[0], flags=re.M):
                    files[unit] = supported[0]
        return identity

    try:
        return current["schema"] == 1 and storage_identity(snapshot_boundary) == storage_identity(current)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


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
PURPOSES = {"uninstall": "hermes", "update": "update", "portable": "portable"}
MAX_ENTRIES = 1_000_000
SPACE_MARGIN = 64 * 1024**2
ARCHIVE_ID = re.compile(r"[0-9a-f]{32}")
ARCHIVE_NAME = re.compile(r"(hermes|update|portable)-[0-9]{8}T[0-9]{6}Z-([0-9a-f]{32})\.zip")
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


def describe_tree(root, *, portable=False):
    """List a quiescent home in restore order without following links or crossing mounts."""
    entries, links = [], {}
    remaining_links = {}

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
                identity = (info.st_dev, info.st_ino)
                if portable and info.st_nlink > 1:
                    remaining_links[identity] = remaining_links.get(identity, info.st_nlink) - 1
                original = links.setdefault(identity, child_path)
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
    if any(remaining_links.values()):
        raise rejected("A file has an unverified link outside its portable tree. Review the links before backup.")
    return entries


def unique_fields(items):
    result = {}
    for key, value in items:
        if not isinstance(key, str) or key in result:
            raise rejected("Duplicate or unsupported field. Review the source format.")
        result[key] = value
    return result


def portable_settings(data):
    """Rebuild supported preferences. Neither machine authority nor provider secrets are portable."""
    if len(data) > 512 * 1024:
        raise rejected("Managed settings exceed the supported review limit.")
    try:
        import yaml
    except ImportError:
        raise rejected("Install python3-yaml before reviewing managed settings.") from None

    class Settings(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            return unique_fields((self.construct_object(key, deep=True), self.construct_object(value, deep=True))
                                 for key, value in node.value)

    try:
        text = data.decode("utf-8")
        depth = 0
        for count, event in enumerate(yaml.parse(text, Loader=Settings)):
            if (count > 32768 or getattr(event, "anchor", None) or getattr(event, "tag", None)
                    or isinstance(event, yaml.events.AliasEvent)):
                raise rejected("Unsupported settings reference. Remove aliases and tags before backup.")
            if isinstance(event, yaml.events.CollectionStartEvent):
                depth += 1
            elif isinstance(event, yaml.events.CollectionEndEvent):
                depth -= 1
            if depth > 32:
                raise rejected("Settings are too deeply nested. Review the source.")
        settings = yaml.load(text, Loader=Settings)
        if settings is None and all(not line.strip() or line.lstrip().startswith("#") for line in text.splitlines()):
            settings = {}
    except (yaml.YAMLError, ValueError, TypeError, OverflowError, RecursionError):
        raise rejected("Cannot safely read managed settings. Check for invalid fields, duplicate keys or aliases.") from None
    if not isinstance(settings, dict):
        raise rejected("Expected a managed settings mapping. Review the source before continuing.")
    clean, dropped = {}, []
    for section, values in settings.items():
        if section == "model" and isinstance(values, str):
            values = {"default": values}
        if section not in {"model", "agent", "display", "compression"} or not isinstance(values, dict):
            dropped.append(section)
            continue
        for key, value in values.items():
            field = section + "." + key
            allowed = (
                field in {"model.default", "model.provider"} and isinstance(value, str)
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,127}", value)
                and "://" not in value and ".." not in value
                or field == "model.api_mode" and value in ("chat_completions", "responses", "messages")
                or field in {"agent.max_turns", "model.max_tokens", "model.context_length"}
                and type(value) is int and 0 < value <= 2**24
                or field in {"model.temperature", "agent.temperature"} and type(value) in (int, float)
                and 0 <= value <= 2
                or field in {"display.show_reasoning", "display.compact", "compression.enabled"}
                and type(value) is bool
            )
            if allowed:
                clean.setdefault(section, {})[key] = value
            else:
                dropped.append(field)
    return json.dumps(clean, sort_keys=True, allow_nan=False).encode(), sorted(dropped)


def portable_policy(source, paths, profiles=(), *, folder_archive=False, directories=()):
    """Private planning input only. Recompute from verified paths on both sides of a transfer.

    'settings' requires typed rebuilding, never raw copying. 'hold' requires separate
    non-discoverable storage even when a folder archive is unpacked later.
    """
    from hcm import managed_runtime

    if source not in (*HOMES, "library", "safe") or (source in HOMES and folder_archive):
        raise rejected("Unknown portable data source. Review the four managed locations.")
    home = source in HOMES
    decisions, seen, batch, originals = {}, set(), [], []
    budget = 2

    def flush():
        nonlocal batch, originals
        if batch:
            for path, private in zip(originals, managed_runtime.private_path_batch(batch), strict=True):
                if private:
                    decisions[path] = "exclude"
            batch, originals = [], []

    for path in paths:
        if not isinstance(path, str) or len(seen) >= MAX_ENTRIES or len(path) > 4096:
            raise rejected("Invalid portable path or entry count. Review the source.")
        parts = path.split("/")
        if (len(parts) > 129 or any(p in ("", ".", "..") or len(os.fsencode(p)) > 255 for p in parts)
                or "\\" in path or any(ord(c) < 32 or 0xd800 <= ord(c) <= 0xdfff for c in path)):
            raise rejected("Unsafe portable path. Review the source before continuing.")
        key = unicodedata.normalize("NFC", path).casefold()
        if key in seen:
            raise rejected("Conflicting portable names. Resolve aliases before continuing.")
        seen.add(key)
        if home and parts[0].casefold() == "profiles" and len(parts) > 1:
            if (parts[0] != "profiles" or parts[1] == "default" or parts[1] not in profiles
                    or not managed_runtime.PROFILE_NAME.fullmatch(parts[1])):
                raise rejected("Unexpected managed profile. Rescan the verified profile inventory.")
            if len(parts) == 2:
                decisions[path] = "container"
                continue
            parts = parts[2:]
        relative = "/".join(parts)
        folded = relative.casefold().split("/")
        name = folded[-1]
        action = "warn"
        # Even dormant plugin content may contain credentials. Exclusion takes
        # precedence over holding, including on later folder restoration.
        if home and (folded[0] in {"cron", "plugins", "provider-plugins", "hooks", "providers", "mcp", "automations"}
                     or folded[:2] == ["runtime", "provider-plugins"]):
            action = "hold"
        if home and relative == "cron":
            action = "container"
        if home and relative == "cron/jobs.json":
            action = "pause"
        if home and len(folded) == 1 and name in {"config.yaml", "config.yml", "config.json"}:
            action = "exclude" if action == "hold" else "settings"
        if any(re.fullmatch(r"(?:\.env|\.op\.env|auth\.json|cookies?(?:\.json|\.sqlite)?|"
                            r"proxy_token|gateway_token|gateway\.token|pairing|\.netrc)(?:[.~_-].*)?", p)
               or p.endswith((".pem", ".p12", ".pfx"))
               or re.fullmatch(r"(?:\d{4}[-_.\d]*[-_.])?config(?:[-_.]\d[-_.\d]*)?\.(?:ya?ml|json)[.~_-].*", p)
               or re.fullmatch(r"(?:\d{4}[-_.\d]*[-_.]config|config[-_.]\d[-_.\d]*)\.(?:ya?ml|json)", p)
               for i, p in enumerate(folded)
               if home or i or p != "cookies" or parts[0] not in directories):
            action = "exclude"
        decisions[path] = action
        if not home and folded[0] in {"home", "backups"}:
            relative = "project/" + relative
        cost = len(json.dumps(relative)) + 2
        if len(batch) == 512 or budget + cost > 65536:
            flush()
            budget = 2
        batch.append(relative)
        originals.append(path)
        budget += cost
    flush()
    # A private directory match also removes descendants, irrespective of ZIP order.
    for path in decisions:
        parent = path
        while "/" in parent:
            parent = parent.rsplit("/", 1)[0]
            if decisions.get(parent) == "exclude":
                decisions[path] = "exclude"
                break
    return decisions


def portable_tree(source, root, profiles=()):
    """Classify all aliases together, before producing any archive or disclosure."""
    entries = describe_tree(root, portable=True)
    decisions = portable_policy(source, (entry["path"] for entry in entries if entry["path"]), profiles,
                                directories={item["path"] for item in entries if item["type"] == "directory"})
    by_path = {entry["path"]: entry for entry in entries}
    for entry in entries:
        path = entry["path"]
        if not path:
            continue
        if entry["type"] in ("same", "link"):
            target = entry["target"]
            if entry["type"] == "link":
                # Absolute system links in virtual environments are not
                # portable data. Never read their destinations.
                if target.startswith(("/usr/bin/", "/usr/lib/", "/bin/", "/lib/")) and not any(
                        p in ("", ".", "..") for p in target[1:].split("/")):
                    decisions[path] = "exclude"
                    continue
                if target.startswith("/") or any(p in ("", ".", "..") for p in target.split("/")):
                    raise rejected("A portable link is not a verified in-tree reference. Review its target.")
                target = path.rpartition("/")[0] + ("/" if "/" in path else "") + target
            if (by_path.get(target, {}).get("type") != "file"
                    or decisions[path] != "warn" or decisions.get(target) != "warn"):
                raise rejected("A link crosses a protected data boundary. Review the source links before backup.")
        if decisions[path] == "container" and entry["type"] != "directory":
            raise rejected("Invalid profile directory. Refresh the managed profile inventory.")
    # Private planning output has no digest or inode for excluded material.
    return [entry for entry in entries if not entry["path"] or decisions[entry["path"]] != "exclude"], decisions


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
        if name.endswith(".zip.review") and attached_review(path):
            continue
        if name.endswith(".zip.json") or name.startswith(".partial-"):
            if name.startswith(".partial-") or not os.path.lexists(path.with_suffix("")):
                result["unverified"] += 1
            continue
        found = ARCHIVE_NAME.fullmatch(name)
        if found:
            target = {"id": found[2], "name": name, "purpose": "uninstall" if found[1] == "hermes" else found[1]}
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
            if target["purpose"] == "portable":
                result.setdefault("portable", []).append(entry)
            elif target["purpose"] == "update":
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


class StorageUsage:
    """Logical bytes across one scan. Assign shared files to the first category seen."""

    def __init__(self):
        self.seen = {}
        self.shared = set()
        self.categories = {}
        self.incomplete = set()

    def count(self, category, info):
        key = info.st_dev, info.st_ino
        if key in self.seen:
            if self.seen[key] != info.st_size:
                self.incomplete.add(category)
            return
        self.seen[key] = info.st_size
        if info.st_nlink > 1:
            self.shared.add(key)
        self.categories[category] = self.categories.get(category, 0) + info.st_size

    def scan(self, category, root, *, home=None):
        self.categories.setdefault(category, 0)

        def visit(fd, mount, depth):
            before = os.fstat(fd)
            if depth > 128 or mount_identity(fd) != mount:
                self.incomplete.add(category)
                return
            with os.scandir(fd) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISDIR(info.st_mode):
                            with descriptor(entry.name, DIRECTORY, fd) as child:
                                visit(child, mount, depth + 1)
                        elif (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
                              or stale_socket(fd, entry.name, info, home)):
                            with descriptor(entry.name, os.O_PATH | os.O_NOFOLLOW, fd) as child:
                                if mount_identity(child) != mount or signature(os.fstat(child)) != signature(info):
                                    self.incomplete.add(category)
                                    continue
                                self.count(category, info)
                        else:
                            self.incomplete.add(category)
                    except OSError:
                        self.incomplete.add(category)
            if signature(before) != signature(os.fstat(fd)):
                self.incomplete.add(category)

        try:
            with descriptor(root, DIRECTORY) as fd:
                visit(fd, mount_identity(fd), 0)
        except OSError:
            self.incomplete.add(category)

    def result(self):
        return {"logicalBytes": sum(self.categories.values()), "categories": self.categories,
                "sharedBytes": sum(self.seen[key] for key in self.shared), "reclaimableBytes": None,
                "lowerBound": bool(self.incomplete), "incomplete": sorted(self.incomplete)}


def snapshot_dispatch(directory, boundary):
    """Only display selections authenticated by the snapshot's protected policy hashes."""
    from hcm.managed_runtime import POLICY, ROLES, PROFILE_NAME

    selections = {}
    for role in ROLES:
        try:
            with descriptor(directory / "installation", DIRECTORY) as root, descriptor(
                    role + "-config.yaml", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, root) as source:
                if not stat.S_ISREG(os.fstat(source).st_mode):
                    continue
                data = os.read(source, 1024 * 1024 + 1)
            if hashlib.sha256(data).hexdigest() != boundary["files"][str(POLICY / role / "config.yaml")]:
                continue
            names = json.loads(data)["kanban"]["dispatch_profiles"]
            if (isinstance(names, list) and len(names) <= 500 and
                    all(isinstance(n, str) and PROFILE_NAME.fullmatch(n) for n in names) and len(set(names)) == len(names)):
                selections[role] = names
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return selections


def inspect_backups(state, usage, boundary, runtimes, volume_keys, units):
    """Read every payload before reporting integrity. No entry grants permission to delete."""
    parent = state / "backups"
    items = []
    if not os.path.lexists(parent):
        return items
    for path in sorted(private_directory(parent).iterdir()):
        name = path.name
        match = ARCHIVE_NAME.fullmatch(name)
        category = "unknown"
        try:
            if ARCHIVE_ID.fullmatch(name):
                record = backup_record(state, name)
                digests = record["digests"]
                if (set(digests) != {*volume_keys, "installation"}
                        or set(os.listdir(path)) != {*digests, "complete.json"}
                        or any(tree_digest(path / key) != digest for key, digest in digests.items())):
                    raise ValueError("Changed snapshot")
                supported = compatible(record["boundary"], boundary, units)
                category = "snapshot"
                subtotal = StorageUsage()
                subtotal.scan(category, path)
                items.append({"id": name, "kind": category, "created": int(path.stat().st_mtime),
                              "size": subtotal.categories[category],
                              "compatible": supported, "dispatch": snapshot_dispatch(path, record["boundary"])})
            elif match and match[1] == "portable":
                binding = {key: boundary[key] for key in ("owner", "installation")}
                with checked_portable(state, match[2], binding) as (_, record, _, _):
                    category = "portable"
                    items.append({"id": match[2], "kind": category, "created": record["created"],
                                  "compatible": True, "size": record["size"], "digest": record["digest"]})
            elif match:
                purpose = "update" if match[1] == "update" else "uninstall"
                target = {"id": match[2], "name": name, "purpose": purpose}
                record = archive_record(state, target)
                with open_archive(path, record) as (archive, manifest):
                    check_members(archive, manifest)
                supported = (record["installation"] == boundary["installation"] and
                             record["owner"] == boundary["owner"] and record["runtime"] in runtimes and
                             record["format"] == ARCHIVE_FORMAT)
                category = "temporary" if purpose == "update" else "uninstall"
                items.append({"id": match[2], "kind": category, "created": record["created"],
                              "compatible": supported, "size": record["size"], "digest": record["digest"]})
            elif name.endswith(".zip.review") and attached_review(path):
                category = "records"
            elif (name.endswith(".zip.json") and ARCHIVE_NAME.fullmatch(name[:-5])
                  and os.path.lexists(path.with_suffix("")) and stat.S_ISREG(path.lstat().st_mode)):
                category = "records"
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
            category = "unknown"
        if category == "unknown":
            usage.incomplete.add(category)
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            usage.scan(category, path)
        elif stat.S_ISREG(info.st_mode):
            usage.count(category, info)
        else:
            usage.incomplete.add(category)
    return items


PORTABLE_SOURCES = (*HOMES, "library", "safe")
MANIFEST_LIMIT = 32 * 1024**2
RECEIPT_LIMIT = 512 * 1024


def loss_summary(rows):
    excluded = {}
    for path, action in rows.items():
        if isinstance(action, dict):
            yield path, action
        elif action == "exclude":
            root = path
            while "/" in root and rows.get(root.rpartition("/")[0]) == "exclude":
                root = root.rpartition("/")[0]
            excluded[root] = excluded.get(root, 0) + 1
    for root, count in excluded.items():
        yield root, "exclude" if count == 1 else {"excluded": count}


def review_inventory(path, record):
    if "review" not in record:
        return record.get("losses", {})
    with descriptor(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW) as fd:
        info = os.fstat(fd)
        if (info.st_uid != os.geteuid() or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > MANIFEST_LIMIT):
            raise rejected("Unsafe private review inventory.")
        body = os.read(fd, info.st_size + 1)
    if hashlib.sha256(body).hexdigest() != record["review"]:
        raise rejected("The private review inventory changed.")
    return json.loads(body)


def attached_review(path):
    name = path.name.removesuffix(".review")
    if not name.startswith("portable-") or not ARCHIVE_NAME.fullmatch(name):
        return False
    try:
        record = private_record(path.with_suffix(".json"))
        return ("review" in record and record["name"] == name and path.with_suffix("").exists()
                and isinstance(review_inventory(path, record), dict))
    except (OSError, KeyError, ValueError, TypeError):
        return False



def portable_header():
    from hcm import managed_runtime
    header = {"kind": "hcm-portable", "format": 1, "layout": 1, "runtime": managed_runtime.IMAGE}
    managed_runtime.portable_header(header)
    return header


def portable_folders(stores, profiles, assignments):
    from hcm import managed_folders
    folders = {}
    for store, role in managed_folders.ROLES.items():
        files = stores[store]
        known = managed_folders.bindings(assignments, role)
        actual = set(os.listdir(files.root))
        if set(known) - actual:
            raise rejected("A recorded folder is missing. Resolve its assignment before backup.")
        folders[store] = {}
        for name in sorted(actual):
            info = os.stat(name, dir_fd=files.root, follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode):
                if name in known or name in profiles[role]:
                    raise rejected("A managed folder has changed type. Review assignments before backup.")
                continue
            status = managed_folders.classify(files, name, profiles[role], known)
            if status == "review":
                raise rejected("Resolve the uncertain profile folder in File Browser before backup.")
            folders[store][name] = status
    return folders


def portable_plan(roots, profiles, folders, held=None):
    """The disclosure is private. Only the manifest and admitted bytes belong in the ZIP."""
    from hcm import managed_folders
    if set(roots) != set(PORTABLE_SOURCES) or len({tuple(identity(p)[:2]) for p in roots.values()}) != 4:
        raise rejected("Verify four distinct source directories before backup.")
    trees, disclosure = {}, {}
    for source in PORTABLE_SOURCES:
        names = profiles[source.split("-")[0]] if source in HOMES else ()
        entries, decisions = portable_tree(source, roots[source], names)
        disclosure[source] = decisions
        tree = trees[source] = []
        with descriptor(roots[source], DIRECTORY) as root:
            for item in entries:
                path, kind = item["path"], item["type"]
                entry = {"path": path, "type": kind, "mtime": item["mtime"], "mode": item["mode"] & 0o700}
                if kind in {"link", "same"}:
                    entry["target"] = item["target"]
                if kind == "file":
                    entry.update(size=item["size"], sha256=item["sha256"])
                    if decisions[path] == "settings":
                        with portable_file(root, path) as stream:
                            clean, dropped = portable_settings(stream.read(512 * 1024 + 1))
                        entry.update(size=len(clean), sha256=hashlib.sha256(clean).hexdigest())
                        decisions[path] = {"dropped": dropped}
                tree.append(entry)
    from hcm import managed_folders
    for store, role in managed_folders.ROLES.items():
        admitted = {row["path"] for row in trees[store] if row["type"] == "directory"
                    and row["path"] and "/" not in row["path"]}
        check_assignments(folders[store], admitted, profiles[role])
    manifest = {**portable_header(), "trees": trees, "folders": folders, "private": []}
    if held is not None:
        versions = {}
        for prefix, origin in held_origins(held):
            entries = describe_tree(origin, portable=True)
            if len(entries) == 1:
                continue
            tree = [{key: item[key] for key in ("path", "type", "mtime", "mode", "size", "sha256") if key in item}
                    for item in entries]
            for entry in tree:
                entry["mode"] &= 0o700
            disclosure[prefix] = validate_inactive(prefix, tree)
            versions[prefix] = tree
        if versions:
            manifest.update(format=2, inactive=versions)
    return manifest, disclosure


def held_origins(held):
    """Give each previous generation a separate namespace. Never overlay two copies."""
    entries = set(os.listdir(private_directory(held)))
    previous = sorted(entries - set(PORTABLE_SOURCES))
    for group in previous:
        if not re.fullmatch("v[0-9]{8}", group):
            raise rejected("Unexpected inactive generation. Preserve the original backup.")
        parent = private_directory(held / group)
        for source in sorted(os.listdir(parent)):
            if source not in PORTABLE_SOURCES:
                raise rejected("Unknown inactive store. Review the original installation.")
            yield group + "/" + source, private_directory(parent / source)
    group = "v%08d" % (1 + max((int(name[1:]) for name in previous), default=0))
    for source in PORTABLE_SOURCES:
        yield group + "/" + source, private_directory(held / source)


def validate_inactive(prefix, tree):
    parts = prefix.split("/")
    if (len(parts) != 2 or not re.fullmatch("v[0-9]{8}", parts[0]) or parts[1] not in PORTABLE_SOURCES
            or len(tree) < 2 or any(item["type"] not in {"file", "directory"} for item in tree)):
        raise rejected("Unrecognised inactive origin or member. Preserve the original backup.")
    policy, _ = validate_tree(parts[1], tree)
    if "settings" in policy.values():
        raise rejected("Unexpected settings in inactive storage. Review the original installation.")
    return dict.fromkeys(policy, "inactive")


@contextmanager
def portable_file(root, path):
    *parents, name = path.split("/")
    with walk(root, parents) as folder, descriptor(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, folder) as fd:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or mount_identity(fd) != mount_identity(root):
            raise rejected("A portable source changed type or mount. Review again.")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            yield stream
        if signature(before) != signature(os.fstat(fd)):
            raise rejected("A portable source changed. Review again.")


def portable_zip(output, roots, profiles, stores, assignments, scratch, held=None):
    from hcm import managed_folders
    folders = portable_folders(stores, profiles, assignments)
    manifest, disclosure = portable_plan(roots, profiles, folders, held)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for source, tree in manifest["trees"].items():
            with descriptor(roots[source], DIRECTORY) as root:
                for i, item in enumerate(tree):
                    if item["type"] != "file":
                        continue
                    path = item["path"]
                    with portable_file(root, path) as stream, \
                            archive.open(f"{source}/{i:08d}", "w", force_zip64=True) as dst:
                        if isinstance(disclosure[source][path], dict):
                            dst.write(portable_settings(stream.read(512 * 1024 + 1))[0])
                        else:
                            shutil.copyfileobj(stream, dst, 1024 * 1024)
        if "inactive" in manifest:
            for prefix, origin in held_origins(held):
                with descriptor(origin, DIRECTORY) as base:
                    for i, item in enumerate(manifest["inactive"].get(prefix, [])):
                        if item["type"] == "file":
                            with portable_file(base, item["path"]) as stream, archive.open(
                                    f"{prefix}/{i:08d}", "w", force_zip64=True) as dst:
                                shutil.copyfileobj(stream, dst, 1024 * 1024)
        for store in managed_folders.ROLES:
            files = stores[store]
            for identifier in sorted(os.listdir(files.staging)):
                with managed_folders.portable_folder(files, store, identifier, scratch) as (stream, item, decisions):
                    number = len(manifest["private"])
                    with archive.open(f"private/{number:08d}", "w", force_zip64=True) as dst:
                        shutil.copyfileobj(stream, dst, 1024 * 1024)
                    disclosure[store + "/" + item["id"]] = decisions
                    manifest["private"].append(item)
        encoded = json.dumps(manifest, sort_keys=True, allow_nan=False).encode()
        if len(encoded) > MANIFEST_LIMIT:
            raise rejected("Portable inventory exceeds the supported manifest limit.")
        archive.writestr("manifest.json", encoded)
    return manifest, disclosure


def bounded_zip(stream, count_limit):
    """Bound central-directory allocation before ZipFile constructs its member list."""
    import struct
    size = stream.seek(0, os.SEEK_END)
    if size < 22:
        raise rejected("The portable ZIP is truncated.")
    stream.seek(-22, os.SEEK_END)
    magic, disk, start, here, count, length, offset, comment = struct.unpack("<4s4H2IH", stream.read(22))
    if magic != b"PK\x05\x06" or disk or start or comment or count != here:
        raise rejected("Expected one ZIP without split disks or comments.")
    end = size - 22
    if count == 65535 or offset == 0xffffffff or length == 0xffffffff:
        if end < 76:
            raise rejected("Invalid ZIP64 directory.")
        stream.seek(end - 76)
        record = struct.unpack("<4sQ2H2I4Q", stream.read(56))
        locator = struct.unpack("<4sIQI", stream.read(20))
        if (record[:2] != (b"PK\x06\x06", 44) or record[4:6] != (0, 0) or record[6] != record[7]
                or locator != (b"PK\x06\x07", 0, end - 76, 1)):
            raise rejected("Unsupported ZIP64 layout.")
        count, length, offset = record[7:]
        end -= 76
    if count > count_limit or length > 64 * 1024**2 or offset + length != end:
        raise rejected("Unsupported ZIP directory size or offset.")
    stream.seek(offset)
    for _ in range(count):
        header = stream.read(46)
        if len(header) != 46 or header[:4] != b"PK\x01\x02":
            raise rejected("Malformed ZIP directory.")
        name, extra, note = struct.unpack_from("<3H", header, 28)
        if not 0 < name <= 4096 or extra > 64 or note:
            raise rejected("Unexpected ZIP metadata.")
        stream.seek(name + extra, os.SEEK_CUR)
    if stream.tell() != end:
        raise rejected("Unexpected extra ZIP entries.")
    stream.seek(0)
    return zipfile.ZipFile(stream)


def validate_tree(source, tree):
    if not isinstance(tree, list) or not tree or len(tree) > MAX_ENTRIES:
        raise rejected("Invalid portable tree size.")
    known = {}
    for index, item in enumerate(tree):
        kind, path = item["type"], item["path"]
        fields = {"file": {"size", "sha256"}, "directory": set(), "link": {"target"}, "same": {"target"}}
        if (kind not in fields or set(item) != {"type", "path", "mode", "mtime"} | fields[kind]
                or not isinstance(path, str) or path in known or (index == 0) != (path == "")
                or not index and kind != "directory" or index and known.get(path.rpartition("/")[0]) != "directory"
                or type(item["mode"]) is not int or item["mode"] & ~0o700
                or type(item["mtime"]) is not int or not -(2**63) < item["mtime"] < 2**63):
            raise rejected("Unsupported portable entry, attributes or parent.")
        known[path] = kind
    profiles = {path.split("/")[1] for path, kind in known.items()
                if path.startswith("profiles/") and path.count("/") == 1 and kind == "directory"}
    decisions = portable_policy(source, list(known)[1:], profiles,
                                directories={path for path, kind in known.items() if kind == "directory"})
    if any((action == "pause" and known[path] != "file") or
           (action == "container" and known[path] != "directory") for path, action in decisions.items()):
        raise rejected("Invalid profile or scheduler store. Review the backup source.")
    if "exclude" in decisions.values():
        raise rejected("The incoming ZIP includes protected data. Create a filtered backup.")
    for item in tree:
        if item["type"] not in {"same", "link"}:
            continue
        path, target = item["path"], item["target"]
        if item["type"] == "link":
            target = path.rpartition("/")[0] + ("/" if "/" in path else "") + target
        if known.get(target) != "file" or decisions.get(target) != "warn" or decisions[path] != "warn":
            raise rejected("A portable link leaves its approved tree.")
    return decisions, profiles | {"default"}


def check_assignments(folders, actual_dirs, profiles):
    if not isinstance(folders, dict) or set(folders) != actual_dirs:
        raise rejected("Portable folder assignments differ from the store.")
    for name, status in folders.items():
        if (status not in {"active", "retained", "unassigned"}
                or (name in profiles) != (status == "active")):
            raise rejected("A portable folder belongs to a different profile.")


def check_portable(stream, scratch, byte_limit):
    """Re-evaluate the entire source, even for a local ZIP with a receipt."""
    from hcm import managed_runtime, managed_folders
    from hcm.store_files import MAX_MOVED_ENTRIES, MAX_ARCHIVE
    import tempfile

    try:
        with bounded_zip(stream, MAX_ENTRIES + 1) as archive:
            members = archive.infolist()
            actual = {item.filename for item in members}
            if (len(actual) != len(members) or any(item.filename != item.orig_filename or item.flag_bits & 1
                    or item.compress_type not in (0, 8) or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
                    for item in members) or archive.getinfo("manifest.json").file_size > MANIFEST_LIMIT):
                raise rejected("Duplicate, unsupported or oversized archive entries.")
            manifest = json.loads(archive.read("manifest.json"), object_pairs_hook=unique_fields)
            managed_runtime.portable_header(manifest)
            fields = {*portable_header(), "trees", "folders", "private"}
            if manifest["format"] == 2:
                fields.add("inactive")
                if not isinstance(manifest.get("inactive"), dict) or not manifest["inactive"]:
                    raise rejected("Missing inactive generation inventory.")
            if (set(manifest) != fields
                    or set(manifest["trees"]) != set(PORTABLE_SOURCES)
                    or set(manifest["folders"]) != set(managed_folders.ROLES)
                    or not isinstance(manifest["private"], list)):
                raise rejected("The four portable sources or folder mappings are incomplete.")
            expected = {"manifest.json"}
            disclosure, profiles, ids = {}, {}, set()
            count = 0

            def payload(name, entry):
                nonlocal byte_limit
                if (type(entry["size"]) is not int or not 0 <= entry["size"] <= byte_limit
                        or not re.fullmatch("[a-f0-9]{64}", entry["sha256"])
                        or archive.getinfo(name).file_size != entry["size"]):
                    raise rejected("A portable member exceeds the reviewed size or has invalid metadata.")
                byte_limit -= entry["size"]
                expected.add(name)
                return member_blocks(archive, name, entry)

            for source in PORTABLE_SOURCES:
                tree = manifest["trees"][source]
                decisions, names = validate_tree(source, tree)
                disclosure[source] = decisions
                count += len(tree)
                if source in HOMES:
                    profiles[source.split("-")[0]] = names
                else:
                    folders = manifest["folders"][source]
                    actual_dirs = {x["path"] for x in tree if x["type"] == "directory" and x["path"] and "/" not in x["path"]}
                    check_assignments(folders, actual_dirs, profiles[managed_folders.ROLES[source]])
                for i, item in enumerate(tree):
                    if item["type"] != "file":
                        continue
                    blocks = payload(f"{source}/{i:08d}", item)
                    if decisions[item["path"]] == "pause":
                        schedule_data(blocks, item)
                    elif decisions[item["path"]] == "settings":
                        if item["size"] > 512 * 1024:
                            raise rejected("Oversized portable settings.")
                        raw = b"".join(blocks)
                        if portable_settings(raw) != (raw, []):
                            raise rejected("Portable settings contain unsupported authority.")
                    else:
                        for _ in blocks:
                            pass

            for prefix, tree in manifest.get("inactive", {}).items():
                disclosure[prefix] = validate_inactive(prefix, tree)
                count += len(tree)
                for i, item in enumerate(tree):
                    if item["type"] == "file":
                        for _ in payload(f"{prefix}/{i:08d}", item):
                            pass

            for index, item in enumerate(manifest["private"]):
                store, identifier = item["store"], item["id"]
                match = managed_folders.ARCHIVE.fullmatch(identifier)
                if (set(item) != {"id", "store", "folder", "time", "size", "sha256"} or not match
                        or store not in managed_folders.ROLES or (store, identifier) in ids
                        or (match[1], int(match[2]), match[3]) != (item["folder"], item["time"], item["sha256"])
                        or item["size"] > MAX_ARCHIVE):
                    raise rejected("Invalid private folder archive identity.")
                ids.add((store, identifier))
                with tempfile.TemporaryFile(dir=scratch) as nested:
                    for block in payload(f"private/{index:08d}", item):
                        nested.write(block)
                    with bounded_zip(nested, MAX_MOVED_ENTRIES) as inner:
                        entries = managed_folders.checked_folder_members(identifier, inner)
                        count += len(entries)
                        byte_limit -= sum(entry.file_size for entry in entries)
                        if byte_limit < 0 or count > MAX_ENTRIES:
                            raise rejected("The expanded folder archive inventory exceeds the reviewed limits.")
                        paths = [entry.filename.removesuffix("/") for entry in entries]
                        decisions = portable_policy(store, paths, folder_archive=True, directories={
                            path for path, entry in zip(paths, entries, strict=True) if entry.is_dir()})
                        disclosure[store + "/" + identifier] = decisions
                        for entry, path in zip(entries, paths, strict=True):
                            if (decisions[path] == "exclude" or entry.extra or entry.comment
                                    or managed_folders.ARCHIVE.fullmatch(path.rsplit("/", 1)[-1])):
                                raise rejected("Untrusted private folder member.")
                            if decisions[path] == "settings" and not entry.is_dir():
                                if entry.file_size > 512 * 1024:
                                    raise rejected("Oversized private settings.")
                                raw = inner.read(entry)
                                if portable_settings(raw) != (raw, []):
                                    raise rejected("Unsafe private folder settings.")
            if count > MAX_ENTRIES or expected != actual:
                raise rejected("Unexpected portable member set.")
            return manifest, disclosure
    except BackupRejected:
        raise
    except (KeyError, TypeError, AttributeError, ValueError, EOFError, RecursionError, OverflowError,
            RuntimeError, zipfile.BadZipFile, zlib.error):
        raise rejected("Cannot verify this portable ZIP. Check the archive, required image and free space.") from None


def portable_record(state, identifier):
    if not isinstance(identifier, str) or not ARCHIVE_ID.fullmatch(identifier):
        raise rejected("Select a managed portable ID.")
    matches = [path for path in private_directory(state / "backups").glob(f"portable-*-{identifier}.zip")
               if ARCHIVE_NAME.fullmatch(path.name)]
    if len(matches) != 1:
        raise rejected("Rescan the portable inventory and select a single verified ZIP.")
    record = archive_record(state, {"name": matches[0].name, "purpose": "portable", "id": identifier})
    return matches[0], record


@contextmanager
def checked_portable(state, identifier, binding):
    path, record = portable_record(state, identifier)
    if any(record.get(k) != v for k, v in binding.items()):
        raise rejected("Check the portable backup's installation and owner.")
    with descriptor(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK) as fd:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size != record["size"]
                or file_identity(fd) != record["file"] or file_digest(fd) != record["digest"]):
            raise rejected("The portable backup changed. Review storage before continuing.")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            manifest, disclosure = check_portable(stream, state, shutil.disk_usage(state).free)
            if record["format"] != manifest["format"]:
                raise rejected("The portable format differs from the protected receipt. Review the selected backup.")
            stream.seek(0)
            for source, changes in review_inventory(path.with_suffix(".zip.review"), record).items():
                for relative, action in changes.items():
                    if action != "exclude" and not (isinstance(action, dict) and ("dropped" in action or "excluded" in action)):
                        raise rejected("Invalid private disclosure. Review the managed ZIP again.")
                    disclosure.setdefault(source, {})[relative] = action
            yield stream, record, manifest, disclosure
        if signature(info) != signature(os.fstat(fd)):
            raise rejected("The portable backup changed during use.")


def create_portable(state, binding, roots, profiles, stores, assignments, approve, held=None):
    """Build privately. Publish only reviewed bytes after rechecking the four source trees."""
    target = reserve_archive(state, "portable")
    final, receipt, partial = archive_paths(state, target)
    need = sum(tree_bytes(path) for path in roots.values()) + (tree_bytes(held) if held else 0)
    need += sum(os.stat(name, dir_fd=files.staging, follow_symlinks=False).st_size
                for files in (stores["library"], stores["safe"]) for name in os.listdir(files.staging))
    require_space([(state, need * 2 + MANIFEST_LIMIT)])
    published = False
    review = None
    handle = os.open(partial, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(handle, "w+b") as output:
            manifest, disclosure = portable_zip(output, roots, profiles, stores, assignments, state, held)
            output.flush()
            os.fsync(output.fileno())
            checked, _ = check_portable(output, state, shutil.disk_usage(state).free)
            if checked != manifest:
                raise rejected("The new ZIP did not match the source inventory.")
            record = {**binding, **target, "format": manifest["format"], "created": int(time.time()),
                      "size": os.fstat(output.fileno()).st_size, "file": file_identity(output.fileno()),
                      "digest": file_digest(output.fileno())}
            # The protected receipt retains exclusions that cannot be derived from the filtered ZIP.
            record["losses"] = {source: dict(loss_summary(rows)) for source, rows in disclosure.items()}
            if len(json.dumps(record, sort_keys=True).encode()) > RECEIPT_LIMIT:
                detail = record.pop("losses")
                body = json.dumps(detail, sort_keys=True, allow_nan=False).encode()
                if len(body) > MANIFEST_LIMIT:
                    raise rejected("Private disclosure exceeds the review inventory limit.")
                record["review"] = hashlib.sha256(body).hexdigest()
            if not approve(record, disclosure):
                raise rejected("Portable backup cancelled. No ZIP was published.")
            folders = portable_folders(stores, profiles, assignments)
            repeated, private = portable_plan(roots, profiles, folders, held)
            if (repeated.get("inactive") != manifest.get("inactive")
                    or repeated["trees"] != manifest["trees"] or folders != manifest["folders"]
                    or any(private[key] != disclosure[key] for key in PORTABLE_SOURCES)):
                raise rejected("A source changed after review. Start a new backup.")
            from hcm import managed_folders
            rebuilt = []
            for store in managed_folders.ROLES:
                files = stores[store]
                for name in sorted(os.listdir(files.staging)):
                    with managed_folders.portable_folder(files, store, name, state) as (_, item, decisions):
                        if decisions != disclosure.get(store + "/" + item["id"]):
                            raise rejected("A private archive changed. Review storage again.")
                        rebuilt.append(item)
            if rebuilt != manifest["private"] or file_digest(output.fileno()) != record["digest"]:
                raise rejected("The reviewed portable inventory changed. Create a new backup.")
        with descriptor(final.parent, DIRECTORY) as parent:
            atomic_rename(partial.name, final.name, parent, parent, 1)
            published = True
            os.fsync(parent)
        if "review" in record:
            target_review = receipt.with_suffix(".review")
            if os.path.lexists(target_review):
                raise rejected("The private review path is occupied.")
            review = target_review
            durable_record(review, detail)
        durable_record(receipt, record)
        return record
    except BaseException:
        partial.unlink(missing_ok=True)
        if published:
            final.unlink(missing_ok=True)
            receipt.unlink(missing_ok=True)
            if review:
                review.unlink(missing_ok=True)
        raise


def export_controls(source, manifest, output):
    """Repack verified regular hook/plugin members without extracting or enabling them."""
    total = 0
    with bounded_zip(source, MAX_ENTRIES + 1) as archive, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as result:
        trees = {**manifest["trees"], **manifest.get("inactive", {})}
        for origin, entries in trees.items():
            if origin.split("/")[-1] not in HOMES:
                continue
            for index, entry in enumerate(entries):
                if entry["type"] != "file":
                    continue
                path = entry["path"]
                parts = path.split("/")
                if parts[0] == "profiles":
                    parts = parts[2:]
                if not parts or (parts[0] not in {"hooks", "plugins", "provider-plugins"}
                                 and parts[:2] != ["runtime", "provider-plugins"]):
                    continue
                with result.open(origin + "/" + path, "w", force_zip64=True) as member:
                    for block in member_blocks(archive, f"{origin}/{index:08d}", entry):
                        member.write(block)
                total += 1
    if not total:
        raise rejected("No admissible hooks or plugins in this backup. Review the selected backup.")
    output.flush()
    output.seek(0)
    digest = hashlib.file_digest(output, "sha256").hexdigest()
    output.seek(0)
    return digest


def paused_schedules(data):
    """Transform the pinned scheduler store before publishing a generation."""
    try:
        store = json.loads(data.decode("utf-8"), object_pairs_hook=unique_fields)
        jobs = store["jobs"]
        if not isinstance(jobs, list):
            raise ValueError()
        seen = set()
        for job in jobs:
            identifier = job["id"]
            if (not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", identifier)
                    or identifier in seen or not isinstance(job["schedule"], dict)):
                raise ValueError()
            seen.add(identifier)
            job["enabled"] = False
            if job.get("state") != "completed":
                job.update(state="paused", paused_reason="Review this restored schedule in Desktop",
                           skip_missed_on_resume=True)
        return json.dumps(store, allow_nan=False).encode()
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        raise rejected("Cannot safely pause this schedule store. Review cron/jobs.json in Hermes before backup.") from None


def schedule_data(blocks, item):
    if item["size"] > 16 * 1024 * 1024:
        raise rejected("The schedule store exceeds the safe review limit. Review schedules before backup.")
    return paused_schedules(b"".join(blocks))


def stage_portable(stream, destination, stores, manifest, decisions):
    """Only write into a newly allocated, protected transaction directory.

    Imported IDs, UIDs, ACLs, modes and folder authority never become host authority.
    """
    from hcm import managed_folders, managed_runtime, publication
    from hcm.store_files import MAX_MOVED_ENTRIES

    private_directory(destination)
    if os.listdir(destination):
        raise rejected("Restore staging is not empty. Recover the prior transaction first.")
    roots = {key: destination / key for key in managed_runtime.VOLUMES}
    held = destination / "held"
    held.mkdir(mode=0o700)
    for path in roots.values():
        path.mkdir(mode=0o700)
    for store in managed_folders.ROLES:
        (roots[store] / ".staging").mkdir(mode=0o700)
        (roots[store] / "files").mkdir(mode=0o700)
    with bounded_zip(stream, MAX_ENTRIES + 1) as archive:
        for source, tree in manifest["trees"].items():
            home = source in HOMES
            base = roots[source] if home else roots[source] / "files"
            (held / source).mkdir(mode=0o700)
            os.chown(base, *managed_runtime.AGENT)
            for number, entry in enumerate(tree[1:], 1):
                path = entry["path"]
                action = decisions[source][path]
                if action == "exclude":
                    raise rejected("Protected data cannot be staged.")
                inactive = action == "hold"
                target = (held / source if inactive else base) / path
                if inactive:
                    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                kind = entry["type"]
                if kind == "directory":
                    target.mkdir(mode=0o700)
                elif kind == "file":
                    with target.open("xb") as output:
                        blocks = member_blocks(archive, f"{source}/{number:08d}", entry)
                        if action == "pause":
                            output.write(schedule_data(blocks, entry))
                        else:
                            for block in blocks:
                                output.write(block)
                        output.flush()
                        os.fchmod(output.fileno(), 0o600)
                        os.fsync(output.fileno())
                elif kind == "link":
                    os.symlink(entry["target"], target)
                elif kind == "same":
                    os.link(base / entry["target"], target, follow_symlinks=False)
                else:
                    raise rejected("Unsupported restore entry type.")
                if not inactive:
                    os.chown(target, *managed_runtime.AGENT, follow_symlinks=False)
                if kind != "directory":
                    os.utime(target, ns=(entry["mtime"], entry["mtime"]), follow_symlinks=False)
        for prefix, tree in manifest.get("inactive", {}).items():
            base = held / prefix
            base.parent.mkdir(mode=0o700, exist_ok=True)
            base.mkdir(mode=0o700)
            for i, item in enumerate(tree[1:], 1):
                target = base / item["path"]
                if item["type"] == "directory":
                    target.mkdir(mode=0o700)
                else:
                    with target.open("xb") as out:
                        os.fchmod(out.fileno(), 0o600)
                        for block in member_blocks(archive, f"{prefix}/{i:08d}", item):
                            out.write(block)
                        out.flush()
                        os.fsync(out.fileno())
                os.utime(target, ns=(item["mtime"], item["mtime"]))
        for index, item in enumerate(manifest["private"]):
            stage = roots[item["store"]] / ".staging"
            path = stage / item["id"]
            with path.open("x+b") as out:
                os.fchmod(out.fileno(), 0o600)
                for block in member_blocks(archive, f"private/{index:08d}", item):
                    out.write(block)
                out.flush()
                # Admit only the canonical rebuilt bytes, never hidden ZIP metadata.
                with bounded_zip(out, MAX_MOVED_ENTRIES) as inner, tempfile.TemporaryFile(dir=destination) as rebuilt:
                    entries = managed_folders.checked_folder_members(item["id"], inner)
                    with zipfile.ZipFile(rebuilt, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as clean:
                        for member in entries:
                            safe = zipfile.ZipInfo(member.filename)
                            if member.is_dir():
                                safe.external_attr = (stat.S_IFDIR | 0o700) << 16
                                clean.writestr(safe, b"")
                            else:
                                safe.external_attr = (stat.S_IFREG | 0o600) << 16
                                safe.compress_type = zipfile.ZIP_DEFLATED
                                with inner.open(member) as src, clean.open(safe, "w") as dst:
                                    shutil.copyfileobj(src, dst, 1024 * 1024)
                    if file_digest(rebuilt.fileno()) != item["sha256"]:
                        raise rejected("The private folder archive is not canonical. Rebuild it at the source.")
                os.fsync(out.fileno())
    for store, files in stores.items():
        if store not in managed_folders.ROLES:
            continue
        for name in os.listdir(files.staging):
            with managed_folders.verified_zip(files, name) as (existing, _):
                with zipfile.ZipFile(existing) as archive:
                    managed_folders.checked_folder_members(name, archive)
                saved = roots[store] / ".staging" / name
                if saved.exists():
                    with saved.open("rb") as previous:
                        if hashlib.file_digest(previous, "sha256").hexdigest() != managed_folders.ARCHIVE.fullmatch(name)[3]:
                            raise rejected("A destination private archive conflicts with the import.")
                    continue
                existing.seek(0)
                with saved.open("xb") as output:
                    os.fchmod(output.fileno(), 0o600)
                    shutil.copyfileobj(existing, output, 1024 * 1024)
                    output.flush()
                    os.fsync(output.fileno())
    for store, role in managed_folders.ROLES.items():
        named = roots[role + "-home"] / "profiles"
        names = {"default"}
        if named.exists():
            if not stat.S_ISDIR(named.lstat().st_mode):
                raise rejected("Invalid profile root. Check the source.")
            names.update(child.name for child in named.iterdir() if stat.S_ISDIR(child.lstat().st_mode))
        actual = {child.name for child in (roots[store] / "files").iterdir()
                  if stat.S_ISDIR(child.lstat().st_mode)}
        check_assignments(manifest["folders"][store], actual, names)
    publication.refresh(roots["library"] / "files", roots["copy"])
    for directory, folders, files in os.walk(roots["copy"]):
        os.chown(directory, *managed_runtime.AGENT)
        for name in files:
            os.chown(Path(directory) / name, *managed_runtime.AGENT, follow_symlinks=False)
    roots["copy"].chmod(0o755)
    return roots


def deletion_identity(path, *, home=None):
    """Bind review to the object and contents, including side records."""
    if stat.S_ISDIR(path.lstat().st_mode):
        size = StorageUsage()
        size.scan("target", path, home=home)
        if size.incomplete:
            raise rejected("Review unexpected objects before deleting this directory.")
        return {"directory": identity(path), "digest": tree_digest(path, home=home), "bytes": size.categories["target"]}
    with descriptor(path, os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY) as fd:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
            raise rejected("Unexpected deletion target. Preserve it for review.")
        return {"file": file_identity(fd), "digest": file_digest(fd), "bytes": info.st_size}


def permanent_inventory(state, boundary, runtimes, volume_keys, units):
    usage = StorageUsage()
    items = inspect_backups(state, usage, boundary, runtimes, volume_keys, units)
    if usage.incomplete or any(item["kind"] == "temporary" for item in items):
        raise rejected("Resolve incomplete or temporary backups before deleting anything.")
    parent = state / "backups"
    result = {}
    for item in items:
        key = item["id"]
        if key in result:
            raise rejected("Duplicate managed backup identity.")
        if item["kind"] == "snapshot":
            files = [parent / key]
            binding = backup_record(state, key)["boundary"]
        else:
            names = [p for p in parent.glob("*-" + key + ".zip") if ARCHIVE_NAME.fullmatch(p.name)]
            if len(names) != 1:
                raise rejected("The backup selection changed.")
            files = [names[0], names[0].with_suffix(".zip.json")]
            binding = private_record(files[1])
            if item["kind"] == "portable" and "review" in binding:
                files.append(files[1].with_suffix(".review"))
                review_inventory(files[-1], binding)
            if binding.get("file") != deletion_identity(files[0])["file"]:
                raise rejected("The backup file identity differs from its receipt.")
        if any(binding[k] != boundary[k] for k in ("owner", "installation")):
            raise rejected("A backup belongs to a different installation. Preserve it for review.")
        result[key] = {**item, "objects": {p.name: deletion_identity(p) for p in files}}
    return result


def retire_object(path, expected, *, interrupted=False):
    """Only a protected intent may resume removal of an already partially emptied tree."""
    if not os.path.lexists(path):
        if interrupted:
            return
        raise rejected("A deletion target disappeared. Review the current inventory.")
    with descriptor(path.parent, DIRECTORY) as parent:
        if "directory" in expected:
            if deletion_identity(path) != expected:
                raise rejected("The directory changed since review.")
            with descriptor(path.name, DIRECTORY, parent) as child:
                if file_identity(child) != expected["directory"]:
                    raise rejected("The directory was replaced. Preserve its contents.")
                delete_contents(child, mount_identity(parent))
            os.rmdir(path.name, dir_fd=parent)
        else:
            if deletion_identity(path) != expected:
                raise rejected("The reviewed file changed. Preserve it.")
            os.unlink(path.name, dir_fd=parent)
        os.fsync(parent)
    if os.path.lexists(path):
        raise rejected("Deletion could not be verified. Inspect recovery.")
