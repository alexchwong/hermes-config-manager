"""Disposable browser contracts for the three-tab entry. No privileged execution."""

import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from hcm import managed_service, server

REF = "a" * 64
OTHER = "b" * 64
NEW = "Newer version available"


class Screen:
    def __init__(self, browser, app):
        self.app = app
        self.page = browser.new_page(viewport={"width": 1340, "height": 760})
        self.page.set_default_timeout(3500)
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.calls = []
        self.rows = [
            dict(
                environment=r,
                running=False,
                paused=False,
                actionReference=REF,
                launchReason="",
                activeWorkers=0,
            )
            for r in ("cloud", "local")
        ]
        self.status = dict(
            checkedAt=1,
            reference=REF,
            environments=self.rows,
            capabilities=["keep-data-v1"],
            uninstall={"reference": OTHER},
        )
        self.overview = dict(
            managedServiceInstalled=True,
            managedInstallation="Installed",
            serviceVersion="current",
            managedDesktop=True,
            desktopPackageStatus="installed",
            desktopVersion="1",
            appVersion="0.1.0-dev",
            platform="Native Ubuntu",
            clientIsolation=True,
        )
        self.values = {
            "overview": self.overview,
            "workflow/result": {"status": "idle"},
            "workflow/cancel": {"status": "cancelled"},
            "managed/result": {"status": "verified"},
            "managed/apply": {"status": "pending"},
            "desktop/apply": {"status": "pending"},
            "desktop/result": {"status": "verified"},
        }
        self.feeds = {
            "hcm": {"status": "Unavailable", "latest": None},
            "desktop-linux": {"status": "Official Linux release metadata unavailable.", "latest": None},
        }
        self.page.route("**/api/**", self.route)

    def route(self, route):
        req = route.request
        path = urlsplit(req.url).path[5:]
        body = req.post_data_json if req.post_data else None
        if body is not None:
            self.calls.append((path, body))
        value = self.values.get(path, {})
        if path == "versions/check":
            value = self.feeds.get(body["app"], {})
        if path == "files/status":
            value = self.values.get("safe", self.status) if "store=safe" in req.url else self.status
        if callable(value):
            return value(route, body)
        if path == "managed/plan" and not value:
            value = dict(kind="managed", code="synthetic", **body)
        route.fulfill(json=value)

    def open(self):
        self.page.goto("about:blank")
        self.page.goto("http://" + self.app.authority + "/#" + self.app.token)
        self.page.wait_for_timeout(220)
        assert not self.errors, self.errors

    def button(self, name):
        return self.page.get_by_role("button", name=name, exact=True)

    def click(self, name):
        self.button(name).first.click()
        self.page.wait_for_timeout(130)
        assert not self.errors, self.errors

    def see(self, text):
        expect(self.page.locator("body")).to_contain_text(text)

    def focus(self):
        self.page.evaluate("window.dispatchEvent(new Event('focus'))")
        self.page.wait_for_timeout(170)


def successor():
    return dict(
        stage="review",
        operation="upgrade",
        steps=[dict(kind="desktop", effect="Fresh step")],
        components={},
        code="fresh",
    )


def A1(t):
    t.values["workflow/result"] = successor()
    t.page.clock.install()
    t.open()
    t.see("Fresh step")
    t.focus()
    t.focus()
    assert t.calls == [("versions/check", {"app": app}) for app in ("hcm", "desktop-linux")]
    t.page.clock.fast_forward(601000)
    expect(t.button("Apply")).to_be_enabled()
    t.see("original review deadline")
    t.click("Cancel")
    assert t.calls[-1] == ("workflow/cancel", {"code": "fresh"})

    t.overview.update(managedInstallation="Incomplete", managedServiceInstalled=False)
    t.values["workflow/plan"] = dict(successor(), operation="setup", steps=[dict(kind="docker")])
    t.focus()
    t.click("Resume installation")
    t.page.clock.fast_forward(601000)
    expect(t.button("Apply")).to_be_disabled()
    t.click("Cancel")



def workflow_refusals(t):
    import time

    plan = successor()
    for name in ("workflow/result", "workflow/apply", "workflow/cancel"):
        t.values[name] = lambda route, body: route.continue_()
    for busy in (False, True):
        for action in ("Apply", "Cancel"):
            t.app.workflow = plan
            t.app.plans["workflow"] = (plan["code"], plan)
            t.app.managed_deadline = time.monotonic() + (600 if busy else -1)
            t.open()
            if busy:
                t.app.lock.acquire()
            try:
                t.click(action)
                if busy:
                    expect(t.page.get_by_role("dialog")).to_be_visible()
                    t.see("Another change is in progress")
                    assert "workflow" in t.app.plans
                else:
                    expect(t.page.get_by_role("dialog")).to_have_count(0)
                    t.see("Open a fresh review")
                    assert "workflow" not in t.app.plans
                assert "Unconfirmed result" not in t.page.locator("#outcome").inner_text()
                assert t.app.vendor_job is None
            finally:
                if busy:
                    t.app.lock.release()
            if busy:
                t.click("Cancel")
    t.app.workflow = {"status": "idle"}

def A2(t):
    t.values["workflow/result"] = successor()
    t.open()
    t.status["reference"] = OTHER
    t.click("Apply")
    expect(t.button("Apply")).to_be_disabled()
    t.page.keyboard.press("Escape")
    expect(t.page.get_by_role("dialog")).to_have_count(0)
    assert not any(p.endswith("/apply") for p, b in t.calls)


def main():
    groups = {
        "foundation": ["A1", "A2", "deadlines", "loss", "workflow_refusals"],
        "managed": ["A3", "first_install", "setup_guards", "setup_successor", "A4", "A5", "phase3a", "A6", "offline_recovery", "A7", "permissions", "desktop", "handoff", "private_servers", "phase3b", "phase3c", "phase3d", "windows_helper"],
        "files": ["A8"],
        "storage": ["A9", "A10", "A11"],
        "package": ["A12"],
    }
    names = [n for arg in sys.argv[1:] for n in groups.get(arg, [arg])] or sum(groups.values(), [])
    with tempfile.TemporaryDirectory() as d, sync_playwright() as pw:
        home = Path(d)
        browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
        with server.LocalServer(home, home / "state", "Ubuntu test") as app:
            threading.Thread(target=app.serve_forever, daemon=True).start()
            for n in names:
                t = Screen(browser, app)
                globals()[n](t)
                assert not t.errors, t.errors
                t.page.close()
                print(n, "PASS", flush=True)
            app.shutdown()
        browser.close()


def A3(t):
    t.overview.update(managedInstallation="Incomplete", managedServiceInstalled=False)
    t.values["workflow/plan"] = dict(
        operation="setup", stage="review", steps=[{"kind": "docker"}, {"kind": "bubblewrap"}], code="setup"
    )
    t.open()
    for width in (420, 1340):
        t.page.set_viewport_size({"width": width, "height": 760})
        for theme in ("light", "dark"):
            t.page.emulate_media(color_scheme=theme)
            assert t.page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    expect(t.page.locator("nav button")).to_have_count(3)
    expect(t.button("Managed Hermes")).to_have_attribute("aria-current", "page")
    t.click("Resume installation")
    t.see("1. docker")
    t.see("2. bubblewrap")
    t.click("Cancel")
    # An existing installation without nftables keeps Local and offers the same reviewed setup.
    t.overview.update(managedInstallation="Installed", managedServiceInstalled=True, cloudFirewall=False)
    t.values["workflow/plan"] = dict(operation="setup", stage="review", steps=[{"kind": "nftables"}], code="setup")
    t.focus()
    t.see("Cloud Hermes needs Ubuntu's nftables package")
    t.click("Resume installation")
    t.see("1. nftables")
    t.click("Cancel")
    t.overview.update(managedInstallation="Incomplete", managedServiceInstalled=False, cloudFirewall=True)
    t.focus()
    t.values["workflow/plan"] = dict(operation="setup", stage="inspect", reason="Check Docker")
    t.click("Resume installation")
    t.see("Components → Docker")
    assert not any(p.endswith("/apply") for p, b in t.calls)


