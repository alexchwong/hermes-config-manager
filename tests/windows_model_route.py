"""The Windows helper and HCM's side of its connection, with stand-in model servers.

On Windows it runs the real helper with native process and socket checks. On Ubuntu it runs the same helper code with
those lookups replaced. --hold serves HCM's side inside WSL for the installed Windows check.
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from hcm.vendor_model import ApprovalChanged, HelperClosed, HelperRequest, ModelRefused, UploadStalled, WindowsHelper, WindowsVendorModel

from vendor_api_fixture import MODEL, TOKEN, VENDOR

PROGRAMS = {"windows-lmstudio": "LM Studio.exe", "windows-ollama": "ollama.exe", "windows-llama-cpp": "llama-server.exe"}
# Reads the whole request, then answers as the request asks. Every request leaves one line in its log.
PLAIN = r"""
import hashlib, json, os, socket, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class Server(BaseHTTPRequestHandler):
    def log_message(self, *_): pass
    def reply(self, data):
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        self.reply({
            "/api/version": b'{"version":"0.40.26"}',
            "/api/status": b'{"cloud":{"disabled":true}}',
            "/api/tags": b'{"models":[{"name":"small:7b","model":"small:7b","details":{"format":"gguf"}},{"name":"remote","model":"remote","remote_host":"other"}]}',
        }.get(self.path, b'{"data": []}'))
    def do_POST(self):
        mode = self.headers.get("X-Mode", "")
        with open(sys.argv[2], "a") as log: log.write(mode + "\n")
        if mode == "stall": time.sleep(60); return
        if mode == "early":
            self.reply(b'{"early": true}'); self.wfile.flush(); time.sleep(.5); self.close_connection = True; return
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if mode.startswith("stream"):
            self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
            for number in range(int(mode[6:])):
                self.wfile.write(b"data: " + b"x" * 8192 + b"\n\n"); self.wfile.flush(); time.sleep(.02)
            self.wfile.write(b"data: [DONE]\n\n"); return
        self.reply(json.dumps({"size": len(body), "sha256": hashlib.sha256(body).hexdigest()}).encode())
class Quiet(ThreadingHTTPServer):
    daemon_threads = True
    def handle_error(self, *_): pass
Quiet.address_family = socket.AF_INET
class Quiet(Quiet):
    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32768)
        super().server_bind()
with Quiet((sys.argv[1], int(sys.argv[3])), Server) as server:
    print(server.server_port, os.getpid(), flush=True); server.serve_forever()
