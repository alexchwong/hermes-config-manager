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

    def test_storage_inspection_is_read_only_and_counts_physical_files_once(self):
        plan = managed_plan(self.root, "a" * 32, "inspect-storage")
        self.assertEqual(plan, current_plan(self.root, plan))
        self.assertEqual(plan["actions"][0][-1], "inspect-storage")
        for invalid in ({"mode": "delete"}, {"reference": "a" * 64}, {"choice": "fresh"}):
            with self.assertRaises(ValueError):
                managed_plan(self.root, "a" * 32, "inspect-storage", **invalid)
        first, second = self.volumes["safe"], self.volumes["library"]
        data = first / "extra"
        data.write_bytes(b"shared")
        os.link(data, second / "link")
        (first / "alias").symlink_to(self.snapshot, target_is_directory=True)
        usage = managed_backup.StorageUsage()
        for key, path in (("safe", first), ("library", second)):
            usage.scan(key, path)
        result = usage.result()
        self.assertEqual(result["logicalBytes"], 6 + (first / "alias").lstat().st_size + sum((p / "marker").stat().st_size for p in (first, second)))
        self.assertEqual(result["sharedBytes"], 6)
        self.assertFalse(result["lowerBound"])
        self.assertEqual(result["incomplete"], [])
        self.assertIsNone(result["reclaimableBytes"])

    def test_portable_tuple_and_private_batch_fail_closed(self):
        header = dict(kind="hcm-portable", format=1, layout=1, runtime=managed_runtime.IMAGE)
        managed_runtime.portable_header(header)
        for key, value in (("kind", "uninstall"), ("format", True), ("layout", 1.0),
                           ("runtime", "unknown"), ("layout", 2), ("format", None)):
            with self.assertRaises(ValueError):
                managed_runtime.portable_header({**header, key: value})
        with patch.object(managed_runtime, "run_engine") as engine:
            for path in ("/absolute", "other/../profile", "./alias", "a//b"):
                with self.assertRaises(ValueError):
                    managed_runtime.private_path_batch([path])
            engine.assert_not_called()
            engine.return_value = b"[true, false]"
            names = ["auth.json", "private-name.txt"]
            self.assertEqual(managed_runtime.private_path_batch(names), [True, False])
            self.assertNotIn("private-name.txt", str(engine.call_args.args))
            self.assertNotIn("--mount", engine.call_args.args)
            self.assertEqual(json.loads(engine.call_args.kwargs["payload"]), names)
            for reply in (b"not JSON", b"[]", b"[0,1]", b"[true]", b"null"):
                engine.return_value = reply
                with self.assertRaises(managed_runtime.RuntimeRefused):
                    managed_runtime.private_path_batch(names)

    def test_snapshot_owner_unit_and_verified_predecessor(self):
        units = managed_service.SUPPORTED_UNITS
        unit = "/system/hermes-config-manager.service"
        owner = "/state/owner.json"

        def revision(data):
            return {**self.boundary, "files": {unit: hashlib.sha256(data).hexdigest(), owner: "binding"}}

        current = revision(units[0])
        self.assertIn("FileDescriptorStorePreserve=yes", managed_service.UNIT)
        # An orderly stop must not kill ss or Docker helpers while guard.check
        # still needs their result. Keep the final group-wide forced stop.
        self.assertEqual([line for line in managed_service.UNIT.splitlines() if line.startswith("KillMode=")],
                         ["KillMode=mixed"])
        self.assertNotIn("SendSIGKILL=no", managed_service.UNIT)
        for older in (managed_service.UNIT.encode(), managed_service.REVISION_8.encode(),
                      managed_service.REVISION_5.encode(), managed_service.REVISION_4.encode(),
                      managed_service.UNIT_WITH_LOOPBACK.encode()):
            self.assertTrue(managed_backup.compatible(revision(older), current, units))
        self.assertFalse(managed_backup.compatible(revision(managed_service.PREVIOUS_UNIT.encode()), current, units))
        self.assertFalse(managed_backup.compatible(current, revision(units[1]), units))
        self.assertFalse(managed_backup.compatible(revision(b"unknown"), current, units))
        for changed in ("drift", None):
            other = revision(units[0])
            if changed:
                other["files"][owner] = changed
            else:
                del other["files"][owner]
            self.assertFalse(managed_backup.compatible(other, current, units))

    def test_backup_inspection_rehashes_snapshot_and_never_mutates_it(self):
        def scan():
            usage = managed_backup.StorageUsage()
            items = managed_backup.inspect_backups(self.root, usage, self.boundary, set(), self.volumes, ())
            return items, usage.result()

        items, totals = scan()
        self.assertTrue(items[0]["compatible"])
        self.assertGreater(totals["categories"]["snapshot"], 0)
        changed = self.snapshot / "safe/marker"
        changed.write_bytes(b"changed")
        items, totals = scan()
        self.assertEqual(items, [])
        self.assertTrue(totals["lowerBound"])
        self.assertEqual(changed.read_bytes(), b"changed")

    def test_keep_envelope_refuses_old_reinstall_and_removal_choices(self):
        retained = self.root / "retained.json"
        with (patch.object(managed_service, "STATE", self.root),
              patch.object(managed_service, "RETAINED", retained),
              patch.object(managed_service, "owner_runtime", return_value=({}, Mock())),
              patch.object(managed_runtime, "verify_daemon") as daemon):
            for phase in ("prepare", "removing", "kept", "purging", "backups-only", "reinstalling"):
                record = {"schema": 2, "mode": "keep", "removed": False, "phase": phase, "steps": {}}
                managed_guard.durable_record(retained, record)
                reference = managed_service.removal_reference(record)
                for mode in ("backup", "delete"):
                    with self.assertRaises(protected_engine.EngineRefused):
                        managed_service.resume_uninstall(reference, mode)
                for choice in ("fresh", "a" * 32):
                    with self.assertRaises(protected_engine.EngineRefused):
                        managed_service.begin_reinstall(Mock(), record, choice, reference)
                self.assertEqual(managed_guard.private_record(retained), record)
            daemon.assert_not_called()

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

    def test_inspect_storage_includes_older_generations_and_rechecks_identities(self):
        from hcm.store_files import directory_identity, DIRECTORY
        from hcm.publication import descriptor

        inventory = {}
        volumes = {}
        for key in managed_runtime.VOLUMES:
            root = self.state / key / "_data"
            root.mkdir(parents=True)
            (root / "private-marker").write_bytes(b"123")
            if key in managed_runtime.ORIGINAL_VOLUMES:
                (root / ".staging").mkdir(mode=0o700)
                (root / "files").mkdir()
            with descriptor(root, DIRECTORY) as fd:
                volumes[key] = directory_identity(fd)
            inventory[key] = {"data": volumes[key]}
        previous = self.state / "safe" / (".hcm-" + "a" * 32) / "generation"
        previous.mkdir(parents=True)
        (previous / "private-history").write_bytes(b"12345")
        boundary = {"owner": self.runtime.owner, "installation": self.runtime.installation, "volumes": volumes}
        managed_guard.durable_record(self.state / "boundary.json", boundary)
        self.runtime.volume.side_effect = lambda root, key: root / key / "_data"
        self.runtime.stores.side_effect = lambda **kw: managed_runtime.ManagedDocker.stores(self.runtime, **kw)
        self.runtime.volume_inventory.return_value = inventory
        with (patch.object(managed_runtime, "verify_daemon", return_value=self.state),
              patch.object(managed_guard, "inventory", return_value=boundary),
              patch.object(managed_runtime, "run_engine", side_effect=AssertionError("unexpected mutation"))):
            report = managed_service.inspect_storage()
            self.assertEqual(report["logicalBytes"], 20)
            self.assertEqual(report["categories"]["olderGenerations"], 5)
            self.assertNotIn("private-marker", json.dumps(report))
            self.assertFalse(report["lowerBound"])
            self.runtime.volume_inventory.side_effect = [inventory, {}]
            with self.assertRaises(PermissionError):
                managed_service.inspect_storage()
            (self.state / "pending-folder.json").touch()
            with self.assertRaises(PermissionError):
                managed_service.inspect_storage()

    def test_missing_configuration_cannot_hide_survivors_or_scan_failure(self):
        with (patch.object(managed_service, "owner_configuration", side_effect=FileNotFoundError),
              patch.object(managed_service, "CODE", self.state / "code"),
              patch.object(managed_service, "UNIT_PATH", self.state / "unit"),
              patch.dict(os.environ, SUDO_UID="1000"),
              patch.object(managed_runtime, "verify_daemon", return_value=self.state),
              patch.object(managed_runtime, "run_engine", return_value=b"") as engine):
            self.assertEqual(managed_service.recovery_records()["detailState"], "absent")
            engine.return_value = (managed_runtime.VOLUMES["safe"] + "\n").encode()
            with self.assertRaises(protected_engine.EngineRefused):
                managed_service.recovery_records()
            engine.side_effect = managed_runtime.RuntimeRefused("unavailable")
            with self.assertRaises(managed_runtime.RuntimeRefused):
                managed_service.recovery_records()
            (self.state / "backups").mkdir()
            with self.assertRaises(protected_engine.EngineRefused):
                managed_service.recovery_records()

    def test_unknown_removal_never_uses_legacy_or_empty_projection(self):
        for record in ({"schema": 3, "removed": True}, {"schema": 2, "mode": "unknown", "removed": True},
                       {"schema": 2, "mode": "backup", "phase": "prepare", "removed": True}):
            managed_guard.durable_record(managed_service.RETAINED, record)
            with self.assertRaises(protected_engine.EngineRefused):
                managed_service.recovery_records()
        (self.state / managed_service.DATA_JOURNAL).touch()
        self.assertEqual(managed_service.recovery_records()["state"], "maintenance")
        (self.state / "incident.json").touch()
        self.assertEqual(managed_service.recovery_records()["state"], "incident")

    def test_preparation_blocks_other_clients_and_legacy_recovery_even_after_restart(self):
        journal = self.state / managed_service.DATA_JOURNAL
        change = {"transaction": "b" * 32, "operation": "portable-restore", "phase": "prepare"}
        invoked = Mock()
        with managed_service.state_lock():
            managed_guard.durable_record(journal, change)
            with self.assertRaises(protected_engine.EngineRefused), managed_service.state_lock():
                self.fail("A competing installer entered preparation")
        for _ in range(2):
            with self.assertRaises(PermissionError), managed_service.file_access():
                self.fail("File broker entered preparation")
            for start in (True, False):
                with self.assertRaises(PermissionError):
                    managed_service.session_action(invoked)(start=start)
            with patch.object(managed_service, "CODE", Path(managed_service.__file__).resolve().parents[1]):
                with self.assertRaisesRegex(PermissionError, "Interrupted maintenance"):
                    managed_service.serve()
            with self.assertRaisesRegex(PermissionError, "matching HCM package"):
                managed_service.interrupted_change()
            with self.assertRaisesRegex(PermissionError, "matching HCM package"):
                managed_service.recover_data(Mock(), managed_guard.reference(change))
            self.assertEqual(managed_guard.private_record(journal), change)
        invoked.assert_not_called()
        for operation in managed_service.DATA_OPERATIONS:
            original = {**change, "operation": operation}
            managed_guard.durable_record(journal, original)
            self.assertEqual(managed_service.interrupted_change(), original)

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

    def test_interrupted_deletion_only_resumes_after_exact_fresh_confirmation(self):
        first, second = self.archive(), self.archive()
        runtime = Mock(owner=self.binding["owner"], installation=self.binding["installation"])
        config = self.state / "owner.json"
        managed_guard.durable_record(config, self.binding)
        boundary = {**self.binding, "files": managed_guard.fingerprint([config])}
        managed_guard.durable_record(self.state / "boundary.json", boundary)
        for name, value in dict(STATE=self.state, RETAINED=self.state / "retained.json",
                                CONFIG=config, RUNTIMES={"image"}).items():
            self.enterContext(patch.object(managed_service, name, value))
        self.enterContext(patch.object(managed_service, "owner_runtime", return_value=(self.binding, runtime)))
        self.enterContext(patch.object(managed_runtime, "verify_daemon", return_value=self.state))
        self.enterContext(patch.object(managed_guard, "inventory", return_value=boundary))
        review = self.enterContext(patch.object(managed_service, "confirm_private", return_value=False))
        operation = ("delete-backup", first["id"])
        journal = self.state / managed_service.DATA_JOURNAL
        with self.assertRaises(PermissionError):
            managed_service.delete_managed(*operation)
        self.assertFalse(journal.exists())
        remove = managed_backup.retire_object
        def fail(*args, **kwargs):
            remove(*args, **kwargs)
            raise OSError("lost acknowledgement")
        review.return_value = True
        with patch.object(managed_backup, "retire_object", side_effect=fail), self.assertRaises(OSError):
            managed_service.delete_managed(*operation)
        self.assertTrue(managed_guard.private_record(journal)["intent"])
        with self.assertRaises(protected_engine.EngineRefused):
            managed_service.delete_managed("delete-backups", None)
        review.return_value = False
        with self.assertRaises(PermissionError):
            managed_service.delete_managed(*operation)
        review.return_value = True
        managed_service.delete_managed(*operation)
        self.assertEqual(review.call_count, 4)
        self.assertFalse(journal.exists())
        self.assertEqual(len(list((self.state / "backups").iterdir())), 2)
        self.assertTrue(managed_backup.archive_paths(self.state, second)[0].exists())
        managed_service.delete_managed("delete-backups", None)
        self.assertEqual(review.call_args.args[1], "DELETE BACKUPS")
        self.assertFalse(list((self.state / "backups").iterdir()))

    def test_permanent_review_binds_side_record_and_preserves_survivors(self):
        first, second = self.archive(), self.archive()
        def scan():
            return managed_backup.permanent_inventory(self.state, self.binding, {"image"}, (), ())
        inventory = scan()
        self.assertEqual(set(inventory), {first["id"], second["id"]})
        for name, reviewed in inventory[first["id"]]["objects"].items():
            path = self.state / "backups" / name
            managed_backup.retire_object(path, reviewed)
            managed_backup.retire_object(path, reviewed, interrupted=True)
        self.assertEqual(scan(), {second["id"]: inventory[second["id"]]})
        path, _, _ = managed_backup.archive_paths(self.state, second)
        original = path.read_bytes()
        path.unlink()
        path.write_bytes(original)
        with self.assertRaises(managed_backup.BackupRejected):
            managed_backup.retire_object(path, inventory[second["id"]]["objects"][path.name])
        with self.assertRaises(managed_backup.BackupRejected):
            scan()
        self.assertEqual(path.read_bytes(), original)

    def test_storage_inspection_refuses_same_size_corruption(self):
        record = self.archive()
        path, _, _ = managed_backup.archive_paths(self.state, record)

        def scan():
            return managed_backup.inspect_backups(self.state, managed_backup.StorageUsage(),
                                                  self.binding, {"image"}, (), ())

        self.assertTrue(scan()[0]["compatible"])
        with path.open("r+b") as stream:
            stream.write(b"XX")
        self.assertEqual(scan(), [])
        self.assertTrue(path.exists())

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


