"""CI tests of the real filesystem exchanges and maintenance review binding."""
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import call, patch

from hcm import managed_backup, managed_runtime, managed_service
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
