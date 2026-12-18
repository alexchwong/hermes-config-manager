"""System-owned service entry point for the two provisioned Hermes environments."""
import argparse
from contextlib import ExitStack
import fcntl
import hashlib
from pathlib import Path
import json
import os
import pwd
import secrets
import socket
import stat
import subprocess
import sys
import tempfile

# This entry point is invoked with Python isolated mode. Imports resolve from
# the reviewed source during bootstrap and from the protected copy after install.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hcm import managed_profiles, managed_inference, managed_backup, managed_files, managed_runtime, managed_guard
from hcm.publication import descriptor, exchange
from hcm.store_files import DIRECTORY


SERVICE = "hermes-config-manager.service"
SYSTEMD = "/usr/bin/systemctl"
CODE = Path("/usr/local/lib/hermes-config-manager")
STATE = Path("/var/lib/hermes-config-manager")
CONFIG = STATE / "owner.json"
UNIT_PATH = Path("/etc/systemd/system") / SERVICE
MODULES = ("managed_service", "managed_profiles", "managed_backup", "managed_guard", "managed_inference", "model_channel", "managed_runtime", "managed_files", "protected_engine", "publication", "store_files")
UNIT = f"""[Unit]
Description=Protected Hermes Config Manager
Requires=docker.service
After=docker.service

[Service]
Type=notify
TimeoutStartSec=180
ExecStart=/usr/bin/python3 -I {CODE}/hcm/managed_service.py serve
StateDirectory=hermes-config-manager
StateDirectoryMode=0700
RuntimeDirectory=hermes-config-manager
RuntimeDirectoryMode=0755
UMask=0077
NoNewPrivileges=yes
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths=/var/lib/docker
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_UNIX AF_NETLINK
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
"""


def installed_files():
    return [CONFIG, UNIT_PATH, *(managed_runtime.POLICY / role / "config.yaml" for role in managed_runtime.ROLES),
            *(CODE / "hcm" / (name + ".py") for name in MODULES)]


def owner_configuration():
    info = CONFIG.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid or stat.S_IMODE(info.st_mode) != 0o600:
        raise PermissionError("The protected installation identity could not be verified.")
    value = json.loads(CONFIG.read_text())
    if not isinstance(value, dict) or set(value) != {"owner", "installation", "key"}:
        raise ValueError("Invalid owner installation configuration.")
    return value


def root_directory(path, mode):
    path.mkdir(mode=mode, exist_ok=True)
    found = path.lstat()
    if (not stat.S_ISDIR(found.st_mode) or found.st_uid != 0
            or stat.S_IMODE(found.st_mode) != mode):
        raise PermissionError("The managed service path is already in use or has unsafe permissions.")


def publish_file(directory, name, data, mode, owner=(0, 0)):
    with tempfile.NamedTemporaryFile(dir=f"/proc/self/fd/{directory}", delete=False) as staged:
        try:
            staged.write(data)
            staged.flush()
            os.fchown(staged.fileno(), *owner)
            os.fchmod(staged.fileno(), mode)
            os.fsync(staged.fileno())
            staged_name = Path(staged.name).name
            try:
                previous = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            except FileNotFoundError:
                os.link(staged_name, name, src_dir_fd=directory, dst_dir_fd=directory)
            else:
                with os.fdopen(previous, "rb") as existing:
                    found = os.fstat(existing.fileno())
                    if (not stat.S_ISREG(found.st_mode) or found.st_uid != owner[0]
                            or stat.S_IMODE(found.st_mode) != mode or existing.read(len(data) + 1) != data):
                        raise PermissionError("An existing service file requires reviewed maintenance.")
            os.fsync(directory)
        finally:
            os.unlink(staged.name)


