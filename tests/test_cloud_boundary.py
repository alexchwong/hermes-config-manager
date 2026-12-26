import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import product_fixture
from hcm import cloud_boundary as boundary, managed_guard, managed_inference, managed_runtime, managed_service as service, protected_engine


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


class ProductTest(unittest.TestCase):
    """The check that runs outside the service, against stand-ins on this computer."""

    def test_only_ollama_and_llama_cpp_are_recognised(self):
        seen, wanted = [], {"ollama": "ollama", "llama": "llama.cpp", "llama-key": "llama.cpp", "llama-loading": "llama.cpp", "silent": "silent"}
        kinds = list(product_fixture.KINDS)
        listeners = product_fixture.serve("127.0.0.1", [(kind, 0) for kind in kinds], seen)
        self.addCleanup(lambda: [listener.close() for listener in listeners])
        servers = {kind: listener.getsockname() for kind, listener in zip(kinds, listeners)}

        def direct(code, value, timeout):
            return json.loads(subprocess.run([sys.executable, "-I", "-c", code], input=json.dumps(value).encode(),
                                             capture_output=True, timeout=timeout + 2, check=True).stdout)
        with patch.object(boundary, "one_shot", side_effect=direct):
            found = boundary.recognise(set(servers.values()))
        self.assertEqual({kind: found[server] for kind, server in servers.items()}, {kind: wanted.get(kind, "other") for kind in kinds})
        self.assertEqual(len(seen), len(kinds))
        self.assertTrue(all(text.startswith("GET / HTTP/1.1") and "uthoriz" not in text for _, text in seen))

    def test_a_failed_or_foreign_reply_opens_nothing(self):
        server = ("192.168.1.9", 80)
        for reply in (OSError(), subprocess.TimeoutExpired("x", 1), [["192.168.1.8", 80, "ollama"]], [[*server, "trusted"]], [[1]], None):
            with patch.object(boundary, "one_shot", side_effect=[reply]):
                self.assertEqual(boundary.recognise({server}), {server: "silent"})

    def test_route_names_ubuntu_windows_and_direct(self):
        default = [{"gateway": "172.20.0.1", "dev": "eth0"}]
        for address, answer, mode, expected in (
                ("172.20.0.1", {"dev": "eth0"}, "nat", "windows"),
                ("192.168.1.5", {"dev": "eth0", "gateway": "172.20.0.1"}, "nat", "windows"),
                ("172.20.0.9", {"dev": "lo", "type": "local"}, "nat", "own"),
                ("172.20.0.7", {"dev": "eth0"}, "nat", "unknown"),
                ("10.8.0.5", {"dev": "tun0"}, "nat", "direct"),
                ("192.168.1.5", {"dev": "eth0", "gateway": "192.168.1.1"}, None, "direct")):
            with patch.object(boundary, "network_mode", return_value=mode), patch.object(boundary.os.path, "isdir", return_value=False), \
                    patch.object(boundary.subprocess, "run", side_effect=[SimpleNamespace(stdout=json.dumps(item)) for item in ([answer], default)]):
                self.assertEqual(boundary.route(address), expected, address)


class BoundaryCase(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(service, "STATE", self.state))
        self.route = self.enterContext(patch.object(service, "MODEL_ROUTE"))
        self.route.exists.return_value = False
        self.guard = Mock(expected={"network": "a" * 64, "roles": {"cloud": "c", "local": "l"}, "image": "i"})
        self.guard.runtime.cloud_provider.return_value = ("fingerprint", "absent", None)
        self.guard.runtime.cloud_servers = {"servers": [], "localNames": False, "unread": False}
        self.model = service.RunningModel(self.guard)
        self.model.mode = None
        self.table = Mock(table="hcm_cloud_a", bridge="br-" + "a" * 12, expected="rules", fd=os.open("/dev/null", os.O_RDONLY),
                          remote={})
        self.addCleanup(os.close, self.table.fd)
        self.establish = self.enterContext(patch.object(boundary, "establish", return_value=self.table))
        self.roles = {role: {"Id": role, "Config": {"Cmd": managed_runtime.GATEWAY_ARGS},
                             "HostConfig": {"Dns": list(managed_runtime.CLOUD_DNS)},
                             "State": {"Running": False}} for role in ("cloud", "local")}

    def reason(self, role="cloud"):
        return self.model.plan(role, self.roles)[0]["launchReason"]


