import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from hcm import cloud_boundary as boundary, managed_guard, managed_runtime, managed_service as service


class NetworkModeTest(unittest.TestCase):
    def mode(self, reply, *, release="6.6.114.1-microsoft-standard-WSL2", mirrored=False):
        with patch.object(boundary.os, "uname", return_value=SimpleNamespace(release=release)), \
                patch.object(boundary.os.path, "lexists", return_value=mirrored), \
                patch.object(boundary.subprocess, "run", side_effect=[reply]):
            return boundary.network_mode()

    def test_only_a_reported_nat_mode_is_supported(self):
        self.assertIsNone(boundary.mode_refusal(self.mode(None, release="6.8.0-generic")))
        self.assertEqual(self.mode(SimpleNamespace(stdout=b"nat\n")), "nat")
        self.assertIsNone(boundary.mode_refusal("nat"))
        for reply, mirrored, expected in (
                (SimpleNamespace(stdout=b"nat\n"), True, "mirrored"),
                (SimpleNamespace(stdout=b"mirrored\n"), False, "mirrored"),
                (SimpleNamespace(stdout=b"none\n"), False, "none"),
                (SimpleNamespace(stdout=b"virtioproxy\n"), False, "virtioproxy"),
                (SimpleNamespace(stdout=b""), False, "unknown"),
                (SimpleNamespace(stdout=b"\xff"), False, "unknown"),
                (FileNotFoundError(), False, "unknown"),
                (subprocess.TimeoutExpired("wslinfo", 5), False, "unknown"),
                (subprocess.CalledProcessError(1, "wslinfo"), False, "unknown")):
            with self.subTest(expected=expected, reply=reply):
                found = self.mode(reply, mirrored=mirrored)
                self.assertEqual(found, expected)
                self.assertIn("wsl --shutdown", boundary.mode_refusal(found))
        self.assertIn("wsl --update", boundary.mode_refusal("unknown"))


class RunningBoundaryTest(unittest.TestCase):
    """What the service does when the kernel table is unavailable, wrong or lost."""

    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(service, "STATE", self.state))
        self.route = self.enterContext(patch.object(service, "MODEL_ROUTE"))
        self.route.exists.return_value = False
        self.guard = Mock(expected={"network": "a" * 64, "roles": {"cloud": "c", "local": "l"}, "image": "i"})
        self.guard.runtime.cloud_provider.return_value = ("fingerprint", "absent", None)
        self.model = service.RunningModel(self.guard)
        self.model.mode = None
        self.table = Mock(table="hcm_cloud_a", bridge="br-" + "a" * 12, expected="rules", fd=os.open("/dev/null", os.O_RDONLY))
        self.addCleanup(os.close, self.table.fd)
        self.establish = self.enterContext(patch.object(boundary, "establish", return_value=self.table))
        self.roles = {role: {"Id": role, "Config": {"Cmd": managed_runtime.GATEWAY_ARGS},
                             "HostConfig": {"Dns": list(managed_runtime.CLOUD_DNS)},
                             "State": {"Running": False}} for role in ("cloud", "local")}

    def reason(self, role="cloud"):
        return self.model.plan(role, self.roles)[0]["launchReason"]

    def test_cloud_waits_for_the_boundary_and_says_why(self):
        self.assertIn("not ready", self.reason())
        self.establish.side_effect = boundary.BoundaryRefused("No table.")
        self.model.protect()
        self.assertEqual(self.reason(), "No table.")
        with self.assertRaises(boundary.BoundaryRefused):
            self.model.require_boundary()
        self.assertIn("Local model connection", self.reason("local"))
        self.establish.side_effect = None
        self.model.check_boundary()
        self.assertIsNone(self.reason())
        self.model.mode = "mirrored"
        with patch.object(boundary, "network_mode", return_value="mirrored"):
            self.assertIn("mirrored", self.reason())
            with self.assertRaises(boundary.BoundaryRefused):
                self.model.require_boundary()

    def test_older_cloud_container_needs_its_reviewed_replacement(self):
        self.model.protect()
        self.roles["cloud"]["HostConfig"]["Dns"] = []
        self.assertEqual(self.reason(), service.OLD_CLOUD)
        self.assertIn(service.OLD_CLOUD, Path(service.__file__).with_name("manager.js").read_text())

    def test_losing_the_table_stops_a_running_cloud_only(self):
        for role, trips in (("cloud", 1), ("local", 0)):
            with self.subTest(role=role):
                self.guard.trip.reset_mock()
                self.table.check.side_effect = None
                self.model.boundary = self.table
                self.model.role, self.model.approval = role, ("id", 7, "now")
                self.table.check.side_effect = boundary.BoundaryRefused("changed")
                if trips:
                    with self.assertRaises(managed_runtime.RuntimeRefused):
                        self.model.check_boundary()
                    self.assertIsNone(self.model.approval)
                else:
                    self.model.check_boundary()
                self.assertEqual(self.guard.trip.call_count, trips)
                self.assertIsNone(self.model.boundary)
                self.assertEqual(list(self.model.stored), ["hcm_cloud_a"])

    def test_stopping_closes_approved_servers_first(self):
        self.model.protect()
        self.model.unprotect()
        self.assertEqual([call[0] for call in self.table.mock_calls], ["permit", "withdraw", "close"])
        self.table.permit.assert_called_once_with(())