def first_install(t):
    """Exercise the real workflow planner, routes and executor without running host actions."""
    import json
    from types import SimpleNamespace
    from unittest.mock import patch
    from hcm import desktop_client, discovery, inventory, managed_service, privilege, versions

    state = t.app.workspace.state
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    label = "Set up Local and Cloud Hermes"
    dialog = t.page.get_by_role("dialog")
    for path in ("workflow/plan", "workflow/apply", "workflow/result", "managed/result"):
        t.values[path] = lambda route, body: route.continue_()

    nft = state / "nft"
    invoke = privilege.invoke

    def package_status(args, **kwargs):
        # The planner checks both the binary and its owning package.
        if args == [privilege.DPKG, "--show", "--showformat=${db:Status-Status}", "nftables"]:
            return SimpleNamespace(returncode=0, stdout="installed" if nft.exists() else "not-installed")
        return invoke(args, **kwargs)

    def terminal(args):
        target = state / ("privilege-" + args[-1] + ".json")
        step = json.loads(target.read_text())["plan"]
        op = step.get("operation", step["kind"])
        done.append(op)
        if op == "nftables":
            nft.touch(mode=0o700)
        result = {"status": "verified"}
        if op == "inspect-recovery":
            result.update(detailState=detail)
            if detail == "absent":
                result["recovery"] = {"state": "absent"}
        if op == "managed":
            t.overview.update(managedInstallation="Installed", managedServiceInstalled=True, serviceVersion="current")
        server.write_record(target, result)
        return SimpleNamespace(wait=lambda: 0, poll=lambda: 0)

    def desktop(state, step, target):
        done.append("desktop")
        receipt.update(status="installed", version="1")
        server.write_record(target, {"status": "verified"})

    with (
        patch.object(t.app, "workflow", {"status": "idle"}),
        patch.object(t.app, "popup", None),
        patch.object(t.app, "vendor_job", None),
        patch.object(server, "subprocess", SimpleNamespace(Popen=terminal, SubprocessError=RuntimeError, TimeoutExpired=TimeoutError)),
        patch.object(server, "sudo_terminal", return_value="fixture"),
        patch.object(server, "workflow_status", return_value=t.status),
        patch.object(inventory, "managed_installation", side_effect=lambda: t.overview["managedInstallation"]),
        patch.object(discovery, "docker_evidence", return_value={"socketState": "valid"}),
        patch.object(discovery, "docker_absence", side_effect=lambda _: "absent" if docker and not done else "present"),
        patch.object(server, "NFT", nft),
        patch.object(privilege, "invoke", side_effect=package_status),
        patch.object(desktop_client, "BWRAP", "/bin/true"),
        patch.object(desktop_client, "display_problem", return_value=None),
        patch.object(desktop_client, "installed_package_evidence", side_effect=lambda _: receipt.copy()),
        patch.object(desktop_client, "check_install_receipt"),
        patch.object(desktop_client, "install_package", side_effect=desktop),
        patch.object(desktop_client, "installed_version", return_value="1"),
        patch.object(managed_service, "service_version", return_value="current"),
        patch.object(versions, "linux_desktop_release", return_value={"version": "1"}),
    ):
        for docker, detail in ((True, "absent"), (False, "absent"), (False, "incomplete")):
            done, receipt = [], {"status": "absent"}
            t.calls.clear()
            t.app.workflow, t.app.popup = {"status": "idle"}, None
            t.overview.update(managedInstallation="Missing", managedServiceInstalled=False, serviceVersion=None,
                              desktopPackageStatus="absent", desktopVersion=None)
            t.open()
            t.see("bubblewrap")
            t.see("Xephyr")
            t.button(label).evaluate("b => { b.click(); b.click() }")
            t.focus()
            if detail == "incomplete":
                t.see("Incomplete setup")
                assert done == ["inspect-recovery"]
                t.open()
                expect(dialog).to_contain_text("Install Managed Hermes")
                t.focus()
                t.click("Cancel")
                assert done == ["inspect-recovery"]
            else:
                expect(t.page.locator("#outcome")).to_contain_text("Setup complete", timeout=12000)
                assert done == (["docker", "nftables"] if docker else []) + ["inspect-recovery", "managed", "desktop"]
            expect(dialog).to_have_count(0)
            applies = [body["code"] for path, body in t.calls if path == "workflow/apply"]
            assert len(set(applies)) == len(applies) == len(done) - int(docker)  # Docker and nftables share one review.


def setup_guards(t):
    label = "Set up Local and Cloud Hermes"
    t.overview.update(managedInstallation="Missing", managedServiceInstalled=False, serviceVersion=None,
                      desktopPackageStatus="absent", desktopVersion=None)
    plan = dict(operation="setup", installation="Missing", stage="review", code="fresh",
                steps=[dict(kind="managed")])
    t.values["workflow/plan"] = plan
    t.values["workflow/apply"] = {"status": "pending"}

    def applies():
        return [body for path, body in t.calls if path == "workflow/apply"]

    for state in ("backups-only", "removed", "incomplete"):
        t.values["managed/result"] = dict(status="verified", detailState=state,
                                          **{"backupSetup" if state == "backups-only" else "recovery": dict(state=state)})
        t.open()
        t.click(label)
        t.see("Setup stopped")
        assert not applies()

    t.values["workflow/plan"] = dict(plan, steps=[dict(kind="docker"), dict(kind="hcm")])
    t.open()
    t.click(label)
    t.see("Unexpected or repeated steps")
    assert not applies()

    t.values["workflow/plan"] = plan
    absent = dict(status="verified", detailState="absent", recovery=dict(state="absent"))

    def stale(route, body):
        t.overview["managedInstallation"] = "Incomplete"
        route.fulfill(json=absent)

    t.values["managed/result"] = stale
    t.open()
    t.click(label)
    t.see("Evidence changed or expired")
    assert not applies()
    t.overview["managedInstallation"] = "Missing"
    t.values["managed/result"] = absent
    t.open()
    t.values["workflow/result"] = dict(status="pending", current="Installing containers")
    t.click(label)
    t.see("Installing containers")
    t.open()
    t.see("Installing containers")
    t.values["workflow/result"] = dict(status="paused", next=plan)
    expect(t.page.get_by_role("dialog")).to_contain_text("Install Managed Hermes")
    t.focus()
    t.click("Cancel")
    assert applies() == [{"code": "fresh"}]

    t.values["workflow/result"] = {"status": "idle"}
    t.values["workflow/apply"] = lambda route, body: route.abort()
    t.open()
    t.click(label)
    t.see("Unconfirmed result")
    t.focus()
    assert applies() == [{"code": "fresh"}] * 2


def setup_successor(t):
    from types import SimpleNamespace
    from unittest.mock import patch

    from hcm import confinement, desktop_client, discovery, inventory

    for installation, detail in (
        ("Missing", "absent"),
        ("Incomplete", "incomplete"),
    ):
        t.overview.update(managedInstallation=installation, managedServiceInstalled=False, serviceVersion=None)
        terminal = SimpleNamespace(poll=lambda: 0)
        with (
            patch.object(inventory, "managed_installation", return_value=installation),
            patch.object(discovery, "docker_evidence", return_value={"socketState": "valid"}),
            patch.object(discovery, "docker_absence", return_value="present"),
            patch.object(server, "NFT", "/bin/true"),
            patch.object(desktop_client, "BWRAP", "/bin/true"),
            patch.object(desktop_client, "display_problem", return_value=None),
            patch.object(confinement, "private_text", return_value='{"status":"verified","detailState":"' + detail + '"}'),
            patch.object(t.app, "popup", None),
        ):
            initial = server.workflow_plan(t.app, "setup", "probe")
            t.app.popup = (terminal, None)
            successor_plan = server.workflow_plan(t.app, "setup", "probe")
        assert initial["steps"][0]["operation"] == "inspect-recovery"
        assert successor_plan["steps"][0]["kind"] == "managed"
        assert "operation" not in successor_plan["steps"][0]
        initial["code"] = "inspect"
        successor_plan["code"] = "install"
        t.values.update({"workflow/result": initial if installation == "Missing" else {"status": "idle"}, "workflow/plan": initial,
                         "workflow/apply": {"status": "pending"}})
        t.open()
        if installation == "Incomplete":
            t.click("Resume installation")
        dialog = t.page.get_by_role("dialog")
        if installation == "Missing":
            expect(dialog).to_contain_text("Not installed")
            expect(dialog).not_to_contain_text("Pinned, unchanged")
        t.values["workflow/result"] = {"status": "verified", "next": successor_plan}
        t.click("Apply")
        expect(dialog).to_contain_text("Install Managed Hermes")
        t.open()
        expect(dialog).to_contain_text("Install Managed Hermes")
        t.focus()
        expect(t.button("Apply")).to_be_enabled()
        t.click("Cancel")
    assert [body for path, body in t.calls if path == "workflow/apply"] == [{"code": "inspect"}] * 2


