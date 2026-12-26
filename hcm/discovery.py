"""Read-only component discovery. Command arguments and output are never logged."""
from datetime import datetime, timezone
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

from hcm.cloud_boundary import mode_refusal, network_mode
from hcm.protected_engine import FAILURES

try:
    from yaml import YAMLError, safe_load
except ImportError:
    YAMLError = ValueError
    safe_load = None


def query(argv, *, env=None, returncodes=(0,)):
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=4, env=env)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode in returncodes else None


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
    detail = "Version unavailable from the standard layout. Check the application’s version in its own settings and rescan."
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
        return "Unknown. systemctl unavailable. Check systemctl status in Ubuntu. On WSL2 verify systemd is enabled in /etc/wsl.conf."
    args = [systemctl] + (["--user"] if user else [])
    state = query(args + ["show", "--property=LoadState,ActiveState,UnitFileState", name])
    if state is None:
        return "Unknown. Service manager unavailable or refused the query. Check systemctl status in Ubuntu. On WSL2 verify systemd is enabled in /etc/wsl.conf."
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


OPERATION_RECORD = re.compile(
    r"(privilege|vendor|service|agent-operation|model-operation|desktop)-([a-f0-9]{64})\.json"
)
OPERATION_LABEL = {
    "privilege": "Privileged operation", "vendor": "Hermes installation",
    "service": "User service operation", "agent-operation": "Agent operation",
    "model-operation": "Model operation", "desktop": "Desktop installation",
}
MANAGED_OPERATION_LABEL = {
    "dispatch": "Kanban dispatch", "assign-servers": "Model server assignments",
    "helper-pair": "Pair Windows helper", "helper-unpair": "Disconnect Windows helper",
    "windows-startup": "Windows sign-in", "system-startup": "System startup",
    "cloud-approve-servers": "Approve private servers", "cloud-withdraw-servers": "Withdraw private servers",
    "portable-restore": "Restore portable backup", "portable-create": "Create portable backup",
    "inspect-storage": "Check storage", "inspect-cloud": "Check Cloud providers",
    "inspect-recovery": "Check recovery records", "recover-update": "Restore previous service version",
    "uninstall-update": "Uninstall after a cancelled update",
    "install": "Install managed Hermes", "update": "Update protected service",
    "backup": "Create managed backup", "restore": "Restore managed data",
    "migrate-storage": "Migrate storage", "migrate-image": "Migrate equivalent image",
    "recover-transaction": "Recover interrupted maintenance", "repair-service": "Repair protected service",
    "remove-managed": "Remove managed software", "resume-removal": "Resume managed removal",
    "reinstall": "Reinstall managed software", "recheck": "Review isolation incident",
    "cloud-provider": "Configure Cloud provider", "recover-writer": "Recover paused writer",
}


def operation_records(state):
    candidates = []
    for path in state.glob("*.json"):
        if match := OPERATION_RECORD.fullmatch(path.name):
            try:
                candidates.append((path.lstat().st_mtime_ns, path, match))
            except OSError:
                continue
    for _, path, match in sorted(candidates, key=lambda item: (item[0], item[1].name), reverse=True)[:512]:
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, encoding="utf-8") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or info.st_mode & 0o077 or info.st_size > 131072):
                    continue
                entry = json.loads(stream.read(131073))
            if isinstance(entry, dict):
                yield match[1], match[2][:12], entry, info.st_mtime
        except (OSError, ValueError):
            continue


def pending_operations(state):
    return [f"{OPERATION_LABEL[kind]} {code}. Inspect detected state before retrying."
            for kind, code, entry, _ in operation_records(state) if entry.get("status") == "pending"]


