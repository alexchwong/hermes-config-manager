"""Refuse alternate model routes before contacting the protected inference target."""
from contextlib import redirect_stderr
from email.message import Message
from http.client import HTTPConnection
from http.server import HTTPServer
import io
import json
import unittest
from unittest.mock import MagicMock
import threading

from hcm.model_channel import REQUEST_LIMIT, SERVER_GRANT, ModelHandler, ModelRefused, restrict_request
from hcm.vendor_model import ApprovalChanged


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

    def test_replayed_assistant_and_tool_history(self):
        call = {"id": "call1", "type": "function", "function": {"name": "pwd", "arguments": "{}"}}
        messages = [{"role": "user", "content": "hi"},
                    {"role": "assistant", "content": "hello", "reasoning": "one", "reasoning_content": "one"},
                    {"role": "user", "content": "where?"},
                    {"role": "assistant", "content": None, "tool_calls": [call],
                     "reasoning": "two", "reasoning_content": "two"},
                    {"role": "tool", "tool_call_id": "call1", "content": "/work"}]
        for history in (messages[:3], messages):
            expected = [{k: v for k, v in msg.items() if k != "reasoning"} for msg in history]
            body = self.request({"model": "approved", "messages": history})
            self.assertEqual(json.loads(body)["messages"], expected)

    def test_reasoning_alias_precedence(self):
        for fields, expected in (
            ({"reasoning": "a"}, {"reasoning_content": "a"}),
            ({"reasoning_content": "b"}, {"reasoning_content": "b"}),
            ({"reasoning": "a", "reasoning_content": "b"}, {"reasoning_content": "b"}),
            ({"reasoning": "a", "reasoning_content": ""}, {"reasoning_content": ""}),
            ({"reasoning": "a", "reasoning_content": None}, {"reasoning_content": "a"}),
            ({"reasoning": None, "reasoning_content": None}, {"reasoning_content": None}),
            ({"reasoning": None}, {}),
        ):
            with self.subTest(fields=fields):
                body = self.request({"model": "approved", "messages": [{"role": "assistant", **fields}]})
                self.assertEqual(json.loads(body)["messages"], [{"role": "assistant", **expected}])

    def test_invalid_reasoning_and_unknown_fields(self):
        invalid = [{"role": role, "reasoning": "a"} for role in ("user", "system", "developer", "tool")]
        invalid.extend([{"role": "assistant", "reasoning": []},
                        {"role": "assistant", "reasoning": False, "reasoning_content": "b"},
                        {"role": "assistant", "reasoning_content": {}},
                        {"role": "assistant", "reasoning": "a", "unknown": True}, {"role": []}])
        for message in invalid:
            with self.subTest(message=message), self.assertRaises(ModelRefused):
                self.request({"model": "approved", "messages": [message]})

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


