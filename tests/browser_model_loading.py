"""Real browser + HCM load and approval HTTP paths. Requires free loopback port 1234.

Only the temporary vendor, protected installation/status, terminal and Desktop are fixtures.
No installed service, sudo, model or network access required.
"""
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from hcm import managed_service, models
from hcm.server import LocalServer

os.environ["HCM_UI"] = "preserved"

MODEL = "qwen4-35b-a3b"
VENDOR = """
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import json, sys
model = sys.argv[1]
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        instances = [{"id":model, "config":{"context_length":262144}}] if Path("loaded").exists() else []
        row = {"type":"llm", "key":model, "loaded_instances":instances}
        data = {"models":[row]} if self.path == "/api/v1/models" else {"data":[{"id":model}]}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())
    def log_message(self, *args):
        pass
server = HTTPServer(("127.0.0.1", 1234), Handler)
print("ready", flush=True)
server.serve_forever()
"""
CLI = """#!/usr/bin/python3
import json, sys, time
from pathlib import Path
root = Path(__file__).parent
if sys.argv[1:] == ["daemon", "status", "--json"]:
    print(json.dumps(dict(status="running", isDaemon=True, pid=int((root/"pid").read_text()))))
elif sys.argv[1] == "load":
    with (root/"calls").open("a") as log:
        print(" ".join(sys.argv[1:]), file=log)
    if (root/"fail").exists():
        sys.exit(7)
    time.sleep(1)
    (root/"loaded").touch()
else:
    sys.exit(1)
"""
TERMINAL = """#!/usr/bin/python3
from pathlib import Path
import json, sys
record = Path(sys.argv[-2]) / ("privilege-" + sys.argv[-1] + ".json")
plan = json.loads(record.read_text())["plan"]
assert plan["operation"] == "model-bind" and plan["environment"] == "local"
assert "--local-only" in plan["actions"][0]
(record.parent/"approved").touch()
record.write_text(json.dumps(dict(status="verified", message="Approved")))
"""


