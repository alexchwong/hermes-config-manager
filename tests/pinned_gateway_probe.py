"""Exercise the pinned gateway process in an offline runner container."""

import base64
import http.client
import json
import os
import secrets
import socket
from socketserver import BaseRequestHandler, ThreadingTCPServer
import sys
from threading import Thread
import time
from urllib.parse import urlencode


def request(token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    connection = http.client.HTTPConnection("127.0.0.1", 19120, timeout=3)
    try:
        connection.request("GET", "/api/profiles", headers=headers)
        with connection.getresponse() as response:
            return response.status, response.read(1 << 20)
    finally:
        connection.close()


def upgrade(token=None):
    target = "/api/ws" + ("?" + urlencode({"token": token}) if token else "")
    key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
    with socket.create_connection(("127.0.0.1", 19120), timeout=8) as connection:
        headers = (
            f"GET {target} HTTP/1.1\r\nHost: 127.0.0.1:19120\r\n"
            "Connection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\n"
            f"Sec-WebSocket-Key: {key}\r\n\r\n"
        )
        connection.sendall(headers.encode("ascii"))
        with connection.makefile("rb") as response:
            return int(response.readline(4096).split()[1])


def main():
    assert os.geteuid() == 10000, "Run only as the contained fixture user."
    assert set(os.listdir("/sys/class/net")) == {"lo"}, "The fixture must be disconnected."
    deadline = time.monotonic() + 85
    while True:
        try:
            denied, _ = request()
            if denied != 503:
                break
        except (OSError, http.client.HTTPException):
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError("The pinned gateway HTTP listener did not become ready.") from None
        time.sleep(0.5)
    assert denied == 401, f"Unauthenticated profiles request returned {denied}."
    token = os.environ["HERMES_DASHBOARD_SESSION_TOKEN"]
    allowed, result = request(token)
    assert allowed == 200, f"Authenticated profiles request returned {allowed}."
    assert any(row.get("name") == "default" for row in json.loads(result)["profiles"])
    print("PASS pinned Hermes gateway's own listener serves authenticated profiles in the offline container.")
    assert upgrade() == 403, "The unauthenticated WebSocket was not refused."
    authorized = upgrade(token)
    assert authorized == 101, f"The token-mode WebSocket upgrade returned {authorized}."
    print("PASS pinned gateway accepted the authorised WebSocket upgrade.")


def observe_desktop():
    """Forward the client's own authenticated request and report its upgrade outcome."""
    class Relay(BaseRequestHandler):
        def handle(self):
            with socket.create_connection(("127.0.0.1", 19120), timeout=5) as gateway:
                self.request.settimeout(100)
                gateway.settimeout(100)
                with self.request.makefile("rb", buffering=0) as client:
                    line = client.readline(8192)
                if not line:
                    return
                websocket = line.startswith((b"GET /api/ws?", b"GET /api/ws "))
                gateway.sendall(line)
                sender = Thread(target=forward, args=(self.request, gateway), daemon=True)
                sender.start()
                with gateway.makefile("rb", buffering=0) as upstream:
                    status = upstream.readline(8192)
                if websocket and b" 101 " in status:
                    print("PASS packaged Desktop opened its authenticated session on the pinned gateway.", flush=True)
                self.request.sendall(status)
                forward(gateway, self.request)
                sender.join(timeout=1)

    with ThreadingTCPServer(("127.0.0.1", 19121), Relay) as server:
        server.daemon_threads = True
        print("Desktop observer listening", flush=True)
        server.serve_forever()


def forward(source, destination):
    try:
        while data := source.recv(65536):
            destination.sendall(data)
    except OSError:
        pass
    finally:
        try:
            destination.shutdown(socket.SHUT_WR)
        except OSError:
            pass


if __name__ == "__main__":
    if sys.argv[1:] == ["--observe-desktop"]:
        observe_desktop()
    else:
        main()
