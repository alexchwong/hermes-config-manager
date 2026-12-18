"""Point-to-point inference transport. No engine or owner operations are available here."""
from contextlib import contextmanager
from http.client import HTTPException
from http.server import ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
from socketserver import ThreadingMixIn, UnixStreamServer
import struct
import threading

from hcm.managed_files import UnixConnection
from hcm.model_channel import DISCOVERY_LIMIT, ModelHandler, ModelRefused, VerifiedLoopback
from hcm.publication import descriptor

PORT = 1123
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/@-]{0,159}\Z")


def policy(role, model, profiles, dispatch):
    if (role not in ("cloud", "local") or not MODEL.fullmatch(model) or ".." in model
            or type(dispatch) is not list or len(set(dispatch)) != len(dispatch)
            or any(name not in profiles or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name) for name in dispatch)):
        raise ModelRefused("Invalid managed inference or dispatch selection.")
    config = {
        "terminal": {"backend": "local", "env_passthrough": [], "credential_files": []},
        "kanban": {"dispatch_profiles": dispatch},
        "model": {"provider": "custom", "default": model, "base_url": f"http://127.0.0.1:{PORT}/v1"},
    }
    if role == "local":
        config.update({
            "fallback_model": [], "fallback_providers": [], "providers": {}, "custom_providers": [],
            "toolsets": ["terminal", "file"], "mcp_servers": {}, "plugins": {"enabled": []},
            "auxiliary": {name: {"provider": "custom", "model": model, "base_url": config["model"]["base_url"]}
                          for name in ("compression", "vision", "web_extract", "session_search", "title_generation")},
        })
    return config


