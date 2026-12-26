"""Owner-only transport to the selected contained Hermes gateway."""
from collections import Counter
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
import hmac
import json
import os
from pathlib import Path
import secrets
import socket
from socketserver import BaseRequestHandler, ThreadingMixIn, UnixStreamServer
import struct
import threading
import time

from hcm.managed_files import peer
from hcm.managed_runtime import GATEWAY_PORT, inspect, run_engine

SOCKET = Path("/run/hermes-config-manager/desktop.sock")
PORT = GATEWAY_PORT
INSIDE = "/tmp/hcm-desktop.sock"
LOCAL_TEST_TIMEOUT = 180
# Fixed text only. The service sends a code, so no model output or engine detail leaves it.
LOCAL_TEST_FAILURES = {
    "timeout": f"The model did not finish within {LOCAL_TEST_TIMEOUT} seconds. Load a smaller or faster model, or reduce its context, then test again.",
    "agent": "The Local default agent stopped with an error. Check its model settings in Inference and the environment in Checks, then test again.",
    "empty": "The Local default agent finished without a reply. Try a different model or adjust its settings in Inference, then test again.",
    "model": "No completed model reply passed through the approved connection. Check the loaded model in Inference and reconnect it in Agents, then test again.",
}


class LocalTestFailed(PermissionError):
    def __init__(self, code):
        super().__init__(LOCAL_TEST_FAILURES[code])
        self.code = code


# The protected service starts this inside the exact reviewed container.
RELAY = '''
import socket
import sys
from socketserver import BaseRequestHandler, ThreadingUnixStreamServer
from threading import Thread

def copy(source, destination):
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

class Handler(BaseRequestHandler):
    def handle(self):
        with socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=5) as remote:
            remote.settimeout(600)
            self.request.settimeout(600)
            outbound = Thread(target=copy, args=(self.request, remote), daemon=True)
            outbound.start()
            copy(remote, self.request)
            outbound.join(1)

with ThreadingUnixStreamServer(sys.argv[2], Handler) as server:
    server.daemon_threads = True
    server.serve_forever()
'''


def transfer(source, destination):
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


def line(stream):
    with stream.makefile("rb", buffering=0) as source:
        data = source.readline(512)
    if not data.endswith(b"\n"):
        raise ValueError("Invalid Desktop transport request. Close Desktop, verify the gateway in Agents and authorize a new launch from HCM.")
    record = json.loads(data)
    if not isinstance(record, dict):
        raise ValueError("Invalid Desktop transport record. Close Desktop, verify the gateway in Agents and authorize a new launch from HCM.")
    return record


def reply(stream, record):
    stream.sendall(json.dumps(record, separators=(",", ":")).encode("ascii") + b"\n")


def token_matches(candidate, secret):
    return (isinstance(candidate, str) and len(candidate) == len(secret)
            and candidate.isascii() and hmac.compare_digest(candidate, secret))


class Gateway:
    def __init__(self, approval, token):
        self.approval = approval
        self.token = token
        self.ticket = None
        self.lease = None
        self.sessions = Counter()
        self.lock = threading.Lock()
        self.ready = False
        self.started = False

    @contextmanager
    def connection(self):
        identity, pid, started = self.approval
        found = inspect("container", identity)
        state = found["State"]
        if (found["Id"] != identity or not state["Running"] or state.get("Paused")
                or (state["Pid"], state["StartedAt"]) != (pid, started)):
            raise PermissionError("The approved Desktop runtime changed. Close Desktop, verify the gateway in Agents and authorize a new launch from HCM.")
        process = Path(f"/proc/{pid}")
        with (process / "ns/pid").open("rb") as namespace, socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(10)
            connection.connect(str(process / "root") + INSIDE)
            remote_pid, remote_uid, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if remote_uid != 10000 or Path(f"/proc/{remote_pid}/ns/pid").stat().st_ino != os.fstat(namespace.fileno()).st_ino:
                raise PermissionError("The contained Desktop relay changed. Close Desktop, verify the gateway in Agents and authorize a new launch from HCM.")
            connection.settimeout(600)
            yield connection

    def start(self):
        if self.ready:
            return
        identity = self.approval[0]
        python = "/opt/hermes/.venv/bin/python"
        if not self.started:
            run_engine("exec", "--detach", identity, python, "-I", "-c", RELAY, str(PORT), INSIDE)
            self.started = True
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                if self.status(None) == 401 and self.status(self.token) == 200:
                    self.ready = True
                    return
            except (OSError, HTTPException):
                pass
            time.sleep(0.25)
        raise OSError("The contained gateway did not verify Desktop authentication. Close Desktop, verify the gateway in Agents and authorize a new launch from HCM.")

    def end_lease(self):
        if self.lease is not None:
            try:
                self.lease.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.lease = None

    def authorize(self, client):
        with self.lock:
            if not self.ready:
                raise PermissionError("The gateway ended before Desktop could connect.")
            self.end_lease()
            self.ticket = secrets.token_urlsafe(32)
            self.lease = client
            return {"token": self.token, "ticket": self.ticket}

    def close(self):
        with self.lock:
            self.ready = False
            self.ticket = None
            self.end_lease()

    def client_status(self):
        with self.lock:
            return "connected" if self.sessions[self.ticket] else "waiting"

    def relay(self, remote, client, ticket):
        # Forward the actual gateway response and count only admitted WebSocket
        # sessions. Credentials, request paths and message bodies are never logged.
        first = b""
        while b"\n" not in first and len(first) < 4096:
            chunk = remote.recv(4096 - len(first))
            if not chunk:
                return
            first += chunk
        upgraded = first.startswith((b"HTTP/1.1 101 ", b"HTTP/1.0 101 "))
        if upgraded:
            with self.lock:
                self.sessions[ticket] += 1
        try:
            client.sendall(first)
            transfer(remote, client)
        finally:
            if upgraded:
                with self.lock:
                    self.sessions[ticket] -= 1
                    if not self.sessions[ticket]:
                        del self.sessions[ticket]

    def status(self, token):
        with self.connection() as connection:
            client = HTTPConnection("127.0.0.1", PORT, timeout=5)
            connection.settimeout(4)
            client.sock = connection
            headers = {"Authorization": "Bearer " + token} if token else {}
            try:
                client.request("GET", "/api/profiles", headers=headers)
                with client.getresponse() as response:
                    return response.status
            finally:
                client.close()


