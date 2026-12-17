"""Optional Chromium integration check. Run PYTHONPATH=. python3 tests/browser_ui.py."""

import json
import os
from pathlib import Path
import shutil
import tempfile
import threading

from playwright.sync_api import sync_playwright, expect

from hcm.server import LocalServer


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
    with LocalServer(home, state, platform) as server:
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

            expect(detail).to_contain_text("Hermes Agent")
            assert not page.evaluate("location.hash")
            click("Manage")
            expect(detail).to_contain_text("Reinstall")
            click("Back")
            click("Support")
            select("Spawn agent")
            click("Install")
            expect(page.locator(".hc-error")).to_contain_text("workspace")
            click("Agents")
            expect(detail).to_contain_text("local-agents/default/input")
            expect(detail).to_contain_text("Unconfined")
            select("atlas")
            expect(detail).to_contain_text("cloud-agents/atlas/input")
            expect(detail).to_contain_text("Cloud")
            expect(detail).to_contain_text("Docker")
            click("Workspace")
            click("Review workspace")
            expect(button("Components")).to_be_disabled()
            click("Cancel")
            assert not (home / "hermes-work").exists()
            click("Review workspace")
            confirm()
            select("atlas")
            click("Edit folders")
            page.locator("[name=input]").fill("../unsafe")
            click("Review folders")
            expect(page.locator(".hc-error")).to_contain_text("distinct")
            page.locator("[name=input]").fill("requests")
            click("Review folders")
            click("Cancel")
            expect(page.locator("[name=input]")).to_have_value("requests")
            click("Review folders")
            confirm()
            assert (home / "hermes-work/cloud-agents/atlas/requests").is_dir()
            assert (home / "hermes-work/cloud-agents/atlas/output").is_dir()
            page.reload()
            click("Agents")
            select("atlas")
            expect(detail).to_contain_text("atlas/requests")
            click("Kanban")
            expect(detail.locator("[name=agent0]")).to_be_checked()
            expect(detail.locator("[name=agent1]")).not_to_be_checked()
            click("Privacy")
            select("atlas")
            assert "never-render-this-value" not in page.content()
            page.get_by_label("TEST_KEY").check()
            click("Review key removal")
            assert "never-render-this-value" not in page.content()
            confirm()
            assert "TEST_KEY" not in (profile / ".env").read_text()
            click("Inference")
            click("Configure")
            page.locator("[name=model]").fill("sample")
            click("Review source")
            expect(detail).to_contain_text("sample")
            click("Cancel")
            select("Cloud only")
            click("Use cloud only")
            confirm()
            assert json.loads((state / "model-source.json").read_text()) == {"source": "cloud"}
            click("System")
            select("watchdog")
            expect(detail).to_contain_text("cloud")
            if "WSL2" in platform:
                select("Windows helper")
                with page.expect_download() as file:
                    page.get_by_text("Download Windows helper", exact=True).click()
                assert file.value.suggested_filename == "hermes-config-manager-windows.ps1"
                select("Desktop connection")
                expect(detail.locator("[name=port]")).to_have_value("2222")
            click("Checks")
            select("Agent confinement")
            click("Run checks")
            expect(detail).to_contain_text("atlas")
            click("Recovery")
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
            select("Hermes Agent")
            expect(detail).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            detail.get_by_role("button", name="Components", exact=True).click()
            expect(detail).not_to_be_visible()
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
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), headless=True)
        os.environ["WSL_DISTRO_NAME"] = "Ubuntu"
        for label in ("Native Ubuntu", "Windows 11 / WSL2 Ubuntu"):
            with tempfile.TemporaryDirectory() as directory:
                exercise(browser, Path(directory), label)
        browser.close()
