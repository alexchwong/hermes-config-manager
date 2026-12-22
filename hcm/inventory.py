"""Read-only installation evidence for the local UI. Never execute discovered apps."""

import grp
import os
import pwd
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat

from hcm import confinement, discovery, folders, maintenance, models, services, ssh_setup, versions


def binaries(commands, candidates):
    paths = [Path(found) for command in commands if (found := shutil.which(command))]
    return list(dict.fromkeys(str(path) for path in [*paths, *candidates] if path.is_file()))


def component(paths, status=None, **fields):
    paths = list(dict.fromkeys(map(str, paths)))
    return {"paths": paths, "status": status or ("Installed" if paths else "Not detected"), **fields}


def managed_installation():
    from hcm.managed_service import CODE, UNIT_PATH

    markers = []
    for path, expected in ((UNIT_PATH, stat.S_ISREG), (CODE, stat.S_ISDIR)):
        try:
            info = path.lstat()
        except FileNotFoundError:
            markers.append(False)
        except OSError:
            return "Review required"
        else:
            if not expected(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                return "Review required"
            if path == CODE and stat.S_IMODE(info.st_mode) != 0o755:
                return "Review required"
            markers.append(True)
    # The installer creates CODE before the image pull, then publishes the unit after provisioning.
    if markers == [False, True]:
        return "Incomplete"
    return "Installed" if all(markers) else "Review required" if any(markers) else "Missing"


def unit_details(home, names, user, *, loads=None):
    manager = ["/usr/bin/systemctl"] + (["--user"] if user else [])
    if loads is not None:
        args = ["show", "--property=Id,Names,LoadState,ActiveState,UnitFileState,FragmentPath,SubState"]
    else:
        args = ["show", "--property=Id,LoadState,ActiveState,UnitFileState,FragmentPath"]
    raw = (discovery.query(manager + args + sorted(names), returncodes=(0, 1, 4)) if loads is not None else
           discovery.query(manager + args + sorted(names)))
    found = {}
    for block in (raw or "").split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        load = fields.get("LoadState")
        aliases = {fields.get("Id"), *fields.get("Names", "").split()} & names
        for name in aliases if load else ():
            if loads is not None:
                loads[name] = {"load": load, "state": fields.get("ActiveState"),
                               "subState": fields.get("SubState"), "startup": fields.get("UnitFileState"),
                               "path": fields.get("FragmentPath")}
            if load != "not-found":
                found[name] = {"path": fields.get("FragmentPath"), "state": fields.get("ActiveState"),
                               "startup": fields.get("UnitFileState")}
    root = home / ".config/systemd/user" if user else Path("/etc/systemd/system")
    for name in names:
        path = root / name
        if path.is_file():
            found.setdefault(name, {"path": str(path), "state": None})
    return found, bool(raw) if loads is not None else raw is not None


VERSION = r"(?:[0-9]+:)?[0-9][0-9A-Za-z.+~\-]*"
PACKAGE_ENV = {**os.environ, "LC_ALL": "C"}


def apt_candidate(name, arch, version):
    result = {"versionSource": "APT local package lists", "updateState": "unknown"}
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", arch) or not re.fullmatch(VERSION, version):
        return result
    target = f"{name}:{arch}"
    raw = discovery.query(["/usr/bin/apt-cache", "policy", target], env=PACKAGE_ENV)
    if not raw:
        return result
    headers = re.findall(r"(?m)^([^\s]+):[ \t]*$", raw)
    # APT omits the architecture suffix for the native package and Architecture: all.
    if headers != [target] and (headers != [name] or (
            arch != "all" and discovery.query(["/usr/bin/dpkg", "--print-architecture"], env=PACKAGE_ENV) != arch)):
        return result
    installed = re.findall(r"(?m)^[ \t]+Installed:[ \t]+(\S+)[ \t]*$", raw)
    candidates = re.findall(r"(?m)^[ \t]+Candidate:[ \t]+(\S+)[ \t]*$", raw)
    if installed != [version] or len(candidates) != 1 or not re.fullmatch(VERSION, candidates[0]):
        return result
    candidate = candidates[0]
    if any(discovery.query(["/usr/bin/dpkg", "--validate-version", v], env=PACKAGE_ENV) is None
           for v in {version, candidate}):
        return result
    for operator, state in (("eq", "equal"), ("gt", "newer"), ("lt", "older")):
        compared = discovery.query(["/usr/bin/dpkg", "--compare-versions", candidate, operator, version],
                                   env=PACKAGE_ENV)
        if compared is not None:
            return {**result, "candidateVersion": candidate, "updateState": state}
    return result


def packages(compare=False):
    names = ["libatomic1", "build-essential", "openssh-server"]
    installed = {}
    result = discovery.query(["/usr/bin/dpkg-query", "-W",
                              "-f=${Package} ${db:Status-Status} ${Version} ${Architecture}\n"])
    for line in (result or "").splitlines():
        fields = line.split()
        if len(fields) == 4 and fields[1] == "installed" and fields[0] in names:
            installed.setdefault(fields[0], set()).add((fields[2], fields[3]))
    parts = {}
    for key, name in zip(("libatomic", "compiler", "ssh"), names):
        paths = []
        records = installed.get(name, set())
        version, arch = next(iter(records)) if len(records) == 1 else (None, None)
        if records:
            files = discovery.query(["/usr/bin/dpkg-query", "-L", f"{name}:{arch}" if arch else name])
            paths = [p for p in (files or "").splitlines() if p.startswith("/") and Path(p).is_file()]
        parts[key] = component(
            paths,
            "Installed" if name in installed else "Unknown" if result is None else "Not installed",
            version=version,
        )
        if compare:
            parts[key].update(apt_candidate(name, arch, version) if arch else {
                "updateState": "unknown" if result is None or records else "not_checked"})
    return parts


LOCAL_VERSION = r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9]+)?"
APPIMAGE = re.compile(rf"LM[ -]Studio-({LOCAL_VERSION})-(?:x64|arm64|aarch64|x86_64)\.AppImage", re.I)
RUNTIME_VERSION = re.compile(rf"v?({LOCAL_VERSION})")
STUDIO_EXE = {"lm-studio", "lmstudio", "lm studio"}
SYSTEM_MODEL_UNITS = ("lmstudio.service", "lms-watchdog.timer")


