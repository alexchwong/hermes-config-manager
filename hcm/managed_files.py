"""Owner File Browser transport over the protected service's Unix socket."""
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
import hmac
import io
import json
import os
from pathlib import Path
import secrets
import socket
from socketserver import ThreadingMixIn, UnixStreamServer
import stat
import struct
import threading
import time
from urllib.parse import parse_qs, quote, urlsplit

from hcm.store_files import MAX_UPLOAD, FileRequestError


CONTROL_SOCKET = Path("/run/hermes-config-manager/files.sock")
TOKEN_FILE = "managed-files.key"
STORES = {"library", "safe"}
TICKET_LIFETIME = 120
CHUNK_SIZE = 64 * 1024


def peer(sock):
    credentials = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", credentials)[1]


def secret_header(headers, name):
    value = headers.get_all(name, [])
    if len(value) == 1 and len(value[0]) == 43 and value[0].isascii():
        return value[0]
    return ""


def file_request(method, target):
    route = urlsplit(target)
    allowed = {"GET": {"/status", "/list", "/preview", "/download"}, "POST": {"/review", "/upload"}}
    if (not target.startswith("/") or route.scheme or route.netloc or route.fragment
            or route.path not in allowed.get(method, ())):
        raise ValueError("Unknown file operation. Reopen the File Browser and select the file again.")
    fields = parse_qs(route.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
    if set(fields) != {"store", "path"} or any(len(item) != 1 for item in fields.values()):
        raise ValueError("Choose a store and path.")
    store, relative = fields["store"][0], fields["path"][0]
    if store not in STORES:
        raise ValueError("Choose a known store.")
    return route.path, store, relative


def body_size(headers, maximum):
    lengths = headers.get_all("Content-Length", [])
    if (headers.get_all("Transfer-Encoding") or len(lengths) != 1
            or not lengths[0].isascii() or not lengths[0].isdecimal() or len(lengths[0]) > 10):
        raise ValueError("Expected one bounded request body. Reopen the File Browser and select the file again.")
    length = int(lengths[0])
    if length > maximum:
        raise FileRequestError(f"This file exceeds the upload limit. Choose a file of at most {MAX_UPLOAD // 1024**2} MiB or split it first.")
    return length


def stream(source, target, length):
    while length:
        block = source.read(min(CHUNK_SIZE, length))
        if not block:
            raise OSError("File transfer interrupted. Check the destination before starting another transfer.")
        target.write(block)
        length -= len(block)


class UnixConnection(HTTPConnection):
    def __init__(self, path, owner):
        super().__init__("hcm-files", timeout=30)
        self.path = path
        self.owner = owner

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.sock.settimeout(self.timeout)
            self.sock.connect(str(self.path))
            if peer(self.sock) != self.owner:
                raise OSError("Invalid file service identity. Open HCM as the original owner and verify protected service setup in Agents.")
        except OSError:
            self.close()
            raise


class RequestBody:
    def __init__(self, source, length):
        self.source = source
        self.remaining = length

    def read(self, size):
        if self.remaining == 0:
            return b""
        block = self.source.read(min(size, self.remaining))
        if not block:
            raise OSError("Upload interrupted. Check the destination before starting another transfer.")
        self.remaining -= len(block)
        return block


def owner_token(state):
    path = state / TOKEN_FILE
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as token:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size != 43):
            raise PermissionError("Private file service credentials are unavailable. Open HCM as the original owner and verify protected service setup in Agents.")
        return token.read(43).decode("ascii")


class FileClient:
    def __init__(self, state, path=CONTROL_SOCKET, service_uid=0):
        self.state = state
        self.path = path
        self.service_uid = service_uid

    @contextmanager
    def request(self, method, target, session, approval="", body=None, length=None):
        headers = {"X-HCM-Service-Key": owner_token(self.state), "X-HCM-Session": session}
        if length is not None:
            headers["Content-Length"] = str(length)
        if approval:
            headers["X-HCM-Upload-Approval"] = approval
        with_connection = UnixConnection(self.path, self.service_uid)
        try:
            with_connection.request(method, target, RequestBody(body, length) if body is not None else None, headers)
            with with_connection.getresponse() as response:
                yield response
        finally:
            with_connection.close()


class FileBroker(ThreadingMixIn, UnixStreamServer):
    """Separately authenticated file operations on two deployment-supplied roots."""

    daemon_threads = True

    def __init__(self, path, owner, token, stores, preflight, quiesce, file_owner, status=None, supervise=None):
        if owner <= 0 or len(token) != 43 or not token.isascii() or set(stores) != STORES:
            raise ValueError("Invalid file service configuration. Open HCM as the original owner and verify protected service setup in Agents.")
        self.path = path
        self.owner = owner
        self.token = token
        self.stores = stores
        self.preflight = preflight
        self.quiesce = quiesce
        self.file_owner = file_owner
        self.status = status
        self.supervise = supervise
        self.next_check = 0.0
        self.tickets = {}
        self.lock = threading.RLock()
        self.active = set()
        self.active_lock = threading.Lock()
        self.revoked = threading.Event()
        self.connections = threading.BoundedSemaphore(8)
        self.bound_identity = None
        super().__init__(str(path), FileHandler)
        info = path.lstat()
        self.bound_identity = info.st_dev, info.st_ino
        path.chmod(0o666)

    def revoke(self):
        self.revoked.set()
        with self.active_lock:
            for connection in self.active:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        self.tickets.clear()

    def process_request(self, request, client_address):
        if not self.connections.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.connections.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            with self.active_lock:
                self.active.add(request)
            super().process_request_thread(request, client_address)
        finally:
            with self.active_lock:
                self.active.discard(request)
            self.connections.release()

    def server_close(self):
        super().server_close()
        try:
            info = self.path.lstat()
            if self.bound_identity == (info.st_dev, info.st_ino):
                self.path.unlink()
        except FileNotFoundError:
            pass

    def handle_error(self, request, client_address):
        # Handler exceptions can contain user-controlled paths.
        pass

    def service_actions(self):
        now = time.monotonic()
        if self.supervise is not None and now >= self.next_check:
            self.next_check = now + 5
            try:
                self.supervise()
            except (OSError, RuntimeError, ValueError):
                # Leave the last complete copy available. Status checks
                # report that freshness could not be established.
                pass


class FileHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def log_message(self, *_):
        pass

    def finish_headers(self, status, size, mime):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")

    def reply(self, status, value):
        payload = json.dumps(value).encode("utf-8")
        self.finish_headers(status, len(payload), "application/json")
        self.end_headers()
        self.wfile.write(payload)

    def handle_file(self):
        service = self.server
        session = secret_header(self.headers, "X-HCM-Session")
        if (peer(self.connection) != service.owner or not session
                or not hmac.compare_digest(secret_header(self.headers, "X-HCM-Service-Key"), service.token)):
            self.reply(403, {"error": "Owner authorisation is required. Open HCM as the original owner and verify protected service setup in Agents."})
            return
        try:
            operation, store, relative = file_request(self.command, self.path)
            source = self.rfile
            if operation == "/upload":
                length = body_size(self.headers, MAX_UPLOAD)
                if length <= CHUNK_SIZE:
                    # Consume a bounded, in-flight body before an early refusal.
                    # Closing a Unix socket with unread payload can reset the reply.
                    source = io.BytesIO(self.rfile.read(length))
            if operation == "/status":
                if relative or service.status is None:
                    raise ValueError("Runtime evidence is unavailable. Stop transfers and review the protected environment in Agents before continuing.")
                self.reply(200, service.status())
                return
            if service.revoked.is_set():
                raise PermissionError("The managed boundary requires review. Stop transfers and review the protected environment in Agents before continuing.")
            service.preflight(store)
            files = service.stores[store]
            if operation == "/list":
                self.reply(200, {"entries": files.list(relative)})
            elif operation == "/preview":
                self.reply(200, {"markdown": files.preview(relative)})
            elif operation == "/download":
                with files.download(relative) as (source, size):
                    if size > MAX_UPLOAD:
                        raise FileRequestError(f"This file exceeds the download limit. Split the source into files of at most {MAX_UPLOAD // 1024**2} MiB using an approved method.")
                    self.finish_headers(200, size, "application/octet-stream")
                    self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(relative.rsplit("/", 1)[-1], safe=""))
                    self.end_headers()
                    try:
                        stream(source, self.wfile, size)
                    except OSError:
                        self.close_connection = True
            else:
                self.upload(operation, store, relative, session, files, source)
        except FileRequestError as error:
            self.reply(409, {"error": str(error)})
        except (OSError, RuntimeError, ValueError):
            self.reply(409, {"error": "The file operation was refused. Check the protected environment in Agents and reopen the store before retrying."})

    def upload(self, operation, store, relative, session, files, source):
        service = self.server
        now = time.monotonic()
        with service.lock:
            if operation == "/review":
                if body_size(self.headers, 0) != 0:
                    raise ValueError("Unexpected review body. Reopen the File Browser and select the file again.")
                if len(service.tickets) >= 64:
                    service.tickets = {key: ticket for key, ticket in service.tickets.items() if ticket[0] > now}
                    if len(service.tickets) >= 64:
                        raise FileRequestError(f"Too many pending uploads. Complete pending uploads or wait {TICKET_LIFETIME} seconds for approvals to expire.")
                identity = files.review_upload(relative)
                code = secrets.token_urlsafe(32)
                service.tickets[code] = (now + TICKET_LIFETIME, session, store, relative, identity)
                self.reply(200, {"approval": code, "overwrite": identity[2] is not None})
                return
            length = body_size(self.headers, MAX_UPLOAD)
            code = secret_header(self.headers, "X-HCM-Upload-Approval")
            ticket = service.tickets.pop(code, None)
            if not ticket or ticket[0] <= now or ticket[1:4] != (session, store, relative):
                raise FileRequestError(f"Expired or changed upload approval. Review the destination again and complete the upload within {TICKET_LIFETIME} seconds.")
        with files.stage_upload(source, length) as staged, service.lock:
            if ticket[0] <= time.monotonic():
                raise FileRequestError(f"The upload approval expired before the transfer finished. Split the file into smaller parts and complete each transfer within {TICKET_LIFETIME} seconds.")
            # Stop concurrent runtime writers only after a complete bounded transfer.
            with service.quiesce(store):
                service.preflight(store)
                if service.revoked.is_set():
                    raise PermissionError("The managed boundary changed during upload. Stop transfers and review the protected environment in Agents before continuing.")
                files.commit_upload(relative, staged, ticket[4], service.file_owner)
        self.reply(200, {"uploaded": True})

    def do_GET(self):
        self.handle_file()

    def do_POST(self):
        self.handle_file()
