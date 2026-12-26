"""Launch the native Linux client with only its selected gateway reachable."""
import argparse
import base64
from contextlib import contextmanager
import fcntl
import hashlib
import hmac
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
import secrets
import socket
from socketserver import BaseRequestHandler, ThreadingTCPServer
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

from hcm.confinement import private_text
from hcm.managed_desktop import LOCAL_OPERATIONS, LOCAL_PROTOCOL, LOCAL_TEST_FAILURES, LOCAL_TEST_TIMEOUT, SOCKET, LocalTestFailed, line, reply, transfer
from hcm.managed_files import owner_token, peer
from hcm.privilege import progress, transfer_progress, write_record
from hcm.services import managed_desktop_environment
from hcm.versions import HERMES_ASSETS, RELEASE, linux_desktop_release
from hcm.workspace import private_directory

PORT = 19119
BWRAP = "/usr/bin/bwrap"
XEPHYR = "/usr/bin/Xephyr"
DIST = Path("resources/app.asar.unpacked/dist")
ROLE_COLORS = {"cloud": "blue", "local": "red"}


def application_id(role):
    return f"hcm-hermes-{role}"


def role_icon(role, size):
    return Path(__file__).resolve().parent / "icons" / f"hermes-{role}-{ROLE_COLORS[role]}-{size}.png"


def menu_entry(launcher, role=None):
    # Exec quoting follows the Desktop Entry Specification.
    quoted = "".join("\\" + char if char in '"`$\\' else char for char in str(launcher)).replace("\\", "\\\\").replace("%", "%%")
    if role:
        icon = str(role_icon(role, 256)).replace('\\', '\\\\')
        return (f"[Desktop Entry]\nType=Application\nName={role.title()} Hermes\n"
                f'Exec="{quoted}" --desktop {role}\nIcon={icon}\nStartupWMClass={application_id(role)}\n'
                "Terminal=false\nCategories=Utility;\nX-HCM-Launcher=1\n")
    return ("[Desktop Entry]\nType=Application\nName=Hermes Container Manager\nComment=Manage local and cloud Hermes\n"
            f'Exec="{quoted}"\nTerminal=true\nCategories=Utility;\nX-HCM-Launcher=1\n')


def applications_folder(home):
    folder = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share") / "applications"
    return folder if folder.is_absolute() else home / ".local/share/applications"


def owned_entry(entry):
    """Never adopt or remove another launcher, including a link at our filename."""
    try:
        info = entry.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_size <= 4096:
        data = entry.read_bytes()
        if b"X-HCM-Launcher=1" in data.splitlines():
            return data
    return b""


def register_entries(home, launcher, entries):
    if any(char in str(launcher) for char in "\n\r\t"):
        return
    folder = applications_folder(home)
    for name, role in entries.items():
        try:
            folder.mkdir(mode=0o755, parents=True, exist_ok=True)
            entry = folder / name
            content = menu_entry(launcher, role).encode("utf-8")
            if owned_entry(entry) in (b"", content):
                continue
            with tempfile.NamedTemporaryFile(dir=folder, prefix=".hcm-", delete=False) as staged:
                staged.write(content)
            os.chmod(staged.name, 0o644)
            os.replace(staged.name, entry)
        except (OSError, ValueError):
            # An unavailable menu must not block Desktop launch.
            continue


ROLE_ENTRIES = {application_id(role) + ".desktop": role for role in ROLE_COLORS}


def register_desktop_entries():
    launcher = Path(__file__).resolve().parent.parent / "hermes-config-manager"
    register_entries(Path.home(), launcher, ROLE_ENTRIES)


def remove_desktop_entries():
    folder = applications_folder(Path.home())
    for name in ROLE_ENTRIES:
        entry = folder / name
        if owned_entry(entry):
            entry.unlink(missing_ok=True)