def exercise(srv, state, folder, page, retry=False, cloud=False, approved=False, recovery=None):
    events, errors = [], []
    role = "cloud" if recovery == "cloud-desktop" else "local"
    if recovery:
        (folder/"loaded").touch()
    if approved or recovery:
        state.mkdir(exist_ok=True)
        (state/"approved").touch()
    before_review = ["stop"] if cloud else []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(10000)

    def route_api(route):
        request = route.request
        path = request.url.split("/api/")[1]
        if path == "overview":
            return route.fulfill(json={**route.fetch().json(), "managedDesktop": True, "clientIsolation": True,
                                       "desktopDisplay": "wayland", "managedServiceInstalled": True, "managedInstallation": "Installed",
                                       "serviceVersion": recovery if recovery in ("different", "incompatible") else "current"})
        if path.startswith("files/status?"):
            local = dict(environment="local", profiles=[], running=False, launchReason="Review the Local model connection.")
            if (state/"approved").exists():
                local.update(modelConfigured=True, modelSource="llmster", model=MODEL, modelLocalOnly=True,
                             actionReference="f"*64, launchReason="",
                             launchAttempt=str(events.count("launch")),
                             launchFailure="Model inventory unavailable. Check again." if events[-1:] == ["failed"] else "",
                             running=role == "local" and "connected" in events,
                             gatewayReady=role == "local" and "connected" in events,
                             desktopConnected=role == "local" and events[-1:] == ["connected"])
            if recovery == "reconnect":
                local.update(reconnectRequired=True, launchFailure="The model server restarted. Reconnect the model.")
            if recovery == "pending":
                local.update(restartReuse="pending", running=True)
            remote = dict(environment="cloud", profiles=[], stopReference="e"*64, running=cloud and "stop" not in events)
            if role == "cloud":
                remote.update(actionReference="f"*64, running="connected" in events, gatewayReady="connected" in events,
                              desktopConnected=events[-1:] == ["connected"])
            return route.fulfill(json=dict(reference="c"*64, modelReference="d"*64, environments=[local, remote]))
        if path == "managed/desktop/stop":
            assert request.post_data_json == {"environment": "cloud", "reference": "e"*64}
            assert cloud and (folder/"loaded").exists() and not events
            events.append("stop")
            return route.fulfill(json={"status": "stopped"})
        if path == "managed/desktop":
            assert (state/"approved").exists()
            assert request.post_data_json == {"environment": role, "actionReference": "f"*64}
            events.append("launch")
            return route.fulfill(json={"status": "launching"})
        if path == "managed/desktop/" + role:
            if events[-1:] == ["closed"]:
                return route.fulfill(json={"status": "closed"})
            if approved and events == ["launch"]:
                events.append("failed")
                return route.fulfill(json={"status": "failed"})
            if events[-1:] == ["launch"]:
                events.append("connected")
            return route.fulfill(json={"status": "connected"})
        if path == "managed/apply":
            assert request.post_data_json["confirmation"] == "local-only"
            events.append("approve")
        if path == "managed/plan":
            assert (folder/"loaded").exists()
            events.append("review")
        route.continue_()

    page.route("**/api/**", route_api)
    button = lambda name: page.get_by_role("button", name=name, exact=True)
    card = page.locator(".hc-role-" + role)
    try:
        page.goto("http://" + srv.authority + "/#" + srv.token)
        button("Agents").click()
        if recovery:
            if recovery == "reconnect":
                card.get_by_role("button", name="Reconnect model", exact=True).click()
                expect(button("Approve access and launch")).to_be_enabled()
                button("Cancel").click()
                assert events == ["review"]
            else:
                if recovery == "pending":
                    expect(card).to_contain_text("Restart reuse pending")
                    expect(card).not_to_contain_text("Launch blocked")
                    launch = "Open Local Hermes"
                else:
                    expect(button("Go to Managed Hermes")).to_have_count(int(recovery == "different"))
                    if recovery == "incompatible":
                        expect(card).to_contain_text("newer or incompatible")
                    launch = "Launch Cloud Hermes" if role == "cloud" else "Launch Local Hermes"
                card.get_by_role("button", name=launch, exact=True).click()
                expect(card).to_contain_text("Already open")
                assert events == ["launch", "connected"]
                if recovery in ("pending", "cloud-desktop"):
                    events.append("closed")
                    if role == "cloud":
                        page.evaluate("window.dispatchEvent(new Event('focus'))")
                    reopen = card.get_by_role("button", name="Reopen Desktop", exact=True)
                    expect(reopen).to_be_enabled(timeout=2000 if role == "cloud" else 6000)
                    expect(card).to_contain_text("Running")
                    reopen.click()
                    expect(card).to_contain_text("Already open")
                    assert events == ["launch", "connected", "closed", "launch", "connected"]
            assert not errors, errors
            print("PASS recovery", recovery, events)
            return
        expect(card).to_contain_text("262,144 tokens")
        expect(card).to_contain_text(MODEL)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if retry:
            card.get_by_text("Review source", exact=True).click()
            button("Review model loading").click()
            expect(button("Load saved model")).to_be_enabled()
            button("Cancel").click()
            assert not (folder/"calls").exists()
            card.get_by_text("Review source", exact=True).click()
            button("Review model loading").click()
            (folder/"fail").touch()
            button("Load saved model").click()
            expect(page.get_by_role("status").filter(has_text="exited with status 7")).to_be_visible()
            page.context.grant_permissions(["clipboard-read", "clipboard-write"])
            button("Copy error details").click()
            expect(page.get_by_text("Copied", exact=True)).to_be_visible()
            assert "exited with status 7" in page.evaluate("navigator.clipboard.readText()")
            assert not events
            (folder/"fail").unlink()
            button("Retry loading").click()
        else:
            card.get_by_text("Load saved model", exact=True).click()
        expect(page.get_by_role("heading", name="Loading saved model")).to_be_visible()
        if approved:
            button("Launch Local Hermes").click()
            expect(card).to_contain_text("Model inventory unavailable.")
            button("Launch Local Hermes").click()
            expect(card).to_contain_text("Already open")
            assert events == ["launch", "failed", "launch", "connected"], events
            assert not errors, errors
            print("PASS approved reload, specific refusal and retry", events)
            return
        if cloud:
            button("Review stopping Cloud").click()
            button("Cancel").click()
            assert not events
            button("Review stopping Cloud").click()
            button("Confirm stop").click()
            button("Review model access").click()
        expect(button("Approve access and launch")).to_be_enabled(timeout=15000)
        expect(button("Approve local-only access")).to_be_enabled()
        assert events == before_review + ["review"]
        assert (folder/"calls").read_text().splitlines() == [
            f"load {MODEL} --identifier {MODEL} --context-length 262144 --gpu max --yes"] * (2 if retry else 1)
        if retry:
            button("Approve local-only access").click()
            expect(card).to_contain_text("Model access approved")
            assert events == ["review", "approve"]
            button("Launch Local Hermes").click()
        else:
            button("Approve access and launch").click()
        expect(card).to_contain_text("Already open", timeout=15000)
        assert events == before_review + ["review", "approve", "launch", "connected"], events
        assert not errors, errors
        print("PASS", "Source cancel, failure, retry, separate approval" if retry else "Reviewed Cloud stop" if cloud else "Two-click Local launch", events)
    except Exception:
        print(page.locator("body").inner_text(), errors, events)
        raise