class ModelHTTPTest(unittest.TestCase):
    def setUp(self):
        self.log = self.enterContext(redirect_stderr(io.StringIO()))
        self.server = self.enterContext(HTTPServer(("127.0.0.1", 0), ModelHandler))
        self.server.model = "approved"
        self.server.model_headers = {}
        self.server.model_channel = MagicMock()
        worker = threading.Thread(target=self.server.serve_forever, args=(0.02,))
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    def post(self, body=None, **headers):
        if body is None:
            body = json.dumps({"model": "approved", "messages": [{"role": "user", "content": "private-marker"}]})
        client = HTTPConnection(*self.server.server_address, timeout=3)
        try:
            client.request("POST", "/v1/chat/completions", body, {
                "Content-Type": "application/json", "Authorization": "Bearer private-marker", **headers})
            with client.getresponse() as response:
                data = response.read()
                self.assertNotIn(b"private-marker", data)
                self.assertNotIn("private-marker", self.log.getvalue())
                return response.status, data
        finally:
            client.close()

    def test_server_grant_accepts_tagged_models_without_per_request_controls(self):
        self.server.model = SERVER_GRANT
        route = self.server.model_channel
        response = route.return_value.__enter__.return_value.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.headers.get_content_type.return_value = "application/json"
        response.read1.side_effect = [b"{}", b"", b"{}", b""]
        body = {"messages": [{"role": "user", "content": "synthetic"}]}
        for name in ("team/one:7b", "two:latest"):
            self.assertEqual(self.post(json.dumps(dict(body, model=name)))[0], 200)
        for name in (None, [], "", "../file", "http://other", "name\n"):
            self.assertEqual(self.post(json.dumps(dict(body, model=name)))[0], 400)
        code, data = self.post(json.dumps(dict(body, model="one", options={"num_ctx": "private-marker"})))
        self.assertEqual(code, 400)
        self.assertIn(b"num_ctx", data)
        self.assertEqual(route.call_count, 2)

    def test_server_grant_never_forwards_native_context_discovery(self):
        self.server.model = SERVER_GRANT
        client = HTTPConnection(*self.server.server_address, timeout=3)
        try:
            client.request("POST", "/api/show", json.dumps({"model": "common:7b"}), {"Content-Type": "application/json"})
            self.assertEqual(client.getresponse().status, 400)
            self.server.model_channel.assert_not_called()
        finally:
            client.close()

    def test_server_grant_discovery_including_idle(self):
        self.server.model = SERVER_GRANT
        response = self.server.model_channel.return_value.__enter__.return_value.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.headers.get_content_type.return_value = "application/json"
        for rows, expected in (([], []), ([{"id": "a:4b", "extra": "private"}, {"id": "b"}, {"id": "../bad"},
                                          {"id": "b"}], ["a:4b", "b"])):
            response.read.return_value = json.dumps({"data": rows}).encode()
            client = HTTPConnection(*self.server.server_address, timeout=3)
            self.addCleanup(client.close)
            client.request("GET", "/v1/models")
            with client.getresponse() as result:
                self.assertEqual(result.status, 200)
                self.assertEqual(json.load(result)["data"], [{"id": name, "object": "model"} for name in expected])

    def test_validation_never_connects(self):
        body = json.dumps({"model": "approved", "messages": [{"role": "user", "private-marker": True}]})
        status, data = self.post(body)
        self.assertEqual(status, 400)
        self.assertIn("Unexpected chat message fields", json.loads(data)["error"]["message"])
        self.assertEqual(self.post(b'{"private-marker":')[0], 400)
        for length in ("invalid", str(REQUEST_LIMIT + 1)):
            self.assertEqual(self.post(b"", **{"Content-Length": length})[0], 400)
        self.server.model_channel.assert_not_called()
        self.assertIn("validation refusal 400", self.log.getvalue())
        self.assertIn("JSONDecodeError", self.log.getvalue())

    def test_forwarding_errors_and_stream_failure(self):
        route = self.server.model_channel
        for error, expected in ((OSError("private-marker"), 503), (ModelRefused("busy private-marker"), 503),
                                (ApprovalChanged("private-marker"), 422)):
            route.side_effect = error
            self.assertEqual(self.post()[0], expected)
        route.side_effect = None
        channel = route.return_value.__enter__.return_value
        response = channel.getresponse.return_value.__enter__.return_value
        response.status = 401
        self.assertEqual(self.post()[0], 503)
        response.status = 200
        response.headers.get_content_type.return_value = "text/event-stream"
        response.read1.side_effect = [b"data: first\n\n", OSError("private-marker")]
        self.assertEqual(self.post(), (200, b"data: first\n\n"))
        self.assertIn("forwarding refusal 503 (started=True): OSError", self.log.getvalue())


    def test_records_only_completed_generations(self):
        event = lambda delta, finish=None: b"data: " + json.dumps(
            {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}).encode() + b"\n\n"
        done = b"data: [DONE]\n\n"
        text, stop = event({"content": "Sure"}), event({}, "stop")
        whole = lambda content: json.dumps({"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}).encode()
        stream, plain = "text/event-stream", "application/json"
        cases = ((stream, [text, stop, done], 1), (stream, [text + done], 1),
                 (stream, [(text + stop + done)[i:i + 7] for i in range(0, len(text + stop + done), 7)], 1),
                 (stream, [event({"role": "assistant", "content": ""}), stop, done], 0), (stream, [text], 0),
                 (stream, [b"data: not json\n\n", done], 0), (stream, [b'data: {"choices": [null]}\n\n', done], 0),
                 (plain, [whole("Sure")[:9], whole("Sure")[9:]], 1), (plain, [whole("")], 0), (plain, [b"[]"], 0))
        response = (self.server.model_channel.return_value.__enter__.return_value
                    .getresponse.return_value.__enter__.return_value)
        response.status = 200
        for mime, blocks, expected in cases:
            with self.subTest(blocks=blocks):
                self.server.record_generation = MagicMock()
                response.headers.get_content_type.return_value = mime
                response.read1.side_effect = [*blocks, b""]
                self.assertEqual(self.post(), (200, b"".join(blocks)))
                self.assertEqual(self.server.record_generation.call_count, expected)


class VerifiedLoopbackTest(unittest.TestCase):
    def test_checks_the_owner_of_the_connected_socket_before_request_bytes(self):
        import os
        import subprocess
        import sys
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


class LinkLeaseTest(unittest.TestCase):
    def test_renew_at_100_and_ignore_closed_or_late_answers(self):
        from hcm.managed_inference import LinkLease
        for cancelled in (True, False):
            now = [0]
            calls = []
            waiting, release, closed = threading.Event(), threading.Event(), threading.Event()

            def observe(deadline):
                calls.append(deadline)
                if len(calls) > 1:
                    waiting.set()
                    release.wait(2)
                return True

            lease = LinkLease(observe, closed.set, lambda: now[0])
            self.addCleanup(lease.close)
            lease.start()
            now[0] = 99.999
            lease.tick()
            self.assertEqual(calls, [10])
            now[0] = 100
            lease.tick()
            self.assertTrue(waiting.wait(1))
            lease.tick()
            self.assertEqual(calls, [10, 110])
            if cancelled:
                lease.close()
            else:
                now[0] = 110
            release.set()
            self.assertTrue(closed.wait(1))
            with self.assertRaises(ModelRefused):
                lease.require()

    def test_no_grace_at_expiry(self):
        from hcm.managed_inference import LinkLease
        now = [10]
        lease = LinkLease(lambda deadline: True, lambda: None, lambda: now[0])
        self.addCleanup(lease.close)
        lease.start()
        now[0] = 129.999
        lease.require()
        now[0] = 130
        with self.assertRaises(ModelRefused):
            lease.require()
        for result in (None, False, "disabled", 1):
            with self.assertRaises(ModelRefused):
                LinkLease(lambda deadline: result, lambda: None).start()

    def test_expiry_interrupts_both_ends_of_stalled_response(self):
        import os
        from pathlib import Path
        import sys
        import tempfile
        from hcm.managed_inference import Channel
        from hcm.model_channel import VerifiedLoopback
        from hcm.managed_files import UnixConnection
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        waiting, interrupted = threading.Event(), threading.Event()

        class Stall(BaseHTTPRequestHandler):
            def do_GET(self):
                waiting.set()
                self.connection.settimeout(4)
                if self.connection.recv(1) == b"":
                    interrupted.set()

        provider = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Stall))
        peer = VerifiedLoopback(os.getpid(), sys.executable, provider.server_port)
        self.addCleanup(peer.close)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        namespace = Path("/proc/self/ns/pid").stat().st_ino
        channel = self.enterContext(Channel(root / "model", peer, SERVER_GRANT, None, namespace,
                                            uid=os.getuid(), link_status=lambda limit: True))
        for server in (provider, channel):
            thread = threading.Thread(target=server.serve_forever, args=(0.02,))
            thread.start()
            self.addCleanup(thread.join)
            self.addCleanup(server.shutdown)
        client = UnixConnection(channel.path, os.getuid())
        self.addCleanup(client.close)
        client.request("GET", "/v1/models")
        self.assertTrue(waiting.wait(2))
        channel.lease.close(channel.lease.expires)
        self.assertTrue(interrupted.wait(2))
        client.sock.settimeout(1)
        self.assertEqual(client.sock.recv(1), b"")
