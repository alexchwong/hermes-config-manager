"""Launch a disposable native client through the actual managed Desktop edge."""
import base64
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]

# The installed server is Hermes. This small client replaces the vendor app
# for the automated check and uses the same loopback connection and token.
CLIENT = """#!/usr/bin/python3
import base64
import ctypes
import hashlib
import http.client
import json
import os
from pathlib import Path
import pwd
import socket
from urllib.parse import urlencode, urlsplit

assert pwd.getpwuid(os.getuid()).pw_name == "hermes-client"
assert [row.split(":")[0].strip() for row in Path("/proc/net/dev").read_text().splitlines()[2:]] == ["lo"]
for sentinel in (Path(HOST_MARKER), Path(TMP_MARKER)):
    assert not sentinel.exists()
    try:
        sentinel.write_text("session only")
    except OSError:
        pass
for path in ("/run/docker.sock", "/run/hermes-config-manager/files.sock", "/mnt/c", "/mnt/wslg"):
    assert not Path(path).exists(), path
if USE_WSLG:
    assert "DISPLAY" not in os.environ
    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
    assert runtime.stat().st_mode & 0o777 == 0o700
    assert list(runtime.iterdir()) == [runtime / os.environ["WAYLAND_DISPLAY"]]
    wayland = ctypes.CDLL("libwayland-client.so.0")
    wayland.wl_display_connect.restype = ctypes.c_void_p
    wayland.wl_display_roundtrip.argtypes = [ctypes.c_void_p]
    wayland.wl_display_disconnect.argtypes = [ctypes.c_void_p]
    display = wayland.wl_display_connect(None)
    assert display, "The client could not connect to WSLg Wayland."
    assert wayland.wl_display_roundtrip(display) >= 0
    wayland.wl_display_disconnect(display)
    print("PASS sandboxed Desktop connected to the WSLg Wayland compositor", flush=True)
else:
    assert "WAYLAND_DISPLAY" not in os.environ and "XDG_RUNTIME_DIR" not in os.environ
    x11 = ctypes.CDLL("libX11.so.6")
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    display = x11.XOpenDisplay(None)
    assert display, "The client could not connect to Xvfb."
    x11.XCloseDisplay(display)
    print("PASS sandboxed Desktop connected to X11 with an inaccessible inherited Wayland path", flush=True)
endpoint = urlsplit(os.environ["HERMES_DESKTOP_REMOTE_URL"])
assert endpoint.hostname == "127.0.0.1"
token = os.environ["HERMES_DESKTOP_REMOTE_TOKEN"]
connection = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=10)
connection.request("GET", "/api/profiles")
with connection.getresponse() as response:
    assert response.status == 401
connection.close()
connection.request("GET", "/api/profiles", headers={"Authorization":"Bearer " + token})
with connection.getresponse() as response:
    assert response.status == 200
    assert any(row["name"] == "default" for row in json.load(response)["profiles"])
connection.close()
with socket.create_connection((endpoint.hostname, endpoint.port), timeout=10) as connection:
    websocket_key = base64.b64encode(os.urandom(16)).decode("ascii")
    path = "/api/ws?" + urlencode({"token": token})
    connection.sendall((
        "GET " + path + " HTTP/1.1\\r\\nHost: " + endpoint.netloc +
        "\\r\\nConnection: Upgrade\\r\\nUpgrade: websocket\\r\\nSec-WebSocket-Version: 13\\r\\n" +
        "Sec-WebSocket-Key: " + websocket_key + "\\r\\n\\r\\n"
    ).encode("ascii"))
    with connection.makefile("rb") as response:
        assert b" 101 " in response.readline(), "The authorized WebSocket was refused."
        accept = base64.b64encode(hashlib.sha1((websocket_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
        headers = []
        for _ in range(32):
            value = response.readline()
            if value == b"\\r\\n":
                break
            headers.append(value)
        assert any(accept in header for header in headers)
print("PASS sandboxed Desktop client reached the authenticated contained Hermes HTTP and WebSocket gateway", flush=True)
"""


