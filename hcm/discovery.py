"""Read-only component discovery. Command arguments and output are never logged."""
import grp
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import urllib.error
import urllib.request


def query(argv):
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=4, check=True)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return result.stdout.strip()


def asset(name, status, detail):
    return {"name": name, "status": status, "detail": detail}


def installer_evidence(executable):
    if not executable:
        return "Unavailable on PATH"
    resolved = str(Path(executable).resolve())
    owner = query(["dpkg-query", "--search", resolved]) if shutil.which("dpkg-query") else None
    return owner.split(":", 1)[0] if owner else f"Installer unknown. Executable at {resolved}."


def unit(name, user=False):
    systemctl = shutil.which("systemctl")
    if not systemctl:
        return "Unknown. systemctl unavailable."
    args = [systemctl] + (["--user"] if user else [])
    state = query(args + ["show", "--property=LoadState,ActiveState,UnitFileState", name])
    if state is None:
        return "Unknown. Service manager unavailable or refused the query."
    fields = dict(line.split("=", 1) for line in state.splitlines() if "=" in line)
    return ", ".join(filter(None, (fields.get("LoadState"), fields.get("ActiveState"),
                                  fields.get("UnitFileState")))) or "Unknown. No unit state provided."


def model_endpoint():
    try:
        request = urllib.request.Request("http://127.0.0.1:1234/v1/models")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(request, timeout=2) as response:
            payload = json.loads(response.read(65537))
            if isinstance(payload, dict) and isinstance(payload.get("data"), list):
                return "Responding to model-list probe. Generation and server identity unverified."
    except (OSError, ValueError, urllib.error.URLError):
        pass
    return "Unavailable or invalid response. Server ownership unknown."


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def discover(home, platform):
    hermes = shutil.which("hermes")
    docker = shutil.which("docker")
    profile_root = home / ".hermes/profiles"
    try:
        profiles = [p.name for p in profile_root.iterdir() if not p.is_symlink() and p.is_dir()]
        profile_state = ", ".join(sorted(profiles)) or "No named profiles found."
    except OSError:
        profile_state = "No readable standard profile directory."
    engine = query([docker, "version", "--format", "{{.Server.Version}}"]) if docker else None
    linux_models = home / ".lmstudio/models"
    lms = shutil.which("lms") or (str(home / ".lmstudio/bin/lms") if (home / ".lmstudio/bin/lms").is_file() else None)
    try:
        group = grp.getgrnam("docker").gr_gid in (*os.getgroups(), os.getgid())
    except KeyError:
        group = False
    context = query([docker, "context", "show"]) if docker else None
    return [
        asset("Hermes Agent", "Detected" if hermes else "Unknown", installer_evidence(hermes)),
        asset("Hermes Desktop", "Unknown", "Hermes CLI presence alone does not establish Desktop install state."),
        asset("Default gateway", "User service", unit("hermes-gateway.service", user=True)),
        asset("System gateway", "System service", unit("hermes-gateway.service")),
        asset("Profiles", "Standard install layout", profile_state),
        asset("Docker", "Responding" if engine else "Unknown", installer_evidence(docker)),
        asset("Docker context", "Reported" if context else "Unknown",
              f"{context}. Docker Desktop integration is outside the managed engine path."
              if context and ("desktop" in context or "WSL2" in platform)
              else (context or "Docker did not report a context.")),
        asset("Docker group", "Active" if group else "Inactive", "Current process groups only."),
        asset("llmster", "Detected" if lms else "Unknown", lms or "No lms executable in the standard layout or PATH."),
        asset("LM Studio user service", "User service", unit("lmstudio.service", user=True)),
        asset("LM Studio legacy service", "System service", unit("lmstudio.service")),
        asset("Models", "Standard directory", str(linux_models) if linux_models.is_dir() else "No standard directory found."),
        asset("Inference endpoint", "Loopback", model_endpoint()),
    ]


def windows_status(state):
    path = state / "windows-status.json"
    try:
        info = path.lstat()
        if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 8192:
            return "Unknown. Status file is outside the expected permissions or size."
        payload = json.loads(path.read_text())
        if payload["schema"] != 1 or payload["distro"] != os.environ.get("WSL_DISTRO_NAME"):
            return "Unknown. Status belongs to another distro or schema."
        age = time.time() - payload["recordedAt"]
        if not 0 <= age <= 3600:
            return "Unknown. Windows helper status is stale."
        mode = "mirrored" if payload["configuredMode"] == "mirrored" else "unknown"
        return f"Configured mode: {mode}. Effective networking mode remains unverified."
    except (OSError, ValueError, KeyError, TypeError):
        return "Unknown. No valid Windows helper status."


def wsl_hardening():
    if "wsl2" not in os.uname().release.lower():
        return []
    results = []
    try:
        if Path("/proc/1/comm").read_text().strip() == "systemd":
            results.append(asset("Systemd", "Pass", "Running as PID 1."))
        else:
            results.append(asset("Systemd", "Fail", "PID 1 is not systemd."))
    except OSError:
        results.append(asset("Systemd", "Unknown", "PID 1 could not be inspected."))
    try:
        records = Path("/proc/self/mountinfo").read_text().splitlines()
        windows_mounts = []
        binfmt = False
        for record in records:
            fields, _, filesystem = record.partition(" - ")
            path = fields.split()[4]
            if filesystem.startswith("binfmt_misc "):
                binfmt = True
            if path == "/mnt/c" or filesystem.startswith("drvfs ") or (
                    filesystem.startswith("9p ") and "aname=drvfs" in filesystem):
                windows_mounts.append(path)
        results.append(asset("Windows drives", "Fail" if windows_mounts else "Pass",
                             ", ".join(windows_mounts) or "No standard Windows drive mounts detected."))
        interop = Path("/proc/sys/fs/binfmt_misc/WSLInterop")
        if interop.is_file():
            enabled = interop.read_text().splitlines()[0] == "enabled"
            results.append(asset("Windows interop", "Fail" if enabled else "Pass",
                                 "WSLInterop handler is " + ("enabled." if enabled else "disabled.")))
        else:
            results.append(asset("Windows interop", "Unknown",
                                 "No usable WSLInterop handler was reported." if binfmt
                                 else "The binfmt handler table could not be inspected."))
    except (OSError, IndexError):
        results.append(asset("WSL mount and interop state", "Unknown", "Could not inspect the running distro."))
    return results
