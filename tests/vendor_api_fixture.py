"""Deterministic vendor HTTP API process for the installed transport tests."""
TOKEN = "synthetic:test-token+01="
MODEL = "approved"
VENDOR = """
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json, os, pathlib, sys, time

class SimulatedVendor(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def request_model(self):
        status = 200
        mime = "application/json"
        raw = None
        anonymous = pathlib.Path(sys.argv[3] + "-anonymous").exists()
        multi = pathlib.Path(sys.argv[3] + "-multi").exists()
        if multi:
            with open(sys.argv[3] + "-requests", "a") as log:
                log.write(self.path + "\\n")
        if self.headers.get("Authorization") != (None if anonymous else "Bearer __FIXTURE_TOKEN__"):
            data = {}
            status = 401
        elif self.path == "/api/v1/models":
            config = {"context_length": int(pathlib.Path(sys.argv[2]).read_text())}
            metadata = {"elapsed": time.monotonic_ns()} if pathlib.Path(sys.argv[3] + "-telemetry").exists() else {}
            data = {"models": [{"key": "vendor/model", "type": "llm",
                    "loaded_instances": [{"id": "approved", "config": config, **metadata}]}]}
            if multi and not config["context_length"]:
                data["models"][0]["loaded_instances"] = []
        elif self.path == "/v1/models":
            data = {"data": [{"id": "approved"}, {"id": "unapproved"}]}
            if multi:
                data["data"] = [{"id": "common:7b", "private": True}, {"id": "second:3b"}, {"id": "../invalid"}]
        elif multi and self.path == "/v1/embeddings":
            submitted = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert submitted["model"] == "second:3b"
            data = {"data": [{"embedding": [0.5]}]}
        elif self.path == "/v1/chat/completions":
            submitted = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if multi:
                assert submitted["model"] in ("common:7b", "second:3b")
                with open(sys.argv[3] + "-delivery", "a") as log:
                    log.write(submitted["model"] + "\\n")
            else:
                assert submitted["model"] == "approved"
            local_test = any(message.get("role") == "user" and message.get("content") == "Respond with exactly OK."
                             for message in submitted["messages"])
            desktop_test = any(message.get("role") == "user" and message.get("content") == "Official Desktop synthetic marker"
                               for message in submitted["messages"])
            if submitted["messages"][-1].get("content") == "HCM-LINK-RENEWAL":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                # Stay active across three renewal periods without a generation.
                for n in range(335):
                    self.wfile.write(b": heartbeat\\n\\n")
                    self.wfile.flush()
                    time.sleep(1)
                return
            # Hold the real worker at its first generation until the switch stops it.
            if "HCM-SWITCH-PROBE" in str(submitted["messages"]):
                active = pathlib.Path(sys.argv[3] + "-worker")
                if not active.exists():
                    active.touch()
                    time.sleep(90)
                    return
            elif local_test:
                with open(sys.argv[3] + "-generation", "w") as log:
                    json.dump({name: submitted.get(name) for name in
                               ("temperature", "top_p", "top_k", "repeat_penalty", "seed")}, log)
            elif desktop_test:
                pathlib.Path(sys.argv[3] + "-desktop").write_text("Received the Desktop chat.\\n")
            elif submitted["messages"][-1].get("content") == "HCM-REPLAY-PROBE":
                assert len(submitted["messages"]) == 3
                assert submitted["messages"][1] == {"role": "assistant", "content": "PINE", "reasoning_content": "tree"}
            elif len(submitted["messages"]) == 1 and submitted["messages"][0].get("role") == "user":
                with open(sys.argv[3], "a") as log:
                    log.write(submitted["messages"][0]["content"] + "\\n")
            answer = {"role": "assistant", "content": "OK" if local_test else "Cedar answer ready" if desktop_test else "PINE"}
            data = {"id": "chatcmpl-test", "model": submitted["model"], "created": 1, "object": "chat.completion",
                    "choices": [{"index": 0, "message": answer, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 4, "completion_tokens": 1, "total_tokens": 5}}
            if submitted.get("stream"):
                mime = "text/event-stream"
                event = {**data, "object": "chat.completion.chunk",
                         "choices": [{"index": 0, "delta": answer, "finish_reason": "stop"}]}
                raw = ("data: " + json.dumps(event) + "\\n\\ndata: [DONE]\\n\\n").encode()
        else:
            data = {}
            status = 404
        raw = json.dumps(data).encode() if raw is None else raw
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = request_model

with ThreadingHTTPServer((sys.argv[1], 0), SimulatedVendor) as server:
    print(server.server_port, os.getpid(), flush=True)
    server.serve_forever()
""".replace("__FIXTURE_TOKEN__", TOKEN)

OLLAMA = """
import json, os, subprocess
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        local = dict(model="small:7b", name="small:7b", details={"format": "gguf"})
        remote = dict(local, model="remote", name="remote", remote_host="synthetic")
        self.reply({
            "/api/version": {"version": "0.40.26"},
            "/api/status": {"cloud": {"disabled": not Path("enabled").exists()}},
            "/api/tags": {"models": [local, remote]},
            "/v1/models": {"data": [{"id": "small:7b"}, {"id": "remote"}]},
        }[self.path])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if Path("start-worker").exists() and not hasattr(self.server, "worker"):
            # The pipe closes when this fixture exits, including after SIGTERM.
            self.server.worker = subprocess.Popen(["/usr/bin/cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
            Path("worker-pid").write_text(str(self.server.worker.pid))
        with open("delivery", "a") as log:
            print(data["model"], file=log)
        if self.path == "/v1/chat/completions":
            assert data["model"] in {"small:7b", "remote"}
            answer = {"role": "assistant", "content": "PINE"}
            event = {"id": "chatcmpl-test", "model": data["model"], "created": 1,
                     "object": "chat.completion.chunk" if data.get("stream") else "chat.completion",
                     "choices": [{"index": 0, "delta" if data.get("stream") else "message": answer, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": 4, "completion_tokens": 1, "total_tokens": 5}}
            if data.get("stream"):
                return self.reply(event, stream=True)
            return self.reply(event)
        assert self.path == "/v1/embeddings"
        self.reply({"data": [{"embedding": [0.25]}]})

    def reply(self, value, stream=False):
        data = json.dumps(value)
        if stream:
            data = "data: " + data + "\\n\\ndata: [DONE]\\n\\n"
        data = data.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

host, port = os.environ["OLLAMA_HOST"].split(":")
with ThreadingHTTPServer((host, int(port)), Handler) as server:
    print("ready", flush=True)
    server.serve_forever()
"""
