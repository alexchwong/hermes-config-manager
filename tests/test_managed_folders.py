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

    def test_portable_zip_rechecks_each_store_and_rejects_malicious_members(self):
        from hcm import managed_backup as backup

        roots = {name: self.root / name for name in backup.PORTABLE_SOURCES}
        for source in backup.HOMES:
            home = roots[source]
            home.mkdir()
            (home / "config.yaml").write_text("model: {default: model1, api_key: private-marker}")
            (home / "auth.json").write_bytes(b"private-marker")
            (home / "history.txt").write_text("ordinary")
            (home / "cron").mkdir()
            (home / "cron/jobs.json").write_text(json.dumps({"jobs": [
                {"id": "one", "schedule": {"kind": "interval"}, "enabled": True}]}))
            (home / "plugins").mkdir()
            (home / "plugins/init.py").write_bytes(b"plugin")
        for store in ("library", "safe"):
            (roots[store] / "changed").rmdir()
            (roots[store] / "retired" / "private.txt").write_text(store + "-only-copy")
            (roots[store] / "retired" / "auth.json").write_text("private-marker")
            approval = self.action("archive", store=store)["approval"]
            self.action("archive", store=store, approval=approval)
        assignments = {role + "/default": {"profile": self.profiles[role]["default"],
                                            "folder": backup.identity(roots[store] / "default")}
                       for store, role in managed_folders.ROLES.items()}
        stream = io.BytesIO()
        with patch.object(managed_runtime, "private_path_batch", side_effect=lambda paths: [False]*len(paths)):
            manifest, disclosure = backup.portable_zip(stream, roots, self.profiles, self.fixture.broker.stores,
                                                       assignments, self.root)
            binding = {"owner": os.getuid(), "installation": "a"*32, "runtime": managed_runtime.IMAGE}
            def publish(approve):
                return backup.create_portable(self.root, binding, roots, self.profiles, self.fixture.broker.stores,
                                              assignments, approve)
            with self.assertRaises(backup.BackupRejected):
                publish(lambda *_: False)
            self.assertFalse(list((self.root / "backups").iterdir()))
            receipt = publish(lambda *_: True)
            with backup.checked_portable(self.root, receipt["id"], binding) as (payload, _, saved, reviewed):
                self.assertEqual(saved, manifest)
                self.assertEqual(reviewed["cloud-home"]["auth.json"], "exclude")
                self.assertEqual(reviewed["local-home"]["config.yaml"]["dropped"], ["model.api_key"])
                self.assertTrue(payload.read(2) == b"PK")
            inventory = backup.archive_inventory(self.root, "a"*32, os.getuid(), {managed_runtime.IMAGE})
            self.assertEqual(inventory["portable"][0]["id"], receipt["id"])
            self.assertFalse(inventory["archives"])
            with patch.object(backup, "RECEIPT_LIMIT", 550, create=True):
                extra = publish(lambda *_: True)
            detail = self.root / "backups" / (extra["name"] + ".review")
            self.assertTrue(detail.exists())
            with backup.checked_portable(self.root, extra["id"], binding) as (_, _, _, rows):
                self.assertEqual(rows["cloud-home"]["auth.json"], "exclude")
            targets = backup.permanent_inventory(self.root, binding, {managed_runtime.IMAGE}, (), ())
            self.assertIn(detail.name, targets[extra["id"]]["objects"])
            detail.write_bytes(b"{}")
            with self.assertRaises(backup.BackupRejected):
                with backup.checked_portable(self.root, extra["id"], binding):
                    self.fail("accepted changed private disclosure")
            for name in targets[extra["id"]]["objects"]:
                (self.root / "backups" / name).unlink()
            def drift(*_):
                (roots["cloud-home"] / "history.txt").write_text("changed")
                return True
            with self.assertRaises(backup.BackupRejected):
                publish(drift)
            self.assertEqual(len(list((self.root / "backups").iterdir())), 2)
            observed, decisions = backup.check_portable(stream, self.root, 1000000)
            self.assertEqual(observed, manifest)
            stage = self.root / "destination"
            stage.mkdir(mode=0o700)
            restored = backup.stage_portable(stream, stage, self.fixture.broker.stores, observed, decisions)
            self.assertEqual(set(restored), set(managed_runtime.VOLUMES))
            for source in backup.HOMES:
                self.assertFalse((restored[source] / "auth.json").exists())
                job, = json.loads((restored[source] / "cron/jobs.json").read_bytes())["jobs"]
                self.assertEqual((job["enabled"], job["state"]), (False, "paused"))
                self.assertFalse((restored[source] / "plugins/init.py").exists())
                self.assertEqual((stage / "held" / source / "plugins/init.py").read_bytes(), b"plugin")
                self.assertEqual((restored[source] / "history.txt").read_text(), "ordinary")
            for store in ("library", "safe"):
                self.assertEqual(len(list((restored[store] / ".staging").glob("*.zip"))), 2)
                self.assertFalse(list((restored[store] / "files").rglob("*.zip")))
            self.assertFalse(list((restored["copy"] / "current").rglob("*.zip")))
            again = io.BytesIO()
            fresh = {**roots, **{key: restored[key] for key in backup.HOMES}}
            backup.portable_zip(again, fresh, self.profiles, self.fixture.broker.stores,
                                assignments, self.root, stage / "held")
            checked, classification = backup.check_portable(again, self.root, 1000000)
            for source in backup.HOMES:
                self.assertEqual(classification[source]["cron/jobs.json"], "pause")
                (fresh[source] / "plugins").mkdir()
                (fresh[source] / "plugins/init.py").write_bytes(b"different")
            collision = io.BytesIO()
            backup.portable_zip(collision, fresh, self.profiles, self.fixture.broker.stores,
                                assignments, self.root, stage / "held")
            second, actions = backup.check_portable(collision, self.root, 1000000)
            self.assertEqual(second["format"], 2)
            with tempfile.TemporaryFile() as private:
                import hashlib
                digest = backup.export_controls(collision, second, private)
                self.assertEqual(hashlib.file_digest(private, "sha256").hexdigest(), digest)
                with zipfile.ZipFile(private) as controls:
                    self.assertEqual(len(controls.namelist()), 4)
                    self.assertEqual(controls.read("cloud-home/plugins/init.py"), b"different")
                    self.assertEqual(controls.read("v00000001/cloud-home/plugins/init.py"), b"plugin")
            other = self.root / "second"
            other.mkdir(mode=0o700)
            restored_again = backup.stage_portable(collision, other, self.fixture.broker.stores, second, actions)
            for source in backup.HOMES:
                self.assertFalse((restored_again[source] / "plugins").exists())
                self.assertEqual((other / "held" / source / "plugins/init.py").read_bytes(), b"different")
                self.assertEqual((other / "held/v00000001" / source / "plugins/init.py").read_bytes(), b"plugin")
            self.assertEqual(len(manifest["private"]), 2)
            for source in backup.HOMES:
                self.assertEqual(decisions[source]["cron/jobs.json"], "pause")
                self.assertEqual(disclosure[source]["config.yaml"]["dropped"], ["model.api_key"])
                self.assertEqual(disclosure[source]["auth.json"], "exclude")
            with zipfile.ZipFile(stream) as archive:
                body = {name: archive.read(name) for name in archive.namelist()}
                for item in body.values():
                    self.assertNotIn(b"private-marker", item)
                for index, record in enumerate(manifest["private"]):
                    with zipfile.ZipFile(io.BytesIO(body[f"private/{index:08d}"])) as folder:
                        self.assertEqual(folder.read("retired/private.txt"), (record["store"] + "-only-copy").encode())
                        self.assertNotIn("retired/auth.json", folder.namelist())
            with self.assertRaises(backup.BackupRejected):
                backup.check_portable(stream, self.root, 1)
            for attack in ("extra", "digest", "private", "unknown pin", "duplicate field", "parent"):
                altered = io.BytesIO()
                data = dict(body)
                header = json.loads(data["manifest.json"])
                if attack == "extra":
                    data["undeclared"] = b"bad"
                elif attack == "digest":
                    data["cloud-home/00000001"] = b"replaced"
                elif attack == "private":
                    header["trees"]["local-home"][1]["path"] = "auth.json"
                elif attack == "unknown pin":
                    header["runtime"] = "unknown"
                elif attack == "parent":
                    header["trees"]["safe"][1]["path"] = "../outside"
                data["manifest.json"] = json.dumps(header).encode()
                if attack == "duplicate field":
                    data["manifest.json"] = b'{"format":1,' + data["manifest.json"][1:]
                with zipfile.ZipFile(altered, "w") as archive:
                    for name, blob in data.items():
                        archive.writestr(name, blob)
                with self.subTest(attack=attack), self.assertRaises(backup.BackupRejected):
                    backup.check_portable(altered, self.root, 1000000)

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

    def test_private_portable_archive_keeps_only_admitted_bytes_in_both_stores(self):
        import hashlib

        for store in ("library", "safe"):
            folder = self.root / store / "retired"
            (folder / "auth.json").write_text("must not escape")
            (folder / "record.txt").write_text("only surviving copy")
            approval = self.action("archive", store=store)["approval"]
            self.action("archive", store=store, approval=approval)
            original, = (self.root / (store + "-stage")).iterdir()
            before = original.read_bytes()
            files = self.fixture.broker.stores[store]
            with patch.object(managed_runtime, "private_path_batch", side_effect=lambda batch: [False]*len(batch)):
                with managed_folders.portable_folder(files, store, original.name, self.root) as (stream, info, private):
                    self.assertNotEqual(info["id"], original.name)
                    self.assertEqual(info["store"], store)
                    self.assertEqual(hashlib.file_digest(stream, "sha256").hexdigest(), info["sha256"])
                    self.assertEqual(private["retired/auth.json"], "exclude")
                    self.assertEqual(private["retired/record.txt"], "warn")
                    with zipfile.ZipFile(stream) as archive:
                        self.assertNotIn("retired/auth.json", archive.namelist())
                        self.assertEqual(archive.read("retired/record.txt"), b"only surviving copy")
            self.assertEqual(original.read_bytes(), before)

    def test_verified_subtotals_stay_with_each_store(self):
        from hcm.managed_backup import StorageUsage

        usage = StorageUsage()
        total = 0
        for key in ("library", "safe"):
            files = self.fixture.broker.stores[key]
            approval = self.action("archive", store=key)["approval"]
            self.action("archive", store=key, approval=approval)
            stage = self.root / (key + "-stage")
            archive, = stage.iterdir()
            size = archive.stat().st_size
            total += size
            usage.scan(key, stage)
            self.assertEqual(managed_folders.archive_usage(files), {"bytes": size, "count": 1, "unverified": 0})
            self.assertEqual(usage.result()["categories"][key], size)
            (stage / "unknown").write_bytes(b"unknown")
            self.assertEqual(managed_folders.archive_usage(files)["unverified"], 1)
            with archive.open("r+b") as stream:
                stream.write(b"XX")
            self.assertEqual(managed_folders.archive_usage(files), {"bytes": 0, "count": 0, "unverified": 2})
            self.assertTrue(archive.exists())
        self.assertEqual(usage.result()["logicalBytes"], total)

    def test_held_archive_preserved_without_extracting_automatic_controls(self):
        (self.folder / "cron").mkdir()
        (self.folder / "cron/jobs.json").write_bytes(b"held-control")
        self.action("archive", approval=self.action("archive")["approval"])
        identifier = self.request("GET", "list", "library")[1]["folderArchives"][0]["id"]
        review = self.action("restore", identifier)["approval"]
        managed_guard.durable_record(self.lifecycle.journal.with_name("restored-auth.json"),
                                     {"heldArchives": [managed_guard.reference("library/" + identifier)]})
        self.action("restore", identifier, approval=review, status=409)
        self.action("restore", identifier, status=409)
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.request("GET", "folder-zip", "library", identifier)[0], 200)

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