class RunningBoundaryTest(BoundaryCase):
    """What the service does when the kernel table is unavailable, wrong or lost."""

    def test_cloud_waits_for_the_boundary_and_says_why(self):
        self.assertIn("not ready", self.reason())
        self.establish.side_effect = boundary.BoundaryRefused("No table.")
        self.model.protect()
        self.assertEqual(self.reason(), "No table.")
        with self.assertRaises(boundary.BoundaryRefused):
            self.model.require_boundary()
        self.assertIn("Approve a Local server", self.reason("local"))
        self.establish.side_effect = None
        self.model.check_boundary()
        self.assertIsNone(self.reason())
        self.model.mode = "mirrored"
        with patch.object(boundary, "network_mode", return_value="mirrored"):
            self.assertIn("mirrored", self.reason())
            with self.assertRaises(boundary.BoundaryRefused):
                self.model.require_boundary()

    def test_disconnected_wsl_keeps_only_local_ubuntu_launch_available(self):
        self.model.protect()
        self.model.mode = "unknown"
        auth = {"source": "windows-lmstudio", "role": "local"}
        route = self.state / "model-route.json"
        managed_guard.durable_record(route, {"version": 2, "servers": {"one": {"authority": auth}}})
        with (patch.object(service, "MODEL_ROUTE", route),
              patch.object(boundary, "network_mode", return_value="none"),
              patch.object(service, "checked_assignments", return_value={"one": {"authority": auth}})):
            for role in ("cloud", "local"):
                plan = self.model.plan(role, self.roles)[0]
                self.assertIsNone(plan["actionReference"])
                self.assertEqual(plan["launchReason"], boundary.mode_refusal("none"))
            auth["source"] = "lmstudio"
            managed_guard.durable_record(route, {"version": 2, "servers": {"one": {"authority": auth}}})
            self.assertTrue(self.model.plan("local", self.roles)[0]["actionReference"])
            self.assertIsNone(self.model.plan("cloud", self.roles)[0]["actionReference"])

    def test_older_cloud_container_needs_its_reviewed_replacement(self):
        self.model.protect()
        self.roles["cloud"]["HostConfig"]["Dns"] = []
        self.assertEqual(self.reason(), service.OLD_CLOUD)
        self.assertIn(service.OLD_CLOUD, Path(service.__file__).with_name("manager.js").read_text())

    def test_status_survives_a_disconnected_local_model(self):
        self.model.protect()
        self.model.mode = "nat"
        with patch.object(service, "MODEL_ROUTE", self.state / "model-route.json") as route:
            managed_guard.durable_record(route, {"role": "local", "enabled": False})
            self.assertIn("Approve a Local server", self.reason("local"))
            self.assertIsNone(self.reason("cloud"))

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


