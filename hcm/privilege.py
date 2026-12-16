"""Closed privileged action list and terminal-only execution."""
import argparse
import hashlib
import grp
import json
import os
from pathlib import Path
import pwd
import re
import signal
import stat
import subprocess
import sys
import tempfile

from hcm import ssh_setup
from hcm.ini import HARDENING, merge, observed_wsl_config
from hcm.workspace import private_directory

SUDO = "/usr/bin/sudo"
APT = "/usr/bin/apt-get"
DPKG = "/usr/bin/dpkg-query"
DEFAULTS = (
    "env_reset, mail_badpass, secure_path=/usr/local/sbin\\:/usr/local/bin"
    "\\:/usr/sbin\\:/usr/bin\\:/sbin\\:/bin\\:/snap/bin, use_pty"
)
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
CLASSIC_PASSWORD_REQUIRED = "sudo: a password is required"
RUST_PASSWORD_REQUIRED = "sudo-rs: authentication failed: interaction required"


class PasswordlessPolicy(ValueError):
    """A sudo invocation succeeded immediately after clearing the ticket."""


def write_record(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        json.dump(value, output, sort_keys=True)
        output.flush()
        os.fsync(output.fileno())
    os.replace(output.name, path)


def code_for(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


def with_sudo(actions, effect):
    policy = [[SUDO, "--version"], [SUDO, "-k"], [SUDO, "-n", "true"]]
    policy.extend([[SUDO, "-n", "-l", "--", *action] for action in actions])
    policy.extend([[SUDO, "-v"], [SUDO, "-n", "-ll"]])
    return {"actions": actions, "diagnostics": policy,
            "argv": [[SUDO, "-n", "--", *action] for action in actions] + [[SUDO, "-k"]],
            "effect": effect}


def docker_plan():
    command = [DPKG, "--show", "--showformat=${db:Status-Status}", "docker.io"]
    result = subprocess.run(command, capture_output=True, text=True, timeout=5, env=ENV)
    if result.returncode == 0 and result.stdout == "installed":
        raise ValueError("docker.io is already installed.")
    if result.returncode not in (0, 1) or (result.returncode == 0 and result.stdout != "not-installed"):
        raise ValueError("Docker package state requires inspection before installation.")
    for package in ("docker-ce", "docker-desktop"):
        installed = subprocess.run(command[:-1] + [package], capture_output=True, text=True,
                                   timeout=5, env=ENV)
        if installed.returncode == 0 and installed.stdout != "not-installed":
            raise ValueError("A different Docker package is present. Review it before proceeding.")
    if any(Path(path).exists() for path in ("/snap/docker", "/var/run/docker.sock", "/usr/local/bin/docker")):
        raise ValueError("An existing Docker engine or integration requires inspection.")
    result = with_sudo([[APT, "install", "-y", "docker.io"]],
                       "Install Ubuntu’s docker.io package. Group membership and engine checks are separate.")
    return {**result, "kind": "docker"}


def prerequisite_plan(kind):
    names = {"libatomic": "libatomic1", "compiler": "build-essential"}
    if kind in names:
        name = names[kind]
        result = invoke([DPKG, "--show", "--showformat=${db:Status-Status}", name], capture=True)
        if result.returncode == 0 and result.stdout == "installed":
            raise ValueError(f"{name} is already installed.")
        return {**with_sudo([[APT, "install", "-y", name]], f"Install the {name} package."), "kind": kind}
    owner = pwd.getpwuid(os.getuid()).pw_name
    if not re.fullmatch("[a-z_][a-z0-9_-]{0,31}", owner):
        raise ValueError("The current Linux account name is unsupported for this operation.")
    if kind == "group":
        if not Path("/usr/bin/docker").is_file() or not Path("/usr/sbin/dockerd").is_file():
            raise ValueError("A Linux Docker Engine installation is required.")
        try:
            group = grp.getgrnam("docker")
        except KeyError:
            raise ValueError("The Docker group does not exist.") from None
        if owner in group.gr_mem or group.gr_gid in (*os.getgroups(), os.getgid()):
            raise ValueError("Docker group membership already exists. Sign out and sign in again if needed.")
        return {**with_sudo([["/usr/sbin/usermod", "-aG", "docker", owner]],
                            "The Docker group grants root-equivalent access. Sign out and back in after this change."),
                "kind": kind, "owner": owner, "gid": group.gr_gid}
    if kind == "linger":
        status = invoke(["/usr/bin/loginctl", "show-user", "-p", "Linger", "--value", owner], capture=True)
        if status.returncode or status.stdout.strip() not in {"yes", "no"}:
            raise ValueError("The running systemd session and current linger state must be verified.")
        if status.stdout.strip() == "yes":
            raise ValueError("User service linger is already enabled.")
        return {**with_sudo([["/usr/bin/loginctl", "enable-linger", owner]],
                            "Allow systemd user services for this account to continue after logout."),
                "kind": kind, "owner": owner}
    raise ValueError("Unknown prerequisite.")


def wsl_plan(state, nonce):
    if "wsl2" not in os.uname().release.lower():
        raise ValueError("WSL hardening applies only when running in WSL2.")
    if not re.fullmatch("[a-f0-9]{32}", nonce):
        raise ValueError("Invalid WSL plan identifier.")
    config = Path("/etc/wsl.conf")
    original = observed_wsl_config(config)
    replacement = merge(original)
    if original == replacement:
        raise ValueError("The file already requests these settings. Verify effective state after a restart.")
    pending = Path(f"/etc/wsl.conf.hcm-pending-{nonce}")
    backup = Path(f"/etc/wsl.conf.hcm-backup-{nonce}")
    payload = state / f"wsl-input-{nonce}"
    if os.path.lexists(pending) or os.path.lexists(backup):
        raise ValueError("WSL configuration staging files already exist.")
    actions = []
    mode = "0644"
    if config.exists():
        info = config.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_gid != 0
                or stat.S_IMODE(info.st_mode) not in (0o600, 0o640, 0o644)):
            raise ValueError("The existing WSL config has unsupported ownership or permissions.")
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
        raise ValueError("WSL configuration changed while staging.")
    replacement = merge(original)
    if hashlib.sha256(replacement.encode()).hexdigest() != plan["result_hash"]:
        raise ValueError("WSL output changed while staging.")
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(replacement.encode())
        output.flush()
        os.fsync(output.fileno())
    return path


def ssh_plan(state, nonce):
    if "wsl2" not in os.uname().release.lower():
        raise ValueError("Same-machine SSH setup is available only under WSL2.")
    owner, source, steps, check, recovery = ssh_setup.plan_parts(state, nonce)
    plan = with_sudo(steps, "Install a dedicated loopback-only, key-only WSL SSH service.")
    plan["argv"].insert(-1, [SUDO, "-n", "--", *recovery])
    return {**plan, "kind": "ssh", "nonce": nonce, "user": owner, "source": str(source),
            "configuration": ssh_setup.content(owner), "recovery": recovery, "effective_check": check}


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
        raise ValueError("WSL restoration applies only inside WSL2.")
    if not isinstance(nonce, str) or not re.fullmatch("[a-f0-9]{32}", nonce):
        raise ValueError("Invalid WSL plan identifier.")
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
        raise ValueError("No app-recorded WSL hardening change is available to restore.")
    _, prior_code, prior = max(candidates, key=lambda candidate: candidate[0])
    config = Path("/etc/wsl.conf")
    if not config.is_file() or config.is_symlink():
        raise ValueError("The managed WSL configuration is unavailable.")
    current_hash = hashlib.sha256(observed_wsl_config().encode()).hexdigest()
    if current_hash != prior.get("result_hash"):
        raise ValueError("WSL configuration changed after setup. Review and restore it manually.")
    backup = prior.get("backup")
    original_hash = prior.get("original_hash")
    mode = prior.get("mode")
    backup_check = None
    if backup:
        if not re.fullmatch(r"/etc/wsl\.conf\.hcm-backup-[a-f0-9]{32}", backup):
            raise ValueError("Invalid managed backup path.")
        info = Path(backup).lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_gid != 0
                or stat.S_IMODE(info.st_mode) != 0o600 or mode not in ("0600", "0640", "0644")
                or not isinstance(original_hash, str) or not re.fullmatch("[a-f0-9]{64}", original_hash)):
            raise ValueError("Managed backup metadata is outside the verified boundary.")
        staging = Path(f"/etc/wsl.conf.hcm-restore-{nonce}")
        if os.path.lexists(staging):
            raise ValueError("WSL recovery staging file already exists.")
        backup_check = ["/usr/bin/sha256sum", "--", backup]
        actions = [backup_check, ["/usr/bin/install", "-m", mode, "--", backup, str(staging)],
                   ["/usr/bin/mv", "-T", "--", str(staging), str(config)]]
    else:
        actions = [["/usr/bin/rm", "--", str(config)]]
    return {**with_sudo(actions, "Restore the recorded WSL configuration. Restart WSL from Windows afterward."),
            "kind": "wsl-restore", "nonce": nonce, "source_code": prior_code, "target": str(config),
            "backup": backup, "backup_check": backup_check, "result_hash": original_hash if backup else None}