def install(owner_state):
    account = pwd.getpwuid(int(os.environ.get("SUDO_UID", "0")))
    if account.pw_uid <= 0:
        raise PermissionError("Run setup in the existing password-required terminal.")
    home = Path(account.pw_dir)
    if not owner_state.is_absolute() or not owner_state.is_relative_to(home) or owner_state == home:
        raise PermissionError("Use the owner's private HCM state directory inside their Linux home.")
    relative = owner_state.relative_to(home).parts
    if any(part in {"..", "."} for part in relative) or owner_state.resolve(strict=True) != owner_state:
        raise PermissionError("The owner state directory is not canonical.")
    managed_runtime.verify_daemon(account.pw_uid)
    if not UNIT_PATH.parent.is_dir() or STATE.parent.resolve(strict=True) != STATE.parent:
        raise PermissionError("The system service paths could not be verified.")

    with ExitStack() as stack:
        owner_dir = stack.enter_context(descriptor(home, DIRECTORY))
        for part in relative:
            owner_dir = stack.enter_context(descriptor(part, DIRECTORY, owner_dir))
        info = os.fstat(owner_dir)
        if info.st_uid != account.pw_uid or stat.S_IMODE(info.st_mode) != 0o700:
            raise PermissionError("The owner state directory is not private.")
        root_directory(STATE, 0o700)
        state = stack.enter_context(descriptor(STATE, DIRECTORY))
        fcntl.flock(state, fcntl.LOCK_EX | fcntl.LOCK_NB)
        root_directory(CODE, 0o755)
        root_directory(CODE / "hcm", 0o755)
        try:
            configuration = owner_configuration()
        except FileNotFoundError:
            configuration = {"owner": account.pw_uid, "installation": secrets.token_hex(16), "key": secrets.token_urlsafe(32)}
            publish_file(state, CONFIG.name, json.dumps(configuration).encode("utf-8"), 0o600)
        if configuration["owner"] != account.pw_uid:
            raise PermissionError("A different owner controls this managed installation.")

        runtime = managed_runtime.ManagedDocker(account.pw_uid, configuration["installation"])
        boundary = STATE / "boundary.json"
        if boundary.exists():
            managed_guard.Guard(runtime, STATE, installed_files()).check()
        managed_runtime.run_engine("image", "pull", managed_runtime.IMAGE, timeout=900)
        root_directory(managed_runtime.POLICY, 0o700)
        for role in managed_runtime.ROLES:
            path = managed_runtime.POLICY / role
            root_directory(path, 0o755)
            policy = managed_inference.policy(role, "unbound", {"default"}, [])
            if role == "cloud":
                del policy["model"]
            policy_dir = stack.enter_context(descriptor(path, DIRECTORY))
            if not boundary.exists():
                publish_file(policy_dir, "config.yaml", json.dumps(policy, sort_keys=True).encode(), 0o644)
        runtime.prepare()
        package = stack.enter_context(descriptor(CODE / "hcm", DIRECTORY))
        for module in MODULES:
            source = Path(__file__).with_name(module + ".py")
            publish_file(package, source.name, source.read_bytes(), 0o644)
        unit = stack.enter_context(descriptor(UNIT_PATH.parent, DIRECTORY))
        publish_file(unit, UNIT_PATH.name, UNIT.encode("utf-8"), 0o644)
        snapshot = managed_guard.inventory(runtime, installed_files())
        if boundary.exists():
            if snapshot != managed_guard.private_record(boundary):
                raise PermissionError("The previous installation changed during setup.")
        else:
            managed_guard.durable_record(boundary, snapshot)
        publish_file(owner_dir, managed_files.TOKEN_FILE, configuration["key"].encode("ascii"), 0o600,
                     (account.pw_uid, account.pw_gid))
    subprocess.run([SYSTEMD, "daemon-reload"], check=True, timeout=30)
    subprocess.run([SYSTEMD, "enable", "--now", SERVICE], check=True, timeout=190)
    subprocess.run([SYSTEMD, "is-active", "--quiet", SERVICE], check=True, timeout=15)


def dispatch_target(runtime, root, role, expected):
    if role not in managed_runtime.ROLES:
        raise ValueError("Unknown dispatch environment.")
    profiles = runtime.profiles(root, role)
    return profiles, managed_guard.reference([expected, role, profiles])


def dispatch_policy(runtime, root, role, reviewed, names, expected):
    profiles, identity = dispatch_target(runtime, root, role, expected)
    if reviewed != identity:
        raise PermissionError("Profile membership or the environment changed.")
    path = managed_runtime.POLICY / role / "config.yaml"
    current = json.loads(path.read_bytes())
    current["kanban"] = managed_inference.policy(role, "unbound", profiles, names)["kanban"]
    return path, current


def payload():
    return {name + ".py": Path(__file__).with_name(name + ".py").read_bytes() for name in MODULES}


