"""Offline coverage for the private Cloud picker. No live OAuth or Docker."""
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
from subprocess import CompletedProcess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from hcm import managed_runtime as runtime, managed_service as service, privilege, protected_engine as engine


class CloudStatusTest(unittest.TestCase):
    def test_codex_inspection_only_returns_fixed_labels(self):
        controller = runtime.ManagedDocker(1000, "a" * 32)
        home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(controller, "cloud_home", return_value=home))
        store = Mock()
        store.for_path.return_value.read.return_value = {"model": {"provider": "openai-codex"}}
        auth = Mock()
        modules = {
            "hermes_cli": Mock(), "hermes_cli.auth": auth,
            "hermes_cli.config": SimpleNamespace(get_config_path=lambda: "", load_env=dict),
            "hermes_cli.config_store": SimpleNamespace(ConfigLayer=Mock(), ConfigStore=store, OnReadError=Mock()),
            "hermes_constants": SimpleNamespace(set_hermes_home_override=Mock(), reset_hermes_home_override=Mock()),
        }

        def inspect(role, script, names):
            self.assertEqual(role, "cloud")
            output = StringIO()
            with (patch.dict(sys.modules, modules), patch.dict(os.environ, {}, clear=True),
                  patch.object(sys, "path", sys.path.copy()), patch.object(sys, "argv", ["", names]),
                  redirect_stdout(output), redirect_stderr(output)):
                exec(script, {})
            self.assertNotIn("fixture-secret", output.getvalue())
            return output.getvalue().encode()

        with patch.object(controller, "inspect_role_config", side_effect=inspect):
            for status, expected in [(True, "codex_saved"), (False, "codex_signin"), (None, "codex_unknown")]:
                controller.cloud_review = None
                auth.get_codex_auth_status.return_value = {"logged_in": status, "api_key": "fixture-secret"}
                self.assertEqual(controller.cloud_provider()[1:], ("configured", expected))
            controller.cloud_review = None
            store.for_path.return_value.read.return_value = {"model": {"provider": "llmster"}}
            self.assertEqual(controller.cloud_provider()[1:], ("blocked", "model"))


class CloudPickerTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.home = self.root / "cloud-home"
        self.home.mkdir()
        self.config = self.root / "config.yaml"
        self.config.write_text('{"terminal":{"backend":"local"},"auth":{"codex_login_flow":"browser"}}')
        self.enterContext(patch.dict(os.environ, SUDO_UID="1000"))
        self.enterContext(patch("sys.stdin.isatty", return_value=True))
        self.enterContext(patch("builtins.print"))
        for key, value in {"CODE": Path(service.__file__).parent.parent, "STATE": self.root}.items():
            self.enterContext(patch.object(service, key, value))
        for key, value in {"owner_configuration": {"owner": 1000, "installation": "a" * 32},
                           "policy_paths": {"cloud": self.config}, "pending_maintenance": False,
                           "cloud_setup_reference": "reviewed", "installed_files": []}.items():
            self.enterContext(patch.object(service, key, return_value=value))
        self.restart = self.enterContext(patch.object(service, "start_after_review"))
        guard = self.enterContext(patch.object(service.managed_guard, "Guard")).return_value
        guard.blocked = False
        self.enterContext(patch.object(service.managed_guard, "inventory", return_value=guard.expected))
        self.runtime = self.enterContext(patch.object(runtime, "ManagedDocker")).return_value
        self.runtime.network.return_value = "a" * 64
        self.runtime.cloud_home.return_value = self.home
        self.runtime.cloud_provider.return_value = (("updated",), "configured", "codex_saved")
        self.run_command = self.enterContext(patch.object(service.subprocess, "run"))

    def test_reviewed_network_and_mounts(self):
        for online in (False, True):
            def invoke(args, **kwargs):
                if args[0] == runtime.DOCKER:
                    self.assertEqual(args[args.index("--network") + 1], "a" * 64 if online else "none")
                    self.assertEqual([args[i + 1] for i, arg in enumerate(args) if arg == "--dns"],
                                     ["9.9.9.9", "149.112.112.112"] if online else [])
                    self.assertEqual(args[args.index("--log-driver") + 1], "none")
                    self.assertEqual(args[args.index("--user") + 1], "10000:10000")
                    self.assertEqual(args[args.index("--cap-drop") + 1], "ALL")
                    self.assertIn("no-new-privileges", args)
                    self.assertIn("--read-only", args)
                    self.assertEqual(args[-3:], [runtime.GATEWAY, runtime.IMAGE, "model"])
                    mounts = [args[i+1] for i, arg in enumerate(args) if arg == "--mount"]
                    self.assertEqual(len(mounts), 2)
                    self.assertEqual(mounts[0], f"type=bind,src={self.home},dst=/opt/data")
                    self.assertTrue(mounts[1].endswith(",dst=/etc/hermes,readonly"))
                    policy = Path(mounts[1].split(",")[1][4:])
                    self.assertEqual(list(policy.iterdir()), [policy / "config.yaml"])
                    config = json.loads((policy / "config.yaml").read_text())
                    self.assertEqual(config["auth"]["codex_login_flow"], "device_code" if online else "browser")
                    self.assertEqual(config["terminal"]["backend"], "local")
                return CompletedProcess(args, 0)

            self.run_command.side_effect = invoke
            self.assertEqual(service.configure_cloud("reviewed", online=online), 0)
            self.assertEqual(json.loads(self.config.read_text())["auth"]["codex_login_flow"], "browser")
        self.runtime.network.assert_called_once()
        self.assertEqual(self.restart.call_count, 2)

    def test_no_online_picker_for_blocked_or_stale_review(self):
        with self.assertRaises(PermissionError):
            service.configure_cloud("stale", online=True)
        self.run_command.assert_not_called()
        self.runtime.cloud_provider.return_value = ((), "blocked", "model")
        self.assertEqual(service.configure_cloud("reviewed", online=True), engine.PROVIDER_INVALID)
        self.runtime.network.assert_not_called()
        self.assertEqual(self.run_command.call_count, 1)  # stopped service only
        self.restart.assert_called_once()

    def test_picker_outcomes(self):
        before = runtime.cloud_policy_fingerprint(self.home)
        for rc, verdict, detail, expected in [
            (0, "absent", None, engine.PROVIDER_UNCHANGED),
            (0, "configured", "codex_signin", engine.PROVIDER_SIGNIN),
            (0, "configured", "codex_unknown", engine.PROVIDER_SIGNIN),
            (0, "invalid", None, engine.PROVIDER_INVALID),
            (130, "absent", None, engine.PROVIDER_CANCELLED),
            (1, "configured", None, engine.PROVIDER_FAILED),
        ]:
            self.runtime.cloud_provider.return_value = (before, verdict, detail)
            self.run_command.return_value = CompletedProcess([], rc)
            self.assertEqual(service.configure_cloud("reviewed"), expected)

    def test_online_plan_is_cloud_only(self):
        args = (self.root, "nonce", "cloud-provider-online", "a" * 64)
        with self.assertRaises(ValueError):
            privilege.managed_plan(*args, "local")
        plan = privilege.managed_plan(*args, "cloud")
        self.assertEqual(privilege.current_plan(self.root, plan), plan)
        self.assertEqual(plan["actions"][0][-2], "cloud-provider-online")
