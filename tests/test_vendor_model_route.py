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
            binary = root / "lm-studio"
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
        source = "lmstudio"
        with self.vendor(source) as fixture, ExitStack() as stack:
            digest = self.desktop_digest(fixture)
            with closing(LinuxVendorModel(*fixture.authority, desktop_digest=digest)) as initial:
                original = initial.approval()
            secret = TOKEN
            route = LinuxVendorModel(*fixture.authority, desktop_digest=digest, expected_start=original["start"])
            with closing(LinuxVendorModel.resume(os.getuid(), route.approval(), secret, source=source)) as resumed:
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
            fixture.settings.write_text("4096")
            self.assertEqual(ask(MODEL)[0], 422)
            self.assertEqual(fixture.received.read_text(), "private marker\n")
            self.assertEqual(channel.generations, 1)

    def test_server_approval_tracks_authentication_not_loaded_model(self):
        from unittest.mock import Mock
        with self.vendor("lmstudio") as f, patch("hcm.managed_inference.linux_link_disabled", return_value=True):
            args = os.getuid(), f.authority[4], self.desktop_digest(f), "b" * 64
            anonymous = Path(str(f.received) + "-anonymous")
            anonymous.touch()
            prompt = Mock(return_value=TOKEN)
            with closing(LinuxVendorModel.studio(*args, ask_token=prompt)) as route:
                prompt.assert_not_called()
                self.assertFalse(route.server_record()["authenticated"])
                f.settings.write_text("4096")
                route.probe()
                anonymous.unlink()
                with self.assertRaises(ModelRefused):
                    route.probe()
            with closing(LinuxVendorModel.studio(*args, ask_token=prompt)) as route:
                prompt.assert_called_once_with()
                record = route.server_record()
                self.assertTrue(record["authenticated"])
                with closing(LinuxVendorModel.studio(*args, approved=record)) as resumed:
                    self.assertEqual(resumed.server_record(), record)
                anonymous.touch()
                with self.assertRaises(ModelRefused):
                    LinuxVendorModel.studio(*args, approved=record)
            self.assertFalse(f.received.exists())

    def test_ollama_requires_disabled_status_and_local_inventory(self):
        from hcm.vendor_model import local_ollama_models
        status = {"cloud": {"disabled": True}}
        def entry(name, **fields):
            return dict(name=name, model=name, details={"format": "gguf"}, **fields)
        tags = {"models": [entry("small:7b"), entry("alias", remote_host="remote"), entry("plain", remote_model="large"),
                           entry("unknown:cloud"), entry("another:7b-cloud"), entry("family/model:latest")]}
        self.assertEqual(local_ollama_models(status, tags), {"small:7b", "family/model:latest"})
        for bad in ({}, {"cloud": None}, {"cloud": {"disabled": 1}}, {"cloud": {"disabled": False}}):
            with self.assertRaises(ModelRefused):
                local_ollama_models(bad, tags)
        for bad in (None, [{}], [entry("one"), entry("ONE")]):
            with self.assertRaises(ModelRefused):
                local_ollama_models(status, {"models": bad})

    def test_router_checks_each_child_and_rechecks_its_launch(self):
        from hcm import managed_inference as inference
        target = inference.NativeServer.__new__(inference.NativeServer)
        target.authority = {"source": "llama.cpp", "launch": "reviewed"}
        target.secret = None
        target.mode = "router"
        target.loopback = SimpleNamespace(process=Path("/proc") / str(os.getpid()))
        target.launch_identity = lambda: "reviewed"
        args = ["llama-server", "--model", "/data/cold.gguf", "--port", "8123"]
        row = {"id": "cold", "path": args[2], "status": {"value": "unloaded"}}
        target.listing = lambda *a, **kw: {"data": [row]}
        with patch.object(inference, "serving_processes", return_value=[]) as workers:
            self.assertEqual(target.permitted_models(), {"cold"})
            self.assertEqual(target.model_activity, "unloaded")
            row["status"].update(value="loaded", args=args)
            with self.assertRaises(ModelRefused):
                target.permitted_models()
            pid = os.getppid()
            workers.return_value = [[pid, inference.process_start(pid)]]
            with (patch.object(os.path, "samefile", return_value=True),
                  patch.object(inference, "process_arguments", return_value=(args, {})) as command):
                self.assertEqual(target.permitted_models(), {"cold"})
                self.assertEqual(target.model_activity, "loaded")
                row["status"]["value"] = "sleeping"
                target.permitted_models()
                self.assertEqual(target.model_activity, "sleeping")
                for observed in ((args, {"LLAMA_ARG_CACHE_DISK": "/data"}),
                                 (args + ["--agent"], {}), (args[:-1] + ["9123"], {})):
                    command.return_value = observed
                    with self.assertRaises(ModelRefused):
                        target.permitted_models()
                row["status"]["args"] = args + ["--cache-disk", "/tmp"]
                with self.assertRaises(ModelRefused):
                    target.permitted_models()

    def test_windows_native_router_idle_then_changed_worker(self):
        from hcm.managed_inference import WindowsNative

        server = dict(source="windows-llama-cpp", port=8123, path=r"C:\apps\llama-server.exe",
                      sha256="a"*64, principal="pc/S-1-5-21-1001", listeners=["127.0.0.1"], pid=25, started="34")
        launch = {"options": ["--port", "8123", "--offline", "--models-dir", r"C:\models",
                              "--api-key", "private-key-omitted"],
                  "children": [], "members": [{"pid": 25, "started": "34"}]}
        helper = SimpleNamespace(evidence=lambda current: {"launch": launch})
        row = {"id": "same:7b", "path": r"C:\models\cold.gguf", "status": {"value": "unloaded"}}

        def listing(path, authorized, *, inspect_mode):
            self.assertTrue(inspect_mode)
            self.assertEqual(path, "/models" if authorized else "/v1/models")
            return {"data": [row]} if authorized else None

        with patch.object(WindowsNative, "listing", side_effect=listing):
            target = WindowsNative(helper, 1000, server, "local", ask_token=lambda: TOKEN)
            self.assertEqual(target.permitted_models(), {"same:7b"})
            self.assertEqual(target.server_record()["live"]["workers"], [[25, "34"]])
            launch["members"].append({"pid": 26, "started": "35"})
            launch["children"].append({"options": ["--model", r"C:\models\cold.gguf", "--port", "8124"]})
            with self.assertRaises(ModelRefused):
                target.permitted_models()

    def test_llama_local_arguments_exclude_override_tools_and_cache(self):
        from hcm.vendor_model import llama_mode
        single = ["-m", "/data/model.gguf"]
        router = ["--offline", "--models-dir", "/data", "--port", "8123"]
        self.assertEqual(llama_mode(single, {}, 8080), "single")
        self.assertEqual(llama_mode(router, {}, 8123), "router")
        for extra in (["--models-preset", "/data/config"], ["--cache-disk", "/data"], ["--tools", "all"],
                      ["--agent"], ["-hf", "model"], ["--host", "0.0.0.0"], ["--slot-save-path", "/data"],
                      ["-m", "/data/other.gguf"], ["--model-url", "https://example.com"]):
            with self.subTest(extra=extra), self.assertRaises(ModelRefused):
                llama_mode(single + extra, {}, 8080)
        for key in ("LLAMA_ARG_MODEL_URL", "LLAMA_ARG_CACHE_DISK", "LD_PRELOAD"):
            with self.assertRaises(ModelRefused):
                llama_mode(router, {key: "value"}, 8123)
        with self.assertRaises(ModelRefused):
            llama_mode(router[1:], {}, 8123)

    def test_retired_approvals_never_probe(self):
        with patch.object(LinuxVendorModel, "probe") as probe:
            for source, evidence in (("llmster", {}), ("lmstudio", {"localOnly": True})):
                with self.assertRaises(ModelRefused):
                    LinuxVendorModel.resume(os.getuid(), evidence, TOKEN, source=source)
            probe.assert_not_called()

    def test_stale_process_rejected_before_authenticated_probe(self):
        with self.vendor("lmstudio") as fixture, closing(LinuxVendorModel(
                *fixture.authority, desktop_digest=self.desktop_digest(fixture))) as route:
            evidence = route.approval()
            with patch.object(LinuxVendorModel, "probe") as probe:
                with self.assertRaisesRegex(ValueError, "process changed"):
                    LinuxVendorModel(*fixture.authority, expected_start="stale", desktop_digest=self.desktop_digest(fixture))
                probe.assert_not_called()
            with closing(LinuxVendorModel.resume(os.getuid(), evidence, TOKEN, source="lmstudio")):
                pass
            with patch.object(LinuxVendorModel, "probe") as probe:
                for change in ({"boot": "prior"}, {"start": "different"}):
                    with self.assertRaises(ModelRefused):
                        LinuxVendorModel.resume(os.getuid(), {**evidence, **change}, TOKEN, source="lmstudio")
                probe.assert_not_called()

    def test_authenticated_exit_and_recycled_pid_require_reconnect_before_probe(self):
        from hcm.vendor_model import ApprovalChanged
        for source in ("lmstudio",):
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
        with self.vendor("lmstudio") as fixture:
            for family, failure in (("tcp6", FileNotFoundError), ("tcp", FileNotFoundError), ("tcp6", PermissionError)):
                def open_table(path, *args, **kwargs):
                    if path.parts[-2:] == ("net", family):
                        raise failure()
                    return original(path, *args, **kwargs)

                with self.subTest(family=family, failure=failure), patch.object(Path, "open", open_table):
                    if family == "tcp6" and failure is FileNotFoundError:
                        with closing(LinuxVendorModel(*fixture.authority, desktop_digest=self.desktop_digest(fixture))):
                            pass
                    else:
                        with self.assertRaises(failure):
                            LinuxVendorModel(*fixture.authority, desktop_digest=self.desktop_digest(fixture))

    def test_wildcard_listener_is_refused(self):
        with self.vendor("lmstudio", host="0.0.0.0") as fixture:
            with self.assertRaisesRegex(ModelRefused, "bind to IPv4 loopback"):
                LinuxVendorModel(*fixture.authority, desktop_digest=self.desktop_digest(fixture))
            self.assertFalse(fixture.received.exists())