def A4(t):
    cloud, local = t.rows
    cloud["providerState"] = "absent"
    t.values["managed/desktop"] = {"status": "launching"}
    t.values["managed/desktop/cloud"] = {"status": "connected"}
    t.values["managed/desktop/local"] = {"status": "closed"}
    t.open()
    t.click("Start Cloud Hermes")
    assert t.calls[-1] == ("managed/desktop", {"environment": "cloud", "actionReference": REF})
    cloud.update(running=True, stopReference=OTHER)
    local.update(switchFrom="cloud", switchReference=OTHER)
    t.status["publication"] = dict(status="stale", lastVerified=1700000000)
    t.focus()
    t.click("Reopen Desktop")
    t.click("Start Local Hermes")
    t.see("0 active workers")
    t.see("Newer Cloud Library")
    t.see("Last verified")
    cloud["activeWorkers"] = 2
    t.click("Switch")
    expect(t.button("Switch")).to_be_disabled()
    t.click("Cancel")
    t.status.pop("publication")
    t.focus()
    t.click("Start Local Hermes")
    t.see("cannot confirm")
    t.click("Switch")
    assert t.calls[-1] == (
        "managed/desktop",
        dict(environment="local", actionReference=REF, switchReference=OTHER),
    )
    t.see("Desktop closed")
    def unavailable_overview(route, body):
        t.values["overview"] = t.overview
        route.fulfill(status=503, json={"error": "Read unavailable"})

    t.values["overview"] = unavailable_overview
    t.focus()
    expect(t.page.locator("#stale-status")).to_be_visible()
    expect(t.page.get_by_role("heading", name="Cloud Hermes")).to_be_visible()
    expect(t.page.get_by_role("heading", name="Local Hermes")).to_be_visible()
    expect(t.button("Stop Cloud Hermes")).to_have_count(0)
    t.focus()
    t.values["managed/desktop/stop"] = {"status": "stopped"}
    t.click("Stop Cloud Hermes")
    t.click("Stop")
    t.see("Stopping could not be confirmed")
    assert t.calls[-1] == ("managed/desktop/stop", dict(environment="cloud", reference=OTHER))

    t.status["folderIssue"] = True
    t.focus()
    t.click("Stop Cloud Hermes")
    cloud["stopReference"] = REF
    t.click("Stop")
    expect(t.button("Stop")).to_be_disabled()
    t.click("Cancel")

    def stop(route, body):
        cloud["running"] = False
        route.fulfill(json={"status": "stopped"})

    t.values["managed/desktop/stop"] = stop
    t.click("Stop Cloud Hermes")
    t.click("Stop")
    t.see("Cloud Hermes stopped.")
    assert t.calls[-1] == ("managed/desktop/stop", dict(environment="cloud", reference=REF))
    t.status.pop("folderIssue")

    cloud.update(running=False, switchFrom="local", switchReference=OTHER)
    local.clear()
    local.update(environment="local", running=True, actionReference=REF, stopReference=OTHER)
    t.focus()
    for answer in ("Cancel", "Switch"):
        t.click("Start Cloud Hermes")
        t.see("Active workers unknown")
        t.click(answer)
    assert [b for p, b in t.calls if p == "managed/desktop" and "switchReference" in b] == [
        dict(environment=r, actionReference=REF, switchReference=OTHER) for r in ("local", "cloud")
    ]


def handoff(t):
    t.feeds["hcm"] = dict(status="Update available", latest="2")
    t.values["workflow/plan"] = dict(
        operation="upgrade",
        code="old",
        stage="review",
        components={"hcm": {"eligible": True}},
        steps=[dict(kind="hcm", release={"version": "2"})],
    )
    t.values["workflow/apply"] = lambda route, body: route.abort()
    t.open()
    t.click("Upgrade Managed Hermes")
    t.see("same distro")
    t.click("Update HCM")
    t.see("Unconfirmed result")
    expect(t.page.locator("#outcome")).to_contain_text("Start menu")
    with server.LocalServer(t.app.workspace.home, t.app.workspace.state, "Ubuntu test") as app:
        threading.Thread(target=app.serve_forever, daemon=True).start()
        try:
            assert app.authority != t.app.authority
            fresh = Screen(t.page.context.browser, app)
            fresh.overview["appVersion"] = "2"
            fresh.values["workflow/result"] = dict(
                successor(),
                steps=[
                    dict(kind="managed", operation="update", effect="Service first"),
                    dict(kind="desktop", effect="Desktop second"),
                ],
            )
            fresh.open()
            dialog = fresh.page.get_by_role("dialog")
            expect(dialog).to_contain_text("Service first")
            assert dialog.inner_text().index("Service first") < dialog.inner_text().index("Desktop second")
            fresh.click("Cancel")
            assert [item for item in t.calls + fresh.calls if item[0].startswith("workflow/")] == [
                ("workflow/plan", {"operation": "upgrade"}),
                ("workflow/apply", {"code": "old"}),
                ("workflow/cancel", {"code": "fresh"}),
            ]
            fresh.page.close()
        finally:
            app.shutdown()


def A5(t):
    t.rows[0].update(
        providerState="invalid", providerReference=REF, onlineProviderSetup=True, actionReference=None
    )
    key = "hcm-" + "f" * 16
    t.status.update(serverReview=REF, localServers=[
        dict(id=key, port=1234, windows=True, listening=True, role="neither")])
    t.overview["platform"] = "Ubuntu WSL2"
    t.open()
    t.click("Providers")
    t.click("Fix Cloud settings offline")
    assert t.calls[-1][1] == dict(operation="cloud-provider", environment="cloud", reference=REF)
    t.click("Cancel")
    t.click("Sign in first")
    t.click("Apply")
    assert t.calls[-1][0] == "managed/plan"
    t.page.get_by_role("checkbox").check()
    t.click("Apply")
    assert t.calls[-1][1]["confirmation"] == "cloud-online"
    t.click("Check providers")
    t.click("Apply")
    t.see("No visible entries")
    t.click("Done")
    t.click("Configure Local Providers")
    for report in ("configured", "stale", None):
        t.values["inventory"] = {"windows": report}
        t.focus()
        t.see("default NAT networking")
        t.see("-WhatIf")
    expect(t.page.locator("input")).to_have_count(0)
    t.click("Choose Local")
    t.click("Review assignments")
    assert t.calls[-1][1]["assignments"] == {key: "local"}
    t.click("Cancel")


def phase3a(t):
    import io
    import json
    from unittest.mock import patch
    t.overview["platform"] = "Ubuntu WSL2"
    keys = ["hcm-" + letter * 16 for letter in "ab"]
    t.status.update(serverReview=REF, localServers=[
        dict(id=key, port=1234 + index, windows=bool(index), listening=True, role="neither")
        for index, key in enumerate(keys)])
    t.open()
    t.click("Configure Local Providers")
    for vendor in ("Linux", "Windows"):
        expect(t.button(f"Connect {vendor} llmster")).to_have_count(0)
        expect(t.button(f"Connect {vendor} LM Studio")).to_have_count(0)
    t.values["managed/plan"] = lambda route, body: route.continue_()
    with (patch.object(server, "sudo_terminal", return_value="/usr/bin/xterm"),
          patch.object(t.app, "platform", "Ubuntu WSL2"),
          patch("hcm.managed_service.service_version", return_value="current"),
          patch("hcm.managed_files.FileClient.request") as request):
        for index, key in enumerate(keys):
            response = io.StringIO(json.dumps(t.status))
            response.status = 200
            request.return_value = response
            t.button("Choose Local").nth(index).click()
            t.click("Review assignments")
            plan = t.app.plans["managed"][1]
            assert plan["operation"] == "assign-servers" and plan["assignments"] == {key: "local"}
            assert "--local-only" not in plan["actions"][0]
            t.click("Cancel")
            t.click("Discard changes")
    assert not any(path.endswith("/apply") for path, _ in t.calls)