class Broker(ThreadingMixIn, UnixStreamServer):
    daemon_threads = True

    def __init__(self, path, owner, key, gateway, stop, test_local, *, restart, status, check_cloud=None, gated=None):
        self.path, self.owner, self.key, self.gateway = path, owner, key, gateway
        self.stop = stop
        self.test_local = test_local
        self.check_cloud = check_cloud
        self.restart = restart
        self.status = status
        self.gated = gated or (lambda: False)
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(str(path), Handler)
        path.chmod(0o666)

    def verify_request(self, request, _address):
        return peer(request) == self.owner

    def process_request(self, request, address):
        if not self.slots.acquire(False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def server_close(self):
        super().server_close()
        self.path.unlink(missing_ok=True)


LOCAL_PROTOCOL = 2
LOCAL_OPERATIONS = {"open", "connect", "restart", "test-local"}


class Handler(BaseRequestHandler):
    def handle(self):
        self.request.settimeout(5)
        try:
            request = line(self.request)
            role = request.get("role")
            keys = {"role", "operation", "key"}
            allowed = (keys | {"actionReference", "switchReference"}
                       if request.get("operation") in {"open", "stop", "restart", "test-local", "check-cloud"} else keys)
            # Earlier brokers reject this field, so a newer client cannot
            # accidentally activate the old per-process model policy.
            if role == "local" and request.get("operation") in LOCAL_OPERATIONS:
                if request.pop("localProtocol", None) != LOCAL_PROTOCOL:
                    raise ValueError("Use the current HCM package and review the service update.")
            if role not in ("cloud", "local") or not keys <= request.keys() <= allowed:
                raise ValueError("Choose one Desktop environment.")
            if request["operation"] in {"open", "connect", "restart", "test-local"} and self.server.gated():
                reply(self.request, {"error": "A service update is still being verified. Wait for it to finish, or check the recovery records in Agents."})
                return
            if request["operation"] == "open" and token_matches(request["key"], self.server.key):
                gateway = self.server.gateway(role, start=True, reference=request.get("actionReference"),
                                              switch=request.get("switchReference"))
                reply(self.request, gateway.authorize(self.request))
                self.request.settimeout(None)
                self.request.recv(1)
                return
            if request["operation"] == "stop" and token_matches(request["key"], self.server.key):
                self.server.stop(role, request.get("actionReference"))
                reply(self.request, {"status": "stopped"})
                return
            if request["operation"] == "restart" and token_matches(request["key"], self.server.key):
                self.server.restart(role, request.get("actionReference"))
                reply(self.request, {"status": "verified"})
                return
            if request["operation"] == "check-cloud" and role == "cloud" and token_matches(request["key"], self.server.key):
                status = self.server.check_cloud(request.get("actionReference"))
                if status not in {"unknown", "reachable", "unreachable"}:
                    raise ValueError("Unexpected connectivity result.")
                reply(self.request, {"status": status})
                return
            if request["operation"] == "test-local" and role == "local" and token_matches(request["key"], self.server.key):
                try:
                    self.server.test_local(request.get("actionReference"))
                except LocalTestFailed as error:
                    reply(self.request, {"error": str(error), "failure": error.code})
                    return
                reply(self.request, {"status": "verified"})
                return
            if request["operation"] == "status" and token_matches(request["key"], self.server.key):
                reply(self.request, {"status": self.server.status(role)})
                return
            if request["operation"] != "connect":
                raise PermissionError("Desktop authorisation is required. Start Desktop from HCM and approve the new connection.")
            gateway = self.server.gateway(role, start=False)
            if gateway.ticket is None or not token_matches(request["key"], gateway.ticket):
                raise PermissionError("The Desktop launch expired. Start Desktop from HCM and approve the new connection.")
            with gateway.connection() as remote:
                reply(self.request, {"connected": True})
                self.request.settimeout(600)
                sending = threading.Thread(target=transfer, args=(self.request, remote), daemon=True)
                sending.start()
                gateway.relay(remote, self.request, request["key"])
                sending.join(1)
        except (OSError, ValueError, RuntimeError, KeyError):
            try:
                reply(self.request, {"error": "The selected contained Desktop gateway is unavailable. Verify the selected environment and gateway in Agents before relaunching Desktop."})
            except OSError:
                pass
