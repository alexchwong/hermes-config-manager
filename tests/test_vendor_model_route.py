"""Live sockets and processes with a deterministic LM Studio protocol fixture."""
from contextlib import ExitStack, closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hcm.managed_files import UnixConnection
from hcm.managed_inference import Channel, LinuxVendorModel
from hcm.model_channel import ModelRefused
from hcm.vendor_model import ModelTokenRefused, valid_vendor_token

from vendor_api_fixture import MODEL, TOKEN, VENDOR


class VendorRouteTest(unittest.TestCase):
    def test_vendor_token_accepts_opaque_punctuation_and_refuses_header_breaks(self):
        self.assertTrue(valid_vendor_token(TOKEN))
        for token in (None, "short", TOKEN + "\r\nBad", TOKEN + "\u200b", "two words " + TOKEN, TOKEN + "\x7f"):
            with self.subTest(token=token):
                self.assertFalse(valid_vendor_token(token))

    @contextmanager
    def vendor(self, source, host="127.0.0.1"):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / (".lmstudio/bin/llmster" if source == "llmster" else "lm-studio")
            binary.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(sys.executable, binary)
            binary.chmod(0o700)
            settings, received = root / "loaded", root / "received"
            settings.write_text("2048")
            with patch("pwd.getpwuid", return_value=SimpleNamespace(pw_dir=directory)), subprocess.Popen(
                    [binary, "-c", VENDOR, host, settings, received], stdout=subprocess.PIPE, text=True,
                    env={**os.environ, "PYTHONHOME": sys.base_prefix}) as server:
                try:
                    port, _ = map(int, server.stdout.readline().split())
                    yield SimpleNamespace(home=root, server=server, binary=binary, settings=settings, received=received,
                                          authority=(source, os.getuid(), server.pid, binary, port, MODEL, TOKEN))
                finally:
                    server.terminate()

    def desktop_digest(self, fixture):
        with fixture.binary.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    def test_linux_vendors_attest_and_send_only_the_selected_private_model_request(self):
        for source, anonymous in (("lmstudio", False), ("llmster", False), ("llmster", True)):
            with self.subTest(source=source), self.vendor(source) as fixture, ExitStack() as stack:
                digest = self.desktop_digest(fixture) if source == "lmstudio" else None
                if source == "llmster":
                    Path(str(fixture.received) + "-telemetry").touch()
                flag = Path(str(fixture.received) + "-anonymous")
                with closing(LinuxVendorModel(*fixture.authority, desktop_digest=digest)) as initial:
                    original = initial.approval()
                secret = None if anonymous else TOKEN
                if anonymous:
                    flag.touch()
                    with self.assertRaises(ModelRefused):
                        LinuxVendorModel.resume(os.getuid(), original, TOKEN)
                route = LinuxVendorModel(*fixture.authority[:-1], secret, desktop_digest=digest,
                                         expected_start=original["start"], local_only=anonymous)
                saved = route.approval()
                if source == "llmster":
                    key, instance = json.loads(saved["instance"])
                    self.assertNotIn("elapsed", instance)
                    saved["instance"] = json.dumps([key, {**instance, "elapsed": 123}])
                with closing(LinuxVendorModel.resume(os.getuid(), saved, secret, source=source)) as resumed:
                    self.assertEqual(resumed.approval(), route.approval())
                stack.callback(route.close)
                namespace = Path("/proc/self/ns/pid").stat().st_ino
                path = fixture.home / "model.sock"
                channel = stack.enter_context(Channel(path, route, MODEL, secret, namespace, uid=os.getuid()))
                worker = threading.Thread(target=channel.serve_forever)
                worker.start()
                stack.callback(worker.join)
                stack.callback(channel.shutdown)

                def ask(model):
                    with ExitStack() as request:
                        client = UnixConnection(path, os.getuid())
                        request.callback(client.close)
                        client.request("POST", "/v1/chat/completions",
                                       json.dumps({"model": model, "messages": [{"role": "user", "content": "private marker"}]}),
                                       {"Content-Type": "application/json"})
                        with client.getresponse() as result:
                            return result.status, json.loads(result.read())

                with closing(UnixConnection(path, os.getuid())) as client:
                    client.request("GET", "/v1/models")
                    with client.getresponse() as listing:
                        self.assertEqual(listing.status, 200)
                        self.assertEqual(json.load(listing)["data"], [{"id": MODEL, "object": "model"}])
                self.assertEqual(ask("unapproved")[0], 400)
                self.assertFalse(fixture.received.exists())
                self.assertEqual(channel.generations, 0)
                status, reply = ask(MODEL)
                self.assertEqual(status, 200)
                self.assertEqual(reply["choices"][0]["message"]["content"], "PINE")
                if anonymous:
                    flag.unlink()
                    self.assertEqual(ask(MODEL)[0], 422)
                    with self.assertRaises(ModelRefused):
                        LinuxVendorModel.resume(os.getuid(), route.approval(), None)
                    flag.touch()
                fixture.settings.write_text("4096")
                self.assertEqual(ask(MODEL)[0], 422)
                self.assertEqual(fixture.received.read_text(), "private marker\n")
                self.assertEqual(channel.generations, 1)

    def test_hidden_home_and_verified_successor(self):
        from hcm import managed_inference as inference
        from hcm.vendor_model import ApprovalChanged

        # The ordinary vendor tests use ephemeral ports. Only restart reuse
        # requires the exact production port. Never disturb an existing listener.
        import socket
        with socket.socket() as check:
            check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                check.bind(("127.0.0.1", 1234))
            except OSError:
                self.skipTest("Port 1234 occupied")
        script = VENDOR.replace("sys.argv[1], 0", "sys.argv[1], 1234")
        with patch(__name__ + ".VENDOR", script), self.vendor("llmster") as fixture:
            pid = fixture.authority[2]
            Path(str(fixture.received) + "-anonymous").touch()
            start = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
            with closing(LinuxVendorModel(*fixture.authority[:-1], None, expected_start=start, local_only=True)) as target:
                original = target.approval()
            def resume(evidence, digest=None):
                return LinuxVendorModel.resume(os.getuid(), evidence, None, source="llmster", digest=digest)
            with patch.object(inference, "review_linux_vendor", side_effect=FileNotFoundError):
                fixture.binary.parent.chmod(0)
                try:
                    if os.getuid():
                        with self.assertRaises(PermissionError):
                            fixture.binary.stat()
                    with closing(resume(original)) as route:
                        digest = route.digest
                finally:
                    fixture.binary.parent.chmod(0o700)
                prior = {**original, "boot": "00000000-0000-0000-0000-000000000000", "pid": 2, "start": "1"}
                with self.assertRaises(ApprovalChanged):
                    resume(prior)
                with closing(resume(prior, digest)) as current:
                    self.assertEqual(current.approval(), original)
                with patch.object(LinuxVendorModel, "probe") as probe:
                    with self.assertRaises(ApprovalChanged):
                        resume(prior, "0"*64)
                    with self.assertRaises(ApprovalChanged):
                        resume(prior, "invalid")
                    with self.assertRaises(ApprovalChanged):
                        resume({**prior, "start": None}, digest)
                    probe.assert_not_called()
                fixture.settings.write_text("4096")
                with self.assertRaises(ApprovalChanged):
                    resume(prior, digest)
                fixture.settings.write_text("2048")
                def successor():
                    child = subprocess.Popen(fixture.server.args, stdout=subprocess.PIPE, text=True,
                                             env={**os.environ, "PYTHONHOME": sys.base_prefix})
                    self.assertTrue(child.stdout.readline())
                    return child
                fixture.server.terminate()
                os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
                self.assertIsNone(inference.process_start(pid))
                with self.assertRaises(ApprovalChanged):
                    resume(original)
                with successor() as child:
                    try:
                        with closing(resume(original, digest)) as route:
                            self.assertEqual(route.approval()["pid"], child.pid)
                        with self.assertRaises(ApprovalChanged):
                            resume(original)
                    finally:
                        child.terminate()
                fixture.server.wait(timeout=5)
                with fixture.binary.open("ab") as file:
                    file.write(b"changed in place")
                with successor() as child:
                    try:
                        with self.assertRaises(ApprovalChanged), patch.object(LinuxVendorModel, "probe") as probe:
                            resume(original, digest)
                        probe.assert_not_called()
                        self.assertFalse(fixture.received.exists())
                    finally:
                        child.terminate()

    def test_local_only_requires_explicit_review_and_linux_llmster(self):
        for source in ("lmstudio", "llmster"):
            with self.vendor(source) as fixture:
                with self.assertRaises(ModelRefused):
                    LinuxVendorModel(*fixture.authority[:-1], None)
                with self.assertRaises(ModelRefused):
                    LinuxVendorModel(*fixture.authority[:-1], None, local_only=True)
                with self.assertRaises(ModelRefused):
                    LinuxVendorModel(*fixture.authority, local_only=True, expected_start="1")

    def test_stale_process_rejected_before_authenticated_probe(self):
        with self.vendor("llmster") as fixture, closing(LinuxVendorModel(*fixture.authority)) as route:
            evidence = route.approval()
            with patch.object(LinuxVendorModel, "probe") as probe:
                with self.assertRaisesRegex(ValueError, "process changed"):
                    LinuxVendorModel(*fixture.authority, expected_start="stale")
                probe.assert_not_called()
            with closing(LinuxVendorModel.resume(os.getuid(), evidence, TOKEN)):
                pass
            with patch.object(LinuxVendorModel, "probe") as probe:
                for change in ({"boot": "prior"}, {"start": "different"}):
                    with self.assertRaises(ModelRefused):
                        LinuxVendorModel.resume(os.getuid(), {**evidence, **change}, TOKEN)
                probe.assert_not_called()

    def test_authenticated_exit_and_recycled_pid_require_reconnect_before_probe(self):
        from hcm.vendor_model import ApprovalChanged
        for source in ("llmster", "lmstudio"):
            with self.subTest(source=source), self.vendor(source) as fixture:
                digest = self.desktop_digest(fixture) if source == "lmstudio" else None
                with closing(LinuxVendorModel(*fixture.authority, desktop_digest=digest)) as route:
                    evidence = route.approval()
                with patch.object(LinuxVendorModel, "probe") as probe:
                    with self.assertRaises(ApprovalChanged):
                        LinuxVendorModel.resume(os.getuid(), {**evidence, "start": "0"}, TOKEN, source=source)
                    fixture.server.terminate()
                    fixture.server.wait(timeout=5)
                    with self.assertRaises(ApprovalChanged):
                        LinuxVendorModel.resume(os.getuid(), evidence, TOKEN, source=source)
                    probe.assert_not_called()

    def test_wrong_token_and_desktop_binary_receive_no_private_content(self):
        with self.vendor("lmstudio") as fixture:
            with self.assertRaisesRegex(ModelRefused, "binary changed"):
                LinuxVendorModel(*fixture.authority, desktop_digest="0" * 64)
            wrong = (*fixture.authority[:-1], "other-synthetic-token-01")
            with self.assertRaisesRegex(ModelTokenRefused, "rejected the token"):
                LinuxVendorModel(*wrong, desktop_digest=self.desktop_digest(fixture))
            self.assertFalse(fixture.received.exists())

    def test_only_missing_ipv6_table_is_optional(self):
        original = Path.open
        with self.vendor("llmster") as fixture:
            for family, failure in (("tcp6", FileNotFoundError), ("tcp", FileNotFoundError), ("tcp6", PermissionError)):
                def open_table(path, *args, **kwargs):
                    if path.parts[-2:] == ("net", family):
                        raise failure()
                    return original(path, *args, **kwargs)

                with self.subTest(family=family, failure=failure), patch.object(Path, "open", open_table):
                    if family == "tcp6" and failure is FileNotFoundError:
                        with closing(LinuxVendorModel(*fixture.authority)):
                            pass
                    else:
                        with self.assertRaises(failure):
                            LinuxVendorModel(*fixture.authority)

    def test_wildcard_listener_is_refused(self):
        with self.vendor("llmster", host="0.0.0.0") as fixture:
            with self.assertRaisesRegex(ModelRefused, "bind to IPv4 loopback"):
                LinuxVendorModel(*fixture.authority)
            self.assertFalse(fixture.received.exists())


if __name__ == "__main__":
    unittest.main()
