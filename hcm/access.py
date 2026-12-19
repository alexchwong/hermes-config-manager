"""Review, apply and probe workspace confinement on existing Hermes profiles."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

from hcm import agents, agent_tooling, confinement, folders, hermes_assets
from hcm.discovery import query, safe_load, YAMLError
from hcm.privilege import write_record
from hcm.services import ENGINE, trusted_hermes
from hcm.workspace import private_directory


def replace_terminal(raw, original, terminal):
    """Replace only the top-level terminal mapping, retaining unrelated text."""
    expected = {**original, "terminal": terminal}
    encoded = json.dumps(terminal, sort_keys=True)
    try:
        json.loads(raw)
    except json.JSONDecodeError:
        if not safe_load:
            raise ValueError("Run sudo apt install python3-yaml in Ubuntu and restart HCM before updating this profile.") from None
        newline = "\r\n" if "\r\n" in raw else "\n"
        matches = list(re.finditer(r"(?m)^terminal:[^\r\n]*(?:\r?\n|$)", raw))
        if "terminal" not in original and not matches:
            proposed = raw + newline + "terminal: " + encoded + newline
        elif len(matches) == 1 and isinstance(original.get("terminal"), dict):
            match = matches[0]
            rest = raw[match.end() :]
            following = re.search(r"(?m)^[^\s#]", rest)
            tail = rest[following.start() :] if following else ""
            proposed = raw[: match.start()] + "terminal: " + encoded + newline + tail
        else:
            raise ValueError("The terminal settings cannot be identified safely. Back up the profile and check the terminal section for invalid YAML or duplicate entries.")
        try:
            observed = safe_load(proposed)
        except YAMLError:
            raise ValueError("The YAML profile could not be updated safely. Back up the profile and check the terminal section for invalid YAML or duplicate entries.") from None
    else:
        if "terminal" in original:
            matches = list(re.finditer(r'"terminal"\s*:\s*', raw))
            if len(matches) != 1:
                raise ValueError("The terminal mapping is ambiguous. Back up the profile and check the terminal section for invalid YAML or duplicate entries.")
            start = matches[0].end()
            previous, end = json.JSONDecoder().raw_decode(raw, start)
            if previous != original["terminal"]:
                raise ValueError("The current terminal settings could not be identified. Back up the profile and check the terminal section for invalid YAML or duplicate entries.")
            proposed = raw[:start] + encoded + raw[end:]
        else:
            end = raw.rindex("}")
            proposed = raw[:end] + ("," if original else "") + '"terminal":' + encoded + raw[end:]
        observed = json.loads(proposed)
    if observed != expected:
        raise ValueError("The update would change unrelated profile settings. Back up the profile and check the terminal section for invalid YAML or duplicate entries.")
    return proposed


def preview(home, state, request):
    name = request.get("name")
    if not confinement.valid_name(name):
        raise ValueError("Select a supported profile.")
    workspace = agents.select_workspace(home, state)
    entry = folders.profile(home, state, name, workspace)
    if not entry["folder"]:
        raise ValueError("Identify the inference provider before applying access.")
    if not entry["ready"]:
        raise ValueError("Assign the input and output folders before applying access.")
    folder_plan = folders.preview(home, state, entry)
    if folder_plan["actions"]:
        raise ValueError("Review the agent folders again.")
    profile = Path(entry["profile"])
    config_path = profile / "config.yaml"
    original = confinement.load_config(config_path)
    raw = confinement.private_text(config_path, 262144)
    mode = confinement.provider_mode(original)
    if not mode or str(confinement.agent_directory(workspace, name, mode)) != entry["folder"]:
        raise ValueError("The provider changed during the access review. Refresh the profile and review access using its current provider and folders.")
    confinement.verify_global_policy(home)
    terminal = confinement.settings(name, mode, workspace)
    confinement.verify_bind_sources(terminal)
    try:
        environment = confinement.private_text(profile / ".env", 262144)
    except FileNotFoundError:
        environment = ""
    confinement.check_declared({"terminal": terminal}, environment, terminal)
    replace_terminal(raw, original, terminal)
    record = state / f"agent-{name}.json"
    saved = None
    if os.path.lexists(record):
        previous = confinement.private_text(record, 32768)
        if not entry["managedMode"]:
            raise ValueError("Resolve the incomplete agent record before applying access. Review the previous profile operation and its backup before changing permissions.")
        saved = hashlib.sha256(previous.encode()).hexdigest()
    trusted_hermes(home)
    hermes_assets.require_paused(home)
    image_id = agents.sandbox_image_id(confinement.IMAGE)
    containers = query(
        [
            *ENGINE,
            "ps",
            "-a",
            "--no-trunc",
            "--filter",
            "label=hermes-agent=1",
            "--filter",
            f"label=hermes-profile={name}",
            "--format",
            "{{.ID}}",
        ]
    )
    if containers != "":
        raise ValueError("Close and remove existing containers for this profile before changing access.")
    return {
        "name": name,
        "mode": mode,
        "workspace": str(workspace),
        "folder": entry["folder"],
        "files": [str(config_path)],
        "terminal": terminal,
        "imageId": image_id,
        "before": hashlib.sha256(raw.encode()).hexdigest(),
        "recordDigest": saved,
        "entries": folder_plan["entries"],
        "effect": "Back up the profile and replace its terminal settings with a Docker sandbox. "
        "Only this agent’s own directory is writable. "
        + (
            "Only cloud-agents is shared read-only."
            if mode == "cloud"
            else "Both local-agents and cloud-agents are shared read-only."
        )
        + " A temporary container will verify the mounts. Existing files stay where they are.",
    }


def run(home, state, plan, operation):
    result = {"status": "failed", "message": "Could not verify sandbox access. Check Docker, the sandbox image and folder assignments before using this agent."}
    changed = False
    try:
        if preview(home, state, plan) != plan:
            raise ValueError("The profile, provider or workspace changed. Review access again.")
        name = plan["name"]
        target = Path(plan["files"][0])
        mode = stat.S_IMODE(target.lstat().st_mode)
        original = confinement.load_config(target)
        raw = confinement.private_text(target, 262144)
        if hashlib.sha256(raw.encode()).hexdigest() != plan["before"]:
            raise ValueError("The profile changed before backup. Refresh the profile and review access using its current provider and folders.")
        proposed = replace_terminal(raw, original, plan["terminal"])
        backup = operation.parent / (operation.stem + "-backup")
        private_directory(backup)
        agent_tooling.write_file(backup / "config.yaml", raw.encode(), 0o600)
        agent_tooling.write_file(target, proposed.encode(), 0o600)
        changed = True
        agents.check_docker_probe(home, home / ".hermes", plan)
        if confinement.private_text(target, 262144) != proposed:
            raise ValueError("The profile changed during the access check. Refresh the profile and review access using its current provider and folders.")
        previous = folders.read_map(state / f"agent-{name}.json")
        status = (
            "login pending"
            if previous.get("status") == "login pending" and plan["mode"] == "cloud"
            else "verified"
        )
        write_record(
            state / f"agent-{name}.json",
            {
                "name": name,
                "mode": plan["mode"],
                "status": status,
                "workspace": plan["workspace"],
                "image": confinement.IMAGE,
                "imageId": plan["imageId"],
            },
        )
        result = {"status": "verified", "message": f"Verified Docker workspace access for {name}."}
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        if type(error) is ValueError:
            result["message"] = str(error)
        if changed:
            try:
                if confinement.private_text(target, 262144) != proposed:
                    raise ValueError("Concurrent edit")
                agent_tooling.write_file(target, raw.encode(), mode)
                result["message"] += " Restored the previous configuration."
            except (OSError, ValueError):
                result["message"] += " Check the private configuration backup before retrying."
    finally:
        write_record(operation, result)
