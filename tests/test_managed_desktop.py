"""Keep a native remote-only client on a fresh, environment-specific route."""
import json
import stat
import unittest
from pathlib import Path
import tempfile

from hcm.services import managed_desktop_environment


class DesktopEnvironmentTest(unittest.TestCase):
    def test_managed_client_starts_with_fresh_remote_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            env = managed_desktop_environment(path, "local", 9119, "synthetic-desktop-token-01",
                                              {"DISPLAY": ":91", "HERMES_HOME": "/host/hermes",
                                               "HERMES_DESKTOP_REMOTE_URL": "http://other",
                                               "HTTPS_PROXY": "http://proxy", "OPENAI_API_KEY": "secret"})
            self.assertEqual(env["DISPLAY"], ":91")
            self.assertEqual(env["HOME"], str(path / "home"))
            self.assertEqual(env["HERMES_DESKTOP_USER_DATA_DIR"], str(path / "local"))
            self.assertEqual(env["HERMES_DESKTOP_REMOTE_URL"], "http://127.0.0.1:9119")
            connection = path / "local/connection.json"
            record = json.loads(connection.read_bytes())
            self.assertEqual(record["mode"], "remote")
            self.assertEqual(record["remote"], {"url": env["HERMES_DESKTOP_REMOTE_URL"],
                                               "token": env["HERMES_DESKTOP_REMOTE_TOKEN"], "authMode": "token"})
            self.assertEqual(stat.S_IMODE(connection.stat().st_mode), 0o600)
            for key in ("HERMES_HOME", "HTTPS_PROXY", "OPENAI_API_KEY"):
                self.assertNotIn(key, env)
            with self.assertRaisesRegex(ValueError, "fresh Desktop"):
                managed_desktop_environment(path, "cloud", 9119, "synthetic-desktop-token-02", {})

    def test_gateway_selection_requires_valid_role_port_and_token(self):
        with tempfile.TemporaryDirectory() as directory:
            for role, port, token in (
                ("other", 9119, "synthetic-desktop-token-01"),
                ("cloud", True, "synthetic-desktop-token-01"),
                ("local", 0, "synthetic-desktop-token-01"),
                ("local", 9119, "token\nheader"),
            ):
                with self.subTest(role=role, port=port), self.assertRaises(ValueError):
                    managed_desktop_environment(directory, role, port, token, {})

class LocalModelAuthorityTest(unittest.TestCase):
    def test_paused_writer_review_is_bound_to_the_observed_process(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from hcm.managed_service import paused_writer_reference

        writer = {"Id": "reviewed", "State": {"Running": True, "Paused": True, "Pid": 100, "StartedAt": "first"}}
        guard = SimpleNamespace(expected={"roles": {"local": "reviewed"}, "image": "pinned"},
                                runtime=SimpleNamespace(role=Mock(return_value=writer)))
        binding = {"role": "local", "enabled": True}
        reference = paused_writer_reference(guard, binding, "local")
        self.assertTrue(reference)
        writer["State"]["StartedAt"] = "next"
        self.assertNotEqual(paused_writer_reference(guard, binding, "local"), reference)
        writer["State"]["Paused"] = False
        self.assertIsNone(paused_writer_reference(guard, binding, "local"))

    def test_managed_cloud_binding_refused_before_runtime_access(self):
        from hcm.managed_service import select_model
        from hcm.privilege import managed_plan

        with self.assertRaisesRegex(PermissionError, "reserved for Local Hermes"):
            select_model("0" * 64, role="cloud", source="llmster")
        with self.assertRaisesRegex(ValueError, "reserved for Local Hermes"):
            managed_plan(None, "nonce", "model-bind", "0" * 64, "cloud")
