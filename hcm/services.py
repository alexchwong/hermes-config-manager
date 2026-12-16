"""User-scope operations for the qualified host tools."""
from pathlib import Path
import grp
import hashlib
import ipaddress
import re
import os
import shutil
import subprocess
import threading

from hcm.privilege import write_record
from hcm.vendor import run_bounded, tool_path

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
        raise ValueError("The standard Hermes launcher is unavailable or belongs to another user.")
    return str(launcher)


def gateway_config(home, allow_profiles=False):
    profiles = home / ".hermes/profiles"
    if not allow_profiles and profiles.exists() and any(profiles.iterdir()):
        raise ValueError("Existing named profiles need a qualified gateway migration plan.")
    result = {}
    for name in ("config.yaml", ".env"):
        path = home / ".hermes" / name
        if path.is_symlink():
            raise ValueError("Gateway configuration uses a symlink.")
        if path.is_file():
            raw = path.read_bytes()
            if len(raw) > 262144:
                raise ValueError("Gateway configuration exceeds the supported inspection size.")
            if name == ".env" and re.search(rb"(?m)^\s*(?:export\s+)?(?:API_SERVER_HOST|WEBHOOK_HOST)\s*=", raw):
                raise ValueError("Custom gateway listener overrides require inspection.")
            if name == "config.yaml" and re.search(rb"""(?mi)(?:^|[,{])\s*['"]?(?:host|bind|listen_address|bind_address)['"]?\s*:""", raw):
                raise ValueError("Custom host configuration requires inspection before gateway startup.")
            result[name] = hashlib.sha256(raw).hexdigest()
    return result


def verify_gateway_listener():
    pid = read_state(["/usr/bin/systemctl", "--user", "show", "-p", "MainPID", "--value", GATEWAY_UNIT])
    sockets = read_state(["/usr/bin/ss", "-H", "-ltnp"])
    if not pid or not pid.isdigit() or pid == "0" or sockets is None:
        raise ValueError("Gateway listener state could not be inspected.")
    for line in sockets.splitlines():
        if f"pid={pid}," not in line:
            continue
        address = line.split()[3].rsplit(":", 1)[0].strip("[]")
        try:
            loopback = ipaddress.ip_address(address.split("%", 1)[0]).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ValueError("Gateway exposes a non-loopback TCP listener.")


def preview(home, kind):
    if kind == "gateway-stop":
        fragment = read_state(USER_SYSTEMCTL + ["show", "-p", "FragmentPath", "--value", GATEWAY_UNIT])
        expected = home / ".config/systemd/user" / GATEWAY_UNIT
        if fragment != str(expected) or expected.resolve() != expected or expected.owner() != home.owner():
            raise ValueError("The default user gateway unit is outside the supported layout.")
        return {"kind": kind, "actions": [USER_SYSTEMCTL + ["disable", "--now", GATEWAY_UNIT]],
                "effect": "Stop the default user gateway and disable automatic startup."}
    if kind == "engine":
        socket_path = Path("/var/run/docker.sock")
        if not Path(ENGINE[0]).is_file() or not socket_path.is_socket():
            raise ValueError("A running in-distro Docker Engine is required.")
        try:
            docker_group = grp.getgrnam("docker")
        except KeyError:
            raise ValueError("The Docker group is unavailable.") from None
        socket_stat = socket_path.stat()
        if socket_stat.st_uid != 0 or socket_stat.st_gid != docker_group.gr_gid:
            raise ValueError("Docker socket ownership is inconsistent with the Linux engine.")
        if docker_group.gr_gid not in (*os.getgroups(), os.getgid()):
            raise ValueError("Your current session lacks the Docker group. Re-login before verifying the engine.")
        vendor = read_state(ENGINE + ["info", "--format", "{{.OperatingSystem}}"])
        if vendor is None or not vendor.startswith("Ubuntu"):
            raise ValueError("Docker did not identify a compatible Ubuntu Linux engine on the local socket.")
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
        if read_state(["/usr/bin/systemctl", "--user", "show-environment"]) is None:
            raise ValueError("The user systemd manager is unreachable.")
        unit = read_state(["/usr/bin/systemctl", "--user", "show", "-p", "LoadState", "--value", GATEWAY_UNIT])
        settings = gateway_config(home, allow_profiles=kind == "gateway-repair")
        if kind == "gateway-start":
            installed = read_state(["/usr/bin/systemctl", "--user", "show", "-p", "FragmentPath", "--value", GATEWAY_UNIT])
            expected = home / ".config/systemd/user" / GATEWAY_UNIT
            if unit != "loaded" or installed != str(expected) or expected.is_symlink():
                raise ValueError("Install the standard user gateway unit before starting it.")
            active = read_state(["/usr/bin/systemctl", "--user", "show", "-p", "ActiveState", "--value", GATEWAY_UNIT])
            if active not in {"inactive", "failed"}:
                raise ValueError("The gateway is already running or in an uncertain state.")
            if read_state(USER_SYSTEMCTL + ["show", "-p", "UnitFileState", "--value", GATEWAY_UNIT]) != "disabled":
                raise ValueError("Expected a disabled gateway unit before first startup.")
            return {"kind": kind, "settings": settings,
                    "actions": [[launcher, "gateway", "start"],
                                USER_SYSTEMCTL + ["is-active", GATEWAY_UNIT],
                                USER_SYSTEMCTL + ["enable", GATEWAY_UNIT]],
                    "recovery": USER_SYSTEMCTL + ["disable", "--now", GATEWAY_UNIT],
                    "effect": "Start the installed user gateway and verify its listeners before enabling it on sign-in. Stop and disable it if verification or enablement fails."}
        if unit != "not-found":
            raise ValueError("An installed or unknown gateway needs discovery before replacement.")
        locations = [home / ".config/systemd/user", Path("/etc/systemd/system"),
                     Path("/usr/lib/systemd/user"), Path("/etc/systemd/user")]
        pattern = GATEWAY_UNIT if kind == "gateway-repair" else "*hermes*"
        if any(any(root.glob(pattern)) for root in locations if root.is_dir()):
            raise ValueError("Existing Hermes systemd assets require a separate replacement plan.")
        return {"kind": kind, "settings": settings,
                "actions": [[launcher, "gateway", "install", "--no-start-now", "--no-start-on-login"]],
                "effect": "Install the default gateway unit in a disabled state. Hermes may initialise its configuration; private backups are saved before it runs."}
    raise ValueError("Unknown user-scope operation.")


