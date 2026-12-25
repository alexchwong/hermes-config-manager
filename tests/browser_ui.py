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
    installed_llm = False
    active_llm = False

    def fixture_scan(*args):
        result = original_scan(*args)
        parts = result["parts"]
        if native:
            parts["hermes"].update(status="Installed", version="1.0.4")
            parts["docker"].update(status="Installed", version="25.0.5", engineApi="1.44", compatibility="Meets API baseline")
            parts["studio"].update(runtime="stopped" if stopped_studio else "running",
                                   runningVersion=None if stopped_studio else "0.4.21-2")
            if installed_llm:
                parts["llm"].update(status="Installed", sharedOnly=False, newestInstalledVersion="0.1.5-1")
            parts["llm"].update(runtime="running", runningVersion=None)
            if active_llm:
                parts["units"]["runtime"] = "active"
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
            select("LM Studio & llmster")
            if native:
                studio_upgrade_reason = "Applications is writable by a shared or unverified group."

                def version_check(route):
                    app = route.request.post_data_json["app"]
                    installed, latest = {"studio": ("0.4.30-2", "0.4.31-1"), "hermes": ("1.0.4", "1.0.6"),
                                         "llm": ("0.1.5-1", "0.1.5-1")}[app]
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
                select("LM Studio & llmster")
            else:
                expect(button("Check for updates")).to_have_count(0)
            click("llmster (WSL)" if "WSL2" in platform else "llmster")
            expect(detail).to_contain_text("Only the shared lms command was found.")
            expect(detail).to_contain_text(str(shared_cli))
            expect(detail).to_contain_text("Unknown")
            select("Managed Hermes")
            if "WSL2" in platform:
                select("Independent Hermes")
                click("Windows Desktop")
                click("Check Windows")
                expect(detail).to_contain_text("Download Windows helper")
                click("Core")
                select("LM Studio & llmster")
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
            if native:
                page.route("**/api/models/detect", lambda route: route.fulfill(json={"controls": {"parallel": True, "generation": True}, "models": [
                    dict(key="fixture", maximum=8192, loaded=4096, instances=1, kv=True, gpu=None),
                    dict(key="tiny", maximum=1024, instances=0)]}))
            click("Configure")
            if native:
                expect(detail.locator("[name=context]")).to_have_value("4096")
                slider = detail.get_by_role("slider", name="Context length slider")
                expect(slider).to_have_attribute("max", "8192")
                expect(detail).to_contain_text("8,192 tokens")
                expect(detail).to_contain_text("Enabled")
                expect(detail.locator("[name=gpu]")).to_have_value("0")
                slider.press("End")
                expect(detail.locator("[name=context]")).to_have_value("8192")
                expect(detail.locator("[name=max_tokens]")).to_have_count(0)
                temperature_mode = detail.get_by_label("Temperature mode")
                temperature_slider = detail.get_by_role("slider", name="Temperature slider")
                expect(temperature_mode).to_have_value("Use default")
                expect(temperature_slider).to_be_hidden()
                detail.locator("[name=context]").fill("5000")
                expect(slider).to_have_value("5000")
                temperature_mode.select_option("Custom")
                expect(temperature_slider).to_have_attribute("max", "1")
                temperature_slider.press("Home")
                expect(detail.locator("[name=temperature]")).to_have_value("0")
                temperature_slider.press("End")
                expect(detail.locator("[name=temperature]")).to_have_value("1")
                click("Reset overrides")
                expect(detail.locator("[name=temperature]")).to_have_value("")
                expect(temperature_mode).to_have_value("Use default")
                expect(temperature_slider).to_be_hidden()
                expect(slider).to_have_value("4096")
                detail.locator("[name=availableModel]").select_option("tiny")
                expect(detail.locator("[name=context]")).to_have_value("1024")
                expect(slider).to_have_attribute("max", "1024")
                expect(detail).not_to_contain_text("4,096 tokens")
                detail.locator("[name=context]").fill("1025")
                click("Review source")
                expect(detail.locator(".hc-error")).to_contain_text("1,024 tokens")
                detail.locator("[name=availableModel]").select_option("Enter manually")
                expect(detail).to_contain_text("Model maximum unknown")
                expect(slider).to_have_attribute("max", "262144")
            else:
                expect(button("Refresh models")).to_have_count(0)
            page.locator("[name=model]").fill("sample")
            click("Review source")
            expect(detail).to_contain_text("sample")
            click("Cancel")
            if native:
                click("Save preset only")
                expect(detail).to_contain_text("Save a model preset for later use.")
                confirm()
                saved = json.loads(state_file.read_text())
                assert saved["source"] == "unconfigured" and saved["presets"]["sample"]["model"] == "sample"
                state_file.write_text(json.dumps({"source": "cloud", "presets": {
                    "fixture": {"source": "native", "model": "fixture", "context": 4000, "gpu": .75,
                                "generation": {"temperature": 1.5, "max_tokens": 512}},
                    "tiny": {"source": "native", "model": "tiny", "context": 1024, "gpu": "off",
                             "generation": {"temperature": 0}},
                }}))
                page.reload()
                click("Inference")
                click("Configure")
                expect(detail.locator("[name=context]")).to_have_value("4000")
                expect(detail.locator("[name=gpu]")).to_have_value("75")
                expect(detail.locator("[name=temperature]")).to_have_value("1.5")
                expect(detail).to_contain_text("Temperature 1.5 is outside 0–1")
                click("Review source")
                expect(detail.locator(".hc-error")).to_contain_text("Choose Use default or enter a temperature")
                detail.locator("[name=availableModel]").select_option("tiny")
                expect(detail.locator("[name=temperature]")).to_have_value("0")
                detail.locator("[name=availableModel]").select_option("fixture")
                temperature_mode.select_option("Use default")
                expect(temperature_slider).to_be_hidden()
                with page.expect_request("**/api/models/plan") as request:
                    click("Review source")
                assert request.value.post_data_json["generation"] == {}
                click("Cancel")
                expect(temperature_mode).to_have_value("Use default")
                expect(temperature_slider).to_be_hidden()
                saved_sources = state_file.read_bytes()
                state_file.write_text(json.dumps({"source": "native", "model": "fixture", "context": 4096, "gpu": "off"}))
                active_llm = True
                page.set_viewport_size({"width": 420, "height": 800})
                page.reload()
                click("Inference")
                select("llmster")
                click("Edit settings")
                detail.locator("[name=context]").fill("8192")
                detail.locator("[name=gpuExact]").fill("37.5")
                click("Refresh models")
                expect(detail.locator("[name=context]")).to_have_value("8192")
                expect(detail.locator("[name=gpuExact]")).to_have_value("37.5")
                with patch("hcm.models.reload_review", return_value={"loaded": {"context": 4096},
                           "effect": "Reloading interrupts Local requests. Save current work first."}):
                    click("Review changes")
                    review = page.get_by_role("region", name="Apply Local settings?")
                    expect(review).to_contain_text("4,096 tokens → 8,192 tokens")
                    expect(review).to_contain_text("37.50%")
                    expect(review.get_by_role("button", name="Apply and reload")).to_be_enabled()
                    expect(review.get_by_role("button", name="Cancel")).to_be_focused()
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    page.keyboard.press("Escape")
                    expect(review).to_have_count(0)
                    expect(button("Review changes")).to_be_focused()
                    expect(detail.locator("[name=context]")).to_have_value("8192")
                    click("Review changes")
                    review.get_by_role("button", name="Save preset only", exact=True).click()
                    expect(page.locator(".hc-banner")).to_contain_text("Model preset saved for later use.")
                    saved = json.loads(state_file.read_text())
                    assert saved["context"] == 4096 and saved["presets"]["fixture"]["context"] == 8192
                state_file.write_bytes(saved_sources)
                active_llm = False
                page.set_viewport_size({"width": 1366, "height": 768})
                click("Rescan")
            click("Components")
            select("LM Studio & llmster")
            click("Model services")
            expect(detail).to_contain_text("Not configured")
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
                select("LM Studio & llmster")
                for label in ("Installed 0.4.21-2", "Installed 0.4.30-2 · Newest installed", "Running — 0.4.21-2",
                              "Running — version unknown", "Both LM Studio and llmster were detected running.",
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
                stopped_studio = installed_llm = True
                click("Rescan")
                select("LM Studio & llmster")
                image = home / "LM-Studio-0.4.21-2-x64.AppImage"

                def trash_preview(route):
                    assert route.request.post_data_json == {"path": str(image)}
                    route.fulfill(json={"code": "fixture", "path": str(image), "effect": "Move only this AppImage to Trash"})

                page.route("**/api/studio-remove/plan", trash_preview)
                click("Move to Trash · 0.4.21-2")
                expect(detail).to_contain_text(str(image))
                click("Cancel")
                assert image.exists()
                click("llmster")
                click("Check for updates")
                expect(detail).to_contain_text("Up to date")
                for width in (360, 1366):
                    page.set_viewport_size({"width": width, "height": 760})
                    assert_actions_fit("Check again")
                    expect(detail.get_by_role("button", name="Upgrade", exact=False)).to_have_count(0)
                    expect(detail.get_by_role("button", name="Upgrade", exact=False)).to_have_count(0)
                def llm_preview(route):
                    assert route.request.post_data_json == dict(action="update", source="native", targetVersion="0.1.6-1")
                    route.fulfill(json={"code": "fixture", "effect": "Update test runtime"})

                page.route("**/api/versions/check", lambda route: route.fulfill(
                    json={"latest": "0.1.6-1", "status": "Newer version available"}))
                page.route("**/api/models/plan", llm_preview)
                click("Check again")
                click("Upgrade to 0.1.6-1")
                expect(detail).to_contain_text("Update test runtime")
                click("Cancel")

                def local_models(route):
                    response = route.fetch().json()
                    route.fulfill(json={**response, "modelReference": "c" * 64})

                def review_studio_connection(route):
                    assert route.request.post_data_json == {"operation": "model-bind", "environment": "local",
                                                           "reference": "c" * 64, "modelVendor": "lmstudio"}
                    route.fulfill(json={"code": "fixture", "effect": "Approve the Linux LM Studio listener"})

                page.route("**/api/files/status?*", lambda route: route.fulfill(json={
                    "modelReference": "c" * 64, "environments": [{"environment": "local"}, {"environment": "cloud"}]}))
                page.route("**/api/models", local_models)
                page.route("**/api/managed/plan", review_studio_connection)
                click("Inference")
                select("LM Studio")
                click("Review model access")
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
