"""Point-to-point inference transport. No engine or owner operations are available here."""
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
from socketserver import ThreadingMixIn, UnixStreamServer
import struct
import threading
from urllib.parse import urlsplit

from hcm.managed_files import UnixConnection
from hcm.model_channel import ModelHandler, VerifiedLoopback, tcp_entry
from hcm.vendor_model import MODEL, ApprovalChanged, ModelRefused, VendorModel, WindowsVendorModel, llmster_identity, valid_vendor_token
from hcm.publication import descriptor

BOOT_ID = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
PORT = 1123
LOCAL_PROVIDER = "hcm-local"
GENERATION = {
    "temperature": (float, 0, 1), "top_p": (float, .01, 1),
    "top_k": (int, 1, 200), "repeat_penalty": (float, .8, 1.5),
    "seed": (int, 0, 2**31 - 1),
}


def generation_settings(value):
    if not isinstance(value, dict) or not value.keys() <= GENERATION.keys():
        raise ValueError("Choose only supported generation settings.")
    for key, number in value.items():
        kind, low, high = GENERATION[key]
        if type(number) not in ((int,) if kind is int else (int, float)) or not low <= number <= high:
            raise ValueError(f"{key} must be between {low} and {high}{' (integer)' if kind is int else ''}.")
    return value


def cloud_provider_state(settings):
    """Classify provider settings without resolving credentials or sending a request."""
    if not isinstance(settings, dict):
        return "invalid"
    configured = False
    route_names = {"model", "provider", "name", "alias", "base_url", "api_base", "endpoint", "url"}
    route_blocks = {"model", "providers", "custom_providers", "fallback_model", "fallback_providers",
                    "auxiliary", "named_models", "model_profiles"}

    def check(value, field=""):
        nonlocal configured
        if isinstance(value, dict):
            for key, value in value.items():
                if not isinstance(key, str):
                    return "invalid"
                if key.casefold().replace("-", "").replace("_", "").replace(" ", "") in {"lmstudio", "llmster"}:
                    return "blocked"
                result = check(value, key.casefold())
                if result:
                    return result
        elif isinstance(value, list):
            for item in value:
                result = check(item, field)
                if result:
                    return result
        elif isinstance(value, str) and field in route_names | route_blocks | {"default"} and value.strip():
            route = value.strip()
            if "${" in route or any(ord(char) < 32 for char in route):
                return "invalid"
            normalized = re.sub(r"[^a-z0-9]", "", route.casefold().removeprefix("custom:"))
            if normalized in {"lmstudio", "llmster"} or re.match(r"(?i)^(lm[-_ ]?studio|llmster)[/:]", route):
                return "blocked"
            if "://" in route or field in {"base_url", "api_base", "endpoint", "url"}:
                try:
                    endpoint = urlsplit(route)
                    host = (endpoint.hostname or "").rstrip(".").lower()
                    port = endpoint.port
                except ValueError:
                    return "invalid"
                if endpoint.scheme not in {"http", "https"} or not host or endpoint.username or endpoint.password or endpoint.fragment:
                    return "invalid"
                local = host in {"localhost", "host.docker.internal", "gateway.docker.internal"} or host.endswith(".localhost")
                try:
                    ip = ipaddress.ip_address(host)
                    local |= ip.is_loopback or ip.is_private or ip.is_unspecified
                except ValueError:
                    pass
                if (local and port in {PORT, 1234, 12431}) or host == "lmstudio.ai" or host.endswith(".lmstudio.ai"):
                    return "blocked"
            if route.casefold() not in {"auto", "inherit", "none", "default", "unbound"}:
                configured = True
        return None

    for field in route_blocks.intersection(settings):
        value = settings[field]
        if value is not None and not isinstance(value, (str, dict, list)):
            return "invalid"
        verdict = check(value, field)
        if verdict:
            return verdict
    return "configured" if configured else "absent"


def policy(role, model, profiles, dispatch, generation=None):
    if (role not in ("cloud", "local") or not MODEL.fullmatch(model) or ".." in model
            or type(dispatch) is not list or len(set(dispatch)) != len(dispatch)
            or any(name not in profiles or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name) for name in dispatch)):
        raise ModelRefused("Invalid managed inference or dispatch selection. Select the environment in Agents and approve the current server and model again in Models.")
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
        if generation:
            config["model"].pop("provider")
            config["providers"][LOCAL_PROVIDER] = {
                "base_url": config["model"]["base_url"], "model": model, "api_mode": "chat_completions",
                "extra_body": generation_settings(generation),
            }
    return config


