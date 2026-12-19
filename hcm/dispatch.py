"""Review and apply one Kanban dispatch list across the standard gateway homes."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

from hcm.agent_tooling import write_file
from hcm.agents import vendor_environment, vendor_python
from hcm.confinement import load_config, private_text, valid_name
from hcm.discovery import query, safe_load
from hcm.privilege import write_record
from hcm.providers import inference
from hcm.services import USER_SYSTEMCTL
from hcm.workspace import private_directory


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


def edit_list(raw, loaded, names):
    expected = deepcopy(loaded)
    expected.setdefault("kanban", {})["dispatch_profiles"] = names
    try:
        json.loads(raw)
    except json.JSONDecodeError:
        if not safe_load:
            raise ValueError("The preserving YAML editor is unavailable. Run sudo apt install python3-yaml in Ubuntu and restart HCM.")
    else:
        if "kanban" in loaded:
            openings = list(re.finditer(r'"kanban"\s*:\s*', raw))
            if len(openings) != 1:
                raise ValueError("The existing flow-style Kanban section is ambiguous. Back up the configuration and use a standard Kanban mapping with a list of supported profile names.")
            position = openings[0].end()
            _, stop = json.JSONDecoder().raw_decode(raw, position)
            output = raw[:position] + json.dumps(expected["kanban"]) + raw[stop:]
        else:
            position = raw.rfind("}")
            separator = ", " if loaded else ""
            output = raw[:position] + separator + '"kanban": ' + json.dumps(expected["kanban"]) + raw[position:]
        if json.loads(output) != expected:
            raise ValueError("The proposed JSON edit would change unrelated settings. Back up the configuration and use a standard Kanban mapping with a list of supported profile names.")
        return output
    newline = "\r\n" if "\r\n" in raw else "\n"
    entry = "  dispatch_profiles: " + json.dumps(names)
    roots = list(re.finditer(r"(?m)^kanban:[ \t]*(?:#[^\r\n]*)?\r?$", raw))
    if "kanban" not in loaded:
        output = raw + ("" if raw.endswith(newline) else newline) + "kanban:" + newline + entry + newline
    elif len(roots) != 1:
        raise ValueError("The existing Kanban section cannot be edited without preserving its layout. Back up the configuration and use a standard Kanban mapping with a list of supported profile names.")
    else:
        offset = roots[0].end() + 1
        following = re.search(r"(?m)^[^\s#][^\r\n]*:", raw[offset:])
        end = offset + following.start() if following else len(raw)
        section = raw[offset:end]
        if "dispatch_profiles" not in loaded["kanban"]:
            output = raw[:offset] + entry + newline + raw[offset:]
        else:
            match = re.search(r"(?m)^  dispatch_profiles:[ \t]*([^#\r\n]*?)([ \t]*(?:#[^\r\n]*)?)(\r?)$", section)
            if not match:
                raise ValueError("The dispatch list cannot be edited while preserving surrounding text. Back up the configuration and use a standard Kanban mapping with a list of supported profile names.")
            stop = match.end()
            if not match[1].strip():
                block = re.match(r"(?:\n|\r\n)(?:[ \t]+-[ \t]+[^#\r\n]+(?:\r?\n|$))+", section[stop:])
                if block:
                    stop += block.end() - len(newline)
            output = raw[:offset + match.start()] + entry + match[2] + match[3] + raw[offset + stop:]
    if safe_load(output) != expected:
        raise ValueError("The proposed dispatch update would change unrelated configuration. Back up the configuration and use a standard Kanban mapping with a list of supported profile names.")
    return output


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
    selected = configuration(home)
    if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
        raise ValueError("Choose profiles with the dispatch checkboxes.")
    names = sorted(set(names))
    if any(name not in {entry["name"] for entry in selected} for name in names) or any(
        entry.get("unknown") for entry in selected
    ):
        raise ValueError("A selected profile or its dispatch configuration is unavailable. Restore access to the original profile directories without links and rescan.")
    profile_homes = homes(home)
    files = {}
    for directory in profile_homes.values():
        path = directory / "config.yaml"
        raw = private_text(path, 262144)
        config = load_config(path)
        if list_from(config) != names:
            edit_list(raw, config, names)
        files[str(path)] = hashlib.sha256(raw.encode()).hexdigest()
    units = running_gateways(profile_homes)
    warnings = []
    if any(entry["selected"] is None for entry in selected):
        warnings.append("An unset list permits any existing profile.")
    if not names:
        warnings.append("An empty list stops new Kanban claims.")
    for entry in selected:
        if entry["cloud"] and entry["name"] in names:
            warnings.append(f"{entry['name']} may receive assigned data from Kanban.")
        if entry["cloud"] and entry["kanbanTool"]:
            warnings.append(f"{entry['name']} has the Kanban tool enabled.")
    return {"names": names, "files": files, "warnings": warnings, "units": units,
            "actions": [USER_SYSTEMCTL + [verb, unit] for verb in ("stop", "start") for unit in units]}


def service_action(verb, unit):
    status = subprocess.run([*USER_SYSTEMCTL, verb, unit], capture_output=True, timeout=40).returncode
    if status:
        raise ValueError(f"The user gateway could not {verb}. Check systemctl --user status and recent gateway logs before retrying.")


def verify_effective(home, directory, names):
    checkout, python = vendor_python(home)
    code = ("import json; from hermes_cli.kanban_db_dispatch import _dispatch_profile_allowlist;"
            "from hermes_cli.profiles import normalize_profile_name;"
            "result=_dispatch_profile_allowlist(normalize_profile_name);"
            "print(json.dumps(None if result is None else sorted(result)))")
    process = subprocess.run([str(python), "-c", code], cwd=checkout,
                             env=vendor_environment(home, directory), capture_output=True, text=True, timeout=30)
    if process.returncode or json.loads(process.stdout) != names:
        raise ValueError("Hermes did not read back the confirmed dispatch list. Keep gateways stopped and compare the current dispatch lists with the private backup before recovery.")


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
            units = plan["units"]
            if any(unit != "hermes-gateway.service" and not re.fullmatch(
                    r"hermes-gateway-[a-z][a-z0-9-]{1,31}\.service", unit) for unit in units):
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
            if restore:
                for unit in units:
                    service_action("stop", unit)
                for path, original, mode in restore:
                    write_file(path, original.encode(), mode)
                    if private_text(path, 262144) != original:
                        raise ValueError("An interrupted dispatch target did not restore. Keep gateways stopped and compare the current dispatch lists with the private backup before recovery.")
            for unit in units:
                service_action("start", unit)
            write_record(operation, {"status": "restored", "message": "Interrupted dispatch changes were restored."})
        except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
            # Preserve the pending journal whenever the observed state cannot prove recovery is safe.
            continue


def run(home, state, plan, record):
    result = {"status": "failed", "message": "Dispatch update stopped. Check the result of restoration before restarting gateways."}
    saved = {}
    changed = []
    stopped = []
    plan_units = plan["units"]
    try:
        if preview(home, plan["names"]) != plan:
            raise ValueError("Dispatch configuration or gateway state changed after preview. Refresh the current gateway state and approve a new dispatch plan.")
        backup = record.parent / (record.stem + "-backup")
        private_directory(backup)
        manifest = {}
        for key, digest in plan["files"].items():
            path = Path(key)
            raw = private_text(path, 262144)
            if hashlib.sha256(raw.encode()).hexdigest() != digest:
                raise ValueError("A dispatch file changed before backup. Refresh the current gateway state and approve a new dispatch plan.")
            saved[path] = raw, stat.S_IMODE(path.lstat().st_mode)
            write_file(backup / (hashlib.sha256(os.fsencode(path)).hexdigest() + ".yaml"), raw.encode(), 0o600)
            config = load_config(path)
            proposed = raw if list_from(config) == plan["names"] else edit_list(raw, config, plan["names"])
            manifest[key] = [digest, hashlib.sha256(proposed.encode()).hexdigest(), saved[path][1]]
        write_record(backup / "rollback.json", manifest)
        for unit in plan_units:
            service_action("stop", unit)
            stopped.append(unit)
        for path, (raw, mode) in saved.items():
            config = load_config(path)
            if list_from(config) == plan["names"]:
                continue
            output = edit_list(raw, config, plan["names"])
            if private_text(path, 262144) != raw:
                raise ValueError("A dispatch file changed after backup. Refresh the current gateway state and approve a new dispatch plan.")
            changed.append(path)
            write_file(path, output.encode(), mode)
        for path in saved:
            verify_effective(home, path.parent, plan["names"])
        for unit in plan_units:
            service_action("start", unit)
        result = {"status": "verified", "message": "Every gateway home reads the confirmed dispatch list."}
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        if type(error) is ValueError:
            result["message"] = str(error)
        okay = True
        for unit in stopped:
            try:
                service_action("stop", unit)
            except (OSError, ValueError, subprocess.SubprocessError):
                okay = False
        for path in reversed(changed):
            try:
                raw, mode = saved[path]
                write_file(path, raw.encode(), mode)
                okay = (private_text(path, 262144) == raw) and okay
            except (OSError, ValueError):
                okay = False
        for unit in stopped:
            try:
                service_action("start", unit)
            except (OSError, ValueError, subprocess.SubprocessError):
                okay = False
        result["message"] += " Prior state restored." if okay else " Prior state could not be fully restored."
    finally:
        write_record(record, result)
