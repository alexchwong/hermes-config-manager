"""Closed privileged action list and terminal-only execution."""
import argparse
import hashlib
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

from hcm.workspace import private_directory

SUDO = "/usr/bin/sudo"
APT = "/usr/bin/apt-get"
DPKG = "/usr/bin/dpkg-query"
DEFAULTS = (
    "env_reset, mail_badpass, secure_path=/usr/local/sbin\\:/usr/local/bin"
    "\\:/usr/sbin\\:/usr/bin\\:/sbin\\:/bin\\:/snap/bin, use_pty"
)
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}


def write_record(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        json.dump(value, output, sort_keys=True)
        output.flush()
        os.fsync(output.fileno())
    os.replace(output.name, path)


def code_for(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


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
    policy_commands = [[SUDO, "-k"], [SUDO, "-n", "true"],
                       [SUDO, "-n", "-l", "--", APT, "install", "-y", "docker.io"],
                       [SUDO, "-v"], [SUDO, "-n", "-ll"]]
    actions = [[APT, "install", "-y", "docker.io"]]
    return {"actions": actions, "diagnostics": policy_commands,
            "argv": [[SUDO, "-n", "--", *actions[0]], [SUDO, "-k"]],
            "effect": "Install Ubuntu’s docker.io package. Group membership, sandbox image and engine checks are separate."}


def invoke(args, capture=False, timeout=15):
    return subprocess.run(args, env=ENV, text=True, capture_output=capture, timeout=timeout)


def supported_listing(stdout, owner):
    """Allow only the qualified Ubuntu classic sudo default. Refuse extra rules."""
    expression = (
        rf"Matching Defaults entries for {re.escape(owner)} on [^:\n]+:\n"
        rf"    {re.escape(DEFAULTS)}\n\n"
        rf"User {re.escape(owner)} may run the following commands on [^:\n]+:\n\n"
        r"Sudoers entry: /etc/sudoers\n"
        r"    RunAsUsers: ALL\n    RunAsGroups: ALL\n    Commands:\n\tALL\n"
    )
    return re.fullmatch(expression, stdout) is not None


def verify_policy(plan):
    version = invoke([SUDO, "--version"], capture=True)
    if version.returncode != 0 or not re.match(r"^Sudo version 1\.9\.", version.stdout):
        raise ValueError("This sudo implementation has no verified policy adapter.")
    if invoke([SUDO, "-k"], capture=True).returncode:
        raise ValueError("Could not invalidate sudo authentication.")
    probe = invoke([SUDO, "-n", "true"], capture=True)
    if probe.returncode == 0 or probe.stderr.strip() != "sudo: a password is required":
        raise ValueError("Passwordless or unknown sudo policy.")
    for action in plan["actions"]:
        listing = invoke([SUDO, "-n", "-l", "--", *action], capture=True)
        if listing.returncode == 0 or listing.stderr.strip() != "sudo: a password is required":
            raise ValueError("Passwordless, denied or unknown sudo policy for a planned command.")
    if invoke([SUDO, "-v"], timeout=120).returncode:
        raise ValueError("Sudo authentication failed.")
    listing = invoke([SUDO, "-n", "-ll"], capture=True)
    owner = pwd.getpwuid(os.getuid()).pw_name
    if listing.returncode or not supported_listing(listing.stdout, owner):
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
    plan = docker_plan()
    saved = json.loads(record.read_text())
    nonce = saved.get("plan", {}).get("nonce")
    if not isinstance(nonce, str):
        return 1
    plan["nonce"] = nonce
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
    try:
        print(f"Plan {code[:12]}", flush=True)
        print(plan["effect"], flush=True)
        for args in plan["diagnostics"] + plan["argv"]:
            print(" ".join(args), flush=True)
        verify_policy(plan)
        if docker_plan() != {key: value for key, value in plan.items() if key != "nonce"}:
            raise ValueError("Package state changed during authentication.")
        for action in plan["actions"]:
            process = invoke([SUDO, "-n", "--", *action], capture=True, timeout=900)
            if process.returncode:
                raise ValueError("Package installation failed. Inspect Docker package state.")
            result["completed"].append(action)
            result["remaining"].pop(0)
        verification = invoke([DPKG, "--show", "--showformat=${db:Status-Status}", "docker.io"], capture=True)
        if verification.returncode or verification.stdout != "installed":
            raise ValueError("Docker package installation could not be verified.")
        result.update(status="verified", message="Docker package installation verified.")
    except ValueError as error:
        result["message"] = str(error)
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        try:
            if invoke([SUDO, "-k"], capture=True).returncode:
                result.update(status="failed", message="Could not invalidate the sudo ticket.")
        except (OSError, subprocess.SubprocessError):
            result.update(status="failed", message="Could not invalidate the sudo ticket.")
        finally:
            write_record(record, result)
    print(result["message"], flush=True)
    return 0 if result["status"] == "verified" else 1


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
