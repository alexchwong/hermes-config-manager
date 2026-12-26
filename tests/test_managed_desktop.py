"""Keep a native remote-only client on a fresh, environment-specific route."""
import base64
from contextlib import nullcontext
import hashlib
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
    def test_checkout_and_wslg_entries_follow_managed_desktop(self):
        from hcm import desktop_client as client
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for wsl in (False, True):
                home = root / ("wsl" if wsl else "native")
                data = home / ("custom data" if wsl else ".local/share")
                env = {"HOME": str(home), "XDG_DATA_HOME": str(data) if wsl else "",
                       "WSL_DISTRO_NAME": "Ubuntu" if wsl else ""}
                with self.subTest(wsl=wsl), patch.dict(os.environ, env):
                    folder = data / "applications"
                    client.register_desktop_entries()
                    launcher = Path(client.__file__).resolve().parents[1] / "hermes-config-manager"
                    for role, color in (("cloud", "blue"), ("local", "red")):
                        entry = folder / f"hcm-hermes-{role}.desktop"
                        text = entry.read_text()
                        self.assertIn(f'Exec="{launcher}" --desktop {role}\n', text)
                        self.assertIn(f'StartupWMClass=hcm-hermes-{role}\n', text)
                        icon = launcher.parent / f"hcm/icons/hermes-{role}-{color}-256.png"
                        self.assertIn(f"Icon={icon}\n", text)
                        self.assertTrue(icon.is_file())
                        entry.write_text(text.replace(str(launcher), "/old/launcher"))
                    client.register_desktop_entries()
                    self.assertEqual(entry.read_text(), text)
                    independent = folder / "com.nousresearch.hermes.desktop"
                    independent.write_text("original")
                    manager = folder / "hermes-config-manager.desktop"
                    manager.write_text("X-HCM-Launcher=1\n")
                    client.retire_desktop(home, None, "test")
                    self.assertFalse(list(folder.glob("hcm-hermes-*.desktop")))
                    self.assertEqual(independent.read_text(), "original")
                    self.assertTrue(manager.is_file())

    def test_role_entries_never_replace_or_remove_foreign_files_or_links(self):
        from hcm import desktop_client as client
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"XDG_DATA_HOME": directory}):
            folder = Path(directory) / "applications"
            folder.mkdir()
            foreign = folder / "hcm-hermes-local.desktop"
            foreign.write_text("[Desktop Entry]\nName=Other\n")
            target = folder / "independent.desktop"
            target.write_text("X-HCM-Launcher=1\n")
            link = folder / "hcm-hermes-cloud.desktop"
            link.symlink_to(target)
            client.register_desktop_entries()
            client.remove_desktop_entries()
            self.assertTrue(link.is_symlink())
            self.assertTrue(target.is_file())
            self.assertEqual(foreign.read_text(), "[Desktop Entry]\nName=Other\n")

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

    def test_private_role_overlays_without_pillow(self):
        from hcm import desktop_client
        with tempfile.TemporaryDirectory() as directory, patch.dict("sys.modules", {"PIL": None}):
            root = Path(directory)
            icon = root / desktop_client.DIST / "apple-touch-icon.png"
            sheet = icon.parent / "assets/main-hash.css"
            self.assertEqual(desktop_client.role_art(root, "cloud", root), [])
            sheet.parent.mkdir(parents=True)
            sheet.write_bytes(b".portal-sidebar-wordmark{}")
            icon.write_bytes(b"upstream")
            for role, color in (("cloud", "blue"), ("local", "red")):
                session = root / role
                session.mkdir()
                overlay = desktop_client.role_art(root, role, session)
                self.assertEqual(overlay[::3], ["--ro-bind"] * 2)
                self.assertEqual(overlay[2::3], ["/client/" + str(p.relative_to(root)) for p in (icon, sheet)])
                self.assertEqual(Path(overlay[1]).name, f"hermes-{role}-{color}-256.png")
                css = Path(overlay[4]).read_bytes()
                self.assertTrue(css.startswith(sheet.read_bytes()))
                self.assertIn(b'sessions-sidebar', css)
                self.assertIn(b"width: 36px; height: 36px;", css)
                self.assertIn(base64.b64encode(desktop_client.role_icon(role, 48).read_bytes()), css)
            self.assertEqual(icon.read_bytes(), b"upstream")
            self.assertEqual(sheet.read_bytes(), b".portal-sidebar-wordmark{}")
            sheet.unlink()
            icon.unlink()
            icon.symlink_to(session / "sidebar.css")
            self.assertEqual(desktop_client.role_art(root, "local", root), [])

    def test_wayland_identity_changes_only_the_private_manifest(self):
        from hcm import desktop_client
        package = b'{"desktopName": "com.nousresearch.hermes-bundled"}'
        digest = hashlib.sha256(package).hexdigest()
        entry = {"size": len(package), "offset": "0", "integrity": {"hash": digest, "blocks": [digest]}}
        header = json.dumps({"files": {"package.json": entry}}).encode()
        original = bytes(4) + (8 + len(header)).to_bytes(4, 'little') + bytes(4) + len(header).to_bytes(4, 'little') + header + package
        for role in ("local", "cloud"):
            data = desktop_client.desktop_identity(original, role)
            self.assertEqual(len(data), len(original))
            updated = data[-len(package):]
            self.assertEqual(json.loads(updated), {"desktopName": f"hcm-hermes-{role}"})
            self.assertEqual(data.count(hashlib.sha256(updated).hexdigest().encode()), 2)
        self.assertIsNone(desktop_client.desktop_identity(original + b"other file", "local"))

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
        from hcm import desktop_client as client, managed_desktop

        key = "fixture-owner-key"
        gate = Mock(return_value=True)
        gateway, restart, test_local = Mock(), Mock(), Mock()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "desktop.sock"
            with managed_desktop.Broker(path, os.getuid(), key, gateway, Mock(), test_local,
                                        restart=restart, status=Mock(return_value="waiting"), gated=gate) as broker:
                worker = Thread(target=broker.serve_forever)
                worker.start()

                def request(operation, current=True):
                    with socket.socket(socket.AF_UNIX) as connection:
                        connection.settimeout(3)
                        connection.connect(str(path))
                        data = {"role": "local", "operation": operation, "key": key}
                        if current and operation in managed_desktop.LOCAL_OPERATIONS:
                            data["localProtocol"] = managed_desktop.LOCAL_PROTOCOL
                        managed_desktop.reply(connection, data)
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
                    for operation in managed_desktop.LOCAL_OPERATIONS:
                        self.assertIn("error", request(operation, current=False))
                    gateway.assert_not_called()
                    test_local.assert_not_called()
                    restart.assert_not_called()
                    self.assertEqual(request("test-local"), {"status": "verified"})
                    self.assertEqual(request("restart"), {"status": "verified"})
                    test_local.assert_called_once()
                    restart.assert_called_once()
                    for code, text in managed_desktop.LOCAL_TEST_FAILURES.items():
                        test_local.side_effect = managed_desktop.LocalTestFailed(code)
                        self.assertEqual(request("test-local"), {"error": text, "failure": code})
                        with patch.object(client, "SOCKET", path), patch.object(client, "peer", return_value=0), \
                                self.assertRaises(managed_desktop.LocalTestFailed) as raised:
                            client.open_gateway("local", "test-local", key)
                        self.assertEqual(str(raised.exception), text)
                    test_local.side_effect = ValueError("private detail")
                    self.assertNotIn("private", request("test-local")["error"])
                finally:
                    broker.shutdown()
                    worker.join()

