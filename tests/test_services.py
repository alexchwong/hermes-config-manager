import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hcm.services import GATEWAY_UNIT, START_DEFAULT_GATEWAY, USER_SYSTEMCTL, preview, run, save_gateway_backup


class GatewayStartTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.home / ".hermes"
        self.checkout = self.root / "hermes-agent"
        self.executable = self.checkout / ".hermes/bin/hermes"
        self.executable.parent.mkdir(parents=True)
        (self.checkout / ".git").mkdir()
        self.executable.write_text("#!/bin/sh\nexit 0\n")
        self.executable.chmod(0o755)
        self.launcher = self.home / ".local/bin/hermes"
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text(f'#!/bin/sh\nexec {self.executable} "$@"\n')
        self.unit = self.home / ".config/systemd/user" / GATEWAY_UNIT
        self.unit.parent.mkdir(parents=True)
        self.unit.write_text(f"""[Unit]
Description=Hermes Agent Gateway - Messaging Platform Integration
After=network-online.target
[Service]
Type=simple
ExecStart="{self.executable}" "gateway" "run"
Environment="HERMES_HOME={self.root}"
Environment=HERMES_SUPERVISED_CHILD=1
ExecStop=-"{self.executable}" "--run-module" "gateway.systemd_stop_mark"
[Install]
WantedBy=default.target
""")
        self.config = self.root / "config.yaml"
        self.config.write_text("{}\n")
        self.effective = {
            "Id": GATEWAY_UNIT, "Names": GATEWAY_UNIT, "DropInPaths": "", "NeedDaemonReload": "no",
            "PassEnvironment": "", "UnsetEnvironment": "",
            "ExecStartEx": f"{{ path={self.executable} ; argv[]={self.executable} gateway run ; flags= ; pid=0 }}",
            "Environment": f"HERMES_HOME={self.root} HERMES_SUPERVISED_CHILD=1",
        }
        self.manager_environment = ""
        self.listing = ""
        self.enterContext(patch("hcm.hermes_assets.query", return_value="https://github.com/NousResearch/hermes-agent.git"))
        self.enterContext(patch("hcm.services.read_state", side_effect=self.read_state))
        self.execute = self.enterContext(patch("hcm.services.run_bounded", return_value=(0, "")))
        self.verify = self.enterContext(patch("hcm.services.verify_gateway_listener"))

    def read_state(self, argv):
        if argv[0] == "/usr/bin/loginctl":
            return "yes"
        if "show-environment" in argv:
            return self.manager_environment
        if "is-enabled" in argv:
            return "enabled"
        if "list-units" in argv or "list-unit-files" in argv:
            return self.listing
        if "--all" in argv:
            return "\n".join(f"{name}={value}" for name, value in self.effective.items())
        return {"LoadState": "loaded", "FragmentPath": str(self.unit), "ActiveState": "inactive",
                "UnitFileState": "disabled"}[argv[argv.index("-p") + 1]]

    def add_sibling(self):
        sibling = self.root / "profiles/cloud"
        sibling.mkdir(parents=True)
        # A symlinked secret must never be opened by default-profile startup.
        (sibling / ".env").symlink_to(sibling / "unreadable-secret")

    def test_no_sibling_preserves_vendor_start(self):
        plan = preview(self.home, "gateway-start")
        self.assertEqual(plan["actions"][0], [str(self.launcher), "gateway", "start"])
        self.assertNotIn("verifiedUnit", plan)

    def test_sibling_profile_starts_only_default_service(self):
        self.add_sibling()
        original = self.unit.read_bytes()
        for active in ("default", "cloud"):
            with self.subTest(active=active):
                (self.root / "active_profile").write_text(active)
                plan = preview(self.home, "gateway-start")
                self.assertIn("enabling it on sign-in", plan["effect"])
                self.assertEqual(plan["actions"], [START_DEFAULT_GATEWAY,
                    USER_SYSTEMCTL + ["is-active", GATEWAY_UNIT], USER_SYSTEMCTL + ["enable", GATEWAY_UNIT]])
                record = self.home / f"operation-{active}.json"
                self.execute.reset_mock()
                run(self.home, plan, record)
                self.assertEqual(json.loads(record.read_text())["status"], "verified")
                self.assertEqual([call.args[0][2:] for call in self.execute.call_args_list], plan["actions"])
                self.assertEqual(self.unit.read_bytes(), original)
                self.assertEqual((self.root / "active_profile").read_text(), active)

    def test_rejects_unverified_unit_and_competing_targets(self):
        self.add_sibling()
        original = self.unit.read_text()
        for bad in (original.replace(f"HERMES_HOME={self.root}", f"HERMES_HOME={self.root}/profiles/cloud"),
                    original.replace('"gateway" "run"', '"-p" "cloud" "gateway" "run"'),
                    original.replace(str(self.executable), "/tmp/hermes"),
                    original.replace("Environment=HERMES_SUPERVISED_CHILD=1\n", ""),
                    original.replace("Type=simple", "Type=simple\nEnvironmentFile=/tmp/other")):
            with self.subTest(bad=bad):
                self.unit.write_text(bad)
                with self.assertRaisesRegex(ValueError, "Cannot verify hermes-gateway.service"):
                    preview(self.home, "gateway-start")
        self.unit.write_text(original)
        for key, value in (("DropInPaths", "/fixture/override.conf"), ("NeedDaemonReload", "yes"),
                           ("Environment", "HERMES_PROFILE=cloud"), ("ExecStartEx", "changed"),
                           ("ExecStartPre", "/fixture/start-other")):
            with self.subTest(key=key), patch.dict(self.effective, {key: value}):
                with self.assertRaisesRegex(ValueError, "Cannot verify hermes-gateway.service"):
                    preview(self.home, "gateway-start")
        with patch.object(self, "manager_environment", "HERMES_DATA_DIR_SUFFIX=other"):
            with self.assertRaisesRegex(ValueError, "effective startup command or environment"):
                preview(self.home, "gateway-start")
        self.listing = "hermes-gateway-cloud.service loaded active running\n"
        with self.assertRaisesRegex(ValueError, "competing gateway"):
            preview(self.home, "gateway-start")
        self.execute.assert_not_called()

    def test_refuses_unit_or_config_drift_before_start(self):
        self.add_sibling()
        for path, after_backup in ((self.unit, False), (self.config, False), (self.unit, True)):
            with self.subTest(path=path, after_backup=after_backup):
                original = path.read_text()
                plan = preview(self.home, "gateway-start")
                record = self.home / f"operation-{path.name}-{after_backup}.json"
                if after_backup:
                    def backup_then_change(*args):
                        save_gateway_backup(*args)
                        path.write_text(original + "# changed\n")
                    with patch("hcm.services.save_gateway_backup", side_effect=backup_then_change):
                        run(self.home, plan, record)
                else:
                    path.write_text(original + "# changed\n")
                    run(self.home, plan, record)
                self.assertIn("changed after", json.loads(record.read_text())["message"])
                self.execute.assert_not_called()
                path.write_text(original)

    def test_listener_failure_recovers_only_default_service(self):
        self.add_sibling()
        plan = preview(self.home, "gateway-start")
        self.verify.side_effect = ValueError("Gateway exposes a non-loopback TCP listener.")
        record = self.home / "operation.json"
        run(self.home, plan, record)
        self.assertEqual(json.loads(record.read_text())["status"], "failed")
        self.assertEqual([call.args[0] for call in self.execute.call_args_list], [
            ["/usr/bin/setpriv", "--no-new-privs", *START_DEFAULT_GATEWAY],
            ["/usr/bin/setpriv", "--no-new-privs", *USER_SYSTEMCTL, "is-active", GATEWAY_UNIT],
            USER_SYSTEMCTL + ["disable", "--now", GATEWAY_UNIT]])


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