def file_identity(path):
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_dev, info.st_ino) if stat.S_ISREG(info.st_mode) else None


def installation_details(paths, runtime_root=None):
    found = {}
    for entry in paths:
        path = Path(entry)
        identity = file_identity(path)
        if identity is None:
            continue
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        version = None
        if runtime_root is None:
            match = APPIMAGE.fullmatch(resolved.name)
            version = match[1] if match else None
        elif resolved.is_relative_to(runtime_root) and resolved.name == "llmster":
            relative = resolved.relative_to(runtime_root)
            matches = [match[1] for part in relative.parts[:-1] if (match := RUNTIME_VERSION.fullmatch(part))]
            version = matches[0] if len(matches) == 1 else None
        found.setdefault(identity, []).append({"path": str(path), "version": version})
    details = {}
    for identity, entries in found.items():
        versions = {entry["version"] for entry in entries if entry["version"] is not None}
        details[identity] = {"path": next((entry["path"] for entry in entries if entry["version"]), entries[0]["path"]),
                             "version": next(iter(versions)) if len(versions) == 1 else None}
    return details


def newest_version(details):
    versions = {entry["version"] for entry in details.values()}
    if not versions or None in versions:
        return None
    # A suffix-less version and a numbered build of the same release cannot be ordered here.
    ordered = {}
    for version in versions:
        release, _, build = version.partition("-")
        key = tuple(map(int, release.split("."))), int(build) if build else None
        if key in ordered or any(other[0] == key[0] and (other[1] is None or key[1] is None) for other in ordered):
            return None
        ordered[key] = version
    return ordered[max(ordered)]