if __name__ == "__main__":
    unittest.main()


class LinkStatusTest(unittest.TestCase):
    @unittest.skipIf(os.getuid() == 0, "The Link command only runs as the ordinary owner")
    def test_fixed_owner_command_and_affirmative_disabled_status(self):
        import time
        from hcm.managed_inference import linux_link_disabled
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cli = home / ".lmstudio/bin/lms"
        cli.parent.mkdir(parents=True)
        peer = SimpleNamespace(port=1234, process=home, verify_binding=lambda: None)
        actual = subprocess.Popen

        def transient(command, **options):
            self.assertIn(f"--uid={os.getuid()}", command)
            self.assertIn("--property=NoNewPrivileges=yes", command)
            return actual(command[command.index("/usr/bin/python3"):], env={"HOME": str(home)}, **options)

        good = '{"issues":["deviceDisabled"],"peers":[],"status":"offline"}'
        with patch("hcm.managed_inference.subprocess.Popen", transient):
            for output in (good, "{}", good.replace("offline", "online"), good.replace("deviceDisabled", "notLoggedIn"),
                           good.replace("[]", "[{}]"), '{"enabled":true,"enabled":false,' + good[1:]):
                cli.write_text("#!/usr/bin/python3\nimport sys\n"
                               "assert sys.argv[1:] == ['link','status','--json','--port','1234']\n"
                               f"print({output!r})\n")
                cli.chmod(0o700)
                digest = hashlib.sha256(cli.read_bytes()).hexdigest()
                try:
                    result = linux_link_disabled(SimpleNamespace(loopback=peer), digest, time.monotonic() + 3)
                except ValueError:
                    result = False
                self.assertEqual(result, output == good)
            self.assertFalse(linux_link_disabled(SimpleNamespace(loopback=peer), "0" * 64, time.monotonic() + 3))
