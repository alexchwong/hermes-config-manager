"""Disposable owner → HTTP → private broker folder lifecycle checks."""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from hcm import managed_folders, managed_guard, managed_runtime
from hcm.store_files import directory_identity
from test_managed_files import FilesFixture


def enable_folders(fixture):
    profiles = {"cloud": {"default": [1]}, "local": {"default": [2]}}
    records = {managed_runtime.CANDIDATES: {}}
    for store, role in managed_folders.ROLES.items():
        files = fixture.broker.stores[store]
        for name in ("default", "retired", "other", "changed"):
            folder = fixture.directory / store / name
            folder.mkdir(mode=0o700)
            with files.directory([name]) as fd:
                identity = directory_identity(fd)
            key = role + "/" + name
            if name == "default":
                records[key] = {"profile": profiles[role][name], "folder": identity}
            elif name == "retired":
                records[managed_runtime.CANDIDATES][key] = identity
            elif name == "changed":
                records[key] = {"profile": [5], "folder": [999]}
    lifecycle = managed_folders.Lifecycle(fixture.broker.stores, profiles.__getitem__, records,
                                          fixture.directory / "profile-folders.json")
    fixture.broker.lifecycle = lifecycle
    return lifecycle, profiles


@unittest.skipIf(os.getuid() == 0, "The file broker requires an ordinary owner account.")
class FolderTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(managed_runtime, "AGENT", (os.getuid(), os.getgid())))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.fixture = FilesFixture(self.root)
        self.addCleanup(self.fixture.close)
        self.lifecycle, self.profiles = enable_folders(self.fixture)
        self.request = self.fixture.request
        self.base = self.root / "library"
        self.folder = self.base / "retired"
        (self.folder / "empty").mkdir()
        (self.folder / "doc.txt").write_text("knowledge")

    def action(self, action, target="", name="retired", store="library", status=200, **extra):
        payload = json.dumps(dict(action=action, target=target, **extra))
        code, response, _ = self.request("POST", "folder", store, name, body=payload)
        self.assertEqual(code, status, response)
        return response

    def test_states_and_cleanup(self):
        listing = self.request("GET", "list", "library")[1]
        self.assertEqual({row["name"]: row["folderStatus"] for row in listing["entries"]},
                         {"default": "active", "retired": "retained", "other": "unassigned", "changed": "review"})
        for path in ("default", "retired", "retired/empty", "other", "changed"):
            (self.base / path / "README.md").write_bytes(managed_runtime.LEGACY_CLOUD_GUIDE)
        cleanup = lambda: managed_folders.remove_guides(self.lifecycle.stores["library"], self.profiles["cloud"], self.lifecycle.records)
        cleanup()
        for name in ("default", "retired"):
            self.assertFalse((self.base / name / "README.md").exists())
        for name in ("other", "changed", "retired/empty"):
            self.assertTrue((self.base / name / "README.md").exists())
        guide = self.folder / "README.md"
        guide.write_text("owner edits")
        cleanup()
        self.assertEqual(guide.read_text(), "owner edits")
        guide.unlink()
        guide.symlink_to(self.base / "other/README.md")
        cleanup()
        self.assertTrue(guide.is_symlink())
        guide.unlink()
        guide.hardlink_to(self.base / "other/README.md")
        cleanup()
        self.assertTrue(guide.exists())

    def test_archive_download_restore(self):
        approval = self.action("archive")["approval"]
        self.action("archive", approval=approval)
        self.assertFalse(self.folder.exists())
        identifier = self.request("GET", "list", "library")[1]["folderArchives"][0]["id"]
        self.assertEqual(self.request("GET", "folder-zip", "safe", identifier)[0], 409)
        status, data, _ = self.request("GET", "folder-zip", "library", identifier)
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(archive.read("retired/doc.txt"), b"knowledge")
        approval = self.action("restore", identifier)["approval"]
        self.action("restore", identifier, approval=approval)
        self.assertEqual((self.folder / "doc.txt").read_text(), "knowledge")
        self.assertTrue((self.folder / "empty").is_dir())
        self.action("restore", identifier, status=409)
        self.assertIn("cloud/retired", managed_guard.private_record(self.lifecycle.journal)[managed_runtime.CANDIDATES])
        self.action("delete", approval=self.action("delete")["approval"])
        self.assertFalse(self.folder.exists())
        self.assertTrue((self.root / "safe/retired").exists())

    def test_stale_approvals_and_reassignment(self):
        for name in ("default", "other", "changed", "../retired", "retired/empty"):
            self.action("delete", name=name, status=409)
        self.action("archive", store="imports", status=409)
        self.action("reassign", "other", status=409)
        ticket = self.action("delete")["approval"]
        self.action("delete", approval=ticket, store="safe", status=409)
        ticket = self.action("delete")["approval"]
        (self.folder / "doc.txt").write_text("changed")
        self.action("delete", approval=ticket, status=409)
        ticket = self.action("delete")["approval"]
        self.profiles["cloud"]["retired"] = [4]
        self.action("delete", approval=ticket, status=409)
        self.profiles["cloud"].pop("retired")
        ticket = self.action("reassign", "default")["approval"]
        self.action("reassign", "default", approval=ticket)
        self.assertEqual((self.base / "default/retired/doc.txt").read_text(), "changed")
        self.assertNotIn("cloud/retired", self.lifecycle.records[managed_runtime.CANDIDATES])

    def test_interrupted_move_reconciles_binding(self):
        ticket = self.action("reassign", "default")["approval"]
        with patch.object(self.lifecycle, "recover", side_effect=OSError()):
            self.action("reassign", "default", approval=ticket, status=409)
        self.assertTrue(self.lifecycle.pending.exists())
        self.lifecycle.recover()
        self.lifecycle.recover()
        self.assertNotIn("cloud/retired", self.lifecycle.records[managed_runtime.CANDIDATES])
        self.assertEqual((self.base / "default/retired/doc.txt").read_text(), "knowledge")