"""


class Vendor:
    """A stand-in with the product's real program name."""

    def __init__(self, source, directory, *, host="127.0.0.1", port=0, change=b""):
        self.source, self.log = source, directory / "received"
        self.program = directory / PROGRAMS[source]
        if not self.program.exists() or change:
            shutil.copyfile(os.path.realpath(sys._base_executable), self.program)
            with self.program.open("ab") as binary:
                binary.write(change)
            self.program.chmod(0o700)
        (directory / "loaded").write_text("2048")
        code = (("-c", VENDOR, host, directory / "loaded", self.log) if source == "windows-lmstudio"
                else ("-c", PLAIN, host, self.log, str(port)))
        env = {**os.environ, "PYTHONHOME": sys.base_prefix,
               "PATH": str(Path(sys._base_executable).parent) + os.pathsep + os.environ["PATH"]}
        self.child = subprocess.Popen([self.program, *code], text=True, stdout=subprocess.PIPE, env=env)
        self.port, self.pid = map(int, self.child.stdout.readline().split())

    @property
    def id(self):
        return f"{self.source}/{self.port}"

    def seen(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def stop(self):
        self.child.kill()
        self.child.wait()


class Helper:
    """The helper window, answered as its owner would."""

    def __init__(self, powershell, port, answer="yes", profile=None):
        if os.name == "nt":
            command = ["-ExecutionPolicy", "Bypass", "-File", str(ROOT / "hermes-config-manager-windows.ps1"), "-ManagedModel", "-Verbose"]
        else:
            command = ["-File", str(ROOT / "tests/windows-model-relay-fixture.ps1"), str(port)]
        self.child = subprocess.Popen([powershell, "-NoLogo", "-NoProfile", *command], stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                                      env={**os.environ, "USERPROFILE": str(profile)} if profile else None)
        self.report_sent = threading.Event()
        self.lines, self.code, self.ready = [], None, threading.Event()
        threading.Thread(target=self.read, daemon=True).start()
        if answer:
            self.child.stdin.write(answer + "\n")
            self.child.stdin.flush()
        if answer == "yes" and not self.ready.wait(90):
            raise AssertionError("The helper showed no pairing code:\n" + "".join(self.lines))

    def read(self):
        for line in self.child.stdout:
            if "Windows listener report sent." in line:
                self.report_sent.set()
                continue
            self.lines.append(line)
            if "Pairing code: " in line:
                self.code = line.split("Pairing code: ")[1].strip()
                self.ready.set()

    def stop(self):
        self.child.kill()
        self.child.wait()


def until(condition, seconds=20, message="Timed out."):
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        if value := condition():
            return value
        time.sleep(.05)
    raise AssertionError(message)


def refused(kind, action):
    try:
        action()
    except kind as error:
        return error
    raise AssertionError(f"Expected {kind}.")


def ask(hub, vendor, body, mode="", read=None):
    """One request, exactly as the protected channel sends it."""
    client = HelperRequest(vendor.port, lambda length: hub.serve(vendor.id, length), lambda identity: None)
    try:
        client.request("POST", "/v1/chat/completions", body, {"Content-Type": "application/json", "Connection": "close", "X-Mode": mode})
        with client.getresponse() as response:
            assert response.status == 200, response.status
            return read(response) if read else json.loads(response.read())
    finally:
        client.finish()


def interrupted(hub, vendor, ended):
    """Read one long reply that must be cut short. Some systems report the cut as an error, others as an early end."""
    try:
        data = ask(hub, vendor, b"{}", "stream400", lambda response: response.read())
    except (OSError, ValueError):
        data = b""
    if b"[DONE]" not in data:
        ended.set()


def load(hub, vendor, streams=4, chunks=120):
    """Four full-size requests at once, each followed by a long reply. This is the pattern that can stall WSL."""
    body, results = os.urandom(1024 * 1024).hex().encode(), []

    def one():
        try:
            data = ask(hub, vendor, body, f"stream{chunks}", lambda response: response.read())
            results.append(data.endswith(b"data: [DONE]\n\n") and data.count(b"data: ") == chunks + 1)
        except (OSError, ValueError) as error:
            results.append(repr(error))
    threads = [threading.Thread(target=one) for _ in range(streams)]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)
    assert results == [True] * streams, results
    return time.monotonic() - started


def check_strangers(hub, code, port):
    """Neither side trusts a caller that cannot prove itself."""
    for wrong in ("0" * 64 + code[64:], code[:65] + "A" * 43):
        hub.hold(wrong, seconds=30)
        time.sleep(3)
        assert hub.state() == "waiting", "An unproved window was accepted."
    for text in ("", "short", code + "x", code.upper()):
        refused(ModelRefused, lambda: hub.hold(text))
    hub.hold(code, seconds=30)
    until(lambda: hub.state() == "connected")
    strangers = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(30)]
    until(lambda: hub.checking < 12, 15)
    for sock in strangers:
        sock.close()
    # A caller with TLS but another certificate gets no key.
    until(lambda: hub.report())
    print("PASS wrong certificate, wrong key, malformed codes and strangers are refused", flush=True)


