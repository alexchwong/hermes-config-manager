"""How the service, terminal and app use the Windows helper connection. The wire itself is in windows_model_route.py."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import time
import unittest
from unittest.mock import Mock, patch

from hcm import cloud_boundary, managed_guard, managed_inference, managed_runtime, managed_service as service, server
from hcm.vendor_model import HelperClient, HelperClosed, HelperControl, ModelRefused, helper_server

CODE = "a" * 64 + "." + "b" * 43
SERVER = {"principal": "pc/S-1-5-21-1001", "source": "windows-lmstudio", "path": r"C:\Apps\LM Studio.exe", "sha256": "c" * 64, "port": 1234, "pid": 9, "started": "638"}


class ExposureEvidenceTest(unittest.TestCase):
    def test_process_report_must_stay_complete_on_the_second_read(self):
        from installed_model_route import confirmed_windows_keys
        full = ["first", "second"]
        read = Mock(side_effect=[full, [], full, ["first", "changed"], full, full])
        with patch("installed_boundary.time.sleep"):
            self.assertEqual(confirmed_windows_keys(read, 2, "windows-llama-cpp"), full)
        self.assertEqual(read.call_count, 6)

    """The order of evidence about a Windows server reserved for Local."""

    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(service, "STATE", self.state))
        self.route = self.enterContext(patch.object(service, "MODEL_ROUTE", self.state / "model-route.json"))
        self.model = service.RunningModel(Mock(expected={"network": "a" * 64}))
        self.model.mode = "nat"
        self.helper = self.model.helper = Mock()
        self.probe = self.enterContext(patch.object(self.model, "probe_exposure"))
        self.reserve({"role": "local", "enabled": True, "source": "windows-lmstudio", "evidence": {"nativePort": 1235}})

    def reserve(self, record):
        managed_guard.durable_record(self.route, record)

    def test_installed_windows_review_uses_the_same_server_identity_as_the_service(self):
        import pwd
        import installed_model_route as driver
        owner = pwd.getpwuid(os.getuid())
        self.helper.state.return_value = "connected"
        self.helper.report.return_value = {"servers": [{**SERVER, "listeners": ["127.0.0.1"]}]}
        with (patch.object(cloud_boundary, "network_mode", return_value="nat"),
              patch.object(service, "HelperClient", return_value=self.helper),
              patch.object(driver, "MODEL_ROUTE", self.route),
              patch.object(driver, "role_status", return_value={"running": False}),
              patch.object(driver, "installed_assign", side_effect=[None, StopIteration]) as apply):
            candidates = service.windows_candidates(owner.pw_uid, self.helper)
            self.reserve({"version": 2, "servers": candidates})
            with self.assertRaises(StopIteration):
                driver.installed_windows_review(owner, SERVER["port"], "local")
            self.assertEqual(apply.call_args_list[0].args[1], dict.fromkeys(candidates, "neither"))
            self.assertEqual(apply.call_args.args[1], dict.fromkeys(candidates, "local"))
            self.assertEqual(service.assignment_steps(apply.call_args.args[1], candidates, {}, {}), {})

    def test_paired_report_decides_without_a_probe(self):
        self.helper.state.return_value = "connected"
        for rows, exposed in (([], False), (["127.0.0.1"], False), (["::1", "127.0.0.1"], False),
                              (["0.0.0.0"], True), (["127.0.0.1", "192.168.1.9"], True), (["::"], True)):
            self.helper.report.return_value = {"servers": [], "bindings": {"1235": rows}}
            with self.subTest(rows=rows):
                if exposed:
                    with self.assertRaisesRegex(PermissionError, "127.0.0.1 only"):
                        self.model.verify_exposure()
                else:
                    self.model.verify_exposure()
        self.assertIsNone(self.model.exposure_notice)
        self.probe.assert_not_called()

    def test_failed_paired_inspection_is_never_a_closed_helper(self):
        self.helper.state.return_value = "connected"
        for error in (HelperClosed("late"), ModelRefused("odd"), ConnectionError(), ValueError()):
            self.helper.report.side_effect = error
            with self.assertRaises((RuntimeError, OSError, ValueError)):
                self.model.verify_exposure()
        self.probe.assert_not_called()

    def test_interrupted_report_stops_cloud_even_if_the_helper_has_since_closed(self):
        self.model.role, self.model.approval = "cloud", ("id", 1, "now")
        self.model.guard.lock = managed_guard.threading.RLock()
        self.helper.state.return_value = "connected"

        def interrupted(*args):
            self.helper.state.return_value = "waiting"
            raise ConnectionError()

        self.helper.report.side_effect = interrupted
        self.model.recheck_exposure()
        self.assertIsNone(self.model.approval)
        self.assertEqual(self.model.failures["cloud"], service.UNTESTED)
        self.probe.assert_not_called()

    def test_closed_or_unpaired_helper_is_probed_with_a_notice(self):
        for state in ("closed", "waiting"):
            self.helper.state.return_value = state
            self.model.verify_exposure()
            self.assertIn("another Windows address is not tested", self.model.exposure_notice)
        self.probe.assert_called_with([1235], None)
        self.helper.state.side_effect = ["connected", "waiting"]
        self.helper.report.side_effect = HelperClosed("closed just now")
        self.model.verify_exposure("container")
        self.probe.assert_called_with([1235], "container")

    def test_only_servers_reserved_for_local_are_checked(self):
        for record, ports in (({"role": "local", "enabled": False}, []),
                              ({"role": "local", "enabled": True, "source": "lmstudio", "evidence": {}}, []),
                              ({"role": "local", "enabled": False, "withdrawnWindows": [1240]}, [1240])):
            self.reserve(record)
            self.assertEqual(self.model.windows_targets(), ports)
        self.model.mode = None
        self.helper.state.return_value = "closed"
        self.model.verify_exposure()
        self.probe.assert_not_called()

    def test_failure_while_running_stops_cloud(self):
        self.model.role, self.model.approval = "cloud", ("id", 1, "now")
        self.model.guard.lock = managed_guard.threading.RLock()
        self.helper.state.return_value = "closed"
        for error, text in ((PermissionError(service.EXPOSED), service.EXPOSED), (managed_runtime.RuntimeRefused("x"), service.UNTESTED)):
            self.model.role, self.model.approval = "cloud", ("id", 1, "now")
            self.probe.side_effect = error
            self.model.recheck_exposure()
            self.assertIsNone(self.model.approval)
            self.assertEqual(self.model.failures["cloud"], text)

    def test_older_windows_approval_needs_the_new_helper(self):
        with self.assertRaisesRegex(PermissionError, "server assignments"):
            self.model.check_local_routes({"role": "local", "enabled": True, "source": "windows-lmstudio",
                                           "secret": "s", "pairing": CODE, "evidence": {"port": 12431, "model": "m"}})
        self.helper.report.assert_not_called()

    def test_code_survives_only_a_restart_and_goes_on_withdrawal(self):
        self.helper.code = tuple(CODE.split("."))
        self.model.remember_helper()
        path = self.state / service.HELPER_CODE
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        following = service.RunningModel(self.model.guard)
        following.mode, following.helper = "nat", Mock()
        following.resume_helper()
        following.helper.hold.assert_called_once_with(CODE)
        following.mode = "mirrored"
        following.helper.hold.reset_mock()
        with patch.object(cloud_boundary, "network_mode", return_value="mirrored"):
            following.resume_helper()
        following.helper.hold.assert_not_called()
        self.model.forget_helper()
        self.assertFalse(path.exists())


class HelperControlTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "helper.sock"
        self.helper = Mock()
        self.helper.state.return_value = "connected"
        self.saved, self.forgotten = Mock(), Mock()
        control = HelperControl(self.path, self.helper, self.saved, self.forgotten)
        self.addCleanup(control.close)
        self.client = HelperClient(self.path)

    def test_terminal_operations_and_plain_refusals(self):
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.client.pair(CODE), "connected")
        self.saved.assert_called_once()
        self.helper.report.return_value = {"servers": [], "bindings": {}}
        self.assertEqual(self.client.report(), {"servers": [], "bindings": {}})
        self.helper.link.return_value = True
        self.assertTrue(self.client.link(SERVER, "a" * 64, time.monotonic() + 5))
        self.assertFalse(self.client.link(SERVER, "a" * 64, time.monotonic() - 1))
        self.helper.link.assert_called_once()
        self.client.unpair()
        self.forgotten.assert_called_once()
        self.helper.report.side_effect = HelperClosed("Window closed.")
        with self.assertRaisesRegex(HelperClosed, "Window closed"):
            self.client.report()
        self.helper.report.side_effect = OSError("private detail")
        with self.assertRaises(ModelRefused) as refused:
            self.client.report()
        self.assertNotIn("private detail", str(refused.exception))

    def test_stalled_upload_is_reported_and_never_retried(self):
        from hcm.vendor_model import WindowsHelper, UploadStalled, HelperRequest
        helper = WindowsHelper()
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        helper.idle.append(ours)
        helper.code = "synthetic"

        @contextmanager
        def open_server(length):
            with helper.session() as sock:
                yield sock, SERVER
        request = HelperRequest(1234, open_server, lambda _: None)
        request.send(b"fixture")
        with patch("hcm.vendor_model.send_all", side_effect=UploadStalled("test")) as send:
            with self.assertRaises(UploadStalled):
                request.getresponse()
            request.finish()
        send.assert_called_once()
        self.assertEqual(helper.problem, "upload")
        self.assertFalse(helper.active)

    def test_request_and_reply_pass_through_once(self):
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)

        @contextmanager
        def serve(name, length):
            self.assertEqual((name, length), ("windows-lmstudio/1234", 5))
            yield theirs, SERVER
            theirs.close()
        self.helper.serve = serve
        with self.client.serve("windows-lmstudio/1234", 5) as (sock, identity):
            self.assertEqual(identity, SERVER)
            sock.sendall(b"hello")
            self.assertEqual(ours.recv(16), b"hello")
            ours.sendall(b"reply")
            ours.shutdown(socket.SHUT_WR)
            self.assertEqual(sock.recv(16), b"reply")
            self.assertEqual(sock.recv(16), b"")

    def test_another_user_is_ignored(self):
        with patch("hcm.vendor_model.os.geteuid", return_value=os.geteuid() + 1), self.assertRaises((OSError, ValueError)):
            self.client.state()
        self.helper.state.assert_not_called()

    def test_descriptions_are_checked(self):
        helper_server(SERVER)
        for change in ({"source": "other"}, {"port": "1234"}, {"sha256": "C" * 64}, {"pid": 0}, {"path": "a\nb"}, {"extra": 1}):
            with self.subTest(change=change), self.assertRaises(ModelRefused):
                helper_server({**SERVER, **change})


class OpenHelperTest(unittest.TestCase):
    SCRIPT = "\\\\wsl.localhost\\Ubuntu\\home\\o'neil\\hcm\\hermes-config-manager-windows.ps1"

    def run_as(self, *, interop="enabled\n", policy=0, drives=True):
        def run(argv, **options):
            if argv[0] == "/usr/bin/wslpath":
                if argv[1] == "-u" and not drives:
                    raise subprocess.CalledProcessError(1, argv)
                return SimpleNamespace(stdout=(self.SCRIPT if argv[1] == "-w" else "/bin/true") + "\n")
            self.started.append(argv)
            return SimpleNamespace(returncode=policy)
        self.started = []
        self.enterContext(patch.object(server.subprocess, "run", side_effect=run))
        self.enterContext(patch.object(Path, "read_text", return_value=interop))

    def test_one_fixed_command_opens_a_window(self):
        self.run_as()
        self.assertTrue(server.windows_helper()["opens"])
        self.assertEqual(self.started, [])
        self.assertEqual(server.windows_helper(start=True), {"status": "opened"})
        (program, *options, command), = self.started
        self.assertEqual((program, options), ("/bin/true", ["-NoProfile", "-NonInteractive", "-Command"]))
        self.assertTrue(command.startswith("Start-Process -FilePath 'C:\\Windows\\System32\\"))
        self.assertIn("o''neil", command)
        self.assertIn('-ExecutionPolicy Bypass -File "\\\\wsl.localhost', command)

    def test_command_is_shown_when_windows_programs_cannot_start(self):
        for options in ({"interop": "disabled\n"}, {"drives": False}):
            with self.subTest(options=options):
                self.run_as(**options)
                found = server.windows_helper()
                self.assertFalse(found["opens"])
                self.assertIn("-ManagedModel", found["command"])
                with self.assertRaisesRegex(ValueError, "Copy the shown command"):
                    server.windows_helper(start=True)
        self.run_as(policy=1)
        with self.assertRaisesRegex(ValueError, "policy"):
            server.windows_helper(start=True)


if __name__ == "__main__":
    unittest.main()


class StartupWireTest(unittest.TestCase):
    def test_one_confirmed_server_no_program_arguments_and_matching_result(self):
        from hcm.vendor_model import WindowsHelper
        helper = WindowsHelper()
        helper.code = ("a"*64, "b"*43)
        server = dict(SERVER, source="windows-ollama", id="windows-ollama/11434", port=11434,
                      path=r"C:\Programs\ollama.exe", listeners=["127.0.0.1"])
        key, transaction = "hcm-" + "f"*16, "1"*32
        reply = dict(reference="d"*64, enabled=False, mode="serve", transaction=None)

        def ask(**kwargs):
            ours, theirs = socket.socketpair()
            from concurrent.futures import ThreadPoolExecutor
            with theirs, ThreadPoolExecutor(max_workers=1) as pool:
                helper.idle.append(ours)
                task = pool.submit(helper.startup, server, key, **kwargs)
                theirs.settimeout(3)
                request = json.loads(theirs.recv(4096))
                theirs.sendall(json.dumps(reply).encode() + b"\n")
                result = task.result()
                self.assertEqual(request["key"], key)
                self.assertNotIn("path", request)
                self.assertNotIn("arguments", request)
                self.assertEqual(result, reply)
                return request
        self.assertEqual(ask()["operation"], "startup-review")
        fields = dict(review=reply["reference"], enable=True, transaction=transaction, deadline=time.monotonic()+60)
        reply.update(transaction=transaction, enabled=True, reference="e"*64)
        self.assertEqual(ask(**fields)["operation"], "startup-change")
        for change in (dict(enabled=False), dict(transaction="2"*32), dict(mode="single"), dict(extra="bad")):
            with patch.dict(reply, change), self.assertRaises(ModelRefused):
                ask(**fields)
        with self.assertRaises(ModelRefused):
            helper.startup(server, key, **dict(fields, deadline=0))
        with self.assertRaises(ModelRefused):
            helper.startup(dict(server, listeners=["0.0.0.0"]), key)
        with self.assertRaises(ModelRefused):
            helper.startup(dict(server, source="windows-lmstudio"), key)
        server.update(owned=True, mode="serve")
        with self.assertRaises(ModelRefused):
            helper.startup(server, key, **fields)
        reply.update(enabled=False)
        request = ask(**dict(fields, enable=False))
        self.assertEqual(set(request), {"operation", "owned", "key", "reference", "transaction", "enable", "seconds"})
        self.assertTrue(request["owned"])

    def test_offline_list_and_inspection_use_only_receipt_metadata(self):
        from hcm.vendor_model import WindowsHelper
        helper = WindowsHelper()
        key = "hcm-" + "c"*16
        row = dict(key=key, mode="single", port=8080)
        with patch.object(helper, "session"), patch("hcm.vendor_model.send_all") as send, \
                patch("hcm.vendor_model.read_line") as read:
            read.return_value = json.dumps(dict(owned=[row]))
            self.assertEqual(helper.owned_startups(), {key: row})
            self.assertEqual(json.loads(send.call_args.args[1]), dict(operation="startup-list"))
            for rows in ([row, row], [dict(row, path="bad")], [dict(row, port=True)], [dict(row, mode="shell")]):
                read.return_value = json.dumps(dict(owned=rows))
                with self.assertRaises(ModelRefused):
                    helper.owned_startups()
        paired = Mock()
        paired.state.return_value = "connected"
        paired.owned_startups.return_value = {key: row}
        paired.startup.return_value = dict(enabled=True, mode="single", reference="e"*64)
        with patch.object(cloud_boundary, "network_mode", return_value="nat"):
            self.assertEqual(service.windows_startup(None, "", paired)[1], dict(owned=[row]))
            target, status = service.windows_startup(None, key, paired)
            self.assertEqual(target, dict(row, owned=True, source="windows-llama-cpp"))
            self.assertTrue(status["enabled"])
            paired.report.assert_not_called()
