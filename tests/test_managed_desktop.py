"""Keep a native remote-only client on a fresh, environment-specific route."""
import json
import os
import socket
import stat
import unittest
from pathlib import Path
import tempfile
from threading import Thread
from unittest.mock import Mock, patch

from hcm.services import managed_desktop_environment


class DesktopEnvironmentTest(unittest.TestCase):
    def test_preferences_round_trip_without_connections_or_browser_state(self):
        from hcm.desktop_client import desktop_preferences, preference_path
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            for role, mode in (("local", "dark"), ("cloud", "light")):
                session = state / role
                session.mkdir(mode=0o700)
                managed_desktop_environment(session, role, 9119, "synthetic-desktop-token-01", {})
                client = session / role
                with desktop_preferences(state, role, client):
                    self.assertFalse((client / "native-theme.json").exists())
                    (client / "hermes-home").mkdir()
                    (client / "hermes-home/ui-preferences.json").write_text(json.dumps({"values": {
                        "hermes-desktop-mode-v1": mode, "hermes-onboarding-skipped-v1": "1",
                        "hermes.desktop.approvals": "secret", "hermes.desktop.alwaysExternalLinks.v1": "secret",
                        "hermes.desktop.proxy": "secret", "hermes.desktop.gateway": "secret"}}))
                    (client / "native-theme.json").write_text(json.dumps({"themeSource": mode, "token": "secret"}))
                    (client / "zoom-state.json").write_text('{"zoomLevel": 1.5}')
                    (client / "window-state.json").write_text('{"width": 900, "height": 720}')
                    (client / "Cookies").write_text("secret")
                saved = preference_path(state, role)
                self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)
                self.assertNotIn("secret", saved.read_text())
                self.assertNotIn("synthetic", saved.read_text())
            for role, mode in (("local", "dark"), ("cloud", "light")):
                session = state / (role + "-next")
                session.mkdir(mode=0o700)
                managed_desktop_environment(session, role, 9120, "synthetic-desktop-token-02", {})
                client = session / role
                with desktop_preferences(state, role, client):
                    self.assertIn("token-02", (client / "connection.json").read_text())
                    values = json.loads((client / "hermes-home/ui-preferences.json").read_text())["values"]
                    self.assertEqual(values, {"hermes-desktop-mode-v1": mode, "hermes-onboarding-skipped-v1": "1"})
                    self.assertEqual(json.loads((client / "native-theme.json").read_text()), {"themeSource": mode})
                    self.assertEqual(json.loads((client / "zoom-state.json").read_text())["zoomLevel"], 1.5)
                    self.assertEqual(json.loads((client / "window-state.json").read_text())["width"], 900)

    def test_preferences_ignore_corrupt_snapshot_and_linked_session_files(self):
        from hcm.desktop_client import desktop_preferences, preference_path
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            saved = preference_path(state, "local")
            saved.write_text("broken")
            client = state / "client"
            client.mkdir(mode=0o700)
            (state / "ui-preferences.json").write_text('{"values":{"hermes-desktop-mode-v1":"dark"}}')
            (state / "theme").write_text('{"themeSource":"dark"}')
            with desktop_preferences(state, "local", client):
                self.assertFalse(list(client.iterdir()))
                (client / "hermes-home").symlink_to(state)
                (client / "native-theme.json").symlink_to(state / "theme")
                (client / "zoom-state.json").write_text('{"zoomLevel":0}')
            self.assertEqual(json.loads(saved.read_text()), {"zoom-state.json": {"zoomLevel": 0}})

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

    def test_only_tinted_image_is_overlaid_in_private_session(self):
        from hcm import desktop_client
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Optional Pillow unavailable")
        with tempfile.TemporaryDirectory() as directory, patch.object(desktop_client, "package_name", return_value="test"):
            root = Path(directory)
            icon = root / "resources/app.asar.unpacked/dist/apple-touch-icon.png"
            self.assertEqual(desktop_client.role_art(root, root, {}, "cloud", root), [])
            icon.parent.mkdir(parents=True)
            Image.new("RGB", (32, 32), "black").save(icon)
            original = icon.read_bytes()
            for role, rgb in (("cloud", (36, 84, 184)), ("local", (165, 25, 67))):
                session = root / role
                session.mkdir()
                overlay = desktop_client.role_art(root, root, {}, role, session)
                self.assertEqual(overlay, ["--ro-bind", str(session / "role.png"), "/client/" + str(icon.relative_to(root))])
                with Image.open(overlay[1]) as image:
                    self.assertEqual(image.getpixel((0, 0))[:3], rgb)
                self.assertEqual(icon.read_bytes(), original)
            icon.unlink()
            icon.symlink_to(session / "role.png")
            self.assertEqual(desktop_client.role_art(root, root, {}, "local", root), [])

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

    def test_open_uses_the_reviewed_gateway_envelope_without_a_launch_reference(self):
        from hcm import desktop_client

        with (patch.object(desktop_client.socket, "socket"), patch.object(desktop_client, "peer", return_value=0),
              patch.object(desktop_client, "reply") as reply, patch.object(desktop_client, "line", return_value={"error": "old service"})):
            with self.assertRaises(PermissionError):
                desktop_client.open_gateway("cloud", "open", "synthetic-owner-token")
            self.assertEqual(reply.call_args.args[1], {"role": "cloud", "operation": "open",
                                                     "key": "synthetic-owner-token", "actionReference": None})

    def test_desktop_broker_gates_gateway_start_and_local_test_until_verification_finishes(self):
        from hcm import managed_desktop

        key = "fixture-owner-key"
        gate = Mock(return_value=True)
        gateway, restart, test_local = Mock(), Mock(), Mock()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "desktop.sock"
            with managed_desktop.Broker(path, os.getuid(), key, gateway, Mock(), test_local,
                                        restart=restart, status=Mock(return_value="waiting"), gated=gate) as broker:
                worker = Thread(target=broker.serve_forever)
                worker.start()

                def request(operation):
                    with socket.socket(socket.AF_UNIX) as connection:
                        connection.settimeout(3)
                        connection.connect(str(path))
                        managed_desktop.reply(connection, {"role": "local", "operation": operation, "key": key})
                        return managed_desktop.line(connection)

                try:
                    for operation in ("open", "test-local", "restart"):
                        with self.subTest(operation=operation):
                            self.assertIn("service update", request(operation)["error"])
                    gateway.assert_not_called()
                    test_local.assert_not_called()
                    restart.assert_not_called()
                    self.assertEqual(request("status"), {"status": "waiting"})
                    gate.return_value = False
                    self.assertEqual(request("test-local"), {"status": "verified"})
                    self.assertEqual(request("restart"), {"status": "verified"})
                    test_local.assert_called_once()
                    restart.assert_called_once()
                finally:
                    broker.shutdown()
                    worker.join()