def package_name(release):
    if (not isinstance(release, dict) or set(release) != {"version", "architecture", "url", "sha512", "size"}
            or not isinstance(release["version"], str) or not re.fullmatch(RELEASE, release["version"])
            or release["architecture"] != {"x86_64": "x86_64", "aarch64": "arm64"}.get(os.uname().machine)
            or type(release["size"]) is not int or not 0 < release["size"] <= 2 * 1024**3):
        raise ValueError("Managed Desktop metadata does not match this platform.")
    digest = base64.b64decode(release["sha512"], validate=True)
    origin = urlsplit(release["url"])
    if (len(digest) != 64 or origin.scheme != "https" or origin.netloc != HERMES_ASSETS
            or origin.fragment or origin.query or not re.fullmatch(
                rf"/releases/tag/[A-Za-z0-9_.-]+/HermesBundled-{re.escape(release['version'])}-linux-{release['architecture']}\.AppImage",
                origin.path)):
        raise ValueError("Managed Desktop metadata is not an official release record.")
    return digest.hex() + ".AppImage"


def installed_package(state):
    directory = state / "desktop-packages"
    receipt = directory / "current.json"
    if directory.resolve() != directory:
        raise ValueError("Managed Desktop data has a linked directory.")
    release = json.loads(private_text(receipt, 16384))
    return directory / package_name(release), release


def installed_package_evidence(state):
    """Describe the receipt and its matching file without reading AppImage bytes."""
    directory = state / "desktop-packages"
    try:
        try:
            info = directory.lstat()
        except FileNotFoundError:
            if directory.resolve() == directory:
                return {"status": "absent", "version": None, "path": None}
            raise ValueError("Linked package location.") from None
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or directory.resolve() != directory):
            raise ValueError("Invalid package directory.")
        try:
            (directory / "current.json").lstat()
        except FileNotFoundError:
            return {"status": "absent", "version": None, "path": None}
        file, release = installed_package(state)
        info = file.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_size == release["size"]:
            return {"status": "installed", "version": release["version"], "path": str(file)}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"status": "unverified", "version": None, "path": None}


def installed_version(state):
    return installed_package_evidence(state)["version"]


def check_install_receipt(state, plan):
    if "installedPackage" in plan and installed_package_evidence(state) != plan["installedPackage"]:
        raise ValueError("The installed Desktop changed after review. Check its version and review the package again.")


def verify_package_bytes(source, destination, release, record=None, message='Copying Desktop'):
    report = transfer_progress(record, message, release['size'])
    remaining = release["size"]
    digest = hashlib.sha512()
    with destination.open("xb") as staged:
        while remaining and (chunk := source.read(min(remaining, 1 << 20))):
            remaining -= len(chunk)
            digest.update(chunk)
            staged.write(chunk)
            report(release['size'] - remaining)
        progress(record, 'Verifying Desktop size and checksum…')
        if remaining or source.read(1):
            raise ValueError("The Desktop file size does not match the reviewed official release.")
        if not hmac.compare_digest(digest.digest(), base64.b64decode(release["sha512"], validate=True)):
            raise ValueError("The Desktop bytes do not match the verified official release.")
        staged.flush()
        os.fsync(staged.fileno())
    destination.chmod(0o500)


def install_package(state, plan, record):
    release = plan["release"]
    try:
        if linux_desktop_release() != release:
            raise ValueError("The official release changed after review. Check versions and review the new package.")
        directory = state / "desktop-packages"
        private_directory(directory)
        if directory.resolve() != directory or not Path(BWRAP).is_file():
            raise ValueError("Desktop needs a private package directory and bubblewrap in Ubuntu.")
        filename = package_name(release)
        with tempfile.TemporaryDirectory(prefix="stage-", dir=directory) as temporary:
            staged = Path(temporary) / "Hermes.AppImage"
            progress(record, "Preparing the Desktop package…")
            if plan.get("source"):
                stage_application(Path(plan["source"]), staged, release, record)
            else:
                connection = HTTPSConnection(HERMES_ASSETS, timeout=35)
                try:
                    connection.request("GET", urlsplit(release["url"]).path,
                                       headers={"User-Agent": "Hermes-Config-Manager"})
                    with connection.getresponse() as response:
                        if response.status != 200:
                            raise ValueError("Official Desktop download unavailable. Retry or review a matching local copy.")
                        verify_package_bytes(response, staged, release, record, "Downloading Desktop")
                finally:
                    connection.close()
            extract = Path(temporary) / "verify"
            extract.mkdir(mode=0o700)
            progress(record, "Extracting and validating Desktop…")
            bundle = unpack(staged, extract)
            cache_mark(directory.parent, bundle, release)
            progress(record, "Installing verified Desktop…")
            check_install_receipt(state, plan)
            os.replace(staged, directory / filename)
            write_record(directory / "current.json", release)
        register_desktop_entries()
        write_record(record, {"status": "verified", "message": "Official Desktop installed. Open Agents to connect it to a managed gateway."})
    except ValueError as error:
        write_record(record, {"status": "failed", "message": str(error)})
    except (OSError, HTTPException, subprocess.SubprocessError):
        write_record(record, {"status": "failed",
                              "message": "Desktop setup stopped. Check disk space, the official download and bubblewrap before trying again."})