def digests(contents):
    return {name: hashlib.sha256(raw).hexdigest() for name, raw in contents.items()}


def update_service(guard, saved, reviewed):
    """Swap only a compatible service package. Never migrate data implicitly."""
    contents = payload()
    hashes = digests(contents)
    if managed_guard.reference(hashes) != reviewed or UNIT_PATH.read_bytes() != UNIT.encode():
        raise PermissionError("Review the changed package or incompatible system unit.")
    previous = guard.expected
    changed = {str(CODE / "hcm" / name): digest for name, digest in hashes.items()}
    after = {**previous, "files": {**previous["files"], **changed}}
    if after == previous:
        raise ValueError("The verified service is already current.")
    journal = STATE / "pending-policy.json"
    if journal.exists():
        raise PermissionError("Interrupted maintenance requires recovery.")
    stage = Path(tempfile.mkdtemp(prefix=".service-", dir=CODE))
    with descriptor(stage, DIRECTORY) as target, descriptor(CODE, DIRECTORY) as parent:
        for name, data in contents.items():
            compile(data, name, "exec")
            publish_file(target, name, data, 0o644)
        os.fchmod(target, 0o755)
        os.fsync(target)
        guard.check()
        managed_guard.durable_record(journal, {"backup": saved.name, "package": stage.name, "reference": reviewed})
        exchange(stage.name, "hcm", parent)
        os.fsync(parent)
        try:
            if managed_guard.inventory(guard.runtime, guard.files) != after:
                raise PermissionError("The replacement service did not match its reviewed identity.")
            managed_guard.durable_record(STATE / "boundary.json", after)
        except Exception:
            if managed_guard.fingerprint([CODE / "hcm" / name for name in hashes]) == changed:
                exchange(stage.name, "hcm", parent)
                os.fsync(parent)
                guard.check()
                managed_guard.durable_record(STATE / "boundary.json", previous)
                journal.unlink()
            raise
        guard.expected = after
        guard.check()
        journal.unlink()
        with descriptor(STATE, DIRECTORY) as state:
            os.fsync(state)