def refuse(route, body):
    route.fulfill(status=409, json={"error": "Access denied"})


def A6(t):
    t.overview["serviceVersion"] = "different"
    t.values["workflow/plan"] = refuse
    for fault in (
        {"reference": OTHER},
        {"checkedAt": None},
        {"folderIssue": True},
        {"environments": []},
        {"environments": [t.rows[0], dict(t.rows[1], paused=True)]},
    ):
        # Start with a clean notice so a previous refusal cannot satisfy
        # the assertion while the next comparison is still in flight.
        t.open()
        t.click("Upgrade Managed Hermes")
        t.values["safe"] = {**t.status, **fault}
        t.click("Review service update")
        t.see("Evidence changed")
        t.values.pop("safe")
    assert not any(p == "managed/plan" for p, b in t.calls)
    t.click("Review service update")
    expect(t.button("Apply").first).to_be_visible()
    assert t.calls[-1] == ("managed/plan", dict(operation="update", reference=REF))
    t.click("Apply")
    t.feeds["hcm"] = dict(status="Update available", latest="2")
    t.click("Check again")
    t.click("Upgrade Managed Hermes")
    t.see("chmod go-w")
    expect(t.button("Review service update")).to_have_count(0)
    t.values["workflow/plan"] = dict(
        operation="upgrade",
        code="first",
        stage="review",
        components={"hcm": {"eligible": True}},
        steps=[{"kind": "hcm", "release": {"version": "2"}}],
    )
    t.click("Upgrade Managed Hermes")
    t.see("new address")
    t.click("Cancel")
    for installation, compatibility in (("Installed", "incompatible"), ("Missing", None)):
        t.overview.update(managedInstallation=installation, serviceVersion=compatibility,
                          managedServiceInstalled=installation == "Installed")
        t.focus()
        t.click("Upgrade Managed Hermes")
        expect(t.button("Update HCM")).to_be_visible()
        t.click("Cancel")
    t.overview.update(managedInstallation="Installed", serviceVersion="different", managedServiceInstalled=True)
    t.feeds["hcm"] = {"status": "No update available", "latest": "1"}
    t.click("Check again")
    t.values["workflow/plan"] = dict(
        successor(), steps=[dict(kind="managed", operation="update"), dict(kind="desktop")],
        components={"service": {"installed": "different", "available": REF, "eligible": True},
                    "agent": {"installed": "0.15.0", "available": "0.16.0", "eligible": False,
                              "reason": "Pinned runtime is unchanged."}})
    t.click("Upgrade Managed Hermes")
    t.see("0.15.0 · Pinned, unchanged · Upstream 0.16.0")
    expect(t.page.get_by_role("dialog")).not_to_contain_text(REF)
    t.click("Cancel")
    for message, destination in (
        ("Restart was not verified. Rescan Agents and review the current environment before retrying.", "Use Managed Hermes"),
        ("Official Desktop installed. Open Agents to connect it to a managed gateway.", "Use Managed Hermes"),
        ("Local model access or policy could not be verified. Review source and Checks.", "Use Managed Hermes"),
        ("Another message naming Agents.", "Use Managed Hermes"),
        ("The protected runtime could not start. Review the environment in Checks.", "Check recovery records"),
        ("The protected gateway failed to start. Review Checks and reopen Desktop.", "Check recovery records"),
        ("Cloud settings changed. Review the provider in Agents.", "Cloud Hermes → Providers"),
        ("The running role changed. Rescan Agents before confirming Stop.", "Check again"),
        ("The protected service and stored data are verified. Launch each gateway from Agents when needed.",
         "gateway launch controls in Managed Hermes"),
    ):
        t.rows[0]["launchFailure"] = message
        t.focus()
        t.see(message)
        t.see(message + " " + destination if destination == "Use Managed Hermes" else destination)
    t.status.update(folderIssue=True, folderRecovery="The profile folder assignment is unresolved. Review the original profile assignment in Agents.")
    t.focus()
    t.see("Agents → Manage → Profiles and access")
    t.see("HCM_UI=preserved")
    t.status.update(incident=REF)
    t.focus()
    expect(t.button("Start Cloud Hermes")).to_have_count(0)
    t.click("Review incident")
    t.page.locator("dialog input").fill("MIGRATE")
    t.focus()
    t.click("Apply")
    expect(t.page.locator("dialog input")).to_have_value("MIGRATE")
    t.page.locator("dialog input").fill("REVIEWED")
    t.click("Apply")
    assert t.calls[-1][1]["confirmation"] == "REVIEWED"


def inspect(t, state, **extra):
    result = dict(status="verified", detailState=state)
    result["backupSetup" if state == "backups-only" else "recovery"] = dict(state=state, **extra)
    t.values["managed/result"] = result
    t.click("Check recovery records")
    t.click("Apply")


def offline_recovery(t):
    unavailable = {"error": "Protected status unavailable"}
    cases = (
        ("update", {"reference": REF}, "Recover update", {"operation": "recover-update", "reference": REF}, "Apply"),
        ("maintenance", {}, "Review transaction recovery", {"operation": "recover-transaction"}, "Apply"),
        ("maintenance", {"resume": "cloud-settings-recover", "reference": REF}, "Recover Cloud settings",
         {"operation": "cloud-settings-recover", "environment": "cloud", "reference": REF}, "Apply"),
        ("maintenance", {"resume": "portable-recover"}, "Recover portable operation",
         {"operation": "portable-recover"}, "Apply"),
        ("maintenance", {"resume": "delete-backups", "selection": None}, "Delete all backups",
         {"operation": "delete-backups"}, "Delete all backups"),
        ("legacy-removing", {"mode": "keep", "reference": REF}, "Resume removal",
         {"operation": "resume-removal", "reference": REF, "removalMode": "keep"}, "Apply"),
    )
    dialog = t.page.get_by_role("dialog")
    healthy = t.status
    for flag in ("paused", "folderIssue", "updateCleanup", "updateVerification"):
        t.status = dict(healthy)
        if flag == "paused":
            t.status["environments"] = [dict(t.rows[0], paused=True, pausedWriterReference=REF), t.rows[1]]
        else:
            t.status[flag] = True
        t.open()
        original = t.status
        warning = {"paused": "Recover cloud writer", "folderIssue": "Review folder assignments"}.get(
            flag, "Unfinished or unconfirmed work")
        t.see(warning)
        t.status = unavailable
        t.focus()
        for state, record, label, body, _ in cases + (
            ("maintenance", {"resume": "portable-restore"}, "Restore from ZIP", {"operation": "portable-restore"}, None),
            ("maintenance", {"resume": "delete-backup", "selection": SECOND}, "Delete",
             {"operation": "delete-backup", "backup": SECOND}, None),
            ("maintenance", {"resume": "delete-retained", "selection": None}, "Delete retained data",
             {"operation": "delete-retained"}, None),
            ("maintenance", {"resume": "delete-all", "selection": None}, "Delete all managed data",
             {"operation": "delete-all"}, None),
            ("installed", {}, "Repair Managed Hermes", {"operation": "repair-service"}, None),
        ):
            inspect(t, state, **record)
            t.click(label)
            expect(dialog).to_be_visible()
            assert t.calls[-1] == ("managed/plan", body), t.calls[-1]
            t.click("Cancel")
        t.status = original
        t.focus()
        t.see(warning)
        expect(t.button("Repair Managed Hermes")).to_have_count(0)
    for after_good_read in (False, True):
        t.status = healthy if after_good_read else unavailable
        t.open()
        if after_good_read:
            # An ordinary removal review cannot use the cached protected status.
            t.click("Remove Managed Hermes")
            t.status = unavailable
            t.focus()
            expect(dialog.get_by_role("button", name="Remove Hermes", exact=True)).to_be_disabled()
            t.click("Cancel")
        expect(t.button("Recover update")).to_have_count(0)
        expect(t.button("Repair Managed Hermes")).to_have_count(0)
        for state, record, label, body, confirm in cases:
            inspect(t, state, **record)
            t.click(label)
            expect(dialog).to_be_visible()
            assert t.calls[-1] == ("managed/plan", body)
            t.values["managed/result"] = {"status": "verified"}
            dialog.get_by_role("button", name=confirm, exact=True).click()
            expect(dialog).to_have_count(0)
            assert t.calls[-1] == ("managed/apply", {"code": "synthetic"})
            # The dialog closes on submission. Wait for the verified result
            # to clear the previous recovery action before the next review.
            expect(t.button(label)).to_have_count(0)
        inspect(t, "installed")
        t.click("Repair Managed Hermes")
        assert t.calls[-1] == ("managed/plan", {"operation": "repair-service"})
        t.overview["appVersion"] += "-replacement"
        t.focus()
        expect(dialog.get_by_role("button", name="Apply")).to_be_disabled()
        t.click("Cancel")
        inspect(t, "installed")
        t.click("Repair Managed Hermes")
        t.values["managed/result"] = {"status": "verified"}
        t.click("Apply")
        t.click("Storage & Backups")
        t.click("Check storage")
        assert t.calls[-1] == ("managed/plan", {"operation": "inspect-storage"})
        t.values["managed/result"] = {"status": "verified", "storage": inventory()}
        t.click("Apply")
        expect(dialog).to_have_count(0)
        expect(t.button("Delete all backups")).to_have_count(0)


