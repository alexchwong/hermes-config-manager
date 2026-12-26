"""Owner File Browser transport over the protected service's Unix socket."""
from contextlib import ExitStack, contextmanager, nullcontext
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

from hcm.publication import signature
from hcm.store_files import MoveDeadline, MAX_ARCHIVE, MAX_UPLOAD, FileCommitUncertain, FileConflict, FileRequestError, UploadReviewRequired, components


CONTROL_SOCKET = Path("/run/hermes-config-manager/files.sock")
TOKEN_FILE = "managed-files.key"
STORES = {"library", "safe", "imports"}
TICKET_LIFETIME = 120
CHUNK_SIZE = 64 * 1024
MAX_MOVE = 256 * 1024
BODY_LIMITS = {"/upload": MAX_UPLOAD, "/move": MAX_MOVE, "/archive": MAX_MOVE, "/delete": MAX_MOVE, "/folder": 2048}
MOVE_CAPABILITIES = ("move-v1", "txt-preview", "write-results-v1", "download-source-v1", "archive-v1", "delete-v1")


class FileServiceUnavailable(OSError):
    """The request could not be submitted to the protected service."""


def unique_dict(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise FileRequestError("The file request contains a repeated field. Refresh the explorer and try again.")
    return result


def read_selection(source, length, *, move):
    raw = source.read(length)
    if len(raw) != length:
        raise FileRequestError("The request was interrupted before submission. Refresh and select the entries again.")
    operation = json.loads(raw, object_pairs_hook=unique_dict)
    fields = {"folderRef", "items"} if move else {"items"}
    if not isinstance(operation, dict) or set(operation) != fields:
        raise FileRequestError("Select files or folders in this store.")
    items = operation["items"]
    if not isinstance(items, list) or not 1 <= len(items) <= 100:
        raise FileRequestError("Select between 1 and 100 entries per request.")
    for entry in items:
        if (not isinstance(entry, dict) or set(entry) != {"path", "sourceRef"}
                or not components(entry["path"])
                or not isinstance(entry["sourceRef"], str) or len(entry["sourceRef"]) != 64):
            raise FileRequestError("Invalid source selection. Refresh and select the entries again.")
    if move and (not isinstance(operation["folderRef"], str) or len(operation["folderRef"]) != 64):
        raise FileRequestError("Select the destination again before moving.")
    paths = {entry["path"] for entry in items}
    if len(paths) != len(items):
        raise FileRequestError("Select each entry only once.")
    for source_path in paths:
        parts = components(source_path)
        if any("/".join(parts[:index]) in paths for index in range(1, len(parts))):
            raise FileRequestError("Select the folder or its contents, not both.")
    return operation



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
    allowed = {"GET": {"/status", "/provider-startup", "/list", "/preview", "/download", "/folder-zip"}, "POST": {"/review", *BODY_LIMITS}}
    if (not target.startswith("/") or route.scheme or route.netloc or route.fragment
            or route.path not in allowed.get(method, ())):
        raise ValueError("Unknown file operation. Reopen the File Browser and select the file again.")
    fields = parse_qs(route.query, keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=2)
    if set(fields) != {"store", "path"} or any(len(item) != 1 for item in fields.values()):
        raise ValueError("Choose a store and path.")
    store, relative = fields["store"][0], fields["path"][0]
    if store not in STORES:
        raise ValueError("Choose a known store.")
    if relative and route.path in ("/archive", "/delete"):
        raise ValueError("Select files or folders without a destination.")
    return route.path, store, relative


def body_size(headers, maximum):
    lengths = headers.get_all("Content-Length", [])
    if (headers.get_all("Transfer-Encoding") or len(lengths) != 1
            or not lengths[0].isascii() or not lengths[0].isdecimal() or len(lengths[0]) > 10):
        raise ValueError("Expected one bounded request body. Reopen the File Browser and select the file again.")
    length = int(lengths[0])
    if length > maximum:
        if maximum == MAX_MOVE:
            raise FileRequestError("The request is too large. Select a smaller group.")
        raise FileRequestError(f"This file exceeds the upload limit. Choose a file of at most {MAX_UPLOAD // 1024**2} MiB or split it first.")
    return length


def stream(source, target, length, *, expected=None):
    while length:
        block = source.read(min(CHUNK_SIZE, length))
        if not block:
            raise OSError("File transfer interrupted. Check the destination before starting another transfer.")
        length -= len(block)
        # Withhold the last block so a changed file cannot pass Content-Length.
        if not length and expected is not None and signature(os.fstat(source.fileno())) != expected:
            raise OSError("The file changed during download.")
        target.write(block)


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
        try:
            credential = owner_token(self.state)
        except (OSError, ValueError) as error:
            raise FileServiceUnavailable from error
        headers = {"X-HCM-Service-Key": credential, "X-HCM-Session": session}
        if length is not None:
            headers["Content-Length"] = str(length)
        if approval:
            headers["X-HCM-Upload-Approval"] = approval
        with_connection = UnixConnection(self.path, self.service_uid)
        try:
            try:
                with_connection.connect()
            except (OSError, ValueError) as error:
                raise FileServiceUnavailable from error
            with_connection.request(method, target, RequestBody(body, length) if body is not None else None, headers)
            with with_connection.getresponse() as response:
                yield response
        finally:
            with_connection.close()


class FileBroker(ThreadingMixIn, UnixStreamServer):
    """Separately authenticated file operations on two deployment-supplied roots."""

    daemon_threads = True

    def __init__(self, path, owner, token, stores, preflight, quiesce, file_owner,
                 status=None, supervise=None, mutation_lock=None, reserved=None, gated=None, lifecycle=None,
                 transfer_lock=nullcontext, provider_startup=None):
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
        self.provider_startup = provider_startup
        self.supervise = supervise
        self.next_check = 0.0
        self.tickets = {}
        self.lock = mutation_lock if mutation_lock is not None else threading.RLock()
        self.reserved = reserved or (lambda _: {"default"})
        self.transfer_lock = transfer_lock
        self.gated = gated or (lambda: False)
        self.lifecycle = lifecycle
        self.folder_reviews = {}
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
        self.folder_reviews.clear()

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
        access = ExitStack()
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
            access.enter_context(service.transfer_lock())
            if service.revoked.is_set():
                raise PermissionError("The managed boundary requires review. Stop transfers and review the protected environment in Agents before continuing.")
            if service.gated():
                raise FileRequestError("A service update is still being verified. Wait for it to finish, or check the recovery records in Agents.")
            if operation == "/provider-startup":
                if store != "safe" or not service.provider_startup:
                    raise ValueError("Check the installed service before reviewing provider startup.")
                self.reply(200, service.provider_startup(relative))
                return
            if store == "library" and operation in ("/review", "/upload", "/move", "/delete"):
                raise FileRequestError("Cloud Library is read-only. Upload files through Cloud Imports instead.")
            # Batch writes verify the store under the mutation lock after parsing the bounded body.
            if operation not in ("/move", "/delete"):
                service.preflight(store)
            files = service.stores[store]
            self.profiles = {}
            if store == "imports":
                files = files()
                self.profiles = files.profiles
            if operation in ("/folder", "/folder-zip"):
                if service.lifecycle is None or store == "imports":
                    raise FileRequestError("Choose Cloud Library or Local Safe and check the service update in Agents.")
                if operation == "/folder":
                    self.maintain_folder(store, relative, session)
                    return
                from hcm.managed_folders import verified_zip
                with verified_zip(files, relative) as (archive, size):
                    self.verify_write(store)
                    self.finish_headers(200, size, "application/zip")
                    self.send_header("Content-Disposition", "attachment")
                    self.end_headers()
                    try:
                        stream(archive, self.wfile, size)
                    except OSError:
                        self.close_connection = True
            elif operation == "/list":
                try:
                    entries, folder_ref, folder_source = files.list(relative, reference=self.reference(session, store))
                except FileRequestError as error:
                    if "identity" not in str(error) and "creation times" not in str(error):
                        raise
                    entries = files.list(relative)
                    self.reply(200, {"entries": entries, "capabilities": ["txt-preview", "write-results-v1"]})
                else:
                    extra = {}
                    if not relative and store != "imports" and service.lifecycle is not None:
                        with service.lock:
                            extra = service.lifecycle.describe(store, entries)
                    self.reply(200, {**extra, "entries": entries, "folderRef": folder_ref,
                                     "folderSourceRef": folder_source, "capabilities": MOVE_CAPABILITIES})
            elif operation == "/preview":
                text = files.preview(relative)
                suffix = relative.lower()
                if suffix.endswith((".md.txt", ".markdown.txt")):
                    self.reply(200, {"text": text, "format": "markdown"})
                elif suffix.endswith(".txt"):
                    self.reply(200, {"text": text, "format": "plain"})
                else:
                    self.reply(200, {"markdown": text})
            elif operation == "/download":
                with files.download(relative) as (source, size):
                    if size > MAX_UPLOAD:
                        raise FileRequestError(f"This file exceeds the download limit. Split the source into files of at most {MAX_UPLOAD // 1024**2} MiB using an approved method.")
                    opened = os.fstat(source.fileno())
                    if opened.st_size != size:
                        raise FileRequestError("The file changed. Refresh and select it again.")
                    expected = signature(opened)
                    self.finish_headers(200, size, "application/octet-stream")
                    identity = self.reference(session, store)("source", relative, expected)
                    self.send_header("X-HCM-Source", identity)
                    self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(relative.rsplit("/", 1)[-1], safe=""))
                    self.end_headers()
                    try:
                        stream(source, self.wfile, size, expected=expected)
                    except OSError:
                        self.close_connection = True
            elif operation in ("/move", "/delete", "/archive"):
                selection = read_selection(source, body_size(self.headers, MAX_MOVE), move=operation == "/move")
                if store == "imports":
                    paths = [components(item["path"]) for item in selection["items"]]
                    if (any(len(path) < 2 or path[0] != paths[0][0] for path in paths)
                            or operation == "/move" and components(relative)[:1] != paths[0][:1]):
                        raise FileRequestError("Select files and a destination inside a single agent’s imports.")
                if operation == "/archive":
                    with files.archive(selection["items"], self.reference(session, store)) as (archive, size):
                        service.preflight(store)
                        if service.revoked.is_set():
                            raise FileRequestError("Review the protected environment in Agents before downloading.")
                        self.finish_headers(200, size, "application/zip")
                        self.send_header("Content-Disposition", "attachment")
                        self.end_headers()
                        try:
                            stream(archive, self.wfile, size)
                        except OSError:
                            self.close_connection = True
                else:
                    self.mutate_selection(store, relative, session, files, selection, deleting=operation == "/delete")
            else:
                self.upload(operation, store, relative, session, files, source)
        except UploadReviewRequired as error:
            self.reply(409, {"error": str(error), "outcome": "refused", "reviewRequired": True})
        except FileRequestError as error:
            self.reply(409, {"error": str(error), "outcome": "refused"})
        except (OSError, RuntimeError, ValueError):
            self.reply(409, {"error": "The file operation was refused. Check the protected environment in Agents and reopen the store before retrying."})
        finally:
            access.close()

    def maintain_folder(self, store, name, session):
        service = self.server
        length = body_size(self.headers, BODY_LIMITS["/folder"])
        request = json.loads(self.rfile.read(length), object_pairs_hook=unique_dict)
        if (not isinstance(request, dict) or set(request) not in ({"action", "target"}, {"action", "target", "approval"})
                or not all(isinstance(value, str) for value in request.values())):
            raise FileRequestError("Select one retained folder or archive and review the action again.")
        action, target = request["action"], request["target"]
        reference = self.reference(session, store)
        lifecycle = service.lifecycle
        args = store, name, action, target
        with service.lock:
            self.verify_write(store)
            if service.gated():
                raise FileRequestError("Wait for the service update to finish, then refresh.")
            reviews = service.folder_reviews
            now = time.monotonic()
            for key in list(reviews):
                if reviews[key][0] <= now:
                    del reviews[key]
            if "approval" not in request:
                plan = lifecycle.review(*args, reference)
                ticket = secrets.token_urlsafe(32)
                if len(reviews) >= 64:
                    del reviews[next(iter(reviews))]
                reviews[ticket] = (now + TICKET_LIFETIME, session, args, plan)
                result = {"approval": ticket, "bytes": plan["bytes"], "files": plan.get("files")}
            else:
                prior = reviews.pop(request["approval"], None)
                if not prior or prior[1:3] != (session, args):
                    raise FileRequestError("The folder review expired or changed. Review the action again.")
                try:
                    with service.quiesce(store):
                        self.verify_write(store)
                        plan = lifecycle.review(*args, reference)
                        if prior[3] != plan or time.monotonic() >= prior[0]:
                            raise FileRequestError("The folder changed or the review expired. Refresh and review it again.")
                        lifecycle.commit(*args, plan, reference, lambda: self.verify_write(store))
                    result = {"completed": True}
                except FileRequestError:
                    raise
                except (OSError, ValueError, RuntimeError):
                    self.reply(409, {"outcome": "uncertain", "error": "Refresh the folder and archives before retrying. Check Agents for writer or service recovery."})
                    return
        self.reply(200, result)

    def reference(self, session, store):
        def sign(kind, path, identity):
            if store == "imports":
                identity = [self.profiles.get(path.partition("/")[0]), identity]
            message = json.dumps([session, store, kind, path, identity], ensure_ascii=True).encode()
            return hmac.digest(self.server.token.encode(), message, "sha256").hex()
        return sign

    def reserved_names(self, store):
        # Imports has a virtual root, so no profile names inside it are reserved.
        return () if store == "imports" else self.server.reserved(store)

    def verify_write(self, store):
        self.server.preflight(store)
        if self.server.revoked.is_set():
            raise PermissionError("The managed boundary changed. Stop transfers and review the protected environment in Agents.")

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
                self.verify_write(store)
                identity = files.review_upload(relative, reserved=self.reserved_names(store))
                code = secrets.token_urlsafe(32)
                profile = self.profiles.get(relative.partition("/")[0])
                service.tickets[code] = (now + TICKET_LIFETIME, session, store, relative, identity, profile)
                existing = identity[2]  # publication.signature of the reviewed target
                # The browser compares this with its frozen selection before sending any bytes.
                folder = self.reference(session, store)("folder", relative.rpartition("/")[0], identity[1])
                self.reply(200, {"approval": code, "overwrite": existing is not None, "folderRef": folder,
                                 "existingBytes": existing[4] if existing else None})
                return
            length = body_size(self.headers, MAX_UPLOAD)
            code = secret_header(self.headers, "X-HCM-Upload-Approval")
            ticket = service.tickets.pop(code, None)
            if (not ticket or ticket[0] <= now or ticket[1:4] != (session, store, relative)
                    or ticket[5] != self.profiles.get(relative.partition("/")[0])):
                raise UploadReviewRequired(f"Expired or changed upload approval. Review the destination again and complete the upload within {TICKET_LIFETIME} seconds.")
        saved = False
        uncertain = False
        try:
            with files.stage_upload(source, length) as staged, service.lock:
                def verify_approval():
                    self.verify_write(store)
                    if time.monotonic() >= ticket[0]:
                        raise UploadReviewRequired(f"The upload approval expired. Review the destination again within {TICKET_LIFETIME} seconds.")

                verify_approval()
                deadline = time.monotonic() + 7

                def before_rename():
                    verify_approval()
                    if time.monotonic() >= deadline:
                        raise FileRequestError("The upload reached its work limit. Review the writer before retrying.")

                with service.quiesce(store):
                    verify_approval()
                    try:
                        folder_id = files.commit_upload(
                            relative, staged, ticket[4], service.file_owner,
                            reserved=self.reserved_names(store), before_rename=before_rename)
                        saved = True
                    except FileCommitUncertain:
                        uncertain = True
        except (OSError, RuntimeError, ValueError):
            if not (saved or uncertain):
                raise
            environment = "recovery-required"
        else:
            environment = "unchanged"
        if uncertain:
            self.reply(409, {"error": "Storage could not confirm the uploaded file. Check the destination before uploading again.",
                             "outcome": "uncertain", "uncertain": True, "environment": environment})
        else:
            result = {"uploaded": True, "outcome": "saved", "environment": environment}
            if store == "imports":
                result["folderRef"] = self.reference(session, store)("folder", relative.rpartition("/")[0], folder_id)
            self.reply(200, result)

    def mutate_selection(self, store, destination, session, files, operation, *, deleting):
        service = self.server
        reference = self.reference(session, store)
        results = [{"index": index, "outcome": "unstarted"} for index, _ in enumerate(operation["items"])]
        recovery = False
        try:
            with service.lock:
                self.verify_write(store)
                # Charge pause and initial verification to the ten-second budget.
                # Reserve three seconds for the final guard check and resume on WSL2.
                deadline = time.monotonic() + 7
                with service.quiesce(store) as writer:
                    self.verify_write(store)
                    reserved = self.reserved_names(store)
                    if not deleting and len(results) > 1:
                        for item in operation["items"]:
                            parts = components(item["path"])
                            with files.directory(parts[:-1]) as folder:
                                info = os.stat(parts[-1], dir_fd=folder, follow_symlinks=False)
                                if not stat.S_ISREG(info.st_mode):
                                    raise FileRequestError("Move folders separately from other selected items.")
                    for row, item in zip(results, operation["items"]):
                        if time.monotonic() >= deadline:
                            break
                        try:
                            if deleting:
                                files.delete(item, reference, reserved, deadline, lambda: self.verify_write(store))
                                row["outcome"] = "deleted"
                                continue
                            moved = files.move(item["path"], item["sourceRef"], destination,
                                               operation["folderRef"], reference, store == "library", reserved,
                                               deadline, lambda: self.verify_write(store))
                            row["outcome"] = "moved" if moved else "skipped"
                        except MoveDeadline:
                            # This item and the remaining suffix never reached rename.
                            break
                        except FileCommitUncertain as error:
                            row.update(outcome="uncertain", reason=str(error))
                            break
                        except FileConflict as error:
                            row.update(outcome="skipped", reason=str(error))
                        except (FileRequestError, FileNotFoundError) as error:
                            row.update(outcome="refused", reason=str(error) if isinstance(error, FileRequestError)
                                       else "The selection changed. Refresh and select the entries again.")
                        except (OSError, RuntimeError, ValueError):
                            row.update(outcome="uncertain", reason="Refresh and check the folder before deleting again." if deleting
                                       else "Check both folders before another move.")
                            break
        except (OSError, RuntimeError, ValueError):
            if all(row["outcome"] == "unstarted" for row in results):
                raise
            recovery = True
        self.reply(200, {"results": results, "environment": "recovery-required" if recovery else "unchanged",
                         "writer": None if recovery else writer})

    def do_GET(self):
        self.handle_file()

    def do_POST(self):
        self.handle_file()
