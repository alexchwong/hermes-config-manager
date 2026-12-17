"""Read-only installation evidence for the local UI. Never execute discovered apps."""

import grp
import os
import pwd
from pathlib import Path, PureWindowsPath
import re
import shutil

from hcm import agent_tooling, confinement, discovery, folders, maintenance, models, services, ssh_setup


def binaries(commands, candidates):
    paths = [Path(found) for command in commands if (found := shutil.which(command))]
    return list(dict.fromkeys(str(path) for path in [*paths, *candidates] if path.is_file()))


def component(paths, status=None, **fields):
    paths = list(dict.fromkeys(map(str, paths)))
    return {"paths": paths, "status": status or ("Installed" if paths else "Not detected"), **fields}


def unit_details(home, names, user):
    manager = ["/usr/bin/systemctl"] + (["--user"] if user else [])
    args = ["show", "--property=Id,LoadState,ActiveState,UnitFileState,FragmentPath"]
    raw = discovery.query(manager + args + sorted(names))
    found = {}
    for block in (raw or "").split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        name = fields.get("Id")
        if name in names and fields.get("LoadState") != "not-found":
            found[name] = {
                "path": fields.get("FragmentPath"),
                "state": fields.get("ActiveState"),
                "startup": fields.get("UnitFileState"),
            }
    root = home / ".config/systemd/user" if user else Path("/etc/systemd/system")
    for name in names:
        path = root / name
        if path.is_file():
            found.setdefault(name, {"path": str(path), "state": None})
    return found, raw is not None


def packages():
    names = ["libatomic1", "build-essential", "openssh-server"]
    installed = {}
    result = discovery.query(["/usr/bin/dpkg-query", "-W", "-f=${Package} ${db:Status-Status} ${Version}\n"])
    for line in (result or "").splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[1] == "installed" and fields[0] in names:
            installed[fields[0]] = fields[2]
    parts = {}
    for key, name in zip(("libatomic", "compiler", "ssh"), names):
        paths = []
        if name in installed:
            files = discovery.query(["/usr/bin/dpkg-query", "-L", name])
            paths = [p for p in (files or "").splitlines() if p.startswith("/") and Path(p).is_file()]
        parts[key] = component(
            paths,
            "Installed" if name in installed else "Unknown" if result is None else "Not installed",
            version=installed.get(name),
        )
    return parts


def windows(state):
    payload = discovery.windows_payload(state)
    apps = payload.get("apps") if isinstance(payload, dict) else None
    result = {}
    for key in ("studio", "winllm", "windesktop", "helper"):
        entries = apps.get(key) if isinstance(apps, dict) else None
        if not isinstance(entries, list):
            result[key] = component([], "Unknown")
            continue
        paths = [
            path
            for path in entries
            if isinstance(path, str)
            and PureWindowsPath(path).is_absolute()
            and not re.search(r"[\x00-\x1f]", path)
        ]
        result[key] = component(paths)
    return result


