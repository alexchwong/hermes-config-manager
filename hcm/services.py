"""User-scope operations for the qualified host tools."""
from pathlib import Path
import grp
import hashlib
import ipaddress
import pwd
import re
import os
import shutil
import shlex
import stat
import subprocess
import threading

from hcm.privilege import write_record
from hcm.vendor import run_bounded, tool_path

HOST_TOOLS = "/usr/bin:/usr/sbin:/bin:/sbin"
GATEWAY_UNIT = "hermes-gateway.service"
USER_SYSTEMCTL = ["/usr/bin/systemctl", "--user"]
START_DEFAULT_GATEWAY = USER_SYSTEMCTL + ["start", GATEWAY_UNIT]
ENGINE = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]


def read_state(arguments):
    result = subprocess.run(arguments, capture_output=True, timeout=8, check=False,
                            text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def trusted_hermes(home):
    launcher = home / ".local/bin/hermes"
    if not launcher.is_file() or launcher.resolve().owner() != home.owner():
        raise ValueError("The standard Hermes launcher is unavailable or belongs to another user. Check command -v hermes under your original Ubuntu account and rescan.")
    return str(launcher)


def gateway_home(home, profile="default"):
    from hcm.confinement import valid_name

    root = home / ".hermes"
    if profile == "default":
        return root
    if not valid_name(profile):
        raise ValueError("The gateway profile name is unsupported. Review the intended profile and its gateway assignment in Hermes before migrating.")
    return root / "profiles" / profile


def gateway_config(home, allow_profiles=False, profile="default", *, starting=False):
    root = gateway_home(home, profile)
    profiles = root / "profiles"
    if root.resolve() != root or profiles.resolve() != profiles:
        raise ValueError("The gateway configuration tree uses a symlink. Back up the settings and check the original configuration for links or oversized files before continuing.")
    if profile == "default" and not allow_profiles and profiles.exists() and any(profiles.iterdir()):
        if starting:
            raise ValueError("Named profiles exist. HCM cannot verify that the Hermes launcher will start the default "
                             "user unit hermes-gateway.service. The unit was left unchanged. Review the intended profile assignment in Hermes before starting a gateway.")
        raise ValueError("Existing named profiles need a qualified gateway migration plan. Review the intended profile and its gateway assignment in Hermes before migrating.")
    result = {}
    for name in ("config.yaml", ".env"):
        path = root / name
        if path.is_symlink():
            raise ValueError("Gateway configuration uses a symlink. Back up the settings and check the original configuration for links or oversized files before continuing.")
        if path.is_file():
            raw = path.read_bytes()
            if len(raw) > 262144:
                raise ValueError("Gateway configuration exceeds the supported inspection size. Back up the settings and check the original configuration for links or oversized files before continuing.")
            if name == ".env" and re.search(rb"(?m)^\s*(?:export\s+)?(?:API_SERVER_HOST|WEBHOOK_HOST)\s*=", raw):
                raise ValueError("Custom gateway listener overrides require inspection. Keep the gateway stopped until its listening settings are verified as local-only.")
            if name == "config.yaml" and re.search(rb"""(?mi)(?:^|[,{])\s*['"]?(?:host|bind|listen_address|bind_address)['"]?\s*:""", raw):
                raise ValueError("Custom host configuration requires inspection before gateway startup. Keep the gateway stopped until its listening settings are verified as local-only.")
            result[name] = hashlib.sha256(raw).hexdigest()
    return result


def inspect_system_gateway(raw, home, launcher):
    """Recognize the vendor system unit and the older owner-launcher layout."""
    return inspect_gateway_unit(raw, home, launcher)[0]


def inspect_gateway_unit(raw, home, launcher, *, user=False):
    from hcm.hermes_assets import checkout_for

    expected_commands = {launcher}
    try:
        checkout = checkout_for(Path(launcher), home)
    except (OSError, ValueError):
        if user:
            raise ValueError("Cannot verify the Hermes executable for hermes-gateway.service. Back up the original unit and review its executable, profile and overrides with your administrator before migration.") from None
        checkout = home / ".hermes/hermes-agent"
    runtime = checkout / ".hermes/bin/hermes"
    if runtime.resolve() == runtime and runtime.is_file() and runtime.owner() == home.owner():
        expected_commands.add(str(runtime))
    sections = {"Unit": {}, "Service": {}, "Install": {}}
    section = None
    for original in raw.decode().splitlines():
        line = original.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line in {"[Unit]", "[Service]", "[Install]"}:
            section = line[1:-1]
            continue
        key, separator, value = line.partition("=")
        if not separator or section not in sections or line.endswith("\\"):
            raise ValueError("The legacy gateway unit has unsupported directive syntax. Back up the original unit and review its executable, profile and overrides with your administrator before migration.")
        sections[section].setdefault(key, []).append(value)
    unit, service, install = (sections[name] for name in ("Unit", "Service", "Install"))
    user_unit = f"user@{home.stat().st_uid}.service"
    identity = home.owner()
    targets = {"network.target", "network-online.target"}
    if not user:
        targets.add(user_unit)
    if (set(unit) - {"Description", "After", "Wants", "StartLimitIntervalSec"}
            or set(install) != {"WantedBy"} or install["WantedBy"] != ["default.target" if user else "multi-user.target"]
            or service.get("User") != (None if user else [identity])
            or any(word not in targets
                   for name in ("After", "Wants") for line in unit.get(name, []) for word in line.split())):
        raise ValueError("The gateway does not use a supported owner-scoped unit. Back up the original unit and review its executable, profile and overrides with your administrator before migration.")
    if unit.get("Description") not in (["Hermes Gateway"], ["Hermes Agent Gateway - Messaging Platform Integration"]):
        raise ValueError("The system unit is not identified as a Hermes gateway. Back up the original unit and review its executable, profile and overrides with your administrator before migration.")
    if unit.get("StartLimitIntervalSec", ["0"]) != ["0"]:
        raise ValueError("The legacy gateway uses custom start limits. Back up the original unit and review its executable, profile and overrides with your administrator before migration.")
    start = shlex.split(service.get("ExecStart", [""])[0])
    prefix, arguments = start[:1], start[1:]
    profile = "default"
    if not user and arguments[:1] in (["-p"], ["--profile"]) and len(arguments) >= 2:
        profile = arguments[1]
        arguments = arguments[2:]
    if not prefix or prefix[0] not in expected_commands or arguments != ["gateway", "run"]:
        raise ValueError("The gateway start command is outside the supported layout. Back up the original unit and review its executable, profile and overrides with your administrator before migration.")
    profile_home = gateway_home(home, profile)
    if profile_home.resolve() != profile_home or (profile != "default" and not profile_home.is_dir()):
        raise ValueError("The legacy gateway profile home could not be verified. Back up the original unit and review its executable, profile and overrides with your administrator before migration.")
    simple = {"Type": {"simple", "notify"}, "NotifyAccess": {"main"},
              "Group": {home.group()}, "Restart": {"always", "on-failure"},
              "KillMode": {"mixed"}, "KillSignal": {"SIGTERM"}, "StandardOutput": {"journal"},
              "StandardError": {"journal"}, "WorkingDirectory": {str(profile_home), str(checkout)},
              "ExecReload": {"/bin/kill -USR1 $MAINPID", "/usr/bin/kill -USR1 $MAINPID"}}
    numeric = {"WatchdogSec", "RestartSec", "TimeoutStopSec", "RestartForceExitStatus",
               "SuccessExitStatus", "RestartPreventExitStatus", "RestartMaxDelaySec", "RestartSteps"}
    allowed = {"User", "Environment", "ExecStart", "ExecStop", "ExecStopPost"} | simple.keys() | numeric
    if user:
        allowed.remove("Group")
    if set(service) - allowed or any(len(values) != 1 for key, values in service.items() if key != "Environment"):
        raise ValueError("The legacy gateway has unexpected service overrides. Back up the original unit and review its executable, profile and overrides with your administrator before migration.")
    for key, options in simple.items():
        if key in service and service[key][0] not in options:
            raise ValueError(f"The legacy gateway uses an unsupported {key} setting. Back up the original unit and review its executable, profile and overrides with your administrator before migration.")
    for key in numeric & service.keys():
        if not re.fullmatch(r"[0-9]{1,5}s?", service[key][0]):
            raise ValueError(f"The legacy gateway uses an unsupported {key} setting. Back up the original unit and review its executable, profile and overrides with your administrator before migration.")
    values = {"HOME": str(home), "USER": identity, "LOGNAME": identity,
              "HERMES_HOME": str(profile_home), "HERMES_SUPERVISED_CHILD": "1"}
    seen = {}
    for setting in service.get("Environment", []):
        fields = shlex.split(setting)
        if len(fields) != 1 or "=" not in fields[0]:
            raise ValueError("The legacy gateway environment is outside the supported layout. Back up the original unit and review its executable, profile and overrides with your administrator before migration.")
        key, value = fields[0].split("=", 1)
        if key in seen or (key != "PATH" and values.get(key) != value):
            raise ValueError("The legacy gateway has an unsupported environment override. Back up the original unit and review its executable, profile and overrides with your administrator before migration.")
        if key == "PATH" and any(not path.startswith("/") or "$" in path or "%" in path for path in value.split(":")):
            raise ValueError("The legacy gateway PATH must contain absolute directories. Back up the original unit and review its executable, profile and overrides with your administrator before migration.")
        seen[key] = value
    if user and not {"HERMES_HOME", "HERMES_SUPERVISED_CHILD"} <= seen.keys():
        raise ValueError("The default HERMES_HOME and supervised-child setting must both be explicit. Back up the original unit and review its executable, profile and overrides with your administrator before migration.")
    for key, module in (("ExecStop", "gateway.systemd_stop_mark"), ("ExecStopPost", "gateway.cgroup_cleanup")):
        if key not in service:
            continue
        value = service[key][0]
        hook = shlex.split(value[1:]) if value.startswith("-") else []
        if not hook or hook[0] != start[0] or hook[1:] != ["--run-module", module]:
            raise ValueError("The legacy gateway has a custom stop hook. Back up the original unit and review its executable, profile and overrides with your administrator before migration.")


    return profile, start, seen


def gateway_file_evidence(path, uid):
    if path.resolve(strict=True) != path:
        raise ValueError("Gateway verification does not accept symlinked paths. Have the administrator check the original unit and launcher ownership before proceeding.")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o002
                or info.st_size > 262144):
            raise ValueError("The gateway unit or executable is not an owner-controlled regular file. Have the administrator check the original unit and launcher ownership before proceeding.")
        if info.st_mode & 0o020:
            group = grp.getgrgid(info.st_gid)
            if (any(pwd.getpwnam(name).pw_uid != uid for name in group.gr_mem)
                    or any(account.pw_gid == info.st_gid and account.pw_uid != uid for account in pwd.getpwall())):
                raise ValueError("Another account can write the gateway unit or executable. Have the administrator check the original unit and launcher ownership before proceeding.")
        raw = stream.read(262145)
        if len(raw) != info.st_size or os.fstat(stream.fileno()).st_ctime_ns != info.st_ctime_ns:
            raise ValueError("The gateway unit or executable changed during inspection. Have the administrator check the original unit and launcher ownership before proceeding.")
    return raw, [str(path), info.st_dev, info.st_ino, hashlib.sha256(raw).hexdigest()]


