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
    def test_withdrawal_invalidates_saved_review_without_editing_configuration(self):
        controller = runtime.ManagedDocker(1000, "a" * 32)
        home = Path(self.enterContext(TemporaryDirectory()))
        config = home / "config.yaml"
        saved = b'{"model":{"provider":"custom","base_url":"http://127.0.0.1:11434/v1"}}'
        config.write_bytes(saved)
        self.enterContext(patch.object(controller, "cloud_home", return_value=home))
        route = self.enterContext(patch.object(service, "MODEL_ROUTE", home / "route"))
        route.touch()
        servers = {"first": {"authority": {"role": "cloud", "port": 11434}},
                   "second": {"authority": {"role": "local", "port": 8100}}}
        self.enterContext(patch.object(service.managed_guard, "private_record", return_value={"version": 2}))
        self.enterContext(patch.object(service, "checked_assignments", return_value=servers))
        with patch.object(controller, "inspect_role_config", side_effect=[b"configured", b"blocked:model"]) as inspect:
            for _ in range(2):
                self.assertEqual(service.review_cloud_provider(controller)[1], "configured")
            del servers["first"]
            self.assertEqual(service.review_cloud_provider(controller)[1:], ("blocked", "model"))
            self.assertEqual([json.loads(call.args[-1]) for call in inspect.call_args_list], [[11434], []])
        self.assertEqual(config.read_bytes(), saved)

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

        def inspect(role, script, names, private, ports):
            self.assertEqual(role, "cloud")
            output = StringIO()
            with (patch.dict(sys.modules, modules), patch.dict(os.environ, {}, clear=True),
                  patch.object(sys, "path", sys.path.copy()), patch.object(sys, "argv", ["", names, private, ports]),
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
        self.enterContext(patch.object(service.cloud_boundary, "network_mode", return_value=None))
        self.boundary = self.enterContext(patch.object(service, "verified_table"))
        self.created = self.enterContext(patch.object(service, "setup_container"))
        self.created.return_value.__enter__.return_value = "c" * 64

    def test_reviewed_network_and_mounts(self):
        for online in (False, True):
            def invoke(args, **kwargs):
                if args[0] == runtime.DOCKER:
                    if online:
                        # The boundary is proved and the container recorded before Docker starts it.
                        self.assertEqual(args[3:], ["start", "--attach", "--interactive", "c" * 64])
                        self.boundary.assert_called()
                        _, network, *args = self.created.call_args.args
                        self.assertEqual(network, "a" * 64)
                    else:
                        self.assertEqual(args[args.index("--network") + 1], "none")
                        self.created.assert_not_called()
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

    def test_unproved_boundary_or_wsl_mode_never_opens_the_network(self):
        self.boundary.side_effect = service.cloud_boundary.BoundaryRefused("missing")
        with self.assertRaises(service.cloud_boundary.BoundaryRefused):
            service.configure_cloud("reviewed", online=True)
        self.created.assert_not_called()
        self.restart.assert_called_once()
        self.run_command.reset_mock()
        for mode in ("mirrored", "unknown"):
            with patch.object(service.cloud_boundary, "network_mode", return_value=mode), \
                    self.assertRaises(engine.EngineRefused) as refused:
                service.configure_cloud("reviewed", online=True)
            self.assertEqual(refused.exception.code, "wsl-mode")
        self.run_command.assert_not_called()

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


class PickerPromptTest(unittest.TestCase):
    def test_private_cursor_codes_and_redraw_are_not_new_questions(self):
        from pinned_picker import answer

        prompt = b"  (o) 39. probebeta (127.0.0.1:18902/v1)\r\n  Choice [default 38]:\x1b[?25h"
        self.assertEqual(answer(prompt, None, 0), b"\x03")
        self.assertEqual(answer(prompt, "probebeta", 0), b"39\r")
        for target in (None, "probebeta"):
            self.assertIsNone(answer(prompt, target, 1))
        options = prompt + b"\r\n1. probebetamodel\r\n"
        self.assertIsNone(answer(options, "probebeta", 1))
        self.assertEqual(answer(options + b"Choice [1-2]: ", "probebeta", 1), b"1\r")


class StagedProviderTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.home = self.root / "cloud-home"
        self.home.mkdir()
        self.enterContext(patch.object(service, "STATE", self.root))
        self.enterContext(patch.object(runtime, "AGENT", (os.getuid(), os.getgid())))
        self.enterContext(patch.object(service.managed_profiles, "AGENT", runtime.AGENT))
        self.enterContext(patch.object(runtime, "verify_daemon", return_value=self.root))
        self.agent = Mock(owner=1000, installation="a"*32)
        self.agent.profiles.return_value = {"default": [1, 2, 3]}
        self.agent.volume.return_value = self.home
        self.agent.network.return_value = "f"*64
        self.agent.cloud_provider.return_value = ((), "configured", None)
        self.guard = Mock(runtime=self.agent, expected={"owner": 1000})
        self.enterContext(patch.object(service.managed_guard, "inventory", return_value=self.guard.expected))
        self.choice = {"env": "settings", "override": False, "choices": [
            dict(provider="openrouter", model="default", automatic=False, inline=False, routes="original")
            for _ in range(2)]}
        self.enterContext(patch.object(runtime, "choice_review", return_value=self.choice))
        policy = self.root / "policy"
        policy.write_bytes(b"{}")
        self.enterContext(patch.object(service, "policy_paths", return_value={"cloud": policy}))
        self.policy = self.root / service.PORTABLE_AUTH
        service.managed_guard.durable_record(self.policy, {"generation": "b"*32, "pending": {"cloud": ["default"]}})
        self.accepted = self.enterContext(patch.object(service, "verify_new_key"))
        self.enterContext(patch.object(service, "verified_table"))
        self.command = self.enterContext(patch.object(service.subprocess, "run", side_effect=self.command))

    def command(self, args, **kwargs):
        mounts = [item for item in args if item.startswith("type=bind")]
        self.assertEqual(len(mounts), 2)
        source = Path(mounts[0].split(",")[1][4:])
        self.assertNotEqual(source, self.home)
        self.assertNotIn("private-value", str(args))
        self.assertEqual(args[args.index("--network")+1], "none")
        (source / "auth.json").write_text('{"new":"private-value"}')
        return CompletedProcess(args, 0)

    def test_inspection_returns_only_labels_and_never_infers_live_acceptance(self):
        self.choice["choices"][1]["model"] = "private-model"
        contents = {"auth.json": b'{"token":"secret-marker"}'}
        result = service.cloud_choice_status("default", self.choice, contents, None, "configured", None)
        self.assertEqual(result, {"profile": "default", "raw": "openrouter", "selected": "openrouter",
                                  "state": "configured"})
        policy = {"generation": "a"*32, "verified": {}}
        inspect = lambda: service.cloud_choice_status("research", self.choice, contents, policy, "configured", None)
        self.assertEqual(inspect()["state"], "sign-in-required")
        policy["verified"]["research"] = service.cloud_proof(policy, "research", self.choice, contents)
        self.assertEqual(inspect()["state"], "saved")
        contents["auth.json"] = b"changed"
        self.assertEqual(inspect()["state"], "sign-in-required")
        self.choice["choices"][1]["provider"] = "secret-marker"
        self.assertEqual(inspect()["selected"], "unknown")
        self.assertNotIn("secret-marker", str(inspect()))
        self.assertNotIn("private-model", str(inspect()))

    def test_fresh_proof_is_required_and_bound_to_profile_settings_and_generation(self):
        with self.assertRaises(PermissionError):
            service.check_restored_cloud(self.agent)
        self.accepted.side_effect = PermissionError("not accepted")
        with self.assertRaises(PermissionError):
            service.stage_cloud_settings(self.guard, "cloud-add-openrouter", "default", "dumb")
        self.assertFalse((self.home / "auth.json").exists())
        self.accepted.side_effect = None
        self.assertEqual(service.stage_cloud_settings(self.guard, "cloud-add-openrouter", "default", "dumb"), 0)
        self.assertNotIn("private-value", self.policy.read_text())
        service.check_restored_cloud(self.agent)
        self.choice["choices"][1]["automatic"] = True
        with self.assertRaises(PermissionError):
            service.check_restored_cloud(self.agent)
        self.choice["choices"][1]["automatic"] = False
        policy = service.managed_guard.private_record(self.policy)
        for change in ({"generation": "c"*32}, {"verified": {"different": policy["verified"]["default"]}}):
            service.managed_guard.durable_record(self.policy, {**policy, **change})
            with self.assertRaises(PermissionError):
                service.check_restored_cloud(self.agent)
        service.managed_guard.durable_record(self.policy, policy)
        (self.home / "auth.json").write_bytes(b"{}")
        with self.assertRaises(PermissionError):
            service.check_restored_cloud(self.agent)

    def test_cancel_or_failed_final_check_does_not_publish_settings(self):
        self.command.side_effect = None
        self.command.return_value = CompletedProcess([], 130)
        self.assertEqual(service.stage_cloud_settings(self.guard, "cloud-add-openrouter", "default", "dumb"),
                         engine.PROVIDER_CANCELLED)
        self.accepted.assert_not_called()
        self.command.side_effect = type(self).command.__get__(self)
        self.agent.cloud_provider.return_value = ((), "invalid", None)
        with self.assertRaises(engine.EngineRefused):
            service.stage_cloud_settings(self.guard, "cloud-add-openrouter", "default", "dumb")
        self.assertFalse((self.home / "auth.json").exists())
        self.assertNotIn("verified", service.managed_guard.private_record(self.policy))
        self.assertFalse((self.root / service.DATA_JOURNAL).exists())

    def test_picker_must_preserve_prior_declared_route_and_authentication(self):
        original = {"auth.json": b"{}", "config.yaml": b"old"}
        before = {**self.choice, "choices": [dict(provider="custom", registered=True, routes="all", model="a")]*2}
        after = {**self.choice, "choices": [dict(provider="custom", registered=True, routes="all", model="b")]*2}
        staged = {**original, "config.yaml": b"updated"}
        self.assertTrue(service.provider_change("cloud-select-default", before, after, original, staged))
        self.assertFalse(service.provider_change("cloud-select-default", before, after, original, {}))
        after["choices"][1]["registered"] = False
        self.assertFalse(service.provider_change("cloud-select-default", before, after, original, staged))