def open_gateway(role, operation, key, *, confined=False, action=None):
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        timeouts = {"open": 175, "restart": 175, "test-local": LOCAL_TEST_TIMEOUT + 120}
        connection.settimeout(timeouts.get(operation, 30))
        connection.connect(str(SOCKET))
        # The host verifies root before mounting the service's socket. Inside
        # the single-user sandbox, the kernel reports unmapped root as overflowuid.
        overflow = int(Path("/proc/sys/kernel/overflowuid").read_text()) if confined else 0
        if peer(connection) not in (0, overflow):
            raise PermissionError("The managed Desktop service is outside the protected installation. Close Desktop and verify the protected service in Agents before reconnecting.")
        request = {"role": role, "operation": operation, "key": key, **(action or {})}
        if role == "local" and operation in LOCAL_OPERATIONS:
            request["localProtocol"] = LOCAL_PROTOCOL
        if operation == "open":
            # A dashboard-only service rejects the reviewed gateway envelope before it can start a sidecar.
            request.setdefault("actionReference", None)
        reply(connection, request)
        result = line(connection)
        if "error" in result:
            if operation == "test-local" and result.get("failure") in LOCAL_TEST_FAILURES:
                raise LocalTestFailed(result["failure"])
            raise PermissionError("The selected contained Desktop gateway is unavailable. Verify the selected environment and gateway in Agents before relaunching Desktop.")
        return connection, result
    except BaseException:
        connection.close()
        raise


@contextmanager
def desktop_lock(state, role):
    path = state / f"desktop-{role}.lock"
    flags = os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags, 0o600), "rb") as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("Verify the private Desktop session directory before launching.")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


# Desktop 1.0.8's shared UI store also accepts arbitrary keys. Keep the
# reviewed UI keys, not connection groups, link approvals or browser storage.
UI_KEYS = {"hermes.desktop." + key for key in """
    backdrop.v1 chat-text-scale.v1 edgeHoverReveal.v1 interfaceMode.v1 portalAccent.v1
    portalArtwork.v1 portalDensity.v1 portalReadingWidth.v1 portalSidebarStyle.v1 textDirection
    translucency.v2 user-bubble-transparency.v1 agentShell.v1 agentsGroupedByWorkspace
    profileColors profileOrder profileRailVisible sessionListDensity sessionOrder sessionOrder.manual
    showAllProfiles sidebarAgentsGrouped.allProfiles sidebarCardRows sidebarGrouping
    sidebarGrouping.allProfiles sidebarHideMessaging sidebarRowMeta sidebarShowAllSessions
    sidebarShowArchived sidebarSortKey statusbarHidden.v2 statusbarOrder.v1 statusbarVisible.v2
    hideThreadTimeline reasoning.collapsedByDefault toolView.hideCodeDiffs toolView.technical
    capabilities.catalogCardView composerAutopredict.v1 composerPopout.enabled composerPopout.gesturesEnabled
    files.showIgnored keybinds layoutPresets.v2 panesFlipped tabStripDefault titlebarAppActions
    guidance.v1 tips.last.v1 tips.next.v1 tips.retired.v1 tips.rotation.v1 tips.shownAt.v1 tours.v1
    autoSpeakReplies completionSoundVariantId completionSoundVolume hapticsMuted videoPlaybackSpeed
    collapsed-providers favorite-models known-models model-presets visible-models
""".split()} | {
    "hermes-desktop-theme-v2", "hermes-desktop-mode-v1", "hermes-desktop-profile-themes-v1",
    "hermes-desktop-profile-modes-v1", "hermes-desktop-user-themes-v1", "hermes-onboarding-skipped-v1",
}
UI_STORE = "hermes-home/ui-preferences.json"
PREFERENCE_FILES = (UI_STORE, "native-theme.json", "window-state.json", "zoom-state.json")