def verified_default_gateway(home, unit, launcher, manager_env):
    """Qualify and fingerprint only the existing default user unit, without launching Hermes."""
    properties = ("Id,Names,DropInPaths,NeedDaemonReload,ExecStartEx,ExecCondition,ExecStartPre,ExecStartPost,"
                  "Environment,EnvironmentFiles,PassEnvironment,UnsetEnvironment")
    raw = read_state(USER_SYSTEMCTL + ["show", "--all", "--property=" + properties, GATEWAY_UNIT])
    found = dict(line.split("=", 1) for line in (raw or "").splitlines() if "=" in line)
    if (any(found.get(key) != expected for key, expected in {
            "Id": GATEWAY_UNIT, "Names": GATEWAY_UNIT, "DropInPaths": "", "NeedDaemonReload": "no",
            "PassEnvironment": "", "UnsetEnvironment": ""}.items()) or any(
            found.get(key) for key in ("EnvironmentFiles", "ExecCondition", "ExecStartPre", "ExecStartPost"))):
        raise ValueError("Cannot verify hermes-gateway.service: overrides, aliases or a pending reload. Inspect the gateway with systemctl cat hermes-gateway.service and check for competing user units.")
    uid = home.stat().st_uid
    try:
        contents, identity = gateway_file_evidence(unit, uid)
        _, argv, env = inspect_gateway_unit(contents, home, launcher, user=True)
        executable = Path(argv[0]).resolve(strict=True)
        _, runtime = gateway_file_evidence(executable, uid)
        # A supported forwarding launcher must be bound as well as its target.
        _, entry = gateway_file_evidence(Path(launcher).resolve(strict=True), uid)
    except (OSError, KeyError, ValueError) as error:
        reason = str(error) if type(error) is ValueError else "unit or executable evidence is unavailable"
        raise ValueError(f"Cannot verify hermes-gateway.service: {reason}") from None

    command = f"{{ path={argv[0]} ; argv[]={' '.join(argv)} ; flags= ; "
    if (not found.get("ExecStartEx", "").startswith(command)
            or found["ExecStartEx"].count("{") != 1 or not found["ExecStartEx"].endswith(" }")
            or sorted(shlex.split(found.get("Environment", ""))) != sorted(f"{key}={value}" for key, value in env.items())
            or any((key := line.partition("=")[0]).startswith("HERMES_") and key not in env
                   for line in manager_env.splitlines())):
        raise ValueError("Cannot verify hermes-gateway.service: effective startup command or environment differs. Inspect the gateway with systemctl cat hermes-gateway.service and check for competing user units.")

    for manager in (USER_SYSTEMCTL, ["/usr/bin/systemctl"]):
        for operation in ("list-unit-files", "list-units"):
            listing = read_state(manager + [operation, "--all", "--type=service", "--plain", "--no-legend", "--no-pager"])
            if listing is None:
                raise ValueError("Cannot verify hermes-gateway.service: gateway unit listing unavailable. Inspect the gateway with systemctl cat hermes-gateway.service and check for competing user units.")
            names = {line.split()[0] for line in listing.splitlines() if line.strip()}
            if manager == USER_SYSTEMCTL:
                names.discard(GATEWAY_UNIT)
            if any(name.startswith("hermes") and name.endswith(".service") for name in names):
                raise ValueError("Cannot verify hermes-gateway.service: competing gateway state is ambiguous. Inspect the gateway with systemctl cat hermes-gateway.service and check for competing user units.")
    return [identity, runtime, entry]