class LocalModelAuthorityTest(unittest.TestCase):
    def test_switch_rechecks_the_reviewed_tasks_even_when_count_is_unchanged(self):
        from unittest.mock import Mock
        from hcm import managed_service as service

        guard = Mock(expected={})
        guard.runtime.cloud_provider.return_value = ("cloud-config", "absent", None)
        session = service.RunningModel(guard)
        session.role = "local"
        session.approval = ("local", 7, "now")
        current = {role: {"Id": role, "Config": {"Cmd": service.managed_runtime.GATEWAY_ARGS},
                          "State": {"Running": role == "local", "Pid": 7, "StartedAt": "now"}}
                   for role in ("local", "cloud")}
        with patch.object(service, "MODEL_ROUTE") as route, patch.object(
                service.managed_runtime, "run_engine", side_effect=[b"1 " + b"a"*64, b"1 " + b"b"*64, b""]):
            route.exists.return_value = False
            before, after, unknown = [session.plan("cloud", current)[0] for _ in range(3)]
        self.assertEqual(before["switchWorkers"], 1)
        self.assertTrue(after["switchReference"])
        self.assertNotEqual(before["switchReference"], after["switchReference"])
        self.assertIsNone(unknown["actionReference"])
        self.assertIsNone(unknown["switchReference"])

    def test_cloud_provider_policy_checks_primary_fallback_and_aliases(self):
        from hcm.managed_inference import cloud_provider_state

        for settings in (
            {"model": {"provider": "LM Studio"}},
            {"fallback_providers": [{"provider": "llmster"}]},
            {"custom_providers": [{"name": "other", "base_url": "http://127.0.0.1:1234/v1"}]},
            {"auxiliary": {"vision": {"provider": "custom:LM-Studio"}}},
        ):
            with self.subTest(settings=settings):
                self.assertEqual(cloud_provider_state(settings), "blocked")
        self.assertEqual(cloud_provider_state({}), "absent")
        self.assertEqual(cloud_provider_state({"model": {"provider": "ollama",
                                                       "base_url": "http://127.0.0.1:11434/v1"}}), "configured")
        self.assertEqual(cloud_provider_state({"model": {"base_url": "${UNRESOLVED}"}}), "invalid")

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

    def test_managed_binding_keeps_the_selected_local_vendor(self):
        from hcm.managed_service import select_model
        from hcm.privilege import current_plan, managed_plan

        with self.assertRaisesRegex(PermissionError, "reserved for Local Hermes"):
            select_model("0" * 64, role="cloud", source="llmster")
        with self.assertRaisesRegex(ValueError, "reserved for Local Hermes"):
            managed_plan(None, "nonce", "model-bind", "0" * 64, "cloud")
        plan = managed_plan(None, "nonce", "model-bind", "0" * 64, "local", model_vendor="lmstudio")
        self.assertEqual(plan["actions"][0][-2:], ["--source", "lmstudio"])
        self.assertEqual(current_plan(None, plan), plan)
