"""Offline Local launch checks. No live model, service changes or tokens."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from hcm import desktop_client, managed_service, models, privilege


class LocalLaunch(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        unit = self.home / "installed.service"
        unit.write_text(managed_service.UNIT)
        self.enterContext(patch.object(managed_service, "UNIT_PATH", unit))

    def test_verifier_alone_and_unit_alone_require_update(self):
        code = self.home / "hcm"
        code.mkdir()
        with patch.object(managed_service, "CODE", self.home):
            self.assertEqual(managed_service.service_version(), "unverified")
            for name, raw in managed_service.payload().items():
                if name != managed_service.SERVICE:
                    (code / name).write_bytes(raw)
            self.assertEqual(managed_service.service_version(), "current")
            helper = code / "managed_inference.py"
            raw = helper.read_bytes()
            helper.write_text("stale verifier")
            self.assertEqual(managed_service.service_version(), "different")
            helper.write_bytes(raw)
            for unit in (managed_service.PREVIOUS_UNIT, managed_service.UNIT_WITH_LOOPBACK):
                managed_service.UNIT_PATH.write_text(unit)
                self.assertEqual(managed_service.service_version(), "different")
            managed_service.UNIT_PATH.write_text("# Future package\n" + managed_service.UNIT)
            self.assertEqual(managed_service.service_version(), "incompatible")
            with self.assertRaisesRegex(ValueError, "newer or incompatible"):
                privilege.managed_plan(self.home, "nonce", "update", "a" * 64)

    def test_public_version_accepts_only_supported_legacy_omissions(self):
        code = self.home / "hcm"
        code.mkdir()
        with patch.object(managed_service, "CODE", self.home):
            payload = managed_service.payload()
            for name, data in payload.items():
                if name != managed_service.SERVICE:
                    (code / name).write_bytes(data)
            for name in managed_service.LEGACY_UPDATE_OMISSIONS:
                with self.subTest(name=name):
                    (code / name).unlink()
                    self.assertEqual(managed_service.service_version(), "different")
                    (code / name).write_bytes(payload[name])
            for name in managed_service.LEGACY_UPDATE_OMISSIONS:
                (code / name).unlink()
            self.assertEqual(managed_service.service_version(), "different")
            (code / "managed_folders.py").symlink_to(code / "missing")
            self.assertEqual(managed_service.service_version(), "unverified")
            (code / "managed_folders.py").unlink()
            (code / "managed_inference.py").unlink()
            self.assertEqual(managed_service.service_version(), "unverified")

    def test_launch_failure_preserves_cloud_and_excludes_exception_details(self):
        model = managed_service.RunningModel(None)
        model.role = "cloud"
        model.failures["cloud"] = "Existing result"
        with patch.object(model, "local_routes", side_effect=TimeoutError("/private/secret")):
            with self.assertRaises(TimeoutError):
                model.check_local_routes({"version": 2})
        self.assertEqual(model.role, "cloud")
        self.assertEqual(model.failures["cloud"], "Existing result")
        self.assertNotIn("secret", str(model.failures))
        with patch.object(model, "local_routes", return_value={}):
            model.check_local_routes({"version": 2})
        self.assertNotIn("local", model.failures)

    def test_unique_listener_cannot_authorise_a_retired_request(self):
        from hcm.privilege import managed_plan
        for operation in ("model-connect", "model-bind", "model-reconnect"):
            with self.subTest(operation=operation), self.assertRaises(ValueError):
                managed_plan(None, "nonce", operation, "a"*64, "local", model="sample", model_vendor="lmstudio")

    def test_legacy_terminal_cannot_prompt_or_replay_a_review(self):
        for operation in ("model-bind", "model-reconnect"):
            args = ["managed_service.py", operation, "a"*64, "--environment", "local"]
            with (patch("sys.argv", args), patch("os.geteuid", return_value=0),
                  patch("sys.stdin.isatty", return_value=True), patch("sys.stderr"),
                  patch("builtins.input") as prompt, self.assertRaises(SystemExit) as result):
                managed_service.main()
            self.assertEqual(result.exception.code, 2)
            prompt.assert_not_called()

    def test_incomplete_arguments_cannot_claim_a_full_review(self):
        args = ["managed_service.py", "model-bind", "a" * 64, "--environment", "local",
                "--source", "lmstudio", "--port", "1234", "--pid", "123", "--reviewed-start", "10"]
        with (patch("sys.argv", args), patch("os.geteuid", return_value=0),
              patch("sys.stdin.isatty", return_value=True), patch("sys.stderr"),
              patch.object(managed_service, "select_model") as select):
            with self.assertRaises(SystemExit):
                managed_service.main()
            select.assert_not_called()

    def test_private_window_uses_reviewed_role(self):
        for role in ("local", "cloud"):
            directory = self.home / role
            directory.mkdir()
            with (patch.dict(os.environ, DISPLAY=":9"), patch.object(desktop_client, "display_state", return_value="x11"),
                  patch.object(desktop_client.subprocess, "run"), patch.object(desktop_client.subprocess, "Popen") as proc,
                  patch.object(desktop_client, "display_socket", return_value=True),
                  patch.object(Path, "stat", return_value=directory.stat())):
                proc.return_value.__enter__.return_value.poll.return_value = None
                with desktop_client.private_display(directory, role):
                    args = proc.call_args.args[0]
                    self.assertEqual(args[args.index("-title") + 1], "HCM " + role.title())


class EngineRescan(unittest.TestCase):
    def test_detection_only_and_fixed_anonymous_paths(self):
        home = Path("/home/fixture")
        listings = {"/api/version": {"version": "0.12.1"},
                    "/api/tags": {"models": [{"name": "example:7b"}, {"name": "other"}, {"name": "../hidden"}]},
                    "/api/v1/models": {"models": [{"type": "llm", "key": "model"}]},
                    "/v1/models": {"data": []}}
        names = {1234: home / "lm-studio", 11434: Path("/usr/bin/ollama"),
                 8080: Path("/usr/bin/llama-server")}
        info = Path(__file__).stat()
        with (patch("hcm.managed_inference.listener_process", side_effect=lambda _, port: port),
              patch("os.readlink", side_effect=lambda path: str(names[int(path.split("/")[2])])),
              patch.object(Path, "stat", return_value=info),
              patch("hcm.model_channel.VerifiedLoopback") as route,
              patch.object(models, "engine_listing", side_effect=lambda _, path: listings[path]) as request):
            lm, ollama, llama = models.rescan_engines(home)
            self.assertEqual(lm["models"], ["model"])
            self.assertEqual(ollama["version"], "0.12.1")
            self.assertEqual(ollama["models"], ["example:7b", "other"])
            self.assertEqual(llama["models"], [])
            self.assertTrue(ollama["detectionOnly"] and llama["detectionOnly"])
            self.assertEqual(route.return_value.close.call_count, 3)
            request.reset_mock()
            names.update({key: Path("/usr/bin/unknown") for key in names})
            self.assertTrue(all(row["serving"] == "unknown" for row in models.rescan_engines(home)))
            request.assert_not_called()

    def test_windows_and_linux_can_report_the_same_port_without_cross_host_probing(self):
        port = 11434
        native = {"port": port, "source": "windows-ollama"}
        with (patch("hcm.managed_service.server_candidates", return_value={"one": native}),
              patch("hcm.managed_inference.listener_process", side_effect=ValueError),
              patch.object(models, "unverified_listener") as inspect,
              patch.object(models, "engine_listing") as ask):
            rows = models.rescan_engines(Path("/home/fixture"))
            linux, windows = [row for row in rows if row["port"] == port]
            self.assertEqual((linux["platform"], linux["serving"]), ("linux", "unknown"))
            self.assertEqual((windows["platform"], windows["serving"]), ("windows", "listening"))
            self.assertIsNone(windows["models"])
            self.assertEqual(inspect.call_count, 3)
            ask.assert_not_called()

    def test_unavailable_saved_servers_and_distinct_hosts_survive_rescan(self):
        saved = dict(id="saved", product="LM Studio", port=17431,
                     listening=False, windows=False, role="local", active=False)
        windows = dict(id="native", product="Ollama", port=18444,
                       listening=True, windows=True, role="cloud", active=True)
        with (patch("hcm.managed_service.server_candidates", return_value={}),
              patch("hcm.managed_inference.listener_process", side_effect=ValueError),
              patch.object(models, "unverified_listener") as inspect):
            rows = models.rescan_engines(Path("/home/fixture"), [saved, windows, saved])
            self.assertEqual(inspect.call_count, 3)
            observed = [(row["port"], row["serving"]) for row in rows if row["port"] >= 17000]
            self.assertEqual(sorted(observed), [(17431, "unavailable"), (18444, "ready")])

    def test_reused_linux_port_keeps_the_old_identity_unavailable(self):
        old = dict(id="old", product="Ollama", port=11434, listening=False)
        new = dict(old, id="new", listening=True)
        with (patch("hcm.managed_service.server_candidates", return_value={
                "new": {"port": 11434, "source": "ollama"}}),
              patch("hcm.managed_inference.listener_process", side_effect=ValueError),
              patch.object(models, "unverified_listener")):
            rows = models.rescan_engines(Path("/home/fixture"), [old, new])
            self.assertEqual([row["serving"] for row in rows if row["port"] == 11434],
                             ["listening", "unavailable"])

    def test_changed_process_discards_discovery(self):
        info = Path(__file__).stat()
        with (patch("hcm.managed_inference.listener_process", side_effect=[ValueError(), 30, 31, ValueError()]),
              patch("os.readlink", return_value="/usr/bin/ollama"), patch.object(Path, "stat", return_value=info),
              patch("hcm.model_channel.VerifiedLoopback"),
              patch.object(models, "engine_listing", return_value={"version": "1.0", "models": []})):
            row = models.rescan_engines(Path("/home/fixture"))[1]
            self.assertIsNone(row["version"])
            self.assertIsNone(row["models"])
