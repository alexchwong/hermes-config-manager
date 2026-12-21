"""Inspect stopped managed homes and edit only reviewed credential keys."""
import hashlib
import json
import hmac
import os
import re
import secrets
import stat

from hcm import managed_guard
from hcm.managed_runtime import AGENT, directory_identity as runtime_identity
from hcm.publication import descriptor, mount_identity
from hcm.store_files import DIRECTORY


ENV_LINE = re.compile(r"^[ \t]*(?:export[ \t]+)?([A-Za-z_][A-Za-z0-9_]*)[ \t]*=")
SINGLE_VALUE = re.compile(r"""^[ \t]*(?:"(?:\\.|[^"\\])*"|'[^']*'|[^'"\\#]*)(?:[ \t]+#.*)?[ \t]*$""")


def keys_in(text):
    return sorted({match[1] for line in text.splitlines() if (match := ENV_LINE.match(line))})


def remove_keys(contents, names):
    output = []
    found = set()
    for line in contents.splitlines(keepends=True):
        match = ENV_LINE.match(line)
        if not match:
            if line.strip() and not line.lstrip().startswith("#"):
                raise ValueError("The credential file contains a multiline or unsupported entry. Back up the file privately and check for multiline values or unsupported entries. Never share secret values.")
            output.append(line)
            continue
        value = line[match.end():].rstrip("\r\n")
        if not SINGLE_VALUE.fullmatch(value):
            raise ValueError("The credential file contains a multiline or unsupported entry. Back up the file privately and check for multiline values or unsupported entries. Never share secret values.")
        if match[1] in names:
            found.add(match[1])
        else:
            output.append(line)
    if found != names:
        raise ValueError("A selected credential key is absent from the profile. Refresh Agents and review the current profile and key names before confirming a new change.")
    return "".join(output)


def read_credentials(directory, name=".env"):
    try:
        with descriptor(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, directory) as source:
            found = os.fstat(source)
            if (not stat.S_ISREG(found.st_mode) or found.st_uid != AGENT[0] or found.st_nlink != 1
                    or found.st_size > 262144 or mount_identity(source) != mount_identity(directory)):
                raise PermissionError("The profile credential file cannot be verified. Keep the profile inactive and compare the private backup and current credential file before continuing.")
            raw = os.read(source, 262145)
            if len(raw) != found.st_size:
                raise ValueError("The credential file changed during inspection. Refresh Agents and review the current profile and key names before confirming a new change.")
            return raw.decode("utf-8")
    except FileNotFoundError:
        return ""


def profile_directory(runtime, root, role, name, identities):
    if name not in identities or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name):
        raise ValueError("The named profile is unavailable. Refresh Agents and review the current profile and key names before confirming a new change.")
    home = runtime.volume(root, role + "-home")
    path = home if name == "default" else home / "profiles" / name
    if path.resolve(strict=True) != path:
        raise PermissionError("The selected profile path changed. Refresh Agents and review the current profile and key names before confirming a new change.")
    return path


def personal_hint(runtime, root, role, identities, name):
    """Inspect key names only. Unknown formats must not affect launch."""
    try:
        path = profile_directory(runtime, root, role, name, identities)
        with descriptor(path, DIRECTORY) as directory:
            if runtime_identity(directory) != identities[name]:
                return None
            env = read_credentials(directory)
            config = read_credentials(directory, "config.yaml")
            if "HERMES_ENVIRONMENT_HINT" in keys_in(env):
                return True
            if config.lstrip().startswith("{"):
                return "environment_hint" in json.loads(config).get("agent", {})
            section = False
            for line in config.splitlines():
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                if not line.startswith(" "):
                    section = bool(re.fullmatch(r"""["']?agent["']?:\s*(?:#.*)?""", line))
                elif section and re.match(r""" +["']?environment_hint["']?\s*:""", line):
                    return True
            return None if "environment_hint" in config else False
    except (OSError, ValueError, AttributeError, TypeError, RuntimeError):
        return None


def review(runtime, root, role, identities, name, key):
    path = profile_directory(runtime, root, role, name, identities)
    with descriptor(path, DIRECTORY) as directory:
        contents = read_credentials(directory)
    names = keys_in(contents)
    if len(names) > 128 or any(len(item) > 128 for item in names):
        raise ValueError("The profile has too many credential entries. Review obsolete keys in the profile’s credential manager before retrying.")
    scope = managed_guard.reference([runtime.installation, role, name, identities[name], contents])
    reference = hmac.new(key.encode(), scope.encode(), hashlib.sha256).hexdigest()
    return {"name": name, "keys": names, "reference": reference}


def clear(runtime, root, role, name, key, reviewed, selected):
    identities = runtime.profiles(root, role)
    path = profile_directory(runtime, root, role, name, identities)
    with descriptor(path, DIRECTORY) as directory:
        before = read_credentials(directory)
        if review(runtime, root, role, identities, name, key)["reference"] != reviewed:
            raise ValueError("Review the changed credential file.")
        if not selected or not all(isinstance(item, str) for item in selected):
            raise ValueError("Select credentials to remove.")
        updated = remove_keys(before, set(selected))
        temporary = ".hcm-" + secrets.token_hex(16)
        with descriptor(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, directory) as handle:
            try:
                with os.fdopen(handle, "wb", closefd=False) as output:
                    output.write(updated.encode())
                    output.flush()
                os.fchown(handle, *AGENT)
                os.fchmod(handle, 0o600)
                os.fsync(handle)
                if read_credentials(directory) != before:
                    raise ValueError("The credential file changed before replacement. Refresh Agents and review the current profile and key names before confirming a new change.")
                os.replace(temporary, ".env", src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
            finally:
                try:
                    os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass
        if read_credentials(directory) != updated:
            raise ValueError("The credential edit could not be verified. Keep the profile inactive and compare the private backup and current credential file before continuing.")


def removable(runtime, root, role, identities, name, expected, allowed):
    if name == "default" or name in allowed:
        raise ValueError("Keep the default profile and remove other profiles from dispatch before deletion.")
    path = profile_directory(runtime, root, role, name, identities)
    return path, managed_guard.reference([expected, role, name, identities[name], "remove"])


def remove(runtime, root, role, name, expected, allowed, reviewed, backup):
    import shutil
    from hcm.managed_backup import tree_digest
    identities = runtime.profiles(root, role)
    path, reference = removable(runtime, root, role, identities, name, expected, allowed)
    if reviewed != reference or not shutil.rmtree.avoids_symlink_attacks:
        raise ValueError("The profile identity changed or safe removal is unavailable. Preserve the profile and create a fresh verified backup before considering removal.")
    stored = backup / (role + "-home") / "profiles" / name
    if tree_digest(path) != tree_digest(stored):
        raise ValueError("The private profile backup no longer matches. Preserve the profile and create a fresh verified backup before considering removal.")
    with descriptor(path.parent, DIRECTORY) as parent:
        with descriptor(name, DIRECTORY, parent) as target:
            if os.fstat(target).st_ino != identities[name][1]:
                raise ValueError("The profile changed before removal. Refresh Agents and review the current profile and key names before confirming a new change.")
        shutil.rmtree(name, dir_fd=parent)
        os.fsync(parent)
