import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hcm.services import preview, save_gateway_backup


class GatewayBackupTest(unittest.TestCase):
    def test_gateway_install_refuses_implicit_start_and_enable(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            with patch("hcm.services.trusted_hermes", return_value="/test/hermes"), \
                 patch("hcm.services.read_state", side_effect=["yes", "", "not-found"]):
                plan = preview(home, "gateway-install")
            self.assertEqual(plan["actions"], [
                ["/test/hermes", "gateway", "install", "--no-start-now", "--no-start-on-login"]
            ])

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
        from unittest.mock import patch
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