def scan(home, state, platform):
    assets = maintenance.detected_assets(home, state)
    parts = packages()
    checkout = home / ".hermes/hermes-agent"
    paths = [p for row in assets["hermes"] for p in row.values() if p]
    if (checkout / "hermes_cli").is_dir():
        paths.append(checkout)
    parts["hermes"] = component(paths)
    release = checkout / "apps/desktop/release"
    desktop = [p for p in release.glob("linux*-unpacked/*") if p.name.lower() == "hermes"]
    parts["desktop"] = component(
        binaries(
            ["hermes-desktop"], [*desktop, *release.glob("*.AppImage"), home / ".local/bin/hermes-desktop"]
        )
    )
    unit_root = home / ".config/systemd/user"
    gateway = services.GATEWAY_UNIT
    user_names = {
        gateway,
        *assets["userGateways"],
        *(
            p.name
            for p in unit_root.glob("hermes-gateway*.service")
            if re.fullmatch("hermes-gateway[-a-z0-9]*[.]service", p.name)
        ),
    }
    system_names = {gateway, *assets["gateways"]}
    user, known = unit_details(home, user_names | {models.SERVICE, models.WATCHDOG, models.TIMER}, True)
    system, system_known = unit_details(home, system_names | {"lmstudio.service"}, False)
    assets["userGateways"] = sorted(
        name for name in user if name in user_names and name.startswith("hermes-gateway")
    )
    assets["gateways"] = sorted(name for name in system if name in system_names)
    gateway_paths = [
        units[n]["path"]
        for units, names in ((user, assets["userGateways"]), (system, assets["gateways"]))
        for n in names
        if units[n]["path"]
    ]
    installed = assets["userGateways"] or assets["gateways"]
    parts["gateway"] = component(
        gateway_paths,
        "Installed" if installed else "Not detected" if known and system_known else "Unknown",
        runtime=user.get(gateway, {}).get("state"),
        startup=user.get(gateway, {}).get("startup"),
    )
    parts["units"] = component(
        [
            user[k]["path"]
            for k in (models.SERVICE, models.WATCHDOG, models.TIMER)
            if user.get(k, {}).get("path")
        ],
        runtime=user.get(models.SERVICE, {}).get("state"),
        timer=user.get(models.TIMER, {}).get("state"),
    )
    parts["legacy"] = component(
        [system["lmstudio.service"]["path"]] if system.get("lmstudio.service", {}).get("path") else [],
        runtime=system.get("lmstudio.service", {}).get("state"),
    )
    directory = home / ".lmstudio"
    cli = binaries(["lms"], [directory / "bin/lms"])
    runtimes = binaries(
        ["llmster"],
        [
            directory / "bin/llmster",
            directory / "llmster/llmster",
            *directory.glob("llmster/*/llmster"),
            *directory.glob("llmster/*/*/llmster"),
        ],
    )
    parts["llm"] = component(
        [*runtimes, *cli],
        "Installed" if runtimes else "Unknown" if cli else "Not detected",
        sharedOnly=bool(cli and not runtimes),
    )
    studio = [Path("/opt/LM Studio/lm-studio"), Path("/opt/lm-studio/lm-studio"), home / ".local/bin/lm-studio"]
    for root in (home, home / "Applications", home / "Downloads", home / ".local/bin", Path("/opt")):
        studio.extend(p for p in root.glob("*.AppImage") if re.match(r"lm[ _-]?studio", p.name, re.I))
    parts["studio"] = component(binaries(["lm-studio", "lmstudio"], studio))
    docker = binaries(
        ["docker", "dockerd"], [Path("/usr/bin/docker"), Path("/usr/sbin/dockerd"), Path("/snap/bin/docker")]
    )
    engine = (
        discovery.query([*services.ENGINE, "version", "--format", "{{.Server.Version}}"]) if docker else None
    )
    parts["docker"] = component(
        docker,
        "Installed" if assets["docker"] or engine else "Unknown" if docker else "Not detected",
        version=engine,
    )
    image = (
        discovery.query([*services.ENGINE, "image", "inspect", "--format", "{{.Id}}", confinement.IMAGE])
        if engine
        else None
    )
    parts["image"] = component(
        [confinement.IMAGE, image] if image else [],
        "Installed" if image else "Not detected" if engine else "Unknown",
    )
    for key, path in zip(("setup", "skill"), agent_tooling.asset_paths(home)):
        parts[key] = component([path] if path.is_file() else [])
    parts["xterm"] = component(binaries(["xterm"], []))
    try:
        group = grp.getgrnam("docker")
        member = home.owner() in group.gr_mem or group.gr_gid == pwd.getpwuid(home.stat().st_uid).pw_gid
    except KeyError:
        member = False
    linger = discovery.query(["/usr/bin/loginctl", "show-user", "-p", "Linger", "--value", home.owner()])
    extra = {"yaml": discovery.safe_load is not None}
    if "WSL2" in platform:
        parts.update(windows(state))
        extra["hardening"] = discovery.wsl_hardening()
        extra["windows"] = discovery.windows_status(state)
        extra["sshConfig"] = str(ssh_setup.DROP_IN) if ssh_setup.DROP_IN.is_file() else None
        try:
            extra["distro"] = models.windows_distro()
        except ValueError:
            extra["distro"] = None
    else:
        del parts["ssh"]
    try:
        source = models.current(state).get("source")
    except (OSError, ValueError, AttributeError):
        source = "unknown"
    return {
        "source": source,
        **folders.inventory(home, state),
        **extra,
        "parts": parts,
        "assets": assets,
        "member": member,
        "linger": linger,
        "home": str(home),
    }
