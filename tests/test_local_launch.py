"""Offline Local launch checks. No live model, service changes or tokens."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from hcm import desktop_client, models, privilege


class LocalLaunch(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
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
        self.assertEqual(self.observe(), {"state": "independent", "authentication": "disabled", "loadedCount": 2})
        self.request.side_effect = ValueError
        self.listener.side_effect = [self.identity, ("123", self.identity[1], "11")]
        self.assertEqual(self.observe(), {"state": "unknown"})

    def test_review_binds_process_and_model_without_adopting_server(self):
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
