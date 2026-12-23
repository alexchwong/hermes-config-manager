"""CI tests of the real filesystem exchanges and maintenance review binding."""
import errno
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import tempfile
import unittest
import zipfile
from unittest.mock import Mock, call, patch

from hcm import managed_backup, managed_guard, managed_runtime, managed_service, protected_engine
from hcm.privilege import current_plan, managed_plan


class GenerationTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.volumes = {}
        for name in managed_runtime.VOLUMES:
            path = self.root / name / "_data"
            path.mkdir(parents=True)
            (path / "marker").write_text(name + "/saved")
            self.volumes[name] = path
        installation = self.root / "installation"
        installation.mkdir()
        self.boundary = {"schema": 1, "installation": "ab" * 16, "owner": 1000, "image": "original",
                         "network": "original", "files": {"/state/owner.json": "key",
                         "/code/managed_service.py": "old", "/system/hermes-config-manager.service": "unit"}}
        self.snapshot = managed_backup.snapshot(self.root, {**self.volumes, "installation": installation}, self.boundary)
        self.record = managed_backup.backup_record(self.root, self.snapshot.name)
        for path in self.volumes.values():
            (path / "marker").write_text("current")

    def test_partial_exchange_can_be_reversed_after_process_loss(self):
        transaction = secrets.token_hex(16)
        generation = managed_backup.stage_generations(self.snapshot, self.record, self.volumes, transaction)
        exchange = managed_backup.exchange_generation

        def interrupt(live, held):
            exchange(live, held)
            raise RuntimeError("simulated process loss")

        with patch.object(managed_backup, "exchange_generation", side_effect=interrupt):
            with self.assertRaisesRegex(RuntimeError, "process loss"):
                managed_backup.activate_generations(self.volumes, transaction, generation)
        self.assertEqual((self.volumes["library"] / "marker").read_text(), "library/saved")
        self.assertEqual((self.volumes["safe"] / "marker").read_text(), "current")
        managed_backup.activate_generations(self.volumes, transaction, generation, rollback=True)
        managed_backup.activate_generations(self.volumes, transaction, generation, rollback=True)
        for volume in self.volumes.values():
            self.assertEqual((volume / "marker").read_text(), "current")

    def test_unknown_generation_is_refused_before_any_exchange(self):
        transaction = secrets.token_hex(16)
        generation = managed_backup.stage_generations(self.snapshot, self.record, self.volumes, transaction)
        volume = self.volumes["safe"]
        volume.rename(volume.with_name("unrelated"))
        volume.mkdir()
        with self.assertRaises(PermissionError):
            managed_backup.activate_generations(self.volumes, transaction, generation)
        self.assertEqual((self.volumes["library"] / "marker").read_text(), "current")

    def test_corrupted_snapshot_prevents_staging_every_volume(self):
        (self.snapshot / "local-home" / "marker").write_text("corrupt")
        with self.assertRaises(managed_backup.BackupRejected) as rejected:
            managed_backup.stage_generations(self.snapshot, self.record, self.volumes, secrets.token_hex(16))
        self.assertEqual(rejected.exception.code, "backup-changed")
        self.assertFalse(list(self.root.rglob(".hcm-*")))

    def test_prior_code_generation_allowed_but_other_installations_and_storage_layouts_refused(self):
        fresh_code = {**self.boundary, "files": {**self.boundary["files"], "/code/managed_service.py": "new"}}
        self.assertTrue(managed_backup.compatible(self.boundary, fresh_code))
        for key, changed in (("schema", 2), ("installation", "cd" * 16), ("image", "different")):
            with self.subTest(key=key):
                self.assertFalse(managed_backup.compatible(self.boundary, {**fresh_code, key: changed}))

    def test_full_restore_refuses_another_local_model_before_writing(self):
        live = self.root / "local-policy"
        current = {"model": "current", "kanban": {"dispatch_profiles": []}}
        live.write_text(json.dumps(current))
        saved = json.dumps(dict(current, model="previous")).encode()
        (self.root / "local-config.yaml").write_bytes(saved)
        boundary = {"files": {str(live): hashlib.sha256(saved).hexdigest()}}
        with patch.object(managed_service, "policy_paths", return_value={"local": live}), \
                patch.object(managed_service.managed_inference, "policy", return_value=current):
            with self.assertRaisesRegex(PermissionError, "different enforcement"):
                managed_service.replace_storage_metadata(Mock(), self.root, self.root, boundary, rebind=True)
        self.assertEqual(json.loads(live.read_bytes()), current)

    def test_review_binds_backup_and_privileged_path(self):
        selected = self.snapshot.name
        plan = managed_plan(self.root, "a" * 32, "restore", "b" * 64, backup=selected)
        self.assertEqual(plan, current_plan(self.root, plan))
        self.assertEqual(plan["actions"][0][-2:], ["--backup", selected])
        with self.assertRaises(ValueError):
            managed_plan(self.root, "a" * 32, "restore", "b" * 64, backup="../unrelated")


    def test_reviewed_start_resets_only_the_managed_services_rate_counter(self):
        command = [managed_service.SYSTEMD]
        unit = managed_service.SERVICE
        with patch("hcm.managed_service.subprocess.run") as run:
            managed_service.start_after_review()
        self.assertEqual(run.call_args_list, [
            call([*command, "reset-failed", unit], check=True, timeout=30),
            call([*command, "start", unit], check=True, timeout=190),
        ])

    def test_platform_migration_compares_configuration_and_layers_across_engine_image_ids(self):
        runtime = managed_runtime.ManagedDocker(1000, "a" * 32)
        target = managed_runtime.platform_image()
        image = {"Id": "index-id", "Os": "linux", "Architecture": "amd64",
                 "Config": {"Env": ["EXAMPLE=1"]}, "RootFS": {"Type": "layers", "Layers": ["layer-id"]}}
        image.update(Id="sha256:" + "a" * 64, RepoDigests=[managed_runtime.IMAGE])
        equivalent = {**image, "Id": "sha256:" + "b" * 64, "RepoDigests": [target]}
        with patch.object(managed_runtime, "inspect", side_effect=lambda _, ref: {
            managed_runtime.IMAGE: image, target: equivalent
        }[ref]) as inspect:
            images = {}
            for _ in managed_runtime.ROLES:
                self.assertEqual(runtime.compatible_platform_image(image["Id"], images), equivalent["Id"])
            self.assertEqual(inspect.call_count, 2)
            equivalent["RootFS"] = {"Type": "layers", "Layers": ["different-layer"]}
            with self.assertRaises(managed_runtime.RuntimeRefused):
                runtime.compatible_platform_image(image["Id"], {})


class ServiceUpdateTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        self.runtime = Mock(owner=os.getuid(), installation="test-installation")
        self.enterContext(patch.object(managed_service, "STATE", self.state))
        self.enterContext(patch.object(managed_service, "owner_configuration", return_value={"owner": self.runtime.owner}))
        self.enterContext(patch.object(managed_service, "owner_runtime", return_value=({}, self.runtime)))
        self.enterContext(patch.object(managed_service, "RETAINED", self.state / "retained.json"))
        self.enterContext(patch.object(managed_service, "recovery_guard", return_value=Mock()))

    def test_update_reserves_archive_and_two_staged_home_pairs_before_stopping(self):
        roots = {}
        for home in managed_backup.HOMES:
            root = self.state / home
            root.mkdir()
            (root / "data").write_bytes(b"x" * 8192)
            roots[home] = root
        unit = self.state / "service"
        previous = b"fixture unit"
        unit.write_bytes(previous)
        payload = {managed_service.SERVICE: b"updated fixture unit"}
        review = managed_guard.reference(managed_service.digests(payload))
        twice = 2 * sum(managed_backup.tree_bytes(root) for root in roots.values())
        with (patch.object(managed_service, "UNIT_PATH", unit),
              patch.object(managed_service, "SUPPORTED_UNITS", {previous}),
              patch.object(managed_service, "payload", return_value=payload),
              patch.object(managed_runtime, "verify_daemon", return_value=self.state),
              patch.object(managed_service, "home_roots", return_value=roots),
              patch.object(managed_backup.shutil, "disk_usage", return_value=Mock(free=twice + managed_backup.SPACE_MARGIN)),
              patch.object(managed_service, "quiesce", side_effect=AssertionError("update stopped work before checking rollback space"))):
            with self.assertRaises(OSError) as error:
                managed_service.update_service(Mock(expected={"files": {}}, runtime=self.runtime), review)
            self.assertEqual(error.exception.errno, errno.ENOSPC)

    def test_disk_full_recovery_explains_how_to_retry(self):
        record = {"operation": managed_service.UPDATE_OPERATION, "phase": "saved", "archive": {}}
        journal = self.state / "pending-policy.json"
        managed_guard.durable_record(journal, record)
        reference = managed_guard.reference(["update", record])
        with (patch.object(managed_service, "quiesce"), patch.object(managed_service, "check_archive"),
              patch.object(managed_service, "select_package"), patch.object(managed_service, "restore_update",
                           side_effect=OSError(errno.ENOSPC, "fixture full disk"))):
            with self.assertRaisesRegex(protected_engine.EngineRefused, "free space.*retry"):
                managed_service.recover_update(reference)
        self.assertEqual(managed_guard.private_record(journal), record)

    def test_verified_activation_is_only_eligible_for_cleanup(self):
        record = {"operation": managed_service.UPDATE_OPERATION, "phase": "verified", "side": "after", "archive": {}}
        activation = self.state / managed_service.ACTIVATION
        cleanup = self.state / managed_service.CLEANUP
        managed_guard.durable_record(activation, record)
        with (patch.object(managed_backup, "archive_inventory", return_value={}),
              patch.object(managed_service, "finish_update") as finish,
              patch.object(managed_service, "quiesce") as quiesce):
            found = managed_service.recovery_records()
            self.assertEqual(found["state"], "cleanup")
            with self.assertRaisesRegex(protected_engine.EngineRefused, "changed after review"):
                managed_service.uninstall_cancelled_update(found["reference"])
            managed_service.recover_update(found["reference"])
        quiesce.assert_not_called()
        finish.assert_called_once_with(self.runtime, record)
        self.assertFalse(activation.exists())
        self.assertEqual(managed_guard.private_record(cleanup), record)


