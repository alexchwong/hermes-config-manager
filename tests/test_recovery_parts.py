"""The disposable recovery entry point schedules each exercise exactly once."""
from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import installed_boundary
import installed_model_route as driver


class RecoveryParts(unittest.TestCase):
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
