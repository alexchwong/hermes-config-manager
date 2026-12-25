"""User-scope operations for the qualified host tools."""
from pathlib import Path
import re
import os
import shlex
import stat
import subprocess

from hcm.privilege import write_record
from hcm.vendor import run_bounded

HOST_TOOLS = "/usr/bin:/usr/sbin:/bin:/sbin"
GATEWAY_UNIT = "hermes-gateway.service"
USER_SYSTEMCTL = ["/usr/bin/systemctl", "--user"]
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


def inspect_system_gateway(raw, home, launcher):
    """Recognize the vendor system unit and the older owner-launcher layout."""
    from hcm.hermes_assets import checkout_for

    expected_commands = {launcher}
    try:
        checkout = checkout_for(Path(launcher), home)
    except (OSError, ValueError):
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
    targets = {"network.target", "network-online.target", user_unit}
    if (set(unit) - {"Description", "After", "Wants", "StartLimitIntervalSec"}
            or set(install) != {"WantedBy"} or install["WantedBy"] != ["multi-user.target"]
            or service.get("User") != [identity]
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
    if arguments[:1] in (["-p"], ["--profile"]) and len(arguments) >= 2:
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
    for key, module in (("ExecStop", "gateway.systemd_stop_mark"), ("ExecStopPost", "gateway.cgroup_cleanup")):
        if key not in service:
            continue
        value = service[key][0]
        hook = shlex.split(value[1:]) if value.startswith("-") else []
        if not hook or hook[0] != start[0] or hook[1:] != ["--run-module", module]:
            raise ValueError("The legacy gateway has a custom stop hook. Back up the original unit and review its executable, profile and overrides with your administrator before migration.")
    return profile


def preview(home, kind):
    if kind == "gateway-stop":
        fragment = read_state(USER_SYSTEMCTL + ["show", "-p", "FragmentPath", "--value", GATEWAY_UNIT])
        expected = home / ".config/systemd/user" / GATEWAY_UNIT
        if fragment != str(expected) or expected.resolve() != expected or expected.owner() != home.owner():
            raise ValueError("The default user gateway unit is outside the supported layout. Inspect the gateway with systemctl cat hermes-gateway.service and check for competing user units.")
        return {"kind": kind, "actions": [USER_SYSTEMCTL + ["disable", "--now", GATEWAY_UNIT]],
                "effect": "Stop the default user gateway and disable automatic startup."}
    raise ValueError("Unknown user-scope operation. Refresh HCM and select an available service action.")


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


def run(home, plan, record):
    result = {"status": "failed", "message": "Operation interrupted or failed. Review completed steps and service status before retrying.", "completed": []}
    try:
        kind = plan["kind"]
        if preview(home, kind) != plan:
            raise ValueError("The target changed after preview. Refresh service status and review a new preview.")
        env = {"HOME": str(home), "USER": home.owner(), "LOGNAME": home.owner(),
               "PATH": f"{home}/.local/bin:{HOST_TOOLS}", "LC_ALL": "C.UTF-8"}
        for name in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY"):
            if os.environ.get(name):
                env[name] = os.environ[name]
        for arguments in plan["actions"]:
            argv = ["/usr/bin/setpriv", "--no-new-privs", *arguments]
            status, _ = run_bounded(argv, home=home, env=env, timeout=480)
            if status:
                raise ValueError(f"{Path(arguments[0]).name} exited with status {status}. Check detected state before retrying.")
            result["completed"].append(arguments)
            write_record(record, {**result, "status": "pending"})
        if kind == "gateway-stop":
            if read_state(USER_SYSTEMCTL + ["show", "-p", "ActiveState", "--value", GATEWAY_UNIT]) != "inactive":
                raise ValueError("The gateway did not verify as stopped. Check systemctl --user status hermes-gateway.service before repeating changes.")
        result.update(status="verified", message="The selected operation and its checks completed.")
    except ValueError as error:
        result["message"] = str(error)
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        write_record(record, result)
