"""Discovery, replacement and retirement of owner-installed Hermes code."""
import hashlib
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess

from hcm import agent_tooling, confinement, dispatch, vendor
from hcm.discovery import query

OFFICIAL_ORIGINS = {
    "https://github.com/nousresearch/hermes-agent",
    "https://github.com/nousresearch/hermes-agent.git",
    "git@github.com:nousresearch/hermes-agent.git",
}
DATA_FILES = (".env", "config.yaml")


def checkout_for(launcher, home):
    """Identify source layouts from exact vendor launchers and local Git metadata."""
    if launcher.parent.resolve() != launcher.parent or launcher.lstat().st_uid != os.getuid():
        raise ValueError("The Hermes launcher path is outside the owner layout.")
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
            raise ValueError("The Hermes launcher does not match the vendor's forwarding script.")
        target = Path(command[1]).resolve(strict=True)
    if not target.is_file() or home not in target.parents or target.stat().st_uid != os.getuid():
        raise ValueError("The Hermes launcher target is outside the owner installation.")
    checkout = None
    for directory in target.parents:
        if directory == home or directory == home / ".hermes":
            break
        if (directory / ".git").is_dir():
            checkout = directory
            break
    if checkout is None or (checkout / ".git").is_symlink() or checkout.stat().st_uid != os.getuid():
        raise ValueError("The launcher does not identify a supported owner-owned Git checkout.")
    candidates = {checkout / ".hermes/bin/hermes", checkout / ".venv/bin/hermes", checkout / "venv/bin/hermes"}
    if target not in candidates:
        raise ValueError("The launcher resolves to an unrecognized file inside the checkout.")
    url = query(["/usr/bin/git", "-C", str(checkout), "config", "--local", "--get", "remote.origin.url"])
    if not url or url.lower() not in OFFICIAL_ORIGINS:
        raise ValueError("The checkout's configured origin could not identify Hermes Agent.")
    for nested in ("profiles", "sessions", "memories", "models"):
        if (checkout / ".hermes" / nested).exists():
            raise ValueError("The code directory contains a nested data home that needs separate inspection.")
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
            raise ValueError("A Hermes configuration directory uses a symlink.")
        for filename in DATA_FILES:
            path = directory / filename
            if not os.path.lexists(path):
                continue
            text = confinement.private_text(path, 262144)
            info = path.lstat()
            fingerprints[str(path.relative_to(home))] = [hashlib.sha256(text.encode()).hexdigest(),
                                                        stat.S_IMODE(info.st_mode), name]
    return fingerprints


def preview(home, state, request):
    action = request["action"]
    canonical = home / ".local/bin/hermes"
    current = shutil.which("hermes")
    launcher = Path(current) if current else canonical
    if not launcher.is_absolute() or home not in launcher.parents:
        raise ValueError("The active Hermes launcher is outside this owner's home.")
    if action == "hermes-replace" and launcher != canonical and os.path.lexists(canonical):
        raise ValueError("Another standard launcher already exists. Resolve the conflict before replacement.")
    if not os.path.lexists(launcher):
        raise ValueError("No owner Hermes launcher was discovered.")
    checkout = checkout_for(launcher, home)
    target = home / ".hermes/hermes-agent"
    if action == "hermes-replace" and target != checkout and os.path.lexists(target):
        raise ValueError("Another Hermes checkout occupies the standard target path.")
    if state.stat().st_dev != checkout.stat().st_dev or state.stat().st_dev != launcher.lstat().st_dev:
        raise ValueError("The private state and the discovered installation must support same-filesystem recovery.")
    require_paused(home)
    if any(path == checkout or checkout in path.parents for path in confinement.mount_paths()):
        raise ValueError("The discovered checkout contains a mounted filesystem.")
    items = {"launcher": str(launcher), "checkout": str(checkout)}
    identities = {}
    for name, path in items.items():
        info = Path(path).lstat()
        identities[name] = [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size]
    launcher_identity = (os.readlink(launcher) if launcher.is_symlink()
                         else hashlib.sha256(launcher.read_bytes()).hexdigest())
    plan = {"action": action, "items": items, "identity": identities, "launcherIdentity": launcher_identity,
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
            raise ValueError("A configuration parent changed to a symlink during installation.")
        archived = archived_config(backup, relative)
        saved = confinement.private_text(archived, 262144).encode()
        if hashlib.sha256(saved).hexdigest() != digest:
            raise ValueError("A private configuration backup changed before recovery.")
        try:
            current = confinement.private_text(path, 262144).encode()
        except FileNotFoundError:
            current = None
        if current != saved or stat.S_IMODE(path.lstat().st_mode) != mode:
            agent_tooling.write_file(path, saved, mode)
    fingerprints = data_fingerprints(home)
    if any(fingerprints.get(name) != expected[name] for name in expected):
        raise ValueError("Preserved Hermes configuration did not verify.")


def run(home, state, plan, record):
    backup = record.with_name(record.stem + "-hermes-recovery")
    backup.mkdir(mode=0o700, exist_ok=True)
    if backup.resolve() != backup or any(backup.iterdir()):
        raise ValueError(f"An earlier attempt has recovery assets at {backup}. Inspect them before retrying.")
    config_backup = record.with_name(record.stem + "-backup")
    config_backup.mkdir(mode=0o700, exist_ok=True)
    if config_backup.resolve() != config_backup:
        raise ValueError("The selected configuration backup directory uses a symlink.")
    for relative in plan["data"]:
        source = home / relative
        destination = archived_config(config_backup, relative)
        raw = confinement.private_text(source, 262144).encode()
        if hashlib.sha256(raw).hexdigest() != plan["data"][relative][0]:
            raise ValueError("A Hermes configuration file changed before backup.")
        agent_tooling.write_file(destination, raw, 0o600)
    if preview(home, state, plan) != plan:
        raise ValueError("The Hermes installation changed before the confirmed operation.")

    moved = []

    def park(names):
        for name in names:
            original = Path(plan["items"][name])
            original.rename(backup / name)
            moved.append((original, backup / name))

    try:
        if plan["action"] == "hermes-remove":
            park(plan["ids"])
            if any(os.path.lexists(plan["items"][name]) for name in plan["ids"]):
                raise ValueError("One of the selected assets remains at its original location.")
            files = ", ".join(plan["files"])
            return f"Removed {files} from the active installation. Recovery copy: {backup}."
        with vendor.prepared_installer(home, state) as (installer, env):
            if preview(home, state, plan) != plan:
                raise ValueError("The Hermes installation changed during installer preparation.")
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
                            destination.rename(backup / name)
                    restore_configuration(home, config_backup, plan["data"])
                for original, saved in reversed(moved):
                    if os.path.lexists(original):
                        raise ValueError("A file appeared at the original path during recovery.")
                    saved.rename(original)
            except (OSError, ValueError):
                raise ValueError(f"Hermes change failed and recovery is incomplete. Inspect {backup}.") from error
        detail = str(error) if type(error) is ValueError else "Hermes operation interrupted."
        raise ValueError(f"{detail} Previous Hermes assets were retained.") from error
