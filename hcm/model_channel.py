"""Bounded OpenAI-compatible requests over a per-environment model channel."""
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import select
import sys
import time

from hcm.managed_files import body_size
from hcm.vendor_model import DISCOVERY_LIMIT, ApprovalChanged, ModelRefused


REQUEST_LIMIT = 2 * 1024**2
RESPONSE_LIMIT = 32 * 1024**2
CHUNK = 64 * 1024
IMAGE = re.compile(r"data:image/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=]+\Z")
CHAT_FIELDS = {
    "model", "messages", "stream", "stream_options", "max_tokens", "max_completion_tokens", "temperature",
    "top_p", "top_k", "seed", "stop", "frequency_penalty", "presence_penalty", "repeat_penalty", "tools",
    "tool_choice", "parallel_tool_calls", "response_format", "reasoning_effort",
}
EMBEDDING_FIELDS = {"model", "input", "encoding_format", "dimensions"}
ROUTES = {("GET", "/v1/models"), ("POST", "/v1/chat/completions"), ("POST", "/v1/embeddings")}


# Only an explicit server grant may accept an arbitrary model. Missing
# legacy evidence must never promote a single-model grant.
SERVER_GRANT = object()


def eligible_id(value):
    return (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/@:-]{0,255}", value)
            and ".." not in value and "://" not in value and "//" not in value)


def restrict_request(method, path, headers, source, model):
    if (method, path) not in ROUTES:
        raise ModelRefused("Unsupported model operation. Check the client request format against the supported model API before resubmitting.")
    if method == "GET":
        if headers.get_all("Transfer-Encoding") or headers.get_all("Content-Length", []) not in ([], ["0"]):
            raise ModelRefused("Model discovery does not take a request body. Check the client request format against the supported model API before resubmitting.")
        return None
    if headers.get_all("Content-Type") != ["application/json"]:
        raise ModelRefused("Model requests require JSON. Check the client request format against the supported model API before resubmitting.")
    length = body_size(headers, REQUEST_LIMIT)
    raw = source.read(length)
    if len(raw) != length:
        raise ModelRefused("The model request ended early. Check the client request format against the supported model API before resubmitting.")
    body = json.loads(raw)
    selected = body.get("model") if isinstance(body, dict) else None
    if model is SERVER_GRANT:
        if not eligible_id(selected):
            raise ModelRefused("Choose a model ID from this server in Hermes.")
    elif not isinstance(model, str) or selected != model:
        raise ModelRefused("This connection serves only the verified model. Check the client request format against the supported model API before resubmitting.")
    allowed = CHAT_FIELDS if path == "/v1/chat/completions" else EMBEDDING_FIELDS
    if "options" in body:
        raise ModelRefused("Remove per-request options such as num_ctx. Check the server window and set a compatible context budget in Hermes.")
    if body.keys() - allowed:
        raise ModelRefused("The model request contains an unsupported option. Check the client request format against the supported model API before resubmitting.")
    if path == "/v1/chat/completions":
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            raise ModelRefused("A chat request must provide messages. Check the client request format against the supported model API before resubmitting.")
        for message in messages:
            normalize_reasoning(message)
            verify_message(message)
        tools = body.get("tools", [])
        if not isinstance(tools, list) or any(
            not isinstance(tool, dict) or tool.get("type") != "function" or
            set(tool) != {"type", "function"} or not isinstance(tool["function"], dict)
            for tool in tools
        ):
            raise ModelRefused("Only client-side function declarations are supported. Check the client request format against the supported model API before resubmitting.")
    return json.dumps(body, allow_nan=False).encode("utf-8")


def normalize_reasoning(message):
    """Hermes may replay assistant reasoning under both names on loopback routes."""
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return
    for field in ("reasoning", "reasoning_content"):
        if not isinstance(message.get(field), (str, type(None))):
            raise ModelRefused("Assistant reasoning must be text or null. Check the client request format before resubmitting.")
    reasoning = message.pop("reasoning", None)
    if reasoning is not None and message.get("reasoning_content") is None:
        message["reasoning_content"] = reasoning