def preference_path(state, role):
    if role not in ("local", "cloud"):
        raise ValueError("Choose Local or Cloud in Desktop settings.")
    root = state / "desktop-data"
    private_directory(root)
    private_directory(root / role)
    return root / role / "preferences.json"


def reset_preferences(state, role):
    path = preference_path(state, role)
    with desktop_lock(state, role) as acquired:
        if not acquired:
            raise ValueError("Close this environment's Desktop window before resetting its settings.")
        path.unlink(missing_ok=True)


def read_preferences(path):
    # The client can replace even the hermes-home directory with a link.
    try:
        if path.parent.resolve(strict=True) == path.parent:
            value = json.loads(private_text(path, 8 * 1024**2))
            if isinstance(value, dict):
                return value
    except (OSError, ValueError, RecursionError, RuntimeError):
        pass  # A damaged preference must not block a clean launch.
    return {}


def filtered_preferences(name, data):
    if not isinstance(data, dict):
        return {}
    if name == UI_STORE and isinstance(data.get("values"), dict):
        values = {k: v for k, v in data["values"].items()
                  if k in UI_KEYS and isinstance(v, str) and len(v) <= 262144}
        return {"version": 1, "generation": secrets.token_hex(16), "revision": 1, "values": values}
    if name == "native-theme.json" and data.get("themeSource") in ("light", "dark", "system"):
        return {"themeSource": data["themeSource"]}
    if name == "zoom-state.json" and type(data.get("zoomLevel")) in (int, float) and -20 <= data["zoomLevel"] <= 20:
        return {"zoomLevel": data["zoomLevel"]}
    if name == "window-state.json":
        return {k: v for k, v in data.items() if type(v) in (int, bool) and k in
                ("width", "height", "x", "y", "isMaximized", "boundsCapturedFullScreen")}
    return {}


@contextmanager
def desktop_preferences(state, role, user_data):
    # Called under desktop_lock. Only freshly written copies enter the sandbox;
    # the persistent directory is never mounted. Read back after bwrap exits.
    path = preference_path(state, role)
    saved = read_preferences(path)
    for name in PREFERENCE_FILES:
        if data := filtered_preferences(name, saved.get(name)):
            private_directory((user_data / name).parent)
            write_record(user_data / name, data)
    yield
    updated = {name: data for name in PREFERENCE_FILES
               if (data := filtered_preferences(name, read_preferences(user_data / name)))}
    if updated:
        write_record(path, updated)


def desktop_removal_target(state):
    directory = state / "desktop-packages"
    try:
        info = directory.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("Check the private Desktop package directory before reviewing removal.")
    with desktop_lock(state, "local") as local, desktop_lock(state, "cloud") as cloud:
        if not (local and cloud):
            raise ValueError("Close managed Desktop before reviewing its removal.")
    return [info.st_dev, info.st_ino]


def retire_desktop(state, target, nonce):
    with desktop_lock(state, "local") as local, desktop_lock(state, "cloud") as cloud:
        if not (local and cloud):
            raise PermissionError("Close managed Desktop and resume the uninstall.")
        directory = state / "desktop-packages"
        if target is None:
            if os.path.lexists(directory):
                raise PermissionError("The Desktop package changed. Review the remaining items.")
            remove_desktop_entries()
            return
        info = directory.lstat()
        destination = state / ("retired-desktop-" + nonce)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or [info.st_dev, info.st_ino] != target or os.path.lexists(destination)):
            raise PermissionError("The reviewed Desktop package changed. Close managed Desktop and review the remaining items.")
        os.rename(directory, destination)
        remove_desktop_entries()