PROVIDERS = """
import secrets

def api(method, path, body=None):
    connection = http.client.HTTPConnection(endpoint.hostname, endpoint.port, timeout=40)
    try:
        headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
        connection.request(method, path, json.dumps(body) if body else None, headers)
        with connection.getresponse() as response:
            assert response.status == 200, (method, path, response.status)
            return json.load(response)
    finally:
        connection.close()

base = "/api/providers/custom-endpoints"
names = []
def check(selected):
    data = api("GET", base)
    assert data["current"]["provider"] == selected
    assert data["current"]["model"] == selected + "-model"
    assert data["current"]["base_url"] == "https://" + selected + ".invalid/v1"
    assert set(names) <= {row["id"] for row in data["endpoints"]}
    assert {row["id"] for row in data["endpoints"] if row["is_current"]} == {selected}

first = "hcmalpha"
for name in (first, "hcmbeta", "hcmgamma"):
    model = name + "-model"
    data = dict(id=name, name=name, model=model, models=[model], api_key=secrets.token_urlsafe(32),
                base_url="https://" + name + ".invalid/v1", api_mode="chat_completions",
                discover_models=False, make_default=name == first)
    assert api("POST", base, data)["ok"]
    names.append(name)
    check(first)
    if name != first:
        for selected in (name, first):
            assert api("POST", base + "/" + selected + "/activate")["ok"]
            check(selected)
print("PASS managed Desktop relay preserved A, added B and C, selected each and returned to A", flush=True)
"""


def exercise(owner, state, role="local", *, received=None):
    with (tempfile.TemporaryDirectory(prefix="hcm-desktop-qualification-", dir=owner.pw_dir) as directory,
          tempfile.NamedTemporaryFile(dir="/tmp") as outside):
        outside.write(b"host temp sentinel")
        outside.flush()
        os.fchown(outside.fileno(), owner.pw_uid, owner.pw_gid)
        root = Path(directory)
        os.chown(root, owner.pw_uid, owner.pw_gid)
        marker = root / "host-only-marker"
        marker.write_text("Outside the Desktop session.")
        os.chown(marker, owner.pw_uid, owner.pw_gid)
        wslg = os.environ.get("HCM_TEST_DESKTOP_WSLG") == "1"
        if wslg:
            runtime = Path("/mnt/wslg/runtime-dir")
            assert (runtime / "wayland-0").is_socket(), "WSLg did not publish its Wayland socket."
            display = ["XDG_RUNTIME_DIR=" + str(runtime)]
        else:
            # Reproduce an inherited Wayland path owned by the root test caller.
            runtime = root / "root-only-runtime"
            runtime.mkdir(mode=0o700)
            display = ["XDG_RUNTIME_DIR=" + str(runtime), "xvfb-run", "-a"]
        bundle = root / "frontend"
        (bundle / "resources/agent-payload").mkdir(parents=True)
        for path in (bundle, bundle / "resources", bundle / "resources/agent-payload"):
            os.chown(path, owner.pw_uid, owner.pw_gid)
            path.chmod(0o700)
        fixture = bundle / "AppRun"
        script = CLIENT + (PROVIDERS if role == "cloud" else "")
        fixture.write_text(script.replace("HOST_MARKER", repr(str(marker))).replace("TMP_MARKER", repr(outside.name)).replace("USE_WSLG", repr(wslg)))
        fixture.chmod(0o755)
        launcher = Path(os.environ.get("HCM_TEST_DESKTOP_LAUNCHER", str(ROOT / "hermes-config-manager")))
        args = ["runuser", "-u", owner.pw_name, "--", "env", "-u", "DISPLAY", "-u", "XAUTHORITY",
                "WAYLAND_DISPLAY=wayland-0", *display, "/usr/bin/python3", "-c",
                "import sys; from pathlib import Path; from hcm.desktop_client import launch_confined; "
                "raise SystemExit(launch_confined(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4])))",
                str(state), role, str(bundle), str(root)]
        subprocess.run(args, check=True, timeout=130, cwd=launcher.parent)
        assert marker.read_text() == "Outside the Desktop session."
        assert Path(outside.name).read_bytes() == b"host temp sentinel"
        if role != "cloud" and os.environ.get("HCM_TEST_OFFICIAL_DESKTOP"):
            exercise_official(owner, state, root, launcher, role, received)


