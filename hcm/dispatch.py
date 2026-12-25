"""Inspect host dispatch and recover verified file-only journals."""
import hashlib
import json
import os
from pathlib import Path
import subprocess

from hcm.agent_tooling import write_file
from hcm.confinement import load_config, private_text, valid_name
from hcm.discovery import query
from hcm.privilege import write_record
from hcm.providers import inference
from hcm.services import USER_SYSTEMCTL


def homes(home):
    root = home / ".hermes"
    profiles = root / "profiles"
    if root.resolve() != root or profiles.resolve() != profiles:
        raise ValueError("The standard Hermes homes use a symlink. Restore access to the original profile directories without links and rescan.")
    return {"default": root, **{path.name: path for path in sorted(profiles.glob("*"))
                                if valid_name(path.name) and path.is_dir() and (path / "config.yaml").exists()}}


def list_from(config):
    section = config.get("kanban", {})
    if not isinstance(section, dict):
        raise ValueError("A Kanban section is outside the supported layout. Back up the configuration and use a standard Kanban mapping with a list of supported profile names.")
    if "dispatch_profiles" not in section:
        return None
    current = section["dispatch_profiles"]
    if current is None or current == "":
        return []
    if isinstance(current, str):
        current = [name.strip() for name in current.split(",")]
    if not isinstance(current, list) or any(name != "default" and not valid_name(name) for name in current):
        raise ValueError("The dispatch list contains unsupported entries. Back up the configuration and use a standard Kanban mapping with a list of supported profile names.")
    return sorted(set(current))


def configuration(home):
    entries = []
    for name, directory in homes(home).items():
        path = directory / "config.yaml"
        try:
            config = load_config(path)
            selected = list_from(config)
            cloud = inference(config.get("model"))[1] == "Cloud"
            agent = config.get("agent", {})
            enabled = not isinstance(agent, dict) or "kanban" not in (agent.get("disabled_toolsets") or [])
            entries.append({"name": name, "selected": selected, "cloud": cloud, "kanbanTool": enabled})
        except (OSError, ValueError, TypeError):
            entries.append({"name": name, "unknown": True})
    return entries


def running_gateways(profile_homes):
    units = []
    root_pids = set()
    for name in profile_homes:
        unit = "hermes-gateway.service" if name == "default" else f"hermes-gateway-{name}.service"
        state = query([*USER_SYSTEMCTL, "show", "-p", "ActiveState,MainPID", unit])
        if state is None:
            raise ValueError("The user gateway manager cannot be inspected. Check systemctl --user status in Ubuntu before editing dispatch.")
        values = dict(line.split("=", 1) for line in state.splitlines() if "=" in line)
        if values.get("ActiveState") == "active" and values.get("MainPID", "0") != "0":
            units.append(unit)
            root_pids.add(values["MainPID"])
        elif values.get("ActiveState") not in {"inactive", "failed"}:
            raise ValueError("A gateway has an uncertain transition state. Wait for startup or shutdown to finish, then refresh the gateway status.")
    for directory in profile_homes.values():
        pid_path = directory / "gateway.pid"
        if pid_path.exists():
            try:
                value = json.loads(private_text(pid_path, 8192))
                pid = value.get("pid") if isinstance(value, dict) else value
            except (OSError, ValueError):
                raise ValueError("A gateway PID file could not be verified. Identify active gateways and stop them through their normal controls. Preserve unverified PID files.") from None
            if type(pid) is not int or pid <= 0:
                raise ValueError("A gateway PID file has unknown identity. Identify active gateways and stop them through their normal controls. Preserve unverified PID files.")
            if Path(f"/proc/{pid}").exists() and str(pid) not in root_pids:
                raise ValueError("Close on-demand or externally managed gateways before changing dispatch lists.")
    return units


def preview(home, names):
    raise ValueError("Host dispatch edits are retired. Use the protected stores in Agents.")



def recover_interrupted(home, state):
    homes_now = {str(path / "config.yaml") for path in homes(home).values()}
    for operation in sorted(state.glob("agent-operation-*.json"))[-64:]:
        try:
            entry = json.loads(private_text(operation, 131072))
            if entry.get("status") != "pending":
                continue
            plan = entry.get("plan", {})
            if not {"names", "files", "units"}.issubset(plan):
                continue
            backup = state / (operation.stem + "-backup")
            manifest = json.loads(private_text(backup / "rollback.json", 131072))
            if set(manifest) != set(plan["files"]) or not set(manifest).issubset(homes_now):
                continue
            # Unit intervention requires owner review. Leave the entire journal pending.
            if plan["units"] != []:
                continue
            restore = []
            for source, (old_digest, changed_digest, mode) in manifest.items():
                path = Path(source)
                current = private_text(path, 262144)
                content = hashlib.sha256(current.encode()).hexdigest()
                if content == old_digest:
                    continue
                if content != changed_digest:
                    raise ValueError("An interrupted dispatch target was edited outside the app. Keep gateways stopped and compare the current dispatch lists with the private backup before recovery.")
                original = private_text(backup / (hashlib.sha256(os.fsencode(path)).hexdigest() + ".yaml"), 262144)
                if hashlib.sha256(original.encode()).hexdigest() != old_digest:
                    raise ValueError("An interrupted dispatch backup could not be verified. Keep gateways stopped and compare the current dispatch lists with the private backup before recovery.")
                restore.append((path, original, mode))
            for path, original, mode in restore:
                write_file(path, original.encode(), mode)
                if private_text(path, 262144) != original:
                    raise ValueError("Dispatch recovery failed. Compare the configuration with its private backup.")
            write_record(operation, {"status": "restored", "message": "Interrupted dispatch changes were restored."})
        except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
            # Preserve the pending journal whenever the observed state cannot prove recovery is safe.
            continue


def run(home, state, plan, record):
    write_record(record, {"status": "failed", "message": "Host dispatch edits are retired. Use the protected stores in Agents."})
