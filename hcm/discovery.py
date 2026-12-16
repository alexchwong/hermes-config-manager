"""Read-only component discovery. Command arguments and output are never logged."""
import grp
import json
import os
from pathlib import Path
import shutil
import re
import stat
import subprocess
import time
import urllib.error
import urllib.request

try:
    from yaml import YAMLError, safe_load
except ImportError:
    YAMLError = ValueError
    safe_load = None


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


def hermes_details(executable, home):
    if not executable:
        return installer_evidence(executable)
    checkout = home / ".hermes/hermes-agent"
    detail = "Version unavailable from the standard layout."
    if Path(executable) == home / ".local/bin/hermes" and (checkout / ".git").exists():
        version = query(["/usr/bin/git", "-C", str(checkout), "describe", "--tags", "--match", "v[0-9]*"])
        if version and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9]+-g[0-9a-f]+)?", version):
            detail = f"Standard source checkout at {version}."
    return f"{detail} {installer_evidence(executable)}"


def desktop_asset(home):
    release = home / ".hermes/hermes-agent/apps/desktop/release"
    for path in release.glob("linux*-unpacked/*"):
        if path.name.lower() == "hermes" and path.is_file() and os.access(path, os.X_OK):
            return asset("Hermes Desktop", "Detected", str(path))
    return asset("Hermes Desktop", "Unknown", "No supported executable found at the standard Linux path.")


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


def pending_operations(state):
    labels = {"privilege": "Privileged operation", "vendor": "Hermes installation",
              "service": "User service operation", "agent-operation": "Agent operation"}
    pending = []
    for prefix, label in labels.items():
        for record in sorted(state.glob(f"{prefix}-*.json"))[-64:]:
            if not re.fullmatch(rf"{prefix}-[a-f0-9]{{64}}\.json", record.name):
                continue
            try:
                info = record.lstat()
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or info.st_mode & 0o077 or info.st_size > 131072):
                    continue
                entry = json.loads(record.read_text())
                if entry.get("status") == "pending":
                    pending.append(f"{label} {record.stem.rsplit('-', 1)[1][:12]}. Inspect detected state before retrying.")
            except (OSError, ValueError, AttributeError):
                pass
    return pending


def dispatch_list(config, known_profiles):
    if not safe_load:
        return "Unknown. A supported YAML parser is unavailable."
    try:
        info = config.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 262144:
            raise ValueError("Unsupported config file.")
        kanban = (safe_load(config.read_text()) or {}).get("kanban") or {}
        if "dispatch_profiles" not in kanban:
            return "Unset. Check effective eligibility on the installed Hermes version."
        selected = kanban["dispatch_profiles"]
        if selected is None or selected == "" or selected == []:
            return "Empty."
        if isinstance(selected, str):
            selected = [name.strip() for name in selected.split(",")]
        if not isinstance(selected, list) or any(not isinstance(name, str) for name in selected):
            raise ValueError("Unsupported list.")
        matches = sorted(set(selected) & known_profiles)
        detail = "Configured profiles: " + ", ".join(matches) if matches else "No known profiles listed."
        if set(selected) - known_profiles:
            detail += " Unrecognized entries omitted."
        return detail
    except FileNotFoundError:
        return "Unset. No profile configuration file."
    except (OSError, ValueError, YAMLError, TypeError, AttributeError, RecursionError):
        return "Unknown. Could not inspect the dispatch list."


