"""Launch a disposable native client through the actual managed Desktop edge."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]

# The installed server is Hermes. This small client replaces the vendor app
# for the automated check and uses the same loopback connection and token.
CLIENT = """#!/usr/bin/python3
import base64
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
for path in ("/run/docker.sock", "/run/hermes-config-manager/files.sock", "/mnt/c", HOST_MARKER):
    assert not Path(path).exists(), path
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


def exercise(owner, state, role="local"):
    with tempfile.TemporaryDirectory(prefix="hcm-desktop-qualification-", dir=owner.pw_dir) as directory:
        root = Path(directory)
        os.chown(root, owner.pw_uid, owner.pw_gid)
        marker = root / "host-only-marker"
        marker.write_text("Outside the Desktop session.")
        fixture = root / "Hermes-Light.AppImage"
        fixture.write_text(CLIENT.replace("HOST_MARKER", repr(str(marker))))
        fixture.chmod(0o755)
        digest = hashlib.sha256(fixture.read_bytes()).hexdigest()
        launcher = Path(os.environ.get("HCM_TEST_DESKTOP_LAUNCHER", str(ROOT / "hermes-config-manager")))
        args = ["runuser", "-u", owner.pw_name, "--", "env", f"XDG_STATE_HOME={state.parent}",
                "xvfb-run", "-a", str(launcher), "--desktop", role,
                "--desktop-app", str(fixture), "--desktop-sha256", digest]
        subprocess.run(args, check=True, timeout=90, cwd=launcher.parent)
