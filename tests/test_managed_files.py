"""Exercise the authenticated HTTP and Unix-socket file paths with disposable stores."""
from contextlib import contextmanager, nullcontext
import http.client
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import unittest
from urllib.parse import urlencode

from hcm.managed_files import CHUNK_SIZE, stream, FileBroker, FileClient, TOKEN_FILE
from hcm.publication import signature
from hcm.server import LocalServer
from hcm.store_files import DIRECTORY, StoreFiles


class FilesFixture:
    def __init__(self, directory):
        self.directory = directory
        self.home = directory / "home"
        self.home.mkdir()
        self.server = LocalServer(self.home, self.home / "state", "Ubuntu fixture")
        key = secrets.token_urlsafe(32)
        credential = self.server.workspace.state / TOKEN_FILE
        credential.write_text(key)
        credential.chmod(0o600)
        self.socket = directory / "files.sock"
        instances = {}
        self.handles = []
        for name in ("library", "safe"):
            root = directory / name
            root.mkdir()
            stage = directory / (name + "-stage")
            stage.mkdir(mode=0o700)
            handles = os.open(root, DIRECTORY), os.open(stage, DIRECTORY)
            self.handles.extend(handles)
            instances[name] = StoreFiles(*handles)
        self.broker = FileBroker(self.socket, os.getuid(), key, instances, lambda _: None,
                                 lambda _: nullcontext(), (os.getuid(), os.getgid()))
        self.server.file_client = FileClient(self.server.workspace.state, self.socket, os.getuid())
        self.threads = [threading.Thread(target=service.serve_forever) for service in (self.server, self.broker)]
        for thread in self.threads:
            thread.start()

    def close(self):
        for service in self.server, self.broker:
            service.shutdown()
            service.server_close()
        for thread in self.threads:
            thread.join()
        for handle in self.handles:
            os.close(handle)

    def request(self, method, operation, store="library", path="", body=None, **headers):
        connection = http.client.HTTPConnection(self.server.authority, timeout=5)
        route = "/api/files/" + operation + "?" + urlencode({"store": store, "path": path})
        headers.setdefault("X-HCM-Token", self.server.token)
        try:
            connection.request(method, route, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read()
            if response.headers.get("Content-Type") == "application/json":
                data = json.loads(data)
            return response.status, data, response.headers
        finally:
            connection.close()


@unittest.skipIf(os.getuid() == 0, "The file broker requires an ordinary owner account.")
class ManagedFilesTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.fixture = FilesFixture(Path(directory.name))
        self.addCleanup(self.fixture.close)

    def test_rejected_ticket_explains_how_to_repeat_upload_without_echoing_secrets(self):
        secret = "a" * 43
        status, reply, _ = self.fixture.request("POST", "upload", "safe", "private.md", b"test",
                                                **{"X-HCM-Upload-Approval": secret})
        self.assertEqual(status, 409)
        self.assertIs(reply["reviewRequired"], True)
        self.assertIn("Review the destination", reply["error"])
        self.assertIn("120 seconds", reply["error"])
        self.assertNotIn(secret, reply["error"])
        self.assertNotIn("private.md", reply["error"])

    def test_review_identifies_the_exact_destination_folder(self):
        fixture, folder = self.fixture, self.fixture.directory / "safe/one/two"
        folder.mkdir(parents=True)
        request = fixture.request
        _, listed, _ = request("GET", "list", "safe", "one/two")
        _, review, _ = request("POST", "review", "safe", "one/two/note.md", b"")
        self.assertEqual(review["folderRef"], listed["folderRef"])
        self.assertNotEqual(request("POST", "review", "safe", "one/note.md", b"")[1]["folderRef"], listed["folderRef"])
        ticket = {"X-HCM-Upload-Approval": review["approval"]}
        folder.rename(folder.with_name("moved"))
        folder.mkdir()
        self.assertNotEqual(request("POST", "review", "safe", "one/two/note.md", b"")[1]["folderRef"], listed["folderRef"])
        status, reply, _ = request("POST", "upload", "safe", "one/two/note.md", b"late", **ticket)
        self.assertEqual((status, reply["reviewRequired"]), (409, True))
        self.assertEqual(list(folder.iterdir()), [])

    def test_unverified_update_blocks_every_file_operation(self):
        self.fixture.broker.gated = lambda: True
        status, reply, _ = self.fixture.request("GET", "list")
        self.assertEqual(status, 409)
        self.assertIn("still being verified", reply["error"])

    def test_browser_auth_and_store_bound_uploads(self):
        fixture = self.fixture
        request = fixture.request
        for headers in (
            {"X-HCM-Token": "wrong"},
            {"Origin": "http://foreign.invalid"},
            {"Host": "foreign.invalid"},
        ):
            self.assertEqual(request("GET", "list", **headers)[0], 403)
        self.assertEqual(request("GET", "list", "copy")[0], 400)
        status, review, _ = request("POST", "review", path="note.md", body=b"")
        self.assertEqual(status, 200)
        ticket = {"X-HCM-Upload-Approval": review["approval"]}
        self.assertFalse(review["overwrite"])
        self.assertEqual(request("POST", "upload", "safe", "note.md", b"wrong store", **ticket)[0], 409)
        self.assertEqual(request("POST", "upload", "library", "note.md", b"replay", **ticket)[0], 409)
        for store, marker in (("library", b"# Cloud"), ("safe", b"# Safe")):
            _, review, _ = request("POST", "review", store, "note.md", b"")
            ticket = {"X-HCM-Upload-Approval": review["approval"]}
            self.assertEqual(request("POST", "upload", store, "note.md", marker, **ticket)[0], 200)
            status, data, headers = request("GET", "download", store, "note.md")
            self.assertEqual((status, data), (200, marker))
            self.assertTrue(headers["Content-Disposition"].startswith("attachment"))
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(request("GET", "preview", store, "note.md")[1], {"markdown": marker.decode()})

    def test_broker_refuses_foreign_keys_and_stale_overwrites(self):
        fixture = self.fixture
        request = fixture.request
        client = FileClient(fixture.server.workspace.state, fixture.socket, os.getuid())
        key = fixture.server.workspace.state / TOKEN_FILE
        original = key.read_text()
        key.write_text(secrets.token_urlsafe(32))
        with client.request("GET", "/list?store=safe&path=", fixture.server.token) as reply:
            self.assertEqual(reply.status, 403)
        key.write_text(original)
        note = fixture.directory / "safe/note.md"
        note.write_text("old")
        status, ticket, _ = request("POST", "review", "safe", "note.md", b"")
        self.assertEqual(status, 200)
        self.assertTrue(ticket["overwrite"])
        self.assertEqual(ticket["existingBytes"], 3)
        note.write_text("intervening write")
        self.assertEqual(request("POST", "upload", "safe", "note.md", b"replacement",
                                 **{"X-HCM-Upload-Approval": ticket["approval"]})[0], 409)
        self.assertEqual(note.read_text(), "intervening write")
        self.assertEqual(list((fixture.directory / "safe-stage").iterdir()), [])

    def test_download_binds_bytes_to_the_open_file(self):
        path = self.fixture.directory / "safe" / "table.csv"
        path.write_bytes(b"original")
        request = self.fixture.request
        source = request("GET", "list", "safe")[1]["entries"][0]["sourceRef"]
        for expected in (b"original", b"changed"):
            if expected != b"original":
                path.write_bytes(expected)
            status, body, headers = request("GET", "download", "safe", "table.csv")
            self.assertEqual((status, body), (200, expected))
            self.assertEqual(headers["X-HCM-Source"] == source, expected == b"original")

    def test_file_changed_during_export_cannot_complete(self):
        path = self.fixture.directory / "safe" / "changing"
        path.write_bytes(b"a" * (2 * CHUNK_SIZE))
        sent = []

        class Receiver:
            def write(self, data):
                sent.append(data)
                with path.open("r+b") as writer:
                    writer.seek(CHUNK_SIZE)
                    writer.write(b"b" * CHUNK_SIZE)

        with path.open("rb") as source, self.assertRaises(OSError):
            stream(source, Receiver(), 2 * CHUNK_SIZE, expected=signature(path.stat()))
        self.assertEqual(sent, [b"a" * CHUNK_SIZE])

    def test_drift_revokes_pending_upload_and_blocks_new_reads(self):
        fixture = self.fixture
        _, review, _ = fixture.request("POST", "review", "safe", "drift.md", b"")
        fixture.broker.revoke()
        self.assertFalse(fixture.broker.tickets)
        ticket = {"X-HCM-Upload-Approval": review["approval"]}
        self.assertEqual(fixture.request("POST", "upload", "safe", "drift.md", b"refused", **ticket)[0], 409)
        self.assertEqual(fixture.request("GET", "list", "library")[0], 409)
        self.assertFalse((fixture.directory / "safe/drift.md").exists())

    def test_move_binds_source_destination_and_store(self):
        request = self.fixture.request
        library = self.fixture.directory / "library"
        safe = self.fixture.directory / "safe"
        for root in (library, safe):
            (root / "Archive").mkdir()
            (root / "note.txt").write_text(root.name)
        listing = request("GET", "list")[1]
        self.assertIn("move-v1", listing["capabilities"])
        target = request("GET", "list", path="Archive")[1]
        source = next(entry for entry in listing["entries"] if entry["name"] == "note.txt")
        plan = {"folderRef": target["folderRef"], "items": [{"path": "note.txt", "sourceRef": source["sourceRef"]}]}
        body = json.dumps(plan).encode()
        _, result, _ = request("POST", "move", "safe", "Archive", body)
        self.assertEqual(result["results"][0]["outcome"], "refused")
        self.assertEqual((safe / "note.txt").read_text(), "safe")
        (library / "Archive").rename(library / "Old archive")
        (library / "Archive").mkdir()
        _, result, _ = request("POST", "move", path="Archive", body=body)
        self.assertEqual(result["results"][0]["outcome"], "refused")
        plan["folderRef"] = request("GET", "list", path="Archive")[1]["folderRef"]
        body = json.dumps(plan).encode()
        (library / "Archive/NOTE.txt").write_text("keep")
        _, result, _ = request("POST", "move", path="Archive", body=body)
        self.assertEqual(result["results"][0]["outcome"], "skipped")
        self.assertEqual((library / "Archive/NOTE.txt").read_text(), "keep")
        (library / "Archive/NOTE.txt").unlink()
        _, result, _ = request("POST", "move", path="Archive", body=body)
        self.assertEqual(result["results"][0]["outcome"], "moved")
        self.assertEqual((library / "Archive/note.txt").read_text(), "library")
        self.assertFalse((library / "note.txt").exists())
        self.assertEqual((safe / "note.txt").read_text(), "safe")

    def test_preview_mode_and_unsafe_text(self):
        safe = self.fixture.directory / "safe"
        request = self.fixture.request
        (safe / "body.txt").write_bytes(b"\xef\xbb\xbf# Literal\r\nLine\n")
        (safe / "body.MD.TXT").write_text("# Heading")
        (safe / "bad.txt").write_text("safe\u202eoverridden")
        self.assertEqual(request("GET", "preview", "safe", "body.txt")[1],
                         {"text": "# Literal\r\nLine\n", "format": "plain"})
        self.assertEqual(request("GET", "preview", "safe", "body.MD.TXT")[1],
                         {"text": "# Heading", "format": "markdown"})
        self.assertEqual(request("GET", "preview", "safe", "bad.txt")[0], 409)
        self.assertEqual(request("GET", "download", "safe", "body.txt")[1], b"\xef\xbb\xbf# Literal\r\nLine\n")

    def test_saved_upload_reports_writer_recovery_separately(self):
        @contextmanager
        def fail_resume(_store):
            yield
            raise RuntimeError("simulated resume failure")

        request = self.fixture.request
        self.fixture.broker.quiesce = fail_resume
        _, review, _ = request("POST", "review", "safe", "note.txt", b"")
        status, result, _ = request("POST", "upload", "safe", "note.txt", b"saved",
                                    **{"X-HCM-Upload-Approval": review["approval"]})
        self.assertEqual((status, result["uploaded"], result["environment"]), (200, True, "recovery-required"))
        self.assertEqual((self.fixture.directory / "safe/note.txt").read_bytes(), b"saved")