def replacement_gateway_unit(home, launcher, profile):
    def quote(text):
        return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'

    root = gateway_home(home, profile)
    argv = [launcher] + (["-p", profile] if profile != "default" else []) + ["gateway", "run"]
    command = " ".join(quote(arg) for arg in argv)
    return ("[Unit]\nDescription=Hermes Agent Gateway\nAfter=network-online.target\n\n"
            "[Service]\nType=simple\n" + f"ExecStart={command}\nWorkingDirectory={quote(root)}\n"
            f"Environment={quote(f'HERMES_HOME={root}')}\nEnvironment=HERMES_SUPERVISED_CHILD=1\n"
            "Restart=on-failure\nRestartSec=5\n\n[Install]\nWantedBy=default.target\n")


def publish_gateway_unit(path, contents):
    if path.resolve() != path:
        raise ValueError("The confirmed user gateway path now uses a symlink. Have the administrator check the original unit and launcher ownership before proceeding.")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(contents)
        stream.flush()
        os.fsync(stream.fileno())


def verify_gateway_listener(unit=GATEWAY_UNIT):
    pid = read_state([*USER_SYSTEMCTL, "show", "-p", "MainPID", "--value", unit])
    sockets = read_state(["/usr/bin/ss", "-H", "-ltnp"])
    if not pid or not pid.isdigit() or pid == "0" or sockets is None:
        raise ValueError("Gateway listener state could not be inspected. Keep the gateway stopped until its listening settings are verified as local-only.")
    for line in sockets.splitlines():
        if f"pid={pid}," not in line:
            continue
        address = line.split()[3].rsplit(":", 1)[0].strip("[]")
        try:
            loopback = ipaddress.ip_address(address.split("%", 1)[0]).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ValueError("Gateway exposes a non-loopback TCP listener. Keep the gateway stopped until its listening settings are verified as local-only.")


