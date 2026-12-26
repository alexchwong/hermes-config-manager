"""Optional Chromium integration check. Run PYTHONPATH=. python3 tests/browser_ui.py."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch

from playwright.sync_api import sync_playwright, expect

from hcm.server import LocalServer
from hcm import inventory


def exercise(browser, home, platform):
    state = home / "state"
    profile = home / ".hermes/profiles/atlas"
    profile.mkdir(parents=True)
    (home / ".hermes/config.yaml").write_text(
        json.dumps(
            {
                "model": {"provider": "lmstudio", "base_url": "http://127.0.0.1:1234/v1"},
                "terminal": {"backend": "local"},
            }
        )
    )
    (profile / "config.yaml").write_text(
        json.dumps({"model": {"provider": "openai-codex"}, "terminal": {"backend": "docker"}})
    )
    (profile / ".env").write_text("TEST_KEY=never-render-this-value\n")
    shared_cli = home / ".lmstudio/bin/lms"
    shared_cli.parent.mkdir(parents=True)
    shared_cli.write_text("#!/bin/sh\nexit 0\n")
    shared_cli.chmod(0o700)
    native = "WSL2" not in platform
    if native:
        for version in ("0.4.21-2", "0.4.30-2"):
            (home / f"LM-Studio-{version}-x64.AppImage").touch()

    original_scan = inventory.scan
    stopped_studio = False

    def fixture_scan(*args):
        result = original_scan(*args)
        parts = result["parts"]
        if native:
            parts["hermes"].update(status="Installed", version="1.0.4")
            parts["docker"].update(status="Installed", version="25.0.5", engineApi="1.44", compatibility="Meets API baseline")
            parts["studio"].update(runtime="stopped" if stopped_studio else "running",
                                   runningVersion=None if stopped_studio else "0.4.21-2")
            system, user = (parts["units"]["scopes"][scope] for scope in ("system", "user"))
            system["managerReachable"] = True
            system["units"][0].update(state="inactive", load="loaded")
            system["units"][1].update(state="active", load="loaded", subState="waiting")
            user["managerReachable"] = False
            for unit in user["units"]:
                unit.update(state=None, load=None, subState=None, startup=None)
            parts["libatomic"].update(status="Installed", version="1:12-1ubuntu1", candidateVersion="1:12-1ubuntu2",
                                      versionSource="APT local package lists", updateState="newer")
        return result

    with patch.object(inventory, "scan", side_effect=fixture_scan), LocalServer(home, state, platform) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        page.set_default_timeout(7000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "console",
            lambda event: errors.append(event.text) if "Content Security Policy" in event.text else None,
        )
        page.on(
            "response", lambda response: errors.append(response.url) if response.status in (404, 500) else None
        )
        try:
            page.goto("http://" + server.authority + "/#" + server.token)
            detail = page.locator(".hc-detail")

            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            def click(name):
                button(name).click()

            def select(name):
                page.locator(".hc-list button").filter(has_text=name).first.click()

            def confirm():
                click("Confirm")
                expect(page.locator(".hc-banner")).to_contain_text("verified")

            expect(page.get_by_role("button", name="Agents", exact=True)).to_have_attribute("aria-current", "page")
            expect(page.get_by_role("button", name="Open Local Safe", exact=True)).to_be_visible()
            click("Components")
            expect(detail).to_contain_text("One protected installation for Local and Cloud")
            assert not page.evaluate("location.hash")
            expect(page.locator(".hc-nav button")).to_have_text(["Components", "Agents", "Inference", "Checks", "File Browser"])
            expect(page.locator(".hc-list button")).to_have_count(4)
            select("LM Studio")
            if native:
                studio_upgrade_reason = "Applications is writable by a shared or unverified group."

                def version_check(route):
                    app = route.request.post_data_json["app"]
                    installed, latest = {"studio": ("0.4.30-2", "0.4.31-1"), "hermes": ("1.0.4", "1.0.6")}[app]
                    assert route.request.post_data_json["installed"] == installed
                    result = {"latest": latest, "status": "Up to date" if latest == installed else "Newer version available"}
                    if app == "studio" and studio_upgrade_reason:
                        result["upgradeReason"] = studio_upgrade_reason
                    route.fulfill(json=result)

                def assert_actions_fit(*labels):
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    for label in labels:
                        assert button(label).bounding_box()["height"] < 55

                def assert_upgrade_layout(label, guide):
                    for width in (1366, 360):
                        page.set_viewport_size({"width": width, "height": 760})
                        assert_actions_fit(label, "Check again")
                        upgrade = button(label).bounding_box()
                        vendor = detail.get_by_role("link", name=guide).bounding_box()
                        assert vendor["y"] >= upgrade["y"] + upgrade["height"]
                        expect(button("Manage")).to_have_count(0)
                    page.set_viewport_size({"width": 1366, "height": 768})

                page.route("**/api/versions/check", version_check)
                click("Check for updates")
                expect(detail).to_contain_text("Newer version available")
                expect(detail).to_contain_text(studio_upgrade_reason)
                expect(button("Upgrade to 0.4.31-1")).to_have_count(0)
                expect(detail.get_by_role("link", name="Official LM Studio download")).to_be_visible()
                expect(detail).to_contain_text(studio_upgrade_reason)
                expect(button("Upgrade to 0.4.31-1")).to_have_count(0)
                studio_upgrade_reason = ""
                click("Check again")
                expect(detail).to_contain_text("0.4.31-1")
                assert_upgrade_layout("Upgrade to 0.4.31-1", "Official LM Studio download")
                def studio_preview(route):
                    assert route.request.post_data_json == {"targetVersion": "0.4.31-1"}
                    route.fulfill(json={"code": "fixture", "targetVersion": "0.4.31-1", "effect": "Keep existing AppImages"})

                page.route("**/api/studio-upgrade/plan", studio_preview)
                click("Upgrade to 0.4.31-1")
                expect(detail).to_contain_text("Keep existing AppImages")
                click("Cancel")
                select("Docker & sandbox")
                expect(detail).to_contain_text("Meets API baseline")
                expect(detail).not_to_contain_text("Update availability")
                expect(button("Check for updates")).to_have_count(0)
                select("LM Studio")
            else:
                expect(button("Check for updates")).to_have_count(0)
            expect(detail.get_by_role("button", name="llmster")).to_have_count(0)
            select("Managed Hermes")
            if "WSL2" in platform:
                select("Independent Hermes")
                click("Windows Desktop")
                click("Check Windows")
                expect(detail).to_contain_text("Download Windows helper")
                click("Core")
                select("LM Studio")
                expect(detail).not_to_contain_text("LM Studio process")
                expect(detail).not_to_contain_text("Newest installed")
                select("Independent Hermes")
            else:
                def desktop_release(route):
                    assert route.request.post_data_json == {"app": "desktop-linux"}
                    route.fulfill(json={"latest": "1.2.4", "architecture": "x86_64", "status": "Package identified"})

                with page.expect_response(lambda response: response.url.endswith("/api/versions/check")):
                    page.route("**/api/versions/check", desktop_release)
                    click("Desktop")
                    click("Check official Linux release")
                expect(detail).to_contain_text("Package identified")
                expect(detail).to_contain_text("1.2.4")
                page.unroute("**/api/versions/check", desktop_release)
                select("Independent Hermes")
                expect(button("Upgrade Hermes Agent")).to_have_count(0)
            expect(detail.get_by_text("Reinstall", exact=True)).to_have_count(0)
            expect(detail.get_by_text("Update", exact=True)).to_have_count(0)
            click("Support")
            expect(page.get_by_text("Spawn agent", exact=True)).to_have_count(0)
            click("Agents")
            click("Manage")
            expect(detail).to_contain_text("Cloud Hermes")
            select("Local Hermes")
            expect(detail).to_contain_text("Library copy read only and Safe read and write")
            expect(page.get_by_text("Add agent", exact=True)).to_have_count(0)
            assert not (home / "hermes-work").exists()
            assert "never-render-this-value" not in page.content()
            assert "TEST_KEY" in (profile / ".env").read_text()
            state_file = state / "model-source.json"
            state_file.write_text(json.dumps({"source": "cloud"}))
            click("Inference")
            expect(page.get_by_text("Cloud only", exact=True)).to_have_count(0)
            expect(page.locator(".hc-list")).to_contain_text("Model servers")
            expect(page.get_by_role("button", name="Save preset")).to_have_count(0)
            assert json.loads(state_file.read_text()) == {"source": "cloud"}
            click("Components")
            select("LM Studio")
            click("Model services")
            expect(detail.get_by_role("button", name="Start service")).to_have_count(0)
            if "WSL2" in platform:
                click("Support")
                select("Windows helper")
                with page.expect_download() as file:
                    page.get_by_text("Download Windows helper", exact=True).click()
                assert file.value.suggested_filename == "hermes-config-manager-windows.ps1"
                select("Desktop connection")
                expect(detail.locator("[name=port]")).to_have_value("2222")
            click("Checks")
            select("Agent confinement")
            click("Run checks")
            expect(detail).to_contain_text("Cloud Hermes")
            expect(detail).to_contain_text("Local Hermes")
            expect(detail).not_to_contain_text("atlas")
            backup = state / ("authorized-keys-" + "a" * 64 + ".bak")
            backup.write_text("# Disposable recovery fixture\n")
            backup.chmod(0o600)
            operation = state / ("service-" + "b" * 64 + ".json")
            operation.write_text(json.dumps({"status": "verified", "message": "never-render-fixture"}))
            operation.chmod(0o600)
            click("Recovery")
            expect(detail).to_contain_text("Backup and recovery")
            expect(page.locator("[name=file0]")).to_have_count(0)
            select("Maintenance backups")
            page.locator("[name=file0]").check()
            click("Review removal")
            expect(button("Confirm")).to_be_disabled()
            page.locator("[name=confirmation]").fill("REMOVE BACKUPS")
            expect(button("Confirm")).to_be_enabled()
            click("Cancel")
            click("Activity")
            with page.expect_download() as file:
                click("Download report")
            report = file.value.path().read_text()
            assert json.loads(report)["operations"] and "never-render" not in report
            page.set_viewport_size({"width": 360, "height": 760})
            click("Components")
            if native:
                select("LM Studio")
                for label in ("Installed 0.4.21-2", "Installed 0.4.30-2 · Newest installed", "Running — 0.4.21-2",
                              "System units: watchdog is active without an active service.", "Manager unreachable"):
                    expect(detail).to_contain_text(label)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                detail.get_by_role("button", name="Components", exact=True).click()
                click("Support")
                select("libatomic1")
                for label in ("1:12-1ubuntu1", "1:12-1ubuntu2", "comparison only", "Local package lists may be stale"):
                    expect(detail).to_contain_text(label)
                expect(detail.get_by_text("Update", exact=True)).to_have_count(0)
                detail.get_by_role("button", name="Components", exact=True).click()
                click("Core")
            page.locator(".hc-list button").filter(has_text="Independent Hermes").press("Enter")
            expect(detail).to_be_visible()
            detail.get_by_role("button", name="Gateway", exact=True).press("Enter")
            expect(detail.get_by_role("button", name="Gateway", exact=True)).to_be_focused()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.get_by_role("button", name="Rescan", exact=True).click()
            expect(detail).to_contain_text("Hermes Gateway")
            detail.get_by_role("button", name="Components", exact=True).click()
            expect(detail).not_to_be_visible()
            if native:
                stopped_studio = True
                click("Rescan")
                select("LM Studio")
                image = home / "LM-Studio-0.4.21-2-x64.AppImage"

                def trash_preview(route):
                    assert route.request.post_data_json == {"path": str(image)}
                    route.fulfill(json={"code": "fixture", "path": str(image), "effect": "Move only this AppImage to Trash"})

                page.route("**/api/studio-remove/plan", trash_preview)
                click("Move to Trash · 0.4.21-2")
                expect(detail).to_contain_text(str(image))
                click("Cancel")
                assert image.exists()

                def local_models(route):
                    response = route.fetch().json()
                    route.fulfill(json={**response, "modelReference": "c" * 64})

                key = "hcm-" + "a"*16
                def review_studio_connection(route):
                    request = route.request.post_data_json
                    assert request == {"operation": "assign-servers", "reference": "c"*64, "assignments": {key: "local"}}
                    route.fulfill(json={**request, "code": "fixture", "effect": "Approve the Linux LM Studio listener"})

                page.route("**/api/files/status?*", lambda route: route.fulfill(json={
                    "serverReview": "c"*64, "localServers": [dict(id=key, role="neither", port=1234, listening=True)],
                    "environments": [dict(environment=role, running=False) for role in ("local", "cloud")]}))
                page.route("**/api/models", local_models)
                page.route("**/api/overview", lambda route: route.fulfill(json={**route.fetch().json(),
                        "managedServiceInstalled": True, "serviceVersion": "current", "managedInstallation": "Installed"}))
                click("Rescan")
                page.route("**/api/managed/plan", review_studio_connection)
                click("Inference")
                select("Model servers")
                click("Choose Local")
                click("Review assignments")
                expect(detail).to_contain_text("Approve the Linux LM Studio listener")
                click("Cancel")
            assert not errors, errors
            print("PASS", platform)
        except Exception:
            print(page.locator("body").inner_text()[-1300:], errors)
            raise
        finally:
            page.close()
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    env = os.environ.copy()
    env.pop("HCM_UI", None)
    manager = subprocess.run([sys.executable, str(Path(__file__).with_name("browser_manager.py"))], env=env)
    os.environ["HCM_UI"] = "preserved"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), headless=True)
        os.environ["WSL_DISTRO_NAME"] = "Ubuntu"
        for label in ("Native Ubuntu", "WSL2 Ubuntu"):
            with tempfile.TemporaryDirectory() as directory:
                exercise(browser, Path(directory), label)
        browser.close()
    sys.exit(manager.returncode)