def relay(role, application):
    # Only the relay holds the separate owner-socket ticket.
    key = os.environ.pop("HCM_DESKTOP_RELAY_TICKET")

    class Client(BaseRequestHandler):
        def handle(self):
            try:
                remote, result = open_gateway(role, "connect", key, confined=True)
                with remote:
                    if result != {"connected": True}:
                        return
                    remote.settimeout(600)
                    self.request.settimeout(600)
                    sending = threading.Thread(target=transfer, args=(self.request, remote), daemon=True)
                    sending.start()
                    transfer(remote, self.request)
                    sending.join(1)
            except (OSError, ValueError):
                pass

    with ThreadingTCPServer(("127.0.0.1", PORT), Client) as server:
        server.daemon_threads = True
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            return subprocess.run([application, "--no-sandbox", "--disable-gpu"],
                                  check=False, stdin=subprocess.DEVNULL).returncode
        finally:
            server.shutdown()
            worker.join()


def stage_application(source, destination, release, record=None):
    if not source.is_absolute() or source.resolve(strict=True) != source:
        raise ValueError("Choose the official Hermes Agent Desktop AppImage by its full path.")
    opened = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(opened, "rb") as package:
        info = os.fstat(opened)
        if not stat.S_ISREG(info.st_mode) or info.st_size != release["size"]:
            raise ValueError("The Desktop file size does not match the reviewed official release.")
        verify_package_bytes(package, destination, release, record)


def display_socket(path):
    try:
        return path.is_absolute() and path.is_socket()
    except PermissionError:
        # A session inherited across a user switch can point to another login.
        return False


def wayland_socket(env):
    display, runtime = env.get("WAYLAND_DISPLAY", ""), env.get("XDG_RUNTIME_DIR", "")
    if re.fullmatch(r"wayland-[0-9]+", display) and runtime:
        path = Path(runtime) / display
        if display_socket(path):
            return path
    return None


def display_state(env):
    if wayland_socket(env):
        return "wayland"
    match = re.fullmatch(r":([0-9]+)(?:\.[0-9]+)?", env.get("DISPLAY", ""))
    if match and display_socket(Path("/tmp/.X11-unix") / ("X" + match[1])):
        return "x11" if os.access(XEPHYR, os.X_OK) else "x11-needs-xephyr"
    return "unavailable"


def display_problem(state, wsl):
    if state == "x11-needs-xephyr":
        return "Install the private X11 display from Agents before opening managed Desktop."
    if state == "unavailable":
        if wsl:
            return ("Restore the WSLg display before opening managed Desktop. Save your work, run wsl --update "
                    "and wsl --shutdown in Windows PowerShell, then reopen the selected Ubuntu distribution.")
        return "Start HCM from a local Ubuntu Wayland or X11 session before opening managed Desktop."
    return None


@contextmanager
def private_display(directory, role):
    env = dict(os.environ)
    state = display_state(env)
    if state == "wayland":
        yield env
        return
    if problem := display_problem(state, "wsl2" in os.uname().release.lower()):
        raise ValueError(problem)
    host_display = env["DISPLAY"]
    display = str(100 + secrets.randbelow(900))
    path = Path("/tmp/.X11-unix") / ("X" + display)
    auth = directory / "nested-authority"
    auth.touch(mode=0o600, exist_ok=False)
    subprocess.run(["/usr/bin/xauth", "-q", "-f", str(auth), "add", ":" + display,
                    "MIT-MAGIC-COOKIE-1", secrets.token_hex(16)], check=True, timeout=10)
    if os.path.lexists(path):
        raise ValueError("Could not allocate a private X11 display. Start Desktop again.")
    with subprocess.Popen([XEPHYR, ":" + display, "-title", "HCM " + role.title(),
                           "-name", application_id(role),
                           "-screen", "1152x768", "-nolisten", "tcp", "-auth", str(auth)],
                          env=env, stdin=subprocess.DEVNULL) as nested:
        try:
            for _ in range(100):
                if nested.poll() is not None:
                    break
                if display_socket(path) and path.stat().st_uid == os.getuid():
                    yield {**env, "DISPLAY": ":" + display, "XAUTHORITY": str(auth)}
                    return
                time.sleep(0.05)
            raise ValueError(f"The private X11 display could not open on {host_display}. Check Xephyr and your desktop session.")
        finally:
            if nested.poll() is None:
                nested.terminate()


