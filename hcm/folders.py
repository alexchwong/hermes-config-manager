"""Per-profile input and output directories. Discovery never creates agent folders."""

import json
import os
import re

from hcm import agents, confinement
from hcm.providers import inference

LEAF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}")


def read_map(path):
    try:
        entry = json.loads(confinement.private_text(path, 8192))
        return entry if isinstance(entry, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def workspace_path(home, state):
    try:
        return agents.select_workspace(home, state)
    except (OSError, ValueError, RuntimeError):
        return None


def profile(home, state, name, root):
    directory = home / ".hermes"
    if name != "default":
        directory = directory / "profiles" / name
    try:
        config = confinement.load_config(directory / "config.yaml")
    except (OSError, ValueError, RuntimeError):
        config = {}
    provider, locality = inference(config.get("model"))
    terminal = config.get("terminal")
    backend = terminal.get("backend") if isinstance(terminal, dict) else None
    execution = {"local": "Host", "docker": "Docker", "ssh": "SSH"}.get(
        backend if isinstance(backend, str) else "", "Unknown"
    )
    record = read_map(state / f"agent-{name}.json")
    mode = record.get("mode")
    managed = (
        record.get("name") == name
        and mode in ("host", "docker", "cloud")
        and isinstance(record.get("workspace"), str)
        and record.get("status") in ("verified", "login pending")
    )
    policy = confinement.provider_mode(config)
    workspace = home / "hermes-work"
    folder = confinement.agent_directory(workspace, name, policy) if policy else None
    access = "Unknown" if not policy else "Unconfined" if execution == "Host" else "Review"
    if managed and mode == policy and policy and root == workspace and record["workspace"] == str(workspace):
        try:
            expected = confinement.settings(name, mode, workspace, record.get("image", confinement.IMAGE))
            try:
                environment = confinement.private_text(directory / ".env", 262144)
            except FileNotFoundError:
                environment = ""
            confinement.verify_global_policy(home)
            confinement.check_declared(config, environment, expected)
            confinement.verify_bind_sources(expected)
            access = "Configured"
        except (ValueError, OSError, RuntimeError):
            access = "Review"
    saved = read_map(state / f"folders-{name}.json")
    leaves = [saved.get("input"), saved.get("output")]
    if (
        saved.get("folder") != str(folder)
        or leaves[0] == leaves[1]
        or not all(isinstance(leaf, str) and LEAF.fullmatch(leaf) for leaf in leaves)
    ):
        leaves = ["input", "output"]
    ready = False
    try:
        ready = (
            folder is not None
            and root == workspace
            and home in folder.parents
            and folder.resolve() == folder
            and all(
                (folder / leaf).is_dir()
                and not (folder / leaf).is_symlink()
                and (folder / leaf).stat().st_uid == os.getuid()
                for leaf in leaves
            )
        )
    except (OSError, RuntimeError):
        pass
    return {
        "name": name,
        "supported": confinement.valid_name(name),
        "profile": str(directory),
        "provider": provider,
        "locality": locality,
        "execution": execution,
        "managedMode": mode if managed else None,
        "workspace": str(workspace),
        "folder": str(folder) if folder else None,
        "access": access,
        "input": leaves[0],
        "output": leaves[1],
        "ready": ready,
        "configured": root == workspace,
        "readable": bool(config),
    }


def inventory(home, state):
    root = workspace_path(home, state)
    base = home / ".hermes"
    names = ["default"] if (base / "config.yaml").is_file() or (base / ".env").is_file() else []
    profiles = base / "profiles"
    if profiles.is_dir() and profiles.resolve() == profiles:
        names.extend(
            sorted(
                p.name
                for p in profiles.iterdir()
                if p.is_dir() and not p.is_symlink() and p.name != "default" and LEAF.fullmatch(p.name)
            )
        )
    return {
        "workspace": str(root) if root else None,
        "agents": [profile(home, state, name, root) for name in names],
    }
