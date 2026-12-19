"""Owner-only transport to the selected contained Hermes dashboard."""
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
from hcm.managed_runtime import inspect, run_engine

SOCKET = Path("/run/hermes-config-manager/desktop.sock")
PORT = 9120
INSIDE = "/tmp/hcm-desktop.sock"

# The protected service starts this inside the exact reviewed container.
RELAY = '''
from pathlib import Path
import socket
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
        with socket.create_connection(("127.0.0.1", 9120), timeout=5) as remote:
            remote.settimeout(600)
            self.request.settimeout(600)
            outbound = Thread(target=copy, args=(self.request, remote), daemon=True)
            outbound.start()
            copy(remote, self.request)
            outbound.join(1)

path = Path("/tmp/hcm-desktop.sock")
with ThreadingUnixStreamServer(str(path), Handler) as server:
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


class Dashboard:
    def __init__(self, approval):
        self.approval = approval
        self.token = secrets.token_urlsafe(32)
        self.ready = False
        self.started = False

    @contextmanager
    def connection(self):
        identity, pid, started = self.approval
        found = inspect("container", identity)
        state = found["State"]
        if (found["Id"] != identity or not state["Running"]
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
            # Keep the token off Docker's command line and out of writable
            # profile configuration; the ephemeral file stays in the container temporary filesystem.
            write = ("import os,sys; os.umask(0o077); "
                     "open('/tmp/hcm-desktop.key','x').write(sys.stdin.readline().strip())")
            bootstrap = (
                "import os,pathlib; p=pathlib.Path('/tmp/hcm-desktop.key'); "
                "os.environ['HERMES_DASHBOARD_SESSION_TOKEN']=p.read_text(); p.unlink(); "
                "os.execl('/opt/hermes/.venv/bin/hermes','hermes','dashboard','--host','127.0.0.1','--port','9120','--no-open')"
            )
            run_engine("exec", "-i", identity, python, "-I", "-c", write, payload=(self.token + "\n").encode())
            run_engine("exec", "--detach", identity, python, "-I", "-c", bootstrap)
            run_engine("exec", "--detach", identity, python, "-I", "-c", RELAY)
            self.started = True
        deadline = time.monotonic() + 16
        while time.monotonic() < deadline:
            try:
                if self.status(None) == 401 and self.status(self.token) == 200:
                    self.ready = True
                    return
            except (OSError, HTTPException):
                pass
            time.sleep(0.25)
        raise OSError("The contained gateway did not verify Desktop authentication. Close Desktop, verify the gateway in Agents and authorize a new launch from HCM.")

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

    def __init__(self, path, owner, key, dashboard):
        self.path, self.owner, self.key, self.dashboard = path, owner, key, dashboard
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


class Handler(BaseRequestHandler):
    def handle(self):
        self.request.settimeout(5)
        try:
            request = line(self.request)
            role = request.get("role")
            if role not in ("cloud", "local") or set(request) != {"role", "operation", "key"}:
                raise ValueError("Choose one Desktop environment.")
            if request["operation"] == "open" and token_matches(request["key"], self.server.key):
                dashboard = self.server.dashboard(role, start=True)
                reply(self.request, {"token": dashboard.token})
                return
            if request["operation"] != "connect":
                raise PermissionError("Desktop authorisation is required. Start Desktop from HCM and approve the new connection.")
            dashboard = self.server.dashboard(role, start=False)
            if not token_matches(request["key"], dashboard.token):
                raise PermissionError("The Desktop launch expired. Start Desktop from HCM and approve the new connection.")
            with dashboard.connection() as remote:
                reply(self.request, {"connected": True})
                self.request.settimeout(600)
                sending = threading.Thread(target=transfer, args=(self.request, remote), daemon=True)
                sending.start()
                transfer(remote, self.request)
                sending.join(1)
        except (OSError, ValueError, RuntimeError, KeyError):
            try:
                reply(self.request, {"error": "The selected contained Desktop gateway is unavailable. Verify the selected environment and gateway in Agents before relaunching Desktop."})
            except OSError:
                pass