def check(powershell, port, directory):
    vendors = {}
    for source in PROGRAMS:
        folder = directory / source
        folder.mkdir()
        vendors[source] = Vendor(source, folder)
    studio, ollama, llama = vendors.values()
    hub, helper = WindowsHelper(port), None
    try:
        declined = Helper(powershell, port, "no")
        until(lambda: any("Nothing was confirmed" in line for line in declined.lines), 90)
        assert declined.code is None
        declined.stop()
        helper = Helper(powershell, port, profile=directory if os.name != "nt" else None)
        shown = "".join(helper.lines)
        for vendor in vendors.values():
            assert str(vendor.program) in shown and f"127.0.0.1:{vendor.port}" in shown, shown
        assert hub.state() == "closed"
        refused(HelperClosed, hub.report)
        check_strangers(hub, helper.code, port)

        report = hub.report([studio.port, 9])
        assert helper.report_sent.wait(5), "Missing listener report completion."
        assert {server["id"] for server in report["servers"]} == {vendor.id for vendor in vendors.values()}, report
        assert report["bindings"] == {str(studio.port): ["127.0.0.1"], "9": []}, report
        with studio.program.open("rb") as binary:
            digest = hashlib.file_digest(binary, "sha256").hexdigest()
        assert next(s for s in report["servers"] if s["id"] == studio.id)["sha256"] == digest
        if os.name != "nt":
            from hcm.managed_inference import WindowsNative
            single = next(s for s in report["servers"] if s["id"] == llama.id)
            assert WindowsNative(hub, os.getuid(), single, "local").permitted_models() == set()
            native = next(s for s in report["servers"] if s["id"] == ollama.id)
            local = WindowsNative(hub, os.getuid(), native, "local")
            assert local.permitted_models() == {"small:7b"}
            assert WindowsNative(hub, os.getuid(), native, "cloud").permitted_models() is None
            assert hub.evidence(native)["launch"]["members"] == [{"pid": native["pid"], "started": native["started"]}]
            print("PASS paired Ollama native worker, serving mode and Local alias exclusion", flush=True)
            cli = directory / ".lmstudio/bin/lms.exe"
            cli.parent.mkdir(parents=True)
            cli.write_text(f"""#!/bin/sh
test "$*" = "link status --json --port {studio.port}" || exit 3
cat "$0.status"
""")
            cli.chmod(0o700)
            identity = next(s for s in report["servers"] if s["id"] == studio.id)
            sha = hashlib.sha256(cli.read_bytes()).hexdigest()
            status = Path(str(cli) + ".status")
            status.write_text('{"status":"offline","issues":["deviceDisabled"],"peers":[]}')
            assert hub.link(identity, sha, time.monotonic() + 10)
            from hcm.managed_inference import WindowsSelection, WindowsStudio
            current = next(s for s in hub.report()["servers"] if s["id"] == studio.id)
            selection = WindowsSelection(hub, current, MODEL, TOKEN).approval()
            assert selection["linkDigest"] == sha and selection["principal"] == current["principal"]
            WindowsSelection(hub, current, MODEL, TOKEN, expected=selection)
            refused(ApprovalChanged, lambda: WindowsSelection(hub, current, MODEL, TOKEN, expected={
                **selection, "principal": "other/S-1-5-21-1001"}))
            route = WindowsStudio(hub, os.getuid(), current, ask_token=lambda: TOKEN)
            record = route.server_record()
            assert record["authenticated"] and record["authority"]["linkDigest"] == sha
            WindowsStudio(hub, os.getuid(), current, approved=record)
            refused(ApprovalChanged, lambda: WindowsStudio(hub, os.getuid(), {**current, "principal": "other/S-1-5-21-1001"}, approved=record))
            assert not hub.link(identity, "0" * 64, time.monotonic() + 10)
            assert not hub.link({**identity, "started": "0"}, sha, time.monotonic() + 10)
            for value in ('{"status":"offline","peers":[]}', '{"enabled":true}', "x" * 65537):
                status.write_text(value)
                assert not hub.link(identity, sha, time.monotonic() + 10)
            refused(ApprovalChanged, lambda: WindowsSelection(hub, current, MODEL, TOKEN, expected=selection))
            assert "deviceDisabled" not in "".join(helper.lines)
            print("PASS paired Link command, digest, instance and bounded disabled status", flush=True)
        target = WindowsVendorModel("windows-lmstudio", studio.port, MODEL, TOKEN, hub)
        approval = target.approval()
        assert approval["identity"]["sha256"] == digest and "pid" not in approval["identity"]
        WindowsVendorModel("windows-lmstudio", studio.port, MODEL, TOKEN, hub, expected=approval)
        refused(ApprovalChanged, lambda: WindowsVendorModel("windows-lmstudio", studio.port, MODEL, TOKEN, hub, expected={
            **approval, "identity": {**approval["identity"], "sha256": "0" * 64}}))
        with target.connection() as client:
            client.request("POST", "/v1/chat/completions", json.dumps({"model": MODEL, "messages": [{"role": "user", "content": "paired marker"}]}),
                           {"Content-Type": "application/json", "Connection": "close", "Authorization": "Bearer " + TOKEN})
            with client.getresponse() as response:
                assert json.load(response)["choices"][0]["message"]["content"] == "PINE"
        assert studio.seen() == ["paired marker"]
        for vendor in (ollama, llama):
            body = os.urandom(1024 * 1024).hex().encode()
            assert ask(hub, vendor, body) == {"size": 2 * 1024 * 1024, "sha256": hashlib.sha256(body).hexdigest()}
        assert ollama.seen() == llama.seen() == [""]
        print("PASS three products, exact program identity and requests to the named server only", flush=True)

        print(f"PASS four 2 MiB requests at once with long replies · {load(hub, ollama):.1f} s", flush=True)
        try:
            ask(hub, ollama, b"y" * (2 * 1024 * 1024), "early")
        except (OSError, ValueError):
            pass  # The server answered without reading the request. Losing that reply is allowed, stalling is not.
        assert ask(hub, ollama, b"after")["size"] == 5
        started = time.monotonic()
        refused((UploadStalled, OSError, ValueError), lambda: ask(hub, llama, b"z" * (2 * 1024 * 1024), "stall"))
        elapsed = time.monotonic() - started
        assert 25 < elapsed < 45 and llama.seen().count("stall") == 1, (elapsed, llama.seen())
        assert ask(hub, llama, b"after")["size"] == 5
        print(f"PASS early reply and stalled upload close without a retry · {elapsed:.0f} s", flush=True)

        # HCM's service restarts while a reply is running. The same window reconnects by itself.
        for number in range(10):
            ended = threading.Event()
            threading.Thread(target=interrupted, args=(hub, ollama, ended)).start()
            until(lambda: hub.active)
            time.sleep(.2)
            hub.release()
            assert ended.wait(5), "A reply outlived the service."
            hub.hold(helper.code)
            until(lambda: hub.state() == "connected", 20)
        assert ask(hub, ollama, b"after")["size"] == 5
        print("PASS ten restarts during a reply recover with the same window", flush=True)

        # An unchanged program may restart. A changed program or an open listener may not be used.
        ollama.stop()
        refused(ModelRefused, lambda: ask(hub, ollama, b"gone"))
        again = Vendor("windows-ollama", directory / "windows-ollama", port=ollama.port)
        until(lambda: any(server["id"] == again.id and server["pid"] == again.pid for server in hub.report()["servers"]), 30)
        assert ask(hub, again, b"after")["size"] == 5
        again.stop()
        exposed = Vendor("windows-ollama", directory / "windows-ollama", host="0.0.0.0", port=ollama.port)
        until(lambda: any(server["id"] == exposed.id and server["pid"] == exposed.pid for server in hub.report()["servers"]), 30)
        assert hub.report([exposed.port])["bindings"] == {str(exposed.port): ["0.0.0.0"]}
        before = len(exposed.seen())
        refused(ModelRefused, lambda: ask(hub, exposed, b"open"))
        exposed.stop()
        changed = Vendor("windows-ollama", directory / "windows-ollama", port=ollama.port, change=b"changed program")
        vendors["changed"] = changed
        until(lambda: any("This server is new" in line for line in helper.lines), 30)
        assert all(server["id"] != changed.id for server in hub.report()["servers"])
        refused(ModelRefused, lambda: ask(hub, changed, b"changed"))
        assert len(changed.seen()) == before
        print("PASS restart keeps approval, while a changed program or open listener gets nothing", flush=True)

        ended = threading.Event()
        threading.Thread(target=interrupted, args=(hub, llama, ended)).start()
        until(lambda: hub.active)
        time.sleep(.3)
        helper.stop()
        assert ended.wait(5), "A reply outlived the helper window."
        until(lambda: hub.state() == "waiting", 5)
        refused(HelperClosed, hub.report)
        old, helper = helper, Helper(powershell, port)
        assert helper.code != old.code
        time.sleep(3)
        assert hub.state() == "waiting", "A new window was accepted without its code."
        hub.hold(helper.code, seconds=30)
        until(lambda: hub.state() == "connected")
        assert ask(hub, llama, b"after")["size"] == 5
        print("PASS a closed window ends its replies, and a new window needs its own code", flush=True)
    except BaseException:
        if helper:
            print("Helper window:\n" + "".join(line for line in helper.lines[-30:] if "Pairing code:" not in line), flush=True)
        raise
    finally:
        hub.release()
        if helper:
            helper.stop()
        for vendor in vendors.values():
            vendor.stop()
    # A taken port is named, not worked around.
    with socket.socket() as other:
        if os.name != "nt":
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        other.bind(("127.0.0.1", port))
        other.listen()
        error = refused(ModelRefused, lambda: WindowsHelper(port).hold("a" * 64 + "." + "b" * 43))
        assert str(port) in str(error)
    hub = WindowsHelper(port)
    hub.hold("a" * 64 + "." + "b" * 43, seconds=.2)
    time.sleep(.5)
    assert hub.state() == "closed", "A pairing that nobody completed stayed open."
    print("PASS a taken port is named and an unused pairing expires", flush=True)