def maintain(reviewed, role=None, names=None, credential_profile=None, remove_profile=None, recheck=False, update=None):
    account = pwd.getpwuid(int(os.environ.get("SUDO_UID", "0")))
    config = owner_configuration()
    if (account.pw_uid != config["owner"] or account.pw_uid == 0
            or (not update and Path(__file__).resolve() != CODE / "hcm/managed_service.py")):
        raise PermissionError("Only the installed service can perform reviewed maintenance.")
    runtime = managed_runtime.ManagedDocker(config["owner"], config["installation"])
    with descriptor(STATE, DIRECTORY) as state:
        fcntl.flock(state, fcntl.LOCK_EX | fcntl.LOCK_NB)
        guard = managed_guard.Guard(runtime, STATE, installed_files())
        if update:
            proposed = digests(payload())
            if (managed_guard.reference(proposed) != update or UNIT_PATH.read_bytes() != UNIT.encode()
                    or all(guard.expected["files"].get(str(CODE / "hcm" / name)) == digest
                           for name, digest in proposed.items())):
                raise ValueError("Package unchanged, incompatible or outside the approved review.")
        if recheck:
            managed_guard.review_incident(guard, reviewed)
            subprocess.run([SYSTEMD, "restart", SERVICE], check=True, timeout=190)
            return
        if role is not None:
            root = managed_runtime.verify_daemon(config["owner"])
            if remove_profile:
                identities = runtime.profiles(root, role)
                settings = json.loads((managed_runtime.POLICY / role / "config.yaml").read_bytes())
                allowed = settings["kanban"]["dispatch_profiles"]
                _, identity = managed_profiles.removable(runtime, root, role, identities, remove_profile, guard.expected, allowed)
                if reviewed != identity:
                    raise PermissionError("The selected profile changed.")
            elif credential_profile:
                identities = runtime.profiles(root, role)
                current = managed_profiles.review(runtime, root, role, identities, credential_profile, config["key"])
                if current["reference"] != reviewed or not names or set(names) - set(current["keys"]):
                    raise PermissionError("The selected credentials changed.")
            else:
                dispatch_policy(runtime, root, role, reviewed, names, guard.expected)
        elif managed_guard.reference(guard.expected) != reviewed:
            raise PermissionError("Review the changed installation before maintenance.")
        guard.check()
        worker = guard.copier(CODE)
        subprocess.run([SYSTEMD, "stop", SERVICE], check=True, timeout=190)
        if not managed_guard.halt([worker]):
            raise PermissionError("Could not quiesce the Library copier.")
        guard.check()
        root = managed_runtime.verify_daemon(config["owner"])
        roots = {key: runtime.volume(root, key) for key in managed_runtime.VOLUMES}
        with tempfile.TemporaryDirectory(dir=STATE) as directory:
            metadata = Path(directory)
            for path in [*installed_files(), STATE / "boundary.json", STATE / "profile-folders.json"]:
                if path.exists():
                    name = path.parent.name + "-config.yaml" if path.name == "config.yaml" else path.name
                    (metadata / name).write_bytes(path.read_bytes())
            saved = managed_backup.snapshot(STATE, {**roots, "installation": metadata}, guard.expected)
        guard.check()
        if update:
            update_service(guard, saved, update)
        elif remove_profile:
            journal = STATE / "pending-policy.json"
            if journal.exists():
                raise PermissionError("An interrupted change requires review.")
            managed_guard.durable_record(journal, {"role": role, "backup": saved.name, "reference": reviewed})
            managed_profiles.remove(runtime, root, role, remove_profile, guard.expected, allowed, reviewed, saved)
            guard.check()
            journal.unlink()
            os.fsync(state)
        elif credential_profile:
            managed_profiles.clear(runtime, root, role, credential_profile, config["key"], reviewed, names)
            guard.check()
        elif role is not None:
            path, policy = dispatch_policy(runtime, root, role, reviewed, names, guard.expected)
            journal = STATE / "pending-policy.json"
            if journal.exists():
                raise PermissionError("An interrupted policy update requires review.")
            managed_guard.durable_record(journal, {"role": role, "backup": saved.name, "reference": reviewed})
            managed_guard.durable_record(path, policy, 0o644)
            updated = managed_guard.inventory(runtime, installed_files())
            previous = guard.expected
            allowed = {**previous, "files": {**previous["files"], **managed_guard.fingerprint([path])}}
            if updated != allowed or json.loads(path.read_bytes()) != policy:
                raise PermissionError("The new dispatch policy could not be verified.")
            managed_guard.durable_record(STATE / "boundary.json", updated)
            guard.expected = updated
            guard.check()
            journal.unlink()
            os.fsync(state)
        subprocess.run([SYSTEMD, "start", SERVICE], check=True, timeout=190)