# These are fixed public descriptions. Never export terminal instructions, endpoint details or saved messages.
REPORT_REASONS = {
    **FAILURES,
    "helper-port": "The Windows helper listener is occupied. Close the conflicting application and pair again.",
    "helper-server": "The helper could not confirm the server. Check server status and the helper window.",
    "docker-socket": "Cannot verify the Docker socket. Check the Ubuntu engine and its permissions.",
    "docker-operation": "Docker could not complete the operation. Check engine health and available space.",
    "storage-full": "Storage is full. Free space and check storage again.",
    "update-storage-full": "The update ran out of space. Free space and review recovery.",
}


def current_findings(status):
    """Project current protected evidence separately from historical operation outcomes."""
    issues = []

    def add(target, cause, next_step):
        issues.append({"target": target, "cause": cause, "next": next_step})

    if status.get("incident"):
        add("recovery", "Separation failed. Both environments may have been exposed.",
            "Keep both stopped, revoke exposed credentials and review the incident before relaunch.")
        return issues
    if not status.get("checkedAt"):
        add("recovery", "Managed status unavailable.", "Check recovery records before retrying.")
        return issues
    if status.get("publication", {}).get("status") == "stale":
        add("files", "The published copy is stale.", "Check publication before relying on the Local copy.")
    helper = status.get("windowsHelper") or {}
    if helper.get("problem") == "port":
        add("local", REPORT_REASONS["helper-port"], "Review the paired helper.")
    elif helper.get("problem") == "upload":
        add("local", "A Windows upload stalled and was closed.", "Check the server and helper before sending a new request.")
    elif helper.get("state") == "waiting":
        add("local", "The paired helper is disconnected.", "Check the helper window and WSL localhost forwarding.")
    elif helper.get("needed") and helper.get("state") != "connected":
        add("local", "Windows pairing is needed.", "Open the Windows helper and pair it.")
    for row in status.get("environments", []):
        role = row.get("environment")
        if role not in ("cloud", "local"):
            continue
        if row.get("dispatch") == []:
            add("dispatch", role.title() + " dispatch is off.", "Choose profiles to receive automatic tasks.")
        if row.get("launchFailure") or row.get("launchReason"):
            add(role, role.title() + " launch needs review.", "Check provider access and protection before a manual launch.")
        private = row.get("privateServers") or {}
        if private.get("needApproval"):
            add("cloud", "Private servers are blocked pending approval.", "Review the intended private servers.")
        if any((private.get("closed") or {}).values()):
            add("cloud", "A private server could not be verified.", "Check its network and provider status.")
    for key, (cause, next_step) in {
        "unsupported": ("WSL networking is unsupported or unknown.", "Restore default NAT networking and check again."),
        "firewall": ("Cloud protection is unavailable.", "Check nftables and review separation before launch."),
        "own": ("A private server points to this computer.", "Correct the server setting in Cloud Hermes."),
        "exposure": ("A Local server may be reachable by Cloud.", "Keep Cloud stopped and verify loopback-only serving."),
    }.items():
        if key in status.get("networkFindings", []):
            add("cloud", cause, next_step)
    servers = status.get("localServers") or []
    if any(row.get("pending") for row in servers):
        add("local", "A server restart or renewed approval is outstanding.",
            "Check the process and finish the assignment review. Changing models alone needs no reconnect.")
    if any(not row.get("listening") and row.get("role") in ("cloud", "local") for row in servers):
        add("local", "An assigned server is unavailable.", "Check server status and model availability before relaunch.")
    if any(row.get("listening") and not row.get("active") and not row.get("pending")
           and row.get("role") in ("cloud", "local") for row in servers):
        add("local", "Server access is closed.", "Review changed approvals before relaunching a stopped gateway.")
    return issues