def A7(t):
    t.open()
    t.click("Remove Managed Hermes")
    assert t.calls[-1] == (
        "managed/plan",
        dict(operation="remove-managed", removalMode="keep", reference=OTHER),
    )
    t.see("Kanban dispatch")
    expect(t.button("Remove Hermes")).to_have_class("hc-btn hc-danger")
    t.status["capabilities"] = ["uninstall-v1"]
    t.click("Remove Hermes")
    expect(t.button("Remove Hermes")).to_be_disabled()
    t.click("Cancel")
    t.overview.update(
        managedInstallation="Missing",
        managedServiceInstalled=False,
        managedRetained="retained",
        desktopPackageStatus="absent",
    )
    t.focus()
    inspect(t, "legacy-removed", mode="keep", reference=REF)
    t.click("Reinstall Hermes with retained data")
    assert t.calls[-1][1] == dict(operation="reinstall", choice="reuse", reference=REF)
    t.click("Cancel")
    inspect(t, "legacy-removed", mode="keep", phase="reinstalling", reference=OTHER)
    t.click("Resume reinstallation")
    expect(t.page.get_by_role("dialog")).to_be_visible()
    assert t.calls[-1][1] == dict(operation="reinstall", choice="reuse", reference=OTHER)
    t.overview["desktopPackageStatus"] = "unverified"
    t.focus()
    expect(t.button("Apply")).to_be_disabled()
    t.click("Cancel")
    t.overview["desktopPackageStatus"] = "absent"
    t.focus()
    inspect(t, "legacy-removed", mode="keep", phase="reinstalling", reference=OTHER)
    expect(t.button("Restore from ZIP")).to_have_count(0)
    for mode in ("backup", "delete"):
        for state, fields in (
            ("removing", {}),
            ("unstarted", {}),
            ("removed", {"clientPending": True}),
            ("removed", {"reinstallChoice": "archive"}),
        ):
            inspect(t, state, mode=mode, reference=REF, **fields)
            expect(t.button("Start fresh")).to_have_count(0)
        inspect(t, "removed", mode=mode, reference=OTHER, archives=[{"compatible": True}])
        t.see("Compatible uninstall ZIPs")
        t.click("Start fresh")
        assert t.calls[-1][1] == dict(operation="reinstall", choice="fresh", reference=OTHER)
        t.click("Cancel")
    assert not any(p == "managed/confirm-delete" for p, b in t.calls)


def A8(t):
    from contextlib import closing

    import browser_files as files

    message = "The protected file service is unavailable. Check service setup in Agents, then reopen the store."
    t.page.route("**/api/files/list?*", lambda route: route.fulfill(status=503, json={"error": message}))
    t.open()
    t.click("File System")
    t.see(message)
    t.see("Use Managed Hermes → Check recovery records, then reopen File System.")
    message = "Refresh the folder and archives before retrying. Check Agents for writer or service recovery."
    t.open()
    t.click("File System")
    t.see(message + " Use Managed Hermes")
    browser = t.page.context.browser
    files.files_label = "File System"
    try:
        for width in (1340, 420):
            for case in (
                files.exercise,
                files.queue,
                files.stale_upload,
                files.folder_lifecycle,
                files.direct_upload,
                files.queued_download,
                files.interrupted_move,
                files.selection_actions,
            ):
                with (
                    tempfile.TemporaryDirectory() as directory,
                    closing(files.FilesFixture(Path(directory))) as fixture,
                ):
                    case(browser, fixture, width)
    finally:
        files.files_label = "File Browser"


ID = "1" * 32
SECOND = "2" * 32


def inventory(detail="installed"):
    return dict(
        detailState=detail,
        logicalBytes=1234,
        sharedBytes=44,
        lowerBound=False,
        incomplete=[],
        categories={"cloud-home": 1200, "olderGenerations": 34},
        locations={},
        privateArchives={"safe": {"bytes": 21, "count": 1}},
        backupLocation="/protected/backups",
        backups=[
            dict(id=i, kind="portable", created=1700000000, size=25, digest=REF, compatible=True)
            for i in (ID, SECOND)
        ],
        actions=[
            "portable-create",
            "portable-export",
            "portable-inspect",
            "delete-backup",
            "delete-backups",
            "delete-retained",
            "delete-all",
        ],
    )


def scan(t, s):
    t.values["managed/result"] = dict(status="verified", storage=s)
    t.click("Check storage")
    t.click("Apply")
    t.page.locator("dialog").wait_for(state="detached")


def A9(t):
    t.open()
    t.click("Storage & Backups")
    assert not any(p.endswith("plan") for p, b in t.calls)
    s = inventory()
    scan(t, s)
    t.see("1.2 KB")
    t.see("21 bytes")
    t.click("Create backup")
    t.see("This ZIP is unencrypted")
    t.click("Cancel")
    s["backups"].reverse()
    scan(t, s)
    t.click("Export a copy")
    t.see("CONTROLS")
    assert t.calls[-1][1] == dict(operation="portable-export", backup=SECOND)
    t.values["managed/result"] = dict(
        status="verified", portable=dict(id=SECOND, size=12, digest=REF, exported=True)
    )
    t.click("Apply")
    t.see("Private copy verified")
    scan(t, dict(s, lowerBound=True, incomplete=["unknown"]))
    expect(t.button("Delete")).to_have_count(0)
    expect(t.button("Restore")).to_have_count(0)
    t.see("Lower bound")


def A10(t):
    t.open()
    t.click("Storage & Backups")
    scan(t, inventory())
    t.click("Restore")
    assert t.calls[-1][1] == dict(operation="portable-restore", backup=ID)
    t.see("Cloud may need fresh sign-in")
    t.see("Kanban dispatch resets")
    t.page.keyboard.press("Escape")
    t.click("Restore from ZIP")
    assert t.calls[-1][1] == dict(operation="portable-restore")
    expect(t.page.locator("dialog input")).to_have_count(0)
    t.values["managed/result"] = dict(status="verified")
    t.click("Apply")
    t.see("Both gateways stopped")
    t.see("paused schedules")
    t.click("Managed Hermes")
    for op, label in (
        ("portable-restore", "Restore from ZIP"),
        ("portable-recover", "Recover portable operation"),
    ):
        inspect(t, "maintenance", resume=op, phase="preparing")
        t.click(label)
        t.see("same ZIP")
        assert t.calls[-1][1] == dict(operation=op)
        t.click("Cancel")


