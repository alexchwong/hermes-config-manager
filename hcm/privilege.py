"""Closed privileged action list and terminal-only execution."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import signal
import shutil
import stat
import subprocess
import sys
import tempfile
import time

from hcm import protected_engine, ssh_setup
from hcm.ini import HARDENING, merge, observed_wsl_config
from hcm.workspace import private_directory

UPDATE_CLEANUP_EXIT = 45
SUDO = "/usr/bin/sudo"
STARTUP_NOTICE = ("Provider startup entries and Ollama cloud settings stay in place. Servers may run while HCM is closed. "
                  "To turn startup off first, cancel and open Configure Local Providers → Advanced → Provider startup.")
UNINSTALL_OPERATIONS = {"remove-managed", "resume-removal", "uninstall-update"}
UNCHANGED_REMOVALS = {"removal-unstarted", "removal-changed", "removal-blocked", "removal-holder", "storage-full", "setup-busy"}
PROVIDER_OPERATIONS = {"cloud-provider", "cloud-provider-online", "cloud-add-openrouter",
                       "cloud-select-default", "cloud-settings-recover", "cloud-approve-servers", "cloud-withdraw-servers"}
APT = "/usr/bin/apt-get"
DPKG = "/usr/bin/dpkg-query"
DPKG_REMOVE = ["/usr/bin/dpkg", "--remove", "--refuse-depends,depends-version,hold,remove-essential,remove-protected,remove-reinstreq"]
REMOVAL_TARGETS = {"remove-libatomic": "libatomic1", "remove-compiler": "build-essential", "ssh-remove": "openssh-server"}
DOCKER_REMOVAL_RETIRED = "HCM no longer removes or replaces Docker. Reload HCM and rescan Docker in Components."
DEFAULTS = (
    "env_reset, mail_badpass, secure_path=/usr/local/sbin\\:/usr/local/bin"
    "\\:/usr/sbin\\:/usr/bin\\:/sbin\\:/bin\\:/snap/bin, use_pty"
)
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
CLASSIC_PASSWORD_REQUIRED = "sudo: a password is required"
RUST_PASSWORD_REQUIRED = "sudo-rs: authentication failed: interaction required"
RUST_0213_PASSWORD_REQUIRED = "sudo: interactive authentication is required"


class PasswordlessPolicy(ValueError):
    """A sudo invocation succeeded immediately after clearing the ticket."""


def write_record(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        json.dump(value, output, sort_keys=True)
        output.flush()
        os.fsync(output.fileno())
    os.replace(output.name, path)


def progress(record, message, done=None, total=None):
    if record is None:
        return
    value = {"status": "pending", "message": message}
    if done is not None:
        value.update(bytesDone=done, bytesTotal=total)
    try:
        write_record(record, value)
    except OSError:
        # Telemetry must never interfere with installation or rollback.
        pass


def transfer_progress(record, message, total=None):
    next_update = 0

    def report(done):
        nonlocal next_update
        now = time.monotonic()
        if now >= next_update or done == total:
            progress(record, message, done, total)
            next_update = now + 1

    report(0)
    return report


def code_for(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


def destructive_step(action):
    return (action[0] in {"/usr/bin/rm", "/usr/bin/mv"}
            or action[:2] in (DPKG_REMOVE[:2], ["/usr/bin/snap", "remove"],
                              ["/usr/bin/loginctl", "disable-linger"]))


def with_sudo(actions, effect):
    policy = [[SUDO, "--version"], [SUDO, "-k"], [SUDO, "-n", "true"]]
    policy.extend([[SUDO, "-n", "-l", "--", *action] for action in actions])
    policy.extend([[SUDO, "-v"], [SUDO, "-n", "-ll"]])
    removals = [index for index, action in enumerate(actions) if destructive_step(action)]
    reauthenticate = removals[1:]
    arguments = []
    for index, action in enumerate(actions):
        if index in reauthenticate:
            arguments.extend([policy[0], policy[1], policy[2], policy[3 + index], *policy[-2:]])
        arguments.append([SUDO, "-n", "--", *action])
    if reauthenticate:
        effect += " Each additional destructive step requires fresh terminal authentication."
    return {"actions": actions, "diagnostics": policy, "reauthenticate": reauthenticate,
            "argv": [*arguments, [SUDO, "-k"]], "effect": effect}


def docker_plan():
    from hcm.discovery import docker_absence, docker_evidence

    evidence = docker_evidence()
    if docker_absence(evidence) != "absent":
        raise ValueError("Clean Docker absence could not be verified. Check Docker package, Snap and integration status in Components, then rescan.")
    result = with_sudo([[APT, "install", "-y", "--no-remove", "docker.io"]],
                       "Install Ubuntu’s docker.io package. Group membership and engine checks are separate.")
    return {**result, "kind": "docker"}


PACKAGE_REFRESH = {f"{verb}-{key}": (verb, package)
                   for verb in ("update", "reinstall")
                   for key, package in (("compiler", "build-essential"), ("libatomic", "libatomic1"),
                                        ("engine", "docker.io"), ("ssh", "openssh-server"))}


def prerequisite_plan(kind):
    if kind in PACKAGE_REFRESH:
        verb, package = PACKAGE_REFRESH[kind]
        installed = invoke([DPKG, "--show", "--showformat=${db:Status-Status} ${Version}", package], capture=True)
        status, _, version = installed.stdout.strip().partition(" ")
        if installed.returncode or status != "installed" or not version:
            raise ValueError(f"Install {package} before attempting to {verb} it.")
        flags = ["--reinstall", f"{package}={version}"] if verb == "reinstall" else ["--only-upgrade", package]
        args = ["install", "-y", "--no-remove", *flags]
        simulation = invoke([APT, "-s", *args], capture=True)
        changes = [line for line in simulation.stdout.splitlines() if line.startswith(("Inst ", "Remv ", "Purg "))]
        if simulation.returncode or any(not line.startswith("Inst " + package + " ") for line in changes):
            raise ValueError("The package manager cannot isolate this operation. Review dependencies in Ubuntu.")
        if not changes:
            raise ValueError(f"No {verb} is available for {package} from the current package lists. Run sudo apt update in Ubuntu, then rescan. Check your repositories if the package is still unavailable.")
        effect = f"{verb.capitalize()} {package} from Ubuntu package lists. Dependent services may restart."
        return {**with_sudo([[APT, *args]], effect), "kind": kind, "target": package, "changes": changes}

    if kind in {"remove-libatomic", "remove-compiler"}:
        package = REMOVAL_TARGETS[kind]
        owner_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        if kind == "remove-libatomic" and ((owner_home / ".local/bin/hermes").exists() or shutil.which("hermes")):
            raise ValueError("Remove the Hermes runtime before its libatomic prerequisite.")
        action = isolated_package_removal(package)
        return {**with_sudo([action], f"Remove only the selected {package} package."),
                "kind": kind, "target": action[-1]}
    names = {"libatomic": "libatomic1", "compiler": "build-essential", "bubblewrap": "bubblewrap", "xephyr": "xserver-xephyr",
             "nftables": "nftables"}
    if kind in names:
        name = names[kind]
        result = invoke([DPKG, "--show", "--showformat=${db:Status-Status}", name], capture=True)
        if result.returncode == 0 and result.stdout == "installed":
            raise ValueError(f"{name} is already installed. Rescan prerequisites instead of reinstalling it.")
        return {**with_sudo([[APT, "install", "-y", "--no-remove", name]], f"Install the {name} package."),
                "kind": kind, "target": name}
    owner = pwd.getpwuid(os.getuid()).pw_name
    if not re.fullmatch("[a-z_][a-z0-9_-]{0,31}", owner):
        raise ValueError("The current Linux account name is unsupported for this operation. Ask your administrator to review the Ubuntu account name.")
    if kind == "remove-linger":
        command = ["/usr/bin/loginctl", "show-user", "-p", "Linger", "--value", owner]
        linger = invoke(command, capture=True)
        if linger.returncode or linger.stdout.strip() != "yes":
            raise ValueError("Linger could not be verified as enabled. Check systemctl --user status and loginctl show-user $USER -p Linger in Ubuntu.")
        user_units = invoke(["/usr/bin/systemctl", "--user", "list-unit-files", "--state=enabled",
                            "--type=service,timer,socket", "--no-legend", "--no-pager"], capture=True)
        if user_units.returncode or len(user_units.stdout) > 8192:
            raise ValueError("The enabled user service dependencies could not be inventoried. Review systemctl --user list-unit-files --state=enabled before disabling linger.")
        units = [line.split()[0] for line in user_units.stdout.splitlines() if line.strip()]
        if not all(re.fullmatch(r"[A-Za-z0-9_.@:-]+\.(?:service|timer|socket)", name) for name in units):
            raise ValueError("An enabled user service could not be identified. Review systemctl --user list-unit-files --state=enabled before disabling linger.")
        message = "Disable user linger. Services relying on the user manager may stop at sign-out."
        if units:
            message += " Enabled user units: " + ", ".join(units) + "."
        return {**with_sudo([["/usr/bin/loginctl", "disable-linger", owner]], message),
                "kind": kind, "owner": owner}
    if kind == "linger":
        status = invoke(["/usr/bin/loginctl", "show-user", "-p", "Linger", "--value", owner], capture=True)
        if status.returncode or status.stdout.strip() not in {"yes", "no"}:
            raise ValueError("The running systemd session and current linger state must be verified. Check systemctl --user status and loginctl show-user $USER -p Linger in Ubuntu.")
        if status.stdout.strip() == "yes":
            raise ValueError("User service linger is already enabled. Rescan prerequisites to confirm its state.")
        return {**with_sudo([["/usr/bin/loginctl", "enable-linger", owner]],
                            "Allow systemd user services for this account to continue after logout."),
                "kind": kind, "owner": owner}
    raise ValueError("Unknown prerequisite. Refresh HCM and request a new preview.")


def wsl_plan(state, nonce):
    if "wsl2" not in os.uname().release.lower():
        raise ValueError("WSL hardening applies only when running in WSL2. Open HCM in the intended Ubuntu WSL2 distribution.")
    if not re.fullmatch("[a-f0-9]{32}", nonce):
        raise ValueError("Invalid WSL plan identifier. Refresh HCM and request a new preview.")
    config = Path("/etc/wsl.conf")
    original = observed_wsl_config(config)
    replacement = merge(original)
    if original == replacement:
        raise ValueError("The file already requests these settings. Verify effective state after a restart.")
    pending = Path(f"/etc/wsl.conf.hcm-pending-{nonce}")
    backup = Path(f"/etc/wsl.conf.hcm-backup-{nonce}")
    payload = state / f"wsl-input-{nonce}"
    if os.path.lexists(pending) or os.path.lexists(backup):
        raise ValueError("WSL configuration staging files already exist. Preserve the staging files and compare /etc/wsl.conf with the previous backup before continuing.")
    actions = []
    mode = "0644"
    if config.exists():
        info = config.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_gid != 0
                or stat.S_IMODE(info.st_mode) not in (0o600, 0o640, 0o644)):
            raise ValueError("The existing WSL config has unsupported ownership or permissions. Ask your administrator to verify the ownership and permissions of /etc/wsl.conf.")
        mode = f"{stat.S_IMODE(info.st_mode):04o}"
        actions.append(["/usr/bin/install", "-m", "0600", "--", str(config), str(backup)])
    actions.extend([["/usr/bin/install", "-m", mode, "--", str(payload), str(pending)],
                    ["/usr/bin/mv", "-T", "--", str(pending), str(config)]])
    return {**with_sudo(actions, "Enable systemd and disable drive automount and interop. Restart WSL from Windows afterward."),
            "kind": "wsl", "nonce": nonce,
            "target": str(config), "backup": str(backup) if config.exists() else None, "mode": mode,
            "settings": [f"[{section}] {key}={value}" for section, key, value in HARDENING],
            "original_hash": hashlib.sha256(original.encode()).hexdigest(),
            "result_hash": hashlib.sha256(replacement.encode()).hexdigest()}


def materialize_wsl(state, plan):
    if wsl_plan(state, plan["nonce"]) != plan:
        raise ValueError("WSL configuration changed. Review a new plan.")
    path = state / f"wsl-input-{plan['nonce']}"
    original = observed_wsl_config()
    if hashlib.sha256(original.encode()).hexdigest() != plan["original_hash"]:
        raise ValueError("WSL configuration changed while staging. Close other configuration editors and review a new WSL plan.")
    replacement = merge(original)
    if hashlib.sha256(replacement.encode()).hexdigest() != plan["result_hash"]:
        raise ValueError("WSL output changed while staging. Close other configuration editors and review a new WSL plan.")
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(replacement.encode())
        output.flush()
        os.fsync(output.fileno())
    return path


def ssh_plan(state, nonce, port=ssh_setup.PORT):
    if "wsl2" not in os.uname().release.lower():
        raise ValueError("Same-machine SSH setup is available only under WSL2. Open HCM in the intended Ubuntu WSL2 distribution.")
    owner, source, steps, check, recovery = ssh_setup.plan_parts(state, nonce, port)
    plan = with_sudo(steps, "Install a dedicated loopback-only, key-only WSL SSH service.")
    cleanup = [recovery, ["/usr/bin/rm", "--", str(ssh_setup.DROP_IN)]]
    plan["diagnostics"][3:3] = [[SUDO, "-n", "-l", "--", *action] for action in cleanup if action not in steps]
    plan["argv"][-1:-1] = [[SUDO, "-n", "--", *action] for action in cleanup]
    return {**plan, "kind": "ssh", "nonce": nonce, "user": owner, "source": str(source),
            "port": port, "configuration": ssh_setup.content(owner, port), "recovery": recovery, "cleanup": cleanup, "effective_check": check}


def materialize_ssh(plan):
    target = Path(plan["source"])
    descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(plan["configuration"].encode())
        output.flush()
        os.fsync(output.fileno())
    return target


def wsl_restore_plan(state, nonce, source_code=None):
    if "wsl2" not in os.uname().release.lower():
        raise ValueError("WSL restoration applies only inside WSL2. Open HCM in the intended Ubuntu WSL2 distribution.")
    if not isinstance(nonce, str) or not re.fullmatch("[a-f0-9]{32}", nonce):
        raise ValueError("Invalid WSL plan identifier. Refresh HCM and request a new preview.")
    candidates = []
    for path in state.glob("privilege-*.json"):
        if not re.fullmatch(r"privilege-[a-f0-9]{64}\.json", path.name):
            continue
        if source_code and path.name != f"privilege-{source_code}.json":
            continue
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            continue
        entry = json.loads(path.read_text())
        if entry.get("status") == "restart required" and entry.get("kind") == "wsl":
            candidates.append((info.st_mtime_ns, path.stem.removeprefix("privilege-"), entry))
    if not candidates:
        raise ValueError("No app-recorded WSL hardening change is available to restore. Review /etc/wsl.conf against your own pre-change backup.")
    _, prior_code, prior = max(candidates, key=lambda candidate: candidate[0])
    config = Path("/etc/wsl.conf")
    if not config.is_file() or config.is_symlink():
        raise ValueError("The managed WSL configuration is unavailable. Preserve the current files and have the original backup and its location verified before restoring.")
    current_hash = hashlib.sha256(observed_wsl_config().encode()).hexdigest()
    if current_hash != prior.get("result_hash"):
        raise ValueError("WSL configuration changed after setup. Review and restore it manually.")
    backup = prior.get("backup")
    original_hash = prior.get("original_hash")
    mode = prior.get("mode")
    backup_check = None
    if backup:
        if not re.fullmatch(r"/etc/wsl\.conf\.hcm-backup-[a-f0-9]{32}", backup):
            raise ValueError("Invalid managed backup path. Preserve the current files and have the original backup and its location verified before restoring.")
        info = Path(backup).lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_gid != 0
                or stat.S_IMODE(info.st_mode) != 0o600 or mode not in ("0600", "0640", "0644")
                or not isinstance(original_hash, str) or not re.fullmatch("[a-f0-9]{64}", original_hash)):
            raise ValueError("Managed backup metadata is outside the verified boundary. Preserve the current files and have the original backup and its location verified before restoring.")
        staging = Path(f"/etc/wsl.conf.hcm-restore-{nonce}")
        if os.path.lexists(staging):
            raise ValueError("WSL recovery staging file already exists. Preserve the staging files and compare /etc/wsl.conf with the previous backup before continuing.")
        backup_check = ["/usr/bin/sha256sum", "--", backup]
        actions = [backup_check, ["/usr/bin/install", "-m", mode, "--", backup, str(staging)],
                   ["/usr/bin/mv", "-T", "--", str(staging), str(config)]]
    else:
        actions = [["/usr/bin/rm", "--", str(config)]]
    return {**with_sudo(actions, "Restore the recorded WSL configuration. Restart WSL from Windows afterward."),
            "kind": "wsl-restore", "nonce": nonce, "source_code": prior_code, "target": str(config),
            "backup": backup, "backup_check": backup_check, "result_hash": original_hash if backup else None}


def plan_change(plan, current):
    return "Target state changed. Review a new plan."


def current_plan(state, plan):
    if plan.get("kind") == "managed":
        current = managed_plan(state, plan.get("nonce"), plan.get("operation", "install"), plan.get("reference"),
                            plan.get("environment"), plan.get("profiles"), plan.get("profile"), plan.get("keys"),
                            plan.get("backup"), model=plan.get("model"), generation=plan.get("generation"),
                            model_vendor=plan.get("modelVendor"), mode=plan.get("removalMode"), choice=plan.get("choice"),
                            assignments=plan.get("assignments"), review_until=plan.get("reviewUntil"))
        return current
    if plan.get("kind") == "docker":
        return {**docker_plan(), "nonce": plan.get("nonce")}
    if plan.get("kind") == "wsl":
        return wsl_plan(state, plan.get("nonce"))
    if plan.get("kind") == "wsl-restore":
        return wsl_restore_plan(state, plan.get("nonce"), plan.get("source_code"))
    if plan.get("kind") == "ssh":
        return ssh_plan(state, plan.get("nonce"), plan.get("port", ssh_setup.PORT))
    if plan.get("kind") in PACKAGE_REFRESH or plan.get("kind") in {
        "linger", "libatomic", "compiler", "bubblewrap", "xephyr", "nftables", "remove-linger",
        "remove-libatomic", "remove-compiler",
    }:
        return {**prerequisite_plan(plan["kind"]), "nonce": plan.get("nonce")}
    if plan.get("kind") == "legacy-gateway-migrate":
        return legacy_gateway_plan(state, plan.get("nonce"), plan.get("sourceUnit"), plan.get("removeOnly", False))
    if plan.get("kind") == "ssh-remove":
        return ssh_remove_plan(plan.get("package"), plan.get("nonce"))
    if plan.get("kind") == "agent-sandbox":
        return agent_sandbox_plan(state, plan.get("name"), plan.get("nonce"))

    raise ValueError("Unknown privileged operation. Refresh HCM and request a new preview.")


def system_startup_status(state, name):
    import secrets
    from hcm.managed_files import FileClient
    from hcm.managed_service import SYSTEM_PROVIDERS, service_version

    if name not in SYSTEM_PROVIDERS or service_version() != "current":
        raise ValueError("Review this service with the current installed manager.")
    with FileClient(state).request("GET", "/provider-startup?store=safe&path=" + name, secrets.token_urlsafe(32)) as response:
        row = json.load(response) if response.status == 200 else {}
    if (row.get("unit") != name or type(row.get("enabled")) is not bool
            or not re.fullmatch(r"hcm-[a-f0-9]{16}", str(row.get("server")))
            or not re.fullmatch(r"[a-f0-9]{64}", str(row.get("reference")))
            or row.get("mode") not in ("serve", "router", "single")
            or row.get("product") not in ("Ollama", "llama.cpp")
            or type(row.get("port")) is not int or not 0 < row["port"] < 65536
            or not re.fullmatch("/usr/(local/)?bin/" + re.escape(name.removesuffix(".service")), str(row.get("program")))):
        raise ValueError("Check the installed provider service and its startup dependencies.")
    return row


def owned_windows_startups(state):
    import secrets
    from hcm.managed_files import FileClient
    from hcm.managed_service import service_version

    if service_version() != "current":
        raise ValueError("Update the installed service before inspecting sign-in.")
    with FileClient(state).request("GET", "/provider-startup?store=safe&path=", secrets.token_urlsafe(32)) as response:
        rows = json.load(response)["owned"] if response.status == 200 else []
    return {item["key"] for item in rows if re.fullmatch("hcm-[a-f0-9]{16}", item["key"])}


def windows_startup_status(state, key):
    import secrets
    from hcm.managed_files import FileClient
    from hcm.managed_service import service_version

    if not isinstance(key, str) or not re.fullmatch("hcm-[0-9a-f]{16}", key) or service_version() != "current":
        raise ValueError("Review the selected Windows server with the current installed service.")
    with FileClient(state).request("GET", "/provider-startup?store=safe&path=" + key, secrets.token_urlsafe(32)) as response:
        row = json.load(response) if response.status == 200 else {}
    if (row.get("server") != key or type(row.get("enabled")) is not bool
            or row.get("product") not in ("Ollama", "llama.cpp") or row.get("mode") not in ("serve", "single", "router")
            or type(row.get("port")) is not int or not 0 < row["port"] < 65536
            or not isinstance(row.get("reference"), str) or not re.fullmatch("[0-9a-f]{64}", row["reference"])):
        raise ValueError("Check the paired window, installed program and Windows startup settings.")
    return row


def provider_startup_plan(state, nonce, reference, changes, deadline, operation):
    from hcm.managed_service import CODE

    if not isinstance(changes, dict) or len(changes) != 1:
        raise ValueError("Choose one server for startup.")
    key, enable = next(iter(changes.items()))
    system = operation == "system-startup"
    row = system_startup_status(state, key) if system else windows_startup_status(state, key)
    if deadline is None:
        deadline = int(time.monotonic()) + 180
    if (type(enable) is not bool or enable == row["enabled"] or reference != row["reference"]
            or type(deadline) is not int or not time.monotonic() < deadline <= time.monotonic()+180):
        raise ValueError("Review the current provider startup setting.")
    action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), operation, reference,
              "--assignments", json.dumps(changes, separators=(",", ":")), "--review-until", str(deadline)]
    if system:
        target = f"{key} ({row['program']}) on port {row['port']}"
        event = " at Ubuntu boot or WSL distribution start."
    else:
        target = f"Windows {row['product']} on port {row['port']}"
        event = " at sign-in. Confirm in the paired Windows window."
    effect = ("Enable " if enable else "Disable ") + target + event
    warnings = ["Running servers and assignments stay unchanged. Enabled servers can run while HCM is closed."]
    if enable and row["mode"] == "single":
        warnings.append("This model normally loads at startup and occupies memory until the server stops.")
    return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
            "nonce": nonce, "reference": reference, "assignments": changes, "reviewUntil": deadline,
            "target": target, "settings": [effect], "warnings": warnings}


def server_assignment_plan(state, nonce, reference, changes, deadline):
    from hcm.managed_files import FileClient
    from hcm.managed_service import CODE, service_version
    import secrets

    if (not isinstance(reference, str) or not re.fullmatch("[a-f0-9]{64}", reference)
            or not isinstance(changes, dict) or not changes
            or any(not isinstance(key, str) or not re.fullmatch("hcm-[0-9a-f]{16}", key)
                   or role not in ("local", "cloud", "neither") for key, role in changes.items())
            or service_version() != "current"):
        raise ValueError("Rescan with the current service and choose Local or Neither for LM Studio.")
    if deadline is None:
        deadline = int(time.monotonic()) + 600
    if type(deadline) is not int or not time.monotonic() < deadline <= time.monotonic() + 600:
        raise ValueError("The server review expired. Rescan and choose the assignments again.")
    with FileClient(state).request("GET", "/status?store=safe&path=", secrets.token_urlsafe(32)) as response:
        status = json.load(response) if response.status == 200 else {}
    roles = status.get("environments", [])
    stop = status.get("serverStop")
    active = [row["environment"] for row in roles if row["running"] is True]
    if (reference != status.get("serverReview") or status.get("incident") or len(roles) != 2
            or {row["environment"] for row in roles} != {"local", "cloud"}
            or any(type(row["running"]) is not bool or row.get("paused") for row in roles)
            or (stop is None and active) or stop is not None and (
                not isinstance(stop, dict) or active != [stop.get("role")]
                or type(stop.get("workers")) is not int or stop["workers"] < 0)):
        raise ValueError("Refresh the server list and review the current sessions before changing access.")
    rows = {row["id"]: row for row in status["localServers"]}
    settings, waiting = [], []
    for key, role in sorted(changes.items()):
        row = rows.get(key)
        if (not row or (row["role"] == role and not row.get("restarted"))
                or role != "neither" and not row["listening"]):
            raise ValueError("A server is unavailable or already assigned. Rescan and review changed rows only.")
        product = row.get("product", "LM Studio")
        if product not in ("LM Studio", "Ollama", "llama.cpp") or product == "LM Studio" and role == "cloud":
            raise ValueError("LM Studio is available only to Local Hermes.")
        previous = "Pending restart" if row.get("pending") else row["role"].title()
        host = "Windows" if row.get("windows") else "Ubuntu"
        settings.append(f"{product} on {host} · http://127.0.0.1:{row['port']}/v1 · {previous} → {role.title()}")
        if product != "LM Studio" and role != "neither" and not (row.get("restarted") and row["role"] == role):
            waiting.append(key)
            if product == "Ollama" and role == "local":
                settings.append("If cloud is enabled, review disabling it for all clients of this account. It stays disabled after withdrawal.")
    ports = [row["port"] for key, row in rows.items() if changes.get(key, row["role"]) != "neither"]
    if len(ports) != len(set(ports)):
        raise ValueError("Two servers would share a port. Choose different ports in the servers and rescan.")
    if waiting:
        if any(key not in waiting and role != "neither" for key, role in changes.items()):
            raise ValueError("Review restarts separately from new access.")
        settings.append("Access stays closed. Restart the listed servers and workers, then rescan to finish the review.")
    action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), "assign-servers", reference,
              "--assignments", json.dumps(changes, sort_keys=True, separators=(",", ":")), "--review-until", str(deadline)]
    if stop:
        settings.append(f"Stop {stop['role'].title()} Hermes, its sessions and {stop['workers']} active Kanban tasks.")
    return {**with_sudo([action], "Change access to the selected servers. Both gateways will be stopped."),
            "kind": "managed", "operation": "assign-servers", "nonce": nonce, "reference": reference,
            "assignments": changes, "reviewUntil": deadline, "awaitRestart": bool(waiting), "target": "Local Hermes", "settings": settings,
            "warnings": ["File access pauses while the protected service restarts. Review affected choices in Hermes.",
                         "Approval covers all eligible models, including later additions. Enter credentials only in the terminal."]}


def managed_plan(state, nonce, operation="install", reference=None, environment=None, profiles=None,
                 profile=None, keys=None, backup=None, *, model=None, generation=None, model_vendor=None, mode=None, choice=None,
                 assignments=None, review_until=None):
    from hcm.managed_runtime import IMAGE, VOLUMES
    from hcm.managed_service import CODE, DATA_OPERATIONS, MODULES, SERVICE

    if generation is not None or operation == "local-generation":
        raise ValueError("Choose generation settings in Hermes. HCM no longer writes Local overrides.")

    if operation in {"assign-servers", "windows-startup", "system-startup"}:
        if any(x is not None for x in (environment, profiles, profile, keys, backup, model, generation, model_vendor, mode, choice)):
            raise ValueError("Review only server assignments in this operation.")
        if operation != "assign-servers":
            return provider_startup_plan(state, nonce, reference, assignments, review_until, operation)
        return server_assignment_plan(state, nonce, reference, assignments, review_until)
    if assignments is not None or review_until is not None:
        raise ValueError("Use the server assignment review.")
    if operation in {"model-bind", "model-reconnect", "model-connect"} or model_vendor is not None or model is not None:
        raise ValueError("Review supported Local server assignments. Single-model approvals are retired.")

    from hcm.managed_service import DELETE_PHRASES, PURGES
    if operation in DELETE_PHRASES:
        from hcm.desktop_client import desktop_removal_target
        if (any(x is not None for x in (mode, reference, choice, environment, profiles, keys, profile))
                or (operation == "delete-backup") != (backup is not None)
                or backup is not None and (not isinstance(backup, str) or not re.fullmatch("[0-9a-f]{32}", backup))):
            raise ValueError("Choose one deletion scope and an exact ID only for a single backup.")
        if operation in PURGES and (desktop_removal_target(state) or retained_status(state) == "removing"):
            raise ValueError("Complete managed Desktop removal first.")
        entry = Path(__file__).resolve().with_name("managed_service.py")
        args = ["/usr/bin/python3", "-I", str(entry), operation] + (["--backup", backup] if backup else [])
        return {**with_sudo([args], "Check the complete inventory and confirm deletion privately."),
                "kind": "managed", "operation": operation, "backup": backup, "nonce": nonce,
                "target": DELETE_PHRASES[operation], "settings": [backup] if backup else [],
                "warnings": ["Permanent deletion. No backup is made. External copies remain."]}

    if operation in {"portable-inspect", "portable-restore", "portable-recover"}:
        if (any(x is not None for x in (mode, reference, choice, environment, profiles, keys, profile))
                or backup is not None and (operation == "portable-recover" or not isinstance(backup, str)
                                           or not re.fullmatch("[a-f0-9]{32}", backup))):
            raise ValueError("Select an exact managed ID or an external ZIP privately in the terminal.")
        entry = Path(__file__).resolve().with_name("managed_service.py")
        args = ["/usr/bin/python3", "-I", str(entry), operation, str(state)]
        if backup:
            args.extend(["--backup", backup])
        effect = {"portable-inspect": "Check the selected portable ZIP without replacing any data.",
                  "portable-restore": "Inspect a trusted portable ZIP before replacing both homes and stores.",
                  "portable-recover": "Review the interrupted portable operation and verify its recovery."}[operation]
        return {**with_sudo([args], effect), "kind": "managed", "operation": operation,
                "nonce": nonce, "target": "Portable restore", "backup": backup, "settings": [IMAGE, backup or "Private terminal"],
                "warnings": ["Unencrypted ZIP. Review private contents, replacements and sign-in requirements."]}

    if operation in {"portable-create", "portable-export"}:
        exporting = operation == "portable-export"
        if (exporting and (not isinstance(backup, str) or not re.fullmatch("[0-9a-f]{32}", backup))
                or not exporting and backup is not None or any(x is not None for x in (mode, reference, choice))):
            raise ValueError("Choose an exact verified portable ZIP for export or start a new backup.")
        entry = Path(__file__).resolve().with_name("managed_service.py")
        args = ["/usr/bin/python3", "-I", str(entry), operation] + (["--backup", backup] if exporting else [])
        effect = ("Copy the reviewed ZIP to a new owner file selected privately in the terminal." if exporting
                  else "Review interruptions and create a portable backup of both homes, Library and Safe.")
        return {**with_sudo([args], effect), "kind": "managed", "operation": operation, "backup": backup,
                "nonce": nonce, "target": "Portable backup", "settings": [IMAGE],
                "warnings": ["Unencrypted ZIP. Files and chats may contain secrets. Review privately before continuing."]}

    if mode is not None or choice is not None or operation in {"inspect-cloud", "inspect-storage", "inspect-recovery", "recover-update", "uninstall-update"}:
        return lifecycle_plan(state, nonce, operation, reference, mode, choice)
    if operation in {"remove-managed", "resume-removal", "reinstall", "recover-transaction"}:
        from hcm.desktop_client import desktop_removal_target

        removal = operation in {"remove-managed", "resume-removal"}
        installed = CODE / "hcm/managed_service.py"
        entry = Path(__file__).resolve().with_name("managed_service.py") if operation in {"resume-removal", "reinstall"} else installed
        action = ["/usr/bin/python3", "-I", str(entry), operation]
        if operation == "remove-managed":
            if not isinstance(reference, str) or not re.fullmatch(r"[a-f0-9]{64}", reference):
                raise ValueError("Rescan the protected installation before reviewing removal.")
            action.append(reference)
        elif operation == "reinstall":
            action.append(str(state))
        target = desktop_removal_target(state) if removal else None
        effects = {
            "remove-managed": "Remove the reviewed managed runtimes, system service and client. Keep both homes, all stores and a verified backup.",
            "resume-removal": "Review the recorded identities and finish managed removal in the terminal.",
            "reinstall": "Verify the retained volume identities and backup, then reinstall the protected service.",
            "recover-transaction": "Review the interrupted operation and return to the recorded state in the terminal.",
        }
        return {**with_sudo([action], effects[operation]), "kind": "managed", "operation": operation,
                "reference": reference, "nonce": nonce, "target": "Managed Hermes", "desktopTarget": target,
                "warnings": [STARTUP_NOTICE] if removal else [],
                "settings": [*VOLUMES.values(), "Existing independent applications, Docker and models stay in place."]}

    if operation in {"helper-pair", "helper-unpair"}:
        pair = operation == "helper-pair"
        action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), operation]
        return {**with_sudo([action], "Pair the open Windows helper window with HCM." if pair else "Disconnect the Windows helper."),
                "kind": "managed", "operation": operation, "nonce": nonce, "target": "Windows helper",
                "settings": ["Paste the code from the helper window in the private terminal. It works only while that window is open.",
                             "Pairing gives no environment access. Assign each server separately."] if pair else
                            ["Windows model servers become unavailable. Your server approvals stay."]}

    if operation in PROVIDER_OPERATIONS:
        if environment != "cloud" or not isinstance(reference, str) or not re.fullmatch(r"[a-f0-9]{64}", reference):
            raise ValueError("Rescan and review the Cloud provider configuration in Agents.")
        action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), operation, reference]
        if operation in {"cloud-add-openrouter", "cloud-select-default", "cloud-settings-recover"}:
            if operation != "cloud-settings-recover":
                profile = profile or "default"
                if not isinstance(profile, str) or not re.fullmatch("[a-z][a-z0-9-]{0,63}", profile):
                    raise ValueError("Review the exact Cloud profile.")
                action.extend(["--profile", profile])
            effect = {"cloud-add-openrouter": "Add an OpenRouter key without changing the default. Verify acceptance at openrouter.ai.",
                      "cloud-select-default": "Change between registered custom providers in the offline Hermes picker.",
                      "cloud-settings-recover": "Recover the interrupted settings change."}[operation]
            return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
                    "nonce": nonce, "reference": reference, "environment": environment, "profile": profile,
                    "target": "Cloud Hermes", "warnings": ["Managed sessions will stop. Launch separately. "
                    "On cancellation, review whether any new remote grants need revocation."]}
        if operation in {"cloud-approve-servers", "cloud-withdraw-servers"}:
            approve = operation == "cloud-approve-servers"
            return {**with_sudo([action], "Review each private model server in Cloud's settings and approve it once." if approve
                                else "Review approved private model servers and block them again."),
                    "kind": "managed", "operation": operation, "nonce": nonce, "reference": reference,
                    "environment": environment, "target": "Cloud Hermes",
                    "settings": ["Addresses appear only in the private terminal.",
                                 "An approval covers one exact address and port, for every Cloud agent."],
                    "warnings": ["Managed sessions will stop. Launch separately.",
                                 "HCM trusts a server's own answer about its product and cannot check what it does with a request."]}
        return {**with_sudo([action], "Open Hermes provider settings in the private Cloud home."),
                "kind": "managed", "operation": operation, "nonce": nonce, "reference": reference,
                "environment": environment, "target": "Cloud Hermes",
                "warnings": ["The active managed environment will stop. Launch it explicitly after setup.",
                             "The setup terminal will have Cloud network access for provider sign-in."
                             if operation == "cloud-provider-online" else "The setup process has no network access."]}

    if operation in {"model-stop", "recover-writer"}:
        if (not isinstance(reference, str) or not re.fullmatch("[a-f0-9]{64}", reference)
                or environment not in ("cloud", "local")):
            raise ValueError("Rescan and choose the managed environment.")
        action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), operation, reference,
                  "--environment", environment]
        if operation == "recover-writer":
            effect = f"Stop the reviewed paused writer for {environment.title()} Hermes."
            next_step = ("Review Local model access again before starting Hermes." if environment == "local"
                         else "Review the configured Cloud provider before starting Hermes.")
            return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
                    "nonce": nonce, "reference": reference, "environment": environment,
                    "target": environment.title() + " Hermes",
                    "settings": ["Keep the files and completed transfers.", next_step],
                    "warnings": ["Active sessions in the affected environment will end."]}
        effect = f"Stop the former model route for {environment.title()} Hermes."
        return {**with_sudo([action], effect), "kind": "managed", "operation": operation, "nonce": nonce,
                "reference": reference, "environment": environment, "target": environment.title() + " Hermes",
                "settings": [], "warnings": ["The protected service briefly pauses during this change."]}
    if operation in DATA_OPERATIONS:
        from hcm.managed_runtime import platform_image
        if not isinstance(reference, str) or not re.fullmatch("[a-f0-9]{64}", reference):
            raise ValueError("Rescan before reviewing maintenance.")
        action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), operation, reference]
        warnings = ["Both environments remain stopped. File access and copying pause during maintenance.",
                    "The service preserves a private backup of the current installation before changing it."]
        if operation == "restore":
            if not isinstance(backup, str) or not re.fullmatch("[a-f0-9]{32}", backup):
                raise ValueError("Select a verified backup to restore.")
            action.extend(("--backup", backup))
            effect = "Replace the five active volumes and both dispatch policies with the selected backup."
            settings = ["Backup " + backup, "Restore both homes, Library, publication copy and Safe"]
            warnings.append("This replaces current files and credentials with saved versions.")
        elif operation == "migrate-storage":
            effect = "Copy and switch all five volumes together to verified storage generations."
            settings = list(VOLUMES.values())
        else:
            effect = "Replace both stopped runtimes using the verified platform image manifest."
            target = platform_image()
            action.extend(("--image", target))
            settings = [target, "Preserve both policies and all five volumes"]
        return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
                "backup": backup, "reference": reference, "nonce": nonce, "target": "Both environments",
                "settings": settings, "warnings": warnings}
    if operation == "repair-service":
        from hcm.managed_guard import reference as package_reference
        from hcm.managed_service import digests, payload

        files = digests(payload())
        digest = package_reference(files)
        entry = Path(__file__).resolve().with_name("managed_service.py")
        action = ["/usr/bin/python3", "-I", str(entry), operation, "--digest", digest]
        return {**with_sudo([action], "Verify and repair the protected service using the reviewed package."),
                "kind": "managed", "operation": operation, "nonce": nonce, "target": str(CODE), "sourceDigests": files,
                "settings": ["Package " + digest, "Preserve all homes, stores and backups."]}
    if operation == "update":
        from hcm.managed_service import service_version
        if service_version() == "incompatible":
            raise ValueError("The installed service is newer or incompatible. Review Checks and use a matching HCM package.")
        from hcm.managed_guard import reference as package_reference
        from hcm.managed_service import digests, payload
        if not isinstance(reference, str) or not re.fullmatch("[0-9a-f]{64}", reference):
            raise ValueError("Rescan the installation before an update.")
        files = digests(payload())
        digest = package_reference(files)
        entry = Path(__file__).resolve().with_name("managed_service.py")
        action = ["/usr/bin/python3", "-I", str(entry), operation, reference, "--digest", digest]
        effect = "Stop both environments, replace the protected service, then restore both homes automatically on the new version."
        return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
                "reference": reference, "nonce": nonce, "target": str(CODE), "sourceDigests": files,
                "settings": ["Package " + digest, "Preserve the installed image, dispatch and five volumes",
                             "Withdraw single-model access and keep a private recovery copy. Note any previous tuning shown in the private terminal.",
                             "Apply folder guidance for each role, taking precedence over personal environment hints."],
                "warnings": ["This replaces the installed service with this ZIP’s code. Confirm you have the intended build.",
                             "Upgrading from the old folder layout removes exact copies of HCM’s original README.md in verified Cloud agent folders, including retained folders. Edited guides are kept.",
                             "HCM saves a temporary private ZIP of both homes, including credentials. It is deleted after the update verifies.",
                             "Allow free space of about three times the combined size of both homes for the backup, update and rollback. HCM checks before stopping work.",
                             "After model migration, recovery finishes the update with old access closed. Earlier failures can return to the previous package."]}
    if operation == "recheck":
        if not isinstance(reference, str) or not re.fullmatch("[0-9a-f]{64}", reference):
            raise ValueError("Review the protected incident before rechecking.")
        action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), operation, reference]
        effect = "Recheck both stopped environments and archive this incident only if the original boundary is restored."
        return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
                "reference": reference, "nonce": nonce, "target": "Both environments",
                "settings": ["Restore file access and copying. Agent execution stays blocked."],
                "warnings": ["Confirm only after reviewing exposed authorisations for both environments. Recovery cannot recall disclosures."]}
    if operation == "remove-profile":
        if (environment not in ("cloud", "local") or not isinstance(profile, str) or profile == "default"
                or not re.fullmatch("[a-z][a-z0-9-]{0,63}", profile)
                or not isinstance(reference, str) or not re.fullmatch("[a-f0-9]{64}", reference)):
            raise ValueError("Choose the exact non-default profile.")
        target = environment.title() + " Hermes / " + profile
        action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), "remove-profile", reference,
                  "--environment", environment, "--profile", profile]
        effect = f"Back up both environments and delete only the contained profile {target}."
        return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
                "reference": reference, "nonce": nonce, "target": target, "profile": profile,
                "environment": environment, "settings": ["Keep shared folders, stores and containers"],
                "warnings": ["The profile's configuration and private sessions will be removed from the runtime."]}
    if operation == "credentials":
        if (environment not in ("cloud", "local") or not isinstance(profile, str)
                or not re.fullmatch("[a-z][a-z0-9-]{0,63}", profile)
                or not isinstance(reference, str) or not re.fullmatch("[a-f0-9]{64}", reference)
                or not isinstance(keys, list) or not 0 < len(keys) <= 128
                or any(not isinstance(key, str) or not re.fullmatch("[a-zA-Z_][a-zA-Z_0-9]{0,127}", key) for key in keys)):
            raise ValueError("Review the exact environment, profile and credential names.")
        target = environment.title() + " Hermes / " + profile
        action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), "credentials", reference,
                  "--environment", environment, "--profile", profile, "--keys", json.dumps(keys)]
        effect = f"Back up both environments and remove the selected .env entries from {target}."
        return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
                "reference": reference, "nonce": nonce, "target": target, "profile": profile,
                "keys": keys, "environment": environment, "settings": keys,
                "warnings": ["Removing saved keys cannot revoke shared logins or previously exported secrets."]}
    if operation == "dispatch":
        from hcm.managed_inference import policy
        if (not isinstance(reference, str) or not re.fullmatch("[a-f0-9]{64}", reference)
                or not isinstance(profiles, list) or not all(isinstance(name, str) for name in profiles)
                or len(profiles) > 500):
            raise ValueError("Rescan profiles before reviewing dispatch.")
        policy(environment, profiles, profiles)
        action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), "dispatch", reference,
                  "--environment", environment, "--profiles", json.dumps(profiles)]
        effect = f"Back up both environments and set the {environment.title()} Kanban dispatch list."
        return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
                "reference": reference, "nonce": nonce, "target": environment.title() + " Hermes",
                "profiles": profiles, "environment": environment,
                "settings": profiles or ["Disable all dispatch in this environment"],
                "warnings": ["File access and copying pause for backup. This does not start any agent."]}
    if operation == "backup":
        if not isinstance(reference, str) or not re.fullmatch("[a-f0-9]{64}", reference):
            raise ValueError("Rescan the protected installation before backing it up.")
        action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), "backup", reference]
        effect = "Stop file access and copying, back up both Hermes homes, all three stores and protected configuration, then resume file access."
        return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
                "reference": reference, "nonce": nonce, "target": "Both environments",
                "settings": ["Installation " + reference, *VOLUMES.values()],
                "warnings": ["A failed backup can leave file access stopped. Earlier backups and live files are preserved."]}
    if operation != "install" or reference is not None:
        raise ValueError("Unknown managed operation. Refresh HCM and request a new preview.")
    source = Path(__file__).resolve().parent
    fingerprints = {name: hashlib.sha256((source / (name + ".py")).read_bytes()).hexdigest() for name in MODULES}
    action = ["/usr/bin/python3", "-I", str(source / "managed_service.py"), "install", str(state)]
    effect = "Prepare the protected Cloud and Local containers, persistent stores and owner file service."
    return {
        **with_sudo([action], effect),
        "kind": "managed", "nonce": nonce, "sourceDigests": fingerprints, "target": str(CODE),
        "settings": ["Image " + IMAGE, "Service " + SERVICE, *VOLUMES.values(),
                     "Apply folder guidance for each role, taking precedence over personal environment hints."],
        "warnings": ["Both runtimes remain stopped until their model and client routes are verified.",
                     "Existing Hermes installations are preserved."],
    }


DELETE_WARNING = ("Both Hermes environments, their settings, profiles, chats, files, credentials, the Local Library copy and their "
                  "prior versions will be removed. No new backup will be made.{update} Cloud Library, Local Safe, downloaded models "
                  "and existing permanent backups will stay. Older backups can restore credentials. Deletion cannot be undone and "
                  "does not revoke provider access.")


def lifecycle_plan(state, nonce, operation, reference, mode, choice):
    """Plan uninstall, reinstall and update recovery. No field has a destructive default."""
    from hcm.desktop_client import desktop_removal_target
    from hcm.managed_runtime import IMAGE
    from hcm.managed_service import CODE

    package = Path(__file__).resolve().with_name("managed_service.py")
    if operation not in {"inspect-cloud", "inspect-storage", "inspect-recovery"} and (not isinstance(reference, str) or not re.fullmatch(r"[a-f0-9]{64}", reference)):
        raise ValueError("Rescan or check the recovery records before reviewing this change.")
    deleting = operation in UNINSTALL_OPERATIONS
    if (operation not in UNINSTALL_OPERATIONS | {"inspect-cloud", "inspect-storage", "inspect-recovery", "recover-update", "reinstall"}
            or deleting and mode not in ({"delete"} if operation == "uninstall-update" else {"backup", "delete", "keep"})
            or not deleting and mode is not None or (choice is not None) != (operation == "reinstall")):
        raise ValueError("Review the current installation and choose the change again.")
    settings, warnings, target = [], [], None
    if operation == "inspect-cloud":
        if reference is not None:
            raise ValueError("Inspect Cloud without a change reference.")
        arguments = [str(package), operation]
        effect = "Read selected Cloud providers and local sign-in evidence. No network or changes."
    elif operation == "inspect-storage":
        if reference is not None:
            raise ValueError("Inspect storage without a change reference.")
        arguments = [str(package), operation]
        effect = "Measure managed storage and verify backup contents. Running services stay active."
    elif operation == "inspect-recovery":
        arguments = [str(package), operation]
        effect = "Read the protected recovery records. This changes nothing."
    elif operation == "recover-update":
        arguments = [str(package), operation, reference]
        effect = "Restore the previous service version and both homes, or finish cleanup if the update already verified."
        warnings = ["Both environments stay stopped until the restored service verifies."]
    elif operation == "reinstall" and choice == "reuse":
        if retained_status(state) == "removing":
            raise ValueError("Finish managed Desktop removal and check recovery before reusing data.")
        arguments = [str(package), operation, str(state), "--choice", choice, "--reference", reference]
        effect = "Reinstall the protected service using the retained homes, stores and assignments."
        settings = ["Image " + IMAGE, "Gateways stay stopped. Review new Local access before launch."]
        warnings = ["Ubuntu contacts the approved image registry."]
    elif operation == "reinstall":
        if not isinstance(choice, str) or choice != "fresh" and not re.fullmatch(r"[a-f0-9]{32}", choice):
            raise ValueError("Choose Start fresh or one saved ZIP.")
        arguments = [str(package), operation, str(state), "--choice", choice, "--reference", reference]
        effect = ("Reinstall Hermes with two new, empty homes." if choice == "fresh"
                  else "Reinstall Hermes and restore both homes from the selected ZIP.")
        settings = ["Image " + IMAGE, "Existing Library and Safe stay unchanged. Backups-only setup creates empty stores."]
        warnings = ["Ubuntu contacts the image registry to pull the approved image."]
        if choice != "fresh":
            settings.insert(0, "Saved ZIP " + choice)
            warnings.append("The ZIP can restore saved credentials. It is kept after the restore.")
    else:
        # Ordinary removal must run in the installed service that produced the review.
        entry = CODE / "hcm/managed_service.py" if operation == "remove-managed" else package
        arguments = [str(entry), operation, reference, "--mode", mode]
        target = desktop_removal_target(state)
        if mode == "keep":
            effect = "Stop managed work and remove managed runtimes, service and Desktop. Keep all five volumes."
            settings = ["Preserve assignments, private folder archives and existing backups. No new backup."]
            warnings = ["Managed sessions will close. Local approval and dispatch will be reset."]
        elif mode == "delete":
            effect = "Uninstall both Hermes environments and delete their data."
            warnings = [DELETE_WARNING.format(update=" The temporary backup for this cancelled update will also be deleted."
                                              if operation == "uninstall-update" else "")]
        else:
            effect = "Save both homes in a private ZIP, verify it, then uninstall both Hermes environments."
            warnings = ["The ZIP includes saved credentials. It is private but not encrypted."]
        warnings.append(STARTUP_NOTICE)
    return {**with_sudo([["/usr/bin/python3", "-I", *arguments]], effect), "kind": "managed", "operation": operation,
            "reference": reference, "nonce": nonce, "target": "Managed Hermes", "removalMode": mode, "choice": choice,
            "desktopTarget": target, "settings": settings, "warnings": warnings}


def recovery_hints(state, recovery=None, *, removal=None, updating=None):
    """Keep per-user hints for the interface. Protected records remain authoritative."""
    if recovery is not None:
        status = {"removed": "retained", "legacy-removed": "retained", "removing": "removing",
                  "legacy-removing": "removing"}.get(recovery.get("state"))
        removal = (status, recovery.get("mode")) if status else False
        updating = recovery.get("state") in {"update", "cleanup"}
    for name, value in (("managed-retained.json", removal and {"status": removal[0], **({"mode": removal[1]} if removal[1] else {})}
                         if removal is not None else None),
                        ("managed-update.json", updating and {"status": "pending"} if updating is not None else None)):
        if value:
            write_record(state / name, value)
        elif value is False:
            (state / name).unlink(missing_ok=True)


def legacy_gateway_plan(state, nonce, unit_name=None, remove_only=False):
    from hcm.services import GATEWAY_UNIT, USER_SYSTEMCTL, inspect_system_gateway, trusted_hermes

    if remove_only is not True:
        raise ValueError("Independent gateways are preserved. Review the selected system gateway for removal only.")

    if not isinstance(nonce, str) or not re.fullmatch(r"[a-f0-9]{32}", nonce):
        raise ValueError("Invalid legacy gateway migration identifier. Refresh HCM and request a new preview.")
    home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    launcher = trusted_hermes(home)
    if unit_name is None:
        unit_name = GATEWAY_UNIT
    if not isinstance(unit_name, str) or not re.fullmatch(r"hermes[-a-z0-9]{0,46}\.service", unit_name):
        raise ValueError("Select a discovered Hermes system service name.")
    owner = pwd.getpwuid(os.getuid()).pw_name
    systemctl = "/usr/bin/systemctl"
    target = Path("/etc/systemd/system") / unit_name
    if target.resolve() != target:
        raise ValueError("The selected system gateway definition uses a symlink. Review the original gateway unit and its permissions with your administrator before migration.")
    info = target.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > 8192:
        raise ValueError("The system gateway unit has unsupported ownership or permissions. Review the original gateway unit and its permissions with your administrator before migration.")
    raw = target.read_bytes()
    profile = inspect_system_gateway(raw, home, launcher)
    user_name = GATEWAY_UNIT if profile == "default" else f"hermes-gateway-{profile}.service"
    local = home / ".config/systemd/user" / user_name
    values = {}
    for prop, accepted in (("FragmentPath", {str(target)}), ("DropInPaths", {""}), ("User", {owner}),
                           ("ActiveState", {"active", "inactive"}), ("UnitFileState", {"enabled", "disabled"})):
        result = invoke([systemctl, "show", "-p", prop, "--value", unit_name], capture=True)
        value = result.stdout.strip()
        if result.returncode or value not in accepted:
            raise ValueError("The legacy gateway unit state is unsupported. Review the original gateway unit and its permissions with your administrator before migration.")
        values[prop] = value
    backup = state / f"legacy-gateway-unit-{nonce}.service"
    actions = [[systemctl, "disable", "--now", unit_name], ["/usr/bin/rm", "--", str(target)],
               [systemctl, "daemon-reload"]]
    recover = []
    if values["UnitFileState"] == "enabled":
        recover.append([systemctl, "enable", unit_name])
    if values["ActiveState"] == "active":
        recover.append([systemctl, "start", unit_name])
    # Preserve the complete saved removal representation for approval equality.
    # Recovery hints are inert. Never run them automatically.
    effect = f"Remove the recognized system gateway {unit_name}. Preserve the Hermes data and current linger setting."
    plan = with_sudo(actions, effect)
    return {**plan, "kind": "legacy-gateway-migrate", "nonce": nonce, "unit": str(target),
            "unitHash": hashlib.sha256(raw).hexdigest(), "backup": str(backup),
            "userUnit": str(local), "userUnitName": user_name, "profile": profile,
            "userUnitContent": "", "configuration": {}, "sourceUnit": unit_name, "removeOnly": True,
            "userActions": [], "rollback": recover,
            "userRollback": USER_SYSTEMCTL + ["disable", "--now", user_name]}


def ssh_remove_plan(remove_package, nonce):
    if type(remove_package) is not bool or "wsl2" not in os.uname().release.lower():
        raise ValueError("SSH removal applies only to the managed WSL Desktop connection. Open HCM in the intended Ubuntu WSL2 distribution.")
    target = ssh_setup.DROP_IN
    owner = pwd.getpwuid(os.getuid()).pw_name
    try:
        port = ssh_setup.managed_port(owner)
        metadata = target.lstat()
    except FileNotFoundError:
        raise ValueError("The managed SSH drop-in was not discovered. Rescan SSH and check for changes to the managed configuration.") from None
    actions = [[ssh_setup.SYSTEMCTL, "disable", "--now", "ssh.service", "ssh.socket"],
               ["/usr/bin/rm", "--", str(target)]]
    if remove_package:
        actions.append(isolated_package_removal(REMOVAL_TARGETS["ssh-remove"]))
    return {**with_sudo(actions, "Disable both SSH activation paths before removing the managed drop-in."),
            "kind": "ssh-remove", "package": remove_package, "nonce": nonce, "port": port,
            "identity": [metadata.st_dev, metadata.st_ino, metadata.st_mtime_ns]}


def isolated_package_removal(package):
    if package not in REMOVAL_TARGETS.values():
        raise ValueError("This package cannot be removed in HCM. Review the selected component.")
    status = invoke([DPKG, "--show", "--showformat=${db:Status-Want} ${db:Status-Status} ${Architecture}\n",
                     package], capture=True)
    rows = status.stdout.splitlines()
    fields = rows[0].split() if len(rows) == 1 else []
    if (status.returncode or len(fields) != 3 or fields[:2] != ["install", "installed"]
            or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", fields[2])):
        raise ValueError(f"An unheld installed {package} package could not be identified. Check package status in Ubuntu and rescan.")
    target = f"{package}:{fields[2]}"
    simulation = invoke([APT, "-s", "remove", "-y", target], capture=True)
    changes = [line.split()[:2] for line in simulation.stdout.splitlines()
               if line.startswith(("Remv ", "Purg ", "Inst "))]
    if simulation.returncode or changes not in ([["Remv", package]], [["Remv", target]]):
        raise ValueError(f"APT could not isolate removal of {package}. Check dependent packages in Ubuntu and rescan.")
    return [*DPKG_REMOVE, target]


def verify_package_removed(target):
    response = invoke([DPKG, "--show", "--showformat=${db:Status-Status}", target], capture=True)
    absent = (response.returncode == 0 and response.stdout.strip() in {"config-files", "not-installed"}
              or response.returncode == 1 and "no packages found matching" in response.stderr)
    if not absent:
        raise ValueError(f"Removal of {target} could not be verified. Check its installed and selection status with dpkg-query and rescan.")


def agent_sandbox_plan(state, name, nonce):
    from hcm.profile_management import sandbox_identity

    home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve(strict=True)
    sandbox, identity = sandbox_identity(home, state, name)
    return {**with_sudo([["/usr/bin/rm", "-rf", "--one-file-system", "--", str(sandbox)]],
                       "Delete only the parked profile's inspected sandbox tree."),
            "kind": "agent-sandbox", "name": name, "nonce": nonce, "identity": identity, "target": str(sandbox)}


def export_portable(command, destination):
    """Only the unprivileged owner selects and opens the new output path."""
    from hcm.publication import atomic_rename, descriptor
    from hcm.store_files import DIRECTORY
    import secrets

    if (not destination.is_absolute() or destination.suffix.lower() != ".zip"
            or destination.parent.resolve(strict=True) != destination.parent):
        raise ValueError("Select a new absolute ZIP path in an existing directory without links.")
    with descriptor(destination.parent, DIRECTORY) as directory:
        if os.path.lexists(destination):
            raise FileExistsError("Choose a new ZIP name. Existing files are preserved.")
        temp = ".partial-" + secrets.token_hex(16)
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        created = os.fstat(fd)
        try:
            with os.fdopen(fd, "w+b") as output, subprocess.Popen(command, env=ENV, stdout=subprocess.PIPE) as child:
                header = child.stdout.read(65)
                if not re.fullmatch(b"[0-9a-f]{64}\n", header):
                    child.kill()
                    raise ValueError("Export was cancelled or refused. Recheck the selected backup.")
                shutil.copyfileobj(child.stdout, output, 1024 * 1024)
                if child.wait(timeout=60):
                    raise ValueError("The transfer failed. Recheck the selected backup.")
                output.flush()
                os.fsync(output.fileno())
                output.seek(0)
                if (hashlib.file_digest(output, "sha256").hexdigest().encode() != header[:64]
                        or not os.path.samestat(os.fstat(output.fileno()), os.stat(temp, dir_fd=directory, follow_symlinks=False))):
                    raise ValueError("The exported file changed. Verify destination storage and retry.")
                atomic_rename(temp, destination.name, directory, directory, 1)
                os.fsync(directory)
                return subprocess.CompletedProcess(command, 0, json.dumps({
                    "size": os.fstat(output.fileno()).st_size, "digest": header[:64].decode()}), "")
        finally:
            try:
                if os.path.samestat(created, os.stat(temp, dir_fd=directory, follow_symlinks=False)):
                    os.unlink(temp, dir_fd=directory)
            except FileNotFoundError:
                pass


def invoke(args, capture=False, timeout=15, *, stream_stdout=False):
    return subprocess.run(args, env=ENV, text=True, timeout=timeout,
                          stdout=subprocess.PIPE if capture and not stream_stdout else None,
                          stderr=subprocess.PIPE if capture else None)


def supported_listing(stdout, owner, rust=False):
    """Allow one password-required rule with the qualified ticket scope."""
    header = rf"User {re.escape(owner)} may run the following commands on [^:\n]+:\n\n"
    if rust:
        # Both qualified sudo-rs versions omit the defaults and source path.
        source = r"Sudoers entry:\n"
    else:
        header = (rf"Matching Defaults entries for {re.escape(owner)} on [^:\n]+:\n"
                  rf"    {re.escape(DEFAULTS)}\n\n") + header
        source = r"Sudoers entry: /etc/sudoers\n"
    expression = (
        header + source +
        r"    RunAsUsers: ALL\n    RunAsGroups: ALL\n    Commands:\n\tALL\n"
    )
    return re.fullmatch(expression, stdout) is not None


def policy_adapter(version):
    """Match the version stream and exact non-interactive diagnostic as a pair."""
    if version.returncode == 0:
        if version.stderr.strip() == "sudo-rs 0.2.2" and not version.stdout.strip():
            return True, RUST_PASSWORD_REQUIRED
        if not version.stderr.strip() and re.fullmatch(
                r"sudo-rs 0\.2\.13(?:-0ubuntu[0-9]+(?:\.[0-9]+)*)?", version.stdout.strip()):
            return True, RUST_0213_PASSWORD_REQUIRED
        if re.match(r"^Sudo version 1\.9\.", version.stdout):
            return False, CLASSIC_PASSWORD_REQUIRED
    raise ValueError("This sudo implementation has no verified policy adapter. Check sudo --version "
                     "and look for an HCM update supporting your version. No installation commands ran.")


def verify_policy(plan):
    rust, password_required = policy_adapter(invoke([SUDO, "--version"], capture=True))
    if invoke([SUDO, "-k"], capture=True).returncode:
        raise ValueError("Could not invalidate sudo authentication. Run sudo -k in Ubuntu. Check the operation result separately before retrying.")
    probe = invoke([SUDO, "-n", "true"], capture=True)
    if probe.returncode == 0:
        raise PasswordlessPolicy("Passwordless or unknown sudo policy. Review sudo -l with your administrator. HCM requires a password for administrator changes.")
    if probe.stderr.strip() != password_required:
        raise ValueError("Passwordless or unknown sudo policy. Review sudo -l with your administrator. HCM requires a password for administrator changes.")
    approved = plan["actions"] + plan.get("cleanup", [])
    for action in approved:
        listing = invoke([SUDO, "-n", "-l", "--", *action], capture=True)
        if listing.returncode == 0 or listing.stderr.strip() != password_required:
            raise ValueError("Passwordless, denied or unknown sudo policy for a planned command. Review sudo -l with your administrator. HCM requires a password for administrator changes.")
    if invoke([SUDO, "-v"], timeout=120).returncode:
        raise ValueError("Sudo authentication failed. Use your Ubuntu account password. Test it with sudo -v in Ubuntu before retrying.")
    listing = invoke([SUDO, "-n", "-ll"], capture=True)
    owner = pwd.getpwuid(os.getuid()).pw_name
    if listing.returncode or not supported_listing(listing.stdout, owner, rust):
        raise ValueError("Effective sudo policy is outside the supported password-required policy. Review sudo -l with your administrator. HCM requires a password for administrator changes.")


def stop_for_signal(*_):
    raise InterruptedError("Terminal closed. Review completed steps and keep the terminal open during authentication.")


def retained_status(state):
    from hcm.confinement import private_text
    try:
        return json.loads(private_text(state / "managed-retained.json", 128)).get("status")
    except (OSError, AttributeError, ValueError):
        return None


class ProviderOutcome(Exception):
    """The private picker returned a fixed non-success outcome."""


def run(state, code):
    if os.getuid() == 0 or not sys.stdin.isatty() or not sys.stdout.isatty():
        return 1
    private_directory(state)
    with open("/dev/tty", encoding="utf-8"):
        pass
    record = state / f"privilege-{code}.json"
    info = record.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
        return 1
    saved = json.loads(record.read_text())
    reviewed = saved.get("plan", {})
    if saved != {"status": "pending", "plan": reviewed} or code_for(reviewed) != code:
        return 1
    if reviewed.get("kind") == "docker-remove":
        print(DOCKER_REMOVAL_RETIRED, flush=True)
        try:
            input("Press Enter to close this window.")
        except (EOFError, OSError, KeyboardInterrupt):
            pass
        return 1
    try:
        plan = current_plan(state, reviewed)
        if plan != reviewed:
            raise ValueError(plan_change(reviewed, plan))
    except ValueError as error:
        return 1
    result = {"status": "failed", "completed": [], "remaining": list(plan["actions"]),
              "message": "Batch interrupted or refused. Check terminal output and rescan before repeating any step."}
    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop_for_signal)
    # The explicit claim is written before any sudo call. A second runner cannot reuse it.
    try:
        descriptor = os.open(state / f"claim-{code}", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return 1
    os.close(descriptor)
    payload = None
    started = False
    migration_started = False
    try:
        print(f"Plan {code[:12]}", flush=True)
        print(plan["effect"], flush=True)
        for args in plan["diagnostics"] + plan["argv"]:
            print(" ".join(args), flush=True)
        verify_policy(plan)
        current = current_plan(state, plan)
        if current != plan:
            raise ValueError(plan_change(plan, current))
        operation = plan.get("operation")
        if plan["kind"] == "managed" and operation in UNINSTALL_OPERATIONS:
            recovery_hints(state, removal=("removing", plan.get("removalMode")))
        if operation in {"update", "repair-service", "recover-update"}:
            recovery_hints(state, updating=True)
        if plan["kind"] == "wsl":
            payload = materialize_wsl(state, plan)
        elif plan["kind"] == "ssh":
            payload = materialize_ssh(plan)
        if plan["kind"] == "legacy-gateway-migrate":
            unit = Path(plan["unit"]).read_bytes()
            if hashlib.sha256(unit).hexdigest() != plan["unitHash"]:
                raise ValueError("The legacy unit changed before backup. Stop competing changes and compare the current service with the migration preview and backup.")
            descriptor = os.open(plan["backup"], os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, "wb") as file:
                file.write(unit)
        for index, action in enumerate(plan["actions"]):
            if index in plan.get("reauthenticate", []):
                print("Fresh authentication required for the next destructive step.", flush=True)
                verify_policy({"actions": [action]})
            if plan["kind"] == "legacy-gateway-migrate":
                if index == 1 and hashlib.sha256(Path(plan["unit"]).read_bytes()).hexdigest() != plan["unitHash"]:
                    raise ValueError("The system gateway unit changed before removal. Stop competing changes and compare the current service with the migration preview and backup.")
                migration_started = True
            if plan["kind"] == "ssh":
                started = True
            timeout = 3600 if operation in {"restore", "migrate-storage", "migrate-image", "reinstall", "update",
                                            "repair-service", "recover-update", *UNINSTALL_OPERATIONS} else 900
            if operation in {"portable-create", "portable-restore", "portable-recover", "delete-backup",
                             "delete-backups", "delete-retained", "delete-all"}:
                timeout = 7200
            reviewed_lifecycle = plan.get("removalMode") is not None or plan.get("choice") is not None
            print(f"Administrator step {index + 1} of {len(plan['actions'])}: {Path(action[0]).name}", flush=True)
            stream_install = action[:2] == [APT, "install"]
            stream_managed = plan["kind"] == "managed" and (plan.get("operation", "install") in {"install", "update", "recover-update"}
                                                               or reviewed_lifecycle)
            interactive = not reviewed_lifecycle and operation in PROVIDER_OPERATIONS or not reviewed_lifecycle and operation in {"windows-startup", "system-startup", "assign-servers", "helper-pair", "helper-unpair", "resume-removal",
                                        "reinstall", "recover-transaction", "repair-service"}
            if stream_install or stream_managed:
                print("Installation output follows. Closing this window can interrupt the installation.", flush=True)
            if operation in {"portable-inspect", "portable-restore"} and not plan.get("backup"):
                path = Path(input("Absolute path to the trusted portable ZIP: "))
                if not path.is_absolute():
                    raise ValueError("Choose the full owner path to the portable ZIP.")
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
                    info = os.fstat(source.fileno())
                    if not stat.S_ISREG(info.st_mode):
                        raise ValueError("Select an ordinary portable ZIP file.")
                    process = subprocess.run([SUDO, "-n", "--", *action], env=ENV, stdin=source,
                                             text=True, timeout=7200)
            elif operation == "portable-export":
                path = Path(input("New private ZIP destination (absolute path): "))
                process = export_portable([SUDO, "-n", "--", *action], path)
            else:
                process = invoke([SUDO, "-n", "--", *action],
                                 capture=not stream_install and not interactive and operation != "portable-recover",
                                 stream_stdout=stream_managed, timeout=timeout)
            if operation in PROVIDER_OPERATIONS and process.returncode in protected_engine.PROVIDER_RESULTS:
                raise ProviderOutcome(process.returncode)
            outstanding = operation in {"update", "recover-update", "repair-service"} and process.returncode == UPDATE_CLEANUP_EXIT
            if process.returncode and action[:2] == DPKG_REMOVE[:2]:
                target = action[-1]
                status = invoke([DPKG, "--show", "--showformat=${db:Status-Want} ${db:Status-Status}", target], capture=True)
                fields = status.stdout.split()
                observed = (f" Installed state: {fields[1]}. Selection: {fields[0]}."
                            if status.returncode == 0 and len(fields) == 2 else " Package state is unverified.")
                recovery = (" Reopen SSH setup to restore the managed connection if needed."
                            if plan["kind"] == "ssh-remove" else "")
                raise ValueError(f"Ubuntu refused or could not complete isolated removal of {target}."
                                 f"{observed} Check dependencies and rescan before retrying.{recovery}")
            if process.returncode and not outstanding:
                failure = "administrator-step"
                if plan["kind"] == "managed":
                    from hcm.vendor_model import TOKEN_REFUSED_EXIT

                    if operation == "assign-servers" and process.returncode == TOKEN_REFUSED_EXIT:
                        failure = "model-token"
                    for line in (process.stderr or "").splitlines():
                        marker, _, code_name = line.partition(":")
                        if marker == "HCM-FAILURE" and code_name in protected_engine.FAILURES:
                            failure = code_name
                            break
                    if operation == "resume-removal" and failure == "removal-unstarted" or operation == "remove-managed" and (failure in UNCHANGED_REMOVALS or process.returncode == 2):
                        recovery_hints(state, removal=False)
                    if operation == "update" and not failure.startswith("update-"):
                        recovery_hints(state, updating=False)
                result["failure"] = failure
                result["exitCode"] = process.returncode
                raise ValueError(f"{protected_engine.FAILURES[failure]} Administrator step {index + 1} "
                                 f"of {len(plan['actions'])} failed (exit code {process.returncode}).")
            if plan["kind"] == "ssh" and action == plan["effective_check"]:
                ssh_setup.verify_effective(process.stdout, plan["port"])
            if plan["kind"] == "wsl-restore" and action == plan["backup_check"]:
                if not process.stdout.split() or process.stdout.split()[0] != plan["result_hash"]:
                    raise ValueError("Managed backup digest does not match the recorded original. Preserve the current files and have the original backup and its location verified before restoring.")
            result["completed"].append(action)
            result["remaining"].pop(0)
            write_record(record, {**result, "status": "pending", "message":
                                  "Continuing in the terminal." if result["remaining"] else "Verifying installation state."})
        if plan["kind"] == "managed":
            message = ("Private backup verified. Earlier copies are preserved." if plan.get("operation") == "backup"
                       else "Protected stores and file service are prepared. Agent execution still requires verification.")
            if operation == "update":
                message = "Service updated and both homes restored. Both agents remain stopped."
            if operation == "recover-update":
                message = "The service and both homes are verified. Both agents remain stopped."
            if operation in {"update", "recover-update", "repair-service"}:
                recovery_hints(state, updating=outstanding)
            if plan.get("operation") == "recheck":
                message = "Original boundary verified and incident archived. Previous disclosure remains possible."
            if plan.get("operation") in {"restore", "migrate-storage", "migrate-image"}:
                message = "Both environments and their stores verified. The private rollback backup was preserved."
            if plan.get("operation") == "remove-profile":
                message = "Profile removal verified for " + plan["target"] + ". Shared files were preserved."
            if plan.get("operation") == "credentials":
                message = "Credential removal verified for " + plan["target"] + "."
            if plan.get("operation") == "dispatch":
                message = "Protected dispatch policy saved for " + plan["target"] + "."
            if operation in {"delete-backup", "delete-backups", "delete-retained", "delete-all"}:
                message = "The reviewed deletion finished. Rescan protected storage to check survivors."
                if operation in {"delete-retained", "delete-all"}:
                    recovery_hints(state, {"state": "review-required"})
            if operation == "portable-inspect":
                message = "Portable ZIP inspected. No data was replaced."
            if operation in {"portable-restore", "portable-recover"}:
                message = "Portable operation finished. Check recovery and sign in again after restore."
            if operation == "portable-create":
                receipt = json.loads(process.stdout.strip().splitlines()[-1])
                result["portable"] = {key: receipt[key] for key in ("id", "name", "size", "digest")}
            if operation == "portable-export":
                result["portable"] = {"id": plan["backup"], "exported": True, **json.loads(process.stdout)}
            if operation in {"portable-create", "portable-export"}:
                message = ("Portable ZIP verified. Inspect storage to review it." if operation == "portable-create"
                           else "The private ZIP copy was verified. The managed original remains available.")
            if operation == "inspect-cloud":
                result["providers"] = json.loads(process.stdout)
                message = ("Saved credentials do not prove live acceptance. Use Hermes Desktop in an approved "
                           "Cloud session for additional providers and defaults.")
            if operation == "inspect-storage":
                storage = json.loads(process.stdout)
                if not isinstance(storage, dict) or type(storage.get("logicalBytes")) is not int:
                    raise ValueError("Storage inspection failed. Review recovery and rescan.")
                result["storage"] = storage
                message = "Online estimate only. Review incomplete categories before relying on totals."
            if operation == "inspect-recovery":
                recovery = json.loads(process.stdout)
                if not isinstance(recovery, dict) or not isinstance(recovery.get("state"), str):
                    raise ValueError("The protected recovery records could not be read. Check Activity before retrying.")
                result["detailState"] = recovery.get("detailState", recovery["state"])
                if recovery["state"] in {"removed", "removing", "legacy-removed", "legacy-removing",
                                         "unstarted", "update", "cleanup", "maintenance", "incident",
                                         "installed", "absent"}:
                    result["recovery"] = recovery
                elif result["detailState"] == "backups-only":
                    result["backupSetup"] = recovery
                elif result["detailState"] != "incomplete":
                    raise ValueError("Recovery requires review. Use a compatible package and check the records again.")
                retiring = (recovery["state"] == "removed" or recovery.get("mode") == "keep"
                            and recovery["state"] == "legacy-removed") and retained_status(state) == "removing"
                if retiring:
                    recovery["clientPending"] = True
                    if recovery.get("mode") == "keep":
                        recovery["state"] = "legacy-removing"
                        recovery["remaining"].append("Desktop cleanup")
                else:
                    recovery_hints(state, recovery)
                message = ("Setup is incomplete. Rescan and review protected setup to verify the remaining steps."
                           if result["detailState"] == "incomplete" else "Recovery records checked. Nothing was changed.")
            if operation in UNINSTALL_OPERATIONS:
                from hcm.desktop_client import retire_desktop
                try:
                    retire_desktop(state, plan["desktopTarget"], plan["nonce"])
                except OSError:
                    result["failure"] = "client-retirement"
                    raise ValueError("Both environments were removed, but Desktop cleanup is incomplete. Close managed Desktop, "
                                     "check permissions on the user applications directory, then resume the uninstall.") from None
                recovery_hints(state, removal=("retained", plan.get("removalMode")), updating=False)
                result["detailState"] = "removed" if plan.get("removalMode") else "legacy-removed"
                result["removalMode"] = plan.get("removalMode")
                message = {
                    "backup": "Both environments removed. Their homes are saved in a new private ZIP. Library, Safe, models and earlier backups were kept.",
                    "delete": "Both environments and their data were removed. Library, Safe, models and permanent backups were kept.",
                    "keep": "Managed software removed. All five volumes, assignments and private archives were kept.",
                }.get(plan.get("removalMode"), "Managed software removed. Both homes, all stores and private backups are retained.")
            if operation == "reinstall":
                (state / "managed-retained.json").unlink(missing_ok=True)
                message = "Retained data verified and the protected service reinstalled. Review Desktop and model setup before launching."
            if operation == "recover-transaction":
                message = "The interrupted operation returned to the saved state. Review service status before reopening either environment."
            if operation == "reinstall" and plan.get("choice") not in (None, "reuse"):
                message = ("Hermes reinstalled with new homes. " if plan["choice"] == "fresh" else
                           "Hermes reinstalled and both homes restored. The ZIP was kept. ") + "Dispatch is off. Review Desktop and model setup before launching."
            if operation == "repair-service":
                message = "The protected service and stored data are verified. Launch each gateway from Agents when needed."
            if operation == "system-startup":
                message = "Ubuntu startup setting verified. Running servers and assignments are unchanged."
            if operation == "windows-startup":
                message = "Windows sign-in setting verified. Running servers and assignments are unchanged."
            if operation == "assign-servers":
                message = ("Access is closed. Restart the reviewed servers and workers, then rescan and finish the review."
                           if plan["awaitRestart"] else
                           "Server assignments verified. Choose a server and model in Hermes. Both gateways remain stopped.")
            if operation in {"helper-pair", "helper-unpair"}:
                message = "Windows helper connected." if operation == "helper-pair" else "Windows helper disconnected."
            if operation in PROVIDER_OPERATIONS:
                message = ("Private server approvals updated. Launch Cloud separately." if operation.endswith("-servers") else
                           "Cloud provider settings updated. Authentication and inference remain unverified.")
            if outstanding:
                message += " Temporary recovery data remains. Check the recovery records to retry cleanup."
            result.update(status="verified", message=message)
        elif plan["kind"] == "docker":
            verification = invoke([DPKG, "--show", "--showformat=${db:Status-Status}", "docker.io"], capture=True)
            if verification.returncode or verification.stdout != "installed":
                raise ValueError("Docker package installation could not be verified. Check dpkg -s docker.io and systemctl status docker in Ubuntu, then rescan.")
            result.update(status="verified", message="Docker package installation verified.")
        elif plan["kind"] == "wsl":
            observed = observed_wsl_config()
            if hashlib.sha256(observed.encode()).hexdigest() != plan["result_hash"]:
                raise ValueError("The resulting WSL configuration could not be verified. Compare /etc/wsl.conf with the approved settings and backup before restarting WSL.")
            result.update(status="restart required", message="WSL configuration written. Restart WSL from Windows and verify the settings.", backup=plan["backup"], kind="wsl", mode=plan["mode"], original_hash=plan["original_hash"], result_hash=plan["result_hash"])
        elif plan["kind"] == "wsl-restore":
            target = Path(plan["target"])
            if plan["result_hash"] is None:
                if os.path.lexists(target):
                    raise ValueError("The app-created WSL configuration still exists. Compare /etc/wsl.conf with the approved settings and backup before restarting WSL.")
            elif hashlib.sha256(observed_wsl_config().encode()).hexdigest() != plan["result_hash"]:
                raise ValueError("The restored WSL configuration could not be verified. Compare /etc/wsl.conf with the approved settings and backup before restarting WSL.")
            result.update(status="restart required", message="Original WSL configuration restored. Restart WSL from Windows.")
        elif plan["kind"] == "ssh":
            listeners = invoke(["/usr/bin/ss", "-H", "-ltn"], capture=True)
            if listeners.returncode:
                raise ValueError("SSH listener inspection was unavailable. Check systemctl status ssh.service ssh.socket and sudo ss -ltnp before assuming SSH is off.")
            ssh_setup.verify_listeners(listeners.stdout, plan["port"])
            result.update(status="verified", message=f'Key-only WSL SSH listens on 127.0.0.1:{plan["port"]}.')
        elif plan["kind"] == "remove-linger":
            response = invoke(["/usr/bin/loginctl", "show-user", "-p", "Linger", "--value", plan["owner"]], capture=True)
            if response.returncode or response.stdout.strip() != "no":
                raise ValueError("Could not verify that linger is disabled. Check systemctl --user status and loginctl show-user $USER -p Linger in Ubuntu.")
            result.update(status="verified", message="User linger is disabled.")
        elif plan["kind"] in {"remove-libatomic", "remove-compiler"}:
            package = plan["target"]
            verify_package_removed(package)
            result.update(status="verified", message=f"{package} was removed.")
        elif plan["kind"] == "linger":
            response = invoke(["/usr/bin/loginctl", "show-user", "-p", "Linger", "--value", plan["owner"]], capture=True)
            if response.returncode or response.stdout.strip() != "yes":
                raise ValueError("Linger could not be verified. Check systemctl --user status and loginctl show-user $USER -p Linger in Ubuntu.")
            result.update(status="verified", message="Systemd user linger is enabled.")
        elif plan["kind"] == "legacy-gateway-migrate":
            if os.path.lexists(plan["unit"]):
                raise ValueError("The system gateway definition is still present. Inspect the original systemd unit before repeating removal.")
            result.update(status="verified", message="The selected system gateway unit was removed.")
        elif plan["kind"] == "ssh-remove":
            if ssh_setup.DROP_IN.exists():
                raise ValueError("The managed SSH configuration remains on disk. Review /etc/ssh/sshd_config.d/ and verify SSH is stopped before cleanup.")
            for unit in ("ssh.service", "ssh.socket"):
                status = invoke([ssh_setup.SYSTEMCTL, "show", "-p", "ActiveState", "--value", unit], capture=True)
                if status.stdout.strip() != "inactive":
                    raise ValueError("SSH activation was not verified as inactive. Check systemctl status ssh.service ssh.socket and sudo ss -ltnp before assuming SSH is off.")
            if plan["package"]:
                verify_package_removed(plan["actions"][-1][-1])
            result.update(status="verified", message="Managed SSH activation and configuration were removed.")
        elif plan["kind"] == "agent-sandbox":
            if os.path.lexists(plan["target"]):
                raise ValueError("The profile sandbox still exists. Refresh the parked profile and review its container before removing the profile.")
            result.update(status="verified", message="The selected profile sandbox was removed.")
        else:
            name = plan.get("target") or {"libatomic": "libatomic1", "compiler": "build-essential"}[plan["kind"]]
            response = invoke([DPKG, "--show", "--showformat=${db:Status-Status}", name], capture=True)
            if response.returncode or response.stdout.strip() != "installed":
                raise ValueError("The prerequisite package could not be verified. Check the selected package with dpkg -s <package> and rescan prerequisites.")
            result.update(status="verified", message=f"{name} installation verified.")
    except ProviderOutcome as outcome:
        exit_code = outcome.args[0]
        status, message = protected_engine.PROVIDER_RESULTS[exit_code]
        result.update(status=status, message=message, exitCode=exit_code)
    except PasswordlessPolicy as error:
        result.update(message=str(error), sudoPolicy="passwordless")
    except ValueError as error:
        result["message"] = str(error)
    except InterruptedError:
        result["message"] = "Administrator operation interrupted. Rescan before retrying and keep the terminal open until completion."
    except subprocess.TimeoutExpired:
        result["message"] = "Administrator operation timed out. Check Activity and rescan before repeating any steps."
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        if migration_started and result["status"] != "verified":
            if os.path.lexists(plan["unit"]):
                result["message"] += " The prior unit remains on disk. Review the reactivation commands in the preview."
            else:
                result["message"] += " Recover the prior unit from its private backup after verifying its contents."
        if started and result["status"] != "verified":
            try:
                recovery = invoke([SUDO, "-n", "--", *plan["recovery"]], capture=True)
                if recovery.returncode:
                    result["message"] += " Automatic SSH shutdown failed; inspect listener state immediately."
                elif os.path.lexists(ssh_setup.DROP_IN):
                    if ssh_setup.managed_port(plan["user"]) != plan["port"]:
                        raise ValueError("The SSH drop-in changed during recovery.")
                    cleanup = invoke([SUDO, "-n", "--", *plan["cleanup"][1]], capture=True)
                    if cleanup.returncode:
                        result["message"] += " SSH stopped, but its drop-in could not be removed."
                    else:
                        result["message"] += " Removed the app-created SSH drop-in after shutting down SSH."
            except (OSError, ValueError, subprocess.SubprocessError):
                result["message"] += " SSH recovery was interrupted. Inspect the remaining service state."
        try:
            cleared = invoke([SUDO, "-k"], capture=True).returncode == 0
        except (OSError, subprocess.SubprocessError):
            cleared = False
        if not cleared:
            result["status"] = "failed"
            result["message"] += " Could not invalidate the sudo ticket. Run sudo -k in Ubuntu before retrying."
        if payload is not None:
            payload.unlink(missing_ok=True)
        if plan.get("operation") in PROVIDER_OPERATIONS:
            result["providerFinished"] = True
        write_record(record, result)
    print(result["message"], flush=True)
    success = result["status"] in ("verified", "restart required")
    if cleared and (not success or plan.get("operation") in PROVIDER_OPERATIONS):
        try:
            input("Press Enter to close this window.")
        except (EOFError, OSError, KeyboardInterrupt):
            pass
    return 0 if success else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("state", type=Path)
    parser.add_argument("code")
    args = parser.parse_args()
    if not re.fullmatch("[a-f0-9]{64}", args.code):
        return 1
    try:
        return run(args.state, args.code)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 1


if __name__ == "__main__":
    sys.exit(main())