def exercise_official(owner, state, root, launcher, role, received):
    # These bytes and metadata were independently verified against the official
    # feed on the runner. Exercise the actual packaged launch CLI and its second
    # verification. The deterministic control above remains useful on WSLg.
    package = Path(os.environ["HCM_TEST_OFFICIAL_DESKTOP"])
    local_copy = root / "official.AppImage"
    release = root / "verified-release.json"
    shutil.copyfile(package, local_copy)
    shutil.copyfile(os.environ["HCM_TEST_OFFICIAL_METADATA"], release)
    for path in (local_copy, release):
        path.chmod(0o400)
        os.chown(path, owner.pw_uid, owner.pw_gid)
    install = '''
import http.client, json, sys
from pathlib import Path
from hcm.desktop_client import install_package

# Observe the installer's own live checks in this disposable subprocess.
# Never print the URL, request headers, response body or arbitrary server text.
class MetadataResponse(http.client.HTTPResponse):
    def begin(self):
        super().begin()
        print("Desktop metadata HTTP", self.status, flush=True)

    def read(self, amt=None):
        data = super().read(amt)
        print("Desktop metadata bytes read", len(data), flush=True)
        return data

def metadata_host(event, args):
    if event == "http.client.connect":
        print("Desktop metadata host", args[1], flush=True)

sys.addaudithook(metadata_host)
http.client.HTTPSConnection.response_class = MetadataResponse
state, package, release = map(Path, sys.argv[1:])
record = release.with_name('installation-result.json')
install_package(state, {'source': str(package), 'release': json.loads(release.read_text())}, record)
outcome = json.loads(record.read_text())
assert outcome['status'] == 'verified', outcome.get('message')
'''
    subprocess.run(["runuser", "-u", owner.pw_name, "--", "/usr/bin/python3", "-c", install,
                    str(state), str(local_copy), str(release)], cwd=launcher.parent, check=True, timeout=160)
    print("PASS ordinary owner installed the matching official package through the production installer", flush=True)
    launch_official(owner, state, root, launcher, role, received=received)


def exercise_official_cloud(owner, state, launcher):
    with tempfile.TemporaryDirectory(prefix="hcm-cloud-desktop-", dir=owner.pw_dir) as directory:
        root = Path(directory)
        os.chown(root, owner.pw_uid, owner.pw_gid)
        launch_official(owner, state, root, launcher, "cloud")


def launch_official(owner, state, root, launcher, role, *, received=None):
    display = (["-u", "DISPLAY", "-u", "XAUTHORITY", "WAYLAND_DISPLAY=wayland-0",
                "XDG_RUNTIME_DIR=/mnt/wslg/runtime-dir"] if os.environ.get("HCM_TEST_DESKTOP_WSLG") == "1"
               else ["-u", "WAYLAND_DISPLAY", "-u", "XDG_RUNTIME_DIR"])
    capture_path = os.environ.get("HCM_TEST_DESKTOP_SCREENSHOT")
    session_display = root / "test-display"
    command_prefix = [] if os.environ.get("HCM_TEST_DESKTOP_WSLG") == "1" else [
        "xvfb-run", "-a", "sh", "-ec", 'printf "%s\\n%s\\n" "$DISPLAY" "$XAUTHORITY" >"$1"; shift; exec "$@"',
        "sh", str(session_display),
    ]
    args = ["runuser", "-u", owner.pw_name, "--", "env", *display,
            f"XDG_STATE_HOME={state.parent}", *command_prefix, str(launcher), "--desktop", role]
    command = """
import sys
from pathlib import Path
from hcm.desktop_client import open_gateway
from hcm.managed_files import owner_token
connection, result = open_gateway(sys.argv[2], "status", owner_token(Path(sys.argv[1])))
connection.close()
print(result["status"])
"""
    probe = ["runuser", "-u", owner.pw_name, "--", "/usr/bin/python3", "-c", command, str(state), role]
    existing = set(state.glob("desktop-*/nested-authority"))
    with (root / "official-launch.log").open("w+", errors="replace") as log:
        process = subprocess.Popen(args, cwd=launcher.parent, start_new_session=True, stdout=log, stderr=log)
        try:
            result = None
            deadline = time.monotonic() + 160
            while time.monotonic() < deadline and process.poll() is None:
                result = subprocess.run(probe, cwd=launcher.parent, capture_output=True, timeout=20)
                if result.returncode == 0 and result.stdout.strip() == b"connected":
                    print(f"PASS installed HCM launched the verified official Desktop through the managed {role} gateway", flush=True)
                    if capture_path and session_display.is_file():
                        # A terminated earlier launcher can leave its display file behind.
                        authority, = set(state.glob("desktop-*/nested-authority")) - existing
                        screenshot = Path(capture_path)
                        if role == "cloud":
                            exercise_chat(authority, None, screenshot.with_name("hcm-official-cloud.png"))
                        elif received is not None:
                            exercise_chat(authority, str(received) + "-desktop", screenshot)
                    return
                time.sleep(1)
            raise AssertionError("The official HCM Desktop launch did not establish a verified gateway session.")
        except Exception:
            # Retain a bounded, redacted launch record in the job log before cleanup.
            print(f"Desktop {role}: exit={process.poll()}, status probe={result.returncode if result is not None else 'not run'}",
                  flush=True)
            log.flush()
            markers = ("bwrap:", "The private X11", "Use a Wayland", "A local X11",
                       "Permission denied", "Connection refused", "timed out", "already open",
                       "gateway", "service", "Wayland", "Traceback", "ERROR:", "FATAL:")
            log.seek(max(0, os.fstat(log.fileno()).st_size - 8192))
            for entry in log.read(8192).splitlines()[-24:]:
                print("Desktop log:", " ".join(tag for tag in markers if tag in entry) or "[redacted]", flush=True)
            raise
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=20)


