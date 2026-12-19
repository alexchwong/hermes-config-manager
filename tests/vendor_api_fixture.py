"""Deterministic vendor HTTP API process for the installed transport tests."""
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