def mounted_studio(process, executable, studio, identity):
    """Match an AppImage's mounted main executable, never a command-line substring."""
    if executable.name.lower() not in STUDIO_EXE:
        return False, None
    for line in (process / "mountinfo").read_text(errors="replace").splitlines():
        left, sep, right = line.partition(" - ")
        fields, fs = left.split(), right.split()
        if not sep or len(fields) < 5 or len(fs) < 2 or not (fs[0] == "fuse" or fs[0].startswith("fuse.")):
            continue
        mount, source = (Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), value))
                         for value in (fields[4], fs[1]))
        if not mount.name.startswith(".mount_") or not executable.is_relative_to(mount):
            continue
        # Check the executable through the process's mount namespace, not HCM's.
        root = process / "root"
        if file_identity(root / executable.relative_to("/")) != identity:
            continue
        if source.is_absolute() and (image_id := file_identity(root / source.relative_to("/"))) in studio:
            return True, studio[image_id]["version"]
        # AppImage runtimes may report a generic FUSE source. Require both the
        # mounted executable and an AppImage marker pointing to a discovered file.
        with (process / "environ").open("rb") as stream:
            markers = [value[9:] for value in stream.read(131072).split(b"\0")[:-1] if value.startswith(b"APPIMAGE=")]
        if len(markers) == 1:
            image = Path(os.fsdecode(markers[0]))
            if image.is_absolute() and (image_id := file_identity(root / image.relative_to("/"))) in studio:
                if source == Path(image.name):
                    return True, studio[image_id]["version"]
                if not source.is_absolute() and not source.name.lower().endswith(".appimage"):
                    return True, None
    return False, None


def inference_runtime(uid, studio, llm, proc=Path("/proc")):
    """Return app-level observations, without exporting process details."""
    observations = {"studio": [], "llm": []}
    uncertain = {"studio": False, "llm": False}
    processes = {}
    try:
        entries = list(proc.iterdir())
    except OSError:
        entries = []
    if not any(p.name.isdecimal() for p in entries):
        uncertain.update(studio=True, llm=True)
    for process in entries:
        if not process.name.isdecimal():
            continue
        try:
            status = dict(line.split(":", 1) for line in (process / "status").read_text(errors="replace").splitlines()
                          if ":" in line)
            owners = status.get("Uid", "").split()
            if not owners:
                raise OSError("Process ownership unavailable")
            if owners[0] != str(uid) or status.get("State", "").strip().startswith("Z") or status.get("Kthread", "").strip() == "1":
                continue
            link = process / "exe"
            executable = link.readlink()
            identity = file_identity(link)
            if identity is None:
                raise OSError("Executable identity unavailable")
            is_llm = identity in llm and executable.name == "llmster"
            app = "llm" if is_llm else "studio" if identity in studio and (
                executable.name.lower() in STUDIO_EXE or APPIMAGE.fullmatch(executable.name)) else None
            version = (llm if is_llm else studio).get(identity, {}).get("version")
            processes[process.name] = (status.get("PPid", "").strip(), app, version)
            if app is None and executable.is_absolute() and any(part.startswith(".mount_") for part in executable.parts):
                try:
                    matched, version = mounted_studio(process, executable, studio, identity)
                except OSError:
                    uncertain["studio"] |= process.exists()
                else:
                    if matched:
                        processes[process.name] = (status.get("PPid", "").strip(), "studio", version)
                    elif executable.name.lower() in STUDIO_EXE:
                        uncertain["studio"] = True
        except OSError:
            if process.exists():
                uncertain.update(studio=True, llm=True)

    for parent, app, version in processes.values():
        if app == "studio":
            visited = set()
            while parent in processes and parent not in visited:
                visited.add(parent)
                parent, ancestor, _ = processes[parent]
                if ancestor == "llm":
                    break
            else:
                observations[app].append(version)
        elif app == "llm":
            observations[app].append(version)
    return {
        app: {"runtime": "running" if versions else "unknown" if uncertain[app] else "stopped",
              "runningVersion": versions[0] if versions and len(set(versions)) == 1 else None}
        for app, versions in observations.items()
    }


def model_unit_pair(names, units, loads, reachable):
    return {"managerReachable": reachable, "units": [
        {"name": name, **loads.get(name, {"path": units.get(name, {}).get("path")})} for name in names
    ]}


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
    packages = payload.get("desktopPackages") if isinstance(payload, dict) else None
    if isinstance(packages, list):
        observed = []
        for item in packages[:8]:
            if (not isinstance(item, dict) or item.get("name") not in ("NousResearch.HermesBundled", "NousResearchInc.HermesAgent")
                    or not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){3}", str(item.get("version", "")))
                    or item.get("architecture") not in ("x64", "arm64") or not isinstance(item.get("location"), str)
                    or not PureWindowsPath(item["location"]).is_absolute() or re.search(r"[\x00-\x1f]", item["location"])):
                continue
            observed.append({key: item[key] for key in ("name", "version", "architecture", "location")})
        if observed:
            part = result["windesktop"]
            part.update(component([*part["paths"], *(item["location"] for item in observed)]), desktopPackages=observed)
    return result