class FolderEvidenceTests(unittest.TestCase):
    def test_inspection_never_creates_folders_or_follows_replacements(self):
        from hcm import managed_service as service
        from hcm.store_files import CloudImports, DIRECTORY
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            current = root / "current"
            self.assertEqual(service.published_folders(root), {"copyState": "absent"})
            current.mkdir()
            (current / "writer").mkdir()
            (current / "other").symlink_to(root)
            self.assertEqual(service.published_folders(root), {"copyState": "verified", "published": ["writer"]})
            current.rename(root / "before")
            current.symlink_to(root / "before")
            self.assertEqual(service.published_folders(root), {})
            named = root / "profiles/reviewer"
            named.mkdir(parents=True)
            with service.descriptor(root, DIRECTORY) as home, service.descriptor(named, DIRECTORY) as profile:
                profiles = {"default": directory_identity(home), "reviewer": directory_identity(profile)}
                files = CloudImports(home, home, profiles)
                self.assertEqual(service.import_folders(files), dict.fromkeys(profiles, "missing"))
                (root / "imports").mkdir()
                (named / "imports").mkdir()
                self.assertEqual(service.import_folders(files), dict.fromkeys(profiles, "verified"))
                (named / "imports").rmdir()
                (named / "imports").symlink_to(root)
                self.assertEqual(service.import_folders(files)["reviewer"], "unverified")

    def test_exact_installed_text_only(self):
        from hcm import managed_service as service
        with (tempfile.TemporaryDirectory() as temp, patch.object(managed_runtime, "POLICY", Path(temp)),
              patch.object(service, "POLICY_OWNER", (os.getuid(), os.getgid()))):
            for role in ("cloud", "local"):
                path = Path(temp) / role / ".env"
                path.parent.mkdir()
                self.assertEqual(service.guidance_status(role), {"guidance": "pending"})
                expected = service.guidance_bytes(role)
                path.write_bytes(expected)
                path.chmod(0o444)
                self.assertEqual(service.guidance_status(role),
                                 {"guidance": "installed", "instructions": expected.decode().split('"')[1]})
                for bad in (service.guidance_bytes(role, legacy=True), expected + b"SECRET=canary", b"broken"):
                    path.unlink()
                    path.write_bytes(bad)
                    path.chmod(0o444)
                    self.assertEqual(service.guidance_status(role), {"guidance": "recovery"})
                    self.assertEqual(path.read_bytes(), bad)
                path.unlink()
                path.symlink_to("other")
                self.assertEqual(service.guidance_status(role), {"guidance": "recovery"})
                with patch.object(service, "guidance", side_effect=RuntimeError()):
                    self.assertEqual(service.guidance_status(role), {"guidance": "unknown"})

    def test_private_policy_requires_snapshot_digest_and_valid_names(self):
        from hcm.managed_backup import snapshot_dispatch
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "installation/cloud-config.yaml"
            path.parent.mkdir()
            key = str(managed_runtime.POLICY / "cloud/config.yaml")
            for names in ([], ["writer"], ["../canary"], ["writer", "writer"]):
                path.write_text(json.dumps({"kanban": {"dispatch_profiles": names}}))
                boundary = {"files": {key: managed_guard.fingerprint([path])[str(path)]}}
                self.assertEqual(snapshot_dispatch(Path(temp), boundary),
                                 {"cloud": names} if names in ([], ["writer"]) else {})
                path.write_text("{}")
                self.assertEqual(snapshot_dispatch(Path(temp), boundary), {})