class SetupContainerTest(unittest.TestCase):
    """A setup container is accounted for whichever process dies."""

    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(service, "STATE", self.state))
        self.verified = self.enterContext(patch.object(service, "verified_table"))
        self.runtime = managed_runtime.ManagedDocker(1000, "a" * 32)
        self.present, self.log, self.stuck = {}, [], False
        self.enterContext(patch.object(managed_runtime, "run_engine", side_effect=self.engine))
        self.enterContext(patch.object(managed_runtime, "inspect", side_effect=lambda kind, name: self.present[name]))

    def engine(self, *args, **kwargs):
        self.log.append(args[:2])
        if args[0] == "create":
            labels = dict(args[i + 1].split("=", 1) for i, item in enumerate(args) if item == "--label")
            self.present["c" * 64] = {"Id": "c" * 64, "Config": {"Labels": labels},
                                      "HostConfig": {"NetworkMode": args[args.index("--network") + 1]}}
            return b"c" * 64 + b"\n"
        if args[1] == "ls":
            wanted = args[-1].removeprefix("label=").split("=", 1)
            return "\n".join(name for name, item in self.present.items()
                             if item["Config"]["Labels"].get(wanted[0]) == wanted[1]).encode()
        if args[1] == "rm" and not self.stuck:
            del self.present[args[-1]]
        return b""

    def record(self):
        return managed_guard.private_record(self.state / service.CLOUD_SETUP)

    def test_recorded_before_start_and_removed_after_any_ending(self):
        for failure in (None, RuntimeError("timed out"), KeyboardInterrupt()):
            with self.subTest(failure=failure):
                try:
                    with service.setup_container(self.runtime, "f" * 64, "image") as identity:
                        self.assertEqual(self.record()["id"], identity)
                        if failure:
                            raise failure
                except (RuntimeError, KeyboardInterrupt) as error:
                    self.assertIs(error, failure)
                self.assertFalse(self.present)
                self.assertFalse((self.state / service.CLOUD_SETUP).exists())
        self.assertEqual(self.verified.call_count, 6)

    def test_lost_terminal_is_reconciled_by_exact_identity(self):
        lost = service.setup_container(self.runtime, "f" * 64, "image")
        lost.__enter__()
        saved = self.record()
        self.addCleanup(lambda: lost.gen.close())
        for change in ({"id": None}, {}):
            managed_guard.durable_record(self.state / service.CLOUD_SETUP, {**saved, **change})
            kept = dict(self.present)
            service.remove_setup(self.runtime)
            self.assertFalse(self.present)
            self.present.update(kept)
        self.present.clear()
        # A replacement with another identity, network or installation is never removed.
        for change in (lambda c: c.update(Id="d" * 64), lambda c: c["HostConfig"].update(NetworkMode="host"),
                       lambda c: c["Config"]["Labels"].update({managed_runtime.LABEL: "b" * 32})):
            managed_guard.durable_record(self.state / service.CLOUD_SETUP, saved)
            self.present["c" * 64] = {"Id": "c" * 64, "Config": {"Labels": {
                service.SETUP_LABEL: saved["label"], managed_runtime.LABEL: "a" * 32}}, "HostConfig": {"NetworkMode": "f" * 64}}
            change(self.present["c" * 64])
            with self.assertRaises(managed_runtime.RuntimeRefused):
                service.remove_setup(self.runtime)
            self.assertTrue(self.present and (self.state / service.CLOUD_SETUP).exists())
        self.present.clear()

    def test_failed_removal_keeps_the_record(self):
        self.stuck = True
        with self.assertRaises(managed_runtime.RuntimeRefused):
            with service.setup_container(self.runtime, "f" * 64, "image"):
                pass
        self.assertEqual(self.record()["id"], "c" * 64)
        managed_guard.durable_record(self.state / "boundary.json", {"roles": {"cloud": "1" * 64}})
        guard = managed_guard.Guard(self.runtime, self.state, [])
        with patch.object(managed_guard, "halt", return_value=True) as halt:
            guard.trip()
        halt.assert_called_once_with(["1" * 64, "c" * 64])

    def test_unproved_boundary_creates_nothing(self):
        self.verified.side_effect = boundary.BoundaryRefused("missing")
        with self.assertRaises(boundary.BoundaryRefused):
            with service.setup_container(self.runtime, "f" * 64, "image"):
                self.fail("started")
        self.assertNotIn("create", [item[0] for item in self.log])


if __name__ == "__main__":
    unittest.main()