def profile_assets(home, state):
    hermes = home / ".hermes"
    profiles = hermes / "profiles"
    candidates = [("default", hermes)]
    try:
        if profiles.is_symlink():
            raise ValueError("Profile directory is a symlink.")
        for profile in sorted(profiles.iterdir()):
            if len(candidates) >= 128:
                break
            if not profile.is_symlink() and profile.is_dir():
                candidates.append((profile.name, profile))
    except (OSError, ValueError):
        pass
    assets = []
    names = {name for name, _ in candidates}
    for name, directory in candidates:
        if not directory.is_dir() or directory.is_symlink():
            continue
        env = directory / ".env"
        try:
            info = env.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 262144:
                raise ValueError("Unsupported credential file.")
            with env.open() as stream:
                keys = set()
                for entry in stream:
                    match = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", entry)
                    if match:
                        keys.add(match[1])
            detail = "Key names: " + ", ".join(sorted(keys)) if keys else "No credential key names found."
        except FileNotFoundError:
            detail = "No profile credential file."
        except (OSError, ValueError):
            detail = "Unknown. Credential file could not be inspected without reading an unsupported path."
        assets.append(asset(f"Profile {name}", "Detected", detail))
        assets.append(asset(f"Profile {name} Kanban", "Dispatch list", dispatch_list(directory / "config.yaml", names)))
    tools = home / ".local/bin/hermes-agent-setup"
    skill = hermes / "skills/agent-admin/spawn-agent/SKILL.md"
    for label, path in (("Agent setup tool", tools), ("Spawn-agent skill", skill)):
        exists = path.is_file() and not path.is_symlink()
        assets.append(asset(label, "Detected" if exists else "Unknown",
                            str(path) if exists else "No regular file at the standard location."))
    if state is not None:
        for record in sorted(state.glob("workspace-*.json"))[-64:]:
            try:
                info = record.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 8192:
                    continue
                entry = json.loads(record.read_text())
                if entry.get("status") == "verified" and isinstance(entry.get("path"), str):
                    assets.append(asset("Workspace", "Recorded", entry["path"]))
            except (OSError, ValueError, AttributeError):
                pass
    return assets


def model_files(directory):
    if not directory.is_dir() or directory.is_symlink():
        return "No standard directory found."
    count = 0
    total = 0
    visited = 0
    try:
        for current, directories, files in os.walk(directory, followlinks=False):
            visited += len(directories) + len(files)
            if visited > 2048:
                return f"{directory}. Inventory exceeds the discovery limit."
            for filename in files:
                path = Path(current) / filename
                if path.suffix.lower() not in {".gguf", ".safetensors"}:
                    continue
                info = path.lstat()
                if stat.S_ISREG(info.st_mode):
                    count += 1
                    total += info.st_size
    except OSError:
        return f"{directory}. Size could not be inspected."
    return f"{directory}. {count} model files, {total:,} bytes."


def discover(home, platform, state=None):
    hermes = shutil.which("hermes")
    docker = shutil.which("docker")
    profile_root = home / ".hermes/profiles"
    try:
        profiles = [p.name for p in profile_root.iterdir() if not p.is_symlink() and p.is_dir()]
        profile_state = ", ".join(sorted(profiles)) or "No named profiles found."
    except OSError:
        profile_state = "No readable standard profile directory."
    local_docker = [docker, "--host", "unix:///var/run/docker.sock"] if docker else None
    engine = query([*local_docker, "version", "--format", "{{.Server.Version}}"]) if local_docker else None
    image = query([*local_docker, "image", "inspect", "--format", "{{.Id}}",
                   "nousresearch/hermes-sandbox:desktop"]) if local_docker and engine else None
    containers = query([*local_docker, "ps", "--filter", "label=hermes-agent=1",
                        "--format", "{{.ID}} {{.Names}} {{.Status}}"]) if local_docker and engine else None
    linux_models = home / ".lmstudio/models"
    lms = shutil.which("lms") or (str(home / ".lmstudio/bin/lms") if (home / ".lmstudio/bin/lms").is_file() else None)
    try:
        group = grp.getgrnam("docker").gr_gid in (*os.getgroups(), os.getgid())
    except KeyError:
        group = False
    context = query([docker, "context", "show"]) if docker else None
    return [
        asset("Hermes Agent", "Detected" if hermes else "Unknown", hermes_details(hermes, home)),
        asset("Hermes sandbox image", "Present" if image else "Unknown", image or "No verified image on the local engine."),
        asset("Hermes containers", "Observed" if containers is not None else "Unknown",
              containers or "No running containers identified by the Hermes label."),
        desktop_asset(home),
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
        asset("Models", "Standard directory", model_files(linux_models)),
        asset("Inference endpoint", "Loopback", model_endpoint()),
    ] + profile_assets(home, state)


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