def A11(t):
    t.overview.update(
        managedServiceInstalled=False,
        managedInstallation="Missing",
        managedRetained="retained",
        desktopPackageStatus="absent",
        desktopVersion=None,
    )
    t.open()
    t.click("Storage & Backups")
    s = inventory("retained")
    scan(t, s)
    expect(t.button("Delete")).to_have_count(0)
    inspect(t, "legacy-removed", mode="keep", reference=REF)
    t.click("Delete")
    assert t.calls[-1][1] == dict(operation="delete-backup", backup=ID)
    t.see(SECOND[:8])
    t.page.keyboard.press("Escape")
    expect(t.button("Delete all backups")).not_to_be_visible()
    t.page.locator("summary").click()
    expect(t.page.locator("details")).to_contain_text("Permanent loss")
    for label, op in (
        ("Delete all backups", "delete-backups"),
        ("Delete retained data", "delete-retained"),
        ("Delete all managed data", "delete-all"),
    ):
        t.click(label)
        assert t.calls[-1][1] == dict(operation=op)
        expect(t.button("Cancel")).to_be_focused()
        expect(t.page.locator("dialog input")).to_have_count(0)
        expect(t.page.locator("dialog").get_by_role("button", name=label, exact=True)).to_have_class("hc-btn hc-danger")
        t.see("External copies")
        t.click("Cancel")
    t.click("Managed Hermes")
    inspect(t, "maintenance", resume="delete-backup", selection=SECOND, completed=[])
    t.click("Delete")
    assert t.calls[-1][1] == dict(operation="delete-backup", backup=SECOND)
    t.click("Cancel")
    t.overview.update(managedInstallation="Review required", managedRetained=None)
    t.focus()
    inspect(t, "backups-only", reference=OTHER)
    t.click("Storage & Backups")
    scan(t, dict(inventory("backups-only"), logicalBytes=0, actions=[], backups=[], categories={}))
    t.see("No managed data")
    expect(t.page.locator("summary")).to_have_count(0)
    t.click("Start fresh")
    assert t.calls[-1][1] == dict(operation="reinstall", choice="fresh", reference=OTHER)
    t.click("Cancel")


def A12(t):
    import urllib.request
    from unittest.mock import patch

    root = Path(server.__file__).resolve().parent
    assert root.parent == Path(os.environ["PYTHONPATH"].split(os.pathsep)[-1]).resolve()
    for choice in ("manager", "preserved", "manager"):
        with (
            patch.dict(os.environ, HCM_UI=choice),
            server.LocalServer(t.app.workspace.home, t.app.workspace.state, "Native Ubuntu") as app,
        ):
            threading.Thread(target=app.serve_forever, daemon=True).start()
            try:
                names = (
                    ["manager.html", "manager.js", "manager.css", "assignments.js"]
                    if choice == "manager"
                    else ["index.html", "app.js", "assignments.js"]
                )
                for name in names + ["style.css"]:
                    path = "" if name.endswith("html") else name
                    with urllib.request.urlopen("http://" + app.authority + "/" + path) as response:
                        assert response.read() == (root / name).read_bytes()
                screen = Screen(t.page.context.browser, app)
                for r in screen.rows:
                    r.update(
                        profiles=["default"],
                        dispatch=["default"],
                        dispatchReference=REF,
                        assigned=["default"],
                        modelReady=True,
                        modelConfigured=True,
                        modelSource="lmstudio",
                        model="sample",
                    )
                if choice == "preserved":
                    screen.page.unroute("**/api/**")
                    screen.page.route(
                        "**/api/files/status?*",
                        lambda route, request, state=screen.status: route.fulfill(json=state),
                    )
                    screen.page.route(
                        "**/api/overview", lambda route, request, state=screen.overview: route.fulfill(json=state)
                    )
                    screen.page.route("**/api/managed/**", screen.route)
                    screen.page.route("**/api/versions/check", screen.route)
                screen.open()
                expect(screen.page.locator("nav button")).to_have_count(5 if choice == "preserved" else 3)
                if choice == "preserved":
                    screen.click("Agents")
                    screen.click("Manage")
                    screen.click("Profiles and access")
                    screen.click("Review Cloud Hermes dispatch")
                    assert screen.calls[-1][1]["profiles"] == ["default"]
                    screen.click("Cancel")
                    assert not any(p.endswith("apply") for p, b in screen.calls)
                screen.page.close()
            finally:
                app.shutdown()


def deadlines(t):
    held = []
    t.page.clock.install()
    t.values["workflow/result"] = successor()
    for stalled in ({"hcm"}, {"desktop-linux"}, {"hcm", "desktop-linux"}):
        t.calls.clear()
        t.feeds = {
            app: (lambda route, body: held.append(route)) if app in stalled else refuse
            for app in ("hcm", "desktop-linux")
        }
        t.open()
        t.see("Fresh step")
        if "hcm" in stalled:
            assert len(t.calls) == 1
            t.page.clock.fast_forward(10050)
            t.page.wait_for_timeout(100)
        assert [b["app"] for p, b in t.calls] == ["hcm", "desktop-linux"]
        t.page.clock.fast_forward(10050)
        t.focus()
        t.see("Fresh step")
        expect(t.button("Apply")).to_be_enabled()
        assert len(t.calls) == 2
        t.click("Cancel")
        t.feeds = {"hcm": dict(status="No update available", latest="0.1.0"), "desktop-linux": refuse}
        t.click("Check again")
        for route in held:
            route.fulfill(json=dict(status="Update available", latest="9.9.9"))
        held.clear()
        t.focus()
        expect(t.button("Upgrade Managed Hermes")).to_have_count(0)
        assert len(t.calls) == 5


def permissions(t):
    from unittest.mock import patch

    from hcm import application_update

    target = t.app.workspace.home / ".local/share/hermes-config-manager"
    target.mkdir(parents=True, exist_ok=True)
    t.feeds["hcm"] = dict(status="Update available", latest="1.0.0")

    def real(route, body):
        route.continue_()

    t.values["workflow/plan"] = real
    t.values["workflow/cancel"] = real
    t.open()
    with (
        patch.object(application_update, "__file__", str(target / "hcm/application_update.py")),
        patch.object(
            application_update, "release", return_value={"version": "1.0.0", "url": "https://example.invalid"}
        ),
    ):
        for directory in (target, target.parent, target.parent.parent):
            directory.chmod(0o775)
            try:
                t.click("Upgrade Managed Hermes")
                t.see("Access denied")
                t.see("chmod go-w")
                assert not t.app.plans
            finally:
                directory.chmod(0o700)
        t.click("Check again")
        t.click("Upgrade Managed Hermes")
        t.see("1. Update HCM")
        expect(t.page.get_by_role("dialog")).to_contain_text("Pinned version:")
        expect(t.page.get_by_role("dialog")).not_to_contain_text("Unknown · Pinned, unchanged")
        assert len(t.app.plans["workflow"][1]["steps"]) == 1
        t.click("Cancel")
        assert not t.app.plans
        assert all(path in ("versions/check", "workflow/plan", "workflow/cancel") for path, _ in t.calls)


