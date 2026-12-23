import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hcm import maintenance
from hcm.services import GATEWAY_UNIT, USER_SYSTEMCTL, preview, run, save_gateway_backup


class IndependentGatewayTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.unit = self.home / ".config/systemd/user" / GATEWAY_UNIT
        self.unit.parent.mkdir(parents=True)
        self.contents = b"[Service]\nExecStart=/usr/bin/hermes gateway run\n"
        self.unit.write_bytes(self.contents)
        self.unit.chmod(0o600)
        self.record = self.home / "operation.json"

    def test_stale_gateway_plans_cannot_run(self):
        with (patch("hcm.services.run_bounded") as execute, patch("hcm.services.read_state") as inspect,
              patch("hcm.maintenance.query") as query):
            for kind in ("gateway-install", "gateway-start", "gateway-restart", "gateway-repair"):
                with self.subTest(kind=kind):
                    with self.assertRaises(ValueError):
                        preview(self.home, kind)
                    run(self.home, {"kind": kind, "actions": [["hermes", "gateway", "start"]]}, self.record)
                    self.assertEqual(json.loads(self.record.read_text())["status"], "failed")
                    self.record.unlink()
            maintenance.run(self.home, self.home, {"action": "gateway-repair"}, self.record)
            self.assertEqual(json.loads(self.record.read_text())["status"], "failed")
            execute.assert_not_called()
            inspect.assert_not_called()
            query.assert_not_called()
        self.assertEqual(self.unit.read_bytes(), self.contents)

    def test_stop_disables_only_the_default_user_gateway(self):
        with (patch("hcm.services.read_state", side_effect=[str(self.unit), str(self.unit), "inactive"]),
              patch("hcm.services.run_bounded", return_value=(0, "")) as execute):
            plan = preview(self.home, "gateway-stop")
            run(self.home, plan, self.record)
        self.assertEqual(json.loads(self.record.read_text())["status"], "verified")
        execute.assert_called_once()
        self.assertEqual(execute.call_args.args[0], ["/usr/bin/setpriv", "--no-new-privs", *USER_SYSTEMCTL,
                                                    "disable", "--now", GATEWAY_UNIT])
        self.assertEqual(self.unit.read_bytes(), self.contents)

    def test_reviewed_removal_backs_up_only_the_selected_unit(self):
        other = self.unit.with_name("hermes-gateway-other.service")
        other.write_text("untouched")
        checks = [str(self.unit), "", "inactive", "disabled"]
        with (patch("hcm.maintenance.query", side_effect=checks * 2 + ["not-found"]),
              patch("hcm.maintenance.models.call") as execute):
            plan = maintenance.preview(self.home, self.home, {"action": "gateway-remove", "unit": GATEWAY_UNIT})
            maintenance.run(self.home, self.home, plan, self.record)
        self.assertEqual(json.loads(self.record.read_text())["status"], "verified")
        execute.assert_called_once_with(USER_SYSTEMCTL + ["daemon-reload"])
        self.assertFalse(self.unit.exists())
        self.assertEqual((self.home / "operation-backup" / GATEWAY_UNIT).read_bytes(), self.contents)
        self.assertEqual(other.read_text(), "untouched")


class GatewayBackupTest(unittest.TestCase):
    def test_writes_private_exact_backup_and_checks_preview_hash(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            config = home / ".hermes"
            config.mkdir()
            original = b"# preserve original text\n"
            (config / "config.yaml").write_bytes(original)
            record = home / "operation.json"
            digest = hashlib.sha256(original).hexdigest()
            save_gateway_backup(home, record, {"config.yaml": digest})
            backup = home / "operation-backup/config.yaml"
            self.assertEqual(backup.read_bytes(), original)
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
            self.assertEqual(backup.parent.stat().st_mode & 0o777, 0o700)
            (config / "config.yaml").write_bytes(b"# changed after preview\n")
            with self.assertRaises(ValueError):
                save_gateway_backup(home, home / "next.json", {"config.yaml": digest})

    def test_recognizes_vendor_system_gateway_and_refuses_owner_bypassing_hook(self):
        from hcm.services import inspect_system_gateway, replacement_gateway_unit

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            root = home / ".hermes"
            profile = root / "profiles/local-test"
            profile.mkdir(parents=True)
            checkout = root / "hermes-agent"
            executable = checkout / ".hermes/bin/hermes"
            executable.parent.mkdir(parents=True)
            executable.touch()
            launcher = str(home / ".local/bin/hermes")
            config = f"""[Unit]
Description=Hermes Agent Gateway - Messaging Platform Integration
After=network-online.target
[Service]
User={home.owner()}
Type=notify
NotifyAccess=main
WatchdogSec=60s
ExecStart="{executable}" --profile local-test gateway run
ExecStop=-"{executable}" --run-module gateway.systemd_stop_mark
Environment="HERMES_HOME={profile}"
WorkingDirectory={profile}
[Install]
WantedBy=multi-user.target
"""
            with patch("hcm.hermes_assets.checkout_for", return_value=checkout):
                self.assertEqual(inspect_system_gateway(config.encode(), home, launcher), "local-test")
                bad = config.replace('ExecStop=-', 'ExecStop=+')
                with self.assertRaisesRegex(ValueError, "custom stop hook"):
                    inspect_system_gateway(bad.encode(), home, launcher)
            self.assertIn('"local-test" "gateway" "run"', replacement_gateway_unit(home, launcher, "local-test"))
