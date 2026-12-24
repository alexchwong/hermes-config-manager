"""Time six real read_file turns of the installed Hermes Agent against a scripted loopback model.

The macOS feasibility driver copies this into the guest and runs it with the agent's own Python.
It publishes assertion outcomes and times only, never messages. See tests/README.md.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
import threading
import time

PREFIX = "HCM-FEASIBILITY "
MODEL = "feasibility-fixture"
TURNS = 6
CHECKS = ("offered", "requested", "matched", "succeeded", "route", "completed", "answer")


class ScriptedModel:
    """Request one file read, then answer only from the matching tool result."""

    def __init__(self):
        self.begin()
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, body, kind="application/json", status=200):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/v1/models":
                    return self.reply(json.dumps({"object": "list", "data": [{"id": MODEL, "object": "model"}]}).encode())
                self.reply(b"{}", status=404)

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
                if self.path != "/v1/chat/completions" or request.get("model") != MODEL:
                    model.seen["route"] = False
                    return self.reply(b"{}", status=404)
                message, finish = model.answer(request)
                base = {"id": "fixture", "created": 0, "model": MODEL}
                if not request.get("stream"):
                    return self.reply(json.dumps({**base, "object": "chat.completion", "choices": [
                        {"index": 0, "message": message, "finish_reason": finish}],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}).encode())
                parts = [{**base, "object": "chat.completion.chunk", "choices": [
                    {"index": 0, "delta": delta, "finish_reason": reason}]} for delta, reason in ((message, None), ({}, finish))]
                self.reply(("".join(f"data: {json.dumps(part)}\n\n" for part in parts) + "data: [DONE]\n\n").encode(),
                           "text/event-stream")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def begin(self):
        self.call = None
        self.seen = {"offered": False, "requested": False, "matched": False, "succeeded": False, "route": True, "calls": 0}

    def answer(self, request):
        self.seen["calls"] += 1
        last = request["messages"][-1]
        if last["role"] == "user" and self.call is None:
            self.seen["offered"] = any(tool.get("function", {}).get("name") == "read_file" for tool in request.get("tools", []))
            path = re.search(r"/\S+\.txt", last["content"] if isinstance(last["content"], str) else json.dumps(last["content"]))
            if self.seen["offered"] and path:
                self.call = "call_" + secrets.token_hex(8)
                self.seen["requested"] = True
                return {"role": "assistant", "content": None, "tool_calls": [{
                    "index": 0, "id": self.call, "type": "function",
                    "function": {"name": "read_file", "arguments": json.dumps({"path": path[0]})}}]}, "tool_calls"
        if last["role"] == "tool" and self.call is not None:
            self.seen["matched"] = last.get("tool_call_id") == self.call
            try:
                result = json.loads(last["content"])
                value = re.fullmatch(r"\s*1\|([0-9a-f]{32})\s*", result["content"])
                self.seen["succeeded"] = bool(value) and not result.get("error")
            except (KeyError, TypeError, ValueError):
                value = None
            if value and self.seen["matched"] and self.seen["succeeded"]:
                return {"role": "assistant", "content": value[1]}, "stop"
        return {"role": "assistant", "content": "no evidence"}, "stop"


def measure(model, agent, workspace):
    """Yield six independent turns of one agent. Setup and file creation are not timed."""
    for index in range(TURNS):
        value, path = secrets.token_hex(16), Path(workspace) / f"turn-{index}-{secrets.token_hex(4)}.txt"
        path.write_text(value + "\n")
        model.begin()
        begun = time.monotonic()
        result = agent.run_conversation(f"Read the file {path} and reply with only its contents.")
        elapsed = time.monotonic() - begun
        seen = dict(model.seen)
        calls = seen.pop("calls")
        seen["route"] = (seen["route"] and calls == 2 and getattr(agent, "model", None) == MODEL
                         and str(getattr(agent, "base_url", "")).rstrip("/") == model.url)
        yield {**seen, "completed": result.get("completed") is True, "answer": result.get("final_response") == value,
               "process": os.getpid(), "seconds": round(elapsed, 3)}


def publish(name, value):
    """Report each result at once, so a later failure cannot lose it."""
    print("\n" + PREFIX + json.dumps({name: value}), flush=True)


def read(output):
    """Collect the results in the probe's output. An unfinished last line is not a result."""
    evidence = {"startup": None, "turns": []}
    for line in output.splitlines(keepends=True):
        if line.startswith(PREFIX) and line.endswith("\n"):
            item = json.loads(line[len(PREFIX):])
            if "turn" in item:
                evidence["turns"].append(item["turn"])
            else:
                evidence.update(item)
    return evidence


def valid_time(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def judge(evidence):
    """Return how many turns are good before the first problem, and that problem if there is one."""
    turns, process = evidence["turns"], None
    for number, turn in enumerate(turns, 1):
        process = turn.get("process") if number == 1 else process
        problem = next((f"failed its {check} check" for check in CHECKS if turn.get(check) is not True), None)
        if type(turn.get("process")) is not int:
            problem = problem or "has no process ID"
        elif turn["process"] != process:
            problem = problem or "ran in a restarted agent process"
        if not valid_time(turn.get("seconds")):
            problem = problem or "has no valid time"
        if problem:
            return number - 1, f"Turn {number} {problem}."
    if len(turns) != TURNS:
        return len(turns), f"{len(turns)} of {TURNS} turns finished."
    if not valid_time(evidence["startup"]):
        return len(turns), "Agent start-up has no valid time."
    return len(turns), None


def main():
    for name in list(os.environ):
        if name.lower().endswith("_proxy") or name.endswith(("_API_KEY", "_TOKEN")):
            del os.environ[name]
    home = tempfile.mkdtemp(prefix="feasibility-home-")
    os.environ.update(HOME=home, HERMES_HOME=str(Path(home) / "hermes"))
    Path(os.environ["HERMES_HOME"]).mkdir()
    workspace = tempfile.mkdtemp(prefix="feasibility-work-")
    os.chdir(workspace)
    model = ScriptedModel()
    begun = time.monotonic()
    from run_agent import AIAgent
    agent = AIAgent(base_url=model.url, api_key="placeholder", model=MODEL, enabled_toolsets=["file"],
                    quiet_mode=True, skip_memory=True, skip_background_review=True)
    publish("startup", round(time.monotonic() - begun, 3))
    for turn in measure(model, agent, workspace):
        publish("turn", turn)
    os._exit(0)  # The disposable guest is about to stop. Do not wait for the agent's helpers.


if __name__ == "__main__":
    sys.path.insert(0, str(Path.home() / "hermes-agent"))
    main()
