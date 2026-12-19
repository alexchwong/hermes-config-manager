"""Per-profile input and output directories. Discovery never creates agent folders."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import stat

from hcm import agents, confinement
from hcm.privilege import write_record
from hcm.providers import inference
from hcm.workspace import identity, Workspace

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


def preview(home, state, request):
    name = request.get("name")
    leaves = [request.get("input"), request.get("output")]
    if not all(isinstance(v, str) and LEAF.fullmatch(v) for v in [name, *leaves]) or leaves[0] == leaves[1]:
        raise ValueError("Use distinct folder names of up to 63 letters, digits, underscores or dashes.")
    entry = profile(home, state, name, workspace_path(home, state))
    directory = Path(entry["profile"])
    if not directory.is_dir() or directory.resolve() != directory or directory.stat().st_uid != os.getuid():
        raise ValueError("Select an existing owner profile without symlinks.")
    workspace = Path(entry["workspace"])
    if state == workspace or state in workspace.parents:
        raise ValueError("Private app state cannot contain the workspace. Choose an ordinary folder under ~/hermes-work without links or mounted filesystems.")
    if not entry["configured"] or Workspace(home, state).preview(str(workspace))["actions"]:
        raise ValueError("Configure or repair the agent workspace first. Review the assigned folder and restore the original owner-controlled workspace.")
    if not entry["folder"]:
        raise ValueError("Identify the profile's inference provider before assigning workspace access.")
    folder = Path(entry["folder"])
    targets = [workspace, folder.parent, folder, *(folder / leaf for leaf in leaves)]
    mounts = set(confinement.mount_paths())
    entries, actions = {}, []
    for path in targets:
        if path.resolve() != path or path in mounts or path == state:
            raise ValueError("Folder assignments cannot cross symlinks or mount points. Choose an ordinary folder under ~/hermes-work without links or mounted filesystems.")
        try:
            info = path.lstat()
        except FileNotFoundError:
            if path in targets[:2]:
                raise ValueError("Restore the managed profile workspace first. Review the assigned folder and restore the original owner-controlled workspace.")
            entries[str(path)] = None
            actions.append(f"Create {path} (mode 700)")
            continue
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_dev != home.stat().st_dev
            or info.st_mode & 0o022
        ):
            raise ValueError("Use an owner-controlled directory inside the workspace.")
        entries[str(path)] = identity(info)
    return {
        "name": name,
        "folder": str(folder),
        "input": leaves[0],
        "output": leaves[1],
        "files": [str(folder / leaf) for leaf in leaves],
        "entries": entries,
        "actions": actions,
        "effect": "Assign these directories under the provider group. Existing data is not moved. Review Docker access separately.",
    }


def apply(home, state, plan):
    if preview(home, state, plan) != plan:
        raise ValueError("The workspace changed. Review the folders again.")
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    with ExitStack() as stack:
        opened = {home: os.open(home, flags)}
        stack.callback(os.close, opened[home])
        for target in plan["files"]:
            parent = home
            for leaf in Path(target).relative_to(home).parts:
                path = parent / leaf
                if path not in opened:
                    if path == state:
                        raise ValueError("The state directory cannot be used for agent folders. Choose an ordinary folder under ~/hermes-work without links or mounted filesystems.")
                    if plan["entries"].get(str(path), False) is None:
                        os.mkdir(leaf, mode=0o700, dir_fd=opened[parent])
                    fd = os.open(leaf, flags, dir_fd=opened[parent])
                    stack.callback(os.close, fd)
                    expected = plan["entries"].get(str(path))
                    if expected and identity(os.fstat(fd)) != expected:
                        raise ValueError("A workspace directory changed. Review the folders again.")
                    opened[path] = fd
                parent = path
        write_record(
            state / f"folders-{plan['name']}.json", {k: plan[k] for k in ("folder", "input", "output")}
        )
    return {"status": "verified", "message": "Input and output folders assigned."}