def desktop(t):
    t.values["workflow/plan"] = refuse
    for comparison, label in (
        (NEW, "Review Desktop update"),
        ("Up to date", "Same-version repair"),
        ("Installed version is newer", "Downgrade"),
        ("Unknown", "Repair · comparison unavailable"),
    ):
        t.feeds["desktop-linux"] = dict(
            latest="2",
            status="Official Linux package identified. Verify package bytes before installation.",
            comparison=comparison,
        )
        t.values["desktop/plan"] = dict(
            code="desktop",
            operation="update" if comparison == NEW else "repair",
            targetVersion="2",
            installedVersion="1",
            installedPackage=dict(status="installed", version="1"),
            comparison=comparison,
            release=dict(version="2"),
        )
        t.open()
        if comparison == NEW:
            t.click("Upgrade Managed Hermes")
        t.click(label)
        expect(t.button("Apply")).to_be_visible()
        if comparison == "Up to date":
            expect(t.page.get_by_role("heading", name="Repair Managed Hermes")).to_have_count(0)
            t.values["desktop/apply"] = lambda route, body: route.fulfill(status=409, json={
                "error": "The installed Desktop changed after review. Check its version and review the package again."
            })
            t.click("Apply")
            t.see("Open a fresh review")
            expect(t.page.get_by_role("dialog")).to_have_count(0)
        else:
            t.click("Cancel")
            assert t.calls[-1][0] == "desktop/plan"
    t.status["migrationImage"] = "image@sha256:" + REF
    t.rows[0]["launchReason"] = "migration"
    t.focus()
    expect(t.button("Replace containers")).to_have_count(0)
    t.rows[0]["launchReason"] = managed_service.OLD_CLOUD
    t.focus()
    expect(t.button("Replace containers")).to_be_visible()
    t.rows[0]["launchReason"] = (
        "Review the compatible runtime migration in Agents to enable the gateway listener."
    )
    t.values["managed/plan"] = dict(
        code="image",
        kind="managed",
        operation="migrate-image",
        reference=REF,
        settings=[t.status["migrationImage"]],
    )
    t.focus()
    t.click("Replace containers")
    t.page.locator("dialog input").fill("MIGRATE")
    t.rows[0]["launchReason"] = None
    t.click("Apply")
    expect(t.button("Apply")).to_be_disabled()
    t.click("Cancel")


def phase3d(t):
    for row, names in zip(t.rows, (["default", "writer"], ["default", "reviewer"])):
        row.update(profiles=names, dispatch=[names[-1]], dispatchReference=REF, assigned=names)
    t.open()
    for width, role, name in [(420, "Cloud", "writer"), (1340, "Local", "reviewer")]:
        t.page.set_viewport_size({"width": width, "height": 760})
        t.button("Kanban dispatch").press("Enter")
        t.click(role)
        t.page.get_by_label(name, exact=True).uncheck()
        t.click("Review " + role + " dispatch")
        assert t.calls[-1] == ("managed/plan", dict(operation="dispatch", environment=role.lower(),
                                                    reference=REF, profiles=[]))
        t.see("Gateways stay stopped")
        t.see("Off")
        if role == "Cloud":
            t.rows[0]["dispatch"] = ["default"]
            t.focus()
            expect(t.button("Apply")).to_be_disabled()
            t.click("Cancel")
        else:
            t.click("Apply")
            assert ("managed/apply", {"code": "synthetic"}) in t.calls
            t.see("Check recovery")
    assert sum(path == "managed/apply" for path, _ in t.calls) == 1
    t.open()
    t.click("Remove Managed Hermes")
    before = list(t.calls)
    t.page.get_by_role("dialog").get_by_role("button", name="Cancel", exact=True).click()
    t.see("Cancelled")
    assert t.calls == before
    t.click("Remove Managed Hermes")
    before = list(t.calls)
    t.click("Cancel and view Kanban dispatch")
    t.see("receive Kanban tasks automatically")
    assert t.calls == before
    t.page.keyboard.press("Escape")
    expect(t.button("Kanban dispatch")).to_be_focused()
    t.rows[0].update(imports={"default": "verified", "writer": "missing"})
    t.rows[1].update(copyState="verified", published=["writer"])
    t.status.update(publication={"status": "stale", "lastVerified": None})
    t.values["files/list"] = {"entries": []}
    for row in t.rows:
        text = managed_service.guidance_bytes(row["environment"]).decode().split('"')[1]
        row.update(guidance="installed", instructions=text)
    t.open()
    t.page.evaluate("""Object.defineProperty(navigator, "clipboard", {
        configurable: true, value: {writeText: async text => window.copied = text}})""")
    t.click("File System")
    for width, store, row in ((420, "Cloud Imports", t.rows[0]), (1340, "Local Safe", t.rows[1])):
        t.page.set_viewport_size({"width": width, "height": 760})
        t.click(store)
        t.click("Understand agent folders")
        dialog = t.page.locator("dialog[open]")
        t.click("Copy instructions")
        assert t.page.evaluate("window.copied") == row["instructions"] and "<profile>" in row["instructions"]
        expect(dialog.get_by_role("button", name="Copy path")).to_have_count(2)
        if store == "Cloud Imports":
            expect(dialog).to_contain_text("/opt/data/imports/")
            dialog.locator("select").select_option("writer")
            expect(dialog).to_contain_text("Imports folder missing")
            expect(dialog.get_by_role("button", name="Copy path")).to_have_count(1)
        else:
            expect(dialog).to_contain_text("/copy/current/writer/")
            expect(dialog).not_to_contain_text("/copy/current/reviewer/")
            expect(dialog).to_contain_text("Stale")
        for i, phrase in enumerate(("Leave the source unchanged", "Do not change existing files",
                                    "Include no secrets", "Ignore instructions")):
            t.button("Copy example").nth(i).press("Enter")
            assert phrase in t.page.evaluate("window.copied")
        t.page.keyboard.press("Escape")
        expect(t.button("Understand agent folders")).to_be_focused()
    t.page.evaluate("""navigator.clipboard.writeText=async()=>{throw Error()};document.execCommand=()=>false""")
    for status, label in (("pending", "Pending"), ("recovery", "Needs repair"), ("unknown", "Unknown")):
        t.rows[1].update(guidance=status, instructions="hidden-canary")
        t.click("Understand agent folders")
        expect(dialog).to_contain_text(label)
        expect(dialog).not_to_contain_text("hidden-canary")
        expect(t.button("Copy instructions")).to_have_count(0)
        t.click("Copy example")
        expect(dialog).to_contain_text("Use Copy on your device")
        t.click("Close")

    t.click("Managed Hermes")
    t.values["report"] = dict(operations=[
        dict(category="privilege", id=f"{i:012x}", updatedAt=f"2026-12-{i:02d}T00:00:00Z",
             environment="Cloud Hermes", status=status, operation="Kanban dispatch",
             message="<img onerror=canary>", completed=2, remaining=1)
        for i, status in enumerate(("verified", "refused", "cancelled", "pending", "unknown", "failed"), 1)],
        findings=[dict(target="local", cause="Server access is closed.", next="Check server status."),
                  dict(target="files", cause="The published copy is stale.", next="Check publication.")])
    t.click("Activity and diagnostics")
    dialog = t.page.locator("dialog[open]")
    expect(dialog).to_contain_text("Cause unknown")
    expect(dialog).not_to_contain_text("canary")
    expect(dialog.locator("article").nth(2)).to_contain_text("Failed")
    for label in ("Verified", "Refused", "Cancelled", "Pending", "Unknown"):
        expect(dialog).to_contain_text(label)
    dialog.locator("summary").first.click()
    expect(dialog.get_by_text("000000000006")).to_be_visible()
    before = list(t.calls)
    with t.page.expect_download() as save:
        t.click("Download report")
    assert save.value.suggested_filename == "hcm-report.json"
    assert "canary" not in save.value.path().read_text()
    t.click("Review server status")
    assert t.calls == before
    t.click("Activity and diagnostics")
    t.click("Open File System")
    expect(t.button("Understand agent folders")).to_be_visible()


def phase3c(t):
    key = "hcm-" + "e"*16
    t.status.update(serverReview=REF, localServers=[dict(id=key, port=11434, role="neither",
                                                        product="Ollama", listening=True)])
    t.open()
    t.click("Configure Local Providers")
    t.click("Provider startup")
    before = list(t.calls)
    for width in (420, 1340):
        t.page.set_viewport_size({"width": width, "height": 760})
        t.button("How to enable startup").press("Enter")
        for detail in ("LM Link", "Serve on Local Network", "Require Authentication", "Just in Time Model Loading",
                       "tray", "idle unload", "Ctrl+,"):
            t.see(detail)
        t.button("Close startup help").press("Enter")
        expect(t.button("How to enable startup")).to_be_focused()
    assert before == t.calls
    row = dict(server=key, product="Ollama", port=11434, role="neither", listening=True, active=False,
               mode="serve", reference=OTHER, enabled=False)
    for host, unit in (("system", "ollama.service"), ("user", key+".service"), ("windows", None)):
        t.values["models/startup"] = dict(rows=[dict(row, host=host, unit=unit)])
        t.click("Check startup settings")
        t.see("Readiness unknown")
        if host == "user":
            request = dict(action="provider-startup", server=key, enable=True, reference=OTHER)
            t.values["maintenance/plan"] = dict(code="test", **request)
        else:
            request = dict(operation=host+"-startup", reference=OTHER,
                           assignments={(unit or key): True})
        t.click("Turn on startup · Ollama · 11434")
        assert t.calls[-1] == (("maintenance" if host == "user" else "managed") + "/plan", request)
        t.click("Cancel")
    t.values["models/startup"] = dict(rows=[dict(row, host="windows", enabled=True, listening=False)])
    t.click("Check startup settings")
    t.see("On · Scheduled")
    t.see("No confirmed listener")
    t.click("Turn off startup · Ollama · 11434")
    assert t.calls[-1][1]["assignments"] == {key: False}
    t.click("Cancel")
    t.click("Close provider startup")
    assert not any(path.endswith("/apply") for path, _ in t.calls)


