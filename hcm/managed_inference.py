"""Point-to-point inference transport. No engine or owner operations are available here."""
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
from socketserver import ThreadingMixIn, UnixStreamServer
import struct
import threading

from hcm.managed_files import UnixConnection
from hcm.model_channel import ModelHandler, ModelRefused

PORT = 1123
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,159}\Z")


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
            "fallback_providers": [], "providers": {}, "custom_providers": [],
            "toolsets": ["terminal", "file"], "mcp_servers": {}, "plugins": {"enabled": []},
            "auxiliary": {name: {"provider": "custom", "model": model, "base_url": config["model"]["base_url"]}
                          for name in ("compression", "vision", "web_extract", "session_search", "title_generation")},
        })
    return config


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