def hold(server, port):
    """HCM's side inside real WSL, against a helper and server that run on Windows. Reads the code from stdin."""
    from types import SimpleNamespace
    hub = WindowsHelper(port)
    vendor = SimpleNamespace(id=server, port=int(server.split("/")[1]))
    try:
        hub.hold(sys.stdin.readline().strip(), seconds=90)
        until(lambda: hub.state() == "connected", 90, "The helper did not reach Ubuntu through WSL's NAT connection.")
        for attempt in range(1, 6):
            print(f"round {attempt}: four 2 MiB requests with long replies in {load(hub, vendor):.1f} s", flush=True)
        code = ".".join(hub.code)
        for _ in range(10):
            ended = threading.Event()
            threading.Thread(target=interrupted, args=(hub, vendor, ended)).start()
            until(lambda: hub.active)
            time.sleep(.3)
            hub.release()
            assert ended.wait(10), "A reply outlived the restart."
            hub.hold(code)
            until(lambda: hub.state() == "connected", 60, "The window did not reconnect without restarting WSL.")
        assert ask(hub, vendor, b"after")["size"] == 5
        print("PASS WSL NAT carried 20 full-size requests with long replies and ten restarts", flush=True)
    finally:
        hub.release()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--powershell", default="powershell.exe" if os.name == "nt" else os.environ.get("HCM_TEST_PWSH", "pwsh"))
    parser.add_argument("--port", type=int, default=12431)
    parser.add_argument("--hold", metavar="SERVER")
    args = parser.parse_args()
    if args.hold:
        hold(args.hold, args.port)
        raise SystemExit
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        check(args.powershell, args.port, Path(tmp).resolve())