def verify_message(message):
    if not isinstance(message, dict) or message.get("role") not in ("system", "developer", "user", "assistant", "tool"):
        raise ModelRefused("Unexpected chat message. Check the client request format against the supported model API before resubmitting.")
    if set(message) - {"role", "content", "name", "tool_calls", "tool_call_id", "reasoning_content"}:
        raise ModelRefused("Unexpected chat message fields. Check the client request format against the supported model API before resubmitting.")
    content = message.get("content")
    if content is None or isinstance(content, str):
        return
    if not isinstance(content, list):
        raise ModelRefused("Unexpected chat message content. Check the client request format against the supported model API before resubmitting.")
    for part in content:
        if not isinstance(part, dict):
            raise ModelRefused("Unexpected chat content part. Check the client request format against the supported model API before resubmitting.")
        if part.get("type") == "text" and set(part) == {"type", "text"} and isinstance(part["text"], str):
            continue
        if part.get("type") == "image_url" and set(part) == {"type", "image_url"}:
            image = part["image_url"]
            if (isinstance(image, dict) and not image.keys() - {"url", "detail"}
                    and isinstance(image.get("url"), str) and IMAGE.fullmatch(image["url"])):
                continue
        raise ModelRefused("Model media must be an inline image. Check the client request format against the supported model API before resubmitting.")


class Completion:
    """Watch a forwarded chat response for generated tokens and a normal finish. Never keep its text."""
    LIMIT = 1024 * 1024

    def __init__(self, stream):
        self.stream = stream
        self.pending = bytearray()
        self.generated = self.finished = False

    def feed(self, block):
        if self.pending is None:
            return
        self.pending += block
        if self.stream:
            *lines, rest = self.pending.split(b"\n")
            self.pending = bytearray(rest)
            for line in lines:
                self.event(line)
        if len(self.pending) > self.LIMIT:
            self.pending = None

    def event(self, line):
        if not line.startswith(b"data:"):
            return
        data = line[5:].strip()
        if data == b"[DONE]":
            self.finished = True
        else:
            self.inspect(data)

    def inspect(self, data):
        try:
            choices = json.loads(data)["choices"]
            for choice in choices:
                message = choice.get("delta") or choice.get("message") or {}
                self.generated |= any(bool(message.get(name)) for name in
                                      ("content", "reasoning_content", "reasoning", "tool_calls"))
                self.finished |= bool(choice.get("finish_reason"))
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            pass  # Observation must never change what the client receives.

    def close(self):
        if self.pending:
            (self.event if self.stream else self.inspect)(bytes(self.pending))
        self.pending = None

    @property
    def verified(self):
        return self.generated and self.finished


