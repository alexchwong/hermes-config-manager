"""Authenticated vendor model inventory and the paired Windows transport."""
from contextlib import contextmanager, ExitStack
import base64
import hashlib
import hmac
from http.client import HTTPConnection, HTTPException
import json
import os
import re
import select
import socket
import ssl
import struct
import threading
import time


MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/@-]{0,159}\Z")
DISCOVERY_LIMIT = 512 * 1024
TOKEN_REFUSED_EXIT = 5


class ModelRefused(ValueError):
    """A request or model service is outside the approved connection."""


class ApprovalChanged(ModelRefused):
    """A verified change requires a new owner review."""


class ModelTokenRefused(ApprovalChanged):
    """The verified vendor endpoint refused the supplied credential."""


def valid_vendor_token(secret):
    # Vendor tokens are opaque. Require one safe HTTP header value, including
    # the punctuation used by current LM Studio permission tokens.
    return isinstance(secret, str) and re.fullmatch(r"[\x21-\x7e]{16,512}", secret) is not None


def local_ollama_models(status, tags):
    """Use native metadata. A copied cloud model need not have a cloud-looking alias."""
    cloud = status.get("cloud")
    if not isinstance(cloud, dict) or cloud.get("disabled") is not True:
        raise ApprovalChanged("Disable Ollama cloud and restart Ollama before using Local Hermes.")
    if not isinstance(tags.get("models"), list):
        raise ModelRefused("The Ollama model list is unreadable. Check the server version.")
    local = set()
    seen = set()
    for entry in tags["models"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise ModelRefused("The Ollama inventory is incomplete. Check the server version.")
        name = entry["name"]
        if name.casefold() in seen or entry.get("model") != name:
            raise ModelRefused("Ollama returned conflicting names. Review the model inventory.")
        seen.add(name.casefold())
        if ("remote_host" in entry or "remote_model" in entry or not isinstance(entry.get("details"), dict)
                or entry["details"].get("format") != "gguf"
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*(?::[A-Za-z0-9._-]+)?", name)
                or re.search(r"(^|[:/-])cloud($|[:/-])", name, re.I)):
            continue
        local.add(name)
    return local


def llama_mode(arguments, environment, port):
    """Accept only local weights or a local directory. Reject all indirect option sources."""
    if any(key.startswith(("LLAMA_", "GGML_", "HF_", "LD_")) for key in environment):
        raise ModelRefused("Start llama.cpp without environment overrides and review its local model arguments.")
    values = {}
    args = iter(arguments)
    for option in args:
        option = {"-m": "--model", "-c": "--ctx-size", "-ngl": "--gpu-layers", "-a": "--alias"}.get(option, option)
        if option in values:
            raise ModelRefused("Use each llama.cpp option once and rescan.")
        if option in ("--offline", "--no-webui", "--no-cache-prompt", "--no-agent", "--models-autoload", "--embeddings"):
            values[option] = True
            continue
        value = next(args, None)
        if not value or value.startswith("-"):
            raise ModelRefused("Review the llama.cpp command and specify each value separately.")
        if option in ("--model", "--models-dir"):
            if not value.startswith("/") or "//" in value or ".." in value.split("/") or "://" in value:
                raise ModelRefused("Use an absolute local model path.")
        elif option in ("--ctx-size", "--gpu-layers", "--port", "--models-max", "--cache-ram", "--threads"):
            if not re.fullmatch("[0-9]{1,9}", value):
                raise ModelRefused("Review the numeric llama.cpp arguments.")
        elif option == "--api-key" and valid_vendor_token(value) and "," not in value:
            pass
        elif option == "--alias" and re.fullmatch("[a-zA-Z0-9._:-]+", value):
            pass
        elif option != "--host" or value != "127.0.0.1":
            raise ModelRefused("Remove unsupported llama.cpp options. Use a local GGUF file or a models directory.")
        values[option] = value
    if (("--model" in values) == ("--models-dir" in values) or int(values.get("--port", "8080")) != port
            or ("--model" in values and not values["--model"].lower().endswith(".gguf"))):
        raise ModelRefused("Check the llama.cpp model path, server mode and listening port.")
    if "--models-dir" in values:
        if "--offline" not in values or "--alias" in values:
            raise ModelRefused("Start the router with --offline, without aliases or presets.")
        return "router"
    return "single"


class VendorModel:
    """A fixed vendor API with one approved authentication mode and loaded instance."""

    def listing(self, path, authorized, *, inspect_mode=False):
        with self.transport() as client:
            headers = {"Connection": "close"}
            if authorized:
                headers["Authorization"] = "Bearer " + self.secret
            client.sock.settimeout(6)
            client.request("GET", path, headers=headers)
            with client.getresponse() as response:
                if not authorized and (not inspect_mode or response.status in {401, 403}):
                    if response.status not in {401, 403}:
                        raise ModelRefused("API authentication could not be verified. Check both model APIs and review access again.")
                    return None
                if response.status in {401, 403}:
                    raise ModelTokenRefused("The authenticated native model API rejected the token.")
                if response.status != 200 or response.headers.get_content_type() != "application/json":
                    raise ModelRefused("The native model inventory was refused. Check the model server and review access again.")
                data = response.read(DISCOVERY_LIMIT + 1)
                if len(data) > DISCOVERY_LIMIT:
                    raise ModelRefused("The model inventory exceeds the inspection limit. Load only the selected model and refresh the server inventory.")
                record = json.loads(data)
                if not isinstance(record, dict):
                    raise ModelRefused("The model inventory is invalid. Check the model server and review access again.")
                return record

    def studio_inventory(self, *, review=False):
        """Inspect both APIs anonymously first. Only an agreed refusal permits a token."""
        paths = ("/api/v1/models", "/v1/models")
        native, compatible = (self.listing(path, False, inspect_mode=True) for path in paths)
        if (native is None) != (compatible is None):
            raise ApprovalChanged("LM Studio authentication differs between APIs. Check both and review the server.")
        required = native is None
        if review and required:
            return True
        if required != (self.secret is not None):
            raise ApprovalChanged("LM Studio authentication changed. Review the server again.")
        if required:
            if not valid_vendor_token(self.secret):
                raise ModelTokenRefused("Enter a valid dedicated LM Studio API token.")
            native, compatible = (self.listing(path, True) for path in paths)
        rows, exposed = native.get("models"), compatible.get("data")
        if (not isinstance(rows, list) or not isinstance(exposed, list)
                or any(not isinstance(row, dict) or not isinstance(row.get("loaded_instances"), list) for row in rows)
                or any(not isinstance(row, dict) or not isinstance(row.get("id"), str) for row in exposed)):
            raise ModelRefused("LM Studio returned an unreadable inventory. Check both APIs and rescan.")
        self.model_activity = "loaded" if any(row["loaded_instances"] for row in rows) else "unloaded"
        return required

    def probe(self):
        try:
            return self.inventory()
        except HTTPException as error:
            raise ModelRefused("The native model server returned an invalid HTTP response. Check the model server and review access again.") from error

    def inventory(self):
        paths = ("/api/v1/models", "/v1/models")
        for path in paths:
            self.listing(path, authorized=False)
        native, exposed = (self.listing(path, authorized=True) for path in paths)
        model, instance = self.loaded_instance(native.get("models"), exposed.get("data"))
        if model != self.model:
            raise ApprovalChanged("The loaded model changed. Review model access again.")
        return instance

    @staticmethod
    def loaded_instance(native, exposed):
        if not isinstance(native, list) or not isinstance(exposed, list):
            raise ModelRefused("The model inventories are invalid. Check the model server and review access again.")
        # Some vendor releases list downloaded models too. The channel exposes
        # only the approved loaded model and rejects all other requested IDs.
        loaded = []
        for row in native:
            if not isinstance(row, dict) or not isinstance(row.get("loaded_instances"), list):
                raise ModelRefused("The native model inventory does not attest loaded instances. Load only the selected model and refresh the server inventory.")
            loaded.extend((row, instance) for instance in row["loaded_instances"])
        if len(loaded) != 1:
            raise ModelRefused("The native server must have exactly one loaded model instance. Load only the selected model and refresh the server inventory.")
        row, instance = loaded[0]
        if (row.get("type") != "llm" or not isinstance(row.get("key"), str)
                or not isinstance(instance, dict) or not isinstance(instance.get("id"), str)
                or not isinstance(instance.get("config"), dict)):
            raise ModelRefused("Native inventory did not identify the selected loaded model. Load only the selected model and refresh the server inventory.")
        model = instance["id"]
        if sum(isinstance(row, dict) and row.get("id") == model for row in exposed) != 1:
            raise ModelRefused("The server must publish the exact selected model instance. Load only the selected model and refresh the server inventory.")
        return model, json.dumps([row["key"], instance], sort_keys=True, allow_nan=False)

    @contextmanager
    def connection(self):
        if self.probe() != self.instance:
            raise ApprovalChanged("The selected model instance changed after approval. Refresh Models and approve the current instance again.")
        with self.transport() as client:
            yield client


class HelperClosed(ModelRefused):
    """No paired Windows helper is connected."""


HELPER_PORT = 12431
HELPER_WAIT = 600       # One pairing may wait this long.
HELPER_LINE = 256 * 1024
STALL_SECONDS = 30
REQUEST_LIMIT = 2 * 1024 * 1024 + 128 * 1024  # The body limit and bounded headers.
PAIRING = re.compile(r"([0-9a-f]{64})[.]([A-Za-z0-9_-]{43})")
SERVER_FIELDS = {"principal", "source", "path", "sha256", "port", "pid", "started"}
WINDOWS_SOURCES = {"windows-lmstudio", "windows-ollama", "windows-llama-cpp"}


def helper_server(value, fields=SERVER_FIELDS):
    """Check one server description from the paired helper."""
    if (not isinstance(value, dict) or set(value) != fields or value["source"] not in WINDOWS_SOURCES
            or not isinstance(value["principal"], str) or not re.fullmatch(r"[^/\\\x00-\x1f]{1,64}/S-[0-9-]{3,180}", value["principal"])
            or not isinstance(value["path"], str) or not 0 < len(value["path"]) < 1024 or not value["path"].isprintable()
            or not isinstance(value["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", value["sha256"])
            or type(value["port"]) is not int or not 0 < value["port"] < 65536
            or type(value["pid"]) is not int or value["pid"] <= 0
            or not isinstance(value["started"], str) or not re.fullmatch(r"[0-9]{1,20}", value["started"])):
        raise ModelRefused("The Windows helper sent an invalid server description. Close its window and open it again.")
    return value


def read_line(sock, seconds):
    """Read one answer. The helper sends nothing after a line until HCM continues."""
    sock.settimeout(seconds)
    data = bytearray()
    while not data.endswith(b"\n"):
        # One byte at a time only after an identity line, where the reply follows directly.
        block = sock.recv(1)
        if not block or len(data) > HELPER_LINE:
            raise ConnectionError("The Windows helper closed the connection.")
        data += block
    return bytes(data[:-1])


def send_all(sock, data):
    """Send in small steps, so an upload that stops making progress is closed and never repeated."""
    sock.settimeout(STALL_SECONDS)
    try:
        for start in range(0, len(data), 65536):
            sock.sendall(data[start:start + 65536])
    except TimeoutError as error:
        raise UploadStalled("The request to the Windows model server made no progress for 30 seconds and was closed. "
                            "Check that server, then send the request again.") from error


class UploadStalled(ModelRefused):
    """Nothing is known about delivery, so nothing may retry it."""


def link_disabled(data):
    def distinct(pairs):
        if len(pairs) != len(dict(pairs)):
            raise ValueError("Conflicting Link status fields.")
        return dict(pairs)
    status = json.loads(data, object_pairs_hook=distinct)
    return (isinstance(status, dict) and status.get("issues") == ["deviceDisabled"]
            and status.get("peers") == [] and status.get("status") in ("offline", "disabled")
            and status.get("enabled", False) is False)

class WindowsHelper:
    """Ubuntu's side of the connection that the Windows helper opens. Held by the protected service."""

    def __init__(self, port=HELPER_PORT):
        self.port = port
        self.lock = threading.Condition()
        self.code = None
        self.expires = None
        self.listener = None
        self.idle = []
        self.checking = 0
        self.active = set()
        self.problem = None

    def hold(self, code, *, seconds=None):
        """Listen for the one window that showed this code. A new code replaces the last."""
        match = PAIRING.fullmatch(code or "")
        if not match:
            raise ModelRefused("Paste the whole pairing code from the Windows helper window.")
        self.release()
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", self.port))
            listener.listen(16)
        except OSError as error:
            listener.close()
            self.problem = "port"
            raise ModelRefused(f"Another program in Ubuntu uses port {self.port}, which the Windows helper needs. "
                               f"Find it with: ss -ltnp 'sport = :{self.port}'. Stop it, then pair again.") from error
        with self.lock:
            self.problem = None
            self.code, self.listener = match.groups(), listener
            self.expires = time.monotonic() + seconds if seconds else None
        threading.Thread(target=self.accept, args=(listener, self.code), daemon=True).start()

    def release(self):
        """Stop listening and end every connection at once."""
        with self.lock:
            listener, self.listener, self.code, self.expires = self.listener, None, None, None
            sockets, self.idle = [*self.idle, *self.active], []
            self.lock.notify_all()
        if listener:
            try:
                listener.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            listener.close()
        for sock in sockets:
            self.drop(sock)

    @staticmethod
    def drop(sock):
        try:
            socket.socket.shutdown(sock, socket.SHUT_RDWR)
        except OSError:
            pass
        sock.close()

    def accept(self, listener, code):
        while True:
            try:
                raw, _ = listener.accept()
            except OSError:
                return
            with self.lock:
                # A stranger can fill these places. That can only cause a refusal.
                refused = self.code != code or self.checking >= 12 or len(self.idle) >= 12
                if not refused:
                    self.checking += 1
            if refused:
                raw.close()
                continue
            threading.Thread(target=self.authenticate, args=(raw, code), daemon=True).start()

    def authenticate(self, raw, code):
        sock = None
        try:
            raw.settimeout(5)
            raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE  # The pinned certificate below is the only proof that counts.
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            sock = context.wrap_socket(raw, server_hostname="localhost")
            found = hashlib.sha256(sock.getpeercert(binary_form=True)).hexdigest()
            if not hmac.compare_digest(found, code[0]):
                raise ModelRefused("Unknown certificate.")
            sock.sendall(f"HCM Windows Helper 3 {code[1]}\n".encode("ascii"))
            if read_line(sock, 5) != b"ready":
                raise ModelRefused("Unexpected answer.")
            with self.lock:
                if self.code != code:
                    raise ModelRefused("Replaced.")
                self.expires = None
                self.idle.append(sock)
                sock = None
                self.lock.notify_all()
        except (OSError, ValueError):
            pass
        finally:
            with self.lock:
                self.checking -= 1
            if sock is not None:
                self.drop(sock)
            elif raw.fileno() != -1:
                raw.close()

    def prune(self):
        # A closed window leaves readable sockets. An idle helper never speaks first.
        for sock in list(self.idle):
            if select.select([sock], [], [], 0)[0]:
                self.idle.remove(sock)
                self.drop(sock)

    def state(self):
        """closed: no code. waiting: a code is held. connected: its window has proved itself."""
        with self.lock:
            if self.expires and time.monotonic() > self.expires:
                expired = True
            else:
                expired = False
                self.prune()
                state = "closed" if self.code is None else "connected" if self.idle or self.active else "waiting"
        if expired:
            self.release()
            return "closed"
        return state

    @contextmanager
    def session(self, seconds=4):
        """Take one authenticated connection. Each carries exactly one operation."""
        limit = time.monotonic() + seconds
        with self.lock:
            while True:
                self.prune()
                if self.code is None:
                    raise HelperClosed("The Windows helper is not connected. Open it, then pair it in HCM.")
                if self.idle:
                    sock = self.idle.pop(0)
                    self.active.add(sock)
                    break
                if not self.active and not self.checking and limit - time.monotonic() < seconds - 1.5:
                    raise HelperClosed("The Windows helper window is closed. Open it, then pair it in HCM.")
                if not self.lock.wait(max(0, min(.25, limit - time.monotonic()))) and time.monotonic() >= limit:
                    raise HelperClosed("The Windows helper did not answer. Check its window, then try again.")
        try:
            yield sock
        except UploadStalled:
            self.problem = "upload"
            raise
        finally:
            with self.lock:
                self.active.discard(sock)
            self.drop(sock)

    def report(self, ports=()):
        """A fresh list of confirmed servers and of every listener on the given ports."""
        with self.session() as sock:
            send_all(sock, json.dumps({"operation": "list", "ports": sorted(ports)}).encode() + b"\n")
            value = json.loads(read_line(sock, 20))
        if (not isinstance(value, dict) or set(value) != {"servers", "bindings"} or not isinstance(value["servers"], list)
                or not isinstance(value["bindings"], dict) or set(value["bindings"]) != {str(port) for port in ports}
                or any(not isinstance(rows, list) or any(not isinstance(row, str) for row in rows) for rows in value["bindings"].values())):
            raise ModelRefused("The Windows helper report was not recognized. Close its window and open it again.")
        for server in value["servers"]:
            helper_server({key: item for key, item in server.items() if key not in {"id", "listeners", "linkDigest"}})
            if server["id"] != f"{server['source']}/{server['port']}" or not isinstance(server["listeners"], list):
                raise ModelRefused("The Windows helper report was not recognized. Close its window and open it again.")
        return value

    def owned_startups(self):
        with self.session() as sock:
            send_all(sock, b'{"operation":"startup-list"}\n')
            result = json.loads(read_line(sock, 12))
        rows = result.get("owned") if isinstance(result, dict) else None
        if (not isinstance(rows, list) or set(result) != {"owned"}
                or any(not isinstance(row, dict) or set(row) != {"key", "port", "mode"}
                or not isinstance(row["key"], str) or not re.fullmatch("hcm-[a-f0-9]{16}", row["key"])
                or type(row["port"]) is not int or not 0 < row["port"] < 65536
                or row["mode"] not in ("serve", "single", "router") for row in rows)
                or len({row["key"] for row in rows}) != len(rows)):
            raise ModelRefused("Review provider shortcuts in Windows.")
        return {row["key"]: row for row in rows}

    def startup(self, server, key, *, review=None, enable=None, transaction=None, deadline=None):
        """One paired inspection or one native confirmation. Never send program arguments."""
        if not re.fullmatch("hcm-[0-9a-f]{16}", key):
            raise ModelRefused("Check the Windows provider identity.")
        if server.get("owned"):
            if enable is not None and enable is not False:
                raise ModelRefused("An offline startup entry can only be disabled.")
            request = dict(operation="startup-review", key=key, owned=True)
        else:
            if (server["source"] not in {"windows-ollama", "windows-llama-cpp"}
                    or server["listeners"] != ["127.0.0.1"]):
                raise ModelRefused("Check the Windows server identity and loopback binding.")
            request = {field: server[field] for field in ("principal", "pid", "started", "sha256")}
            request.update(operation="startup-review", server=server["id"], key=key)
        seconds = 12
        changing = review is not None
        if changing:
            if (type(enable) is not bool or not re.fullmatch("[0-9a-f]{64}", review)
                    or not re.fullmatch("[0-9a-f]{32}", transaction or "") or type(deadline) not in (float, int)):
                raise ModelRefused("Review the Windows startup change again.")
            seconds = min(90, int(deadline - time.monotonic()))
            if seconds < 2:
                raise ModelRefused("The startup change expired. Review again.")
            request.update(operation="startup-change", reference=review, enable=enable,
                           transaction=transaction, seconds=seconds)
        with self.session() as sock:
            with self.lock:
                pairing = self.code
                if not pairing or sock not in self.active:
                    raise HelperClosed("Pair the current Windows window.")
            send_all(sock, json.dumps(request).encode() + b"\n")
            result = json.loads(read_line(sock, seconds))
            with self.lock:
                if pairing is not self.code:
                    raise HelperClosed("The paired window changed. Check startup in Windows.")
        expected = {"reference", "enabled", "mode", "transaction"}
        modes = {"serve"} if server["source"] == "windows-ollama" else {"single", "router"}
        if (not isinstance(result, dict) or set(result) != expected or result["transaction"] != transaction
                or type(result["enabled"]) is not bool or result["mode"] not in modes
                or not isinstance(result["reference"], str) or not re.fullmatch("[0-9a-f]{64}", result["reference"])
                or server.get("owned") and (result["mode"] != server["mode"] or result["enabled"] == changing)
                or changing and (result["enabled"] != enable or time.monotonic() >= deadline)):
            raise ModelRefused("Check provider startup in Windows and rescan.")
        return result

    def disable_cloud(self, server, deadline):
        if server["source"] != "windows-ollama":
            return False
        with self.session() as sock:
            seconds = min(90, int(deadline - time.monotonic()))
            if seconds < 2:
                return False
            request = {key: server[key] for key in ("principal", "pid", "started", "sha256")}
            request.update(operation="disable-cloud", server=server["id"], seconds=seconds)
            send_all(sock, json.dumps(request).encode() + b"\n")
            return json.loads(read_line(sock, seconds)) == {"disabled": True} and time.monotonic() < deadline

    def evidence(self, server, previous=()):
        if server["source"] not in {"windows-ollama", "windows-llama-cpp"} or len(previous) > 64:
            raise ModelRefused("Check the Windows server and worker set.")
        request = {"operation": "evidence", "server": server["id"], "pid": server["pid"], "started": server["started"],
                   "previous": [{"pid": pid, "started": start} for pid, start in previous]}
        data = json.dumps(request, separators=(",", ":")).encode() + b"\n"
        if len(data) > 4096:
            raise ModelRefused("Check the number of Windows workers.")
        with self.session() as sock:
            send_all(sock, data)
            answer = json.loads(read_line(sock, 10))
        if (not isinstance(answer, dict) or any(server[k] != answer.get(k) for k in ("principal", "pid", "started", "sha256"))
                or type(answer.get("survivor")) is not bool or not re.fullmatch("[0-9]{1,20}", answer["observed"])
                or not isinstance(answer.get("launch"), dict)):
            raise ModelRefused("The Windows server changed during review.")
        workers = answer["launch"].get("members")
        if (not isinstance(workers, list) or not 1 <= len(workers) <= 64
                or {"pid": server["pid"], "started": server["started"]} not in workers
                or any(set(row) != {"pid", "started"} or type(row["pid"]) is not int or row["pid"] <= 0
                       or not re.fullmatch("[0-9]{1,20}", row["started"]) for row in workers)):
            raise ModelRefused("The worker inventory is incomplete. Check the Windows server.")
        return answer

    def link(self, server, digest, deadline):
        """A fresh observation from this pairing. Never accept output from a previous process."""
        if (server["source"] != "windows-lmstudio" or not re.fullmatch("[0-9a-f]{64}", digest)
                or deadline <= time.monotonic()):
            return False
        request = {"operation": "link", "server": f"windows-lmstudio/{server['port']}",
                   "pid": server["pid"], "started": server["started"], "digest": digest}
        try:
            with self.session() as sock:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                sock.settimeout(remaining)
                sock.sendall(json.dumps(request).encode() + b"\n")
                data = bytearray()
                while len(data) < 90000 and time.monotonic() < deadline:
                    sock.settimeout(max(.001, deadline - time.monotonic()))
                    block = sock.recv(8192)
                    if not block:
                        return False
                    data.extend(block)
                    if data.endswith(b"\n"):
                        result = json.loads(data)
                        raw = base64.b64decode(result.pop("status"), validate=True)
                        return (result == {k: server[k] for k in ("pid", "started", "sha256", "principal")}
                                and len(raw) <= 65536 and link_disabled(raw) and time.monotonic() < deadline)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return False
        return False

    @contextmanager
    def serve(self, server, length):
        """Open one request of a stated length to one confirmed server."""
        with self.session() as sock:
            send_all(sock, json.dumps({"operation": "serve", "server": server, "length": length}).encode() + b"\n")
            value = json.loads(read_line(sock, 20))
            if value == {"error": "unavailable"}:
                raise ModelRefused("The Windows model server is closed, changed or open to the network. Check it in the helper window.")
            yield sock, helper_server(value)


class HelperRequest(HTTPConnection):
    """Collect one HTTP request, so its exact length is known before any of it is sent."""

    def __init__(self, port, open_server, check):
        super().__init__("127.0.0.1", port, timeout=420)
        self.open_server, self.check = open_server, check
        self.pending = bytearray()
        self.stack = ExitStack()
        self.sock = self  # http.client asks only whether a connection exists before it sends.
        self.on_connect = None
        self.sent = False

    def settimeout(self, seconds):
        self.reply_seconds = seconds

    def send(self, data):
        self.pending += data
        if self.sent or len(self.pending) > REQUEST_LIMIT:
            raise ModelRefused("The request is larger than the 2 MiB limit.")

    def getresponse(self):
        self.sent = True
        sock, identity = self.stack.enter_context(self.open_server(len(self.pending)))
        # The helper has checked the program and its connection. HCM checks the approval before any private byte leaves.
        self.check(identity)
        if self.on_connect:
            self.on_connect(sock)
        try:
            send_all(sock, bytes(self.pending))
        except UploadStalled as error:
            self.stack.__exit__(type(error), error, error.__traceback__)
            raise
        sock.settimeout(getattr(self, "reply_seconds", 420))
        self.sock = sock
        return super().getresponse()

    def close(self):
        # http.client calls this as soon as the headers arrive, while the reply is still being read.
        self.sock = None
        super().close()

    def finish(self):
        self.close()
        self.stack.close()


class WindowsVendorModel(VendorModel):
    """Use one confirmed server through the paired Windows helper."""

    SOURCES = {"windows-lmstudio"}

    def __init__(self, source, port, model, secret, helper, *, expected=None):
        if (source not in self.SOURCES or type(port) is not int or not 0 < port < 65536
                or not MODEL.fullmatch(model) or not valid_vendor_token(secret)):
            raise ModelRefused("Choose a supported Windows source, model and API token.")
        self.source, self.port, self.model, self.secret, self.helper = source, port, model, secret, helper
        self.identity = expected and expected["identity"]
        self.instance = self.probe()
        if expected is not None and self.approval() != expected:
            raise ApprovalChanged("The approved Windows program or loaded model changed. Review Local model access again.")

    def approval(self):
        return {"nativePort": self.port, "model": self.model, "instance": self.instance, "identity": self.identity}

    def close(self):
        pass

    def check(self, found):
        # A restarted server is the same approval. A different program, place or port is not.
        durable = {key: found[key] for key in ("source", "path", "sha256", "port")}
        if durable["source"] != self.source or durable["port"] != self.port:
            raise ModelRefused("The Windows helper opened a different server. Close its window and open it again.")
        if self.identity is None:
            self.identity = durable
        if durable != self.identity:
            raise ApprovalChanged("The approved Windows program changed. Review Local model access again.")

    @contextmanager
    def transport(self):
        client = HelperRequest(self.port, lambda length: self.helper.serve(f"{self.source}/{self.port}", length), self.check)
        try:
            yield client
        finally:
            client.finish()


class HelperControl:
    """Lets the owner's private root terminal use the connection that the service holds. Nobody else can."""

    def __init__(self, path, helper, remember, forget):
        self.path, self.helper, self.remember, self.forget = path, helper, remember, forget
        self.path.unlink(missing_ok=True)
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(str(path))
        os.chmod(path, 0o600)
        self.listener.listen(4)
        threading.Thread(target=self.accept, daemon=True).start()

    def close(self):
        try:
            self.listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.listener.close()
        self.path.unlink(missing_ok=True)

    def accept(self):
        while True:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(client,), daemon=True).start()

    def handle(self, client):
        with client:
            try:
                _, uid, _ = struct.unpack("3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if uid != os.geteuid():
                    return
                request = json.loads(read_line(client, 10))
                operation = request.pop("operation")
                if operation == "serve":
                    with self.helper.serve(request["server"], request["length"]) as (helper, identity):
                        client.sendall(json.dumps({"result": identity}).encode() + b"\n")
                        self.carry(client, helper, request["length"])
                    return
                if operation == "pair":
                    self.helper.hold(request["code"], seconds=HELPER_WAIT)
                elif operation == "unpair":
                    self.forget()
                elif operation == "owned-startups":
                    client.sendall(json.dumps({"result": self.helper.owned_startups()}).encode() + b"\n")
                    return
                elif operation == "provider-startup":
                    result = self.helper.startup(**request)
                    client.sendall(json.dumps({"result": result}).encode() + b"\n")
                    return
                elif operation == "disable-cloud":
                    result = self.helper.disable_cloud(request["server"], request["deadline"])
                    client.sendall(json.dumps({"result": result}).encode() + b"\n")
                    return
                elif operation == "evidence":
                    result = self.helper.evidence(request["server"], request["previous"])
                    client.sendall(json.dumps({"result": result}).encode() + b"\n")
                    return
                elif operation == "link":
                    result = self.helper.link(request["server"], request["digest"], min(time.monotonic() + 10, request["deadline"]))
                    client.sendall(json.dumps({"result": result}).encode() + b"\n")
                    return
                elif operation == "report":
                    client.sendall(json.dumps({"result": self.helper.report(request["ports"])}).encode() + b"\n")
                    return
                elif operation != "state":
                    raise ModelRefused("Unknown helper operation.")
                state = self.helper.state()
                if state == "connected":
                    self.remember()
                client.sendall(json.dumps({"result": state}).encode() + b"\n")
            except (OSError, ValueError, KeyError, TypeError) as error:
                kind = "closed" if isinstance(error, HelperClosed) else "refused"
                text = str(error) if isinstance(error, ModelRefused) else "The Windows helper connection failed. Try again."
                try:
                    client.sendall(json.dumps({"error": kind, "message": text}).encode() + b"\n")
                except OSError:
                    pass

    @staticmethod
    def carry(client, helper, length):
        client.settimeout(STALL_SECONDS)
        while length:
            block = client.recv(min(65536, length))
            if not block:
                return
            length -= len(block)
            send_all(helper, block)
        helper.settimeout(420)
        while block := helper.recv(65536):
            client.sendall(block)


class HelperClient:
    """The same operations as WindowsHelper, from the private terminal."""

    def __init__(self, path):
        self.path = path

    @contextmanager
    def ask(self, operation, seconds=40, **fields):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(seconds)
            try:
                sock.connect(str(self.path))
            except OSError as error:
                raise HelperClosed("The protected service is not ready for the Windows helper. Check Managed Hermes.") from error
            sock.sendall(json.dumps({"operation": operation, **fields}).encode() + b"\n")
            answer = json.loads(read_line(sock, seconds))
            if "error" in answer:
                raise (HelperClosed if answer["error"] == "closed" else ModelRefused)(answer["message"])
            yield sock, answer["result"]

    def simple(self, operation, **fields):
        with self.ask(operation, **fields) as (_, result):
            return result

    def state(self):
        return self.simple("state")

    def pair(self, code):
        return self.simple("pair", code=code)

    def unpair(self):
        return self.simple("unpair")

    def owned_startups(self):
        return self.simple("owned-startups")

    def startup(self, server, key, **change):
        with self.ask("provider-startup", seconds=100, server=server, key=key, **change) as (_, result):
            return result

    def disable_cloud(self, server, deadline):
        try:
            with self.ask("disable-cloud", seconds=96, server=server, deadline=deadline) as (_, result):
                return result is True
        except (OSError, ValueError):
            return False

    def evidence(self, server, previous=()):
        return self.simple("evidence", server=server, previous=previous)

    def link(self, server, digest, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        with self.ask("link", seconds=remaining, server=server, digest=digest, deadline=deadline) as (_, result):
            return result is True and time.monotonic() < deadline

    def report(self, ports=()):
        return self.simple("report", ports=sorted(ports))

    @contextmanager
    def serve(self, server, length):
        with self.ask("serve", server=server, length=length) as (sock, identity):
            yield sock, helper_server(identity)
