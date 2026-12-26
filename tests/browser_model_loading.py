"""Exercise authenticated LM Studio review, reconnect and Desktop recovery in the preserved UI."""
import io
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
TERMINAL = """#!/usr/bin/python3
from pathlib import Path
import json, sys
record = Path(sys.argv[-2]) / ("privilege-" + sys.argv[-1] + ".json")
plan = json.loads(record.read_text())["plan"]
assert plan["operation"] == "assign-servers" and plan["assignments"] == {"hcm-"+"e"*16: "local"}
assert "--assignments" in plan["actions"][0] and "--local-only" not in plan["actions"][0]
(record.parent/"approved").touch()
record.write_text(json.dumps(dict(status="verified", message="Approved")))
"""


def exercise(srv, state, folder, page, retry=False, cloud=False, approved=False, recovery=None):
    events, errors = [], []
    role = "cloud" if recovery == "cloud-desktop" else "local"
    if approved or recovery:
        state.mkdir(exist_ok=True)
        (state/"approved").touch()
    before_review = ["stop"] if cloud else []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(10000)

    key = "hcm-" + "e"*16
    def evidence():
        saved = (state / "approved").exists() and recovery != "reconnect"
        return dict(reference="c"*64, serverReview="d"*64, localServers=[
            dict(id=key, role="local" if saved else "neither", product="LM Studio", port=1234, listening=True)])

    def protected_status(*args):
        result = io.StringIO(json.dumps(dict(evidence(), environments=[
            dict(environment="local", running=False), dict(environment="cloud", running=cloud and "stop" not in events)])))
        result.status = 200
        return result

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
                local.update(modelConfigured=True, modelSource="servers", model="",
                             actionReference="f"*64, launchReason="",
                             launchAttempt=str(events.count("launch")),
                             launchFailure="Model inventory unavailable. Check again." if events[-1:] == ["failed"] else "",
                             running=role == "local" and "connected" in events,
                             gatewayReady=role == "local" and "connected" in events,
                             desktopConnected=role == "local" and events[-1:] == ["connected"])
            if recovery == "reconnect":
                local.update(reconnectRequired=True, launchFailure="The model server restarted. Reconnect the model.")
            remote = dict(environment="cloud", profiles=[], stopReference="e"*64, running=cloud and "stop" not in events)
            if role == "cloud":
                remote.update(actionReference="f"*64, running="connected" in events, gatewayReady="connected" in events,
                              desktopConnected=events[-1:] == ["connected"])
            return route.fulfill(json=dict(evidence(), environments=[local, remote]))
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
            assert request.post_data_json.get("confirmation") != "local-only"
            events.append("approve")
        if path == "managed/plan":
            assert (folder/"loaded").exists()
            events.append("review")
        route.continue_()

    page.route("**/api/**", route_api)
    client = patch("hcm.managed_files.FileClient.request", side_effect=protected_status)
    client.start()
    button = lambda name: page.get_by_role("button", name=name, exact=True)
    card = page.locator(".hc-role-" + role)
    try:
        page.goto("http://" + srv.authority + "/#" + srv.token)
        button("Agents").click()
        if recovery:
            if recovery == "reconnect":
                card.get_by_role("button", name="Configure Local Providers", exact=True).click()
                button("Choose Local").click()
                button("Review assignments").click()
                expect(button("Confirm")).to_be_enabled()
                button("Cancel").click()
                assert events == ["review"]
            else:
                if recovery in ("different", "incompatible"):
                    expect(button("Launch Local Hermes")).to_have_count(0)
                    assert not events
                    return
                launch = "Launch Cloud Hermes" if role == "cloud" else "Launch Local Hermes"
                card.get_by_role("button", name=launch, exact=True).click()
                expect(card).to_contain_text("Already open")
                assert events == ["launch", "connected"]
                if recovery in ("cloud-desktop",):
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
        expect(card.get_by_role("button", name="Load saved model")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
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
            button("Stop Cloud Hermes").click()
            button("Cancel").click()
            assert not events
            button("Stop Cloud Hermes").click()
            button("Confirm stop").click()
        card.get_by_role("button", name="Configure Local Providers", exact=True).click()
        expect(button("Choose Cloud")).to_have_count(0)
        button("Choose Local").click()
        button("Review assignments").click()
        expect(button("Confirm")).to_be_enabled()
        assert events == before_review + ["review"]
        button("Confirm").click()
        button("Back to Local Hermes").click()
        expect(card).to_contain_text("Local servers")
        button("Launch Local Hermes").click()
        expect(card).to_contain_text("Already open", timeout=15000)
        assert events == before_review + ["review", "approve", "launch", "connected"], events
        assert not errors, errors
        print("PASS LM Studio review and launch", events)
    except Exception:
        print(page.locator("body").inner_text(), errors, events)
        raise
    finally:
        client.stop()


with TemporaryDirectory() as directory, sync_playwright() as pw:
    home = Path(directory)
    unit = home / "installed.service"
    unit.write_text(managed_service.UNIT)
    state = home / "state"
    folder = home / ".lmstudio/bin"
    folder.mkdir(parents=True)
    for name, script in (("terminal", TERMINAL),):
        (folder/name).write_text(script)
        (folder/name).chmod(0o700)
    binary = folder / "lm-studio"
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
                    patch.object(managed_service, "CODE", Path(managed_service.__file__).resolve().parents[1]), patch.object(managed_service, "UNIT_PATH", unit), patch("hcm.server.sudo_terminal", return_value=str(folder/"terminal")):
                state.mkdir(exist_ok=True)
                (state / "model-source.json").write_text(json.dumps(dict(source="native", model=MODEL)))
                (folder/"loaded").touch()
                Thread(target=srv.serve_forever, daemon=True).start()
                browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
                try:
                    for recovery in ("incompatible", "different", "cloud-desktop", "reconnect"):
                        page = browser.new_page(viewport={"width": 390, "height": 844})
                        exercise(srv, state, folder, page, recovery=recovery)
                        page.close()
                        (state/"approved").unlink()
                    for scenario in ({"approved": True}, {"cloud": True}, {}):
                        page = browser.new_page(viewport={"width": 390 if not scenario else 1280, "height": 844})
                        exercise(srv, state, folder, page, **scenario)
                        page.close()
                        (state/"approved").unlink()
                    assert vendor.poll() is None
                    assert not (folder/"calls").exists()
                    assert not (state/"model-daemon.json").exists()
                finally:
                    browser.close()
                    srv.shutdown()
        finally:
            vendor.terminate()
