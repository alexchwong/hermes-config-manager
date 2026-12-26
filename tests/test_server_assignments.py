"""Private server review and durable publication with synthetic Linux listeners."""
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from hcm import managed_guard, managed_service as service
from test_vendor_model_route import VendorRouteTest as _VendorFixtures
from vendor_api_fixture import TOKEN


class AssignmentTest(unittest.TestCase):
    vendor = _VendorFixtures.vendor

    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.output = stack.enter_context(redirect_stdout(io.StringIO()))
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.route = root / "model-route.json"
        self.policy = root / "config.yaml"
        self.journal = root / "pending-policy.json"
        managed_guard.durable_record(self.policy, {"kanban": {"dispatch_profiles": ["default"]}}, 0o644)
        self.owner = os.getuid()
        runtime = Mock(owner=self.owner)
        runtime.role.return_value = {"State": {"Running": False}}
        runtime.profiles.return_value = ["default"]
        runtime.inspect_role_config.return_value = b'["missing"]'
        self.guard = Mock(runtime=runtime, blocked=False, expected={"image": "pinned", "files": managed_guard.fingerprint([self.policy])})
        self.stop, self.start = Mock(), Mock()
        for name, value in dict(STATE=root, MODEL_ROUTE=self.route, CODE=Path(service.__file__).resolve().parents[1],
                                owner_runtime=lambda: ({"owner": self.owner}, runtime), installed_files=lambda: [],
                                policy_paths=lambda: {"local": self.policy}, quiesce=self.stop, start_after_review=self.start,
                                getpass=Mock(return_value=TOKEN)).items():
            stack.enter_context(patch.object(service, name, value))
        stack.enter_context(patch.object(managed_guard, "Guard", return_value=self.guard))
        stack.enter_context(patch.object(managed_guard, "inventory", side_effect=lambda *args: {
            "image": "pinned", "files": managed_guard.fingerprint([self.policy])}))
        stack.enter_context(patch.object(service.managed_runtime, "verify_daemon"))
        stack.enter_context(patch.object(service.managed_inference, "linux_link_disabled", return_value=True))
        stack.enter_context(patch.object(service.sys.stdin, "isatty", return_value=True))
        self.one = stack.enter_context(self.vendor("lmstudio"))
        self.two = stack.enter_context(self.vendor("lmstudio"))
        Path(str(self.two.received) + "-anonymous").touch()
        self.candidates = service.studio_candidates(self.owner)
        self.keys = [key for key, row in self.candidates.items() if row["pid"] in (self.one.server.pid, self.two.server.pid)]
        self.assertEqual(len(self.keys), 2)
        self.changes = dict.fromkeys(self.keys, "local")

    def reference(self):
        old = managed_guard.private_record(self.route) if self.route.exists() else None
        return service.studio_review(self.guard.expected, old, self.owner, service.studio_candidates(self.owner))

    def apply(self, changes, ref=None, answer="approve"):
        with patch("builtins.input", side_effect=[answer, "b" * 64, "b" * 64]):
            service.review_studios(ref or self.reference(), changes, int(time.monotonic()) + 600)

    def test_cancel_stale_and_ambiguous_grants_have_no_effect(self):
        for changes, ref, answer in [(self.changes, None, "cancel"), (self.changes, "0" * 64, "approve"),
                                     ({self.keys[0]: "cloud"}, None, "approve"),
                                     ({self.keys[1]: "neither"}, None, "approve")]:
            with self.assertRaises((PermissionError, ValueError)):
                self.apply(changes, ref, answer)
        ref = self.reference()
        self.one.server.terminate()
        self.one.server.wait(timeout=5)
        with self.assertRaises(PermissionError):
            self.apply({self.keys[1]: "local"}, ref)
        self.stop.assert_not_called()
        self.assertFalse(self.route.exists() or self.journal.exists())

    def test_windows_review_after_full_withdrawal(self):
        self.apply(self.changes)
        with (patch.dict(os.environ, SUDO_UID=str(self.owner)),
              patch.object(service, "owner_configuration", return_value={"owner": self.owner, "installation": "test"}),
              patch.object(service.managed_runtime, "ManagedDocker", return_value=self.guard.runtime),
              patch.object(service.cloud_boundary, "network_mode", return_value="nat"),
              patch.object(os, "uname", return_value=Mock(release="WSL2")),
              patch.object(service, "helper_choice", side_effect=EOFError) as prompt):
            def review():
                self.guard.expected["files"] = managed_guard.fingerprint([self.policy])
                reference = service.model_reference(self.guard.expected, managed_guard.private_record(self.route))
                service.select_model(reference, "local", "windows-lmstudio")

            with self.assertRaises(PermissionError):
                review()
            prompt.assert_not_called()
            self.apply(dict.fromkeys(self.keys, "neither"))
            with self.assertRaises(EOFError):
                review()
            prompt.assert_called_once()
            self.assertIn(self.two.authority[4], service.reserved_ports())

    def test_batch_preserves_dispatch_and_withdraws_offline(self):
        ref = self.reference()
        self.apply(self.changes, ref)
        service.getpass.assert_called_once()
        record = managed_guard.private_record(self.route)
        self.assertEqual(set(service.checked_studios(record, self.owner)), set(self.keys))
        self.assertNotIn(TOKEN, self.policy.read_text() + self.output.getvalue())
        self.assertEqual(json.loads(self.policy.read_text())["kanban"]["dispatch_profiles"], ["default"])
        self.assertFalse(self.journal.exists())
        with self.assertRaises(PermissionError):
            self.apply(dict.fromkeys(self.keys, "neither"), ref)
        self.one.server.terminate()
        self.one.server.wait(timeout=5)
        self.apply(dict.fromkeys(self.keys, "neither"))
        self.assertFalse(managed_guard.private_record(self.route)["enabled"])
        self.assertEqual(json.loads(self.policy.read_text())["providers"], {})
        self.assertIn(self.two.authority[4], service.reserved_ports())

    def test_interrupted_publication_recovers_closed(self):
        with patch.object(service, "publish_server_boundary", side_effect=OSError):
            with self.assertRaises(OSError):
                self.apply(self.changes)
        self.start.assert_not_called()
        intent = service.interrupted_change()
        self.assertNotIn(TOKEN, self.journal.read_text())
        service.recover_servers(self.guard, intent)
        self.assertFalse(self.journal.exists())
        self.assertFalse(managed_guard.private_record(self.route)["servers"])
        self.assertEqual(json.loads(self.policy.read_text())["providers"], {})


del _VendorFixtures
