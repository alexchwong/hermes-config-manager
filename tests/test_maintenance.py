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


class HermesMaintenanceTest(unittest.TestCase):
    def setUp(self):
        from shlex import quote
        import subprocess
        from unittest.mock import patch

        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.home = Path(root.name)
        self.state = self.home / ".state"
        self.state.mkdir(mode=0o700)
        self.checkout = self.home / "legacy-source"
        self.checkout.mkdir()
        subprocess.run(["/usr/bin/git", "init", "-q", str(self.checkout)], check=True)
        subprocess.run(["/usr/bin/git", "-C", str(self.checkout), "remote", "add", "origin",
                        "https://github.com/NousResearch/hermes-agent.git"], check=True)
        executable = self.checkout / ".hermes/bin/hermes"
        executable.parent.mkdir(parents=True)
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o700)
        self.launcher = self.home / ".local/bin/hermes"
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text(f'#!/bin/sh\nexec {quote(str(executable))} "$@"\n')
        self.launcher.chmod(0o700)
        self.env = self.home / ".hermes/.env"
        self.env.parent.mkdir()
        self.env.write_bytes(b"KEY=fixture\r\n")
        self.env.chmod(0o600)
        self.profile_config = self.home / ".hermes/profiles/test-agent/config.yaml"
        self.profile_config.parent.mkdir(parents=True)
        self.profile_config.write_text("model: cloud\n")
        for patcher in (patch("hcm.hermes_assets.shutil.which", return_value=str(self.launcher)),
                        patch("hcm.hermes_assets.require_paused")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_selective_code_removal_only_moves_selected_launcher(self):
        record = self.state / ("service-" + "b" * 64 + ".json")
        plan = maintenance.preview(self.home, self.state, {"action": "hermes-remove", "ids": ["launcher"]})
        self.assertTrue(self.launcher.exists())
        maintenance.run(self.home, self.state, plan, record)
        self.assertEqual(json.loads(record.read_text())["status"], "verified")
        self.assertFalse(self.launcher.exists())
        self.assertTrue(self.checkout.exists())
        self.assertEqual(self.env.read_bytes(), b"KEY=fixture\r\n")
        self.assertEqual(self.profile_config.read_text(), "model: cloud\n")
        self.assertTrue(any(item["credentialRisk"] for item in maintenance.inventory(self.state)))
        recovery, = maintenance.detected_assets(self.home, self.state)["recoveries"]
        restore_plan = maintenance.preview(self.home, self.state, {"action": "hermes-restore", "recovery": recovery})
        self.assertFalse(self.launcher.exists())
        restore_record = self.state / ("service-" + "d" * 64 + ".json")
        maintenance.run(self.home, self.state, restore_plan, restore_record)
        self.assertEqual(json.loads(restore_record.read_text())["status"], "verified")
        self.assertTrue(self.launcher.exists())
        self.assertEqual(self.env.read_bytes(), b"KEY=fixture\r\n")

    def test_failed_replacement_recovers_original_code_and_configuration(self):
        from contextlib import nullcontext
        from unittest.mock import patch

        def fail_install(*_):
            (self.home / ".hermes/hermes-agent").mkdir()
            self.launcher.write_text("partially installed")
            self.env.write_text("changed during installer")
            raise ValueError("fixture installer failure")

        record = self.state / ("service-" + "c" * 64 + ".json")
        with (patch("hcm.vendor.installer_plan", return_value={"argv": []}),
              patch("hcm.vendor.prepared_installer", return_value=nullcontext((None, {}))),
              patch("hcm.vendor.install_prepared", side_effect=fail_install)):
            plan = maintenance.preview(self.home, self.state, {"action": "hermes-replace"})
            maintenance.run(self.home, self.state, plan, record)
        result = json.loads(record.read_text())
        self.assertEqual(result["status"], "failed")
        self.assertIn("Previous Hermes assets were retained", result["message"])
        self.assertTrue(self.checkout.exists())
        self.assertIn(str(self.checkout), self.launcher.read_text())
        self.assertEqual(self.env.read_bytes(), b"KEY=fixture\r\n")
        self.assertEqual(self.profile_config.read_text(), "model: cloud\n")