class PortablePolicyTest(unittest.TestCase):
    def test_profile_relative_classification_in_both_roles_and_folder_zips(self):
        policy = managed_backup.portable_policy
        paths = ["auth.json", "config.yaml.2026-01-01", "2026-02-01-config.yaml", ".netrc",
                 "auth.json.corrupt", "cert.pem", "home/notes.txt", "config.yaml", "cron/jobs.json",
                 "plugins/foo/plugin.yaml", "runtime/provider-plugins/foo", ".cargo/credentials.toml",
                 ".config/rclone/rclone.conf", "tools/token.json", "ordinary.txt"]
        expected = ["exclude"] * 7 + ["settings", "pause"] + ["hold"] * 2 + ["warn"] * 4
        with patch.object(managed_runtime, "private_path_batch",
                          side_effect=lambda names: [name == "home/notes.txt" for name in names]) as probe:
            for source in managed_backup.HOMES:
                for prefix in ("", "profiles/sales/"):
                    actual = policy(source, [prefix + path for path in paths], {"sales"})
                    self.assertEqual(list(actual.values()), expected)
                    probe.assert_called_with(paths)
            for store in ("library", "safe"):
                for inner in (False, True):
                    names = ["profiles/sales/" + path for path in paths]
                    actual = policy(store, names, folder_archive=inner)
                    probe.assert_called_with(names)
                    self.assertEqual(list(actual.values()), ["exclude"] * 6 + ["warn"] * 9)

    def test_aliases_unknown_profile_private_parent_and_batch_bounds(self):
        policy = managed_backup.portable_policy
        with patch.object(managed_runtime, "private_path_batch",
                          side_effect=lambda names: [name == "vault" for name in names]) as probe:
            for paths in (["../secret"], ["profiles/unverified/file"], ["A", "a"], ["e\u0301", "é"],
                          ["dir//file"], ["x\\y"], ["/abs"], ["a\0b"]):
                with self.assertRaises(managed_backup.BackupRejected):
                    policy("local-home", paths)
            probe.assert_not_called()
            names = ["vault/child", "vault"] + [f"doc-{i}" for i in range(600)]
            result = policy("safe", names)
            self.assertEqual(result["vault/child"], "exclude")
            self.assertEqual(probe.call_count, 2)
            self.assertTrue(all(len(c.args[0]) <= 512 for c in probe.call_args_list))


    def test_four_sources_exclude_private_digests_and_refuse_aliases_in_either_order(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory, patch.object(
                managed_runtime, "private_path_batch", side_effect=lambda paths: [False] * len(paths)):
            for source in (*managed_backup.HOMES, "safe", "library"):
                root = Path(directory) / source
                root.mkdir()
                secret = root / "auth.json"
                secret.write_bytes(b"private marker")
                (root / "notes.txt").write_text("ordinary")
                (root / "reference").symlink_to("notes.txt")
                entries, private = managed_backup.portable_tree(source, root)
                self.assertNotIn(hashlib.sha256(secret.read_bytes()).hexdigest(), json.dumps(entries))
                self.assertEqual(private["auth.json"], "exclude")
                self.assertEqual(private["reference"], "warn")
                for alias in (root / "a", root / "z", Path(directory) / "outside"):
                    alias.hardlink_to(secret)
                    with self.assertRaises(managed_backup.BackupRejected):
                        managed_backup.portable_tree(source, root)
                    alias.unlink()
                (root / "alias").symlink_to("auth.json")
                with self.assertRaises(managed_backup.BackupRejected):
                    managed_backup.portable_tree(source, root)


class KeepDataTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.code = self.root / "code"
        (self.code / "hcm").mkdir(parents=True)
        self.package = self.code / "hcm" / "managed_service.py"
        self.unit = self.root / "unit"
        self.config = self.state / "owner.json"
        self.retained = self.state / "retained.json"
        self.assignments = self.state / "profile-folders.json"
        managed_guard.durable_record(self.assignments, {"local/default": {"folder": [123]}})
        self.paths = {}
        for role in managed_runtime.ROLES:
            path = self.root / role / "config.yaml"
            path.parent.mkdir()
            self.paths[role] = path
        for path in (self.config, self.package, self.unit, *self.paths.values()):
            path.write_bytes(b"fixture")
        for name, value in dict(CODE=self.code, STATE=self.state, CONFIG=self.config, RETAINED=self.retained,
                                UNIT_PATH=self.unit, MODEL_ROUTE=self.state / "route.json").items():
            self.enterContext(patch.object(managed_service, name, value))
        self.runtime = Mock(owner=1001, installation="original")
        self.runtime.holders.return_value = {}
        self.stores = {key: {"directory": [i], "data": [i+20]} for i, key in enumerate(managed_runtime.VOLUMES)}
        self.runtime.volume_inventory.side_effect = lambda root, keys=managed_runtime.VOLUMES: {
            key: self.stores[key] for key in keys}
        self.roles = {name: "id-" + name for name in managed_runtime.ROLES}
        self.present = {value: managed_runtime.ROLES[key]["name"] for key, value in self.roles.items()}
        self.network = {managed_runtime.CLOUD_NETWORK: "network"}
        self.runtime.network.return_value = "network"
        self.record = dict(schema=2, mode="keep", capability=managed_service.KEEP, removed=False,
                           phase="removing", archive=None, steps={}, stores=dict(self.stores), worker=None, archived={},
                           assignments=managed_service.assignment_fingerprint(),
                           boundary=dict(roles=self.roles, owner=1001, installation="original", network="network",
                                         volumes={k: v["data"] for k, v in self.stores.items()},
                                         files=managed_guard.fingerprint([self.config, self.package, self.unit, *self.paths.values()])))
        for func, value in dict(quiet_volumes=None, no_volume_writers=None, check_keep_directories=None,
                                policy_paths=self.paths, containers_present=self.present, managed_networks=self.network,
                                guidance=None, owner_runtime=({}, self.runtime), retire_package=None).items():
            self.enterContext(patch.object(managed_service, func, return_value=value))
        self.enterContext(patch.object(managed_service.subprocess, "run")).return_value.stdout = b""
        self.enterContext(patch.object(managed_runtime, "verify_daemon", return_value=self.root))
        self.enterContext(patch.object(managed_runtime, "inspect", side_effect=lambda kind, identity: {
            "Id": identity, "State": {"Running": False}, "Config": {"Labels": {managed_runtime.LABEL: "original"}}}))
        self.enterContext(patch.object(managed_service, "replace_private", side_effect=lambda p, b, m: (p.write_bytes(b), p.chmod(m))))
        self.engine = self.enterContext(patch.object(managed_runtime, "run_engine", side_effect=self.remove))
        self.interrupt = False
        managed_guard.durable_record(self.retained, self.record)

    def remove(self, kind, action, identity):
        self.assertEqual(action, "rm")
        if kind == "container":
            self.present.pop(identity)
        elif kind == "network":
            self.network.clear()
        else:
            self.fail("Unexpected removal " + kind)
        if self.interrupt:
            self.interrupt = False
            raise RuntimeError("power loss")

    def test_interrupt_replay_drift_and_reuse_preserve_all_assignments(self):
        before = self.assignments.read_bytes()
        self.interrupt = True
        with self.assertRaises(protected_engine.EngineRefused):
            managed_service.resume_uninstall(managed_service.removal_reference(self.record), "keep")
        remaining = managed_service.retention_record()
        with self.assertRaises(protected_engine.EngineRefused):
            managed_service.resume_uninstall(managed_service.removal_reference(self.record), "keep")
        managed_service.resume_uninstall(managed_service.removal_reference(remaining), "keep")
        completed = managed_service.retention_record()
        self.assertFalse(completed["removed"])
        self.assertEqual(completed["phase"], "kept")
        self.assertFalse(self.package.exists())
        self.assertFalse(self.unit.exists())
        self.assertTrue(self.package.parent.exists())
        self.assertEqual(self.assignments.read_bytes(), before)
        self.assertEqual(self.engine.call_count, 3)
        self.assertIsNone(completed["archive"])
        ref = managed_service.removal_reference(completed)
        with patch.dict(self.stores, {"safe": {"data": [777]}}), self.assertRaises(protected_engine.EngineRefused):
            managed_service.begin_reuse(self.runtime, completed, self.root, ref)
        managed_guard.durable_record(self.assignments, {})
        with self.assertRaises(protected_engine.EngineRefused):
            managed_service.begin_reuse(self.runtime, completed, self.root, ref)
        self.assignments.write_bytes(before)
        with patch.object(managed_service, "payload", return_value={"file": b"new version"}):
            managed_service.begin_reuse(self.runtime, completed, self.root, ref)
            self.assertEqual(managed_service.retention_record()["phase"], "reinstalling")
            with self.assertRaises(protected_engine.EngineRefused):
                managed_service.begin_reuse(self.runtime, completed, self.root, ref)
            managed_service.begin_reuse(self.runtime, completed, self.root, managed_service.removal_reference(completed))
        self.assertEqual(self.assignments.read_bytes(), before)

    def test_retained_purge_resumes_only_for_original_volumes_and_keeps_legacy_zip(self):
        from contextlib import nullcontext
        managed_service.resume_uninstall(managed_service.removal_reference(self.record), "keep")
        volumes = {key: self.root / ("volume-" + key) / "_data" for key in self.stores}
        for path in volumes.values():
            path.mkdir(parents=True)
            (path / "marker").write_bytes(b"retained")
        homes = {key: volumes[key] for key in managed_backup.HOMES}
        for path in homes.values():
            path.chmod(0o700)
        archive = managed_backup.create_archive(self.state, managed_backup.reserve_archive(self.state, "uninstall"),
                    homes, {"owner": self.runtime.owner, "installation": self.runtime.installation,
                            "runtime": managed_runtime.IMAGE})
        self.runtime.volume.side_effect = lambda root, key: volumes[key]
        self.runtime.volume_gone.side_effect = lambda root, key: not volumes[key].exists()
        self.runtime.stores.return_value = nullcontext({key: Mock(staging=volumes[key] / ".staging")
                                                       for key in managed_runtime.ORIGINAL_VOLUMES})
        for key in managed_runtime.ORIGINAL_VOLUMES:
            (volumes[key] / ".staging").mkdir()
        self.enterContext(patch.object(managed_service, "root_directory"))
        self.enterContext(patch.object(managed_service, "confirm_private", return_value=True))
        self.interrupt = True
        def remove(kind, action, name, timeout):
            self.assertEqual((kind, action), ("volume", "rm"))
            key = next(key for key, volume in managed_runtime.VOLUMES.items() if volume == name)
            shutil.rmtree(volumes[key].parent)
            if self.interrupt:
                self.interrupt = False
                raise RuntimeError("lost reply")
        self.engine.side_effect = remove
        with self.assertRaisesRegex(RuntimeError, "lost reply"):
            managed_service.delete_managed("delete-retained", None)
        with patch.dict(self.stores, {"safe": {"data": [77]}}), self.assertRaises(protected_engine.EngineRefused):
            managed_service.delete_managed("delete-retained", None)
        managed_service.delete_managed("delete-retained", None)
        record = managed_service.retention_record()
        self.assertFalse(record["removed"])
        self.assertFalse(self.assignments.exists())
        self.assertTrue(all(not path.exists() for path in volumes.values()))
        self.assertEqual(record["mode"], "backups-only")
        managed_service.begin_reinstall(self.runtime, record, archive["id"], managed_service.removal_reference(record))
        for key, path in volumes.items():
            path.mkdir(parents=True, mode=0o700)
            record["reinstall"]["volumes"][key] = [managed_backup.identity(path)]
        managed_service.verify_removed(self.runtime, record, self.root)
        (volumes["safe"] / "unexpected").touch()
        with self.assertRaises(protected_engine.EngineRefused):
            managed_service.verify_removed(self.runtime, record, self.root)
        (volumes["safe"] / "unexpected").unlink()
        managed_service.restore_reinstall(self.runtime, record)
        managed_service.restore_reinstall(self.runtime, record)
        for path in homes.values():
            self.assertEqual((path / "marker").read_bytes(), b"retained")
        managed_service.check_archive(archive)

    def test_reuse_does_not_create_missing_file_store_sections(self):
        runtime = managed_runtime.ManagedDocker(1001, "a" * 32)
        with self.assertRaises(FileNotFoundError):
            runtime.prepare_file_volume(self.root, reuse=True)
        self.assertFalse((self.root / "files").exists())


class PortableSettingsTest(unittest.TestCase):
    def test_typed_rebuild_excludes_keys_urls_dispatch_and_unchecked_fields(self):
        raw = b"""model:
  provider: openrouter
  default: org/model
  api_key: fixture-secret
  key_env: SECRET_POINTER
  base_url: https://user:pass@example.org
  temperature: 0.5
  extra: {command: run}
agent: {max_turns: 12, shell: run}
kanban: {dispatch_profiles: [sales]}
display: {compact: true}
"""
        data, dropped = managed_backup.portable_settings(raw)
        self.assertEqual(json.loads(data), {"model": {"provider": "openrouter", "default": "org/model",
                                                        "temperature": 0.5}, "agent": {"max_turns": 12},
                                             "display": {"compact": True}})
        self.assertEqual(dropped, ["agent.shell", "kanban", "model.api_key", "model.base_url",
                                   "model.extra", "model.key_env"])
        self.assertEqual(managed_backup.portable_settings(data), (data, []))

    def test_settings_alias_tags_ambiguous_fields_and_limits(self):
        for data in (b"model: &a [*a]", b"model: !!str 42", b"agent: {max_turns: 1, max_turns: 2}",
                     b"model: one\nmodel: two", b"model: " + b"[" * 40 + b"]" * 40, b"x" * (512 * 1024 + 1)):
            with self.assertRaises(managed_backup.BackupRejected):
                managed_backup.portable_settings(data)


class PortableSwitchTest(unittest.TestCase):
    def setUp(self):
        from contextlib import nullcontext
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root / "state"
        self.state.mkdir()
        self.paths = {role: self.root / role / "policy" for role in managed_runtime.ROLES}
        for path in self.paths.values():
            path.parent.mkdir()
            path.write_bytes(b"before")
        self.roots = {key: self.root / key / "_data" for key in managed_runtime.VOLUMES}
        for path in self.roots.values():
            path.mkdir(parents=True)
            (path / "marker").write_text("old")
        self.guard = Mock(blocked=False)
        self.guard.runtime.owner = 1001
        self.guard.runtime.installation = "installation"
        self.guard.runtime.stores.return_value = nullcontext({})
        self.guard.runtime.profiles.return_value = {"default": [1]}
        self.guard.expected = self.inventory()
        self.enterContext(patch.object(managed_guard, "inventory", side_effect=self.inventory))
        for name, value in dict(STATE=self.state, MODEL_ROUTE=self.state / "route",
                                RETAINED=self.state / "retained.json").items():
            self.enterContext(patch.object(managed_service, name, value))
        for name, value in dict(no_volume_writers=None, quiet_volumes=None, policy_paths=self.paths,
                                imported_assignments={}, provision_gateway_token=None).items():
            self.enterContext(patch.object(managed_service, name, return_value=value))
        self.enterContext(patch.object(managed_backup, "stage_portable", side_effect=self.stage))

    def inventory(self, *_):
        return {"owner": 1001, "installation": "installation",
                "volumes": {key: managed_backup.identity(root) for key, root in self.roots.items()},
                "files": managed_guard.fingerprint(self.paths.values())}

    def stage(self, stream, directory, *_):
        roots = {key: directory / key for key in self.roots}
        for path in roots.values():
            path.mkdir()
            (path / "marker").write_text("new")
        (directory / "held").mkdir()
        return roots

    def switch(self):
        import io
        managed_service.switch_portable(self.guard, self.root, self.roots, io.BytesIO(b"verified"),
                                        {"folders": {}}, {}, hashlib.sha256(b"verified").hexdigest())

    def test_prepared_digest_failure_leaves_no_stranded_directory(self):
        import io
        record = {"transaction": "a"*32, "before": self.guard.expected,
                  "operation": managed_service.PORTABLE_OPERATION}
        managed_service.portable_checkpoint(record, "prepared")
        directory = managed_service.portable_transaction(record)
        pipe = self.roots["cloud-home"] / "fifo"
        os.mkfifo(pipe)

        def run():
            stream = io.BytesIO(b"verified")
            managed_service.switch_portable(self.guard, self.root, self.roots, stream, {"folders": {}},
                                            {}, hashlib.sha256(stream.getvalue()).hexdigest(), prepared=record)
        with self.assertRaises(ValueError):
            run()
        self.assertFalse(directory.exists())
        pipe.unlink()
        directory.mkdir(mode=0o700)
        (directory / "foreign").touch()
        with self.assertRaises(managed_service.protected_engine.EngineRefused):
            run()
        (directory / "foreign").unlink()
        with self.assertRaises(managed_service.protected_engine.EngineRefused):
            run()  # No intent preceded this directory, even though it is empty.
        directory.rmdir()
        with patch.object(Path, "mkdir", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                run()
        record = managed_guard.private_record(self.state / managed_service.DATA_JOURNAL)
        directory.mkdir(mode=0o700)
        run()
        self.assertTrue(all((root / "marker").read_text() == "new" for root in self.roots.values()))

    def test_installed_rollback_restarts_only_verified_prior_service(self):
        import io
        service = managed_service
        self.state.chmod(0o700)
        self.guard.worker = None
        config = self.state / "owner"
        config.touch()
        for name, value in dict(CONFIG=config).items():
            self.enterContext(patch.object(service, name, value))
        for name, value in dict(owner_runtime=({}, self.guard.runtime), installed_payload_matches=True,
                                confirm_private=True, removal_review=("review", None)).items():
            self.enterContext(patch.object(service, name, return_value=value))
        self.enterContext(patch.object(managed_guard, "Guard", return_value=self.guard))
        self.enterContext(patch.object(service.subprocess, "run"))
        restart = self.enterContext(patch.object(service, "start_after_review"))
        self.enterContext(patch.object(managed_backup, "stage_portable", side_effect=ValueError("stage failure")))

        def handoff(fd, record, stream):
            service.switch_portable(self.guard, self.root, self.roots, stream,
                                    {"folders": {}}, {}, record["source"], prepared=record)

        with patch.object(service, "run_portable_handoff", side_effect=handoff), service.state_lock() as fd:
            with self.assertRaisesRegex(ValueError, "stage failure"):
                service.restore_locked(self.root, fd, io.BytesIO(b"verified"),
                                       hashlib.sha256(b"verified").hexdigest(), self.root, 1001)
        restart.assert_called_once_with()
        self.assertFalse(service.pending_maintenance())
        self.assertEqual(self.inventory(), self.guard.expected)

    def test_activation_retry_does_not_repeat_exchanges_or_token_publication(self):
        auth = {"generation": "a"*32}
        managed_guard.durable_record(self.state / managed_service.PORTABLE_AUTH, auth)
        managed_guard.durable_record(self.state / "boundary.json", self.guard.expected)
        marker = self.state / managed_service.PORTABLE_ENABLE
        managed_guard.durable_record(marker, {"boundary": self.guard.expected, "ownerState": managed_backup.identity(self.root),
                                             "auth": managed_guard.reference(auth)})
        self.enterContext(patch.object(managed_service, "confirm_private", return_value=True))
        self.enterContext(patch.object(managed_service, "owner_runtime", return_value=({}, self.guard.runtime)))
        self.enterContext(patch.object(managed_service, "installed_payload_matches", return_value=True))
        self.enterContext(patch.object(managed_guard, "Guard", return_value=self.guard))
        self.guard.expected["roles"] = {}
        self.enterContext(patch.object(managed_guard, "inventory", return_value=self.guard.expected))
        managed_guard.durable_record(self.state / "boundary.json", self.guard.expected)
        managed_guard.durable_record(marker, {**managed_guard.private_record(marker), "boundary": self.guard.expected})
        with patch.object(managed_service, "enable_protected_service", side_effect=[OSError("offline"), None]), \
                patch.object(managed_service, "publish_file") as publish:
            with self.assertRaises(OSError):
                managed_service.recover_portable(self.root)
            self.assertTrue(marker.exists())
            managed_service.recover_portable(self.root)
            self.assertFalse(marker.exists())
            publish.assert_not_called()

    def test_snapshot_rebind_carries_held_data_and_resets_proof_rollback_preserves_it(self):
        source = self.root / "installation"
        source.mkdir()
        old = "a"*32
        held = self.state / ("restore-" + old) / "held"
        held.mkdir(mode=0o700, parents=True)
        held.parent.chmod(0o700)
        (held / "marker").write_bytes(b"inert")
        original = {"generation": old, "verified": {"default": "proof"}, "held": managed_backup.tree_digest(held)}
        managed_guard.durable_record(source / managed_service.PORTABLE_AUTH, original)
        managed_backup.checked_copy(held, source / "held", original["held"])
        managed_service.restore_control_policy(source, rebind=True)
        self.assertEqual((managed_service.held_controls() / "marker").read_bytes(), b"inert")
        self.assertFalse(managed_guard.private_record(self.state / managed_service.PORTABLE_AUTH)["verified"])
        managed_service.restore_control_policy(source, rebind=False)
        self.assertEqual(managed_service.held_controls(), held)
        self.assertEqual(managed_guard.private_record(self.state / managed_service.PORTABLE_AUTH), original)

    def test_partial_copy_is_retired_only_from_recorded_wrapper(self):
        def interrupted(source, destination, digest):
            destination.mkdir()
            (destination / "incomplete").write_bytes(b"partial")
            raise OSError("copy failed")
        with patch.object(managed_backup, "checked_copy", side_effect=interrupted), self.assertRaises(OSError):
            self.switch()
        self.assertEqual(self.inventory(), self.guard.expected)
        self.assertFalse(list(self.root.glob("*/.hcm-*")))
        self.assertFalse((self.state / managed_service.DATA_JOURNAL).exists())

    def test_single_exclusive_lock_survives_handoff_but_cannot_be_reopened_or_replayed(self):
        self.state.chmod(0o700)
        with patch.dict(os.environ, SUDO_UID="1001"), patch.object(managed_service, "payload", return_value={"app": b"x"}):
            record = {"owner": 1001, "operation": "portable-restore", "phase": "prepared",
                      "package": managed_guard.reference(managed_service.digests(managed_service.payload()))}
            managed_guard.durable_record(self.state / managed_service.DATA_JOURNAL, record)
            with managed_service.state_lock() as fd:
                inherited = os.dup(fd)
                try:
                    managed_service.verify_portable_lock(inherited, record)
                    with self.assertRaises(protected_engine.EngineRefused), managed_service.state_lock():
                        self.fail()
                    for key, value in (("phase", "reused"), ("owner", 2000), ("package", "changed")):
                        with self.assertRaises(PermissionError):
                            managed_service.verify_portable_lock(inherited, {**record, key: value})
                    with patch.object(managed_service, "payload", return_value={"app": b"drift"}):
                        with self.assertRaises(PermissionError):
                            managed_service.verify_portable_lock(inherited, record)
                    other = os.open(self.state, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        with self.assertRaises(PermissionError):
                            managed_service.verify_portable_lock(other, record)
                    finally:
                        os.close(other)
                finally:
                    os.close(inherited)
            with managed_service.state_lock(shared=True) as shared, self.assertRaises(PermissionError):
                managed_service.verify_portable_lock(shared, record)

    def test_clean_preparation_visible_even_before_owner_file_is_published(self):
        record = {"operation": "portable-restore", "phase": "preparing", "origin": "clean", "owner": 1001}
        managed_guard.durable_record(self.state / managed_service.DATA_JOURNAL, record)
        self.enterContext(patch.object(managed_service, "CONFIG", self.state / "missing.json"))
        self.enterContext(patch.object(managed_runtime, "verify_daemon", return_value=self.root))
        with patch.dict(os.environ, SUDO_UID="1001"):
            result = managed_service.recovery_records()
            self.assertEqual((result["state"], result["phase"], result["resume"]),
                             ("maintenance", "preparing", "portable-restore"))
        with patch.dict(os.environ, SUDO_UID="1002"), self.assertRaises(protected_engine.EngineRefused):
            managed_service.recovery_records()

    def test_recovery_rechecks_installed_entry_before_passing_lock(self):
        entry = self.root / "managed_service.py"
        entry.write_bytes(b"installed")
        self.enterContext(patch.object(managed_service, "installed_files", return_value=[entry]))
        self.enterContext(patch.object(managed_service, "installed_payload_matches", return_value=True))
        self.enterContext(patch.object(managed_service, "verify_portable_lock"))
        with patch.object(managed_service.subprocess, "run") as run:
            record = {"phase": "switching", "before": {"files": managed_guard.fingerprint([entry])}}
            managed_service.run_portable_handoff(47, record)
            self.assertEqual(run.call_args.kwargs["pass_fds"], (47,))
            self.assertIn("portable-handoff", run.call_args.args[0])
            self.assertNotIn("--input-fd", run.call_args.args[0])
            self.assertEqual(run.call_args.args[0][-1], managed_guard.reference(record))
            entry.write_bytes(b"changed")
            with self.assertRaises(protected_engine.EngineRefused):
                managed_service.run_portable_handoff(47, record)
            run.assert_called_once()

    def test_interrupted_metadata_restores_prior_controls_and_authority(self):
        paths = managed_service.portable_metadata()
        for key, path in paths.items():
            if key not in self.paths:
                path.write_bytes(b'{"heldArchives":[]}')
                path.chmod(0o600)
        original = {key: path.read_bytes() for key, path in paths.items()}
        checkpoint = managed_service.portable_checkpoint
        for point in ("assignments", "cloud", "local", "auth"):
            def interrupt(record, phase):
                checkpoint(record, phase)
                if phase == "switching" and (point in record or point in record.get("policies", [])):
                    raise SystemExit
            with self.subTest(point=point), patch.object(managed_service, "portable_checkpoint", interrupt):
                with self.assertRaises(SystemExit):
                    self.switch()
            journal = managed_guard.private_record(self.state / managed_service.DATA_JOURNAL)
            managed_service.finish_portable(self.guard, journal, self.roots)
            self.assertEqual({key: path.read_bytes() for key, path in paths.items()}, original)
            self.assertEqual(self.inventory(), self.guard.expected)
            self.assertFalse(managed_service.interrupted_maintenance())

    def test_each_interrupted_exchange_recovers_before_any_normal_access(self):
        original = self.inventory()
        real = managed_backup.exchange_generation
        for index in range(1, 6):
            count = 0

            def interrupt(*args):
                nonlocal count
                real(*args)
                count += 1
                if count == index:
                    raise SystemExit("simulated loss")

            with self.subTest(index=index), patch.object(managed_backup, "exchange_generation", interrupt):
                with self.assertRaises(SystemExit):
                    self.switch()
                self.assertTrue(managed_service.interrupted_maintenance())
                with self.assertRaises(PermissionError), managed_service.file_access():
                    self.fail()
                journal = managed_guard.private_record(self.state / managed_service.DATA_JOURNAL)
                managed_service.finish_portable(self.guard, journal, self.roots)
                self.assertFalse(managed_service.interrupted_maintenance())
                self.assertEqual(self.inventory(), original)
                for path in self.roots.values():
                    self.assertEqual((path / "marker").read_text(), "old")

    def test_durable_commit_finishes_forward_and_retains_pending_auth(self):
        original = managed_service.portable_checkpoint

        def interrupt(record, phase):
            original(record, phase)
            if phase == "committed":
                raise SystemExit

        with patch.object(managed_service, "portable_checkpoint", interrupt), self.assertRaises(SystemExit):
            self.switch()
        journal = managed_guard.private_record(self.state / managed_service.DATA_JOURNAL)
        managed_service.finish_portable(self.guard, journal, self.roots)
        self.assertFalse(managed_service.interrupted_maintenance())
        self.assertEqual(self.inventory(), journal["after"])
        for path in self.roots.values():
            self.assertEqual((path / "marker").read_text(), "new")
        auth = managed_guard.private_record(self.state / managed_service.PORTABLE_AUTH)
        self.assertEqual(auth["pending"]["cloud"], ["default"])
        self.assertFalse(managed_guard.private_record(managed_service.MODEL_ROUTE)["enabled"])
