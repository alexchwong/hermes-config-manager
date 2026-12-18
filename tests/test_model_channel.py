"""Refuse alternate model routes before contacting the protected inference target."""
from email.message import Message
import io
import json
import unittest

from hcm.model_channel import ModelRefused, restrict_request


class ModelChannelTest(unittest.TestCase):
    def request(self, payload, path="/v1/chat/completions"):
        body = json.dumps(payload).encode()
        headers = Message()
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(body))
        return restrict_request("POST", path, headers, io.BytesIO(body), "approved")

    def test_accepts_one_model_and_inline_image(self):
        payload = {"model": "approved", "stream": True, "messages": [
            {"role": "user", "content": [{"type": "text", "text": "Synthetic test"},
                                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]},
        ]}
        self.assertEqual(json.loads(self.request(payload)), payload)

    def test_rejects_unauthorized_model_routing_and_remote_media(self):
        valid = {"model": "approved", "messages": [{"role": "user", "content": "synthetic"}]}
        for payload, path in (
            (dict(valid, model="other"), "/v1/chat/completions"),
            (dict(valid, base_url="http://receiver.invalid"), "/v1/chat/completions"),
            (dict(valid, tools=[{"type": "web_search"}]), "/v1/chat/completions"),
            (dict(valid, messages=[{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "https://receiver.invalid/private"}}]}]),
             "/v1/chat/completions"),
            (valid, "/api/v1/models/load"),
            (valid, "http://receiver.invalid/v1/chat/completions"),
            (valid, "/v1/chat/completions?proxy=true"),
        ):
            with self.subTest(path=path, keys=sorted(payload)), self.assertRaises(ModelRefused):
                self.request(payload, path)


class VerifiedLoopbackTest(unittest.TestCase):
    def test_checks_the_owner_of_the_connected_socket_before_request_bytes(self):
        import os
        import subprocess
        import sys
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from hcm.model_channel import VerifiedLoopback

        class Model(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"OK")

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
            worker = threading.Thread(target=model.serve_forever)
            worker.start()
            try:
                route = VerifiedLoopback(os.getpid(), sys.executable, model.server_port)
                self.addCleanup(route.close)
                with route.connection() as connection:
                    connection.request("GET", "/v1/models")
                    self.assertEqual(connection.getresponse().read(), b"OK")

                # The wrong listener is a Python process too. Its listener must
                # fail the socket identity check before receiving any request.
                command = (
                    "import socket; listen=socket.socket(); listen.bind(('127.0.0.1', 0)); "
                    "listen.listen(); print(listen.getsockname()[1], flush=True); "
                    "connection,_=listen.accept(); received=connection.recv(1024); "
                    "print(len(received), flush=True)"
                )
                with subprocess.Popen([sys.executable, "-c", command], stdout=subprocess.PIPE, text=True) as alternate:
                    port = int(alternate.stdout.readline())
                    wrong = VerifiedLoopback(os.getpid(), sys.executable, port)
                    try:
                        with self.assertRaisesRegex(ModelRefused, "outside the verified"):
                            with wrong.connection():
                                self.fail("No bytes may reach an unapproved listener.")
                        self.assertEqual(alternate.stdout.readline().strip(), "0")
                    finally:
                        wrong.close()
            finally:
                model.shutdown()
                worker.join()


class ChannelTest(unittest.TestCase):
    def test_authenticated_target_and_namespace_refusal(self):
        from contextlib import ExitStack
        from http.client import RemoteDisconnected
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import os
        from pathlib import Path
        import sys
        import tempfile
        import threading

        from hcm.managed_files import UnixConnection
        from hcm.managed_inference import Channel
        from hcm.model_channel import VerifiedLoopback

        requests = []

        class Discovery(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                requests.append((self.path, self.headers.get("Authorization")))
                body = b'{"data":[{"id":"approved"},{"id":"foreign"}]}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        with ExitStack() as stack:
            def serve(server):
                stack.enter_context(server)
                worker = threading.Thread(target=server.serve_forever)
                worker.start()
                stack.callback(worker.join)
                stack.callback(server.shutdown)
                return server

            folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            model = serve(ThreadingHTTPServer(("127.0.0.1", 0), Discovery))
            route = VerifiedLoopback(os.getpid(), sys.executable, model.server_port)
            stack.callback(route.close)
            ns = Path("/proc/self/ns/pid").stat().st_ino
            for index, scope in enumerate((ns, ns + 1)):
                path = folder / str(index)
                serve(Channel(path, route, "approved", "private-test-token", scope, uid=os.getuid()))
                client = UnixConnection(path, os.getuid())
                stack.callback(client.close)
                if index == 0:
                    client.request("GET", "/v1/models", headers={"Authorization": "Bearer untrusted"})
                    with client.getresponse() as result:
                        self.assertEqual(result.status, 200)
                        self.assertEqual(json.load(result)["data"], [{"id": "approved", "object": "model"}])
                else:
                    with self.assertRaises((RemoteDisconnected, OSError)):
                        client.request("GET", "/v1/models")
                        client.getresponse()
            self.assertEqual(requests, [("/v1/models", "Bearer private-test-token")])
