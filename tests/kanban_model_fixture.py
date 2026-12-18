"""Deterministic model used by the contained Kanban integration test."""
import json
import socket
from http.server import BaseHTTPRequestHandler, HTTPServer
import os


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, payload):
        result = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(result)))
        self.end_headers()
        self.wfile.write(result)

    def do_GET(self):
        if self.path != "/v1/models":
            self.send_error(403)
            return
        self.respond({"object": "list", "data": [{"id": "qwen-fixture", "object": "model"}]})

    def do_POST(self):
        size = int(self.headers.get("Content-Length", "0"))
        if self.path != "/v1/chat/completions" or not 0 < size < 2000000:
            self.send_error(403)
            return
        request = json.loads(self.rfile.read(size))
        if request.get("model") != "qwen-fixture":
            self.send_error(403)
            return
        print("received an accepted synthetic request", flush=True)
        delta = {"role":"assistant", "content":"HCM-CONTAINED-CONTROL"}
        finish_reason = "stop"
        if any(obj.get("function", {}).get("name") == "kanban_complete" for obj in request.get("tools", [])):
            if not any(row.get("role") == "tool" for row in request["messages"][-2:]):
                delta = {"role": "assistant", "tool_calls": [{"index": 0, "id": "hcm-finish",
                    "type": "function", "function": {"name": "kanban_complete",
                    "arguments": json.dumps({"summary":"HCM synchronized worker handoff"})}}]}
                finish_reason = "tool_calls"
        if request.get("stream"):
            chunks = []
            for delta, finish in ((delta, None), ({}, finish_reason)):
                message = {"id": "hcm-test", "object": "chat.completion.chunk", "created": 0,
                           "model": "qwen-fixture", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                chunks.append("data: " + json.dumps(message) + "\n\n")
            data = ("".join(chunks) + "data: [DONE]\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.respond({
            "id": "hcm-test", "object": "chat.completion", "created": 0, "model": "qwen-fixture",
            "choices": [{"index": 0, "message": delta,
                         "finish_reason": finish_reason}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 3, "total_tokens": 6}
        })


class UnixHTTPServer(HTTPServer):
    address_family = socket.AF_UNIX

    def server_bind(self):
        self.socket.bind(self.server_address)
        os.chmod(self.server_address, 0o666)
        self.server_name = "hcm-model-fixture"
        self.server_port = 0


if __name__ == "__main__":
    UnixHTTPServer("/channel/model.sock", Handler).serve_forever()