class LocalModelAuthorityTest(unittest.TestCase):
    def test_default_agent_requires_delivery_on_the_selected_server(self):
        from hcm import managed_desktop, managed_service as service

        session = service.RunningModel(Mock(lock=nullcontext()))
        session.approval = ("local", 7, "now")
        first, second = "hcm-" + "a" * 16, "hcm-" + "b" * 16
        session.channels = {name: Mock(generations=0, fenced=False) for name in (first, second)}
        plan = {"actionReference": "a" * 64, "switchReference": None}
        record = {"version": 2}
        policy = Mock()
        policy.read_bytes.return_value = json.dumps({"providers": {first: {}, second: {}}}).encode()
        read = session.guard.runtime.inspect_role_config
        read.return_value = json.dumps([first])
        def generate(*_args, **_options):
            session.channels[second].generations += 1
            return b"OK"
        with (patch.object(session, "plan", return_value=(plan, record, None)),
              patch.object(service, "policy_paths", return_value={"local": policy}),
              patch.object(service.managed_runtime, "run_engine", side_effect=generate) as engine):
            with self.assertRaises(managed_desktop.LocalTestFailed):
                session.test_local(plan["actionReference"])
            read.return_value = json.dumps([second])
            session.test_local(plan["actionReference"])
            for value in ("missing", "selection", "collision", "unknown"):
                read.return_value = json.dumps([value])
                with self.assertRaises(PermissionError):
                    session.test_local(plan["actionReference"])
            self.assertEqual(engine.call_count, 2)

    def test_local_agent_needs_a_reply_seen_by_the_approved_channel(self):
        import subprocess
        from hcm import managed_desktop, managed_service as service

        refused = service.managed_runtime.RuntimeRefused
        slow = refused("slow")
        slow.__cause__ = subprocess.TimeoutExpired("docker", 180)
        session = service.RunningModel(Mock(lock=nullcontext()))
        session.approval = ("local", 7, "now")
        key = "hcm-" + "a"*16
        session.channels[key] = Mock(generations=4, fenced=False)
        policy = Mock()
        policy.read_bytes.return_value = json.dumps({"providers": {key: {}}}).encode()
        session.guard.runtime.inspect_role_config.return_value = json.dumps([key])
        plan = {"actionReference": "a" * 64, "switchReference": None}

        def agent(outcome, seen):
            def run(*_args, **_options):
                session.channels[key].generations += seen
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
            return run

        with patch.object(session, "plan", return_value=(plan, {"version": 2}, None)), \
                patch.object(service, "policy_paths", return_value={"local": policy}), \
                patch.object(service.managed_runtime, "run_engine") as engine:
            for reply in (b"OK\n", b"Certainly. OK!"):
                engine.side_effect = agent(reply, 1)
                session.test_local("a" * 64)
            for outcome, seen, code in ((b"API error", 0, "model"), (b" \n", 1, "empty"),
                                        (slow, 0, "timeout"), (refused("exit 1"), 0, "agent")):
                engine.side_effect = agent(outcome, seen)
                with self.subTest(code=code), self.assertRaises(managed_desktop.LocalTestFailed) as raised:
                    session.test_local("a" * 64)
                self.assertEqual(raised.exception.code, code)

    def test_switch_refuses_drift_or_unproven_stop_in_both_directions(self):
        from hcm import managed_service as service

        for source, target in (("cloud", "local"), ("local", "cloud")):
            for failure in ("cancel", "drift", "still-running", "paused", "restart", "stop-error", "start-error"):
                with self.subTest(source=source, failure=failure):
                    guard = Mock(lock=nullcontext(), expected={"roles": {source: source, target: target}})
                    session = service.RunningModel(guard)
                    session.role = source
                    session.approval = (source, 12, "start")
                    plan = {"actionReference": "new", "switchReference": "review", "launchReason": None}
                    latest = dict(plan, switchReference="changed") if failure == "drift" else plan
                    session.plan = Mock(side_effect=[(plan, {}, None), (latest, {}, None)])
                    session.prepare_guidance = Mock()
                    session.check_local_routes = Mock()
                    session.start = Mock(side_effect=PermissionError("start failed"))
                    session.observed = Mock(return_value={
                        role: {"Id": role, "State": {"Running": role == source and failure == "still-running",
                                                     "Paused": failure == "paused", "Restarting": failure == "restart"}}
                        for role in (source, target)})
                    if failure == "stop-error":
                        session.work.callback(Mock(side_effect=PermissionError("stop failed")))
                    with self.assertRaises(PermissionError):
                        session.desktop_gateway(target, start=True, reference="new",
                                                switch=None if failure == "cancel" else "review")
                    if failure in ("cancel", "drift"):
                        self.assertEqual(session.role, source)
                        self.assertIsNotNone(session.approval)
                    else:
                        self.assertIsNone(session.approval)
                    self.assertEqual(session.start.call_count, int(failure == "start-error"))

    def test_switch_rechecks_the_reviewed_tasks_even_when_count_is_unchanged(self):
        from unittest.mock import Mock
        from hcm import managed_service as service

        guard = Mock(expected={})
        guard.runtime.cloud_provider.return_value = ("cloud-config", "absent", None)
        guard.runtime.cloud_servers = {"servers": [], "localNames": False}
        session = service.RunningModel(guard)
        session.role = "local"
        session.approval = ("local", 7, "now")
        session.mode, session.boundary = None, Mock()
        current = {role: {"Id": role, "Config": {"Cmd": service.managed_runtime.GATEWAY_ARGS},
                          "HostConfig": {"Dns": list(service.managed_runtime.CLOUD_DNS)},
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
        ollama = {"model": {"provider": "ollama", "base_url": "http://127.0.0.1:11434/v1"}}
        self.assertEqual(cloud_provider_state(ollama, (11434,)), "configured")
        self.assertEqual(cloud_provider_state(ollama), "blocked")
        for address in ("localhost", "127.1", "127.0.0.2", "[::1]", "[::ffff:127.0.0.1]", "2130706433",
                        "host.docker.internal", "0.0.0.0"):
            with self.subTest(address=address):
                self.assertEqual(cloud_provider_state({"model": {"base_url": f"http://{address}:11434/v1"}},
                                                      (11434,)), "blocked")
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

    def test_single_model_plans_never_reopen_either_role(self):
        from hcm.managed_service import select_model
        from hcm.privilege import current_plan, managed_plan

        for role in ("cloud", "local"):
            with self.assertRaises(PermissionError):
                select_model("0" * 64, role=role, source="lmstudio")
            with self.assertRaises(ValueError):
                managed_plan(None, "nonce", "model-bind", "0"*64, role)
            with self.assertRaises(ValueError):
                current_plan(None, dict(kind="managed", operation="model-bind", environment=role,
                                        reference="0"*64, modelVendor="lmstudio"))