class HomeArchiveTest(unittest.TestCase):
    """Exercise real files. Docker and installed coverage lives in installed_lifecycle.py."""

    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.state = Path(workspace.name)
        self.roots = {}
        for home in managed_backup.HOMES:
            root = self.state / home
            (root / "profiles/writer").mkdir(parents=True)
            root.chmod(0o700)
            (root / ".env").write_text("SYNTHETIC=" + home)
            (root / ".env").chmod(0o600)
            os.link(root / ".env", root / "same")
            (root / "link").symlink_to("/outside")
            with open(os.path.join(os.fsencode(root), b"odd\xffname"), "wb") as stream:
                stream.write(b"\0" * 5000)
            os.utime(root / ".env", ns=(1, 1_577_934_245_123_456_789))
            self.roots[home] = root
        self.binding = {"owner": 1000, "installation": "ab" * 16, "runtime": "image"}

    def archive(self):
        return managed_backup.create_archive(self.state, managed_backup.reserve_archive(self.state, "uninstall"),
                                             self.roots, self.binding)

    def destinations(self):
        result = {}
        for home in managed_backup.HOMES:
            result[home] = self.state / ("new-" + home)
            result[home].mkdir(mode=0o700)
        return result

    def test_pair_round_trips_exactly_without_replacing_anything(self):
        record = self.archive()
        path, record_path, partial = managed_backup.archive_paths(self.state, record)
        self.assertEqual((path.stat().st_mode & 0o777, record_path.stat().st_mode & 0o777), (0o600, 0o600))
        self.assertFalse(partial.exists())
        targets = self.destinations()
        managed_backup.restore_homes(self.state, record, targets)
        for home, root in self.roots.items():
            self.assertEqual(managed_backup.describe_tree(root), managed_backup.describe_tree(targets[home]))
            self.assertEqual((targets[home] / ".env").stat().st_ino, (targets[home] / "same").stat().st_ino)
            self.assertEqual(os.readlink(targets[home] / "link"), "/outside")
        with self.assertRaises(managed_backup.BackupRejected) as refused:
            managed_backup.restore_homes(self.state, record, targets)
        self.assertEqual(refused.exception.code, "archive-destination")

    def test_one_occupied_home_prevents_writing_the_other(self):
        record, targets = self.archive(), self.destinations()
        (targets["local-home"] / "theirs").write_text("keep")
        with self.assertRaises(managed_backup.BackupRejected):
            managed_backup.restore_homes(self.state, record, targets)
        self.assertEqual(os.listdir(targets["cloud-home"]), [])
        self.assertEqual((targets["local-home"] / "theirs").read_text(), "keep")

    def test_collision_and_failure_preserve_existing_files_and_sources(self):
        target = managed_backup.reserve_archive(self.state, "uninstall")
        path, record_path, partial = managed_backup.archive_paths(self.state, target)
        path.write_text("existing")
        with self.assertRaises(FileExistsError):
            managed_backup.create_archive(self.state, target, self.roots, self.binding)
        self.assertEqual(path.read_text(), "existing")
        self.assertFalse(partial.exists() or record_path.exists())
        with patch.object(managed_backup, "check_members", side_effect=managed_backup.rejected("verification")):
            with self.assertRaises(managed_backup.BackupRejected):
                self.archive()
        with patch.object(managed_backup.shutil, "disk_usage", return_value=shutil._ntuple_diskusage(1, 1, 0)):
            with self.assertRaises(OSError):
                self.archive()
        self.assertEqual(os.listdir(self.state / "backups"), [path.name])

    def rewrite(self, record, change):
        """Forge an archive whose digest matches, to test the parser on its own."""
        path, record_path, _ = managed_backup.archive_paths(self.state, record)
        with zipfile.ZipFile(path) as source:
            members = [(item.filename, source.read(item)) for item in source.infolist()]
        manifest = json.loads(members[0][1])
        members = change(manifest, members) or [("manifest.json", json.dumps(manifest)), *members[1:]]
        with zipfile.ZipFile(path, "w") as output:
            for name, data in members:
                output.writestr(name, data)
        forged = {**record, "size": path.stat().st_size, "digest": hashlib.sha256(path.read_bytes()).hexdigest(),
                  "trees": {home: managed_backup.entries_digest(entries) for home, entries in manifest["homes"].items()}}
        managed_backup.durable_record(record_path, forged)
        return forged

    def test_unsafe_layouts_are_refused_before_any_write(self):
        def renamed(path):
            def change(manifest, members):
                entry = next(item for item in manifest["homes"]["cloud-home"] if item["path"] == ".env")
                entry["path"] = path
            return change

        def oversized(manifest, members):
            next(item for item in manifest["homes"]["cloud-home"] if item["type"] == "file")["size"] += 1

        def linked(manifest, members):
            # A link must never act as the parent of a later entry.
            entries = manifest["homes"]["cloud-home"]
            entries.append({**next(item for item in entries if item["path"] == ".env"), "path": "link/escape"})

        import warnings
        cases = {"escape": renamed("../escape"), "absolute": renamed("/etc/escape"), "nested": renamed("profiles/../../x"),
                 "size": oversized, "link": linked, "extra": lambda manifest, members: [*members, ("extra", b"")],
                 "duplicate": lambda manifest, members: [*members, members[1]], "missing": lambda manifest, members: members[:-1]}
        for name, change in cases.items():
            with self.subTest(name), warnings.catch_warnings():
                warnings.simplefilter("ignore")
                record = self.rewrite(self.archive(), change)
                targets = self.destinations()
                with self.assertRaises(managed_backup.BackupRejected):
                    managed_backup.restore_homes(self.state, record, targets)
                for target in targets.values():
                    self.assertEqual(os.listdir(target), [])
                    target.rmdir()

    def test_temporary_cleanup_keeps_a_different_file_at_the_same_path(self):
        record = self.archive()
        path, record_path, _ = managed_backup.archive_paths(self.state, record)
        path.rename(self.state / "moved")
        path.write_text("foreign")
        with self.assertRaises(PermissionError):
            managed_backup.remove_archive(self.state, record)
        self.assertEqual(path.read_text(), "foreign")
        path.unlink()
        (self.state / "moved").rename(path)
        managed_backup.remove_archive(self.state, record)
        self.assertFalse(path.exists() or record_path.exists())
        managed_backup.remove_archive(self.state, record)

    def test_retiring_a_generation_never_follows_links_or_touches_the_live_home(self):
        transaction, live = "a" * 32, self.state / "volume/_data"
        live.mkdir(parents=True)
        wrapper = live.parent / (".hcm-" + transaction)
        wrapper.mkdir(mode=0o700)
        shutil.copytree(self.roots["cloud-home"], wrapper / "generation", symlinks=True)
        outside = self.state / "outside"
        outside.mkdir()
        (outside / "keep").write_text("keep")
        (wrapper / "generation/profiles/escape").symlink_to(outside)
        held = managed_backup.identity(wrapper / "generation")
        with self.assertRaises(PermissionError):
            managed_backup.remove_generation(live, transaction, [managed_backup.identity(live)])
        self.assertTrue((wrapper / "generation/.env").exists())
        managed_backup.remove_generation(live, transaction, [held])
        self.assertFalse(wrapper.exists())
        self.assertEqual((outside / "keep").read_text(), "keep")
        self.assertTrue(live.is_dir())

    def test_inventory_labels_incompatible_and_unverified_entries(self):
        good = self.archive()
        self.binding = {**self.binding, "installation": "cd" * 16}
        self.archive()
        (self.state / "backups/unknown.zip").write_text("x")
        found = managed_backup.archive_inventory(self.state, "ab" * 16, 1000, {"image"})
        self.assertEqual([row["id"] for row in found["archives"] if row["compatible"]], [good["id"]])
        self.assertEqual((len(found["archives"]), found["unverified"]), (2, 1))