def studio_paths(home):
    candidates = [Path("/opt/LM Studio/lm-studio"), Path("/opt/lm-studio/lm-studio"), home / ".local/bin/lm-studio"]
    for root in (home, home / "Applications", home / "Downloads", home / ".local/bin", Path("/opt")):
        candidates.extend(p for p in root.glob("*.AppImage") if re.match(r"lm[ _-]?studio", p.name, re.I))
    return binaries(["lm-studio", "lmstudio"], candidates)


def docker_compatibility(api):
    # Conservative supported baseline: Docker Engine 25 / API 1.44 (Ubuntu 24.04 era).
    # This comparison is not a socket permissions or sandbox runtime test.
    if not api or not re.fullmatch(r"[0-9]{1,3}\.[0-9]{1,3}", api):
        return "Cannot verify"
    return "Meets API baseline" if tuple(map(int, api.split("."))) >= (1, 44) else "Below API baseline"


def scan(home, state, platform):
    assets = maintenance.detected_assets(home, state)
    native = "WSL2" not in platform
    parts = packages(compare=native)
    checkout = home / ".hermes/hermes-agent"
    paths = [p for row in assets["hermes"] for p in row.values() if p]
    if (checkout / "hermes_cli").is_dir():
        paths.append(checkout)
    parts["hermes"] = component(paths)
    if native and paths:
        sources = {row["checkout"] for row in assets["hermes"]}
        if checkout in paths:
            sources.add(str(checkout))
        if len(sources) == 1 and None not in sources:
            parts["hermes"]["version"] = versions.hermes_version(Path(sources.pop()))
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
    user_loads, system_loads = {}, {}
    user, known = unit_details(home, user_names | {models.SERVICE, models.WATCHDOG, models.TIMER}, True,
                               loads=user_loads if native else None)
    system, system_known = unit_details(home, system_names | set(SYSTEM_MODEL_UNITS if native else SYSTEM_MODEL_UNITS[:1]),
                                        False, loads=system_loads if native else None)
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
        llmsterListening=models.listener_identity(home) is not None,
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
    parts["studio"] = component(studio_paths(home))
    if native:
        studio_installs = installation_details(parts["studio"]["paths"])
        llm_installs = installation_details(runtimes, directory / "llmster")
        for key, installs in (("studio", studio_installs), ("llm", llm_installs)):
            parts[key]["newestInstalledVersion"] = newest_version(installs)
            parts[key]["installations"] = list(installs.values())
        for copy in parts["studio"]["installations"]:
            copy["trashEligible"] = bool(versions.studio_copy(home, copy["path"]))
        for key, fields in inference_runtime(home.stat().st_uid, studio_installs, llm_installs).items():
            parts[key].update(fields)
        parts["units"]["scopes"] = {
            "system": model_unit_pair(SYSTEM_MODEL_UNITS, system, system_loads, system_known),
            "user": model_unit_pair((models.SERVICE, models.TIMER), user, user_loads, known),
        }
    docker = discovery.docker_evidence()
    absence = discovery.docker_absence(docker)
    engine_info = discovery.query([*services.ENGINE, "version", "--format",
                                   "{{.Server.Version}} {{.Server.APIVersion}}"]) if docker["socketState"] == "valid" else None
    engine, _, api = (engine_info or "").partition(" ")
    connection = None
    if not engine:
        if docker["socketState"] == "valid" and not os.access(discovery.DOCKER_SOCKET, os.W_OK):
            connection = "restricted"
        elif docker["socketState"] in {"valid", "absent"}:
            connection = "unreachable"
        else:
            connection = "unverified"
    counts = discovery.docker_container_counts(discovery.query(
        [*services.ENGINE, "ps", "--all", "--format", "state:{{.State}}"])) if engine else None
    parts["docker"] = component(
        docker.pop("paths"),
        "Installed" if assets["docker"] or engine else "Not detected" if absence == "absent" else "Unknown",
        version=engine or None, compatibility=docker_compatibility(api), engineApi=api or None,
        absence=absence, connection=connection, containerCounts=counts, **docker,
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