def diagnostic_report(state, platform, status_evidence=None):
    statuses = {"refused", "cancelled", "pending", "failed", "verified", "restored", "interrupted", "restart required",
                "installed with findings", "running", "launched", "login pending", "waiting"}
    operations = []
    for kind, code, entry, modified in operation_records(state):
        status = entry.get("status")
        row = {"category": kind, "id": code,
               "status": status if isinstance(status, str) and status in statuses else "unknown",
               "updatedAt": datetime.fromtimestamp(modified, timezone.utc).isoformat()}
        plan = entry.get("plan")
        if kind == "privilege" and isinstance(plan, dict) and plan.get("kind") == "managed":
            operation = plan.get("operation")
            if isinstance(operation, str) and operation in MANAGED_OPERATION_LABEL:
                row["operation"] = MANAGED_OPERATION_LABEL[operation]
            environment = plan.get("environment")
            if environment in ("local", "cloud"):
                row["environment"] = environment.title() + " Hermes"
        for key in ("completed", "remaining"):
            if isinstance(entry.get(key), list):
                row[key] = len(entry[key])
        failure = entry.get("failure")
        if kind == "privilege" and status == "failed" and isinstance(failure, str) and failure in FAILURES:
            row["reason"] = REPORT_REASONS[failure]
            if type(entry.get("exitCode")) is int and -255 <= entry["exitCode"] <= 255:
                row["exitCode"] = entry["exitCode"]
        operations.append(row)
    return {"timeUtc": datetime.now(timezone.utc).isoformat(), "platform": platform,
            "appVersion": (Path(__file__).resolve().parent.parent / "VERSION").read_text().strip(),
            "operations": operations, "findings": current_findings(status_evidence or {})}


def dispatch_list(config, known_profiles):
    if not safe_load:
        return "Unknown. A supported YAML parser is unavailable. Run sudo apt install python3-yaml in Ubuntu and restart HCM."
    try:
        info = config.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 262144:
            raise ValueError("Unsupported config file. Back up the profile and check the YAML structure before rescanning.")
        kanban = (safe_load(config.read_text()) or {}).get("kanban") or {}
        if "dispatch_profiles" not in kanban:
            return "Unset. Check effective eligibility on the installed Hermes version."
        selected = kanban["dispatch_profiles"]
        if selected is None or selected == "" or selected == []:
            return "Empty."
        if isinstance(selected, str):
            selected = [name.strip() for name in selected.split(",")]
        if not isinstance(selected, list) or any(not isinstance(name, str) for name in selected):
            raise ValueError("Unsupported list. Back up the profile and check the YAML structure before rescanning.")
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
            raise ValueError("Profile directory is a symlink. Check that the original profile and credentials belong to your account and use regular files without links.")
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
                raise ValueError("Unsupported credential file. Check that the original profile and credentials belong to your account and use regular files without links.")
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
            detail = "Unknown. Credential file could not be inspected without reading an unsupported path. Check that the original profile and credentials belong to your account and use regular files without links."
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
        return f"{directory}. Size could not be inspected. Check directory access before planning cleanup."
    return f"{directory}. {count} model files, {total:,} bytes."


def gateway_names(user=False):
    manager = ["/usr/bin/systemctl"] + (["--user"] if user else [])
    output = query(manager + ["list-unit-files", "--type=service", "--no-legend", "--no-pager", "hermes*.service"])
    if output is None:
        return None
    return sorted({fields[0] for line in output.splitlines() if (fields := line.split())
                   and re.fullmatch(r"hermes[-a-z0-9]{0,46}\.service", fields[0])})[:32]


DOCKER_PACKAGES = ("docker.io", "docker-ce", "docker-desktop")
DOCKER_SOCKET = Path("/run/docker.sock")


