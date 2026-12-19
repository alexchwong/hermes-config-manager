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
import tempfile

from hcm import agent_tooling, confinement, hermes_assets, models, privacy, services
from hcm.agents import check_docker_probe, vendor_environment
from hcm.discovery import docker_packages, gateway_names, query
from hcm.privilege import write_record
from hcm.services import ENGINE, USER_SYSTEMCTL, trusted_hermes
from hcm.vendor import run_bounded, tool_path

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


def recorded_docker_profiles(home, state):
    records = []
    images = set()
    for file in sorted(state.glob("agent-*.json")):
        name = file.stem.removeprefix("agent-")
        if not confinement.valid_name(name) or name.startswith("operation-"):
            continue
        item = json.loads(confinement.private_text(file, 32768))
        if item.get("mode") not in {"docker", "cloud"}:
            continue
        if item.get("name") != name or item.get("status") not in {"verified", "login pending"}:
            raise ValueError("An incomplete agent operation needs review before updating images. Review the previous agent operation and complete recovery first.")
        profile = home / ".hermes" if name == "default" else home / ".hermes/profiles" / name
        configured = confinement.load_config(profile / "config.yaml")
        image = (configured.get("terminal") or {}).get("docker_image")
        terminal = confinement.settings(name, item["mode"], Path(item["workspace"]), image=image)
        try:
            env = confinement.private_text(profile / ".env", 262144)
        except FileNotFoundError:
            env = ""
        confinement.check_declared(configured, env, terminal)
        confinement.verify_bind_sources(terminal)
        containers = query([*ENGINE, "ps", "-a", "--no-trunc", "--filter", "label=hermes-agent=1",
                            "--filter", f"label=hermes-profile={name}", "--format", "{{.ID}}"])
        if containers is None or containers:
            raise ValueError(f"Park {name} and remove its identified container through profile maintenance before updating its image.")
        images.add(image)
        records.append({"name": name, "image": image, "mode": item["mode"], "workspace": item["workspace"],
                        "terminal": terminal, "record": item})
    return records, sorted(images or {confinement.IMAGE})


def refresh_docker_images(home, state, plan):
    for argv in plan["argv"]:
        subprocess.run(argv, check=True, timeout=900, capture_output=True, stdin=subprocess.DEVNULL)
    digests = {}
    for image in plan["images"]:
        digest = query(ENGINE + ["image", "inspect", "--format", "{{.Id}}", image])
        if not digest or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
            raise ValueError("A pulled image could not be verified. Do not start the image. Check registry access and repeat the approved pull.")
        digests[image] = digest
    if preview(home, state, plan) != plan:
        raise ValueError("The configured profile images or container state changed during the pull. Pause affected agents and preview the image update again.")
    verified = []
    for profile in plan["profiles"]:
        updated = {**profile, "imageId": digests[profile["image"]]}
        check_docker_probe(home, home / ".hermes", updated)
        verified.append(updated)
    published = []
    try:
        for profile in verified:
            path = state / f"agent-{profile['name']}.json"
            old = profile["record"]
            write_record(path, {**old, "image": profile["image"], "imageId": profile["imageId"]})
            published.append((path, old))
    except OSError:
        for path, old in reversed(published):
            write_record(path, old)
        raise
    return [f"{image} {digest}" for image, digest in digests.items()]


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
    if action == "image":
        hermes_assets.require_paused(home)
        profiles, images = recorded_docker_profiles(home, state)
        if query(ENGINE + ["version", "--format", "{{.Server.Version}}"]) is None:
            raise ValueError("The in-distro Docker engine is unavailable. Check systemctl status docker. If installed but stopped, run sudo systemctl start docker in Ubuntu.")
        return {"action": action, "profiles": profiles, "images": images,
                "argv": [ENGINE + ["pull", image] for image in images],
                "effect": "Pull each configured Hermes sandbox image, verify isolated profile containers and record the verified image IDs."}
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
    if action in {"hermes-remove", "hermes-replace"}:
        return hermes_assets.preview(home, state, request)
    if action == "hermes-update":
        launcher = trusted_hermes(home)
        hermes_assets.require_paused(home)
        version = hermes_version(home, launcher)
        if version is None:
            raise ValueError("The installed Hermes version could not be verified. Run hermes --version and hermes doctor before starting any gateway.")
        return {"action": action, "version": version,
                "argv": ["/usr/bin/setpriv", "--no-new-privs", launcher, "update", "--yes", "--no-gateway-restart"],
                "effect": f"Run the vendor updater as the current user on Hermes {version}. Keep gateways stopped until confinement is checked again."}
    if action in {"gateway-remove", "gateway-repair"}:
        unit = services.GATEWAY_UNIT if action == "gateway-repair" else request.get("unit")
        if not isinstance(unit, str) or not re.fullmatch(r"hermes-gateway(?:-[a-z0-9-]{1,32})?\.service", unit):
            raise ValueError("Select a discovered user gateway service to remove.")
        target = home / ".config/systemd/user" / unit
        options = {"action": action, "files": [str(target)], "unit": unit}
        if action == "gateway-repair":
            repair = services.preview(home, "gateway-repair")
            return {**options, "repair": repair, "argv": repair["actions"], "effect": repair["effect"]}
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
        return {**options, "before": hashlib.sha256(raw.encode()).hexdigest(),
                "argv": [USER_SYSTEMCTL + ["daemon-reload"]],
                "effect": "Back up and remove the stopped user gateway unit. Preserve Hermes configuration and linger."}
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


def hermes_version(home, launcher):
    code, output = run_bounded(
        ["/usr/bin/setpriv", "--no-new-privs", launcher, "--version"], home=home,
        env=vendor_environment(home, home / ".hermes"), timeout=15, capture=True)
    if code or not output:
        return None
    match = re.search(rb"(?m)^Hermes Agent v?([\w.+-]+)", output)
    return match[1].decode("ascii") if match else None


def update_hermes(home, state, plan):
    with tempfile.TemporaryDirectory(prefix="hcm-update-", dir=state) as directory:
        path = Path(directory) / "tools"
        tool_path(path)
        env = vendor_environment(home, home / ".hermes")
        env.update(PATH=str(path), TERM="dumb")
        code, _ = run_bounded(plan["argv"], home=home, env=env, timeout=900)
        if code:
            raise ValueError("The Hermes updater failed. Inspect the installation before starting any gateway. Run hermes --version and hermes doctor before starting any gateway.")
    version = hermes_version(home, plan["argv"][2])
    if version is None:
        raise ValueError("The updated Hermes version could not be verified. Run hermes --version and hermes doctor before starting any gateway.")
    hermes_assets.require_paused(home)
    checks = confinement.inventory(home, state) + privacy.checks(home, state, 0, False)
    if any(entry["result"] == "FAIL" for entry in checks):
        raise ValueError(f"Hermes {version} reported failed post-update checks. Review Confinement and Privacy.")
    return f"Hermes version before: {plan['version']}. Version after: {version}. Gateways remain paused."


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
        elif action == "image":
            completed.extend(refresh_docker_images(home, state, plan))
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
        elif action in {"hermes-remove", "hermes-replace"}:
            completed.append(hermes_assets.run(home, state, plan, record))
        elif action == "hermes-update":
            completed.append(update_hermes(home, state, plan))
        elif action == "gateway-repair":
            services.run(home, plan["repair"], record)
            return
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
        if plan["action"] != "gateway-repair" or not record.exists() or json.loads(record.read_text()).get("status") == "pending":
            write_record(record, result)
