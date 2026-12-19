"""Launch the native Linux client with only its selected gateway reachable."""
import argparse
import hashlib
import hmac
import os
from pathlib import Path
import re
import shutil
import socket
from socketserver import BaseRequestHandler, ThreadingTCPServer
import stat
import subprocess
import sys
import tempfile
import threading

from hcm.managed_desktop import SOCKET, line, reply, transfer
from hcm.managed_files import owner_token, peer
from hcm.services import managed_desktop_environment

PORT = 19119
BWRAP = "/usr/bin/bwrap"


def open_gateway(role, operation, key, *, confined=False):
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.settimeout(30)
        connection.connect(str(SOCKET))
        # The host verifies root before mounting the service's socket. Inside
        # the single-user sandbox, the kernel reports unmapped root as overflowuid.
        overflow = int(Path("/proc/sys/kernel/overflowuid").read_text()) if confined else 0
        if peer(connection) not in (0, overflow):
            raise PermissionError("The managed Desktop service is outside the protected installation. Close Desktop and verify the protected service in Agents before reconnecting.")
        reply(connection, {"role": role, "operation": operation, "key": key})
        result = line(connection)
        if "error" in result:
            raise PermissionError("The selected contained Desktop gateway is unavailable. Verify the selected environment and gateway in Agents before relaunching Desktop.")
        return connection, result
    except BaseException:
        connection.close()
        raise


def relay(role, application):
    # The sandbox receives the session credential, never the service owner key.
    key = os.environ["HERMES_DESKTOP_REMOTE_TOKEN"]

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
            return subprocess.run([application, "--appimage-extract-and-run", "--no-sandbox"],
                                  check=False, stdin=subprocess.DEVNULL).returncode
        finally:
            server.shutdown()
            worker.join()


def stage_application(source, destination, digest):
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise ValueError("Supply the reviewed SHA-256 of the Hermes Light AppImage.")
    if not source.is_absolute() or source.resolve(strict=True) != source:
        raise ValueError("Choose a canonical Hermes Light AppImage path.")
    with source.open("rb") as package:
        info = os.fstat(package.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 1024**3 or not info.st_size:
            raise ValueError("The reviewed Desktop package is invalid. Choose a trusted Hermes Light AppImage and verify its SHA-256 again.")
        with destination.open("xb") as staged:
            shutil.copyfileobj(package, staged)
    with destination.open("rb") as staged:
        actual = hashlib.file_digest(staged, "sha256").hexdigest()
    if not hmac.compare_digest(actual, digest.lower()):
        raise ValueError("The reviewed Desktop package changed. Choose a trusted Hermes Light AppImage and verify its SHA-256 again.")
    destination.chmod(0o500)


def display_socket(path):
    try:
        return path.is_absolute() and path.is_socket()
    except PermissionError:
        # A session inherited across a user switch can point to another login.
        return False


def display_mounts(env, session):
    mounts = []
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


def launch(state, role, application, digest):
    if os.geteuid() == 0 or not Path(BWRAP).is_file():
        raise PermissionError("Managed Desktop requires an ordinary Linux login and bubblewrap. Start HCM without sudo. If bubblewrap is missing, run sudo apt install bubblewrap in Ubuntu.")
    with tempfile.TemporaryDirectory(prefix="desktop-", dir=state) as scratch:
        directory = Path(scratch)
        executable = directory / "Hermes-Light.AppImage"
        stage_application(Path(application), executable, digest)
        session = directory / "session"
        session.mkdir(mode=0o700)
        connection, ticket = open_gateway(role, "open", owner_token(state))
        connection.close()
        env = managed_desktop_environment(session, role, PORT, ticket["token"], os.environ)
        display = display_mounts(env, session)
        passwd, group = directory / "passwd", directory / "group"
        passwd.write_text(f"hermes-client:x:{os.getuid()}:{os.getgid()}:Hermes Desktop:{env['HOME']}:/bin/sh\n")
        group.write_text(f"hermes-client:x:{os.getgid()}:\n")
        code = str(Path(__file__).resolve().parent.parent)
        command = [BWRAP, "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
                   "--ro-bind", "/usr", "/usr", "--tmpfs", "/usr/local", "--proc", "/proc", "--dev", "/dev",
                   "--tmpfs", "/dev/shm", "--tmpfs", "/tmp", "--ro-bind", "/etc/fonts", "/etc/fonts"]
        for path in ("/bin", "/sbin", "/lib", "/lib64"):
            if Path(path).is_symlink():
                command.extend(("--symlink", os.readlink(path), path))
        command.extend(["--ro-bind", str(passwd), "/etc/passwd", "--ro-bind", str(group), "/etc/group",
                        "--ro-bind", str(SOCKET), str(SOCKET),
                        "--ro-bind", code + "/hcm", "/client/hcm",
                        "--ro-bind", str(executable), "/client/Hermes-Light.AppImage",
                        "--bind", str(session), str(session), *display, "--chdir", "/client",
                        "/usr/bin/python3", "-I", "-c",
                        "import sys; sys.path.insert(0, '/client'); from hcm.desktop_client import relay; "
                        "raise SystemExit(relay(sys.argv[1], '/client/Hermes-Light.AppImage'))", role])
        return subprocess.run(command, env=env, check=False).returncode


def entry():
    parser = argparse.ArgumentParser()
    parser.add_argument("state", type=Path)
    parser.add_argument("role", choices=("cloud", "local"))
    parser.add_argument("app", type=Path)
    parser.add_argument("digest")
    args = parser.parse_args()
    try:
        return launch(args.state, args.role, args.app, args.digest)
    except (OSError, ValueError, KeyError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(entry())
