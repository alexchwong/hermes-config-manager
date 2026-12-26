"""Exercise Hermes' context resolver on disposable loopback endpoints inside the isolated pinned image."""
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import sys
import threading

sys.path.insert(0, "/opt/hermes")
os.environ.update(HERMES_HOME="/tmp/hcm-context", HOME="/tmp")
from agent.model_metadata import DEFAULT_FALLBACK_CONTEXT, get_model_context_length


class Listing(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path != "/v1/models":
            return self.send_error(400)
        data = json.dumps({"data": [{"id": "same:7b", "object": "model", **self.server.metadata}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        self.send_error(400)


with ExitStack() as resources:
    # All three products use this same custom route in Hermes.
    for window in (98304, None, 131072):
        server = resources.enter_context(HTTPServer(("127.0.0.1", 0), Listing))
        server.metadata = {"context_length": window} if window else {}
        threading.Thread(target=server.serve_forever, daemon=True).start()
        resources.callback(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}/v1"
        route = dict(model="same:7b", base_url=base, provider="custom:hcm-" + format(server.server_port, "016x"))
        actual = get_model_context_length(**route)
        assert actual == (window or DEFAULT_FALLBACK_CONTEXT), (window, actual)
        assert get_model_context_length(**route, config_context_length=65536) == 65536
print("PASS per-endpoint metadata, missing context and explicit Hermes budget")