class ModelHandler(BaseHTTPRequestHandler):
    """The deployment supplies a channel already bound to a verified process."""

    def log_message(self, *_):
        pass

    def fixed_error(self, code, message):
        value = json.dumps({"error": {"message": message}}).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(value)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(value)

    def refuse(self, code, message, error):
        self.close_connection = True
        started = getattr(self, "started_response", False)
        stage = "validation" if code == 400 else "forwarding"
        # Only validation refusals are fixed client-facing text. Never log vendor details.
        detail = message if isinstance(error, ModelRefused) else type(error).__name__
        print(f"Model channel {stage} refusal {code} (started={started}): {detail}", file=sys.stderr)
        if not started:
            self.fixed_error(code, message)

    def dispatch(self):
        try:
            # BaseHTTPRequestHandler normalises leading double slashes.
            if self.requestline.split()[1] != self.path:
                raise ModelRefused("Use the exact model API path with one leading slash.")
            model = self.server.model
            payload = restrict_request(self.command, self.path, self.headers, self.rfile, model)
        except ModelRefused as error:
            return self.refuse(400, str(error), error)
        except (HTTPException, OSError, ValueError, RuntimeError) as error:
            return self.refuse(400, "Invalid model request. Send valid JSON with one Content-Length of at most 2 MiB.", error)
        try:
            with self.server.model_channel() as channel:
                inspect = getattr(getattr(self.server, "target", None), "permitted_models", None)
                self.allowed_models = inspect() if inspect else None
                if self.allowed_models is not None and payload and json.loads(payload)["model"] not in self.allowed_models:
                    raise ModelRefused("Choose a local model listed by this approved server.")
                channel.request(self.command, self.path, payload, self.server.model_headers)
                with channel.getresponse() as response:
                    self.deliver(model, response)
        except ApprovalChanged as error:
            self.refuse(422, "The model approval changed. Review the server and loaded model in Models before retrying.", error)
        except (HTTPException, OSError, ValueError, RuntimeError) as error:
            self.refuse(503, "The selected model route is blocked or unavailable. Check the approved server and loaded model in Models.", error)

    def deliver(self, model, response):
        if response.status != 200:
            raise ModelRefused("The model service did not complete the approved operation. Check the selected model and local API in Models before repeating the request.")
        mime = response.headers.get_content_type()
        if mime not in {"application/json", "text/event-stream"}:
            raise ModelRefused("Unexpected model response type. Check the selected model and local API in Models before repeating the request.")
        if self.command == "GET":
            raw = response.read(DISCOVERY_LIMIT + 1)
            if len(raw) > DISCOVERY_LIMIT:
                raise ModelRefused("The server listing is too large. Reduce its inventory and rescan.")
            data = json.loads(raw)
            if not isinstance(data, dict) or not isinstance(data.get("data"), list):
                raise ModelRefused("The model service did not identify the verified model. Check the selected model and local API in Models before repeating the request.")
            names = dict.fromkeys(row["id"] for row in data["data"]
                                  if isinstance(row, dict) and eligible_id(row.get("id")))
            if self.allowed_models is not None:
                names = [name for name in names if name in self.allowed_models]
            if model is not SERVER_GRANT:
                if model not in names:
                    raise ModelRefused("The verified model is unavailable. Check the selected model and local API in Models before repeating the request.")
                names = [model]
            payload = json.dumps({"object": "list", "data": [{"id": name, "object": "model"} for name in names]}).encode()
            if len(payload) > DISCOVERY_LIMIT:
                raise ModelRefused("The server listing is too large. Reduce its inventory and rescan.")
            self.start_response("application/json", len(payload))
            self.wfile.write(payload)
            return
        self.start_response(mime)
        record = getattr(self.server, "record_generation", None)
        completion = Completion(mime == "text/event-stream") if record else None
        remaining = RESPONSE_LIMIT
        while True:
            block = response.read1(min(CHUNK, remaining + 1))
            if len(block) > remaining:
                raise ModelRefused("Model response limit exceeded. Reduce the requested output length and try again.")
            if completion:
                # Record before forwarding the final event. A client may disconnect as soon as it arrives.
                completion.feed(block) if block else completion.close()
                if completion.verified:
                    record()
                    completion = None
            if not block:
                return
            self.wfile.write(block)
            remaining -= len(block)

    def start_response(self, mime, size=None):
        self.started_response = True
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        if size is not None:
            self.send_header("Content-Length", str(size))
        self.end_headers()

    do_GET = dispatch
    do_POST = dispatch


def tcp_entry(address):
    # The kernel renders IPv4 addresses in host byte order in /proc/net/tcp.
    host, port = address
    if host != "127.0.0.1":
        raise ModelRefused("The model endpoint is outside Linux loopback. Check that the approved process alone listens on the local IPv4 loopback port before reconnecting.")
    return f"0100007F:{port:04X}"


