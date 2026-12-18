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

TOKEN = "synthetic-test-token-01"
MODEL = "approved"
VENDOR = """
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json, os, pathlib, sys

class SimulatedVendor(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def request_model(self):
        status = 200
        if self.headers.get("Authorization") != "Bearer synthetic-test-token-01":
            data = {}
            status = 401
        elif self.path == "/api/v1/models":
            config = {"context_length": int(pathlib.Path(sys.argv[2]).read_text())}
            data = {"models": [{"key": "vendor/model", "type": "llm",
                    "loaded_instances": [{"id": "approved", "config": config}]}]}
        elif self.path == "/v1/models":
            data = {"data": [{"id": "approved"}, {"id": "unapproved"}]}
        elif self.path == "/v1/chat/completions":
            submitted = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert submitted["model"] == "approved"
            with open(sys.argv[3], "a") as log:
                log.write(submitted["messages"][0]["content"] + "\\n")
            data = {"model": "approved", "choices": [{"message": {"content": "PINE"}}]}
        else:
            data = {}
            status = 404
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = request_model

with ThreadingHTTPServer((sys.argv[1], 0), SimulatedVendor) as server:
    print(server.server_port, os.getpid(), flush=True)
    server.serve_forever()
"""


class VendorRouteTest(unittest.TestCase):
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
                    yield SimpleNamespace(home=root, binary=binary, settings=settings, received=received,
                                          authority=(source, os.getuid(), server.pid, binary, port, MODEL, TOKEN))
                finally:
                    server.terminate()

    def desktop_digest(self, fixture):
        with fixture.binary.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    def test_linux_vendors_attest_and_send_only_the_selected_private_model_request(self):
        for source in ("lmstudio", "llmster"):
            with self.subTest(source=source), self.vendor(source) as fixture, ExitStack() as stack:
                digest = self.desktop_digest(fixture) if source == "lmstudio" else None
                route = LinuxVendorModel(*fixture.authority, desktop_digest=digest)
                stack.callback(route.close)
                namespace = Path("/proc/self/ns/pid").stat().st_ino
                path = fixture.home / "model.sock"
                channel = stack.enter_context(Channel(path, route, MODEL, TOKEN, namespace, uid=os.getuid()))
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
                self.assertEqual(ask("unapproved")[0], 403)
                self.assertFalse(fixture.received.exists())
                status, reply = ask(MODEL)
                self.assertEqual(status, 200)
                self.assertEqual(reply["choices"][0]["message"]["content"], "PINE")
                fixture.settings.write_text("4096")
                self.assertEqual(ask(MODEL)[0], 403)
                self.assertEqual(fixture.received.read_text(), "private marker\n")

    def test_wrong_token_and_desktop_binary_receive_no_private_content(self):
        with self.vendor("lmstudio") as fixture:
            with self.assertRaisesRegex(ModelRefused, "binary changed"):
                LinuxVendorModel(*fixture.authority, desktop_digest="0" * 64)
            wrong = (*fixture.authority[:-1], "other-synthetic-token-01")
            with self.assertRaisesRegex(ModelRefused, "authenticated native"):
                LinuxVendorModel(*wrong, desktop_digest=self.desktop_digest(fixture))
            self.assertFalse(fixture.received.exists())

    def test_wildcard_listener_is_refused(self):
        with self.vendor("llmster", host="0.0.0.0") as fixture:
            with self.assertRaisesRegex(ModelRefused, "bind to IPv4 loopback"):
                LinuxVendorModel(*fixture.authority)
            self.assertFalse(fixture.received.exists())


if __name__ == "__main__":
    unittest.main()