def current_plan(state, plan):
    if plan.get("kind") == "docker":
        return {**docker_plan(), "nonce": plan.get("nonce")}
    if plan.get("kind") == "wsl":
        return wsl_plan(state, plan.get("nonce"))
    if plan.get("kind") == "wsl-restore":
        return wsl_restore_plan(state, plan.get("nonce"), plan.get("source_code"))
    if plan.get("kind") == "ssh":
        return ssh_plan(state, plan.get("nonce"))
    if plan.get("kind") in {"group", "linger", "libatomic", "compiler"}:
        return {**prerequisite_plan(plan["kind"]), "nonce": plan.get("nonce")}
    if plan.get("kind") == "agent-sandbox":
        return agent_sandbox_plan(state, plan.get("name"), plan.get("nonce"))

    raise ValueError("Unknown privileged operation.")


def agent_sandbox_plan(state, name, nonce):
    from hcm.profile_management import sandbox_identity

    home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve(strict=True)
    sandbox, identity = sandbox_identity(home, state, name)
    return {**with_sudo([["/usr/bin/rm", "-rf", "--one-file-system", "--", str(sandbox)]],
                       "Delete only the parked profile's inspected sandbox tree."),
            "kind": "agent-sandbox", "name": name, "nonce": nonce, "identity": identity, "target": str(sandbox)}


