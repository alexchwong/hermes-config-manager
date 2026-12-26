"""Confirmed maintenance operations and private backup management."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess

from hcm import agent_tooling, confinement, hermes_assets, models
from hcm.discovery import docker_packages, gateway_names, query
from hcm.privilege import write_record
from hcm.services import USER_SYSTEMCTL

BACKUP_DIR = re.compile(r"(?:service|privilege|agent-operation|model-operation)-[a-f0-9]{64}-backup")
BACKUP_NAME = re.compile(r"(?:\.env|\.usage\.json|authorized_keys|config\.yaml|[a-f0-9]{64}\.(?:yaml|env)|SKILL\.md|SOUL\.md|AGENTS\.md|hermes-agent-setup|hermes-gateway(?:-[a-z0-9-]{1,32})?\.service|hermes-config-manager-llmster(?:-watchdog)?\.(?:service|timer))")
FLAT_BACKUP = re.compile(r"(?:authorized-keys-[a-f0-9]{64}\.bak|legacy-(?:gateway-)?unit-[a-f0-9]{32}\.service)")


def backup_files(state):
    for directory in sorted(state.iterdir()):
        if FLAT_BACKUP.fullmatch(directory.name):
            info = directory.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077:
                yield directory, info
            continue
        if not BACKUP_DIR.fullmatch(directory.name):
            continue
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            continue
        try:
            journal = json.loads(confinement.private_text(directory.with_name(directory.name[:-7] + ".json"), 131072))
        except (OSError, ValueError):
            continue
        if not isinstance(journal, dict) or journal.get("status") in (None, "pending"):
            continue
        for path in sorted(directory.iterdir()):
            if not BACKUP_NAME.fullmatch(path.name):
                continue
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                continue
            yield path, info


def inventory(state):
    return [{"id": str(path.relative_to(state)), "name": path.name,
             "source": ("legacy service" if path.name.startswith("legacy-") else "authorized keys")
             if path.parent == state else path.parent.name.rsplit("-", 2)[0].replace("-", " "),
             "date": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(),
             "credentialRisk": path.name == ".env" or path.suffix in {".env", ".yaml"},
             "size": info.st_size} for path, info in backup_files(state)]


def detected_assets(home, state):
    launchers = hermes_assets.discovered_launchers(home)
    return {"retiredFiles": list(map(str, agent_tooling.retired_files(home, state))),
            "hermes": [{"launcher": path, "checkout": source} for path, source in launchers.items()],
            "docker": docker_packages(), "gateways": gateway_names() or [],
            "userGateways": gateway_names(user=True) or [], "recoveries": hermes_assets.recoveries(state)}


def retirement(home, state):
    """Recognise only the original HCM user units in the current installation."""
    refused = ("Cannot verify the retired startup files or workload. Inspect systemctl --user status "
               "and the unit files and overrides. Stop independent processes in their own application.")
    marker = state / "model-daemon.json"
    if os.path.lexists(marker):
        owner = json.loads(confinement.private_text(marker, 8192))
        if not isinstance(owner, dict) or type(owner.get("pid")) is not int or owner["pid"] < 2:
            raise ValueError(refused)
        from hcm.managed_inference import process_start
        if process_start(owner["pid"]) is not None:
            raise ValueError(refused)
    units = {}
    for name, target in ((models.TIMER, "timers"), (models.WATCHDOG, None), (models.SERVICE, "default")):
        path = models.unit_path(home, name)
        if not os.path.lexists(path):
            if query(USER_SYSTEMCTL + ["show", "-p", "LoadState", "--value", name]) != "not-found":
                raise ValueError(refused)
            continue
        entry = path.lstat()
        if entry.st_nlink != 1 or entry.st_mode & 0o022:
            raise ValueError(refused)
        raw = confinement.private_text(path, 16384)
        if raw not in (models.unit_files(state)[name], models.unit_files(state, legacy=True)[name]):
            raise ValueError(refused)
        props = "LoadState,FragmentPath,DropInPaths,NeedDaemonReload,ActiveState,UnitFileState,MainPID,ControlPID"
        report = query(USER_SYSTEMCTL + ["show", "--all", "--property=" + props, name])
        fields = dict(line.split("=", 1) for line in (report or "").splitlines() if "=" in line)
        active = fields.get("ActiveState")
        enabled = fields.get("UnitFileState")
        if (fields.get("FragmentPath") != str(path) or fields.get("LoadState") != "loaded"
                or fields.get("DropInPaths") != "" or fields.get("NeedDaemonReload") != "no"
                or active not in {"active", "inactive"}
                or name == models.WATCHDOG and active != "inactive"
                or name != models.TIMER and (fields.get("MainPID"), fields.get("ControlPID")) != ("0", "0")):
            raise ValueError(refused)
        link = None
        if target:
            expected = path.parent / (target + ".target.wants") / name
            if os.path.lexists(expected):
                if (expected.parent.resolve() != expected.parent or not expected.is_symlink()
                        or expected.lstat().st_uid != os.getuid() or expected.resolve() != path):
                    raise ValueError(refused)
                link = str(expected)
            if enabled != ("enabled" if link else "disabled"):
                raise ValueError(refused)
        elif enabled != "static":
            raise ValueError(refused)
        units[name] = dict(path=str(path), identity=[entry.st_dev, entry.st_ino], link=link,
                           active=active, digest=hashlib.sha256(raw.encode()).hexdigest())
    if not units:
        raise ValueError("No HCM model startup files remain. Rescan the installation.")
    return units


def retire_units(home, state, plan, completed):
    # Never use disable --now: it can remove unrelated aliases. Recheck each
    # unit after suppressing the timer, before invoking any stop hook.
    for name, expected in plan["units"].items():
        if retirement(home, state).get(name) != expected:
            raise ValueError("Model startup changed. Review remaining user units before retrying.")
        if expected["active"] == "active":
            models.call(USER_SYSTEMCTL + ["stop", name])
            if retirement(home, state)[name] != {**expected, "active": "inactive"}:
                raise ValueError("Could not verify the stop. Inspect the remaining user units.")
        if expected["link"]:
            Path(expected["link"]).unlink()
            models.call(USER_SYSTEMCTL + ["daemon-reload"])
        if retirement(home, state)[name] != {**expected, "active": "inactive", "link": None}:
            raise ValueError("Check the remaining startup links and user service status.")
        completed.append(name)


def removable(home, state):
    items = {}
    for name in (models.SERVICE, models.WATCHDOG, models.TIMER):
        path = models.unit_path(home, name)
        expected = models.unit_files(state)[name]
        if path.is_file() and confinement.private_text(path, 16384) == expected:
            items[name] = path
    return items


def preview(home, state, request):
    action = request.get("action")
    if not isinstance(action, str):
        raise ValueError("Choose a maintenance operation.")
    if action == "retire-copies":
        files = agent_tooling.retired_files(home, state)
        if not files:
            raise ValueError("There are no verified unchanged helper files to remove. Inspect custom helpers separately rather than forcing removal.")
        return {"action": action, "files": {str(path): hashlib.sha256(data).hexdigest() for path, data in files.items()},
                "settings": list(map(str, files)), "effect": "Back up and remove the listed HCM copies and their exact skill lock. Preserve unrelated registrations."}
    if action == "backups":
        ids = request.get("ids")
        if not isinstance(ids, list) or not ids or any(not isinstance(item, str) for item in ids):
            raise ValueError("Select backups to remove.")
        known = {str(path.relative_to(state)): info for path, info in backup_files(state)}
        if set(ids) - known.keys():
            raise ValueError("A selected backup is unavailable or part of an unfinished operation. Refresh backups and finish pending recovery before deleting any copies.")
        files = {key: [known[key].st_dev, known[key].st_ino, known[key].st_size, known[key].st_mtime_ns]
                 for key in sorted(set(ids))}
        return {"action": action, "ids": sorted(files), "files": files,
                "effect": "Permanently delete only the selected private backups."}
    if action == "windows-key-remove":
        key = request.get("key")
        if not isinstance(key, str) or len(key) > 512:
            raise ValueError("Paste the Ed25519 public key to remove.")
        fields = key.strip().split()
        if len(fields) < 2 or fields[0] != "ssh-ed25519" or not re.fullmatch(r"[A-Za-z0-9+/=]{68}", fields[1]):
            raise ValueError("Paste one valid Ed25519 public key.")
        path = home / ".ssh/authorized_keys"
        if path.resolve() != path:
            raise ValueError("The authorized key file uses a symlink. Check the original authorized_keys file and the selected Windows public key for links or duplicate entries.")
        original = confinement.private_text(path, 65536)
        line = f'from="127.0.0.1,::1" ssh-ed25519 {fields[1]}'
        if sum(row.rstrip("\r\n") == line for row in original.splitlines(keepends=True)) != 1:
            raise ValueError("Exactly one matching, loopback-restricted key is required. Check the original authorized_keys file and the selected Windows public key for links or duplicate entries.")
        return {"action": action, "key": " ".join(fields[:2]), "line": line,
                "path": str(path), "before": hashlib.sha256(original.encode()).hexdigest(),
                "effect": "Remove the matching loopback-only Desktop key and keep a private backup of authorized_keys."}
    if action == "hermes-restore":
        return hermes_assets.restore_plan(home, state, request.get("recovery"))
    if action == "hermes-remove":
        return hermes_assets.preview(home, state, request)
    if action == "gateway-remove":
        unit = request.get("unit")
        if not isinstance(unit, str) or not re.fullmatch(r"hermes-gateway(?:-[a-z0-9-]{1,32})?\.service", unit):
            raise ValueError("Select a discovered user gateway service to remove.")
        target = home / ".config/systemd/user" / unit
        if (target.resolve() != target or not target.is_file()
                or query(USER_SYSTEMCTL + ["show", "-p", "FragmentPath", "--value", unit]) != str(target)
                or query(USER_SYSTEMCTL + ["show", "-p", "DropInPaths", "--value", unit]) != ""):
            raise ValueError("The selected gateway definition is outside the supported user layout. Verify the unit name and executable. Use the original service manager for custom units.")
        raw = confinement.private_text(target, 65536)
        entries = [shlex.split(line.partition("=")[2]) for line in raw.splitlines() if line.startswith("ExecStart=")]
        if len(entries) != 1 or entries[0][-2:] != ["gateway", "run"]:
            raise ValueError("The selected unit is not a recognized Hermes gateway. Verify the unit name and executable. Use the original service manager for custom units.")
        if query(USER_SYSTEMCTL + ["show", "-p", "ActiveState", "--value", unit]) not in {"inactive", "failed"}:
            raise ValueError("Stop the selected user gateway before removing its unit.")
        if query(USER_SYSTEMCTL + ["is-enabled", unit]) != "disabled":
            raise ValueError("Disable the selected user gateway before removing its unit.")
        return {"action": action, "files": [str(target)], "unit": unit, "before": hashlib.sha256(raw.encode()).hexdigest(),
                "argv": [USER_SYSTEMCTL + ["daemon-reload"]],
                "effect": "Back up and remove the stopped user gateway unit. Preserve Hermes configuration and linger."}
    if action == "retire-model-units":
        units = retirement(home, state)
        return {"action": action, "units": units, "settings": list(units),
                "effect": "Stop and disable the listed HCM user automation permanently. Preserve independent software and models."}
    if action == "remove-model-units":
        registered = removable(home, state)
        if not registered:
            raise ValueError("No matching model service files were discovered. Refresh Models and review independent services separately.")
        for unit in registered:
            status = query(USER_SYSTEMCTL + ["show", "-p", "ActiveState", "--value", unit])
            if status not in {"inactive", "failed"}:
                raise ValueError("Stop the selected model source and watchdog before removing the units.")
            enabled = query(USER_SYSTEMCTL + ["is-enabled", unit])
            if enabled not in (None, "disabled", "static"):
                raise ValueError("The model service is still enabled. Disable automatic startup before removing its unit.")
        return {"action": action, "files": list(map(str, registered.values())),
                "argv": [USER_SYSTEMCTL + ["daemon-reload"]],
                "effect": "Remove the matching inactive model service and timer definitions. Preserve the runtime, settings and downloaded weights."}
    raise ValueError("Unknown maintenance operation. Reload HCM and select an available maintenance action.")


def run(home, state, plan, record):
    result = {"status": "failed", "message": "Maintenance stopped. Inspect the remaining assets. Rescan affected files and verify private backups before further cleanup."}
    completed = []
    try:
        if preview(home, state, plan) != plan:
            raise ValueError("The selected maintenance assets changed after preview. Rescan affected files and verify private backups before further cleanup.")
        action = plan["action"]
        if action == "retire-copies":
            files = agent_tooling.retired_files(home, state)
            backup = record.parent / (record.stem + "-backup")
            backup.mkdir(mode=0o700)
            for path, data in files.items():
                if hashlib.sha256(data).hexdigest() != plan["files"][str(path)]:
                    raise ValueError("A helper changed before backup. Rescan affected files and verify private backups before further cleanup.")
                agent_tooling.write_file(backup / path.name, data, 0o600)
            if preview(home, state, plan) != plan:
                raise ValueError("A helper changed during backup. Rescan affected files and verify private backups before further cleanup.")
            for path, data in files.items():
                if path.read_bytes() != data:
                    raise ValueError("A helper changed during removal. Rescan affected files and verify private backups before further cleanup.")
                if path.name == ".usage.json":
                    current = json.loads(data)
                    del current["spawn-agent"]
                    agent_tooling.write_file(path, json.dumps(current).encode(), 0o600)
                else:
                    path.unlink()
                completed.append(path.name)
        elif action == "backups":
            for name in plan["ids"]:
                relative = Path(name)
                filename = relative.name
                handle = os.open(state / relative.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    info = os.stat(filename, dir_fd=handle, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode) or [
                        info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
                    ] != plan["files"][name]:
                        raise ValueError("A backup changed during removal. Rescan affected files and verify private backups before further cleanup.")
                    os.unlink(filename, dir_fd=handle)
                finally:
                    os.close(handle)
                completed.append(name)
        elif action == "windows-key-remove":
            path = Path(plan["path"])
            original = confinement.private_text(path, 65536)
            if hashlib.sha256(original.encode()).hexdigest() != plan["before"]:
                raise ValueError("The authorized key file changed before backup. Rescan affected files and verify private backups before further cleanup.")
            updated = "".join(line for line in original.splitlines(keepends=True)
                              if line.rstrip("\r\n") != plan["line"])
            backup = record.with_name(record.stem + "-backup")
            backup.mkdir(mode=0o700)
            agent_tooling.write_file(backup / "authorized_keys", original.encode(), 0o600)
            try:
                agent_tooling.write_file(path, updated.encode(), 0o600)
                if confinement.private_text(path, 65536) != updated:
                    raise ValueError("The authorized key file could not be verified. Rescan affected files and verify private backups before further cleanup.")
            except (OSError, ValueError):
                agent_tooling.write_file(path, original.encode(), 0o600)
                raise
            completed.append("Desktop key removed")
        elif action == "hermes-restore":
            completed.append(hermes_assets.restore(home, state, plan))
        elif action == "hermes-remove":
            completed.append(hermes_assets.run(home, state, plan, record))
        elif action == "gateway-remove":
            target = Path(plan["files"][0])
            saved = confinement.private_text(target, 65536).encode()
            if hashlib.sha256(saved).hexdigest() != plan["before"]:
                raise ValueError("The user gateway changed before backup. Rescan affected files and verify private backups before further cleanup.")
            backup = record.with_name(record.stem + "-backup")
            backup.mkdir(mode=0o700, exist_ok=True)
            agent_tooling.write_file(backup / target.name, saved, 0o600)
            target.unlink()
            try:
                models.call(plan["argv"][0])
                if query(USER_SYSTEMCTL + ["show", "-p", "LoadState", "--value", plan["unit"]]) != "not-found":
                    raise ValueError("The user gateway unit is still loaded. Check its status and run systemctl --user daemon-reload after reviewing the unit changes.")
            except (OSError, ValueError, subprocess.SubprocessError):
                agent_tooling.write_file(target, saved, 0o600)
                models.call(plan["argv"][0])
                raise
            completed.append("Removed the selected user gateway unit")
        elif action == "retire-model-units":
            retire_units(home, state, plan, completed)
        elif action == "remove-model-units":
            paths = removable(home, state)
            backup = record.with_name(record.stem + "-backup")
            backup.mkdir(mode=0o700, exist_ok=True)
            saved = {}
            try:
                for unit, path in paths.items():
                    raw = confinement.private_text(path, 16384).encode()
                    agent_tooling.write_file(backup / unit, raw, 0o600)
                    saved[path] = raw
                    path.unlink()
                    completed.append(unit)
                subprocess.run(plan["argv"][0], check=True, timeout=30, capture_output=True)
            except (OSError, ValueError, subprocess.SubprocessError):
                for path, raw in saved.items():
                    agent_tooling.write_file(path, raw, 0o600)
                subprocess.run(plan["argv"][0], check=False, timeout=30, capture_output=True)
                completed.clear()
                raise
        result.update(status="verified", message="Maintenance completed. " + ", ".join(completed))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
        if type(error) is ValueError:
            result["message"] = str(error)
        if completed:
            result["message"] += " Completed: " + ", ".join(completed)
    finally:
        write_record(record, result)
