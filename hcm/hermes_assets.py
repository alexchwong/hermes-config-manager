"""Discovery, replacement and retirement of owner-installed Hermes code."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess

from hcm import agent_tooling, confinement, dispatch, vendor
from hcm.agents import publish
from hcm.discovery import query
from hcm.privilege import write_record

OFFICIAL_ORIGINS = {
    "https://github.com/nousresearch/hermes-agent",
    "https://github.com/nousresearch/hermes-agent.git",
    "git@github.com:nousresearch/hermes-agent.git",
}
DATA_FILES = (".env", "config.yaml")
RECOVERY = re.compile(r"service-[a-f0-9]{64}-hermes-recovery")


def launcher_target(launcher, home):
    if launcher.parent.resolve() != launcher.parent or launcher.lstat().st_uid != os.getuid():
        raise ValueError("The Hermes launcher path is outside the owner layout. Check command -v hermes and verify the original checkout before migrating or replacing it.")
    if launcher.is_symlink():
        target = launcher.resolve(strict=True)
    else:
        raw = confinement.private_text(launcher, 4096)
        try:
            command = shlex.split(raw.splitlines()[1])
        except (IndexError, ValueError):
            command = []
        if (not raw.startswith("#!/bin/sh\n") or len(raw.splitlines()) != 2 or len(command) != 3
                or command[0] != "exec" or command[2] != "$@"):
            raise ValueError("The Hermes launcher does not match the vendor's forwarding script. Check command -v hermes and verify the original checkout before migrating or replacing it.")
        target = Path(command[1]).resolve(strict=True)
    if not target.is_file() or home not in target.parents or target.stat().st_uid != os.getuid():
        raise ValueError("The Hermes launcher target is outside the owner installation. Check command -v hermes and verify the original checkout before migrating or replacing it.")
    return target


def checkout_for(launcher, home):
    """Identify source layouts from exact vendor launchers and local Git metadata."""
    target = launcher_target(launcher, home)
    checkout = None
    for directory in target.parents:
        if directory == home or directory == home / ".hermes":
            break
        if (directory / ".git").is_dir():
            checkout = directory
            break
    if checkout is None or (checkout / ".git").is_symlink() or checkout.stat().st_uid != os.getuid():
        raise ValueError("The launcher does not identify a supported owner-owned Git checkout. Check command -v hermes and verify the original checkout before migrating or replacing it.")
    candidates = {checkout / ".hermes/bin/hermes", checkout / ".venv/bin/hermes", checkout / "venv/bin/hermes"}
    if target not in candidates:
        raise ValueError("The launcher resolves to an unrecognized file inside the checkout. Check command -v hermes and verify the original checkout before migrating or replacing it.")
    url = query(["/usr/bin/git", "-C", str(checkout), "config", "--local", "--get", "remote.origin.url"])
    if not url or url.lower() not in OFFICIAL_ORIGINS:
        raise ValueError("The checkout's configured origin could not identify Hermes Agent. Check command -v hermes and verify the original checkout before migrating or replacing it.")
    for nested in ("profiles", "sessions", "memories", "models"):
        if (checkout / ".hermes" / nested).exists():
            raise ValueError("The code directory contains a nested data home that needs separate inspection. Back up configuration and user data separately before changing the code directory.")
    return checkout


def require_paused(home):
    # Check both managers. A system unit or a user unit with a different name may
    # point to the same installation as the standard gateway.
    if dispatch.running_gateways(dispatch.homes(home)):
        raise ValueError("Stop the Hermes gateways before changing installed code.")
    for manager in (["/usr/bin/systemctl"], ["/usr/bin/systemctl", "--user"]):
        live = query(manager + ["list-units", "--type=service",
                               "--state=active,activating,deactivating,reloading", "--no-legend",
                               "--no-pager", "*hermes*"])
        if live is None or live:
            raise ValueError("Pause the Hermes services and verify both service managers before changing code.")
    for entry in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if entry.parent.stat().st_uid != os.getuid():
                continue
            arguments = entry.read_bytes().split(b"\0")
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
        if any(Path(os.fsdecode(arg)).name in {"hermes", "hermes-agent", "Hermes"}
               or arg in (b"hermes_cli", b"hermes_cli.main") for arg in arguments if arg):
            raise ValueError("Close existing Hermes sessions and Desktop before changing installed code.")


def data_fingerprints(home):
    fingerprints = {}
    for name, directory in dispatch.homes(home).items():
        if directory.resolve() != directory:
            raise ValueError("A Hermes configuration directory uses a symlink. Review the linked files and restore the original directory layout before allowing changes.")
        for filename in DATA_FILES:
            path = directory / filename
            if not os.path.lexists(path):
                continue
            text = confinement.private_text(path, 262144)
            info = path.lstat()
            fingerprints[str(path.relative_to(home))] = [hashlib.sha256(text.encode()).hexdigest(),
                                                        stat.S_IMODE(info.st_mode), name]
    return fingerprints


def discovered_launchers(home):
    canonical = home / ".local/bin/hermes"
    active = shutil.which("hermes")
    search = [canonical, home / "bin/hermes"]
    if active:
        search.insert(0, Path(active))
    for directory in os.get_exec_path():
        path = Path(directory)
        if path.is_absolute() and home in path.parents:
            search.append(path / "hermes")
    launchers = {}
    for path in list(dict.fromkeys(search))[:32]:
        if not path.is_absolute() or not os.path.lexists(path):
            continue
        try:
            source = checkout_for(path, home)
        except (ValueError, OSError):
            source = None
        launchers[str(path)] = str(source) if source else None
    return launchers


def restore_plan(home, state, recovery_id):
    if not isinstance(recovery_id, str) or RECOVERY.fullmatch(recovery_id) is None:
        raise ValueError("Select a Hermes recovery copy from discovery.")
    backup = state / recovery_id
    info = backup.lstat()
    if backup.resolve() != backup or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("The Hermes recovery directory is outside the private state. Preserve existing files and select a verified recovery copy for the original installation.")
    metadata = json.loads(confinement.private_text(backup / "recovery.json", 16384))
    locations = metadata.get("items", {})
    identities = metadata.get("identity", {})
    allowed_names = ("checkout", "launcher")
    if not isinstance(locations, dict) or not set(locations) <= set(allowed_names) or not locations:
        raise ValueError("The recovery copy has an unsupported Hermes asset list. Preserve existing files and select a verified recovery copy for the original installation.")
    files = []
    for name in allowed_names:
        if name not in locations:
            continue
        original = Path(locations[name])
        if home not in original.parents or original.parent.resolve(strict=True) != original.parent:
            raise ValueError("A recovery target is outside the owner installation. Preserve existing files and select a verified recovery copy for the original installation.")
        if name == "launcher" and original.name != "hermes":
            raise ValueError("A recovery launcher has an unsupported path. Preserve existing files and select a verified recovery copy for the original installation.")
        if name == "checkout" and (original == home / ".hermes" or state == original or original in state.parents):
            raise ValueError("A recovery checkout would replace the app or user data. Preserve existing files and select a verified recovery copy for the original installation.")
        saved = backup / name
        if not os.path.lexists(saved):
            continue
        if os.path.lexists(original):
            raise ValueError(f"An active file already occupies {original}. Select and remove it before restoring.")
        current = saved.lstat()
        identity = [current.st_dev, current.st_ino, current.st_mtime_ns, current.st_size]
        if current.st_uid != os.getuid() or identity != identities.get(name):
            raise ValueError("A retired Hermes asset changed after backup. Preserve existing files and select a verified recovery copy for the original installation.")
        files.append({"saved": str(saved), "target": str(original), "identity": identity})
    if not files:
        raise ValueError("This recovery copy has no retired Hermes assets. Preserve existing files and select a verified recovery copy for the original installation.")
    require_paused(home)
    return {"action": "hermes-restore", "recovery": recovery_id, "entries": files,
            "files": [entry["target"] for entry in files],
            "effect": "Restore the selected retired Hermes assets to their original unused paths. Preserve current profiles and settings."}


def recoveries(state):
    return [path.name for path in sorted(state.glob("service-*-hermes-recovery"))
            if RECOVERY.fullmatch(path.name) and path.is_dir() and not path.is_symlink()
            and (os.path.lexists(path / "launcher") or os.path.lexists(path / "checkout"))
            and (path / "recovery.json").is_file()]


def restore(home, state, plan):
    if restore_plan(home, state, plan["recovery"]) != plan:
        raise ValueError("The Hermes recovery paths changed after preview. Rescan and review a fresh plan after other changes finish.")
    moved = []
    try:
        for row in plan["entries"]:
            original = Path(row["target"])
            saved = Path(row["saved"])
            if os.path.lexists(original):
                raise ValueError("A recovery destination changed after confirmation. Rescan and review a fresh plan after other changes finish.")
            publish(saved, original)
            moved.append((original, saved))
    except (OSError, ValueError):
        for original, saved in reversed(moved):
            if not os.path.lexists(saved):
                publish(original, saved)
        raise
    return "Restored the selected Hermes assets to their original paths."


def preview(home, state, request):
    action = request["action"]
    canonical = home / ".local/bin/hermes"
    discovered = discovered_launchers(home)
    requested = request.get("launcher")
    if requested is None:
        requested = next(iter(discovered), str(canonical))
    if not isinstance(requested, str) or requested not in discovered:
        raise ValueError("Select an existing Hermes launcher from discovery.")
    launcher = Path(requested)
    if not launcher.is_absolute() or home not in launcher.parents:
        raise ValueError("The active Hermes launcher is outside this owner's home. Sign in as the original owner and check command -v hermes before migration.")
    if action == "hermes-replace" and launcher != canonical and os.path.lexists(canonical):
        raise ValueError("Another standard launcher already exists. Resolve the conflict before replacement.")
    if not os.path.lexists(launcher):
        raise ValueError("No owner Hermes launcher was discovered. Check command -v hermes under the original user account and rescan.")
    checkout = checkout_for(launcher, home)
    target = home / ".hermes/hermes-agent"
    if action == "hermes-replace" and target != checkout and os.path.lexists(target):
        raise ValueError("Another Hermes checkout occupies the standard target path. Review and back up the existing checkout before choosing which copy to keep.")
    if state.stat().st_dev != checkout.stat().st_dev or state.stat().st_dev != launcher.lstat().st_dev:
        raise ValueError("The private state and the discovered installation must support same-filesystem recovery. Use a supported same-filesystem layout or a separately backed-up migration.")
    require_paused(home)
    if any(path == checkout or checkout in path.parents for path in confinement.mount_paths()):
        raise ValueError("The discovered checkout contains a mounted filesystem. Review and preserve mounted data separately before changing this checkout.")
    affects_checkout = action == "hermes-replace" or request.get("ids") == ["launcher", "checkout"]
    if affects_checkout and any(path != requested and source == str(checkout) for path, source in discovered.items()):
        raise ValueError("Another discovered launcher uses this checkout. Remove that launcher first.")
    items = {"launcher": str(launcher), "checkout": str(checkout)}
    identities = {}
    for name, path in items.items():
        info = Path(path).lstat()
        identities[name] = [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size]
    launcher_identity = (os.readlink(launcher) if launcher.is_symlink()
                         else hashlib.sha256(launcher.read_bytes()).hexdigest())
    plan = {"action": action, "launcher": requested, "items": items, "identity": identities, "launcherIdentity": launcher_identity,
            "files": list(items.values()), "data": data_fingerprints(home)}
    if action == "hermes-replace":
        installer = vendor.installer_plan([target, canonical])
        desktop = checkout / "apps/desktop/release"
        if desktop.is_dir() and any(desktop.glob("linux*-unpacked")):
            installer["argv"].append("--include-desktop")
        plan.update(installer=installer, argv=[installer["argv"]],
                    effect="Move the discovered source and launcher to private recovery storage, then install into the standard layout. Preserve existing configuration, credentials, profiles, memories and sessions.")
    else:
        ids = request.get("ids")
        if not isinstance(ids, list) or ids not in (["launcher"], ["launcher", "checkout"]):
            raise ValueError("Select the launcher and optionally its identified source checkout.")
        plan.update(ids=ids, files=[items[name] for name in ids],
                    effect="Move only selected Hermes code into private recovery storage. Preserve profiles, credentials, memories and sessions.")
    return plan


def archived_config(backup, relative):
    suffix = ".env" if Path(relative).name == ".env" else ".yaml"
    return backup / (hashlib.sha256(relative.encode()).hexdigest() + suffix)


def restore_configuration(home, backup, expected):
    for relative, (digest, mode, _) in expected.items():
        path = home / relative
        if path.parent.resolve() != path.parent:
            raise ValueError("A configuration parent changed to a symlink during installation. Review the linked files and restore the original directory layout before allowing changes.")
        archived = archived_config(backup, relative)
        saved = confinement.private_text(archived, 262144).encode()
        if hashlib.sha256(saved).hexdigest() != digest:
            raise ValueError("A private configuration backup changed before recovery. Keep gateways stopped and compare the preserved configuration with a trusted private backup.")
        try:
            current = confinement.private_text(path, 262144).encode()
        except FileNotFoundError:
            current = None
        if current != saved or stat.S_IMODE(path.lstat().st_mode) != mode:
            agent_tooling.write_file(path, saved, mode)
    fingerprints = data_fingerprints(home)
    if any(fingerprints.get(name) != expected[name] for name in expected):
        raise ValueError("Preserved Hermes configuration did not verify. Keep gateways stopped and compare the preserved configuration with a trusted private backup.")


def run(home, state, plan, record):
    backup = record.with_name(record.stem + "-hermes-recovery")
    backup.mkdir(mode=0o700, exist_ok=True)
    if backup.resolve() != backup or any(backup.iterdir()):
        raise ValueError(f"An earlier attempt has recovery assets at {backup}. Inspect them before retrying.")
    config_backup = record.with_name(record.stem + "-backup")
    config_backup.mkdir(mode=0o700, exist_ok=True)
    if config_backup.resolve() != config_backup:
        raise ValueError("The selected configuration backup directory uses a symlink. Review the linked files and restore the original directory layout before allowing changes.")
    for relative in plan["data"]:
        source = home / relative
        destination = archived_config(config_backup, relative)
        raw = confinement.private_text(source, 262144).encode()
        if hashlib.sha256(raw).hexdigest() != plan["data"][relative][0]:
            raise ValueError("A Hermes configuration file changed before backup. Rescan and review a fresh plan after other changes finish.")
        agent_tooling.write_file(destination, raw, 0o600)
    if preview(home, state, plan) != plan:
        raise ValueError("The Hermes installation changed before the confirmed operation. Rescan and review a fresh plan after other changes finish.")

    moved = []

    def park(names):
        write_record(backup / "recovery.json", {
            "items": {name: plan["items"][name] for name in names},
            "identity": {name: plan["identity"][name] for name in names},
        })
        for name in names:
            original = Path(plan["items"][name])
            publish(original, backup / name)
            moved.append((original, backup / name))

    try:
        if plan["action"] == "hermes-remove":
            park(plan["ids"])
            if any(os.path.lexists(plan["items"][name]) for name in plan["ids"]):
                raise ValueError("One of the selected assets remains at its original location. Review the original location and recovery copy before repeating the change.")
            files = ", ".join(plan["files"])
            return f"Removed {files} from the active installation. Recovery copy: {backup}."
        with vendor.prepared_installer(home, state) as (installer, env):
            if preview(home, state, plan) != plan:
                raise ValueError("The Hermes installation changed during installer preparation. Rescan and review a fresh plan after other changes finish.")
            park(("launcher", "checkout"))
            _, findings = vendor.install_prepared(home, plan["installer"], installer, env)
            restore_configuration(home, config_backup, plan["data"])
            require_paused(home)
        message = f"Standard Hermes launcher and checkout verified. Previous code is in {backup}."
        if findings is not None:
            message += f" Hermes Doctor reported {findings} findings."
        return message
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        if moved:
            try:
                if plan["action"] == "hermes-replace" and len(moved) == 2:
                    for name, destination in (("new-launcher", home / ".local/bin/hermes"),
                                              ("new-checkout", home / ".hermes/hermes-agent")):
                        if os.path.lexists(destination):
                            publish(destination, backup / name)
                    restore_configuration(home, config_backup, plan["data"])
                for original, saved in reversed(moved):
                    if os.path.lexists(original):
                        raise ValueError("A file appeared at the original path during recovery. Preserve both copies and compare them before deciding which to restore.")
                    publish(saved, original)
            except (OSError, ValueError):
                raise ValueError(f"Hermes change failed and recovery is incomplete. Inspect {backup}. Keep gateways stopped and preserve both copies until recovery is verified.") from error
        detail = str(error) if type(error) is ValueError else "Hermes operation interrupted. Rescan the launcher, source and recovery copies before repeating any step."
        raise ValueError(f"{detail} Previous Hermes assets were retained.") from error