def invoke(args, capture=False, timeout=15):
    return subprocess.run(args, env=ENV, text=True, capture_output=capture, timeout=timeout)


def supported_listing(stdout, owner, rust=False):
    """Allow one password-required rule with the qualified ticket scope."""
    header = rf"User {re.escape(owner)} may run the following commands on [^:\n]+:\n\n"
    if rust:
        # sudo-rs 0.2.2 scopes timestamps to the controlling terminal or parent
        # process in RecordScope::for_process. It has no configurable global scope.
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


def verify_policy(plan):
    version = invoke([SUDO, "--version"], capture=True)
    rust = version.stderr.strip() == "sudo-rs 0.2.2" and not version.stdout.strip()
    if version.returncode != 0 or not (rust or re.match(r"^Sudo version 1\.9\.", version.stdout)):
        raise ValueError("This sudo implementation has no verified policy adapter.")
    password_required = RUST_PASSWORD_REQUIRED if rust else CLASSIC_PASSWORD_REQUIRED
    if invoke([SUDO, "-k"], capture=True).returncode:
        raise ValueError("Could not invalidate sudo authentication.")
    probe = invoke([SUDO, "-n", "true"], capture=True)
    if probe.returncode == 0:
        raise PasswordlessPolicy("Passwordless or unknown sudo policy.")
    if probe.stderr.strip() != password_required:
        raise ValueError("Passwordless or unknown sudo policy.")
    for action in plan["actions"]:
        listing = invoke([SUDO, "-n", "-l", "--", *action], capture=True)
        if listing.returncode == 0 or listing.stderr.strip() != password_required:
            raise ValueError("Passwordless, denied or unknown sudo policy for a planned command.")
    if invoke([SUDO, "-v"], timeout=120).returncode:
        raise ValueError("Sudo authentication failed.")
    listing = invoke([SUDO, "-n", "-ll"], capture=True)
    owner = pwd.getpwuid(os.getuid()).pw_name
    if listing.returncode or not supported_listing(listing.stdout, owner, rust):
        raise ValueError("Effective sudo policy is outside the supported password-required policy.")


