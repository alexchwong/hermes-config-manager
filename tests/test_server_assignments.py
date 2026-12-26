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
            **self.guard.expected, "files": managed_guard.fingerprint([self.policy])}))
        stack.enter_context(patch.object(service.managed_runtime, "verify_daemon"))
        stack.enter_context(patch.object(service.managed_inference, "linux_link_disabled", return_value=True))
        stack.enter_context(patch.object(service.sys.stdin, "isatty", return_value=True))
        self.one = stack.enter_context(self.vendor("lmstudio"))
        self.two = stack.enter_context(self.vendor("lmstudio"))
        Path(str(self.two.received) + "-anonymous").touch()
        self.candidates = service.server_candidates(self.owner)
        self.keys = [key for key, row in self.candidates.items() if row["pid"] in (self.one.server.pid, self.two.server.pid)]
        self.assertEqual(len(self.keys), 2)
        self.changes = dict.fromkeys(self.keys, "local")

    def reference(self):
        old = managed_guard.private_record(self.route) if self.route.exists() else None
        return service.assignment_reference(self.guard.expected, old, self.owner, service.server_candidates(self.owner))

    def apply(self, changes, ref=None, answer="approve"):
        with patch("builtins.input", side_effect=[answer, "b" * 64, "b" * 64]):
            service.review_assignments(ref or self.reference(), changes, int(time.monotonic()) + 600)

    def test_paused_writer_recovery_keeps_server_approvals_and_checks_stopped_identity(self):
        self.apply(self.changes)
        before = self.route.read_bytes(), self.policy.read_bytes()
        binding = managed_guard.private_record(self.route)
        runtime = self.guard.runtime
        self.guard.expected["roles"] = {"local": "one", "cloud": "two"}
        config = {"owner": self.owner, "installation": "test"}
        with patch.dict(os.environ, SUDO_UID=str(self.owner)), patch.object(
                service, "owner_configuration", return_value=config), patch.object(
                service.managed_runtime, "ManagedDocker", return_value=runtime), patch.object(
                managed_guard, "inventory", return_value=self.guard.expected), patch.object(
                service.subprocess, "run") as stop:
            for role, identity in self.guard.expected["roles"].items():
                paused = {"Id": identity, "State": {"Paused": True, "Running": True, "Pid": 42, "StartedAt": "first"}}
                runtime.role.side_effect = None
                runtime.role.return_value = paused
                reviewed = service.paused_writer_reference(self.guard, binding, role)
                stop.reset_mock()
                self.start.reset_mock()
                with self.assertRaisesRegex(PermissionError, "paused process"):
                    service.select_model("0" * 64, role, recover_writer=True)
                stop.assert_not_called()
                stopped = {"Running": False, "Paused": False}
                for observed in (paused, {"Id": "other", "State": stopped}):
                    runtime.role.side_effect = [paused, observed]
                    with self.assertRaisesRegex(PermissionError, "verified stopped"):
                        service.select_model(reviewed, role, recover_writer=True)
                self.start.assert_not_called()
                runtime.role.side_effect = [paused, {"Id": identity, "State": stopped}]
                service.select_model(reviewed, role, recover_writer=True)
                self.start.assert_called_once()
                self.assertEqual(before, (self.route.read_bytes(), self.policy.read_bytes()))

    def test_conflicting_profile_blocks_new_grant_but_never_prevents_withdrawal(self):
        self.apply({self.keys[0]: "local"})
        before = self.route.read_bytes(), self.policy.read_bytes()
        self.stop.reset_mock()
        inspect = self.guard.runtime.inspect_role_config
        for cause in ("collision", "alias", "auxiliary", "fallback", "environment", "unknown"):
            inspect.return_value = json.dumps([cause])
            with self.assertRaisesRegex(PermissionError, cause):
                self.apply({self.keys[1]: "local"})
            self.assertEqual(before, (self.route.read_bytes(), self.policy.read_bytes()))
            self.stop.assert_not_called()
        self.apply({self.keys[0]: "neither"})
        self.assertFalse(managed_guard.private_record(self.route)["enabled"])

    def test_conflict_in_proposed_merged_settings_never_opens_access(self):
        self.guard.runtime.inspect_role_config.side_effect = ['["missing"]', '["collision"]']
        with self.assertRaisesRegex(PermissionError, "collision"):
            self.apply(self.changes)
        self.assertFalse(managed_guard.private_record(self.route)["enabled"])
        self.assertTrue(self.journal.exists())
        self.start.assert_not_called()

    def test_restore_uses_live_servers_and_never_the_saved_model_or_tuning(self):
        self.apply(self.changes)
        original = json.loads(self.policy.read_bytes())
        saved = service.managed_inference.policy("local", "old", {"default"}, [])
        saved["providers"] = {"hcm-local": {"extra_body": {"seed": 7}}}
        actual = json.loads(service.restored_local_policy(self.guard.runtime, {"default"}, self.policy, saved))
        self.assertEqual(actual, {**original, "kanban": {"dispatch_profiles": []}})
        saved["fallback_providers"] = ["other"]
        with self.assertRaises(PermissionError):
            service.restored_local_policy(self.guard.runtime, {"default"}, self.policy, saved)
        self.assertEqual(json.loads(self.policy.read_bytes()), original)

    def test_stale_tuning_is_refused_at_review(self):
        from hcm import privilege
        with self.assertRaises(ValueError):
            privilege.managed_plan(self.route.parent, "nonce", "local-generation", "a" * 64, "local", generation={"seed": 0})

    def test_migration_private_handoff_survives_interruption_without_reopening(self):
        legacy = {"role": "local", "source": "windows-lmstudio", "enabled": True, "secret": TOKEN,
                  "generation": {"temperature": 0, "seed": 0, "top_p": 0.75, "top_k": 21, "repeat_penalty": 1.2},
                  "evidence": {"nativePort": 1234, "model": "approved"}}
        managed_guard.durable_record(self.route, legacy)
        record = {"transaction": "a" * 16, "boundary": self.guard.expected, "profiles": {"local": ["default"]}}
        original = managed_guard.durable_record

        def interrupt(path, *args):
            if path == self.policy:
                raise InterruptedError()
            return original(path, *args)

        terminal = self.route.parent / "tty"
        with (patch("builtins.open", side_effect=lambda _, *a, **kw: terminal.open(*a, **kw)),
              patch.object(managed_guard, "durable_record", side_effect=interrupt), self.assertRaises(InterruptedError)):
            service.migrate_model_access(self.guard, record)
        self.assertFalse(managed_guard.private_record(self.route)["enabled"])
        self.assertIn("seed = 0", terminal.read_text())
        self.assertIn("temperature = 0", terminal.read_text())
        self.assertNotIn(TOKEN, terminal.read_text() + self.output.getvalue())
        self.assertNotIn("0.75", self.output.getvalue())
        self.assertEqual(legacy, managed_guard.private_record(next(self.route.parent.glob("legacy-model-*.json"))))
        with patch.object(service, "tuning_handoff") as show:
            service.migrate_model_access(self.guard, managed_guard.private_record(self.journal))
            show.assert_not_called()
        self.assertNotIn("model", json.loads(self.policy.read_text()))
        self.assertEqual(json.loads(self.policy.read_text())["providers"], {})
        self.assertIn(1234, service.reserved_ports())
        self.assertFalse(managed_guard.private_record(self.route)["enabled"])

    def test_old_generation_rollback_closes_approval_and_keeps_private_copy(self):
        import base64
        self.guard.worker = None
        home = self.route.parent / "home"
        home.mkdir()
        self.guard.runtime.volume.return_value = home
        policy = self.policy.read_bytes()
        record = {"operation": "local-generation", "previousConfig": None, "before": self.guard.expected,
                  "policy": base64.b64encode(policy).decode(), "binding": {"source": "windows-lmstudio",
                  "enabled": True, "role": "local", "evidence": {"nativePort": 1240}, "generation": {"seed": 0}}}
        managed_guard.durable_record(self.journal, record)
        with patch.object(service, "no_volume_writers"), patch.object(service, "tuning_handoff") as display:
            service.recover_model_policy(self.guard, record)
            display.assert_called_once_with(record["binding"])
        self.assertFalse(managed_guard.private_record(self.route)["enabled"])
        self.assertIn(1240, service.reserved_ports())
        self.assertNotIn("extra_body", self.policy.read_text())
        self.assertFalse(self.journal.exists())

    def test_no_saved_tuning_needs_no_private_display(self):
        with patch("builtins.open") as terminal:
            service.tuning_handoff({})
            service.tuning_handoff({"generation": {}})
            terminal.assert_not_called()

    def test_active_assignment_review_is_bound_to_session_workers_and_deadline(self):
        self.apply(self.changes)
        self.stop.reset_mock()
        self.guard.worker = None
        self.guard.expected["roles"] = {"local": "agent", "cloud": "other"}
        running = {"Id": "agent", "State": {"Running": True, "Pid": os.getpid(), "StartedAt": "now"}}
        self.guard.runtime.role.side_effect = lambda role, image: (
            running if role == "local" else {"State": {"Running": False}})
        receipt = service.STATE / service.SESSION_RECORD
        managed_guard.durable_record(receipt, service.session_evidence(self.guard, "local", ("agent", os.getpid(), "now")))
        before = managed_guard.private_record(self.route)
        changes = {self.keys[0]: "neither"}
        with patch.object(service, "gateway_workers", return_value=(2, "a"*64)) as workers:
            session = service.assignment_session(self.guard)
            ref = service.assignment_reference(self.guard.expected, before, self.owner, self.candidates, session)
            def cancel(prompt):
                with service.state_lock():
                    return "cancel"

            with patch("builtins.input", side_effect=cancel), self.assertRaisesRegex(PermissionError, "Cancelled"):
                service.review_assignments(ref, changes, int(time.monotonic()) + 600)
            workers.side_effect = [(2, "a"*64), (2, "b"*64)]
            with self.assertRaisesRegex(PermissionError, "session, workers"):
                self.apply(changes, ref)
            workers.side_effect = None
            with self.assertRaises(ValueError):
                service.review_assignments(ref, changes, int(time.monotonic()) - 1)
            self.stop.assert_not_called()
            self.assertFalse(self.journal.exists())
            self.assertEqual(managed_guard.private_record(self.route), before)
            def stop(guard):
                self.assertTrue(guard.approved_running(running))
                receipt.unlink()
                running["State"]["Running"] = False

            self.stop.side_effect = stop
            self.apply(changes, ref)
            self.stop.assert_called_once()
            self.assertIn("2 active Kanban tasks", self.output.getvalue())
            self.assertNotIn(self.keys[0], managed_guard.private_record(self.route)["servers"])
            with self.assertRaises(PermissionError):
                self.apply(changes, ref)
            self.stop.assert_called_once()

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

    def test_mixed_review_reserves_native_ports_and_withdraws_unpaired(self):
        helper = Mock()
        helper.state.return_value = "connected"
        server = dict(source="windows-lmstudio", path=r"C:\Apps\LM Studio.exe", sha256="a"*64,
                      started="123", pid=555, port=1234, principal="host/S-1-5-21-1001",
                      listeners=["127.0.0.1"], linkDigest="b"*64)
        helper.report.return_value = {"servers": [server]}
        helper.link.return_value = True
        key = service.server_key(self.owner, 1234, server["sha256"], server["source"])
        with (patch.object(service.cloud_boundary, "network_mode", return_value="nat"),
              patch.object(service, "HelperClient", return_value=helper),
              patch.object(service.managed_inference.WindowsStudio, "listing", return_value={"data": [], "models": []})):
            self.apply({self.keys[0]: "local", key: "local"})
            record = managed_guard.private_record(self.route)
            self.assertEqual(set(service.checked_assignments(record, self.owner)), {key, self.keys[0]})
            self.assertEqual(service.RunningModel(self.guard).windows_targets(), [1234])
            self.assertIn(1234, service.reserved_ports())
            helper.link.assert_called_once()
            server["principal"] = "different/S-1-5-21-1001"
            with self.assertRaises(ValueError):
                service.assigned_target(self.owner, record["servers"][key], helper)
            helper.state.return_value = "closed"
            self.apply({key: "neither"})
            self.assertEqual(service.RunningModel(self.guard).windows_targets(), [1234])
            self.assertNotIn(key, managed_guard.private_record(self.route)["servers"])

    def test_windows_move_requires_worker_exit_even_if_wsl_rebooted(self):
        helper = Mock()
        helper.state.return_value = "connected"
        server = dict(source="windows-ollama", path=r"C:\Apps\ollama.exe", sha256="a"*64,
                      started="123", pid=555, port=11434, principal="host/S-1-5-21-1001",
                      listeners=["127.0.0.1"], linkDigest=None)
        helper.report.return_value = {"servers": [server]}
        snapshot = dict(observed="234", survivor=False, launch={"mode": "serve", "members": [
            {"pid": 555, "started": "123"}, {"pid": 556, "started": "124"}]})
        helper.evidence.return_value = snapshot
        key = service.server_key(self.owner, server["port"], server["sha256"], server["source"])
        with (patch.object(service.cloud_boundary, "network_mode", return_value="nat"),
              patch.object(service, "HelperClient", return_value=helper),
              patch.object(service.managed_inference.WindowsNative, "ollama_disabled", return_value=True),
              patch.object(service.managed_inference.WindowsNative, "listing", return_value={"models": []})):
            self.apply({key: "local"})
            self.assertIn(key, managed_guard.private_record(self.route)["pendingServers"])
            helper.disable_cloud.assert_not_called()
            server.update(started="345", pid=557)
            snapshot["survivor"] = True
            with patch.object(service.managed_inference, "BOOT_ID", "c"*36), self.assertRaises(PermissionError):
                self.apply({key: "local"})
            snapshot["survivor"] = False
            snapshot["launch"]["members"] = [{"pid": 557, "started": "345"}]
            self.apply({key: "local"})
            self.assertIn(key, managed_guard.private_record(self.route)["servers"])
            snapshot["observed"] = "456"
            self.apply({key: "cloud"})
            self.assertFalse(managed_guard.private_record(self.route)["enabled"])
            self.assertIn(11434, service.reserved_ports())
            with self.assertRaises(PermissionError):
                self.apply({key: "cloud"})
            server.update(started="567", pid=558)
            snapshot["launch"]["members"] = [{"pid": 558, "started": "567"}]
            self.apply({key: "cloud"})
            self.assertEqual(managed_guard.private_record(self.route)["servers"][key]["authority"]["role"], "cloud")

    def test_batch_preserves_dispatch_and_withdraws_offline(self):
        ref = self.reference()
        self.apply(self.changes, ref)
        service.getpass.assert_called_once()
        record = managed_guard.private_record(self.route)
        self.assertEqual(set(service.checked_assignments(record, self.owner)), set(self.keys))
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

    def test_launch_keeps_unavailable_address_and_rechecks_live_grant(self):
        self.apply(self.changes)
        self.one.server.terminate()
        self.one.server.wait(timeout=5)
        record = managed_guard.private_record(self.route)
        self.guard.expected["roles"] = {"local": "a" * 64}
        self.guard.expected["files"] = managed_guard.fingerprint([self.policy])
        session = service.RunningModel(self.guard)
        session.role = "local"
        with ExitStack() as work:
            routes = session.local_routes(record, work)
            self.assertEqual({row[1] for row in routes.values()}, {self.one.authority[4], self.two.authority[4]})
            key, = [key for key, row in routes.items() if row[0] is not None]
            current = {"Id": "a" * 64, "State": dict(Running=True, Paused=False, Restarting=False, Pid=20, StartedAt="now")}
            verify = session.grant_check(record, key, current["State"], current["Id"])
            with patch.object(service.managed_runtime, "inspect", return_value=current):
                verify()
                managed_guard.durable_record(self.journal, {"operation": "assign-servers"})
                with self.assertRaises(PermissionError):
                    verify()
                self.journal.unlink()
                current["State"]["Pid"] = 21
                with self.assertRaises(PermissionError):
                    verify()
                current["State"]["Pid"] = 20
                managed_guard.durable_record(self.route, {**record, "revision": "5" * 16})
                with self.assertRaises(PermissionError):
                    verify()
                managed_guard.durable_record(self.route, record)
                self.policy.write_text("{}")
                with self.assertRaises(PermissionError):
                    verify()

    def test_cloud_grant_refuses_changed_profile_before_next_delivery(self):
        home = self.one.home
        self.guard.runtime.cloud_home.return_value = home
        self.guard.expected["roles"] = {"cloud": "a" * 64}
        self.guard.expected["files"] = managed_guard.fingerprint([self.policy])
        session = service.RunningModel(self.guard)
        session.role = "cloud"
        session.cloud_fingerprint = service.managed_runtime.cloud_policy_fingerprint(home)
        current = {"Id": "a" * 64, "State": dict(Running=True, Paused=False, Restarting=False, Pid=20, StartedAt="now")}
        record = {"enabled": True, "revision": "a" * 16, "servers": {"test": {"authority": {"role": "cloud"}}}}
        managed_guard.durable_record(self.route, record)
        with (patch.object(service, "policy_paths", return_value={"cloud": self.policy}),
              patch.object(service.managed_runtime, "inspect", return_value=current)):
            verify = session.grant_check(record, "test", current["State"], current["Id"])
            verify()
            config = home / "config.yaml"
            original = session.cloud_fingerprint
            with (patch.object(service.managed_runtime, "ManagedDocker") as reader,
                  patch.object(service, "review_cloud_provider") as review):
                config.write_text('{"model":{"provider":"lmstudio"}}')
                fingerprint = service.managed_runtime.cloud_policy_fingerprint(home)
                review.return_value = (fingerprint, "blocked", "model")
                with self.assertRaises(PermissionError):
                    verify()
                config.write_text('{}')
                fresh = service.managed_runtime.cloud_policy_fingerprint(home)
                review.return_value = (fresh, "absent", None)
                verify()
                review.assert_called_with(reader.return_value)
                self.assertEqual(session.cloud_fingerprint, original)
                config.write_text('{"model":{"provider":"lmstudio"}}')
                with self.assertRaises(PermissionError):
                    verify()
                self.assertEqual(review.call_count, 3)

                # The gateway can finish initialising a newer settings file
                # while the offline reader is inspecting the previous one.
                def initialise(_reader):
                    if config.read_text() == "{}":
                        config.write_text('{"model": {}}')
                    return service.managed_runtime.cloud_policy_fingerprint(home), "absent", None

                config.write_text('{}')
                review.side_effect = initialise
                with patch.object(service, "check_restored_cloud") as restored:
                    verify()
                    self.assertEqual(restored.call_count, 2)

                def unstable(_reader):
                    config.write_text(config.read_text() + " ")
                    return service.managed_runtime.cloud_policy_fingerprint(home), "absent", None

                review.side_effect = unstable
                with self.assertRaises(PermissionError):
                    verify()
                self.assertEqual(review.call_count, 7)

    def test_ollama_change_preserves_other_fields_and_refuses_races(self):
        home = self.two.home
        folder = home / ".ollama"
        folder.mkdir(mode=0o700)
        path = folder / "server.json"
        for initial in (None, {"other": ["retained"], "disable_ollama_cloud": False}):
            if initial:
                path.write_text(json.dumps(initial))
                path.chmod(0o600)
            with service.ollama_directory(self.owner) as directory:
                original = service.ollama_settings(directory, self.owner)[1]
            service.write_disabled(self.owner, original)
            self.assertEqual(json.loads(path.read_text()), {**(initial or {}), "disable_ollama_cloud": True})
            with self.assertRaises(PermissionError):
                service.write_disabled(self.owner, original)
        path.write_text('{"before":1}')
        with service.ollama_directory(self.owner) as directory:
            original = service.ollama_settings(directory, self.owner)[1]
            path.write_text('{"other":2}')
            with self.assertRaises(PermissionError):
                service.write_disabled(self.owner, original)
            self.assertEqual(path.read_text(), '{"other":2}')
            path.chmod(0o666)
            with self.assertRaises(PermissionError):
                service.ollama_settings(directory, self.owner)
            path.unlink()
            path.symlink_to(self.two.settings)
            with self.assertRaises(OSError):
                service.ollama_settings(directory, self.owner)

    def test_worker_started_after_grant_survives_withdrawal_in_history(self):
        boot = service.managed_inference.BOOT_ID
        item = {"authority": {"source": "ollama", "role": "cloud"},
                "live": {"boot": boot, "pid": 22, "start": "10", "workers": [[22, "10"]]}}
        record = {"version": 2, "revision": "a"*16, "servers": {"key": item}}
        managed_guard.durable_record(self.route, record)
        session = service.RunningModel(self.guard)
        session.role = "cloud"
        session.approval = ("agent", 123, "now")
        self.guard.runtime.role.return_value = {"Id": "agent", "State": {"Running": True, "Pid": 123, "StartedAt": "now"}}
        channel = Mock(assignment=item, revision=record["revision"], lease=None, fenced=False)
        session.channels["key"] = channel
        channel.target.server_record.return_value = {**item, "live": {**item["live"], "workers": [[22, "10"], [23, "11"]]}}
        self.guard.expected["roles"] = {"cloud": "agent"}
        self.guard.worker = None
        managed_guard.durable_record(service.STATE / service.CLOUD_TABLE, {"table": "saved"})
        receipt = service.STATE / service.SESSION_RECORD
        with patch.object(session, "check_boundary"), patch.object(
                service.managed_inference, "process_start", return_value="555"):
            managed_guard.durable_record(receipt, service.session_evidence(self.guard, "cloud", session.approval))
            session.check()
            self.assertEqual(managed_guard.private_record(receipt),
                             service.session_evidence(self.guard, "cloud", session.approval))
        updated = managed_guard.private_record(self.route)
        self.assertEqual(updated["servers"]["key"], item)
        with patch.object(service.managed_inference, "process_start", side_effect=lambda pid: {23: "11"}.get(pid)):
            self.assertEqual(service.used_ports(updated)["priorWorkers"], [["cloud", boot, [[23, "11"]]]])
        managed_guard.durable_record(self.route, {**updated, "revision": "b"*16, "servers": {}})
        channel.target.server_record.return_value = {
            **item, "live": {**item["live"], "workers": [*item["live"]["workers"], [24, "12"]]}}
        with self.assertRaises(PermissionError):
            session.remember_workers("key", channel)
        self.assertEqual(managed_guard.private_record(self.route)["servers"], {})

    def test_detached_worker_needs_proven_exit_on_both_hosts(self):
        target = Mock()
        for host in ({}, {"boot": service.managed_inference.BOOT_ID}):
            live = {**host, "pid": 22, "start": "10"}
            before = {"live": {**live, "workers": [[22, "10"], [23, "11"]]}}
            after = {"live": {**live, "workers": [[22, "10"]]}}
            with self.subTest(host=host), patch.object(service.managed_inference, "process_start") as start:
                start.return_value = "11"
                target.helper.evidence.return_value = {"survivor": True}
                with self.assertRaises(PermissionError):
                    service.check_departed_workers(before, after, target)
                start.return_value = "13"
                target.helper.evidence.return_value = {"survivor": False}
                service.check_departed_workers(before, after, target)
        target.helper.evidence.assert_called_with(target.server, [[23, "11"]])

    def test_withdrawal_and_changed_port_do_not_clear_a_surviving_worker(self):
        boot = service.managed_inference.BOOT_ID
        item = {"authority": {"source": "ollama", "role": "cloud"},
                "live": {"boot": boot, "pid": 22, "start": "10", "workers": [[22, "10"], [23, "11"]]}}
        old = {"version": 2, "servers": {"old": item}}
        with patch.object(service.managed_inference, "process_start", side_effect=lambda pid: {23: "11"}.get(pid)):
            withdrawn = service.used_ports(old)
            self.assertEqual(withdrawn["priorWorkers"], [["cloud", boot, [[23, "11"]]]])
            with self.assertRaisesRegex(PermissionError, "retain context"):
                service.assignment_history(withdrawn, {"new": item}, {}, {"new": "local"}, {"new": {"port": 8080}})
        with patch.object(service.managed_inference, "process_start", return_value="12"):
            self.assertEqual(service.assignment_history(withdrawn, {"new": item}, {}, {"new": "local"},
                                                        {"new": {"port": 8080}}), {})

    def test_cancelled_windows_move_retains_native_workers_across_wsl_restart(self):
        previous = {"pendingServers": {"old": {"principal": "host/SID", "processes": [[55, "100"]]}}}
        withdrawn = service.used_ports(previous)
        item = {"authority": {"source": "windows-ollama"}}
        args = (withdrawn, {"new": item}, {}, {"new": "cloud"}, {"new": {"server": {"port": 11434}}})
        with patch.object(service, "HelperClient") as helper:
            helper.return_value.evidence.return_value = {"survivor": True}
            with self.assertRaisesRegex(PermissionError, "retain context"):
                service.assignment_history(*args)
            helper.return_value.evidence.assert_called_once_with({"port": 11434}, [[55, "100"]])
            helper.return_value.evidence.return_value = {"survivor": False}
            self.assertEqual(service.assignment_history(*args), {})

    def test_restart_requires_all_recorded_workers_to_exit(self):
        previous = {"boot": service.managed_inference.BOOT_ID, "after": 120, "processes": [[22, "10"], [23, "11"]]}
        with patch.object(service.managed_inference, "process_start", side_effect=lambda pid: {23: "11"}.get(pid)):
            self.assertFalse(service.restart_proven(previous, {"start": "121"}))
        with patch.object(service.managed_inference, "process_start", return_value=None):
            self.assertFalse(service.restart_proven(previous, {"start": "120"}))
            self.assertTrue(service.restart_proven(previous, {"start": "121"}))

    def test_ollama_access_stays_closed_until_restart_and_fresh_review(self):
        from contextlib import closing
        import shutil
        import socket
        import subprocess
        import sys
        import threading
        from hcm.managed_files import UnixConnection
        from vendor_api_fixture import OLLAMA

        home = self.two.home
        binary = home / "ollama"
        shutil.copyfile(sys.executable, binary)
        binary.chmod(0o700)
        (home / "serve").write_text(OLLAMA)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        def start():
            process = self.enterContext(subprocess.Popen(
                [binary, "serve"], cwd=home, stdout=subprocess.PIPE, text=True,
                env={"HOME": str(home), "PYTHONHOME": sys.base_prefix, "OLLAMA_KV_CACHE_DISK_SIZE": "0",
                     "OLLAMA_HOST": f"127.0.0.1:{port}"}))
            self.addCleanup(process.terminate)
            self.assertEqual(process.stdout.readline().strip(), "ready")
            return process

        process = start()
        key, = [key for key, item in service.server_candidates(self.owner).items() if item["pid"] == process.pid]
        self.apply({key: "local"})
        record = managed_guard.private_record(self.route)
        self.assertFalse(record["enabled"])
        self.assertIn(key, record["pendingServers"])
        self.assertTrue(service.server_mode(record, self.owner))
        with self.assertRaises(PermissionError):
            self.apply({key: "local"})
        process.terminate()
        process.wait(timeout=5)
        time.sleep(.05)
        start()
        self.apply({key: "local"})
        record = managed_guard.private_record(self.route)
        self.assertNotIn("pendingServers", record)
        target = self.enterContext(closing(service.assigned_target(self.owner, record["servers"][key])))
        path = home / "test.sock"
        channel = self.enterContext(service.managed_inference.Channel(
            path, target, target.model, None, Path("/proc/self/ns/pid").stat().st_ino, uid=self.owner))
        thread = threading.Thread(target=channel.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(channel.shutdown)

        def ask(model=None):
            with closing(UnixConnection(path, self.owner)) as client:
                if model is None:
                    client.request("GET", "/v1/models")
                else:
                    client.request("POST", "/v1/embeddings", json.dumps({"model": model, "input": "private"}),
                                   {"Content-Type": "application/json"})
                with client.getresponse() as result:
                    return result.status, json.load(result)
        self.assertEqual(ask()[1]["data"], [{"id": "small:7b", "object": "model"}])
        self.assertEqual(ask("small:7b")[0], 200)
        for name in ("remote", "new:cloud", "unlisted"):
            self.assertNotEqual(ask(name)[0], 200)
        (home / "enabled").touch()
        self.assertNotEqual(ask("small:7b")[0], 200)
        self.assertNotEqual(ask()[0], 200)
        self.assertEqual((home / "delivery").read_text(), "small:7b\n")
        self.apply({key: "cloud"})
        self.assertFalse(managed_guard.private_record(self.route)["enabled"])
        self.assertEqual(json.loads(self.policy.read_text())["providers"], {})

    def test_interrupted_drain_cannot_resume_a_gateway_or_clear_its_incident(self):
        self.apply(self.changes)
        self.guard.expected["roles"] = {"local": "a" * 64, "cloud": "b" * 64}
        self.guard.worker = None
        self.guard.incident = service.STATE / "incident.json"
        self.stop.side_effect = OSError("lost terminal during drain")
        with self.assertRaises(OSError):
            self.apply(dict.fromkeys(self.keys, "neither"))
        intent = service.interrupted_change()
        managed_guard.durable_record(service.STATE / service.SESSION_RECORD, {"role": "local"})
        with patch.object(service, "owner_configuration", return_value={"owner": self.owner, "installation": "test"}), \
                patch.object(service.managed_runtime, "ManagedDocker", return_value=self.guard.runtime):
            with self.assertRaisesRegex(PermissionError, "Interrupted maintenance"):
                service.serve()
            self.guard.trip.assert_called_once()
        self.guard.blocked = True
        incident = {"time": 1, "scope": "both", "stopVerified": False}
        managed_guard.durable_record(self.guard.incident, incident)
        self.stop.side_effect = None
        with patch.object(managed_guard, "halt", side_effect=[False, True]):
            with self.assertRaises(PermissionError):
                service.recover_servers(self.guard, intent)
            self.assertTrue(self.journal.exists())
            self.assertFalse(managed_guard.private_record(self.route)["enabled"])
            service.recover_servers(self.guard, intent)
        self.assertFalse(self.journal.exists())
        self.assertTrue(self.guard.blocked)
        self.assertEqual(managed_guard.private_record(self.guard.incident), incident)
        self.assertEqual(managed_guard.private_record(self.route)["servers"], {})
        self.assertEqual(json.loads(self.policy.read_text())["providers"], {})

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