with TemporaryDirectory() as directory, sync_playwright() as pw:
    home = Path(directory)
    unit = home / "installed.service"
    unit.write_text(managed_service.UNIT)
    state = home / "state"
    folder = home / ".lmstudio/bin"
    folder.mkdir(parents=True)
    for name, script in (("lms", CLI), ("terminal", TERMINAL)):
        (folder/name).write_text(script)
        (folder/name).chmod(0o700)
    binary = folder / "llmster"
    shutil.copyfile(sys.executable, binary)
    binary.chmod(0o700)
    user = list(pwd.getpwuid(os.getuid()))
    user[5] = directory
    with subprocess.Popen([binary, "-c", VENDOR, MODEL], stdout=subprocess.PIPE, cwd=folder,
                          env={**os.environ, "PYTHONHOME": sys.base_prefix}) as vendor:
        try:
            assert vendor.stdout.readline() == b"ready\n", "Requires free port 1234"
            (folder/"pid").write_text(str(vendor.pid))
            with LocalServer(home, state, "Ubuntu") as srv, patch("pwd.getpwuid", return_value=pwd.struct_passwd(user)), \
                    patch.object(managed_service, "CODE", Path.cwd()), patch.object(managed_service, "UNIT_PATH", unit), patch("hcm.server.sudo_terminal", return_value=str(folder/"terminal")):
                models.write_record(state/"model-source.json", dict(source="native", model=MODEL, context=262144, gpu="max"))
                Thread(target=srv.serve_forever, daemon=True).start()
                browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
                try:
                    for recovery in ("incompatible", "different", "pending", "cloud-desktop", "reconnect"):
                        page = browser.new_page(viewport={"width": 390, "height": 844})
                        exercise(srv, state, folder, page, recovery=recovery)
                        page.close()
                        (folder/"loaded").unlink()
                        (state/"approved").unlink()
                    for scenario in ({"approved": True}, {"cloud": True}, {"retry": True}, {}):
                        page = browser.new_page(viewport={"width": 390 if not scenario else 1280, "height": 844})
                        exercise(srv, state, folder, page, **scenario)
                        page.close()
                        for marker in (folder/"loaded", folder/"calls", state/"approved"):
                            marker.unlink()
                    assert models.listener_identity(home)[0] == str(vendor.pid)
                    assert not (state/"model-daemon.json").exists()
                finally:
                    browser.close()
                    srv.shutdown()
        finally:
            vendor.terminate()