def stop_for_signal(*_):
    raise InterruptedError("Terminal closed.")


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
    plan = current_plan(state, saved.get("plan", {}))
    if saved != {"status": "pending", "plan": plan} or code_for(plan) != code:
        return 1
    result = {"status": "failed", "completed": [], "remaining": plan["actions"],
              "message": "Batch interrupted or refused."}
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
    try:
        print(f"Plan {code[:12]}", flush=True)
        print(plan["effect"], flush=True)
        for args in plan["diagnostics"] + plan["argv"]:
            print(" ".join(args), flush=True)
        verify_policy(plan)
        if current_plan(state, plan) != plan:
            raise ValueError("Target state changed during authentication.")
        if plan["kind"] == "wsl":
            payload = materialize_wsl(state, plan)
        elif plan["kind"] == "ssh":
            payload = materialize_ssh(plan)
        for action in plan["actions"]:
            if plan["kind"] == "ssh":
                started = True
            process = invoke([SUDO, "-n", "--", *action], capture=True, timeout=900)
            if process.returncode:
                raise ValueError("Privileged operation failed. Inspect completed steps before retrying.")
            if plan["kind"] == "ssh" and action == plan["effective_check"]:
                ssh_setup.verify_effective(process.stdout)
            if plan["kind"] == "wsl-restore" and action == plan["backup_check"]:
                if not process.stdout.split() or process.stdout.split()[0] != plan["result_hash"]:
                    raise ValueError("Managed backup digest does not match the recorded original.")
            result["completed"].append(action)
            result["remaining"].pop(0)
        if plan["kind"] == "docker":
            verification = invoke([DPKG, "--show", "--showformat=${db:Status-Status}", "docker.io"], capture=True)
            if verification.returncode or verification.stdout != "installed":
                raise ValueError("Docker package installation could not be verified.")
            result.update(status="verified", message="Docker package installation verified.")
        elif plan["kind"] == "wsl":
            observed = observed_wsl_config()
            if hashlib.sha256(observed.encode()).hexdigest() != plan["result_hash"]:
                raise ValueError("The resulting WSL configuration could not be verified.")
            result.update(status="restart required", message="WSL configuration written. Restart WSL from Windows and verify the settings.", backup=plan["backup"], kind="wsl", mode=plan["mode"], original_hash=plan["original_hash"], result_hash=plan["result_hash"])
        elif plan["kind"] == "wsl-restore":
            target = Path(plan["target"])
            if plan["result_hash"] is None:
                if os.path.lexists(target):
                    raise ValueError("The app-created WSL configuration still exists.")
            elif hashlib.sha256(observed_wsl_config().encode()).hexdigest() != plan["result_hash"]:
                raise ValueError("The restored WSL configuration could not be verified.")
            result.update(status="restart required", message="Original WSL configuration restored. Restart WSL from Windows.")
        elif plan["kind"] == "ssh":
            listeners = invoke(["/usr/bin/ss", "-H", "-ltn"], capture=True)
            if listeners.returncode:
                raise ValueError("SSH listener inspection was unavailable.")
            ssh_setup.verify_listeners(listeners.stdout)
            result.update(status="verified", message="Key-only WSL SSH listens on 127.0.0.1:2222.")
        elif plan["kind"] == "group":
            group = grp.getgrnam("docker")
            if group.gr_gid != plan["gid"] or plan["owner"] not in group.gr_mem:
                raise ValueError("Docker group membership could not be verified.")
            result.update(status="restart required", message="Membership saved. Re-login and verify the active Docker group.")
        elif plan["kind"] == "linger":
            response = invoke(["/usr/bin/loginctl", "show-user", "-p", "Linger", "--value", plan["owner"]], capture=True)
            if response.returncode or response.stdout.strip() != "yes":
                raise ValueError("Linger could not be verified.")
            result.update(status="verified", message="Systemd user linger is enabled.")
        elif plan["kind"] == "agent-sandbox":
            if os.path.lexists(plan["target"]):
                raise ValueError("The profile sandbox still exists.")
            result.update(status="verified", message="The selected profile sandbox was removed.")
        else:
            name = {"libatomic": "libatomic1", "compiler": "build-essential"}[plan["kind"]]
            response = invoke([DPKG, "--show", "--showformat=${db:Status-Status}", name], capture=True)
            if response.returncode or response.stdout.strip() != "installed":
                raise ValueError("The prerequisite package could not be verified.")
            result.update(status="verified", message=f"{name} installation verified.")
    except PasswordlessPolicy as error:
        result.update(message=str(error), sudoPolicy="passwordless")
    except ValueError as error:
        result["message"] = str(error)
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        if started and result["status"] != "verified":
            try:
                recovery = invoke([SUDO, "-n", "--", *plan["recovery"]], capture=True)
                if recovery.returncode:
                    result["message"] += " Automatic SSH shutdown failed; inspect listener state immediately."
            except (OSError, subprocess.SubprocessError):
                result["message"] += " Automatic SSH shutdown was interrupted."
        try:
            if invoke([SUDO, "-k"], capture=True).returncode:
                result.update(status="failed", message="Could not invalidate the sudo ticket.")
        except (OSError, subprocess.SubprocessError):
            result.update(status="failed", message="Could not invalidate the sudo ticket.")
        finally:
            if payload is not None:
                payload.unlink(missing_ok=True)
            write_record(record, result)
    print(result["message"], flush=True)
    return 0 if result["status"] in ("verified", "restart required") else 1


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