class PrivateServerTest(BoundaryCase):
    """A server opens only while it is configured, approved, recognised and clear of Local's ports."""
    SERVER, OTHER = ("192.168.1.50", 8080), ("10.0.0.5", 11434)

    def setUp(self):
        super().setUp()
        self.route = self.enterContext(patch.object(service, "MODEL_ROUTE", self.state / "model-route.json"))
        self.guard.lock = threading.RLock()
        self.guard.blocked = False
        self.settings = self.guard.runtime.cloud_servers = {"servers": [self.SERVER], "localNames": False, "unread": False}
        self.found = self.enterContext(patch.object(boundary, "recognise", side_effect=lambda used: {
            server: self.verdicts.get(server, "ollama") for server in used}))
        self.kernel = self.enterContext(patch.object(boundary, "route", return_value="windows"))
        self.verdicts = {}
        self.model.protect()
        self.model.role, self.model.approval, self.model.cloud_fingerprint = "cloud", ("id", 7, "now"), "fingerprint"
        self.review = self.enterContext(patch.object(self.model, "verify_cloud_provider"))

    def renewed(self):
        self.table.permit.reset_mock()
        self.model.renew_servers()
        return self.table.permit.call_args

    def reserve(self, **record):
        managed_guard.durable_record(self.route, {**managed_guard.private_record(self.route), **record})

    def test_setting_and_approval_are_both_needed(self):
        self.assertIsNone(self.renewed())
        self.found.assert_not_called()  # An unapproved address is never contacted.
        self.assertEqual(self.model.server_status(), {"approved": 0, "needApproval": 1, "localNames": False, "unread": False, "closed": {}})
        service.save_servers({self.SERVER, self.OTHER})
        self.assertEqual(self.renewed().args[0], {self.SERVER})
        # An agent edits the settings while Cloud runs: another address, then another port.
        for server in (("192.168.1.1", 80), (self.SERVER[0], 8081)):
            self.settings["servers"] = [server]
            self.assertIsNone(self.renewed())
        self.settings["servers"] = [self.OTHER, *((f"10.1.0.{n}", 8000) for n in range(1, 31))]
        self.assertEqual(self.renewed().args[0], {self.OTHER})
        self.assertEqual(self.model.server_status()["needApproval"], 30)

    def test_a_wrong_answer_closes_and_a_missing_one_runs_out(self):
        service.save_servers({self.SERVER})
        for verdict, opened, kept in (("llama.cpp", {self.SERVER}, set()), ("silent", set(), {self.SERVER}), ("other", set(), set())):
            self.verdicts[self.SERVER] = verdict
            call = self.renewed()
            self.assertEqual((call.args[0], call.kwargs["keep"]), (opened, kept), verdict)
            self.assertEqual(self.model.server_status()["closed"], {} if opened else {verdict: 1})
        self.assertIsNotNone(self.model.approval)  # An unavailable server never stops Cloud.

    def test_a_port_reserved_for_local_stays_closed_only_through_windows(self):
        service.save_servers({self.SERVER})
        for record in ({"withdrawnWindows": [8080]},
                       {"withdrawnWindows": [], "withdrawnUbuntu": [[8080, managed_inference.BOOT_ID, os.getpid(), managed_inference.process_start(os.getpid())]]},
                       {"withdrawnUbuntu": [], "enabled": True, "source": "windows-lmstudio", "evidence": {"nativePort": 8080}},
                       {"source": "lmstudio", "evidence": {"port": 8080}}):
            self.reserve(**record)
            self.found.reset_mock()
            call = self.renewed()
            self.assertEqual((call.args[0], call.kwargs["keep"]), (set(), set()), record)
            self.found.assert_called_once_with(set())  # The reserved port is not contacted either.
            self.assertEqual(self.model.server_status()["closed"], {"clash": 1})
        self.kernel.return_value = "direct"
        self.assertEqual(self.renewed().args[0], {self.SERVER})
        # A restarted Ubuntu server no longer holds its port.
        self.kernel.return_value = "windows"
        self.reserve(enabled=False, withdrawnUbuntu=[[8080, "earlier boot", os.getpid(), "1"], [8080, managed_inference.BOOT_ID, os.getpid(), "1"]])
        self.assertEqual(self.renewed().args[0], {self.SERVER})

    def test_ports_cloud_used_through_windows_are_remembered(self):
        service.save_servers({self.SERVER, self.OTHER})
        self.settings["servers"] = [self.SERVER, self.OTHER]
        self.verdicts[self.OTHER] = "other"
        self.table.permit.side_effect = lambda *_args, **_kwargs: self.assertEqual(
            managed_guard.private_record(self.route)["cloudPorts"], [8080])  # Recorded before it opens.
        self.assertIsNotNone(self.renewed())
        service.save_servers(set())
        service.disable_route()
        self.assertEqual(managed_guard.private_record(self.route), {"role": "local", "enabled": False, "cloudPorts": [8080]})
        self.reserve(enabled=True, source="windows-lmstudio", evidence={"nativePort": 1234})
        service.disable_route()
        self.assertEqual(managed_guard.private_record(self.route),
                         {"role": "local", "enabled": False, "cloudPorts": [8080], "withdrawnWindows": [1234]})

    def test_assigning_a_server_to_local_withdraws_cloud_from_its_port(self):
        self.kernel.side_effect = lambda address: "direct" if address == "10.0.0.5" else "windows"
        record = {"role": "local", "enabled": True, "source": "windows-lmstudio", "evidence": {"nativePort": 8080}, "cloudPorts": [8080],
                  "cloudServers": [["192.168.1.50", 8080], ["192.168.1.50", 8081], ["10.0.0.5", 8080]]}
        service.yield_to_local(record)
        self.assertEqual(record["cloudServers"], [["192.168.1.50", 8081], ["10.0.0.5", 8080]])
        self.assertEqual(record["cloudPorts"], [8080])

    def test_changed_settings_wait_for_review(self):
        service.save_servers({self.SERVER})
        self.review.side_effect = lambda: setattr(self.model, "cloud_fingerprint", "changed")
        self.assertIsNone(self.renewed())
        self.review.side_effect = PermissionError("blocked")
        self.assertIsNone(self.renewed())
        self.assertIsNone(self.model.approval)

    def test_own_address_stops_cloud_even_without_approval(self):
        self.assertIsNone(self.reason())
        self.kernel.return_value = "own"
        self.assertEqual(self.reason(), service.OWN_SERVER)
        service.save_servers({self.SERVER})
        self.assertEqual(self.renewed().args, ((),))
        self.assertIsNone(self.model.approval)
        self.assertEqual(self.model.failures["cloud"], service.OWN_SERVER)

    def test_status_never_contains_an_address(self):
        service.save_servers({self.SERVER})
        self.renewed()
        self.assertNotIn("192.168", str(self.model.server_status()) + str(self.reason()))

    def test_owner_answers_before_any_address_is_contacted(self):
        runtime = self.guard.runtime
        runtime.cloud_provider.return_value = ("f", "configured", None)
        self.settings["servers"] = [self.SERVER, self.OTHER, ("172.20.0.1", 9)]
        self.kernel.side_effect = lambda address: "own" if address == "172.20.0.1" else "windows"
        self.verdicts[self.OTHER] = "other"

        def answer(text):
            self.found.assert_not_called()
            return text
        with patch("builtins.input", side_effect=["yes", ""]), patch("builtins.print"):
            self.assertEqual(service.review_servers(runtime, "cloud-approve-servers"), protected_engine.PROVIDER_CANCELLED)
        self.assertFalse(self.route.exists())
        self.found.assert_not_called()
        with patch("builtins.input", side_effect=lambda _: answer("approve")) as asked, patch("builtins.print") as shown:
            self.assertEqual(service.review_servers(runtime, "cloud-approve-servers"), 0)
        self.assertEqual(asked.call_count, 2)
        text = str(shown.mock_calls)
        self.assertIn("192.168.1.50:8080 is approved. It answered as Ollama.", text)
        self.assertIn("10.0.0.5:11434 is approved. It did not answer as Ollama or llama.cpp", text)
        self.assertEqual(service.approved_servers(), {self.SERVER, self.OTHER})
        with patch("builtins.input", side_effect=["", "withdraw"]) as asked, patch("builtins.print"):
            self.assertEqual(service.review_servers(runtime, "cloud-withdraw-servers"), 0)
        self.assertEqual(len(service.approved_servers()), 1)
        service.save_servers(set())
        self.assertEqual(managed_guard.private_record(self.route), {"role": "local", "enabled": False})

    def test_record_rejects_public_and_loopback_addresses(self):
        for server in (("8.8.8.8", 80), ("127.0.0.1", 80), ("192.168.1.5", "80")):
            managed_guard.durable_record(self.route, {"role": "local", "enabled": False, "cloudServers": [server]})
            with self.assertRaises(ValueError):
                service.approved_servers()

    def test_reviewed_list_is_checked_again_outside_the_container(self):
        good = '{"servers": [["192.168.1.50", 8080]], "localNames": true}'
        self.assertEqual(managed_runtime.private_servers(good), {"servers": [self.SERVER], "localNames": True, "unread": False})
        self.assertEqual(managed_runtime.private_servers("null"), {"servers": [], "localNames": False, "unread": False})
        self.assertTrue(managed_runtime.private_servers("false")["unread"])  # Hermes did not answer. Say so.
        for bad in ('{"servers": [["8.8.8.8", 80]], "localNames": false}', '{"servers": [["nas", 80]], "localNames": false}',
                    '{"servers": [["192.168.1.50", "80"]], "localNames": false}', '{"servers": []}', "[1]", "text"):
            with self.assertRaises(managed_runtime.RuntimeRefused):
                managed_runtime.private_servers(bad)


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