def path_state(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def docker_snap_state():
    snap = Path("/usr/bin/snap")
    if path_state(snap) is None:
        return "absent"
    # A named query fails for a missing snap. Use the catalog's exit status
    # to keep that case distinct from an unavailable snapd.
    catalog = query([str(snap), "list"], env={**os.environ, "LC_ALL": "C"})
    if catalog is None:
        return "unknown"
    if not catalog or catalog.startswith("No snaps are installed yet."):
        return "absent"
    header, *rows = catalog.splitlines()
    if header.split()[:1] != ["Name"]:
        return "invalid"
    return "installed" if any(line.split()[:1] == ["docker"] for line in rows) else "absent"


def docker_evidence():
    """Read ordinary-account evidence shared by the scanner and planner."""
    listing = query(["/usr/bin/dpkg-query", "-W", "-f=${Package} ${db:Status-Status}\\n"])
    package_states = {name: "absent" if listing is not None else "unknown" for name in DOCKER_PACKAGES}
    observed = set()
    for line in (listing or "").splitlines():
        fields = line.split()
        if fields and fields[0] in package_states:
            name = fields[0]
            package_states[name] = fields[1] if len(fields) == 2 and name not in observed else "invalid"
            observed.add(name)
    paths = []
    snap = socket_state = "unknown"
    try:
        snap = docker_snap_state()
        candidates = [shutil.which(name) for name in ("docker", "dockerd")]
        candidates += ["/usr/bin/docker", "/usr/sbin/dockerd", "/snap/bin/docker", "/snap/docker",
                       "/usr/local/bin/docker", "/mnt/wsl/docker-desktop"]
        paths = list(dict.fromkeys(path for path in candidates if path and path_state(Path(path)) is not None))
        info = path_state(DOCKER_SOCKET)
        socket_state = "absent" if info is None else (
            "valid" if stat.S_ISSOCK(info.st_mode) and info.st_uid == 0 else "invalid")
    except OSError:
        socket_state = "unknown"
    # Only failed queries can be disregarded for a responding local engine.
    # Duplicate rows, unfinished transactions and malformed output still block.
    query_failure_only = (
        socket_state == "valid" and snap in {"installed", "absent", "unknown"}
        and (listing is None or snap == "unknown")
        and (listing is None or set(package_states.values()) <= {"absent", "not-installed", "installed", "config-files"})
    )
    return {"packageStates": package_states, "snapState": snap, "inspectionFailureOnly": query_failure_only,
            "paths": paths, "socketState": socket_state}


def docker_absence(evidence):
    packages = evidence["packageStates"]
    states = set(packages.values())
    if (evidence["snapState"] not in {"installed", "absent"} or evidence["socketState"] in {"unknown", "invalid"}
            or states - {"absent", "not-installed", "installed", "config-files"}):
        return "unverified"
    if evidence["paths"] or evidence["snapState"] != "absent" or "installed" in states:
        return "present"
    if evidence["socketState"] == "valid":
        return "socket"
    remaining = [name for name, state in packages.items() if state == "config-files"]
    if remaining == ["docker.io"]:
        return "docker-io-residue"
    return "residue" if remaining else "absent"


def docker_container_counts(output):
    if output is None:
        return None
    counts = {"active": 0, "inactive": 0}
    for line in output.splitlines():
        if line in {"state:running", "state:paused", "state:restarting"}:
            counts["active"] += 1
        elif line in {"state:created", "state:exited", "state:dead"}:
            counts["inactive"] += 1
        else:
            return None
    return counts


def docker_packages():
    sources = []
    for name in ("docker.io", "docker-ce"):
        if query(["/usr/bin/dpkg-query", "--show", "--showformat=${db:Status-Status}", name]) == "installed":
            sources.append(name)
    if Path("/usr/bin/snap").is_file():
        listing = query(["/usr/bin/snap", "list", "docker"])
        if listing and any(line.split()[:1] == ["docker"] for line in listing.splitlines()):
            sources.append("snap-docker")
    return sources


def discover(home, platform, state=None):
    canonical = home / ".local/bin/hermes"
    hermes = shutil.which("hermes") or (str(canonical) if os.path.lexists(canonical) else None)
    docker = shutil.which("docker")
    engine_packages = docker_packages()
    profile_root = home / ".hermes/profiles"
    try:
        profiles = [p.name for p in profile_root.iterdir() if not p.is_symlink() and p.is_dir()]
        profile_state = ", ".join(sorted(profiles)) or "No named profiles found."
    except OSError:
        profile_state = "No readable standard profile directory. Check the profile location and ownership, then rescan."
    local_docker = [docker, "--host", "unix:///var/run/docker.sock"] if docker else None
    engine = query([*local_docker, "version", "--format", "{{.Server.Version}}"]) if local_docker else None
    image = query([*local_docker, "image", "inspect", "--format", "{{.Id}}",
                   "nousresearch/hermes-sandbox:desktop"]) if local_docker and engine else None
    containers = query([*local_docker, "ps", "--filter", "label=hermes-agent=1",
                        "--format", "{{.ID}} {{.Names}} {{.Status}}"]) if local_docker and engine else None
    linux_models = home / ".lmstudio/models"
    try:
        group = grp.getgrnam("docker").gr_gid in (*os.getgroups(), os.getgid())
    except KeyError:
        group = False
    context = query([docker, "context", "show"]) if docker else None
    gateway_assets = []
    for user in (True, False):
        scope = "User gateway" if user else "System gateway"
        names = gateway_names(user=user)
        if names is None:
            gateway_assets.append(asset(scope, "Unknown", "The service catalog could not be read. Check systemctl status and rescan."))
        else:
            gateway_assets.extend(asset(scope, "Unit file", name) for name in names)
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
        asset("Docker packages", "Detected" if engine_packages else "Unknown",
              ", ".join(engine_packages) or "No supported in-distro engine package was identified."),
        asset("Docker context", "Reported" if context else "Unknown",
              f"{context}. Docker Desktop integration is outside the managed engine path."
              if context and ("desktop" in context or "WSL2" in platform)
              else (context or "Docker did not report a context.")),
        asset("Docker group", "Active" if group else "Inactive", "Current process groups only."),
        asset("LM Studio user service", "User service", unit("lmstudio.service", user=True)),
        asset("LM Studio legacy service", "System service", unit("lmstudio.service")),
        asset("Models", "Standard directory", model_files(linux_models)),
        asset("Inference endpoint", "Loopback", model_endpoint()),
    ] + gateway_assets + profile_assets(home, state)


