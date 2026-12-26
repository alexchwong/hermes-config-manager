"""Exercise the authenticated HTTP and Unix-socket file paths with disposable stores."""
from contextlib import contextmanager, nullcontext
import http.client
import io
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from zipfile import ZipFile

from hcm.managed_files import CHUNK_SIZE, stream, FileBroker, FileClient, TOKEN_FILE
from hcm.publication import signature
from hcm.server import LocalServer
from hcm.store_files import CloudImports, DIRECTORY, StoreFiles, directory_identity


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
        self.cloud = directory / "cloud"
        (self.cloud / "profiles/researcher").mkdir(parents=True)
        home = os.open(self.cloud, DIRECTORY)
        self.handles.append(home)

        def imports():
            profiles = {"default": directory_identity(home)}
            for path in (self.cloud / "profiles").iterdir():
                fd = os.open(path, DIRECTORY)
                try:
                    profiles[path.name] = directory_identity(fd)
                finally:
                    os.close(fd)
            return CloudImports(home, instances["library"].staging, profiles)

        instances["imports"] = imports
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

    def request(self, method, operation, store="safe", path="", body=None, **headers):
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

    def test_windows_startup_is_bound_to_an_owner_observation(self):
        from hcm import managed_service, managed_files, privilege
        key = "hcm-" + "a"*16
        state = self.fixture.server.workspace.state
        observed = dict(server=key, product="llama.cpp", port=8082, enabled=False,
                        mode="single", reference="a"*64)
        self.fixture.broker.provider_startup = lambda selected: observed if selected == key else {}
        def plan(changes, reference=observed["reference"]):
            return privilege.managed_plan(state, "f"*64, "windows-startup", reference, assignments=changes)
        with (patch.object(managed_files, "FileClient", return_value=self.fixture.server.file_client),
              patch.object(managed_service, "service_version", return_value="current")):
            initial = plan({key: True})
            self.assertIn("occupies memory", " ".join(initial["warnings"]))
            self.assertEqual(privilege.current_plan(state, initial), initial)
            for changes in ({key: False}, {key: "on"}, {key: True, "other": False},
                            {"../override": True}, {"hcm-" + "b"*16: True}):
                with self.assertRaises(ValueError):
                    plan(changes)
            observed["reference"] = "b"*64
            with self.assertRaises(ValueError):
                privilege.current_plan(state, initial)
            self.fixture.broker.gated = lambda: True
            with self.assertRaises(ValueError):
                plan({key: True}, observed["reference"])

    def test_transfer_excludes_maintenance_and_session_changes(self):
        from hcm import managed_service as service, protected_engine

        fixture = self.fixture
        fixture.broker.transfer_lock = service.file_access
        (fixture.directory / "safe/table.csv").write_bytes(b"original")
        entered, release, changed = threading.Event(), threading.Event(), threading.Event()
        response = []

        def hold(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise TimeoutError()
            stream(*args, **kwargs)

        def download():
            response.append(fixture.request("GET", "download", "safe", "table.csv")[:2])

        change = service.session_action(changed.set)
        with (patch.object(service, "STATE", fixture.directory),
              patch.object(service, "RETAINED", fixture.directory / "retained.json"),
              patch("hcm.managed_files.stream", hold)):
            worker = threading.Thread(target=download)
            worker.start()
            try:
                self.assertTrue(entered.wait(3))
                with self.assertRaises(protected_engine.EngineRefused), service.state_lock():
                    self.fail("maintenance overlapped a transfer")
                with self.assertRaises(protected_engine.EngineRefused):
                    change()
                self.assertFalse(changed.is_set())
            finally:
                release.set()
                worker.join(6)
            self.assertEqual(response, [(200, b"original")])
            with service.state_lock():
                self.assertEqual(fixture.request("GET", "list")[0], 409)
            change()
            self.assertTrue(changed.is_set())
            (fixture.directory / service.DATA_JOURNAL).touch()
            self.assertEqual(fixture.request("GET", "list")[0], 409)
            with self.assertRaises(PermissionError):
                change()

    def test_archive_and_delete_reviewed_selection(self):
        root = self.fixture.directory / "safe"
        (root / "one/empty").mkdir(parents=True)
        (root / "two").mkdir()
        for path in ("one/a", "two/a", "note"):
            (root / path).write_text(path)
        request = self.fixture.request
        _, listing, _ = request("GET", "list", "safe")
        self.assertTrue({"archive-v1", "delete-v1"}.issubset(listing["capabilities"]))
        items = [{"path": row["name"], "sourceRef": row["sourceRef"]} for row in listing["entries"]]
        body = json.dumps({"items": items})
        status, data, headers = request("POST", "archive", "safe", body=body)
        self.assertEqual((status, headers["Content-Type"]), (200, "application/zip"))
        with ZipFile(io.BytesIO(data)) as archive:
            self.assertIn("one/empty/", archive.namelist())
            for path in ("one/a", "two/a", "note"):
                self.assertEqual(archive.read(path), path.encode())
        (root / "note").write_text("replacement")
        self.assertEqual(request("POST", "archive", "safe", body=body)[0], 409)
        for action in ("archive", "delete"):
            overlap = json.dumps({"items": [items[0], dict(items[0], path="one/a")]})
            self.assertEqual(request("POST", action, "safe", body=overlap)[0], 409)
        _, result, _ = request("POST", "delete", "safe", body=body)
        self.assertEqual([r["outcome"] for r in result["results"]], ["deleted", "deleted", "refused"])
        self.assertEqual(list(root.iterdir()), [root / "note"])
        self.assertEqual((root / "note").read_text(), "replacement")

    def test_interrupted_deletion_reports_uncertain_and_stops(self):
        root = self.fixture.directory / "safe"
        (root / "folder").mkdir()
        (root / "folder/file").touch()
        (root / "later").touch()
        request = self.fixture.request
        _, listing, _ = request("GET", "list")
        items = [{"path": row["name"], "sourceRef": row["sourceRef"]} for row in listing["entries"]]
        with patch("hcm.store_files.sync_parents", side_effect=OSError):
            status, reply, _ = request("POST", "delete", body=json.dumps({"items": items}))
        self.assertEqual(status, 200)
        self.assertEqual([r["outcome"] for r in reply["results"]], ["uncertain", "unstarted"])
        self.assertFalse((root / "folder/file").exists())
        self.assertTrue((root / "folder").is_dir())
        self.assertTrue((root / "later").exists())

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
        status, review, _ = request("POST", "review", "imports", "default/note.md", b"")
        self.assertEqual(status, 200)
        ticket = {"X-HCM-Upload-Approval": review["approval"]}
        self.assertFalse(review["overwrite"])
        self.assertEqual(request("POST", "upload", "safe", "note.md", b"wrong store", **ticket)[0], 409)
        self.assertEqual(request("POST", "upload", "imports", "default/note.md", b"replay", **ticket)[0], 409)
        for store, path, marker in (("imports", "default/note.md", b"# Cloud"), ("safe", "note.md", b"# Safe")):
            _, review, _ = request("POST", "review", store, path, b"")
            ticket = {"X-HCM-Upload-Approval": review["approval"]}
            self.assertEqual(request("POST", "upload", store, path, marker, **ticket)[0], 200)
            status, data, headers = request("GET", "download", store, path)
            self.assertEqual((status, data), (200, marker))
            self.assertTrue(headers["Content-Disposition"].startswith("attachment"))
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(request("GET", "preview", store, path)[1], {"markdown": marker.decode()})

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
        listing = request("GET", "list", "library")[1]
        self.assertIn("move-v1", listing["capabilities"])
        target = request("GET", "list", "library", path="Archive")[1]
        source = next(entry for entry in listing["entries"] if entry["name"] == "note.txt")
        plan = {"folderRef": target["folderRef"], "items": [{"path": "note.txt", "sourceRef": source["sourceRef"]}]}
        body = json.dumps(plan).encode()
        _, result, _ = request("POST", "move", "safe", "Archive", body)
        self.assertEqual(result["results"][0]["outcome"], "refused")
        self.assertEqual((safe / "note.txt").read_text(), "safe")
        source = next(row for row in request("GET", "list")[1]["entries"] if row["name"] == "note.txt")
        plan["items"][0]["sourceRef"] = source["sourceRef"]
        plan["folderRef"] = request("GET", "list", path="Archive")[1]["folderRef"]
        body = json.dumps(plan).encode()
        (safe / "Archive").rename(safe / "Old archive")
        (safe / "Archive").mkdir()
        _, result, _ = request("POST", "move", path="Archive", body=body)
        self.assertEqual(result["results"][0]["outcome"], "refused")
        plan["folderRef"] = request("GET", "list", path="Archive")[1]["folderRef"]
        body = json.dumps(plan).encode()
        (safe / "Archive/note.txt").write_text("keep")
        _, result, _ = request("POST", "move", path="Archive", body=body)
        self.assertEqual(result["results"][0]["outcome"], "skipped")
        self.assertEqual((safe / "Archive/note.txt").read_text(), "keep")
        (safe / "Archive/note.txt").unlink()
        _, result, _ = request("POST", "move", path="Archive", body=body)
        self.assertEqual(result["results"][0]["outcome"], "moved")
        self.assertEqual((safe / "Archive/note.txt").read_text(), "safe")
        self.assertFalse((safe / "note.txt").exists())
        self.assertEqual((library / "note.txt").read_text(), "library")

    def test_library_is_read_only(self):
        request = self.fixture.request
        (self.fixture.directory / "library/test.md").write_text("hello")
        for operation in ("review", "upload", "move", "delete"):
            status, result, _ = request("POST", operation, "library", "" if operation == "delete" else "test.md",
                                        b"", **{"X-HCM-Upload-Approval": "a" * 43})
            self.assertEqual(status, 409)
            self.assertIn("read-only", result["error"])
        self.assertEqual(request("GET", "download", "library", "test.md")[1], b"hello")

    def test_imports_selection_boundaries(self):
        request = self.fixture.request
        folder = self.fixture.cloud / "imports"
        (folder / "docs").mkdir(parents=True)
        (folder / "note.txt").write_text("agent file")
        (self.fixture.cloud / "profiles/researcher/imports").mkdir()

        def listing(path):
            return request("GET", "list", "imports", path)[1]

        def selection(path, name):
            row = next(row for row in listing(path)["entries"] if row["name"] == name)
            return {"items": [{"path": path + "/" + name if path else name, "sourceRef": row["sourceRef"]}]}

        root = json.dumps(selection("", "default"))
        for operation in ("delete", "archive"):
            self.assertEqual(request("POST", operation, "imports", body=root)[0], 409)
        item = selection("default", "note.txt")
        self.assertEqual(request("POST", "archive", "imports", body=json.dumps(item))[0], 200)
        for destination, status in (("researcher", 409), ("default/docs", 200)):
            body = json.dumps(dict(item, folderRef=listing(destination)["folderRef"]))
            self.assertEqual(request("POST", "move", "imports", destination, body)[0], status)
        self.assertEqual((folder / "docs/note.txt").read_text(), "agent file")
        body = json.dumps(selection("default", "docs"))
        self.assertEqual(request("POST", "delete", "imports", body=body)[0], 200)
        self.assertEqual(list(folder.iterdir()), [])

    def test_imports_scope_and_replaced_profile(self):
        request = self.fixture.request
        profile = self.fixture.cloud / "profiles/researcher"
        self.assertEqual(request("GET", "list", "imports", "researcher")[1]["entries"], [])
        ticket = request("POST", "review", "imports", "researcher/new.md", b"")[1]
        self.assertFalse((profile / "imports").exists())
        profile.rename(profile.with_name("earlier"))
        profile.mkdir()
        self.assertEqual(request("POST", "upload", "imports", "researcher/new.md", b"changed",
                                 **{"X-HCM-Upload-Approval": ticket["approval"]})[0], 409)
        (profile / "imports").symlink_to(self.fixture.cloud)
        for path in ("researcher", "unknown", "default/../profiles"):
            self.assertEqual(request("GET", "list", "imports", path)[0], 409)
        self.assertEqual(request("POST", "review", "imports", "default", b"")[0], 409)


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