def save_gateway_backup(home, record, settings):
    backup = record.parent / (record.stem + "-backup")
    backup.mkdir(mode=0o700, exist_ok=True)
    for name, expected in settings.items():
        if name not in {"config.yaml", ".env"}:
            raise ValueError("Unexpected file in gateway backup plan.")
        source = home / ".hermes" / name
        if source.is_symlink():
            raise ValueError("Gateway configuration uses a symlink.")
        content = source.read_bytes()
        if hashlib.sha256(content).hexdigest() != expected:
            raise ValueError("Gateway configuration changed before backup.")
        descriptor = os.open(backup / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as copy:
            copy.write(content)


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
            raise ValueError(f"Desktop launcher exited with status {status}.")
        return {"status": "launched", "message": "Desktop launcher exited successfully. Verify the opened window."}
    finally:
        if not cleanup_deferred:
            shutil.rmtree(tools, ignore_errors=True)


def run(home, plan, record):
    result = {"status": "failed", "message": "Operation interrupted or failed.", "completed": []}
    started = False
    try:
        kind = plan["kind"]
        if preview(home, kind) != plan:
            raise ValueError("The target changed after preview.")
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
            if kind == "gateway-start" and arguments[1:] == ["gateway", "start"]:
                if gateway_config(home) != plan["settings"]:
                    raise ValueError("Gateway configuration changed during installation.")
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
                raise ValueError("Gateway startup succeeded but enablement could not be verified.")
        elif kind == "gateway-stop":
            if read_state(USER_SYSTEMCTL + ["show", "-p", "ActiveState", "--value", GATEWAY_UNIT]) != "inactive":
                raise ValueError("The gateway did not verify as stopped.")
        elif kind in {"gateway-install", "gateway-repair"}:
            loaded = read_state(["/usr/bin/systemctl", "--user", "show", "-p", "LoadState", "--value", GATEWAY_UNIT])
            active = read_state(["/usr/bin/systemctl", "--user", "show", "-p", "ActiveState", "--value", GATEWAY_UNIT])
            enabled = read_state(USER_SYSTEMCTL + ["show", "-p", "UnitFileState", "--value", GATEWAY_UNIT])
            if (loaded, active, enabled) != ("loaded", "inactive", "disabled"):
                raise ValueError("Could not verify the gateway unit as installed, inactive and disabled.")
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
                    result["message"] += " Gateway stop did not verify."
            except (OSError, subprocess.SubprocessError):
                result["message"] += " Gateway stop did not complete."
        write_record(record, result)