def windows_payload(state):
    path = state / "windows-status.json"
    try:
        info = path.lstat()
        if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 8192:
            return "Unknown. Status file is outside the expected permissions or size."
        payload = json.loads(path.read_text())
        if payload["schema"] != 1 or payload["distro"] != os.environ.get("WSL_DISTRO_NAME"):
            return "Unknown. Status belongs to another distro or schema."
        if payload.get("source") not in (None, "windows-lmstudio") or "winllm" in (payload.get("apps") or {}):
            return "Unknown. Replace the old Windows helper and rescan."
        age = time.time() - payload["recordedAt"]
        if not 0 <= age <= 3600:
            return "Unknown. Windows helper status is stale."
        return payload
    except (OSError, ValueError, KeyError, TypeError):
        return "Unknown. No valid Windows helper status."


def windows_status(state):
    payload = windows_payload(state)
    if not isinstance(payload, dict):
        return payload
    try:
        source = payload.get("source")
        binding = payload.get("sourceBinding")
        message = "The Windows helper reported recently."
        if source == "windows-lmstudio" and binding in ("loopback", "stopped", "unverified"):
            label = "LM Studio"
            message += f" Windows {label} listener: {binding}."
        return message
    except (OSError, ValueError, KeyError, TypeError):
        return "Unknown. No valid Windows helper status."


def wsl_hardening():
    if "wsl2" not in os.uname().release.lower():
        return []
    mode = network_mode()
    refusal = mode_refusal(mode)
    results = [asset("WSL networking", "Unknown" if mode == "unknown" else "Fail" if refusal else "Pass",
                     refusal or "NAT, the supported mode.")]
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
                                 else "The binfmt handler table could not be inspected. Check systemd-binfmt status in Ubuntu before changing WSL settings."))
    except (OSError, IndexError):
        results.append(asset("WSL mount and interop state", "Unknown", "Could not inspect the running distro. Check wsl --list --verbose in Windows PowerShell and reopen the intended distribution."))
    return results
