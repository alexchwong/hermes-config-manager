import json
from pathlib import Path
import tempfile
import unittest

from hcm import maintenance


class BackupMaintenanceTest(unittest.TestCase):
    def test_removal_only_deletes_the_confirmed_owner_backup(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            operation = "agent-operation-" + "a" * 64
            directory = state / (operation + "-backup")
            directory.mkdir(mode=0o700)
            for name in (".env", "config.yaml"):
                target = directory / name
                target.write_text("synthetic")
                target.chmod(0o600)
            record = state / (operation + ".json")
            record.write_text('{"status":"pending"}')
            record.chmod(0o600)
            self.assertEqual(maintenance.inventory(state), [])
            record.write_text('{"status":"verified"}')
            request = {"action": "backups", "ids": [directory.name + "/.env"]}
            plan = maintenance.preview(state, state, request)
            self.assertTrue((directory / ".env").exists())
            result = state / "result.json"
            maintenance.run(state, state, plan, result)
            self.assertEqual(json.loads(result.read_text())["status"], "verified")
            self.assertFalse((directory / ".env").exists())
            self.assertTrue((directory / "config.yaml").exists())

    def test_refuses_symlink_and_change_after_preview(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            operation = "service-" + "b" * 64
            directory = state / (operation + "-backup")
            directory.mkdir(mode=0o700)
            record = state / (operation + ".json")
            record.write_text('{"status":"verified"}')
            record.chmod(0o600)
            real = directory / "config.yaml"
            real.write_text("original")
            real.chmod(0o600)
            (directory / ".env").symlink_to(real)
            self.assertEqual([item["name"] for item in maintenance.inventory(state)], ["config.yaml"])
            plan = maintenance.preview(state, state, {"action": "backups", "ids": [directory.name + "/config.yaml"]})
            real.write_text("changed after preview")
            outcome = state / "outcome.json"
            maintenance.run(state, state, plan, outcome)
            self.assertEqual(json.loads(outcome.read_text())["status"], "failed")
            self.assertEqual(real.read_text(), "changed after preview")