def display_mounts(env, session):
    mounts = []
    path = wayland_socket(env)
    if path:
        env.pop("DISPLAY", None)
        env.pop("XAUTHORITY", None)
    match = re.fullmatch(r":([0-9]+)(?:\.[0-9]+)?", env.get("DISPLAY", ""))
    if match:
        path = Path("/tmp/.X11-unix") / ("X" + match[1])
        if display_socket(path):
            mounts.extend(("--ro-bind", str(path), str(path)))
            authority = Path(env.pop("XAUTHORITY", "") or Path.home() / ".Xauthority")
            if authority.is_file():
                private = session / "Xauthority"
                private.write_bytes(authority.read_bytes())
                private.chmod(0o600)
                env["XAUTHORITY"] = str(private)
    if not mounts:
        env.pop("DISPLAY", None)
        env.pop("XAUTHORITY", None)
    wayland = env.pop("WAYLAND_DISPLAY", "")
    runtime = env.pop("XDG_RUNTIME_DIR", "")
    if re.fullmatch(r"wayland-[0-9]+", wayland) and runtime:
        path = Path(runtime) / wayland
        if display_socket(path):
            private = session / "wayland-runtime"
            private.mkdir(mode=0o700)
            # The real home and state path can exceed Unix socket path limits.
            destination = "/run/hermes-desktop"
            mounts.extend(("--bind", str(private), destination,
                           "--ro-bind", str(path), f"{destination}/{wayland}"))
            env.update(WAYLAND_DISPLAY=wayland, XDG_RUNTIME_DIR=destination, XDG_SESSION_TYPE="wayland")
    if not mounts:
        raise ValueError("A local X11 or Wayland socket is required for managed Desktop. Start HCM from your local graphical desktop. On WSL2, verify WSLg is running.")
    env.pop("DBUS_SESSION_BUS_ADDRESS", None)
    return mounts


def sandbox():
    command = [BWRAP, "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
               "--ro-bind", "/usr", "/usr", "--tmpfs", "/usr/local", "--proc", "/proc", "--dev", "/dev",
               "--tmpfs", "/dev/shm", "--tmpfs", "/tmp"]
    for path in ("/bin", "/sbin", "/lib", "/lib64"):
        if Path(path).is_symlink():
            command.extend(("--symlink", os.readlink(path), path))
    return command


