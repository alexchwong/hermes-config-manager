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
        self.identity = ("123", self.home / "llmster", "10")
        self.listener = self.enterContext(patch.object(models, "listener_identity", return_value=self.identity))
        self.binding = self.enterContext(patch.object(models, "binding", return_value=["127.0.0.1:1234"]))
        self.request = self.enterContext(patch.object(models, "request", side_effect=models.ModelAuthenticationRequired))
        self.enterContext(patch.object(models, "cli", return_value="lms"))
        self.inventory = self.enterContext(patch.object(models, "cli_inventory", return_value=[
            {"type": "llm", "identifier": "sample", "contextLength": 32768}]))
        self.call = self.enterContext(patch.object(models, "call"))

    def observe(self):
        return models.listener_status(self.home, self.home)

    def empty_server(self):
        entry = dict(source="native", model="sample", context=8192, gpu="max", parallel=2)
        models.write_record(self.home / "model-source.json", entry)
        self.enterContext(patch.object(models, "cli", return_value="/usr/bin/true"))
        self.daemon = self.enterContext(patch.object(models, "daemon_identity", return_value={"pid": 123, "startTime": "10"}))
        row = dict(type="llm", key="sample", loaded_instances=[])
        self.request.side_effect = lambda path: {"models": [row]} if path.startswith("/api") else {"data": [{"id": "sample"}]}
        return row, models.preview(self.home, self.home, "Ubuntu", {"action": "load-saved", "model": "ignored"})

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
        with patch.object(model, "verify_target", side_effect=TimeoutError("/private/secret")):
            with self.assertRaises(TimeoutError):
                model.local_target({})
        self.assertEqual(model.role, "cloud")
        self.assertEqual(model.failures["cloud"], "Existing result")
        self.assertNotIn("secret", model.failures["local"])
        self.assertFalse(model.reconnect_required)
        with patch.object(model, "verify_target", return_value=object()):
            model.local_target({})
        self.assertNotIn("local", model.failures)

    def test_malformed_restart_digest_offers_reconnect(self):
        model = managed_service.RunningModel(None)
        with self.assertRaises(managed_service.managed_inference.ApprovalChanged):
            model.local_target({"role": "local", "source": "llmster", "executableSha256": None})
        self.assertTrue(model.reconnect_required)
        self.assertIn("Reconnect", model.failures["local"])

    def test_legacy_upgrade_preserves_replacement_and_revocation(self):
        model = managed_service.RunningModel(None)
        model.target = unittest.mock.Mock(local_only=True, digest="b"*64)
        old = {"enabled": True, "generation": {"setting": "kept"}}
        with patch.object(managed_service, "STATE", self.home), patch.object(
                managed_service, "pending_maintenance", return_value=False), patch.object(
                managed_service.managed_guard, "private_record", return_value=old) as read, patch.object(
                managed_service.managed_guard, "durable_record") as save:
            model.remember_executable(old)
            save.assert_called_once_with(managed_service.MODEL_ROUTE, {**old, "executableSha256": "b"*64})
            save.reset_mock()
            for replacement in ({"enabled": False}, {**old, "generation": {}}):
                read.return_value = replacement
                model.remember_executable(old)
            save.assert_not_called()
            read.return_value = old
            save.side_effect = OSError()
            model.remember_executable(old)
            self.assertTrue(model.restart_reuse_pending)
            self.assertNotIn("local", model.failures)
            save.side_effect = None
            model.remember_executable(old)
            self.assertFalse(model.restart_reuse_pending)

    def test_load_refuses_changed_daemon_preset_port_or_inventory(self):
        row, plan = self.empty_server()
        record = self.home / "result.json"
        with patch.object(models.subprocess, "run") as run:
            for change in ("daemon", "port", "inventory", "preset", "authentication"):
                with self.subTest(change=change):
                    self.daemon.return_value = {"pid": 123, "startTime": "11" if change == "daemon" else "10"}
                    self.binding.return_value = ["0.0.0.0:1234" if change == "port" else "127.0.0.1:1234"]
                    row["loaded_instances"] = [{}] if change == "inventory" else []
                    entry = dict(plan["entry"], gpu="off") if change == "preset" else plan["entry"]
                    models.write_record(self.home / "model-source.json", entry)
                    if change == "authentication":
                        self.request.side_effect = models.ModelAuthenticationRequired
                    models.apply(self.home, self.home, "Ubuntu", plan, record)
                    self.assertIn("failed", record.read_text())
                    run.assert_not_called()

    def test_load_requires_verified_context_and_exactly_one_instance(self):
        row, plan = self.empty_server()
        record = self.home / "result.json"
        for count, context in ((1, 2048), (2, 8192), (1, 8192)):
            row["loaded_instances"] = []
            def load(argv, **kwargs):
                self.assertEqual(argv, ["/usr/bin/true", "load", "sample", "--identifier", "sample",
                                        "--context-length", "8192", "--gpu", "max", "--parallel", "2", "--yes"])
                row["loaded_instances"] = [dict(id="sample", config=dict(context_length=context))] * count
                return models.subprocess.CompletedProcess(argv, 0)
            with patch.object(models.subprocess, "run", side_effect=load) as run:
                models.apply(self.home, self.home, "Ubuntu", plan, record)
                run.assert_called_once()
                self.assertIn("verified" if (count, context) == (1, 8192) else "failed", record.read_text())

    def test_existing_listener_without_saved_source(self):
        self.assertEqual(self.observe(), {"state": "independent", "model": "sample",
                                          "context": 32768, "authentication": "required"})
        self.inventory.assert_called_once_with("lms", "ps")
        self.assertEqual([call.args for call in self.request.call_args_list],
                         [("/v1/models",), ("/api/v1/models",)])
        with patch.object(models, "current", return_value={"source": "native", "model": "sample"}):
            plan = models.preview(self.home, self.home, "Ubuntu", {"action": "start"})
            self.assertTrue(plan["alreadyRunning"])
            record = self.home / "result.json"
            models.apply(self.home, self.home, "Ubuntu", plan, record)
            self.assertIn("verified", record.read_text())
            with self.assertRaisesRegex(ValueError, "already running"):
                models.worker(self.home, self.home, "start")
        self.call.assert_not_called()

    def test_conflicting_or_unverifiable_listener_is_never_probed(self):
        self.binding.return_value = ["0.0.0.0:1234"]
        self.assertEqual(self.observe()["state"], "conflict")
        self.binding.return_value = ["127.0.0.1:1234"]
        self.listener.return_value = None
        self.assertEqual(self.observe()["state"], "unknown")
        self.binding.return_value = []
        self.assertEqual(self.observe()["state"], "stopped")
        self.request.assert_not_called()
        self.inventory.assert_not_called()

    def test_managed_marker_and_watchdog_do_not_adopt_another_process(self):
        marker = {"pid": 123, "startTime": "10"}
        models.write_record(self.home / "model-daemon.json", marker)
        with patch.object(models, "daemon_identity", return_value=marker):
            self.assertEqual(self.observe()["state"], "managed")
        models.write_record(self.home / "model-watchdog.json", {"failures": 2})
        with (patch.object(models, "current", return_value={"source": "native", "model": "sample"}),
              patch.object(models, "query", return_value="enabled"),
              patch.object(models, "daemon_identity", return_value={**marker, "startTime": "11"})):
            self.assertEqual(self.observe()["state"], "independent")
            models.worker(self.home, self.home, "watchdog")
            self.call.assert_not_called()

    def test_partial_auth_multiple_instances_and_process_change(self):
        self.request.side_effect = [models.ModelAuthenticationRequired, {}]
        self.inventory.return_value *= 2
        self.assertEqual(self.observe(), {"state": "independent", "authentication": "unknown"})
        self.request.side_effect = models.ModelAuthenticationRequired
        self.assertEqual(self.observe(), {"state": "independent", "authentication": "required", "loadedCount": 2})
        self.request.side_effect = ValueError
        self.listener.side_effect = [self.identity, ("123", self.identity[1], "11")]
        self.assertEqual(self.observe(), {"state": "unknown"})

    def test_public_listener_wins_over_empty_missing_stale_and_matching_cli(self):
        name = "qwen4-35b-a3b"
        instance = {"id": name, "config": {"context_length": 262144}}
        native = {"models": [{"type": "llm", "key": name, "loaded_instances": [instance]}]}
        self.request.side_effect = lambda path: native if path.startswith("/api") else {"data": [{"id": name}]}
        args = (self.home, "nonce", "model-bind", "a" * 64, "local")
        matching = {"type": "llm", "identifier": name, "contextLength": 262144}
        stale = {**matching, "identifier": "other", "contextLength": 4096}
        with patch.object(managed_service, "CODE", Path(managed_service.__file__).parent.parent):
            for rows in ([], None, [stale], [matching, stale], [matching]):
                with self.subTest(rows=rows):
                    self.inventory.side_effect = ValueError if rows is None else None
                    self.inventory.return_value = rows
                    status = self.observe()
                    self.assertEqual(status["model"], name)
                    self.assertEqual(status["context"], 262144)
                    self.assertEqual(status["authentication"], "disabled")
                    self.assertNotIn("loadedCount", status)
                    plan = privilege.managed_plan(*args, model_vendor="llmster")
                    self.assertEqual(plan["model"], name)
                    self.assertIn(status["instanceHash"], plan["actions"][0])
                    self.assertEqual(privilege.current_plan(self.home, plan), plan)
        self.inventory.assert_not_called()
        self.call.assert_not_called()

    def test_public_listener_requires_one_verified_instance_even_with_matching_preset(self):
        preset = {"source": "native", "model": "sample", "context": 262144, "gpu": "max"}
        models.write_record(self.home / "model-source.json", preset)
        instance = {"id": "sample", "config": {"context_length": 262144}}
        row = {"type": "llm", "key": "sample", "loaded_instances": []}
        exposed = {"data": [{"id": "sample"}]}
        self.request.side_effect = lambda path: {"models": [row]} if path.startswith("/api") else exposed
        detail = models.status(self.home, self.home)
        self.assertEqual(detail["loadCommand"], "lms load sample --identifier sample --context-length 262144 --gpu max --yes")
        for instances, count in (([], 0), ([instance, instance], 2), ([{}], None), ([{**instance, "id": "other"}], None)):
            with self.subTest(instances=instances):
                row["loaded_instances"] = instances
                status = self.observe()
                self.assertEqual(status["authentication"], "disabled")
                self.assertEqual(status.get("loadedCount"), count)
                self.assertNotIn("model", status)
                self.assertNotIn("instanceHash", status)
                with self.assertRaises(ValueError):
                    privilege.managed_plan(self.home, "nonce", "model-bind", "a" * 64, "local",
                                           model_vendor="llmster", model="sample")
        self.call.assert_not_called()

    def test_connect_defaults_only_for_a_unique_live_server(self):
        from hcm import server
        from types import SimpleNamespace
        app = SimpleNamespace(workspace=SimpleNamespace(home=self.home, state=self.home), platform="Native Ubuntu")
        role = dict(environment="local", modelSource="llmster", modelConfigured=False, model="sample")
        self.enterContext(patch.object(server, "workflow_status", return_value={
            "environments": [role], "modelReference": "a"*64}))
        self.enterContext(patch.object(managed_service, "service_version", return_value="current"))
        row = dict(engine="llmster", serving="responding", detectionOnly=False)
        scan = self.enterContext(patch.object(models, "rescan_engines", return_value=[row]))
        action = {"operation": "model-connect"}
        self.assertEqual(server.local_connect_request(app, action), {
            "operation": "model-bind", "model": "sample", "environment": "local",
            "modelVendor": "llmster", "reference": "a"*64})
        role["modelConfigured"] = True
        self.assertEqual(server.local_connect_request(app, action)["operation"], "model-reconnect")
        scan.return_value = [row, {**row, "engine": "lmstudio"}]
        with self.assertRaises(ValueError):
            server.local_connect_request(app, action)
        for invalid in ({"modelVendor": "ollama"}, {"modelVendor": "windows-llmster"}, {"port": 8888}):
            with self.assertRaises(ValueError):
                server.local_connect_request(app, {**action, **invalid})
        self.call.assert_not_called()

    def test_review_binds_process_and_model_without_adopting_server(self):
        self.enterContext(patch.object(managed_service, "CODE", self.home))
        args = (self.home, "nonce", "model-bind", "a" * 64)
        plan = privilege.managed_plan(*args, "local", model_vendor="llmster", model="sample")
        self.assertEqual(plan["actions"][0][-8:], ["--source", "llmster", "--pid", "123", "--port", "1234",
                                                  "--model", "sample"])
        self.assertEqual(privilege.current_plan(self.home, plan), plan)
        self.listener.return_value = ("123", self.identity[1], "11")
        self.assertNotEqual(privilege.current_plan(self.home, plan), plan)
        self.listener.return_value = None
        with self.assertRaisesRegex(ValueError, "listener changed"):
            privilege.current_plan(self.home, plan)
        with self.assertRaisesRegex(ValueError, "reserved for Local"):
            privilege.managed_plan(*args, "cloud", model_vendor="llmster")
        self.call.assert_not_called()

    def test_approval_distinguishes_legacy_different_and_unreadable_services(self):
        helper = self.home / "hcm/managed_service.py"
        helper.parent.mkdir()
        with patch.object(managed_service, "CODE", self.home):
            for contents, status in [(None, "unverified"), ("other version", "different"),
                                     ("Type the environment name to approve: ", "legacy")]:
                if contents:
                    helper.write_text(contents)
                plan = privilege.managed_plan(self.home, "nonce", "model-bind", "a" * 64, "local",
                                              model_vendor="llmster", model="sample")
                self.assertEqual(plan["approval"], {"vendor": "llmster", "service": status, "authentication": "required", "listener": "independent"})
                self.assertNotIn("--reviewed-start", plan["actions"][0])

    def test_only_complete_reviews_on_a_current_helper_pin_the_listener(self):
        with patch.object(managed_service, "CODE", Path(managed_service.__file__).parent.parent):
            for operation in ("model-bind", "model-reconnect"):
                args = (self.home, "nonce", operation, "a" * 64, "local")
                plan = privilege.managed_plan(*args, model_vendor="llmster", model="sample")
                self.assertEqual(plan["approval"], {"vendor": "llmster", "service": "current", "authentication": "required", "listener": "independent"})
                action = plan["actions"][0]
                self.assertEqual(action[action.index("--reviewed-start") + 1], "10")
                self.assertEqual(privilege.current_plan(self.home, plan), plan)
                for vendor in ("lmstudio", "windows-llmster"):
                    incomplete = privilege.managed_plan(*args, model_vendor=vendor)
                    self.assertIsNone(incomplete["approval"]["service"])
                    self.assertNotIn("--reviewed-start", incomplete["actions"][0])

    def test_local_only_plan_requires_consistent_model_and_authentication(self):
        args = (self.home, "nonce", "model-bind", "a" * 64, "local")
        inventory = {"models": [{"type": "llm", "key": "sample", "loaded_instances": [{"id": "sample", "config": {}}]}]}
        self.request.side_effect = lambda path: inventory if path.startswith("/api") else {"data": [{"id": "sample"}]}
        with patch.object(managed_service, "CODE", Path(managed_service.__file__).parent.parent):
            plan = privilege.managed_plan(*args, model_vendor="llmster")
            self.assertEqual(plan["approval"]["authentication"], "disabled")
            self.assertIn("--local-only", plan["actions"][0])
            self.assertEqual(privilege.current_plan(self.home, plan), plan)
            with self.assertRaises(ValueError):
                privilege.managed_plan(*args, model_vendor="llmster", model="wrong")
            row = inventory["models"][0]
            row["loaded_instances"][0]["elapsed"] = 100
            status = self.observe()
            with patch.object(models, "listener_status", return_value={**status, "state": "managed"}):
                self.assertEqual(privilege.current_plan(self.home, plan), plan)
            row["key"] = "other-model"
            self.assertNotEqual(privilege.current_plan(self.home, plan), plan)
            row["key"] = "sample"
            row["loaded_instances"][0]["config"]["context_length"] = 4096
            self.assertNotEqual(privilege.current_plan(self.home, plan), plan)
            self.request.side_effect = models.ModelAuthenticationRequired
            changed = privilege.current_plan(self.home, plan)
            self.assertNotIn("--local-only", changed["actions"][0])
            self.assertNotEqual(changed, plan)
            self.request.side_effect = [models.ModelAuthenticationRequired, inventory]
            with self.assertRaisesRegex(ValueError, "both llmster APIs"):
                privilege.current_plan(self.home, plan)

    def test_complete_approval_skips_typing_and_rejects_stale_process(self):
        pid = os.getpid()
        started = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
        with patch("builtins.input", side_effect=AssertionError("Unexpected prompt")):
            managed_service.confirm_local_model(started, pid)
            with self.assertRaisesRegex(PermissionError, "changed after review"):
                managed_service.confirm_local_model("0", pid)

    def test_manual_review_still_requires_explicit_local_approval(self):
        with patch("builtins.input", return_value="cloud") as prompt, patch("builtins.print") as output:
            with self.assertRaisesRegex(PermissionError, "cancelled"):
                managed_service.confirm_local_model(None, None)
            prompt.assert_called_once_with("Your confirmation: ")
            self.assertIn("    local", output.call_args.args[0])
            self.assertIn("press Enter", output.call_args.args[0])
            prompt.return_value = "local"
            managed_service.confirm_local_model(None, None)

    def test_incomplete_arguments_cannot_claim_a_full_review(self):
        args = ["managed_service.py", "model-bind", "a" * 64, "--environment", "local",
                "--source", "llmster", "--port", "1234", "--pid", "123", "--reviewed-start", "10"]
        with (patch("sys.argv", args), patch("os.geteuid", return_value=0),
              patch("sys.stdin.isatty", return_value=True), patch("sys.stderr"),
              patch.object(managed_service, "select_model") as select):
            with self.assertRaises(SystemExit):
                managed_service.main()
            select.assert_not_called()
            args.extend(["--model", "sample"])
            managed_service.main()
            self.assertEqual(select.call_args.kwargs["reviewed_start"], "10")
            args.extend(["--local-only", "b" * 64])
            managed_service.main()
            self.assertEqual(select.call_args.kwargs["local_only_instance"], "b" * 64)
            args[args.index("llmster")] = "lmstudio"
            with self.assertRaises(SystemExit):
                managed_service.main()

    def test_generation_inherits_server_defaults(self):
        self.request.side_effect = [{"data": [{"id": "sample"}]}, {"choices": [{"message": {"content": "OK"}}]},
                                    {"models": []}]
        models.verify({"model": "sample", "context": 32768, "generation": {"temperature": .1}})
        call = self.request.call_args_list[1]
        self.assertEqual(set(call.args[1]), {"model", "messages"})
        self.assertGreater(call.kwargs["timeout"], 0)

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
        names = {1234: home / ".lmstudio/bin/llmster", 11434: Path("/usr/bin/ollama"),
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

    def test_changed_process_discards_discovery(self):
        info = Path(__file__).stat()
        with (patch("hcm.managed_inference.listener_process", side_effect=[ValueError(), 30, 31, ValueError()]),
              patch("os.readlink", return_value="/usr/bin/ollama"), patch.object(Path, "stat", return_value=info),
              patch("hcm.model_channel.VerifiedLoopback"),
              patch.object(models, "engine_listing", return_value={"version": "1.0", "models": []})):
            row = models.rescan_engines(Path("/home/fixture"))[1]
            self.assertIsNone(row["version"])
            self.assertIsNone(row["models"])
