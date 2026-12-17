"""Preview and apply scoped edits and deletion for named Hermes profiles."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time

from hcm import confinement, dispatch
from hcm.agent_tooling import write_file
from hcm.agents import check_docker_probe, vendor_environment
from hcm.discovery import query
from hcm.privilege import write_record
from hcm.services import ENGINE, GATEWAY_UNIT, USER_SYSTEMCTL, trusted_hermes
from hcm.vendor import run_bounded
from hcm.workspace import private_directory


def refuse_unreadable_tree(_):
    raise ValueError("The selected tree could not be fully inspected.")


def safe_tree(home, target):
    if target == home or home not in target.parents or target.resolve(strict=True) != target or not target.is_dir():
        raise ValueError("The selected tree is outside its canonical user path.")
    for mount in confinement.mount_paths():
        if mount == target or target in mount.parents:
            raise ValueError("The selected tree contains a mount.")
    visited = 0
    for directory, directories, files in os.walk(target, followlinks=False, onerror=refuse_unreadable_tree):
        visited += len(directories) + len(files)
        if visited > 10000:
            raise ValueError("The selected tree exceeds the inspection limit.")
        for component in (*directories, *files):
            path = Path(directory) / component
            item = path.lstat()
            if path.is_symlink() or not (stat.S_ISREG(item.st_mode) or stat.S_ISDIR(item.st_mode)):
                raise ValueError("The selected tree contains a symlink or special file.")
            if path.name.lower() == "models" or path.suffix.lower() in {".gguf", ".safetensors"}:
                raise ValueError("The selected tree contains model data.")
    info = target.lstat()
    return [info.st_dev, info.st_ino, info.st_uid]


def container_targets(name, expected, profile=None, image=None):
    ids = query([*ENGINE, "ps", "-a", "--no-trunc", "--filter", "label=hermes-agent=1",
                 "--filter", f"label=hermes-profile={name}", "--format", "{{.ID}}"])
    if ids is None:
        if Path("/var/run/docker.sock").exists() or expected and expected["backend"] == "docker":
            raise ValueError("The local Docker engine could not confirm the profile's container state.")
        return []
    matches = ids.splitlines()
    if not matches:
        return []
    if len(matches) != 1 or not expected or expected["backend"] != "docker" or not re.fullmatch(
        r"[a-f0-9]{64}", matches[0]
    ):
        raise ValueError("Container ownership cannot be matched unambiguously to this profile.")
    raw = query([*ENGINE, "container", "inspect", "--format", "{{json .}}", matches[0]])
    if not raw:
        raise ValueError("The matching container could not be inspected.")
    inspected = json.loads(raw)
    confinement.inspect_runtime(inspected, expected, name, os.getuid(), os.getgid(), image, profile)
    return [{"id": matches[0], "running": bool(inspected["State"]["Running"])}]


def rewrite_terminal(raw, terminal, previous):
    configured = json.loads(raw)
    opening = list(re.finditer(r'"terminal"\s*:\s*', raw))
    if len(opening) != 1 or configured.get("terminal") != previous:
        raise ValueError("The terminal settings cannot be edited while preserving unrelated configuration.")
    position = opening[0].end()
    old, stop = json.JSONDecoder().raw_decode(raw, position)
    if old != previous:
        raise ValueError("The terminal configuration is ambiguous.")
    output = raw[:position] + json.dumps(terminal) + raw[stop:]
    configured["terminal"] = terminal
    if json.loads(output) != configured:
        raise ValueError("The proposed terminal edit changes unrelated configuration.")
    return output


def safe_profile(home, state, name):
    if not confinement.valid_name(name) or name == "default":
        raise ValueError("Choose an existing named profile.")
    path = home / ".hermes/profiles" / name
    if path.resolve(strict=True) != path or not path.is_dir() or path.stat().st_uid != os.getuid():
        raise ValueError("The profile folder is outside the supported user-owned layout.")
    record = state / f"agent-{name}.json"
    try:
        entry = json.loads(confinement.private_text(record, 32768))
    except FileNotFoundError:
        entry = None
    if entry is not None and (entry.get("name") != name or entry.get("status") not in {"verified", "login pending"}):
        raise ValueError("The profile has an incomplete or inconsistent operation record.")
    return path, record, entry


def read_optional(path):
    try:
        return confinement.private_text(path, 262144)
    except FileNotFoundError:
        return None


def preview(home, state, action, data):
    name = data.get("name")
    profile, record, entry = safe_profile(home, state, name)
    launcher = trusted_hermes(home)
    expected = None
    own = None
    if entry:
        workspace = Path(entry["workspace"])
        if home not in workspace.parents or workspace.resolve(strict=True) != workspace:
            raise ValueError("The recorded workspace path is outside the supported boundary.")
        mode = entry["mode"]
        expected = confinement.settings(name, mode, workspace, image=entry.get("image", confinement.IMAGE))
        own = workspace / ("cloud-agents" if mode == "cloud" else "local-agents") / name
    containers = container_targets(name, expected, profile, entry.get("imageId") if entry else None)
    config_file = profile / "config.yaml"
    config = confinement.load_config(config_file)
    raw = confinement.private_text(config_file, 262144)
    plan = {"name": name, "profile": str(profile), "record": str(record), "action": action,
            "containers": containers, "config": hashlib.sha256(raw.encode()).hexdigest(),
            "gateway": [launcher, "-p", name, "gateway", "stop"],
            "argv": []}
    if action == "modify":
        if not entry:
            raise ValueError("A mode change needs an app-recorded workspace and confinement policy.")
        repair = data.get("repair", False)
        if type(repair) is not bool:
            raise ValueError("Choose a supported profile modification.")
        new_mode, role, rules = (mode, None, None) if repair else (
            data.get("mode"), data.get("role"), data.get("rules"))
        if repair and mode not in ("docker", "cloud"):
            raise ValueError("Mount repair requires a confined Docker profile.")
        if (new_mode not in ("docker", "host", "cloud")
                or (new_mode == "cloud") != (mode == "cloud")
                or any(text is not None and (not isinstance(text, str) or len(text) > 4096 or "\x00" in text)
                       for text in (role, rules))):
            raise ValueError("Keep the profile kind and choose a supported execution mode, role and rules.")
        safe_tree(home, own)
        selected_image = entry.get("image", confinement.IMAGE) if new_mode == mode else confinement.IMAGE
        terminal = confinement.settings(name, new_mode, workspace, image=selected_image)
        image = entry.get("imageId")
        if repair or new_mode != mode:
            rewrite_terminal(raw, terminal, config.get("terminal"))
        if new_mode != mode:
            if rules is None:
                raise ValueError("Enter the workspace rules to apply with the new execution mode.")
            if new_mode == "docker":
                image = query([*ENGINE, "image", "inspect", "--format", "{{.Id}}", confinement.IMAGE])
                if not image or not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
                    raise ValueError("Verify the local Docker engine and pull the sandbox image first.")
            else:
                image = None
        files = {}
        for path in (profile / "SOUL.md", own / "AGENTS.md"):
            before = read_optional(path)
            files[str(path)] = None if before is None else hashlib.sha256(before.encode()).hexdigest()
        plan.update(mode=new_mode, role=role, rules=rules, files=files, repair=repair,
                    terminal=terminal, workspace=str(workspace), priorMode=mode, imageId=image,
                    effect=("Pause the profile, restore its recorded Docker policy, and verify the mounts."
                            if repair else "Pause profile execution, update the selected role and rules, and verify the execution mode."
                            + (" Host mode uses the Linux account's access, including any active Docker group."
                               if new_mode == "host" else "")))
    elif action == "sandbox-prepare":
        sandbox = profile / "sandboxes"
        plan.update(workspace=False, sandbox=str(sandbox), identity=safe_tree(home, sandbox),
                    effect="Park the profile and stop and remove its identified Docker container before the separate sandbox removal batch.")
    elif action == "delete":
        if not isinstance(data.get("workspace"), bool):
            raise ValueError("Choose whether to delete the workspace as part of this operation.")
        if (profile / "sandboxes").exists():
            raise ValueError("Remove the verified profile sandbox in its separate terminal batch before deleting the profile.")
        snapshot = safe_tree(home, profile)
        for base in (home / ".config/systemd/user", Path("/etc/systemd/system"),
                     Path("/etc/systemd/user"), Path("/usr/lib/systemd/system")):
            if (base / f"hermes-gateway-{name}.service").exists():
                raise ValueError("Remove the profile's installed gateway service through maintenance first.")
        if os.path.lexists(home / ".local/bin" / name):
            raise ValueError("The profile has a wrapper that requires separate identification before deletion.")
        selected = dispatch.configuration(home)
        if any(item.get("unknown") or name in (item["selected"] or []) for item in selected):
            raise ValueError("Remove this profile from the explicit Kanban lists before deleting it.")
        if data["workspace"] and own is None:
            raise ValueError("The workspace of this externally managed profile could not be identified safely.")
        workspace_identity = safe_tree(home, own) if data["workspace"] else None
        gateways = dispatch.running_gateways(dispatch.homes(home))
        default_running = GATEWAY_UNIT in gateways
        plan.update(workspace=data["workspace"], workspacePath=str(own) if own else None,
                    workspaceIdentity=workspace_identity, identity=snapshot,
                    argv=[launcher, "profile", "delete", name, "--yes"],
                    defaultGateway=default_running,
                    gatewayActions=[USER_SYSTEMCTL + [verb, GATEWAY_UNIT] for verb in ("stop", "start", "is-active")]
                    if default_running else [],
                    effect="Delete the named profile and selected containers."
                           + (" Briefly pause the default gateway while Hermes settles the removed profile's routing records."
                              if default_running else "")
                           + (" Delete its workspace data." if data["workspace"] else " Keep its workspace data."))
    else:
        raise ValueError("Unknown profile maintenance operation.")
    return plan


@contextmanager
def paused_profile(home, profile, plan, changes):
    marker = profile / "gateway.parked"
    was_parked = os.path.lexists(marker)
    if was_parked and (not marker.is_file() or marker.is_symlink()):
        raise ValueError("The gateway pause marker has an unexpected identity.")
    if not was_parked:
        descriptor = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
        os.close(descriptor)
    handle = None
    restore_failed = False
    try:
        handle = os.open(profile / "gateway.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_RDONLY, 0o600)
        locked = False
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            locked = True
        else:
            fcntl.flock(handle, fcntl.LOCK_UN)
        pid = read_optional(profile / "gateway.pid")
        if pid is not None or locked:
            process = subprocess.run(
                ["/usr/bin/setpriv", "--no-new-privs", *plan["gateway"]], cwd=home,
                env=vendor_environment(home, home / ".hermes"), stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=40,
            )
            if process.returncode:
                raise ValueError("Hermes could not pause the profile safely.")
        for _ in range(170):
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(.2)
        else:
            raise ValueError("A running gateway still owns this profile.")
        if plan["action"] == "delete":
            # Vendor deletion takes the same lock. The parked marker remains in place.
            fcntl.flock(handle, fcntl.LOCK_UN)
        try:
            yield
        except Exception as error:
            for target, old, mode in reversed(changes):
                try:
                    if old is None:
                        target.unlink(missing_ok=True)
                    else:
                        write_file(target, old.encode(), mode)
                    if read_optional(target) != old:
                        restore_failed = True
                except (OSError, ValueError):
                    restore_failed = True
            if restore_failed:
                raise ValueError("Profile restoration could not be verified. The profile remains parked.") from error
            raise
    finally:
        if handle is not None:
            os.close(handle)
        if (plan["action"] != "sandbox-prepare" and not restore_failed and not was_parked
                and profile.is_dir() and marker.is_file() and not marker.is_symlink()):
            marker.unlink()


def remove_containers(plan):
    for container in plan["containers"]:
        identity = container["id"]
        changed = query([*ENGINE, "container", "inspect", "--format", "{{.State.Running}}", identity])
        if changed != str(container["running"]).lower():
            raise ValueError("A container changed running state after preview.")
        if changed == "true":
            subprocess.run([*ENGINE, "stop", identity], check=True, capture_output=True, timeout=30)
        if query([*ENGINE, "container", "inspect", "--format", "{{.State.Running}}", identity]) != "false":
            raise ValueError("A profile container did not stop.")
        subprocess.run([*ENGINE, "rm", identity], check=True, capture_output=True, timeout=30)
        if query([*ENGINE, "ps", "-a", "--no-trunc", "--filter", f"id={identity}", "--format", "{{.ID}}"]) != "":
            raise ValueError("The container's removal could not be verified.")


@contextmanager
def pause_default_gateway(plan):
    if plan.get("defaultGateway"):
        dispatch.service_action("stop", GATEWAY_UNIT)
        try:
            yield
        finally:
            dispatch.service_action("start", GATEWAY_UNIT)
            if query([*USER_SYSTEMCTL, "is-active", GATEWAY_UNIT]) != "active":
                raise ValueError("The default gateway could not be verified after profile deletion.")
    else:
        yield


def run(home, state, plan, operation):
    result = {"status": "failed", "message": "Profile maintenance stopped. Inspect the current state."}
    changes = []
    try:
        if preview(home, state, plan["action"], plan) != plan:
            raise ValueError("The profile, selected files or gateway state changed after preview.")
        profile = Path(plan["profile"])
        with pause_default_gateway(plan), paused_profile(home, profile, plan, changes):
            remove_containers(plan)
            record = Path(plan["record"])
            if plan["action"] == "sandbox-prepare":
                result = {"status": "verified", "message": "The profile is parked. Preview the separate sandbox removal terminal batch."}
            elif plan["action"] == "delete":
                if safe_tree(home, profile) != plan["identity"]:
                    raise ValueError("The profile tree changed before deletion.")
                status, _ = run_bounded(
                    ["/usr/bin/setpriv", "--no-new-privs", *plan["argv"]], home=home,
                    env=vendor_environment(home, home / ".hermes"), timeout=80)
                if profile.exists():
                    raise ValueError("The vendor command could not remove the profile folder.")
                if status:
                    raise ValueError("The profile folder was removed, but Hermes returned an incomplete removal result.")
                if plan["workspace"]:
                    workspace = Path(plan["workspacePath"])
                    if safe_tree(home, workspace) != plan["workspaceIdentity"]:
                        raise ValueError("The workspace changed and was kept.")
                    shutil.rmtree(workspace)
                record.unlink(missing_ok=True)
                (state / f"folders-{name}.json").unlink(missing_ok=True)
                result = {"status": "verified", "message": "The selected profile and assets were removed."}
            else:
                config = profile / "config.yaml"
                raw = confinement.private_text(config, 262144)
                entry = json.loads(confinement.private_text(record, 32768))
                replacement = raw
                if plan["repair"] or plan["mode"] != plan["priorMode"]:
                    replacement = rewrite_terminal(raw, plan["terminal"], confinement.load_config(config)["terminal"])
                files = list(map(Path, plan["files"]))
                updates = {}
                if raw != replacement:
                    updates[config] = replacement
                for target, key in zip(files, ("role", "rules")):
                    if plan[key] is not None:
                        updates[target] = plan[key] + "\n"
                backup = operation.parent / (operation.stem + "-backup")
                private_directory(backup)
                for target, text in updates.items():
                    old = read_optional(target)
                    digest = plan["config"] if target == config else plan["files"][str(target)]
                    if (None if old is None else hashlib.sha256(old.encode()).hexdigest()) != digest:
                        raise ValueError("An agent file changed after preview.")
                    mode = stat.S_IMODE(target.lstat().st_mode) if old is not None else 0o600
                    if old is not None:
                        write_file(backup / target.name, old.encode(), 0o600)
                    changes.append((target, old, mode))
                    write_file(target, text.encode(), mode)
                confinement.check_declared(confinement.load_config(config), read_optional(profile / ".env") or "", plan["terminal"])
                if plan["repair"] or (plan["mode"] == "docker" and plan["mode"] != plan["priorMode"]):
                    check_docker_probe(home, profile.parent.parent, plan)
                entry["mode"] = plan["mode"]
                entry["imageId"] = plan["imageId"]
                if "docker_image" in plan["terminal"]:
                    entry["image"] = plan["terminal"]["docker_image"]
                else:
                    entry.pop("image", None)
                write_record(record, entry)
                message = ("The recorded Docker policy and mounts were verified."
                           if plan["repair"] else "The profile settings and workspace rules were updated.")
                result = {"status": "verified", "message": message}
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        if type(error) is ValueError:
            result["message"] = str(error)
    finally:
        write_record(operation, result)


def sandbox_identity(home, state, name):
    profile, _, entry = safe_profile(home, state, name)
    marker = profile / "gateway.parked"
    if not marker.is_file() or marker.is_symlink():
        raise ValueError("Prepare sandbox removal and verify the profile is parked first.")
    pid_file = read_optional(profile / "gateway.pid")
    if pid_file is not None:
        info = json.loads(pid_file)
        pid = info.get("pid") if isinstance(info, dict) else info
        if type(pid) is not int or pid <= 0 or Path(f"/proc/{pid}").exists():
            raise ValueError("The parked profile still has a running or unverified gateway.")
    expected = confinement.settings(name, entry["mode"], Path(entry["workspace"]),
                                    image=entry.get("image", confinement.IMAGE)) if entry else None
    if container_targets(name, expected, profile, entry.get("imageId") if entry else None):
        raise ValueError("The profile still has a Docker container.")
    lock = profile / "gateway.lock"
    if os.path.lexists(lock):
        descriptor = os.open(lock, os.O_NOFOLLOW | os.O_RDONLY)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("A running process still holds the profile gateway lock.") from None
        finally:
            os.close(descriptor)
    sandbox = profile / "sandboxes"
    return sandbox, safe_tree(home, sandbox)