def serve():
    if Path(__file__).resolve() != CODE / "hcm/managed_service.py":
        raise PermissionError("Start the installed service copy through systemd.")
    if (STATE / "pending-policy.json").exists():
        raise PermissionError("Interrupted policy change. Preserve the verified backup for recovery.")
    configuration = owner_configuration()
    runtime = managed_runtime.ManagedDocker(configuration["owner"], configuration["installation"])
    guard = managed_guard.Guard(runtime, STATE, installed_files())
    journal = STATE / "profile-folders.json"
    try:
        with descriptor(journal, os.O_RDONLY | os.O_NOFOLLOW) as source:
            info = os.fstat(source)
            if info.st_uid or not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
                raise PermissionError("The protected profile journal is not private.")
            assignments = json.loads(os.read(source, 512 * 1024 + 1))
            if not isinstance(assignments, dict):
                raise ValueError("The protected profile journal is invalid.")
    except FileNotFoundError:
        assignments = {}
    folder_issue = False

    def remember(key, record):
        next_records = {**assignments, key: record}
        with tempfile.NamedTemporaryFile(dir=STATE, delete=False) as output:
            try:
                output.write(json.dumps(next_records).encode("utf-8"))
                output.flush()
                os.fsync(output.fileno())
                os.replace(output.name, journal)
                with descriptor(STATE, DIRECTORY) as state:
                    os.fsync(state)
            finally:
                Path(output.name).unlink(missing_ok=True)
        assignments[key] = record

    def supervise():
        nonlocal folder_issue
        guard.copier(CODE)
        try:
            runtime.assign_folders(remember, assignments)
            folder_issue = False
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            folder_issue = True

    def status():
        if guard.blocked:
            reason = "Possible prior exposure of both homes, the Library and Safe. Review credentials and restore the boundary before use."
            return {"incident": managed_guard.incident_reference(guard),
                    "environments": [{"environment": role, "profiles": [], "running": None,
                                      "ready": False, "reason": reason} for role in managed_runtime.ROLES]}
        guard.check()
        evidence = runtime.status()
        evidence["checkedAt"] = guard.checked
        evidence["reference"] = managed_guard.reference(guard.expected)
        evidence["folderIssue"] = folder_issue
        root = managed_runtime.verify_daemon(configuration["owner"])
        for row in evidence["environments"]:
            role = row["environment"]
            profiles, reference = dispatch_target(runtime, root, role, guard.expected)
            if sorted(profiles) != row["profiles"]:
                raise PermissionError("Profiles changed during the scan.")
            row["credentials"] = []
            for name in profiles:
                try:
                    entry = managed_profiles.review(runtime, root, role, profiles, name, configuration["key"])
                except (OSError, ValueError):
                    entry = {"name": name, "keys": None}
                if entry["keys"] != []:
                    row["credentials"].append(entry)
            row["dispatchReference"] = reference
            policy = json.loads((managed_runtime.POLICY / role / "config.yaml").read_bytes())
            row["dispatch"] = policy["kanban"]["dispatch_profiles"]
            row["removable"] = [
                {"name": name, "reference": managed_profiles.removable(
                    runtime, root, role, profiles, name, guard.expected, row["dispatch"])[1]}
                for name in profiles if name != "default" and name not in row["dispatch"]
            ]
        return evidence

    if not guard.blocked:
        guard.check()
    with runtime.stores() as stores:
        if not guard.blocked:
            for files in stores.values():
                files.discard_interrupted_uploads()

        def ensure_store(store):
            guard.check()
            runtime.files_preflight(store)
            with runtime.stores() as current:
                for new, old in ((current[store].root, stores[store].root),
                                 (current[store].staging, stores[store].staging)):
                    after, before = os.fstat(new), os.fstat(old)
                    if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
                        raise managed_runtime.RuntimeRefused("The protected store identity changed.")

        with managed_files.FileBroker(
            managed_files.CONTROL_SOCKET, configuration["owner"], configuration["key"], stores,
            ensure_store, runtime.stop_writers, managed_runtime.AGENT, status=status, supervise=supervise,
        ) as service:
            guard.revoke = service.revoke
            if guard.blocked:
                service.revoke()
            else:
                supervise()
            notification = os.environ.get("NOTIFY_SOCKET")
            if notification:
                with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as ready:
                    ready.connect("\0" + notification[1:] if notification.startswith("@") else notification)
                    ready.sendall(b"READY=1")
            service.serve_forever()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("install", "serve", "backup", "dispatch", "credentials", "remove-profile", "recheck", "update"))
    parser.add_argument("owner_state", nargs="?", type=Path)
    parser.add_argument("--environment", choices=tuple(managed_runtime.ROLES))
    parser.add_argument("--profiles")
    parser.add_argument("--profile")
    parser.add_argument("--keys")
    parser.add_argument("--digest")
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("The protected service operation requires the system installer.")
    try:
        if args.operation == "install" and args.owner_state is not None:
            install(args.owner_state)
        elif args.operation == "update" and args.owner_state and args.digest:
            maintain(str(args.owner_state), update=args.digest)
        elif args.operation == "recheck" and args.owner_state:
            maintain(str(args.owner_state), recheck=True)
        elif args.operation == "backup" and args.owner_state is not None:
            maintain(str(args.owner_state))
        elif args.operation == "dispatch" and args.owner_state and args.environment and args.profiles:
            maintain(str(args.owner_state), args.environment, json.loads(args.profiles))
        elif (args.operation == "credentials" and args.owner_state and args.environment
              and args.profile and args.keys):
            maintain(str(args.owner_state), args.environment, json.loads(args.keys), args.profile)
        elif args.operation == "remove-profile" and args.owner_state and args.environment and args.profile:
            maintain(str(args.owner_state), args.environment, remove_profile=args.profile)
        elif args.operation == "serve" and args.owner_state is None:
            serve()
        else:
            parser.error("Supply a private owner state directory only for installation.")
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
        raise SystemExit("The protected service could not be verified. Check the protected service and runtime state before retrying.")


if __name__ == "__main__":
    main()