class VerifiedLoopback:
    """Bind an approved Linux model process to the exact accepted TCP connection."""

    def __init__(self, pid, executable, port, *, exclusive=False, binary=None):
        if type(pid) is not int or pid < 2 or type(port) is not int or not 0 < port < 65536:
            raise ModelRefused("Invalid model process identity. Verify the original model executable and approve a fresh connection in Models.")
        self.process = Path("/proc") / str(pid)
        self.executable = Path(executable)
        if not self.executable.is_absolute():
            raise ModelRefused("The model executable must be a verified absolute path. Verify the original model executable and approve a fresh connection in Models.")
        self.port = port
        self.exclusive = exclusive
        if binary is None:
            status = self.executable.stat()
            binary = status.st_dev, status.st_ino
        self.binary = binary
        self.start = self.process_start()
        self.pidfd = os.pidfd_open(pid)
        try:
            self.verify()
            if self.exclusive:
                self.verify_binding()
        except BaseException:
            self.close()
            raise

    def process_start(self):
        # The command name can itself contain spaces or parentheses.
        return self.process.joinpath("stat").read_text().rsplit(")", 1)[-1].split()[19]

    def verify(self):
        if self.pidfd is None:
            raise ModelRefused("The verified model connection has been closed. Verify the original model executable and approve a fresh connection in Models.")
        executable = self.process.joinpath("exe").stat()
        state = select.poll()
        state.register(self.pidfd, select.POLLIN)
        if (state.poll(0) or self.process_start() != self.start
                or (executable.st_dev, executable.st_ino) != self.binary):
            raise ModelRefused("The verified model process changed. Verify the original model executable and approve a fresh connection in Models.")

    def close(self):
        if self.pidfd is not None:
            os.close(self.pidfd)
            self.pidfd = None

    def owned_sockets(self):
        for handle in self.process.joinpath("fd").iterdir():
            try:
                yield os.readlink(handle)
            except FileNotFoundError:
                continue

    def verify_binding(self):
        self.verify()
        if not os.path.samefile(self.process / "ns/net", "/proc/self/ns/net"):
            raise ModelRefused("The model is outside the protected Linux network namespace. Check that the approved process alone listens on the local IPv4 loopback port before reconnecting.")
        expected = tcp_entry(("127.0.0.1", self.port))
        listeners = []
        for family in ("tcp", "tcp6"):
            try:
                table = (self.process / "net" / family).open()
            except FileNotFoundError:
                if family != "tcp6":
                    raise
                # IPv4-only kernels omit tcp6. A vanished process is still fatal.
                self.verify()
                continue
            with table as records:
                next(records)
                for line in records:
                    row = line.split()
                    if row[3] == "0A" and row[1].endswith(f":{self.port:04X}"):
                        listeners.append((family, row[1], f"socket:[{row[9]}]"))
        if (len(listeners) != 1 or listeners[0][:2] != ("tcp", expected)
                or listeners[0][2] not in self.owned_sockets()):
            raise ModelRefused("The model must own the only listener on its port and bind to IPv4 loopback. Check that the approved process alone listens on the local IPv4 loopback port before reconnecting.")
        self.verify()

    def verify_connection(self, sock):
        local = tcp_entry(sock.getpeername())
        remote = tcp_entry(sock.getsockname())
        if local != tcp_entry(("127.0.0.1", self.port)):
            raise ModelRefused("The approved model address changed. Verify the original model executable and approve a fresh connection in Models.")
        limit = time.monotonic() + 1.5
        while time.monotonic() < limit:
            self.verify()
            inodes = set()
            with Path("/proc/net/tcp").open() as sockets:
                next(sockets)
                for line in sockets:
                    row = line.split()
                    if row[1:4] == [local, remote, "01"]:
                        inodes.add(f"socket:[{row[9]}]")
            if inodes.intersection(self.owned_sockets()):
                if self.exclusive:
                    self.verify_binding()
                else:
                    self.verify()
                return
            time.sleep(0.025)
        raise ModelRefused("The connected socket is outside the verified model process. Check that the approved process alone listens on the local IPv4 loopback port before reconnecting.")

    @contextmanager
    def connection(self):
        # Connect explicitly before the HTTP transport may send a request.
        client = HTTPConnection("127.0.0.1", self.port, timeout=420)
        try:
            if self.exclusive:
                self.verify_binding()
            else:
                self.verify()
            client.connect()
            self.verify_connection(client.sock)
            yield client
        finally:
            client.close()