def preview(home, kind):
    if kind == "gateway-stop":
        fragment = read_state(USER_SYSTEMCTL + ["show", "-p", "FragmentPath", "--value", GATEWAY_UNIT])
        expected = home / ".config/systemd/user" / GATEWAY_UNIT
        if fragment != str(expected) or expected.resolve() != expected or expected.owner() != home.owner():
            raise ValueError("The default user gateway unit is outside the supported layout. Inspect the gateway with systemctl cat hermes-gateway.service and check for competing user units.")
        return {"kind": kind, "actions": [USER_SYSTEMCTL + ["disable", "--now", GATEWAY_UNIT]],
                "effect": "Stop the default user gateway and disable automatic startup."}
    if kind == "engine":
        socket_path = Path("/var/run/docker.sock")
        if not Path(ENGINE[0]).is_file() or not socket_path.is_socket():
            raise ValueError("A running in-distro Docker Engine is required. Check systemctl status docker and verify that the supported Ubuntu engine owns the local socket.")
        try:
            docker_group = grp.getgrnam("docker")
        except KeyError:
            raise ValueError("The Docker group is unavailable. Check systemctl status docker and verify that the supported Ubuntu engine owns the local socket.") from None
        socket_stat = socket_path.stat()
        if socket_stat.st_uid != 0 or socket_stat.st_gid != docker_group.gr_gid:
            raise ValueError("Docker socket ownership is inconsistent with the Linux engine. Check systemctl status docker and verify that the supported Ubuntu engine owns the local socket.")
        if docker_group.gr_gid not in (*os.getgroups(), os.getgid()):
            raise ValueError("Your current session lacks the Docker group. Re-login before verifying the engine.")
        vendor = read_state(ENGINE + ["info", "--format", "{{.OperatingSystem}}"])
        if vendor is None or not vendor.startswith("Ubuntu"):
            raise ValueError("Docker did not identify a compatible Ubuntu Linux engine on the local socket. Check systemctl status docker and verify that the supported Ubuntu engine owns the local socket.")
        return {"kind": kind, "actions": [ENGINE + ["run", "--rm", "hello-world"],
                                         ENGINE + ["pull", "nousresearch/hermes-sandbox:desktop"]],
                "effect": "Run the vendor smoke container and pull the standard Hermes sandbox image."}
    if kind == "desktop":
        if "wsl2" in os.uname().release.lower():
            raise ValueError("Install native Windows Hermes Desktop for use with WSL2.")
        launcher = trusted_hermes(home)
        if shutil.which("gcc", path=HOST_TOOLS) is None:
            raise ValueError("Install the compiler prerequisite before building Desktop.")
        if not any(os.environ.get(key) for key in ("DISPLAY", "WAYLAND_DISPLAY")):
            raise ValueError("Open Hermes Config Manager from a graphical Ubuntu session to launch Desktop.")
        return {"kind": kind, "actions": [[launcher, "desktop"]],
                "effect": "Build and launch Hermes Desktop in your graphical session. On systems that restrict user namespaces, Hermes may launch Electron without its Chromium sandbox."}
    if kind in {"gateway-install", "gateway-start", "gateway-repair"}:
        launcher = trusted_hermes(home)
        linger = read_state(["/usr/bin/loginctl", "show-user", "-p", "Linger", "--value", home.owner()])
        if linger != "yes":
            raise ValueError("Verify systemd and enable user linger before installing the user gateway.")
        manager_env = read_state(USER_SYSTEMCTL + ["show-environment"])
        if manager_env is None:
            raise ValueError("The user systemd manager is unreachable. Check systemctl --user status from your normal Ubuntu login.")
        unit = read_state(["/usr/bin/systemctl", "--user", "show", "-p", "LoadState", "--value", GATEWAY_UNIT])
        if kind == "gateway-start":
            installed = read_state(["/usr/bin/systemctl", "--user", "show", "-p", "FragmentPath", "--value", GATEWAY_UNIT])
            expected = home / ".config/systemd/user" / GATEWAY_UNIT
            if unit != "loaded" or installed != str(expected) or expected.is_symlink():
                raise ValueError("Install the standard user gateway unit before starting it.")
            active = read_state(["/usr/bin/systemctl", "--user", "show", "-p", "ActiveState", "--value", GATEWAY_UNIT])
            if active not in {"inactive", "failed"}:
                raise ValueError("The gateway is already running or in an uncertain state. Review existing gateway units and automatic startup before choosing setup or migration.")
            if read_state(USER_SYSTEMCTL + ["show", "-p", "UnitFileState", "--value", GATEWAY_UNIT]) != "disabled":
                raise ValueError("Expected a disabled gateway unit before first startup. Review existing gateway units and automatic startup before choosing setup or migration.")
            profiles = home / ".hermes/profiles"
            direct = profiles.resolve() == profiles and profiles.is_dir() and any(profiles.iterdir())
            evidence = verified_default_gateway(home, expected, launcher, manager_env) if direct else None
            settings = gateway_config(home, allow_profiles=direct, starting=True)
            return {"kind": kind, "settings": settings,
                    **({"verifiedUnit": evidence} if direct else {}),
                    "actions": [START_DEFAULT_GATEWAY if direct else [launcher, "gateway", "start"],
                                USER_SYSTEMCTL + ["is-active", GATEWAY_UNIT],
                                USER_SYSTEMCTL + ["enable", GATEWAY_UNIT]],
                    "recovery": USER_SYSTEMCTL + ["disable", "--now", GATEWAY_UNIT],
                    "effect": "Start the installed user gateway and verify its listeners before enabling it on sign-in. Stop and disable it if verification or enablement fails."}
        settings = gateway_config(home, allow_profiles=kind == "gateway-repair")
        if unit != "not-found":
            raise ValueError("An installed or unknown gateway needs discovery before replacement. Review existing gateway units and automatic startup before choosing setup or migration.")
        locations = [home / ".config/systemd/user", Path("/etc/systemd/system"),
                     Path("/usr/lib/systemd/user"), Path("/etc/systemd/user")]
        pattern = GATEWAY_UNIT if kind == "gateway-repair" else "*hermes*"
        if any(any(root.glob(pattern)) for root in locations if root.is_dir()):
            raise ValueError("Existing Hermes systemd assets require a separate replacement plan. Review existing gateway units and automatic startup before choosing setup or migration.")
        return {"kind": kind, "settings": settings,
                "actions": [[launcher, "gateway", "install", "--no-start-now", "--no-start-on-login"]],
                "effect": "Install the default gateway unit in a disabled state. Hermes may initialise its configuration; private backups are saved before it runs."}
    raise ValueError("Unknown user-scope operation. Refresh HCM and select an available service action.")