def unpack(executable, directory):
    command = sandbox() + [
        "--ro-bind", str(executable), "/package.AppImage", "--bind", str(directory), "/work",
        "--chdir", "/work", "/package.AppImage", "--appimage-extract",
    ]
    subprocess.run(command, env={"HOME": "/tmp", "PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, check=True, timeout=120)
    bundle = directory / "squashfs-root"
    app = (bundle / "AppRun").resolve(strict=True)
    payload = bundle / "resources" / "agent-payload"
    if (bundle.resolve() != bundle or not app.is_relative_to(bundle) or not app.is_file()
            or not os.access(app, os.X_OK) or payload.resolve() != payload or not payload.is_dir()):
        raise ValueError("The verified package does not have the supported gateway-only Desktop layout.")
    return bundle


def cache_mark(state, bundle, release):
    """Keep the optional neutral HCM mark independent of Desktop presentation."""
    try:
        from PIL import Image
        path = bundle / DIST / "apple-touch-icon.png"
        if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 4194304:
            return
        with path.open("rb") as source:
            header = source.read(24)
        if len(header) != 24 or max(int.from_bytes(header[i:i + 4], "big") for i in (16, 20)) > 1024:
            return
        with Image.open(path, formats=["PNG"]) as image:
            if not 32 <= image.width == image.height <= 1024:
                return
            rgba = image.convert("RGBA")
        light = rgba.convert("L")
        # Cache only a role-neutral silhouette for HCM. Never accept SVG markup.
        mask = Image.new("L", light.size, 255)
        mask.paste(light, mask=rgba.getchannel("A"))
        bits = "".join("1" if n < 128 else "0" for n in mask.resize((32, 32)).tobytes())
        write_record(state / "desktop-mark.json", [package_name(release), bits])
    except (ImportError, OSError, ValueError, RuntimeError, SyntaxError, AttributeError, TypeError, KeyError):
        pass


def desktop_identity(archive, role):
    """Electron prefers package.json desktopName over --class on Wayland.

    Support only the layout with package.json as the sole packed file. Keep
    the JSON byte length, archive offsets and both SHA256 records consistent.
    """
    start = 8 + int.from_bytes(archive[4:8], "little")
    length = int.from_bytes(archive[12:16], "little")
    if not 16 + length <= start < len(archive):
        return None
    header, package = archive[:start], archive[start:]
    entry = json.loads(header[16:16 + length])["files"]["package.json"]
    digest = hashlib.sha256(package).hexdigest()
    if (entry["offset"] != "0" or entry["size"] != len(package)
            or entry["integrity"]["hash"] != digest or entry["integrity"]["blocks"] != [digest]
            or header.count(digest.encode()) != 2):
        return None
    original = b'"desktopName": "com.nousresearch.hermes-bundled"'
    if package.count(original) != 1:
        return None
    replacement = f'"desktopName": "{application_id(role)}"'.encode()
    updated = package.replace(original, replacement.ljust(len(original)))
    return header.replace(digest.encode(), hashlib.sha256(updated).hexdigest().encode()) + updated


def artwork_file(path):
    return path.resolve() == path and path.is_file() and path.stat().st_size <= 4194304


def role_art(bundle, role, directory):
    """Read-only overlays in the disposable client only; never edit the AppImage."""
    mounts = []
    if role not in ROLE_COLORS:
        return mounts

    def overlay(source, target):
        mounts.extend(["--ro-bind", str(source), str(Path("/client") / target.relative_to(bundle))])

    try:
        archive = bundle / "resources/app.asar"
        if artwork_file(archive) and (data := desktop_identity(archive.read_bytes(), role)):
            private = directory / "app.asar"
            private.write_bytes(data)
            overlay(private, archive)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, RecursionError):
        pass
    try:
        dist = bundle / DIST
        icon = dist / "apple-touch-icon.png"
        if artwork_file(icon) and artwork_file(role_icon(role, 256)):
            overlay(role_icon(role, 256), icon)
        assets = dist / "assets"
        small = role_icon(role, 48)
        if assets.resolve() != assets or not artwork_file(small):
            return mounts
        sheet, = assets.glob("main-*.css")
        if not artwork_file(sheet):
            return mounts
        css = sheet.read_bytes()
        if b".portal-sidebar-wordmark" not in css:
            return mounts
        image = base64.b64encode(small.read_bytes()).decode("ascii")
        # Portal has a wordmark. Classic starts with a navigation menu instead.
        rule = f'''
.portal-sidebar-wordmark::before,
[data-tour="sessions-sidebar"]:not(.portal-sidebar) > [data-sidebar="content"] > [data-sidebar="group"]:first-child::before {{
  content: ""; display: inline-block; flex: none; width: 36px; height: 36px;
  vertical-align: middle; margin-inline-end: 6px;
  background: center / contain no-repeat url("data:image/png;base64,{image}");
}}
'''
        private = directory / "sidebar.css"
        private.write_bytes(css + rule.encode())
        overlay(private, sheet)
    except (OSError, ValueError, RuntimeError):
        pass
    return mounts


def installed_mark(state):
    try:
        name, bits = json.loads(private_text(state / "desktop-mark.json", 2048))
        if installed_package(state)[0].name == name and re.fullmatch("[01]{1024}", bits):
            return bits
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def launch_confined(state, role, bundle, directory, action=None, *, environment=None, artwork=()):
    session = directory / "session"
    session.mkdir(mode=0o700)
    # Check the display before obtaining any authority or starting a runtime.
    display_state = directory / "display"
    display_state.mkdir(mode=0o700)
    display_env = dict(os.environ if environment is None else environment)
    display = display_mounts(display_env, display_state)
    connection, ticket = open_gateway(role, "open", owner_token(state), action=action)
    env = managed_desktop_environment(session, role, PORT, ticket["token"], display_env)
    if env.get("WAYLAND_DISPLAY"):
        env["XDG_SESSION_TYPE"] = "wayland"
    env["HCM_DESKTOP_RELAY_TICKET"] = ticket["ticket"]
    passwd, group = directory / "passwd", directory / "group"
    passwd.write_text(f"hermes-client:x:{os.getuid()}:{os.getgid()}:Hermes Desktop:{env['HOME']}:/bin/sh\n")
    group.write_text(f"hermes-client:x:{os.getgid()}:\n")
    code = str(Path(__file__).resolve().parent.parent)
    command = sandbox() + [
        "--ro-bind", "/etc/fonts", "/etc/fonts",
        "--ro-bind", str(passwd), "/etc/passwd", "--ro-bind", str(group), "/etc/group",
        "--ro-bind", str(SOCKET), str(SOCKET),
        "--ro-bind", code + "/hcm", "/hcm-launch/hcm",
        "--ro-bind", str(bundle), "/client", "--tmpfs", "/client/resources/agent-payload",
        "--bind", str(session), str(session), "--ro-bind", str(display_state), str(display_state),
        *artwork, *display, "--chdir", "/client",
        "/usr/bin/python3", "-I", "-c",
        "import sys; sys.path.insert(0, '/hcm-launch'); from hcm.desktop_client import relay; "
        "raise SystemExit(relay(sys.argv[1], '/client/AppRun'))", role,
    ]
    with (connection, desktop_preferences(state, role, session / role),
          subprocess.Popen(command, env=env) as child):
        connection.settimeout(None)

        def wait_for_revocation():
            try:
                connection.recv(1)
            except OSError:
                pass
            if child.poll() is None:
                child.terminate()

        watchdog = threading.Thread(target=wait_for_revocation, daemon=True)
        watchdog.start()
        try:
            return child.wait()
        finally:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            watchdog.join()


def launch(state, role, application, release=None, action=None):
    if os.geteuid() == 0 or not Path(BWRAP).is_file():
        raise PermissionError("Managed Desktop requires an ordinary Linux login and bubblewrap. Start HCM without sudo. If bubblewrap is missing, run sudo apt install bubblewrap in Ubuntu.")
    with desktop_lock(state, role) as acquired:
        if not acquired:
            print("Desktop is already open or starting for this environment.")
            return 0
        if application is None:
            application, release = installed_package(state)
        elif release is None:
            release = linux_desktop_release()
        package_name(release)
        with tempfile.TemporaryDirectory(prefix="desktop-", dir=state) as scratch:
            directory = Path(scratch)
            executable = directory / "Hermes.AppImage"
            stage_application(Path(application), executable, release)
            extracted = directory / "unpack"
            extracted.mkdir(mode=0o700)
            bundle = unpack(executable, extracted)
            register_desktop_entries()
            artwork = role_art(bundle, role, directory)
            with private_display(directory, role) as display:
                return launch_confined(state, role, bundle, directory, action, environment=display, artwork=artwork)


def entry():
    parser = argparse.ArgumentParser()
    parser.add_argument("state", type=Path)
    parser.add_argument("role", choices=("cloud", "local"))
    parser.add_argument("app", type=Path, nargs="?")
    parser.add_argument("--action-reference")
    parser.add_argument("--switch-reference")
    args = parser.parse_args()
    try:
        action = {name: value for name, value in (("actionReference", args.action_reference),
                                                  ("switchReference", args.switch_reference)) if value}
        return launch(args.state, args.role, args.app, action=action)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(entry())