def review_linux_vendor(source, owner, executable, *, desktop_digest=None):
    """Verify an executable selected by the protected deployment, never by an agent."""
    import pwd

    if type(owner) is not int or owner <= 0:
        raise ModelRefused("A model server must belong to the verified ordinary owner. Start the model server from the same regular account that configured HCM.")
    home = Path(pwd.getpwuid(owner).pw_dir)
    executable = Path(executable)
    if not executable.is_absolute() or executable.resolve(strict=True) != executable:
        raise ModelRefused("The reviewed model executable is no longer at its canonical location. Verify the vendor installation and executable ownership before approving the server again.")
    if source == "llmster":
        base = home / ".lmstudio"
        native = executable == base / "bin/llmster"
        versioned = executable.is_relative_to(base / "llmster") and executable.name == "llmster"
        if not (native or versioned):
            raise ModelRefused("The listener is outside the supported Linux llmster installation. Verify the vendor installation and executable ownership before approving the server again.")
    elif source == "lmstudio":
        if executable.name != "lm-studio" or not isinstance(desktop_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", desktop_digest):
            raise ModelRefused("Review the exact Linux LM Studio binary before use.")
    else:
        raise ModelRefused("This process check applies to native Linux vendor servers. Verify the vendor installation and executable ownership before approving the server again.")
    with descriptor(executable, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK) as binary:
        status = os.fstat(binary)
        if not stat.S_ISREG(status.st_mode) or status.st_mode & 0o022 or status.st_uid not in {0, owner}:
            raise ModelRefused("The model executable is outside the approved ownership boundary. Verify the vendor installation and executable ownership before approving the server again.")
        if source == "llmster" and status.st_uid != owner:
            raise ModelRefused("The llmster executable is outside the owner installation. Verify the vendor installation and executable ownership before approving the server again.")
        if desktop_digest:
            with os.fdopen(binary, "rb", closefd=False) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != desktop_digest:
                    raise ModelRefused("The reviewed Desktop model binary changed. Verify the vendor installation and executable ownership before approving the server again.")
        return status.st_dev, status.st_ino


def live_llmster(owner, pid, executable, binary):
    """Inspect the running image even inside ProtectHome's mount namespace."""
    import pwd

    base = Path(pwd.getpwuid(owner).pw_dir) / ".lmstudio"
    path = Path(executable)
    if (owner <= 0 or type(pid) is not int or pid < 2 or ".." in path.parts
            or not path.is_absolute() or str(path) != executable
            or not (path == base / "bin/llmster" or
                    (path.is_relative_to(base / "llmster") and path.name == "llmster"))):
        raise ModelRefused("Invalid llmster record. Review model access.")
    process = Path("/proc") / str(pid)
    link = process / "exe"
    if process.stat().st_uid != owner or os.readlink(link) != executable:
        raise ApprovalChanged("The running llmster path or owner changed. Review the source.")
    with link.open("rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_mode & 0o022
                or [info.st_dev, info.st_ino] != binary):
            raise ApprovalChanged("The llmster executable or permissions changed. Review the source.")
        return hashlib.file_digest(stream, "sha256").hexdigest()


def process_start(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return None if fields[0] == "Z" else fields[19]
    except (FileNotFoundError, ProcessLookupError):
        return None


def listener_process(owner, port):
    """Find the owner of the listening socket. VerifiedLoopback rechecks it at bind."""
    address = tcp_entry(("127.0.0.1", port))
    with Path("/proc/net/tcp").open() as table:
        sockets = [f"socket:[{fields[9]}]" for row in table
                   if (fields := row.split())[1] == address and fields[3] == "0A"]
    if len(sockets) != 1:
        raise ModelRefused("Check the llmster listener and retry.")
    matches = []
    for process in Path("/proc").iterdir():
        if not process.name.isdecimal():
            continue
        try:
            if process.stat().st_uid != owner:
                continue
            for handle in (process / "fd").iterdir():
                try:
                    if os.readlink(handle) == sockets[0]:
                        matches.append(int(process.name))
                        break
                except FileNotFoundError:
                    continue
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    if len(matches) != 1:
        raise ModelRefused("Cannot verify a single llmster listener. Review source.")
    return matches[0]


class LinuxVendorModel(VendorModel):
    """Attest Linux LM Studio or llmster before sending private model requests."""

    def __init__(self, source, owner, pid, executable, port, model, secret, *, desktop_digest=None, expected_start=None, local_only=False):
        self.linux_llmster = source == "llmster"
        self.local_only = local_only
        if local_only and (source != "llmster" or secret is not None or not expected_start):
            raise ModelRefused("Review the running Linux llmster process for local-only access.")
        if not MODEL.fullmatch(model) or (not local_only and not valid_vendor_token(secret)):
            raise ModelRefused("An approved model and a dedicated API token are required. Create a dedicated token in the model server and approve the selected model in HCM.")
        approved = review_linux_vendor(source, owner, executable, desktop_digest=desktop_digest)
        self.bind(owner, pid, executable, port, model, secret, approved, expected_start=expected_start)

    def bind(self, owner, pid, executable, port, model, secret, binary, expected_start=None):
        self.loopback = VerifiedLoopback(pid, executable, port, exclusive=True, binary=binary)
        self.model = model
        self.secret = secret
        try:
            if expected_start is not None and self.loopback.start != expected_start:
                raise ModelRefused("The vendor process changed. Reconnect Local Hermes before using this listener.")
            if self.loopback.process.stat().st_uid != owner:
                raise ModelRefused("The approved model process is not owned by the selected login. Start the model server from the same regular account that configured HCM.")
            self.instance = self.probe()
        except BaseException:
            self.close()
            raise

    def approval(self):
        loopback = self.loopback
        return {**({"localOnly": True} if self.local_only else {}),
                "boot": BOOT_ID, "pid": int(loopback.process.name), "executable": str(loopback.executable),
                "port": loopback.port, "binary": list(loopback.binary), "start": loopback.start,
                "model": self.model, "instance": self.instance}

    @classmethod
    def resume(cls, owner, evidence, secret, *, source=None, digest=None):
        local = evidence.get("localOnly") is True
        if digest is not None:
            if (not local or source != "llmster" or secret is not None or evidence.get("port") != 1234
                    or not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest)
                    or type(evidence.get("pid")) is not int or evidence["pid"] < 2
                    or not isinstance(evidence.get("boot"), str)
                    or not re.fullmatch("[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", evidence["boot"])
                    or not isinstance(evidence.get("start"), str) or not evidence["start"].isdecimal()):
                raise ApprovalChanged("Invalid restart approval. Reconnect the model.")
            pid = listener_process(owner, 1234)
            if evidence["boot"] == BOOT_ID and pid != evidence["pid"] and process_start(evidence["pid"]) == evidence["start"]:
                raise ModelRefused("The original llmster process is still running. Check the listener.")
            start = process_start(pid)
            if not start:
                raise ModelRefused("The llmster process stopped. Retry launch.")
            evidence = {**evidence, "boot": BOOT_ID, "pid": pid, "start": start}
        else:
            pid = evidence.get("pid")
            if type(pid) is not int or pid < 2:
                raise ApprovalChanged("Invalid approved process. Reconnect the model.")
            start = process_start(pid)
            if evidence.get("boot") != BOOT_ID or not start or start != evidence.get("start"):
                if local:
                    raise ApprovalChanged("Reconnect once to verify the executable for future llmster restarts.")
                raise ApprovalChanged("The model server restarted. Reconnect the model.")
        if evidence.get("localOnly") is True:
            actual = live_llmster(owner, evidence["pid"], evidence["executable"], evidence["binary"])
            if digest is not None and actual != digest:
                raise ApprovalChanged("The llmster executable changed. Review model access.")
            if secret is not None or source not in (None, "llmster"):
                raise ModelRefused("The local-only listener changed. Review model access again.")
        elif not valid_vendor_token(secret):
            raise ModelRefused("Reconnect the model using its dedicated API token.")
        route = cls.__new__(cls)
        route.local_only = evidence.get("localOnly") is True
        route.linux_llmster = route.local_only or source == "llmster"
        if route.linux_llmster:
            # Older protected records include the full vendor response.
            key, instance = json.loads(evidence["instance"])
            evidence = {**evidence, "instance": llmster_identity(key, instance)}
        route.bind(owner, evidence["pid"], evidence["executable"], evidence["port"],
                   evidence["model"], secret, tuple(evidence["binary"]), evidence["start"])
        if route.approval() != evidence:
            route.close()
            raise ApprovalChanged("The approved vendor process or loaded model changed. Refresh Models and approve the current instance again.")
        if local:
            route.digest = actual
        return route

    def close(self):
        self.loopback.close()

    def transport(self):
        return self.loopback.connection()




class Channel(ThreadingMixIn, UnixStreamServer):
    """One protected listener per runtime, bound to one process and PID namespace."""
    daemon_threads = True

    def __init__(self, path, target, model, secret, namespace, uid=10000):
        local_only = isinstance(target, LinuxVendorModel) and target.local_only is True
        if not MODEL.fullmatch(model) or not namespace or (secret is not None if local_only else not secret):
            raise ModelRefused("A verified process, model and runtime identity are required. Select the environment in Agents and approve the current server and model again in Models.")
        self.target = target
        self.namespace = namespace
        self.uid = uid
        self.model = model
        self.model_headers = {"Content-Type": "application/json", "Connection": "close"}
        if not local_only:
            self.model_headers["Authorization"] = "Bearer " + secret
        self.slots = threading.BoundedSemaphore(4)
        self.connections = threading.BoundedSemaphore(16)
        self.generations = 0
        self.generations_lock = threading.Lock()
        self.path = path
        super().__init__(str(path), ModelHandler)
        self.identity = path.lstat().st_ino
        path.chmod(0o666)

    def record_generation(self):
        with self.generations_lock:
            self.generations += 1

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
            raise ModelRefused("The model is busy. Wait for the active request to finish or cancel it in the model application.")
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
        raise ModelRefused("Invalid contained model identity. Select the environment in Agents and approve the current server and model again in Models.")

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
