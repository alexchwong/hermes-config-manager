"""Verify component and agent buttons against expected plan requests.

Playwright intercepts every plan and refuses every apply. Use browser_ui.py
for real loopback changes in a disposable home.
"""

import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import Thread

from playwright.sync_api import expect, sync_playwright

from browser_decisions import check_decisions, check_session_controls
from hcm.server import LocalServer

os.environ["HCM_UI"] = "preserved"

os.environ["WSL_DISTRO_NAME"] = "Ubuntu"
with TemporaryDirectory() as d, sync_playwright() as pw:
    home = Path(d)
    profile = home / ".hermes/profiles/worker"
    profile.mkdir(parents=True)
    (profile / "config.yaml").write_text('{"model":{"provider":"lmstudio"},"terminal":{"backend":"docker"}}')
    (home / ".hermes/config.yaml").write_text('{"model":{"provider":"lmstudio"}}')
    state = home / "state"
    with LocalServer(home, state, "WSL2 Ubuntu") as srv:
        (state / "agent-worker.json").write_text(
            json.dumps(dict(name="worker", status="verified", mode="docker", workspace=str(home / "work")))
        )
        t = Thread(target=srv.serve_forever, daemon=True)
        t.start()
        b = pw.chromium.launch(executable_path=shutil.which("chromium"))
        p = b.new_page()
        errors = []
        actions = []
        version_checks = []
        desktop_display = "wayland"
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.set_default_timeout(7000)

        alternate = False

        def intercept(route):
            req = route.request
            path = req.url.split("/api/")[1]
            if path == "versions/check" and req.post_data_json["app"] in ("hcm", "managed-agent"):
                version_checks.append(req.post_data_json)
                return route.fulfill(json={"latest": "9.1.0", "status": "Update available"})
            if path == "inventory":
                response = route.fetch()
                j = response.json()
                for part in j["parts"].values():
                    part["status"] = "Not detected"
                j["member"] = True
                j["linger"] = "no"
                j["assets"].update(
                    hermes=[
                        {"launcher": "/home/dev/bin/hermes", "checkout": "/home/dev/src"},
                        {"launcher": "/home/dev/.local/bin/hermes", "checkout": "/home/dev/src2"},
                    ],
                    docker=["docker.io", "docker-ce"],
                    gateways=["hermes.service", "hermes-gateway-legacy.service"],
                    userGateways=["hermes-gateway.service", "hermes-gateway-foo.service"],
                    recoveries=["copy"],
                    retiredFiles=["old-helper"],
                )
                j["parts"]["gateway"]["runtime"] = "active"
                j["parts"]["gateway"]["status"] = "Installed"
                j["parts"]["hermes"]["status"] = "Installed"
                j["parts"]["docker"].update(status="Installed", absence="present",
                                               containerCounts={"active": 3, "inactive": 2})
                j["parts"]["image"]["status"] = "Installed"
                j["parts"]["llm"].update(status="Unknown", sharedOnly=True)
                j["parts"]["units"]["status"] = "Installed"
                j["parts"]["desktop"].update(status="Installed", paths=["/home/dev/legacy-linux/Hermes"])
                j["parts"]["units"]["runtime"] = "active"
                j["parts"]["units"]["llmsterListening"] = True
                j["source"] = "wsl"
                j["parts"]["helper"]["status"] = "Installed"
                j["parts"]["libatomic"]["status"] = "Installed"
                j["parts"]["compiler"]["status"] = "Not installed"
                if alternate:
                    j["linger"] = "yes"
                    j["parts"]["units"].update(runtime="inactive", timer="inactive", llmsterListening=False)
                    j["parts"]["llm"].update(status="Not installed", sharedOnly=False)
                    j["parts"]["libatomic"]["status"] = "Not installed"
                    j["parts"]["compiler"]["status"] = "Installed"
                return route.fulfill(json=j)
            if path == "overview":
                response = route.fetch()
                return route.fulfill(json={**response.json(), "managedDesktop": True, "clientIsolation": True,
                                           "desktopDisplay": desktop_display, "managedServiceInstalled": True,
                                           "serviceVersion": "different", "managedInstallation": "Installed"})
            if path == "managed/desktop":
                assert req.post_data_json == {"environment": "local"}
                actions.append((path, req.post_data_json))
                return route.fulfill(status=202, json={"status": "launching"})
            if path == "managed/desktop/local":
                return route.fulfill(json={"status": "connected"})
            if path.startswith("files/status?"):
                return route.fulfill(json={"reference": "c" * 64, "modelReference": "9" * 64, "migrationImage": "synthetic",
                                           "backups": [{"backup": "f" * 32, "reference": "1" * 64, "created": 123456}],
                                           "environments": [
                    {"environment": role, "profiles": ["default", "research"],
                     "assigned": ["default"], "guidance": "installed", "personalHints": ["research"], "dispatch": [], "modelReady": role == "local",
                     "dispatchReference": mark * 64, "removable": [{"name": "research", "reference": "d" * 64}],
                     "credentials": [{"name": "research", "keys": ["TEST_KEY"], "reference": "e" * 64}]}
                    for role, mark in (("cloud", "a"), ("local", "b"))
                ]})
            if path == "models":
                return route.fulfill(
                    json=dict(
                        settings=dict(source="wsl", context=2048, model="test", gpu="off"), message="Test",
                        managedLocal=dict(modelConfigured=True, actionReference="a"*64) if alternate else None,
                        modelReference="9" * 64
                    )
                )
            if path.endswith("/plan"):
                payload = req.post_data_json
                actions.append((path[:-5], payload))
                return route.fulfill(json={**payload, "code": "x", "effect": "Test plan", "argv": [["a", "b"]]})
            if path.endswith("/apply"):
                errors.append("Apply not allowed")
                return route.abort()
            return route.continue_()

        p.route("**/api/**", intercept)
        p.goto("http://" + srv.authority + "/#" + srv.token)

        def click(s):
            p.get_by_role("button", name=s, exact=True).or_(
                p.locator(".hc-detail button").filter(has=p.get_by_text(s, exact=True))
            ).first.click()

        def select(label):
            p.locator(".hc-list button").filter(has_text=label).first.click()

        def test(btn, path, *, check_lock=False, **details):
            count = len(actions)
            click(btn)
            p.wait_for_selector(".hc-review")
            assert (
                len(actions) == count + 1
                and actions[-1][0] == path
                and details.items() <= actions[-1][1].items()
            ), (btn, path, details, actions[-1])
            if check_lock:
                assert p.get_by_role("button", name="Support", exact=True).is_disabled()
                assert not p.locator(".hc-parts").count()
            click("Cancel")

        def no_replacement(*, install=False):
            detail = p.locator(".hc-detail")
            for label in ["Update", "Review update", "Reinstall"] + ([] if install else ["Install"]):
                assert detail.get_by_text(label, exact=True).count() == 0, label

        try:
            click("Components")
            select("Independent Hermes")
            p.get_by_text("Hermes Agent", exact=True).wait_for()
            no_replacement()
            test("Remove verified legacy helpers", "maintenance", action="retire-copies")
            p.locator("[name=launcher]").select_option(index=1)
            click("Uninstall")
            test(
                "Review removal",
                "maintenance",
                check_lock=True,
                action="hermes-remove",
                launcher="/home/dev/.local/bin/hermes",
                ids=["launcher"],
            )
            p.locator("[name=checkout]").check()
            test(
                "Review removal",
                "maintenance",
                action="hermes-remove",
                launcher="/home/dev/.local/bin/hermes",
                ids=["launcher", "checkout"],
            )
            click("Back")
            click("Gateway")
            expect(p.get_by_role("button", name="Stop and disable", exact=True)).to_have_count(0)
            no_replacement()
            expect(p.get_by_role("button", name="Repair missing gateway")).to_have_count(0)
            click("Uninstall")
            test("Review removal", "maintenance", action="gateway-remove", unit="hermes-gateway.service")
            click("Back")
            count = len(actions)
            select("Managed Hermes")
            click("Linux Desktop")
            for role in ("Cloud", "Local"):
                click("Reset " + role + " Desktop settings")
                expect(p.get_by_role("button", name="Reset settings", exact=True)).to_be_visible()
                click("Cancel")
            assert "/home/dev/legacy-linux/Hermes" in p.locator(".hc-detail").inner_text()
            select("Independent Hermes")
            click("Windows Desktop")
            expect(p.get_by_text("Check official Windows release", exact=True)).to_be_visible()
            expect(p.get_by_role("button", name="Windows setup", exact=True)).to_have_count(0)
            expect(p.get_by_role("button", name="Review managed setup", exact=True)).to_have_count(0)
            assert len(actions) == count
            select("LM Studio & llmster")
            click("llmster (WSL)")
            no_replacement()
            assert p.locator(".hc-detail").get_by_text("Rescan", exact=True).count()
            count = len(actions)
            click("Uninstall")
            p.get_by_text("Follow the vendor", exact=False).wait_for()
            click("Back")
            assert len(actions) == count
            click("Model services")
            test("Stop service", "models", action="stop")
            no_replacement()
            test("Uninstall", "maintenance", action="remove-model-units")
            click("llmster (Windows)")
            test("Install", "models", source="windows-llmster")
            select("Docker & sandbox")
            no_replacement()
            expect(p.get_by_role("button", name="Uninstall", exact=True)).to_have_count(0)
            expect(p.get_by_role("button", name="Group membership", exact=False)).to_be_visible()
            assert not any(route == "docker-remove" for route, _ in actions)
            expect(p.locator(".hc-detail")).to_contain_text("Active containers")
            click("Hermes sandbox")
            no_replacement()
            expect(p.get_by_role("button", name="Refresh images", exact=True)).to_have_count(0)
            click("Support")
            select("libatomic1")
            no_replacement()
            test("Uninstall", "prerequisite", kind="remove-libatomic")
            select("build-essential")
            test("Install", "prerequisite", kind="compiler")
            click("Agents")
            click("Manage")
            click("Backup and recovery")
            expect(p.get_by_role("button", name="Review protected setup")).to_have_count(0)
            expect(p.locator(".hc-detail")).to_contain_text("Backup list unavailable")
            expect(p.locator(".hc-detail")).to_contain_text("Older credentials can return")
            test("Back up both environments", "managed", operation="backup", reference="c" * 64)
            click("Versions and updates")
            expect(p.get_by_role("button", name="Review service update")).to_have_count(0)
            count = len(actions)
            click("Go to Managed Hermes")
            assert not version_checks
            p.get_by_role("button", name="Check Agent release").press("Enter")
            expect(p.locator(".hc-detail")).to_contain_text("Latest upstream release · comparison only")
            expect(p.get_by_role("button", name="Upgrade Hermes Agent")).to_have_count(0)
            click("Check HCM release")
            expect(p.get_by_role("button", name="Update HCM")).to_be_visible()
            assert version_checks == [{"app": "managed-agent"}, {"app": "hcm"}]
            assert len(actions) == count
            test("Review service update", "managed", operation="update", reference="c" * 64)
            test("Migrate storage", "managed", operation="migrate-storage", reference="c" * 64)
            test("Replace containers, same Agent version", "managed", operation="migrate-image", reference="c" * 64)
            click("Agents")
            click("Manage")
            click("Backup and recovery")
            restore_label = p.get_by_role("button", name=" · ffffffff", exact=False).inner_text()
            test(restore_label, "managed", operation="restore", backup="f" * 32, reference="1" * 64)
            expect(p.get_by_role("button", name="Connect model server", exact=True)).to_have_count(0)
            click("Profiles and access")
            expect(p.get_by_text("Read/write /library/files/default/", exact=False)).to_be_visible()
            expect(p.get_by_text("Personal hints superseded", exact=False)).to_contain_text("research")
            test("Review Cloud Hermes dispatch", "managed", operation="dispatch", profiles=[],
                 environment="cloud", reference="a" * 64)
            select("Local Hermes")
            click("Gateway and CLI")
            for retired in ("Open Hermes Desktop", "Review Local launch", "Review Local reconnect"):
                expect(p.get_by_role("button", name=retired, exact=True)).to_have_count(0)
            click("Profiles and access")
            expect(p.get_by_text("Read/write /safe/files/default/", exact=False)).to_contain_text("/copy/current/default/")
            expect(p.get_by_text("Folder assignment pending", exact=False)).to_be_visible()
            p.locator("[name=dispatch1]").check()
            test("Review Local Hermes dispatch", "managed", operation="dispatch", profiles=["research"],
                 environment="local", reference="b" * 64)
            p.locator("[name=credential0-0]").check()
            test("Review key removal", "managed", operation="credentials", profile="research",
                 environment="local", keys=["TEST_KEY"], reference="e" * 64)
            test("Remove research", "managed", operation="remove-profile", environment="local", profile="research")
            click("Gateway and CLI")
            p.locator(".hc-list button").filter(has_text="Local Hermes").click()
            expect(p.get_by_text("Library copy read only and Safe read and write.", exact=False).first).to_be_visible()
            click("Inference")
            for btn, action in [
                ("Stop source", "stop"),
                ("Test generation", "verify"),
            ]:
                test(btn, "models", action=action)
            for name, vendor in (("LM Studio", "windows-lmstudio"), ("llmster", "windows-llmster")):
                p.locator(".hc-list button").filter(has_text=name).filter(has_text="Windows").click()
                test("Review model access", "managed", operation="model-bind", environment="local",
                     reference="9" * 64, modelVendor=vendor)
            expect(p.get_by_role("button", name="Apply to default agent", exact=True)).to_have_count(0)
            click("Components")
            select("Docker & sandbox")
            click("Docker group")
            expect(p.get_by_role("button", name="Enable", exact=True)).to_have_count(0)
            expect(p.get_by_role("button", name="Disable", exact=True)).to_have_count(0)
            click("Support")
            select("User linger")
            test("Enable", "prerequisite", kind="linger")
            select("System services")
            test("Remove user gateway", "maintenance", action="gateway-remove", unit="hermes-gateway-foo.service")
            expect(p.get_by_role("button", name="Migrate to user service")).to_have_count(0)
            p.locator("[name=unit]").select_option("hermes-gateway-legacy.service")
            test("Remove system gateway", "legacy-gateway-migrate", unit="hermes-gateway-legacy.service", remove=True)
            test("Migrate model service", "legacy-model-migrate")
            select("WSL settings")
            test("Review hardening", "wsl")
            test("Restore previous settings", "wsl-restore")
            select("Desktop connection")
            test("Review SSH setup", "ssh", port=2222)
            test("Review SSH removal", "ssh-remove", package=False)
            select("Desktop keys")
            p.locator("[name=key]").fill("public-key")
            test("Authorize key", "ssh-key", key="public-key")
            test("Remove key", "maintenance", action="windows-key-remove", key="public-key")
            click("Checks")
            click("Recovery")
            select("Independent Hermes recovery")
            test("Review restore", "maintenance", recovery="copy")
            click("Components")
            click("Support")
            select("OpenSSH Server")
            no_replacement(install=True)
            # Reach the other side of conditional controls, cancelling each plan.
            alternate = True
            p.reload()
            click("Components")
            select("LM Studio & llmster")
            click("llmster (WSL)")
            test("Install", "models", action="install", source="wsl")
            click("Model services")
            test("Start service", "models", action="start")
            click("Support")
            select("User linger")
            test("Disable", "prerequisite", kind="remove-linger")
            select("libatomic1")
            test("Install", "prerequisite", kind="libatomic")
            select("build-essential")
            test("Uninstall", "prerequisite", kind="remove-compiler")
            click("Inference")
            expect(p.get_by_role("button", name="Test Local default agent", exact=True)).to_be_visible()
            alternate = False
            desktop_display = "unavailable"
            for width in (1340, 420):
                p.set_viewport_size({"width": width, "height": 800})
                p.reload()
                click("Check Ubuntu display")
                detail = p.locator(".hc-detail")
                expect(detail).to_contain_text("WSLg unavailable")
                expect(detail).to_contain_text("Requires WSLg")

            # Keep setup together across package review, optional model setup and launch.
            snapshots = [{"backup": mark * 32, "reference": mark * 64, "created": 123456}
                         for mark in "bd0123456789ac"]

            def workflow_status(route):
                if package_state.get("unreachable"):
                    return route.fulfill(status=503, json={"error": "The protected service is unavailable."})
                route.fulfill(json={"reference": "c" * 64, "checkedAt": 123456,
                                    "environments": [
                                        {"environment": "local", "profiles": [], "running": False,
                                         "launchReason": "Configure Local model access."},
                                        {"environment": "cloud", "profiles": [], "running": False, "providerState": "absent",
                                         "actionReference": "a" * 64}],
                                    "backups": snapshots})

            def complete_desktop(route):
                assert route.request.post_data_json["code"] == "x"
                route.fulfill(json={"status": "pending"})

            def desktop_result(route):
                if not package_state.get("downloading"):
                    package_state["downloading"] = True
                    return route.fulfill(json={"status": "pending", "message": "Downloading Desktop",
                                               "bytesDone": 42000000, "bytesTotal": 100000000})
                if not package_state.get("retried"):
                    package_state["retried"] = True
                    return route.fulfill(json={"status": "failed", "message": "The package could not be verified."})
                package_state["installed"] = True
                route.fulfill(json={"status": "verified", "message": "Desktop installed"})

            def workflow_overview(route):
                response = route.fetch()
                installation = package_state.get("installation", "Installed")
                route.fulfill(json={**response.json(), "managedServiceInstalled": installation == "Installed",
                                    "managedInstallation": installation, "managedRetained": package_state.get("retained"),
                                    "managedRemovalMode": None,
                                    "managedDesktop": package_state["installed"], "clientIsolation": True, "serviceVersion": "current",
                                    "desktopDisplay": "wayland", "x11IsolationRequired": False})

            p.route("**/api/overview", workflow_overview)
            p.route("**/api/files/status?*", workflow_status)
            p.route("**/api/desktop/apply", complete_desktop)
            p.route("**/api/desktop/result", desktop_result)
            p.route("**/api/managed/apply", lambda route: route.fulfill(json={
                "status": "failed", "failure": "backup-changed", "message": "The selected backup could not be verified."}))
            for width in (1340, 420):
                package_state = {"installed": False, "unreachable": True}
                p.set_viewport_size({"width": width, "height": 800})
                p.reload()
                expect(p.get_by_role("heading", name="Protected service status is unavailable")).to_be_visible()
                expect(p.get_by_role("button", name="Resume installation")).to_have_count(0)
                test("Review protected setup", "managed")
                package_state["installation"] = "Review required"
                click("Rescan")
                expect(p.get_by_role("button", name="Resume installation")).to_have_count(0)
                expect(p.get_by_role("button", name="Review protected setup")).to_have_count(0)
                for status, heading, button, operation in (
                        ("removing", "Removal interrupted", "Review remaining items", "resume-removal"),
                        ("retained", "Retained installation found", "Review reinstall", "reinstall")):
                    package_state.update(installation="Incomplete", retained=status)
                    p.reload()
                    expect(p.get_by_role("heading", name=heading)).to_be_visible()
                    expect(p.get_by_role("region", name="Setup step")).not_to_contain_text("Deleted")
                    test(button, "managed", operation=operation)
                    assert actions[-1][1] == {"operation": operation}
                package_state.pop("retained")
                package_state["installation"] = "Incomplete"
                click("Rescan")
                expect(p.get_by_role("heading", name="Finish installing Hermes")).to_be_visible()
                test("Resume installation", "managed")
                expect(p.get_by_role("button", name="Resume installation")).to_be_visible()
                package_state["installation"] = "Installed"
                expect(p.get_by_role("button", name="Review installation", exact=True)).to_have_count(0)
                package_state["unreachable"] = False
                click("Rescan")
                expect(p.get_by_role("heading", name="Finish Desktop setup")).to_be_visible()
                test("Review Desktop installation", "desktop")
                click("Review Desktop installation")
                click("Confirm")
                expect(p.get_by_text("Downloading Desktop", exact=False)).to_contain_text("42 MB of 100 MB (42%)")
                expect(p.get_by_role("progressbar")).to_be_in_viewport()
                expect(p.locator(".hc-progress")).to_have_count(1)
                expect(p.get_by_role("button", name="Confirm", exact=True)).to_have_count(0)
                expect(p.get_by_role("button", name="Retry Desktop")).to_be_visible()
                click("Retry Desktop")
                click("Confirm")
                expect(p.get_by_role("heading", name="On-device model", exact=True)).to_be_visible()
                click("Choose Local source")
                click("Return to setup")
                expect(p.get_by_role("heading", name="On-device model", exact=True)).to_be_visible()
                click("Continue to launch")
                expect(p.get_by_role("heading", name="Launch Hermes", exact=True)).to_be_visible()
                expect(p.get_by_role("button", name="Review source", exact=True)).to_be_enabled()
                expect(p.get_by_role("button", name="Launch Cloud Hermes", exact=True)).to_be_enabled()
                assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")

                click("Checks")
                click("Recovery")
                select("Managed backup and restore")
                rows = p.locator("[data-restore-points] button")
                expect(rows).to_have_count(12)
                rows.first.press("Enter")
                expect(p.locator("[name=confirmation]")).to_be_visible()
                assert actions[-1][1] == dict(operation="restore", backup="b"*32, reference="b"*64)
                p.locator("[name=confirmation]").fill("RESTORE")
                click("Confirm")
                expect(p.get_by_role("heading", name="Backup verification failed")).to_be_visible()
                expect(p.get_by_text("Contents changed", exact=True)).to_be_visible()
                click("Choose another backup")
                expect(p.get_by_role("button", name=" · dddddddd", exact=False)).to_be_focused()
                expect(p.get_by_role("button", name=" · bbbbbbbb", exact=False)).to_have_count(0)
                expect(rows).to_have_count(12)
                count = len(actions)
                for index, snapshot in enumerate(snapshots[1:13]):
                    expect(rows.nth(index)).to_contain_text(snapshot["backup"][:8])
                # Review the newly exposed twelfth choice while the rejection is current.
                for snapshot in reversed(snapshots[1:13]):
                    rows.filter(has_text=snapshot["backup"][:8]).click()
                    expect(p.locator("[name=confirmation]")).to_be_visible()
                    assert actions[-1] == ("managed", dict(operation="restore", backup=snapshot["backup"],
                                                           reference=snapshot["reference"]))
                    click("Cancel")
                assert len(actions) == count + 12
                assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
            local = {"environment": "local", "profiles": [], "running": False, "modelConfigured": True,
                     "reconnectRequired": True, "modelSource": "lmstudio", "actionReference": "b" * 64}
            cloud = {"environment": "cloud", "profiles": [], "running": False, "providerState": "configured",
                     "actionReference": "a" * 64}
            p.route("**/api/files/status?*", lambda route: route.fulfill(json={
                "reference": "c" * 64, "modelReference": "d" * 64, "environments": [local, cloud]}))
            p.route("**/api/managed/check-cloud", lambda route: route.fulfill(json={"status": "unreachable"}))
            for width in (1340, 420):
                p.set_viewport_size({"width": width, "height": 800})
                cloud["running"] = False
                p.reload()
                test("Reconnect Local Hermes", "managed", operation="model-reconnect",
                     environment="local", reference="d" * 64, modelVendor="lmstudio")
                cloud["running"] = True
                p.reload()
                click("Check Cloud endpoint")
                expect(p.get_by_text("Cloud endpoint unreachable.", exact=False)).to_be_visible()
                assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
            # Online setup requires a separate reviewed action and a fresh plan on retry.
            cloud.update(providerReference="e" * 64, onlineProviderSetup=True, providerDetail="codex_signin")
            online_attempts = []

            def provider_result(route):
                assert route.request.post_data_json["confirmation"] == "cloud-online"
                online_attempts.append(True)
                route.fulfill(json={"status": "pending"})

            def picker_finished(route):
                route.fulfill(json={"status": "unchanged", "message": "No Cloud provider changes were detected."})

            p.route("**/api/managed/result", picker_finished)
            p.route("**/api/managed/apply", provider_result)
            p.reload()
            expect(p.locator(".hc-role-cloud")).to_contain_text("Sign-in required")
            click("Configure offline")
            expect(p.get_by_role("button", name="Open offline terminal")).to_be_visible()
            click("Back to Agents")
            click("Configure online")
            expect(p.locator(".hc-detail")).to_contain_text("device code")
            expect(p.locator(".hc-detail")).to_contain_text("No browser opens automatically")
            expect(p.locator('.hc-detail a[href="https://auth.openai.com/codex/device"]')).to_have_attribute("rel", "noopener noreferrer")
            expect(p.locator(".hc-detail")).to_contain_text("stops the active")
            assert actions[-1] == ("managed", {"operation": "cloud-provider-online", "environment": "cloud", "reference": "e" * 64})
            assert not online_attempts
            click("Open online terminal")
            expect(p.locator('.hc-detail a[href="https://auth.openai.com/codex/device"]')).to_be_visible()
            expect(p.locator(".hc-banner")).to_contain_text("No Cloud provider changes")
            cloud.update(providerReference="f" * 64, providerDetail="codex_saved")
            click("Retry configuration")
            expect(p.get_by_role("button", name="Open online terminal")).to_be_enabled()
            assert actions[-1][1]["reference"] == "f" * 64
            assert online_attempts == [True]
            click("Back to Agents")
            expect(p.locator(".hc-role-cloud")).to_contain_text("saved sign-in")
            assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
            p.unroute("**/api/managed/apply", provider_result)
            p.unroute("**/api/managed/result", picker_finished)
            # Configure and launch opens Cloud exactly once, and only on a verified final result.
            cloud_launches, applied = [], []
            outcome = {"status": "verified", "message": "Cloud provider settings updated."}
            after = {}

            def cloud_applied(route):
                applied.append(route.request.post_data_json)
                cloud.update(after)
                route.fulfill(json=outcome)

            def cloud_opened(route):
                cloud_launches.append(route.request.post_data_json)
                route.fulfill(status=202, json={"status": "launching"})

            p.route("**/api/managed/apply", cloud_applied)
            p.route("**/api/managed/desktop", cloud_opened)
            p.route("**/api/managed/desktop/cloud", lambda route: route.fulfill(json={"status": "connected"}))

            def absent(**result):
                after.clear()
                outcome.clear()
                outcome.update({"status": "verified", "message": "Cloud provider settings updated.", **result})
                cloud.update(running=False, providerState="absent", providerDetail=None, providerReference="1" * 64,
                             actionReference="a" * 64, switchReference=None, desktopConnected=False)
                p.reload()

            absent()
            card = p.locator(".hc-role-cloud")
            for name in ("Configure and launch", "Configure offline", "Launch without a provider"):
                expect(card.get_by_role("button", name=name, exact=True)).to_be_enabled()
            click("Configure and launch")
            detail = p.locator(".hc-detail")
            for text in ("Cloud network", "Launch Cloud Hermes and its Desktop", "Hermes keeps the sign-in"):
                expect(detail).to_contain_text(text)
            expect(p.locator('.hc-detail a[href="https://auth.openai.com/codex/device"]')).to_be_hidden()
            assert not applied
            after.update(providerState="configured", actionReference="2" * 64)
            click("Open terminal and launch")
            expect(p.get_by_text("Hermes Desktop connected to Cloud Hermes.", exact=True)).to_be_visible()
            assert applied[-1]["confirmation"] == "cloud-online" and len(cloud_launches) == 1
            assert cloud_launches[0]["environment"] == "cloud"
            refused = (
                ({"status": "cancelled", "message": "Cancelled."}, {}, "Cancelled"),
                ({"status": "failed", "message": "Setup failed."}, {}, "Setup failed"),
                ({}, {"providerState": "absent"}, "Setup result unverified"),
                ({}, {"providerState": "configured", "switchReference": "3" * 64}, "environments changed"),
                ({}, {"providerState": "configured", "running": True}, "environments changed"),
            )
            for result, change, text in refused:
                absent(**result)
                click("Configure and launch")
                after.update(change)
                click("Open terminal and launch")
                expect(p.locator(".hc-banner")).to_contain_text(text)
                assert len(cloud_launches) == 1, text
            # A failed final scan must not launch, and a later good scan must not replay it.
            scan = lambda route: route.fulfill(status=500, json={"error": "scan failed"})
            absent()
            click("Configure and launch")
            after.update(providerState="configured", actionReference="2" * 64)
            p.route("**/api/files/status?*", scan)
            count = len(applied)
            click("Open terminal and launch")
            p.wait_for_timeout(1500)
            assert len(applied) == count + 1 and len(cloud_launches) == 1
            p.unroute("**/api/files/status?*", scan)
            p.reload()
            p.wait_for_timeout(300)
            assert len(cloud_launches) == 1
            absent()
            click("Configure offline")
            assert actions[-1][1]["operation"] == "cloud-provider"
            click("Open offline terminal")
            p.wait_for_timeout(300)
            assert len(cloud_launches) == 1
            absent()
            click("Launch without a provider")
            expect(p.get_by_text("Hermes Desktop connected to Cloud Hermes.", exact=True)).to_be_visible()
            assert len(cloud_launches) == 2
            p.unroute("**/api/managed/desktop", cloud_opened)
            p.unroute("**/api/managed/apply", cloud_applied)
            cloud.update(providerState="configured", providerDetail="codex_saved", providerReference="f" * 64)

            # Uninstall starts with backup. Deletion needs a second, separate action.
            inventory = {"archives": [{"id": "a" * 32, "created": 1700000000, "size": 5000000, "compatible": True}],
                         "snapshots": [{"created": 1690000000, "compatible": False}], "temporary": 0, "unverified": 1}
            lifecycle = {"reference": "c" * 64, "modelReference": "d" * 64, "environments": [local, cloud],
                         "capabilities": ["uninstall-v1"],
                         "uninstall": {"reference": "7" * 64, "running": ["cloud"], "archivedRuntimes": 2, **inventory}}
            status_route = lambda route: route.fulfill(json=lifecycle)
            overview = {}

            def overview_route(route):
                route.fulfill(json={**route.fetch().json(), "managedDesktop": True, "clientIsolation": True,
                                    "desktopDisplay": "wayland", "managedServiceInstalled": True,
                                    "serviceVersion": "different", **overview})

            confirmations, removals = [], []

            def confirm(route):
                confirmations.append(route.request.post_data_json)
                route.fulfill(json={"confirmation": "t" * 43})

            def warning_plan(route):
                payload = route.request.post_data_json
                actions.append(("managed", payload))
                route.fulfill(json={**payload, "code": "x", "effect": "Test plan", "warnings": ["Deletion cannot be undone."]})

            def removal_applied(route):
                removals.append(route.request.post_data_json)
                route.fulfill(json=outcome)

            p.route("**/api/files/status?*", status_route)
            p.route("**/api/overview", overview_route)
            p.route("**/api/managed/confirm-delete", confirm)
            p.route("**/api/managed/plan", warning_plan)
            p.route("**/api/managed/apply", removal_applied)
            for width in (1340, 420):
                p.set_viewport_size({"width": width, "height": 800})
                p.reload()
                click("Components")
                select("Managed Hermes")
                click("Uninstall both environments")
                expect(detail).to_contain_text("Cloud Hermes · Will stop")
                expect(detail).to_contain_text("Count may be incomplete")
                assert actions[-1][1] == {"operation": "remove-managed", "reference": "7" * 64, "removalMode": "backup"}
                assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
                count = len(confirmations)
                p.get_by_role("button", name="Uninstall and delete data", exact=True).dblclick()
                expect(p.get_by_role("alertdialog")).to_contain_text("cannot be undone")
                expect(p.get_by_role("button", name="Cancel", exact=True)).to_be_focused()
                assert actions[-1][1]["removalMode"] == "delete" and len(confirmations) == count + 1
                assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
                expect(p.get_by_role("button", name="Delete permanently", exact=True)).to_be_enabled()
                assert not removals
                p.keyboard.press("Escape")
                expect(p.get_by_role("alertdialog")).to_have_count(0)
                assert confirmations[-1] == {"cancel": True} and not removals
            p.reload()
            click("Agents")
            p.get_by_role("button", name="Manage", exact=True).first.click()
            click("Backup and recovery")
            click("Review removal")
            expect(detail).to_contain_text("Cloud Hermes · Will stop")
            assert actions[-1][1] == {"operation": "remove-managed", "reference": "7" * 64, "removalMode": "backup"}
            click("Cancel")
            # A service without this capability offers its update instead of removal.
            lifecycle["capabilities"] = []
            p.reload()
            click("Components")
            select("Managed Hermes")
            click("Uninstall both environments")
            expect(p.get_by_role("button", name="Uninstall and delete data", exact=True)).to_have_count(0)
            expect(detail).to_contain_text("Update it first, then review the uninstall again.")
            assert actions[-1][1] == {"operation": "update", "reference": "c" * 64}
            lifecycle["capabilities"] = ["uninstall-v1"]
            p.reload()
            click("Components")
            select("Managed Hermes")
            click("Uninstall both environments")
            click("Uninstall and delete data")
            outcome.clear()
            outcome.update(status="failed", message="The uninstall is incomplete.")
            # A key held from the first action reaches Cancel, never the locked button.
            expect(p.get_by_role("button", name="Delete permanently", exact=True)).to_be_enabled()
            p.get_by_role("button", name="Delete permanently", exact=True).focus()
            p.keyboard.press("Enter")
            expect(p.locator(".hc-banner")).to_contain_text("uninstall is incomplete")
            assert removals == [{"code": "x", "confirmation": "t" * 43}]

            # Protected records choose the next step. A ZIP is never preselected.
            records = {"state": "removed", "mode": "backup", "reference": "8" * 64, "remaining": [], "reinstallChoice": None,
                       **inventory, "archives": [{"id": f"{index:032x}", "created": 1700000000 - index, "size": 1000,
                                                  "compatible": index != 1, "reason": "Belongs to another installation"} for index in range(14)]}
            overview.update(managedRetained="retained", managedRemovalMode="backup", managedServiceInstalled=False, managedInstallation="Missing")
            outcome.update(status="verified", message="Recovery records checked.", recovery=records)
            p.reload()
            click("Check recovery records")
            assert actions[-1][1] == {"operation": "inspect-recovery"}
            click("Confirm")
            expect(p.get_by_role("heading", name="Reinstall Hermes", exact=True)).to_be_visible()
            expect(p.locator("[data-archives] li")).to_have_count(10)
            expect(p.locator("[data-archives]")).to_contain_text("Belongs to another installation")
            click("Older")
            expect(p.locator("[data-archives] li")).to_have_count(4)
            p.locator("[data-archives] button").last.click()
            assert actions[-1][1] == {"operation": "reinstall", "choice": f"{13:032x}", "reference": "8" * 64}
            click("Cancel")
            click("Review fresh start")
            assert actions[-1][1]["choice"] == "fresh"
            expect(p.locator(".hc-review")).not_to_contain_text("REINSTALL")
            click("Cancel")
            records.clear()
            records.update(state="update", reference="9" * 64, saved=True, created=1700000000, size=1000, **inventory)
            click("Check recovery records")
            click("Confirm")
            click("Restore previous version and data")
            expect(p.get_by_role("button", name="Cancel", exact=True)).to_be_visible()
            assert actions[-1][1] == {"operation": "recover-update", "reference": "9" * 64}
            click("Cancel")
            click("Cancel update and delete data")
            expect(p.get_by_role("button", name="Cancel", exact=True)).to_be_visible()
            assert actions[-1][1] == {"operation": "uninstall-update", "reference": "9" * 64, "removalMode": "delete"}
            click("Cancel")
            assert len(removals) == 3 and all("confirmation" not in item or not item["confirmation"] for item in removals[1:])
            for status, label, operation in (("legacy-removing", "Review remaining items", "resume-removal"),
                                             ("legacy-removed", "Review reinstall", "reinstall")):
                records.clear()
                records.update(state=status, mode="keep", reference="b"*64, remaining=[], **inventory)
                overview.update(managedRetained="retained" if status == "legacy-removed" else "removing",
                                managedRemovalMode=None)
                click("Check recovery records")
                click("Confirm")
                test(label, "managed", operation=operation)
                assert actions[-1][1] == {"operation": operation}
            for route, handler in (("files/status?*", status_route), ("overview", overview_route), ("managed/confirm-delete", confirm),
                                   ("managed/plan", warning_plan), ("managed/apply", removal_applied)):
                p.unroute("**/api/" + route, handler)
            click("Agents")
            # An independently started llmster needs no saved preset or service activation.
            local.clear()
            local.update(environment="local", profiles=[], running=False, launchReason="Review the Local model connection.")
            cloud.update(running=True, stopReference="e" * 64)
            events = []

            preset = dict(source="wsl", model="qwen4-35b-a3b", context=262144, gpu="max")
            def local_source(route):
                route.fulfill(json=dict(settings=preset, message="", listener=listener,
                                        loadCommand="lms load qwen4-35b-a3b --identifier qwen4-35b-a3b --context-length 262144 --gpu max --yes",
                                        managedLocal=local, modelReference="d" * 64,
                                        activeCloud=cloud["running"]))

            def stop_cloud(route):
                assert route.request.post_data_json == {"environment": "cloud", "reference": "e" * 64}
                events.append("stop")
                cloud["running"] = False
                route.fulfill(json={"status": "stopped"})

            def approve_local(route):
                assert route.request.post_data_json["code"] == "x"
                assert actions[-1] == ("managed", {"operation": "model-bind", "environment": "local",
                                                  "reference": "d" * 64, "modelVendor": "llmster", "model": "reasoner"})
                events.append("approve")
                local.update(modelConfigured=True, modelSource="llmster", model="reasoner", actionReference="f" * 64)
                local.pop("launchReason")
                route.fulfill(json={"status": "verified", "message": "Approved"})

            def launch_local(route):
                assert route.request.post_data_json == {"environment": "local", "actionReference": "f" * 64}
                events.append("launch")
                route.fulfill(json={"status": "launching"})

            p.route("**/api/models", local_source)
            p.route("**/api/managed/desktop/stop", stop_cloud)
            p.route("**/api/managed/apply", approve_local)
            p.route("**/api/managed/desktop", launch_local)
            cloud["running"] = False
            listener = dict(state="independent", authentication="disabled", loadedCount=0, listenerHash="a" * 64)
            p.reload()
            expect(p.locator(".hc-role-local").get_by_role("button", name="Load saved model")).to_be_enabled()
            click("Review source")
            access_panel = p.locator("[data-local-access]")
            expect(access_panel).to_contain_text("no model loaded")
            expect(access_panel).to_contain_text("Disabled")
            expect(access_panel.get_by_role("button", name="Review model access")).to_have_count(0)
            click("Review model loading")
            expect(p.locator(".hc-detail")).to_contain_text("262,144 tokens")
            expect(p.get_by_role("button", name="Load saved model", exact=True)).to_be_enabled()
            p.locator(".hc-detail summary").filter(has_text="Technical details").click()
            expect(p.locator(".hc-detail samp")).to_contain_text("lms load qwen4-35b-a3b")
            expect(p.get_by_role("button", name="Copy Load saved model")).to_be_visible()
            listener = dict(state="independent", authentication="disabled", model="qwen4-35b-a3b", context=262144)
            click("Check again")
            expect(access_panel).to_contain_text("262,144 tokens")
            expect(access_panel.get_by_role("button", name="Review model access")).to_be_enabled()
            expect(access_panel.get_by_role("button", name="Review model loading")).to_have_count(0)
            test("Review model access", "managed", operation="model-bind", environment="local",
                 modelVendor="llmster", model="qwen4-35b-a3b")
            listener.pop("model")
            click("Check again")
            expect(access_panel).to_contain_text("could not verify the same")
            expect(access_panel.get_by_role("button", name="Review model access")).to_have_count(0)
            assert not events
            preset = {"source": "unconfigured"}
            cloud["running"] = True
            listener = dict(state="independent", authentication="disabled", model="reasoner", context=8192)
            p.reload()
            click("Review source")
            expect(p.locator(".hc-detail")).to_contain_text("Running independently")
            expect(p.locator(".hc-detail")).to_contain_text("No token is needed")
            expect(p.get_by_text("Start source", exact=True)).to_have_count(0)
            expect(p.get_by_text("Review stopping Cloud", exact=True)).to_be_visible()
            listener["authentication"] = "unknown"
            click("Check again")
            expect(p.locator(".hc-detail")).to_contain_text("Cannot verify both model APIs")
            expect(p.get_by_text("Review stopping Cloud", exact=True)).to_have_count(0)
            listener["authentication"] = "required"
            click("Check again")
            click("Review stopping Cloud")
            click("Cancel")
            assert not events
            click("Review stopping Cloud")
            click("Confirm stop")
            click("Review model access")
            click("Approve model access")
            click("Launch Local Hermes")
            expect(p.get_by_text("Hermes Desktop connected to Local Hermes.", exact=True)).to_be_visible()
            assert events == ["stop", "approve", "launch"]

            # First approval must also work entirely from the Local launch card.
            events.clear()
            local.clear()
            local.update(environment="local", profiles=[], running=False,
                         launchReason="Review the Local model connection before launching.")
            cloud["running"] = True
            p.reload()
            card = p.locator(".hc-role-local")
            expect(card.get_by_role("button", name="Review source", exact=True)).to_be_visible()
            card.get_by_role("button", name="Review stopping Cloud").click()
            click("Cancel")
            expect(card.get_by_role("button", name="Review stopping Cloud")).to_be_visible()
            assert not events
            click("Review stopping Cloud")
            click("Confirm stop")
            expect(card.get_by_role("button", name="Review model access")).to_be_enabled()
            test("Review model access", "managed", operation="model-bind", environment="local",
                 reference="d" * 64, modelVendor="llmster", model="reasoner")
            assert events == ["stop"]
            card.get_by_role("button", name="Review model access").click()
            click("Approve model access")
            expect(card).to_contain_text("Model access approved")
            expect(card.get_by_role("button", name="Launch Local Hermes")).to_be_enabled()
            expect(card.get_by_role("button", name="Review source", exact=True)).to_be_visible()
            assert events == ["stop", "approve"]

            # The user can continue with an older helper or update and review afresh.
            local.clear()
            local.update(environment="local", profiles=[], running=False)
            events.clear()
            flow = {"service": "legacy", "pending": True, "reference": "d" * 64}
            def approval_overview(route):
                route.fulfill(json={**route.fetch().json(), "managedDesktop": True, "clientIsolation": True,
                                    "desktopDisplay": "wayland", "managedServiceInstalled": True,
                                    "managedInstallation": "Installed", "serviceVersion": flow.get("comparison", "different")})

            p.route("**/api/overview", approval_overview)

            def approval_plan(route):
                body = route.request.post_data_json
                actions.append(("managed", body))
                plan = {**body, "code": body["operation"], "effect": "Review this operation"}
                if body["operation"] == "model-bind":
                    plan["approval"] = {"service": flow["service"], "vendor": "llmster",
                                        "authentication": listener["authentication"], "listener": listener["state"]}
                route.fulfill(json=plan)

            def apply_choice(route):
                code = route.request.post_data_json["code"]
                if listener["authentication"] == "disabled":
                    assert route.request.post_data_json["confirmation"] == "local-only"
                events.append(code)
                if code == "update":
                    flow.update(service="current", reference="8" * 64)
                    flow["comparison"] = "current"
                    route.fulfill(json={"status": "verified", "message": "Updated"})
                else:
                    route.fulfill(json={"status": "pending"})

            p.route("**/api/files/status?*", lambda route: route.fulfill(json={
                "reference": "c" * 64, "modelReference": flow["reference"], "environments": [local, cloud]}))
            p.route("**/api/managed/plan", approval_plan)
            p.route("**/api/managed/apply", apply_choice)
            p.route("**/api/managed/result", lambda route: route.fulfill(json={"status": "pending"} if flow["pending"]
                    else {"status": "failed", "message": "Cancelled in terminal"}))
            p.reload()
            p.evaluate("Object.defineProperty(navigator, 'clipboard', {value:{writeText: async v => window.copied = v}})")
            click("Review model access")
            steps = p.get_by_role("region", name="Terminal instructions")
            expect(p.get_by_text("LM Studio authentication guide")).to_be_visible()
            expect(p.locator(".hc-detail")).to_contain_text("Manage Tokens")
            expect(steps.locator("li")).to_have_count(3)
            expect(steps.locator("code")).to_have_text("local")
            expect(p.locator(".hc-approval-notice")).to_contain_text("older confirmation")
            assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
            click("Approve with existing service")
            expect(p.get_by_role("heading", name="Approving Local model access")).to_be_visible()
            expect(steps.locator("li")).to_have_count(3)
            click("Copy local")
            assert p.evaluate("window.copied") == "local"
            flow["pending"] = False
            expect(card.get_by_role("button", name="Review model access")).to_be_enabled()
            flow["service"] = "unverified"
            click("Review model access")
            expect(p.locator(".hc-approval-notice")).to_contain_text("could not verify")
            count = len(actions)
            click("Go to Managed Hermes")
            assert len(actions) == count
            click("Review service update")
            expect(p.get_by_role("button", name="Confirm", exact=True)).to_be_visible()
            assert actions[-1] == ("managed", {"operation": "update", "reference": "c" * 64})
            assert events == ["model-bind"]
            click("Confirm")
            expect(steps.locator("li")).to_have_count(2)
            expect(steps.locator("code")).to_have_count(0)
            expect(p.get_by_role("button", name="Approve model access")).to_be_enabled()
            assert events == ["model-bind", "update"]
            assert actions[-1][1]["reference"] == "8" * 64
            click("Cancel")
            expect(card.get_by_role("button", name="Review model access")).to_be_enabled()
            assert not errors, errors
            listener["authentication"] = "disabled"
            flow["service"] = "legacy"
            click("Review model access")
            expect(p.get_by_role("button", name="Review service update")).to_have_count(0)
            expect(p.locator(".hc-detail")).to_contain_text("Service files are current.")
            expect(p.get_by_role("button", name="Approve local-only access")).to_have_count(0)
            click("Cancel")
            flow["service"] = "current"
            click("Review model access")
            expect(steps.locator("li")).to_have_count(1)
            expect(p.locator(".hc-detail")).to_contain_text("Other applications")
            click("Approve local-only access")
            expect(card.get_by_role("button", name="Review model access")).to_be_enabled()
            assert events == ["model-bind", "update", "model-bind"]
            assert not errors, errors
            def changed(route):
                route.fulfill(status=409, json={"error": "The loaded model identity or its load settings changed."})

            p.route("**/api/managed/apply", changed)
            click("Review changes")
            click("Approve access and launch")
            expect(p.locator(".hc-banner")).to_contain_text("load settings changed")
            listener["model"] = "new-model"
            click("Review changes")
            expect(p.locator(".hc-detail")).to_contain_text("new-model")
            assert actions[-1][1]["model"] == "new-model"
            assert events == ["model-bind", "update", "model-bind"]

            def complete(route):
                assert route.request.post_data_json["confirmation"] == "local-only"
                events.append("approved")
                local.update(modelConfigured=True, modelSource="llmster", modelLocalOnly=True,
                             model="new-model", actionReference="f" * 64)
                route.fulfill(json={"status": "verified", "message": "Approved"})

            p.route("**/api/managed/apply", complete)
            click("Approve access and launch")
            expect(p.get_by_text("Hermes Desktop connected to Local Hermes.", exact=True)).to_be_visible()
            assert events[-2:] == ["approved", "launch"]
            assert not errors, errors
            # Exercise the Docker decision and copy control through the real Setup view.
            p.unroute("**/api/overview", approval_overview)
            observed = {"absence": "docker-io-residue", "status": "Unknown", "paths": [],
                        "snapState": "absent", "socketState": "absent",
                        "packageStates": {"docker.io": "config-files"}, "containerCounts": None}

            def fresh_overview(route):
                route.fulfill(json={**route.fetch().json(), "managedDesktop": False, "clientIsolation": True,
                                    "desktopDisplay": "wayland", "x11IsolationRequired": False,
                                    "managedServiceInstalled": False, "managedInstallation": "Missing"})

            def docker_inventory(route):
                response = route.fetch()
                contents = response.json()
                contents["parts"]["docker"] = dict(observed)
                route.fulfill(json=contents)

            def no_service(route):
                route.fulfill(json={"environments": []})

            p.route("**/api/overview", fresh_overview)
            p.route("**/api/inventory", docker_inventory)
            p.route("**/api/files/status?*", no_service)
            p.set_viewport_size({"width": 420, "height": 800})
            p.reload()
            p.evaluate("Object.defineProperty(navigator, 'clipboard', {value:{writeText: async v => window.copied = v}})")
            count = len(actions)
            panel = p.get_by_role("region", name="Setup step")
            expect(panel.get_by_text("Purging can delete Docker", exact=False)).to_be_visible()
            panel.get_by_role("button", name="Copy", exact=False).click()
            assert p.evaluate("window.copied") == "sudo apt-get purge docker.io"
            assert len(actions) == count
            observed.update(absence="unverified", snapState="unknown")
            panel.get_by_role("button", name="Check again", exact=True).click()
            expect(panel.get_by_text("Purging can delete Docker", exact=False)).to_have_count(0)
            assert len(actions) == count
            observed.update(absence="absent", snapState="absent", status="Not detected")
            panel.get_by_role("button", name="Check again", exact=True).click()
            test("Review Docker installation", "docker")
            assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
            print("PASS", len(actions), "action mappings")
        except:
            print("Last action", actions[-1] if actions else None, "errors", errors)
            print(p.locator("body").inner_text()[:500])
            raise
        finally:
            b.close()
            srv.shutdown()

# Exercise real plan responses separately from the intercepted action mappings.

check_decisions()
check_session_controls()
