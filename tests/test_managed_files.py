"""Exercise the authenticated HTTP and Unix-socket file paths with disposable stores."""
from contextlib import nullcontext
import http.client
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import unittest
from urllib.parse import urlencode

from hcm.managed_files import FileBroker, FileClient, TOKEN_FILE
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
        self.assertIn("Review the destination", reply["error"])
        self.assertIn("120 seconds", reply["error"])
        self.assertNotIn(secret, reply["error"])
        self.assertNotIn("private.md", reply["error"])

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
        note.write_text("intervening write")
        self.assertEqual(request("POST", "upload", "safe", "note.md", b"replacement",
                                 **{"X-HCM-Upload-Approval": ticket["approval"]})[0], 409)
        self.assertEqual(note.read_text(), "intervening write")
        self.assertEqual(list((fixture.directory / "safe-stage").iterdir()), [])

    def test_drift_revokes_pending_upload_and_blocks_new_reads(self):
        fixture = self.fixture
        _, review, _ = fixture.request("POST", "review", "safe", "drift.md", b"")
        fixture.broker.revoke()
        self.assertFalse(fixture.broker.tickets)
        ticket = {"X-HCM-Upload-Approval": review["approval"]}
        self.assertEqual(fixture.request("POST", "upload", "safe", "drift.md", b"refused", **ticket)[0], 409)
        self.assertEqual(fixture.request("GET", "list", "library")[0], 409)
        self.assertFalse((fixture.directory / "safe/drift.md").exists())
