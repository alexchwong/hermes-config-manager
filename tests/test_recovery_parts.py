"""The disposable recovery entry point schedules each exercise exactly once."""
from contextlib import ExitStack, redirect_stdout
import io
import json
import sys
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import installed_boundary
import installed_model_route as driver


class RecoveryParts(unittest.TestCase):
    def test_review_with_and_without_a_running_gateway(self):
        from hcm.managed_files import FileClient

        def query(command, **kwargs):
            # Execute the same owner-side status reader without sudo.
            offset = command.index("-c")
            with patch.object(sys, "argv", ["-c", *command[offset+2:]]), redirect_stdout(io.StringIO()) as output:
                exec(command[offset + 1], {})
            return output.getvalue()

        owner = SimpleNamespace(pw_name="owner", pw_dir="/home/owner")
        for stop in (None, {"role": "local", "workers": 1}):
            status = {"serverReview": "a"*64}
            if stop:
                status["serverStop"] = stop
            response = io.StringIO(json.dumps(status))
            response.status = 200
            with (patch.object(FileClient, "request", return_value=response),
                  patch.object(driver.subprocess, "check_output", side_effect=query)):
                self.assertEqual(driver.role_status(owner, "server-review"), ["a"*64, stop])

    def test_disconnected_reboot_is_hosted_only_and_restores_configuration_on_failure(self):
        import wsl_windows_foundation as relay
        with (tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)),
              patch.object(relay, "installed") as setup, patch.object(relay.subprocess, "run") as shutdown,
              patch.dict(relay.os.environ, {"RUNNER_ENVIRONMENT": "self-hosted", "RUNNER_OS": "Windows",
                                            "GITHUB_ACTIONS": "true"})):
            with self.assertRaises(RuntimeError):
                relay.installed_and_reboot(Path(tmp))
            setup.assert_not_called()
            shutdown.assert_not_called()
            relay.os.environ["RUNNER_ENVIRONMENT"] = "github-hosted"
            config = Path(tmp) / ".wslconfig"
            for original in (None, b"[wsl2]\r\nmemory=4GB\r\n"):
                if original:
                    config.write_bytes(original)
                def offline(*args, **kwargs):
                    if args[0] == "cat":
                        return SimpleNamespace(stdout="after" if b"networkingMode=none" in
                                               (config.read_bytes() if config.exists() else b"") else "before")
                    self.assertIn("--disconnected-wsl", args)
                    raise TimeoutError()
                with patch.object(relay, "wsl", side_effect=offline), self.assertRaises(TimeoutError):
                    relay.installed_and_reboot(Path(tmp))
                self.assertEqual(config.read_bytes() if config.exists() else None, original)

    def test_combined_and_parallel_coverage_match(self):
        writer = ["exercise", "inspect_as_owner", "check_detection_only", "stop_during_transfer"]
        cloud = ["review_paused_cloud_writer", "verify_cloud_provider_terminal", "boundary", "interrupt_paused_writer"]
        routing = ["same_name_servers"]
        moves = ["move_ollama", "llama_servers"]
        cloud_routing = ["cloud_routing"]
        cuts = ["assignment_recovery"]
        calls = []
        with ExitStack() as stack:
            stack.enter_context(patch.object(driver, "STATE", Path(stack.enter_context(tempfile.TemporaryDirectory()))))
            stack.enter_context(patch.object(driver.os, "geteuid", return_value=0))
            stack.enter_context(patch.object(driver.pwd, "getpwnam"))
            stack.enter_context(patch.object(driver, "wait_for_profiles"))
            stack.enter_context(patch.object(driver.managed_guard, "private_record",
                                             return_value={"roles": {"local": "one", "cloud": "two"}}))
            for name in writer + cloud + routing + moves + cloud_routing + cuts + ["studio_fixture"]:
                target, method = (installed_boundary, "exercise") if name == "boundary" else (driver, name)
                stack.enter_context(patch.object(target, method, side_effect=lambda *args, label=name, **kw: calls.append(label)))
            for part, steps in (("recovery", writer + cloud + routing + moves + cloud_routing + cuts), ("writer-recovery", writer),
                                ("cloud-recovery", cloud), ("model-routing", ["studio_fixture"] + routing),
                                ("server-moves", moves), ("assignment-recovery", cuts), ("cloud-routing", cloud_routing),
                                ("windows-relay", ["studio_fixture", "same_name_servers"])):
                calls.clear()
                with self.subTest(part=part), patch.object(driver.sys, "argv", ["test", "--disposable", "owner", "--" + part]):
                    driver.main()
                    self.assertEqual(calls, steps)
                    if "same_name_servers" in steps:
                        self.assertEqual(driver.same_name_servers.call_args.kwargs.get("prepare_relay", False),
                                         part == "windows-relay")
                    if "exercise" in steps:
                        self.assertEqual(driver.exercise.call_args.args[-1], "--recovery")