def exercise_chat(authority, received, screenshot):
    # The disposable test owns this display and holds the exact Xauthority
    # location. Drive the renderer from inside Xephyr instead of its host frame.
    display = subprocess.run(["xauth", "-f", str(authority), "list"], check=True, capture_output=True,
                             text=True, timeout=10).stdout.split()[0].rsplit(":", 1)[1]
    assert display.isdecimal()
    environment = {**os.environ, "DISPLAY": ":" + display, "XAUTHORITY": str(authority)}

    def xdo(*args, timeout=10):
        return subprocess.run(["xdotool", *args], env=environment, check=True, capture_output=True, text=True, timeout=timeout).stdout

    def capture():
        subprocess.run(["import", "-window", "root", str(screenshot)], env=environment, check=True, timeout=15)
        screenshot.chmod(0o644)

    def viewed_text():
        capture()
        viewed = subprocess.run(["tesseract", str(screenshot), "stdout"], capture_output=True, text=True, timeout=15)
        return " ".join(viewed.stdout.lower().split())

    passed = False
    try:
        window = xdo("search", "--sync", "--onlyvisible", "--name", "[Hh]ermes", timeout=30).splitlines()[-1]
        xdo("windowfocus", "--sync", window)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if " connected " in " " + viewed_text() + " ":
                break
            time.sleep(1)
        # Chats is the first navigation item in the disposable 1152x768 display.
        # Clicking it closes the official first-use welcome after it has rendered.
        xdo("mousemove", "--window", window, "65", "118", "click", "1")
        xdo("key", "--clearmodifiers", "Escape")
        time.sleep(1)
        xdo("key", "--clearmodifiers", "ctrl+n")
        time.sleep(2)
        if received is None:
            # Providerless Cloud must open, but must never receive a test prompt.
            passed = True
            return
        xdo("type", "--clearmodifiers", "Official Desktop synthetic marker")
        xdo("key", "--clearmodifiers", "Return")
        deadline = time.monotonic() + 50
        while time.monotonic() < deadline:
            if Path(received).is_file():
                if "cedar answer ready" in viewed_text():
                    print("PASS official Desktop displayed the protected Local model response", flush=True)
                    passed = True
                    return
            time.sleep(2)
        raise AssertionError("The official Desktop chat did not display the approved model response.")
    finally:
        content = viewed_text()
        clues = [label for label in ("welcome to hermes", "new chat", "new session", "official desktop synthetic marker", "cedar answer ready",
                                     "connected", "disconnected", "no provider", "select a model", "ask anything", "message hermes")
                 if label in content]
        print("Desktop screenshot landmarks:", ", ".join(clues) or "none", flush=True)
        if not passed:
            # This display contains only the disposable profile and synthetic prompt.
            preview = subprocess.run(["convert", str(screenshot), "-resize", "760x560>", "-quality", "52", "jpeg:-"],
                                     check=True, capture_output=True, timeout=15).stdout
            if len(preview) < 30_000:
                print("DESKTOP_TEST_PREVIEW " + base64.b64encode(preview).decode("ascii"), flush=True)