def review_linux_vendor(source, owner, executable, *, desktop_digest=None):
    """Verify an executable selected by the protected deployment, never by an agent."""
    import pwd

    if type(owner) is not int or owner <= 0:
        raise ModelRefused("A model server must belong to the verified ordinary owner.")
    home = Path(pwd.getpwuid(owner).pw_dir)
    executable = Path(executable)
    if not executable.is_absolute() or executable.resolve(strict=True) != executable:
        raise ModelRefused("The reviewed model executable is no longer at its canonical location.")
    if source == "llmster":
        base = home / ".lmstudio"
        native = executable == base / "bin/llmster"
        versioned = executable.is_relative_to(base / "llmster") and executable.name == "llmster"
        if not (native or versioned):
            raise ModelRefused("The listener is outside the supported Linux llmster installation.")
    elif source == "lmstudio":
        if executable.name != "lm-studio" or not isinstance(desktop_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", desktop_digest):
            raise ModelRefused("Review the exact Linux LM Studio binary before use.")
    else:
        raise ModelRefused("This process check applies to native Linux vendor servers.")
    with descriptor(executable, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK) as binary:
        status = os.fstat(binary)
        if not stat.S_ISREG(status.st_mode) or status.st_mode & 0o022 or status.st_uid not in {0, owner}:
            raise ModelRefused("The model executable is outside the approved ownership boundary.")
        if source == "llmster" and status.st_uid != owner:
            raise ModelRefused("The llmster executable is outside the owner installation.")
        if desktop_digest:
            with os.fdopen(binary, "rb", closefd=False) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != desktop_digest:
                    raise ModelRefused("The reviewed Desktop model binary changed.")
        return status.st_dev, status.st_ino


class LinuxVendorModel:
    """Attest Linux LM Studio or llmster before sending private model requests."""

    def __init__(self, source, owner, pid, executable, port, model, secret, *, desktop_digest=None):
        if not MODEL.fullmatch(model) or not isinstance(secret, str) or not re.fullmatch(r"[A-Za-z0-9._~-]{16,512}", secret):
            raise ModelRefused("An approved model and a dedicated API token are required.")
        approved = review_linux_vendor(source, owner, executable, desktop_digest=desktop_digest)
        self.bind(owner, pid, executable, port, model, secret, approved)

    def bind(self, owner, pid, executable, port, model, secret, binary):
        self.loopback = VerifiedLoopback(pid, executable, port, exclusive=True, binary=binary)
        self.model = model
        self.secret = secret
        try:
            if self.loopback.process.stat().st_uid != owner:
                raise ModelRefused("The approved model process is not owned by the selected login.")
            self.instance = self.probe()
        except BaseException:
            self.close()
            raise

    def approval(self):
        loopback = self.loopback
        return {"pid": int(loopback.process.name), "executable": str(loopback.executable),
                "port": loopback.port, "binary": list(loopback.binary), "start": loopback.start,
                "model": self.model, "instance": self.instance}

    @classmethod
    def resume(cls, owner, evidence, secret):
        route = cls.__new__(cls)
        route.bind(owner, evidence["pid"], evidence["executable"], evidence["port"],
                   evidence["model"], secret, tuple(evidence["binary"]))
        if route.approval() != evidence:
            route.close()
            raise ModelRefused("The approved vendor process or loaded model changed.")
        return route

    def close(self):
        self.loopback.close()

    def listing(self, path, authorized):
        with self.loopback.connection() as client:
            headers = {"Authorization": "Bearer " + self.secret} if authorized else {}
            client.sock.settimeout(6)
            client.request("GET", path, headers=headers)
            with client.getresponse() as response:
                if not authorized:
                    if response.status not in {401, 403}:
                        raise ModelRefused("The native API permits requests without the dedicated token.")
                    return None
                if response.status != 200 or response.headers.get_content_type() != "application/json":
                    raise ModelRefused("The authenticated native model inventory was refused.")
                data = response.read(DISCOVERY_LIMIT + 1)
                if len(data) > DISCOVERY_LIMIT:
                    raise ModelRefused("The model inventory exceeds the inspection limit.")
                record = json.loads(data)
                if not isinstance(record, dict):
                    raise ModelRefused("The authenticated model inventory is invalid.")
                return record

    def probe(self):
        try:
            return self.inventory()
        except HTTPException as error:
            raise ModelRefused("The native model server returned an invalid HTTP response.") from error

    def inventory(self):
        # Independently verify both model APIs enforce authentication.
        for path in ("/api/v1/models", "/v1/models"):
            self.listing(path, authorized=False)
        native = self.listing("/api/v1/models", authorized=True).get("models")
        exposed = self.listing("/v1/models", authorized=True).get("data")
        if not isinstance(native, list) or not isinstance(exposed, list):
            raise ModelRefused("The authenticated model inventories are invalid.")
        if sum(isinstance(row, dict) and row.get("id") == self.model for row in exposed) != 1:
            raise ModelRefused("The server must publish the exact selected model instance.")
        # Some vendor releases list downloaded models too. The channel exposes
        # only the approved loaded model and rejects all other requested IDs.
        loaded = []
        for row in native:
            if not isinstance(row, dict) or not isinstance(row.get("loaded_instances"), list):
                raise ModelRefused("The native model inventory does not attest loaded instances.")
            loaded.extend((row, instance) for instance in row["loaded_instances"])
        if len(loaded) != 1:
            raise ModelRefused("The native server must have exactly one loaded model instance.")
        row, instance = loaded[0]
        if (row.get("type") != "llm" or not isinstance(row.get("key"), str)
                or not isinstance(instance, dict) or instance.get("id") != self.model
                or not isinstance(instance.get("config"), dict)):
            raise ModelRefused("Native inventory did not identify the selected loaded model.")
        return json.dumps([row["key"], instance], sort_keys=True, allow_nan=False)

    @contextmanager
    def connection(self):
        if self.probe() != self.instance:
            raise ModelRefused("The selected model instance changed after approval.")
        with self.loopback.connection() as client:
            yield client


class Channel(ThreadingMixIn, UnixStreamServer):
    """One protected listener per runtime, bound to one process and PID namespace."""
    daemon_threads = True

    def __init__(self, path, target, model, secret, namespace, uid=10000):
        if not MODEL.fullmatch(model) or not secret or not namespace:
            raise ModelRefused("A verified process, model and runtime identity are required.")
        self.target = target
        self.namespace = namespace
        self.uid = uid
        self.model = model
        self.model_headers = {"Content-Type": "application/json", "Authorization": "Bearer " + secret}
        self.slots = threading.BoundedSemaphore(4)
        self.connections = threading.BoundedSemaphore(16)
        self.path = path
        super().__init__(str(path), ModelHandler)
        self.identity = path.lstat().st_ino
        path.chmod(0o666)

    def verify_request(self, request, address):
        pid, uid, _ = struct.unpack("3i", request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        request.settimeout(60)
        try:
            return uid == self.uid and Path(f"/proc/{pid}/ns/pid").stat().st_ino == self.namespace
        except OSError:
            return False

    def process_request(self, request, address):
        if not self.connections.acquire(False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.connections.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.connections.release()

    @contextmanager
    def model_channel(self):
        if not self.slots.acquire(False):
            raise ModelRefused("The model is busy.")
        try:
            with self.target.connection() as connection:
                yield connection
        finally:
            self.slots.release()

    def server_close(self):
        super().server_close()
        if hasattr(self, "identity") and self.path.exists() and self.path.lstat().st_ino == self.identity:
            self.path.unlink()

    def handle_error(self, request, client_address):
        pass


def bridge():
    config = json.loads(Path("/etc/hermes/config.yaml").read_text())
    model = config["model"]["default"]
    if not MODEL.fullmatch(model) or os.geteuid() != 10000:
        raise ModelRefused("Invalid contained model identity.")

    @contextmanager
    def connect():
        client = UnixConnection(Path("/model/model.sock"), 0)
        client.timeout = 430
        try:
            yield client
        finally:
            client.close()

    with ThreadingHTTPServer(("127.0.0.1", PORT), ModelHandler) as server:
        server.model = model
        server.model_headers = {"Content-Type": "application/json"}
        server.model_channel = connect
        server.serve_forever()

# This listener runs as the container's unprivileged user. The protected host
# socket terminates HTTP and authorizes the PID namespace and the model request.
BRIDGE = """
import socket
from socketserver import BaseRequestHandler, ThreadingTCPServer
from threading import Thread

class Bridge(BaseRequestHandler):
    def handle(self):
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

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            self.request.settimeout(440)
            channel.settimeout(440)
            channel.connect("/etc/hermes/model.sock")
            sending = Thread(target=copy, args=(self.request, channel), daemon=True)
            sending.start()
            copy(channel, self.request)
            channel.shutdown(socket.SHUT_RDWR)
            sending.join(1)

with ThreadingTCPServer(("127.0.0.1", 1123), Bridge) as server:
    server.daemon_threads = True
    server.serve_forever()
"""

# Run inside the verified namespace. This never controls the gateway or Docker.
PROBE = """
from http.client import HTTPConnection
import json
import sys
with_connection = HTTPConnection("127.0.0.1", 1123, timeout=5)
with_connection.request("GET", "/v1/models")
response = with_connection.getresponse()
if response.status != 200 or [row["id"] for row in json.loads(response.read(65536))["data"]] != [sys.argv[1]]:
    raise SystemExit(1)
"""