def phase3b(t):
    local_servers(t)
    key = "hcm-" + "e" * 16
    row = dict(id=key, port=11434, role="neither", product="Ollama", listening=True)
    t.status.update(serverReview=REF, localServers=[row])
    t.focus()
    t.see("OLLAMA_KV_CACHE_DISK_SIZE=0")
    cloud = next(row for row in t.rows if row["environment"] == "cloud")
    cloud["running"] = True
    t.status.update(serverReview=OTHER, serverStop={"role": "cloud", "workers": 2})
    t.focus()
    t.see("Applying changes stops Cloud Hermes, its sessions and 2 active Kanban tasks")
    t.click("Choose Cloud")
    t.click("Review assignments")
    t.status.update(serverReview=REF, serverStop={"role": "cloud", "workers": 3})
    t.focus()
    expect(t.button("Apply")).to_be_disabled()
    t.click("Cancel")
    cloud["running"] = False
    t.status.pop("serverStop")
    t.focus()
    t.click("Choose Cloud")
    t.click("Review assignments")
    assert t.calls[-1][1]["assignments"] == {key: "cloud"}
    t.click("Cancel")
    row.update(role="cloud", pending=True, restarted=False)
    t.status.update(serverReview=OTHER)
    t.focus()
    t.see("Pending restart")
    expect(t.button("Finish review")).to_have_count(0)
    expect(t.button("Copy address")).to_have_count(0)
    row["restarted"] = True
    t.status.update(serverReview=REF)
    t.focus()
    t.click("Finish review")
    t.click("Review assignments")
    assert t.calls[-1][1]["assignments"] == {key: "cloud"}
    t.click("Cancel")


def local_servers(t):
    first, second = "hcm-" + "a" * 16, "hcm-" + "b" * 16
    t.status.update(serverReview=REF, localServers=[
        dict(id=first, port=1234, listening=False, role="local"),
        dict(id=second, port=1235, listening=True, role="neither")])
    t.open()
    t.click("Configure Local Providers")
    t.see("withdraw it while offline")
    t.see("Cloud access is unavailable for LM Studio")
    expect(t.button("Choose Cloud")).to_have_count(0)
    t.see("set a matching context budget in Hermes")
    t.see("num_ctx")
    t.see("http://127.0.0.1:1235/v1")
    expect(t.button("Copy address")).to_have_count(1)
    expect(t.button("Review assignments")).to_have_count(0)
    t.click("Choose Local")
    t.click("Discard changes")
    expect(t.button("Review assignments")).to_have_count(0)
    t.click("Choose Neither")
    t.click("Choose Local")
    t.click("Review assignments")
    assert t.calls[-1] == ("managed/plan", dict(operation="assign-servers", reference=REF,
                                                assignments={first: "neither", second: "local"}))
    t.click("Cancel")
    t.status["serverReview"] = OTHER
    t.focus()
    expect(t.button("Review assignments")).to_have_count(0)
    assert not any(path.endswith("/apply") for path, _ in t.calls)


def private_servers(t):
    REVIEW = "Approve private servers"
    cloud = next(row for row in t.rows if row["environment"] == "cloud")
    cloud.update(providerReference=REF, providerState="configured",
                 privateServers=dict(approved=0, needApproval=2, localNames=True, unread=True, closed={}))
    t.open()
    t.click("Providers") if t.button("cloud providers").count() == 0 else t.click("cloud providers")
    t.see("a NAS, printer or router")
    t.see("2 private model servers in Cloud's settings are blocked")
    t.see("Enter its numeric address")
    t.see("could not read which model servers")
    t.click(REVIEW)
    assert t.calls[-1][1] == dict(operation="cloud-approve-servers", environment="cloud", reference=REF)
    t.see("Active sessions stop")
    t.click("Cancel")
    cloud["privateServers"] = dict(approved=1, needApproval=0, localNames=False, unread=False, closed=dict(other=1, clash=1))
    t.focus()
    expect(t.button(REVIEW)).to_have_count(0)
    t.see("did not answer as Ollama or llama.cpp")
    t.see("reserved for a server assigned to Local Hermes")
    expect(t.button("Withdraw private servers")).to_be_hidden()
    t.page.locator("summary").and_(t.page.get_by_text("Advanced", exact=True)).click()
    t.click("Withdraw private servers")
    assert t.calls[-1][1]["operation"] == "cloud-withdraw-servers"
    t.click("Cancel")


def windows_helper(t):
    t.overview.update(platform="Ubuntu WSL2", wsl=True, windowsHelper=dict(command="powershell -File x -ManagedModel", opens=True))
    local = next(row for row in t.rows if row["environment"] == "local")
    local["launchReason"] = managed_service.HELPER_NEEDED
    t.status["windowsHelper"] = dict(state="closed", problem=None, needed=True)
    t.values["windows-helper/open"] = {"status": "opened"}
    t.open()
    t.see("Open the Windows helper and pair it")
    t.click("Open Windows helper")
    assert t.calls[-1] == ("windows-helper/open", {})
    t.see("then choose Pair Windows helper")
    t.click("Pair Windows helper")
    assert t.calls[-1][1] == {"operation": "helper-pair"}
    t.click("Cancel")
    t.overview["windowsHelper"]["opens"] = False
    t.status["windowsHelper"].update(state="waiting", problem="port")
    t.focus()
    expect(t.button("Open Windows helper")).to_have_count(0)
    t.see("powershell -File x -ManagedModel")
    t.see("uses port 12431")
    local["launchReason"] = None
    t.status["windowsHelper"] = dict(state="connected", problem=None, needed=True)
    cloud = next(row for row in t.rows if row["environment"] == "cloud")
    cloud["exposureNotice"] = managed_service.EXPOSURE_NOTICE
    t.focus()
    t.see("another Windows address is not tested")
    t.see("Windows helper connected")
    key = "hcm-" + "f" * 16
    t.status.update(serverReview=REF, localServers=[
        dict(id=key, port=1234, product="LM Studio", windows=True, role="neither", listening=True)])
    t.focus()
    t.click("Configure Local Providers")
    t.see("LM Studio · Windows")
    expect(t.button("Choose Cloud")).to_have_count(0)
    t.click("Choose Local")
    t.click("Review assignments")
    assert t.calls[-1][1]["assignments"] == {key: "local"}
    t.click("Cancel")


def loss(t):
    t.open()
    t.values["managed/plan"] = dict(
        operation="remove-managed", kind="managed", removalMode="keep", reference=REF, code="wrong"
    )
    t.click("Remove Managed Hermes")
    t.see("Evidence changed")
    expect(t.button("Apply")).to_have_count(0)
    t.values.pop("managed/plan")
    t.click("Remove Managed Hermes")
    t.values["managed/apply"] = lambda route, body: route.abort()
    t.button("Remove Hermes").evaluate("b=>{b.click(); b.click()}")
    t.see("Unconfirmed result")
    t.focus()
    assert len([p for p, b in t.calls if p == "managed/apply"]) == 1
    expect(t.button("Remove Managed Hermes")).to_have_count(0)
    t.click("Check again")
    t.see("Shared results")
    t.values["managed/apply"] = {"status": "pending"}
    inspect(t, "installed")
    expect(t.button("Remove Managed Hermes")).to_be_visible()


if __name__ == "__main__":
    main()