def save_gateway_backup(home, record, settings, profile="default"):
    backup = record.parent / (record.stem + "-backup")
    backup.mkdir(mode=0o700, exist_ok=True)
    for name, expected in settings.items():
        if name not in {"config.yaml", ".env"}:
            raise ValueError("Unexpected file in gateway backup plan. Keep gateways stopped and compare the original configuration with a trusted private backup.")
        source = gateway_home(home, profile) / name
        if source.is_symlink():
            raise ValueError("Gateway configuration uses a symlink. Back up the settings and check the original configuration for links or oversized files before continuing.")
        content = source.read_bytes()
        if hashlib.sha256(content).hexdigest() != expected:
            raise ValueError("Gateway configuration changed before backup. Keep gateways stopped and compare the original configuration with a trusted private backup.")
        descriptor = os.open(backup / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as copy:
            copy.write(content)


def restore_gateway_backup(home, record, expected, modes, profile="default"):
    from hcm.agent_tooling import snapshot, write_file

    backup = record.with_name(record.stem + "-backup")
    for name in ("config.yaml", ".env"):
        target = gateway_home(home, profile) / name
        current = snapshot(target)
        if name in expected:
            saved = snapshot(backup / name)
            if saved is None or hashlib.sha256(saved).hexdigest() != expected[name]:
                raise ValueError("The private gateway configuration backup did not verify. Keep gateways stopped and compare the original configuration with a trusted private backup.")
            if current != saved or target.lstat().st_mode & 0o777 != modes[name]:
                write_file(target, saved, modes[name])
        elif current is not None:
            target.unlink()
    if gateway_config(home, allow_profiles=True, profile=profile) != expected:
        raise ValueError("Restored gateway configuration did not verify. Keep gateways stopped and compare the original configuration with a trusted private backup.")


def managed_desktop_environment(directory, role, port, token, display):
    """Prepare a fresh remote-only Desktop session for a reviewed gateway."""
    if role not in ("cloud", "local") or type(port) is not int or not 0 < port < 65536:
        raise ValueError("Choose one verified managed gateway.")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", token):
        raise ValueError("A separate Desktop gateway credential is required. Configure a dedicated Desktop credential instead of reusing another token.")
    directory = Path(directory)
    found = directory.lstat()
    if (not directory.is_absolute() or directory.resolve(strict=True) != directory
            or os.getuid() == 0 or found.st_uid != os.getuid()
            or not stat.S_ISDIR(found.st_mode) or stat.S_IMODE(found.st_mode) != 0o700):
        raise PermissionError("The Desktop session must be private to the ordinary login. Start Desktop from a private session under your normal Ubuntu account.")
    # A new directory prevents old per-profile gateway choices taking precedence
    # over the environment's reviewed connection.
    if any(directory.iterdir()):
        raise ValueError("Use fresh Desktop client state to avoid stale gateway choices.")
    home = directory / "home"
    user_data = directory / role
    for path in (home, user_data):
        path.mkdir(mode=0o700)
    allowed = {"DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
               "LANG", "LC_ALL"}
    url = f"http://127.0.0.1:{port}"
    # The native roster also reads the connection registry. The environment
    # override alone can leave profile-level requests assigned to This Device.
    write_record(user_data / "connection.json",
                 {"mode": "remote", "remote": {"url": url, "token": token, "authMode": "token"}, "profiles": {}})
    return {**{key: value for key, value in display.items() if key in allowed},
            "HOME": str(home), "PATH": HOST_TOOLS,
            "HERMES_DESKTOP_USER_DATA_DIR": str(user_data),
            "HERMES_DESKTOP_REMOTE_URL": url,
            "HERMES_DESKTOP_REMOTE_TOKEN": token}


def cleanup_desktop_tools(process, tools):
    process.wait()
    shutil.rmtree(tools, ignore_errors=True)


def launch_desktop(argv, home, env, record):
    tools = record.parent / (record.stem + "-desktop-tools")
    tool_path(tools)
    cleanup_deferred = False
    try:
        process = subprocess.Popen(argv, cwd=home, env={**env, "PATH": str(tools)},
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            status = process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            threading.Thread(target=cleanup_desktop_tools, args=(process, tools), daemon=True).start()
            cleanup_deferred = True
            return {"status": "running", "message": "Desktop process started. Verify the opened window."}
        if status:
            raise ValueError(f"Desktop launcher exited with status {status}. Review launcher output and verify the graphical session and AppImage before relaunching.")
        return {"status": "launched", "message": "Desktop launcher exited successfully. Verify the opened window."}
    finally:
        if not cleanup_deferred:
            shutil.rmtree(tools, ignore_errors=True)


def run(home, plan, record):
    result = {"status": "failed", "message": "Operation interrupted or failed. Review completed steps and service status before retrying.", "completed": []}
    started = False
    try:
        kind = plan["kind"]
        if preview(home, kind) != plan:
            raise ValueError("The target changed after preview. Refresh service status and review a new preview.")
        env = {"HOME": str(home), "USER": home.owner(), "LOGNAME": home.owner(),
               "PATH": f"{home}/.local/bin:{HOST_TOOLS}", "LC_ALL": "C.UTF-8"}
        for name in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY"):
            if os.environ.get(name):
                env[name] = os.environ[name]
        if kind in {"gateway-install", "gateway-start", "gateway-repair"}:
            save_gateway_backup(home, record, plan["settings"])
        for arguments in plan["actions"]:
            argv = ["/usr/bin/setpriv", "--no-new-privs", *arguments]
            if kind == "desktop":
                result.update(launch_desktop(argv, home, env, record))
                return
            if kind == "gateway-start" and arguments == plan["actions"][0]:
                if arguments == START_DEFAULT_GATEWAY:
                    if preview(home, kind) != plan:
                        raise ValueError("The gateway unit or configuration changed after startup preview. Refresh service status and review a new preview.")
                elif gateway_config(home, starting=True) != plan["settings"]:
                    raise ValueError("Gateway configuration changed after startup preview. Refresh service status and review a new preview.")
                started = True
            if kind == "gateway-start" and arguments == USER_SYSTEMCTL + ["enable", GATEWAY_UNIT]:
                verify_gateway_listener()
            status, _ = run_bounded(argv, home=home, env=env, timeout=480)
            if status:
                raise ValueError(f"{Path(arguments[0]).name} exited with status {status}. Check detected state before retrying.")
            result["completed"].append(arguments)
            write_record(record, {**result, "status": "pending"})
        if kind == "gateway-start":
            if read_state(USER_SYSTEMCTL + ["is-enabled", GATEWAY_UNIT]) != "enabled":
                raise ValueError("Gateway startup succeeded but enablement could not be verified. Run systemctl --user is-enabled hermes-gateway.service and review automatic startup.")
        elif kind == "gateway-stop":
            if read_state(USER_SYSTEMCTL + ["show", "-p", "ActiveState", "--value", GATEWAY_UNIT]) != "inactive":
                raise ValueError("The gateway did not verify as stopped. Check systemctl --user status hermes-gateway.service before repeating changes.")
        elif kind in {"gateway-install", "gateway-repair"}:
            loaded = read_state(["/usr/bin/systemctl", "--user", "show", "-p", "LoadState", "--value", GATEWAY_UNIT])
            active = read_state(["/usr/bin/systemctl", "--user", "show", "-p", "ActiveState", "--value", GATEWAY_UNIT])
            enabled = read_state(USER_SYSTEMCTL + ["show", "-p", "UnitFileState", "--value", GATEWAY_UNIT])
            if (loaded, active, enabled) != ("loaded", "inactive", "disabled"):
                raise ValueError("Could not verify the gateway unit as installed, inactive and disabled. Check systemctl --user status hermes-gateway.service before repeating changes.")
            result.update(status="verified", message="Gateway unit installed. Preview gateway start to verify the current configuration.")
            return
        result.update(status="verified", message="The selected operation and its checks completed.")
    except ValueError as error:
        result["message"] = str(error)
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        if started and result["status"] == "failed":
            try:
                status, _ = run_bounded(plan["recovery"], home=home, env=env, timeout=30)
                if status:
                    result["message"] += " Gateway stop did not verify. Check systemctl --user status hermes-gateway.service before repeating changes."
            except (OSError, subprocess.SubprocessError):
                result["message"] += " Gateway stop did not complete. Check systemctl --user status hermes-gateway.service before repeating changes."
        write_record(record, result)
