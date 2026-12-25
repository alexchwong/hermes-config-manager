"""Playwright check of the real File Browser and its protected service transport."""
from contextlib import closing
from pathlib import Path
import os
from unittest.mock import patch
import re
import shutil
import tempfile
import threading
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright

from test_managed_files import FilesFixture
from test_managed_folders import enable_folders
from hcm import managed_runtime
from hcm.store_files import MoveDeadline


files_label = "File Browser"


def prepare(page):
    if files_label == "File System":
        page.route("**/api/inventory", lambda route: route.fulfill(json={}))
        page.route("**/api/overview", lambda route: route.fulfill(json=dict(
            managedInstallation="Installed", managedServiceInstalled=True,
            serviceVersion="current", appVersion="0.1.0-dev", platform="Ubuntu")))
        page.route("**/api/versions/check", lambda route: route.fulfill(json={"status":"Unavailable","latest":None}))
        page.route("**/api/files/status?*", lambda route: route.fulfill(json=dict(
            checkedAt=1, reference="a"*64, environments=[
                dict(environment="cloud", running=True, stopReference="b"*64),
                dict(environment="local", running=False)])))


def exercise(browser, fixture, width):
    page = browser.new_page(viewport={"width": width, "height": 760}, accept_downloads=True)
    page.set_default_timeout(8000)
    page.on("pageerror", lambda error: print("Browser error:", error))
    requests = []
    mark = threading.Event()
    release = threading.Event()
    previous = fixture.broker.preflight

    def delay_library(store):
        if store in ("imports", "library") and not mark.is_set():
            mark.set()
            release.wait(10)

    page.on("request", lambda request: requests.append(request.url))
    prepare(page)
    page.goto("http://" + fixture.server.authority + "/#" + fixture.server.token)
    try:
        fixture.broker.preflight = delay_library
        opened = len(requests)
        page.get_by_role("button", name=files_label, exact=True).click()
        library = page.get_by_role("button", name="Cloud Library", exact=True)
        safe = page.get_by_role("button", name="Local Safe", exact=True)
        expect(library).to_have_attribute("aria-pressed", "true")
        assert mark.wait(5)
        expect(page.locator('input[name="hcmFile"]')).to_have_count(0)
        release.set()
        expect(page.get_by_text("Cloud Library is read-only", exact=False)).to_be_visible()
        asked = [url.split("/api/files/")[1].split("?")[0] for url in requests[opened:] if "/api/files/" in url]
        # The start page may still be sending its own status request.
        assert "status" in asked[asked.index("list"):], asked
        expect(page.locator('[data-fs="move"], [data-fs="delete"], input[name="hcmFile"]')).to_have_count(0)
        access = page.locator(".hc-store-access")
        expect(access).to_contain_text("Read-only except retained folders")
        expect(access).to_contain_text("Read-only published copy")
        (fixture.cloud / "profiles/researcher/imports/drafts").mkdir(parents=True)
        page.get_by_role("button", name="Cloud Imports", exact=True).click()
        expect(page.get_by_role("button", name="Upload here")).to_be_disabled()
        expect(access).to_contain_text("Read and write inside an agent folder")
        expect(access).to_contain_text("No access")
        for profile in ("default", "researcher"):
            expect(page.locator(f'[data-path="{profile}"] [data-status="active"]')).to_have_text("Active")
        page.locator('[data-path="researcher"]').click()
        expect(page.get_by_role("treeitem", name="drafts", exact=True)).to_be_visible()
        expect(page.locator(".hc-folder-status")).to_have_count(2)
        expect(page.locator('[data-fs="retained"], [data-fs="folder-archives"]')).to_have_count(0)
        fixture.broker.preflight = previous
        mark.clear()
        release.clear()

        page.locator('input[name="hcmFile"]').set_input_files({
            "name": "note.md",
            "mimeType": "text/markdown",
            "buffer": b"# Synthetic heading\n\n- First\n\n<img src=https://example.test/no>\n",
        })
        page.get_by_role("button", name="Confirm upload", exact=True).click()
        expect(page.get_by_text("/opt/data/profiles/researcher/imports/note.md", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Copy path")).to_be_visible()
        page.get_by_role("button", name="Close", exact=True).click()
        page.get_by_role("treeitem", name="note.md", exact=True).click()
        expect(page.get_by_role("heading", name="Synthetic heading")).to_be_visible()
        expect(page.get_by_text("<img src=https://example.test/no>", exact=True)).to_be_visible()
        assert not any("example.test" in request for request in requests)

        page.locator('input[name="hcmFile"]').set_input_files({
            "name": "note.md", "mimeType": "text/markdown", "buffer": b"# Synthetic heading updated\n",
        })
        page.get_by_role("button", name="Confirm upload", exact=True).click()
        replace = page.get_by_role("button", name="Replace", exact=True)
        expect(replace).to_be_visible()
        with fixture.broker.lock:
            for key, ticket in fixture.broker.tickets.items():
                fixture.broker.tickets[key] = (0, *ticket[1:])
        replace.click()
        review_again = page.get_by_role("button", name="Review destination", exact=True)
        expect(review_again).to_be_visible()
        assert (fixture.cloud / "profiles/researcher/imports/note.md").read_bytes().startswith(b"# Synthetic heading\n")
        review_again.click()
        expect(replace).to_be_visible()
        fixture.broker.preflight = delay_library
        replace.click()
        assert mark.wait(5)
        expect(page.locator('input[name="hcmFile"]')).to_have_count(0)
        release.set()
        page.get_by_role("button", name="Close", exact=True).click()
        if width < 650:
            page.get_by_role("button", name="Back to explorer").click()
        page.get_by_role("treeitem", name="note.md", exact=True).click()
        expect(page.get_by_role("heading", name="Synthetic heading updated")).to_be_visible()
        mark.clear()
        release.clear()

        fixture.broker.preflight = delay_library
        if width < 650:
            page.get_by_role("button", name="Back to explorer").click()
        page.get_by_role("treeitem", name="note.md", exact=True).click()
        assert mark.wait(5)
        safe.focus()
        safe.press("Enter")
        release.set()
        expect(safe).to_have_attribute("aria-pressed", "true")
        expect(page.get_by_role("heading", name="Synthetic heading")).to_have_count(0)
        expect(page.get_by_text("This folder is empty.")).to_be_visible()

        page.locator('input[name="hcmFile"]').set_input_files({
            "name": "note.md", "mimeType": "text/markdown", "buffer": b"# In the Safe\n",
        })
        page.get_by_role("button", name="Confirm upload", exact=True).click()
        page.get_by_role("button", name="Close", exact=True).click()
        page.get_by_role("treeitem", name="note.md", exact=True).click()
        with page.expect_download() as download:
            page.get_by_role("button", name="Download note.md").click()
        assert Path(download.value.path()).read_bytes() == b"# In the Safe\n"
        assert (fixture.cloud / "profiles/researcher/imports/note.md").read_bytes().startswith(b"# Synthetic heading")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        (fixture.directory / "safe" / "Archive" / "2026").mkdir(parents=True)
        if width < 650:
            page.get_by_role("button", name="Back to explorer").click()
        page.get_by_role("button", name="Refresh", exact=True).click()
        page.get_by_role("treeitem", name="note.md", exact=True).click()
        page.get_by_role("button", name="Move to…").click()
        picker = page.get_by_role("group", name="Destination folders")
        picker.get_by_role("button", name="Expand Archive", exact=True).press("Enter")
        picker.get_by_role("button", name="2026", exact=True).press("Enter")
        page.get_by_role("button", name="Move here", exact=True).click()
        expect(page.get_by_text("note.md · Moved", exact=True)).to_be_visible()
        assert (fixture.directory / "safe/Archive/2026/note.md").read_bytes() == b"# In the Safe\n"
        assert not (fixture.directory / "safe/note.md").exists()

        page.get_by_role("button", name="Close", exact=True).click()
        if width < 650:
            page.get_by_role("button", name="Back to explorer").click()
        oversized = fixture.directory / "safe" / "Oversized"
        oversized.mkdir()
        for index in range(5_001):
            (oversized / f"Entry {index:04d}.txt").touch()
        refresh = page.get_by_role("button", name="Refresh", exact=True)
        refresh.click()
        folder = page.get_by_role("treeitem", name="Oversized", exact=True)
        folder.click()
        expect(page.get_by_role("status").filter(has_text="at most 5,000 entries")).to_be_visible()
        expect(page.get_by_role("button", name="Backups", exact=True)).to_be_visible()
        leaf = page.get_by_role("treeitem", name="Entry 0000.txt", exact=True)
        expect(leaf).to_have_count(0)
        (oversized / "Entry 5000.txt").unlink()
        refresh.click()
        expect(leaf).to_be_visible()
        expect(folder).to_have_attribute("aria-selected", "true")
        if width >= 650:
            tree = page.get_by_role("tree")
            bounds = tree.bounding_box()
            drag = page.evaluate_handle("new DataTransfer()")
            leaf.dispatch_event("dragstart", {"dataTransfer": drag})
            leaf.dispatch_event("dragover", {"dataTransfer": drag, "clientY": int(bounds["y"] + bounds["height"] - 1)})
            assert tree.evaluate("tree => tree.scrollTop") > 0
            leaf.press("Escape")
            assert (oversized / "Entry 0000.txt").exists()
        expect(page.get_by_role("button", name="Backups", exact=True)).to_have_count(0)
    finally:
        release.set()
        fixture.broker.preflight = previous
        page.close()


def queue(browser, fixture, width):
    root = fixture.directory / "safe"
    (root / "Archive").mkdir()
    (root / "notes.txt").write_bytes(b"original")
    (root / "table.csv").write_bytes(b"a,b\r\n")
    with browser.new_context(viewport={"width": width, "height": 840}, accept_downloads=True) as context:
        context.set_default_timeout(6000)
        page, other = context.new_page(), context.new_page()
        address = "http://" + fixture.server.authority + "/#" + fixture.server.token
        for tab in (page, other):
            prepare(tab)
            tab.goto(address)
            tab.get_by_role("button", name=files_label, exact=True).click()
            tab.get_by_role("button", name="Local Safe", exact=True).click()
            tab.get_by_role("treeitem", name="table.csv").click()

        def click(name, tab=page):
            tab.get_by_role("button", name=name, exact=True).click()

        def upload(name):
            page.locator('input[name="hcmFile"]').set_input_files({
                "name": name, "mimeType": "text/plain", "buffer": b"new",
            })
            click("Confirm upload")

        page.bring_to_front()
        order, held = [], []

        def gate(route):
            action = route.request.url.split("/api/files/")[1].split("?")[0]
            if action == "status":
                return route.fallback()
            if action in ("upload", "review", "move", "download"):
                assert not held, "another transfer started while one was pending"
                order.append(action)
                if action == "upload" and len(order) == 2:
                    held.append(route)
                    return
            route.continue_()

        page.route("**/api/files/**", gate)
        upload("brief.md")
        click("Back to files")
        if files_label == "File System":
            stops = []
            def stop(route):
                stops.append(route.request.post_data_json)
                page.route("**/api/files/status?*", lambda status: status.fulfill(json=dict(
                    checkedAt=2, reference="a"*64, environments=[
                        dict(environment="cloud", running=False),
                        dict(environment="local", running=False)])))
                route.fulfill(json={"status": "stopped"})
            page.route("**/api/managed/desktop/stop", stop)
            click("Managed Hermes")
            click("Stop Cloud Hermes")
            click("Stop")
            expect(page.locator("#outcome")).to_contain_text("Cloud Hermes stopped")
            assert stops == [dict(environment="cloud", reference="b"*64)]
            click(files_label)
            click("Managed Hermes")
            click(files_label)
        else:
            click("Agents")
            click("Open Cloud Imports")
            expect(page.locator("body")).to_contain_text(
                "Local Safe remains open. Finish the current operation before opening Cloud Imports.")
        expect(page.locator('button[data-store="safe"]')).to_have_attribute("aria-pressed", "true")
        assert len(held) == 1 and order == ["review", "upload"]
        click("Download table.csv", other)
        expect(other.get_by_text("Transfers are active", exact=False)).to_be_visible()
        other.close()
        expect(page.get_by_role("button", name="Cloud Library", exact=True)).to_be_disabled()
        if width < 650:
            back = page.get_by_role("button", name="Back to explorer")
            if back.is_visible():
                back.click()
        page.get_by_role("treeitem", name="notes.txt").click()
        click("Move to…")
        click("Archive")
        click("Move here")
        click("Back to files")
        page.get_by_role("treeitem", name="table.csv").click()
        click("Download table.csv")
        upload("draft.md")
        panel = page.locator(".hc-file-operation")
        expect(panel).to_contain_text("0 of 4 finished")
        assert order == ["review", "upload"]
        with page.expect_download() as result:
            held.pop().continue_()
        assert result.value.suggested_filename == "table.csv"
        assert result.value.path().read_bytes() == b"a,b\r\n"
        expect(panel).to_contain_text("4 of 4 finished")
        expect(panel).to_contain_text("Sent to browser")
        assert order == ["review", "upload", "move", "download", "review", "upload"]
        assert (root / "Archive/notes.txt").read_bytes() == b"original"
        click("Close")
        if files_label == "File System":
            click("Cloud Imports")
        else:
            click("Agents")
            click("Open Cloud Imports")
        expect(page.locator('button[data-store="imports"]')).to_have_attribute("aria-pressed", "true")
        expect(page.locator(".hc-store-access")).to_contain_text("inside an agent folder")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        click("Local Safe")
        order.clear()
        upload("next.md")
        click("Back to files")
        upload("brief.md")
        click("Stop remaining")
        held.pop().continue_()
        expect(panel).to_contain_text("Unstarted")
        assert order == ["review", "upload"]
        click("Close")
        order.clear()
        upload("hold.md")
        click("Back to files")
        page.get_by_role("treeitem", name="table.csv").click()
        click("Download table.csv")
        upload("after.md")
        (root / "table.csv").write_bytes(b"replacement")
        held.pop().continue_()
        expect(panel).to_contain_text("The selected file changed")
        assert order == ["review", "upload", "download"]
        expect(page.get_by_role("button", name="Continue remaining")).to_be_disabled()
        click("Refresh source")
        click("Continue remaining")
        expect(panel).to_contain_text("3 of 3 finished")
        assert (root / "after.md").read_bytes() == b"new"
        click("Close")
        order.clear()
        upload("brief.md")
        expect(panel).to_contain_text("Waiting for your decision")
        if files_label == "File System":
            for _ in range(2):
                click("Managed Hermes")
                click(files_label)
                expect(panel).to_contain_text("Waiting for your decision")
        click("Stop remaining")
        page.reload()
        click(files_label)
        assert order == ["review"]
        assert (root / "brief.md").read_bytes() == b"new"



def stale_upload(browser, fixture, width):
    root = fixture.directory / "safe"
    (root / "duplicate.txt").write_bytes(b"existing")
    page = browser.new_page(viewport={"width": width, "height": 840})
    prepare(page)
    page.goto("http://" + fixture.server.authority + "/#" + fixture.server.token)
    button = lambda name: page.get_by_role("button", name=name, exact=True)
    button("File System").click()
    button("Local Safe").click()
    page.locator('input[name="hcmFile"]').set_input_files([
        {"name": name, "mimeType": "text/plain", "buffer": b"new"}
        for name in ("duplicate.txt", "waiting.txt")
    ])
    button("Confirm upload").click()
    for pattern in ("**/api/overview", "**/api/files/status?*"):
        expect(button("Replace")).to_be_visible()
        page.route(pattern, lambda route: route.fulfill(status=503, json={"error": "Read unavailable"}), times=1)
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.locator("#stale-status")).to_be_visible()
        expect(button("Replace")).to_be_disabled()
        assert (root / "duplicate.txt").read_bytes() == b"existing"
        assert not (root / "waiting.txt").exists()
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.locator("#stale-status")).to_be_hidden()
    button("Skip").click()
    expect(page.locator(".hc-file-operation")).to_contain_text("2 of 2 finished")
    assert (root / "duplicate.txt").read_bytes() == b"existing"
    assert (root / "waiting.txt").read_bytes() == b"new"
    button("Close").click()
    page.route("**/api/files/review?*", lambda route: route.fulfill(status=409, json={
        "error": "The file operation was refused. Check the protected environment in Agents and reopen the store before retrying."
    }), times=1)
    page.locator('input[name="hcmFile"]').set_input_files(
        {"name": "refused.txt", "mimeType": "text/plain", "buffer": b"new"})
    button("Confirm upload").click()
    expect(page.locator(".hc-file-operation")).to_contain_text("Use Managed Hermes → Check recovery records")
    button("Close").click()
    page.locator('input[name="hcmFile"]').set_input_files(
        {"name": "duplicate.txt", "mimeType": "text/plain", "buffer": b"new"})
    button("Confirm upload").click()
    expect(button("Replace")).to_be_visible()
    status = dict(checkedAt=2, reference="b"*64, environments=[
        dict(environment="cloud", running=False), dict(environment="local", running=False)])
    page.route("**/api/files/status?*", lambda route: route.fulfill(json=status))
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(button("Replace")).to_have_count(0)
    assert (root / "duplicate.txt").read_bytes() == b"existing"
    status["incident"] = "b"*64
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(page.get_by_text("Browsing unavailable.", exact=False)).to_be_visible()
    page.close()

def direct_upload(browser, fixture, width):
    """Pick and drop at the root and two levels down. A changed folder receives nothing."""
    for store, label in (("safe", "Local Safe"),):
        root = fixture.directory / store
        (root / "Reports/2026").mkdir(parents=True)
        page = browser.new_page(viewport={"width": width, "height": 840})
        page.set_default_timeout(6000)
        sent = []
        page.on("request", lambda request: sent.append(request.url.split("/api/files/")[1].split("?")[0])
                if "/api/files/" in request.url and request.method == "POST" else None)
        prepare(page)
        page.goto("http://" + fixture.server.authority + "/#" + fixture.server.token)
        page.get_by_role("button", name=files_label, exact=True).click()
        page.get_by_role("button", name=label, exact=True).click()
        panel = page.locator(".hc-file-operation")

        def click(name):
            page.get_by_role("button", name=name, exact=True).click()

        def pick(name, content=b"picked"):
            page.locator('input[name="hcmFile"]').set_input_files({"name": name, "mimeType": "text/plain", "buffer": content})

        def drop(target, name):
            page.locator(f'[data-path="{target}"]').wait_for(state="attached")
            page.evaluate("""([path, name]) => {
                const row = [...document.querySelectorAll("[data-path]")].find(item => item.dataset.path === path);
                const data = new DataTransfer();
                data.items.add(new File(["dropped"], name));
                // Synthetic transfers have no file system entry.
                DataTransferItem.prototype.webkitGetAsEntry = () => ({ isFile: true });
                for (const kind of ["dragover", "drop"])
                    row.dispatchEvent(new DragEvent(kind, { bubbles: true, cancelable: true, dataTransfer: data }));
            }""", [target, name])

        expect(page.get_by_label(f"Upload to {label} root", exact=True)).to_have_count(1)
        pick("root.txt")
        click("Confirm upload")
        expect(panel).to_contain_text("root.txt · Saved")
        click("Close")
        page.get_by_role("treeitem", name="Reports").click()
        page.get_by_role("treeitem", name="2026").click()
        nested = page.get_by_label(f"Upload to {label} / Reports/2026", exact=True)
        expect(nested).to_have_count(1)
        # A folder can finish loading while the owner is still choosing a file.
        with page.expect_file_chooser() as chooser:
            nested.click()
        page.get_by_role("treeitem", name="2026").click()
        page.get_by_role("treeitem", name="2026").click()
        page.wait_for_timeout(200)
        chooser.value.set_files({"name": "nested.txt", "mimeType": "text/plain", "buffer": b"picked"})
        expect(panel).to_contain_text("Reports/2026/nested.txt")
        expect(panel).to_contain_text(f"Files go to {label} / Reports/2026.")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        click("Confirm upload")
        expect(panel).to_contain_text("Reports/2026/nested.txt · Saved")
        click("Reveal Reports/2026/nested.txt")
        assert (root / "Reports/2026/nested.txt").read_bytes() == b"picked"
        expect(page.get_by_label(f"Upload to {label} / Reports/2026", exact=True)).to_have_count(1)
        pick("sibling.txt")
        click("Confirm upload")
        expect(panel).to_contain_text("Reports/2026/sibling.txt · Saved")
        click("Close")
        assert (root / "Reports/2026/sibling.txt").read_bytes() == b"picked"
        assert not (root / "sibling.txt").exists()
        # A file row stands for its folder, and the empty name means the root.
        for target, folder in (("Reports/2026", "Reports/2026"), ("Reports/2026/nested.txt", "Reports/2026"), ("", "")):
            name = f"drop-{len(target)}.txt"
            drop(target, name)
            click("Confirm upload")
            expect(panel).to_contain_text(name + " · Saved")
            click("Close")
            assert (root / folder / name).read_bytes() == b"dropped"

        # Swap the folder after selection, before review. No body may leave the browser.
        drop("Reports/2026", "late.txt")
        expect(page.get_by_role("button", name="Confirm upload")).to_be_enabled()
        (root / "Reports/2026").rename(root / "Reports/moved")
        (root / "Reports/2026").mkdir()
        sent.clear()
        click("Confirm upload")
        expect(panel).to_contain_text("Nothing was sent")
        assert sent == ["review"]
        assert not list((root / "Reports/2026").iterdir()) and not list(root.rglob("late.txt"))
        click("Close")

        # Swap it after the ticket was issued. The protected commit refuses.
        def swap(route):
            (root / "Reports/2026").rename(root / "Reports/second")
            (root / "Reports/2026").mkdir()
            route.continue_()

        click("Refresh")
        page.get_by_role("treeitem", name="Reports").click()
        page.get_by_role("treeitem", name="Reports").click()
        drop("Reports/2026", "later.txt")
        expect(page.get_by_role("button", name="Confirm upload")).to_be_enabled()
        page.route("**/api/files/upload?*", swap, times=1)
        click("Confirm upload")
        expect(page.get_by_role("button", name="Review destination")).to_be_visible()
        click("Review destination")
        expect(panel).to_contain_text("Nothing was sent")
        assert not list(root.rglob("later.txt"))
        click("Close")

        def swap_first(route):
            (root / "Reports/2026").rename(root / "Reports/third")
            (root / "Reports/2026").mkdir()
            route.continue_()

        click("Refresh")
        page.get_by_role("treeitem", name="Reports").click()
        page.get_by_role("treeitem", name="Reports").click()
        page.get_by_role("treeitem", name="2026").click()
        page.wait_for_timeout(200)
        page.route("**/api/files/review?*", swap_first, times=1)
        before = sent.count("upload")
        pick("early.txt")
        click("Confirm upload")
        expect(panel).to_contain_text("Nothing was sent")
        assert sent.count("upload") == before and not list(root.rglob("early.txt"))
        click("Close")

        # An older service cannot identify the folder, so only the explicit root is offered.
        def older(route):
            response = route.fetch()
            body = response.json()
            body.pop("folderRef", None)
            route.fulfill(response=response, json=body)

        page.route("**/api/files/review?*", older)
        page.route("**/api/files/list?*", lambda route: older_listing(route))

        def older_listing(route):
            response = route.fetch()
            body = response.json()
            for key in ("folderRef", "folderSourceRef"):
                body.pop(key, None)
            body["capabilities"] = ["write-results-v1"]
            route.fulfill(response=response, json=body)

        page.reload()
        page.get_by_role("button", name=files_label, exact=True).click()
        page.get_by_role("button", name=label, exact=True).click()
        page.get_by_role("treeitem", name="Reports").click()
        expect(page.get_by_role("treeitem", name="2026")).to_be_visible()
        expect(page.locator('input[name="hcmFile"]')).to_have_count(0)
        page.locator('.hc-tree-row[data-path=""]').click()
        expect(page.get_by_label(f"Upload to {label} root", exact=True)).to_have_count(1)
        pick("older.txt")
        click("Confirm upload")
        expect(panel).to_contain_text("older.txt · Saved")
        assert (root / "older.txt").exists()
        page.unroute_all(behavior="ignoreErrors")
        page.close()


def queued_download(browser, fixture, width):
    root = fixture.directory / "safe"
    (root / "Archive").mkdir()
    (root / "notes.txt").write_bytes(b"original")
    with browser.new_page(viewport={"width": width, "height": 840}) as page:
        page.set_default_timeout(6000)
        button = lambda name: page.get_by_role("button", name=name, exact=True)
        held = []
        page.route("**/api/files/move?*", lambda route: held.append(route))
        prepare(page)
        page.goto("http://" + fixture.server.authority + "/#" + fixture.server.token)
        button(files_label).click()
        button("Local Safe").click()
        page.get_by_role("treeitem", name="notes.txt").click()
        button("Move to…").click()
        button("Archive").click()
        button("Move here").click()
        panel = page.locator(".hc-file-operation")
        expect(panel).to_contain_text("Move notes.txt → Archive")
        button("Back to files").click()
        page.get_by_role("treeitem", name="notes.txt").click()
        button("Download notes.txt").click()
        held.pop().continue_()
        expect(panel).to_contain_text("The file moved or was removed.")
        assert panel.inner_text().count("The file moved or was removed.") == 1
        assert (root / "Archive/notes.txt").read_bytes() == b"original"
        button("Close").click()

        # The pre-queue broker supports moves and references but no download identity.
        def older(route):
            response = route.fetch()
            data = response.json()
            data["capabilities"].remove("download-source-v1")
            route.fulfill(response=response, json=data)

        page.route("**/api/files/list?*", older)
        (root / "notes.txt").write_bytes(b"original")
        page.reload()
        button(files_label).click()
        button("Local Safe").click()
        page.get_by_role("treeitem", name="notes.txt").wait_for()
        page.route("**/api/files/upload?*", lambda route: held.append(route))
        page.locator('input[name="hcmFile"]').set_input_files({
            "name": "other.txt", "mimeType": "text/plain", "buffer": b"new"})
        button("Confirm upload").click()
        button("Back to files").click()
        page.get_by_role("treeitem", name="notes.txt").click()
        expect(button("Download")).to_be_disabled()
        expect(page.locator(".hc-explorer-info")).to_contain_text("service update")
        held.pop().continue_()
        button("Close").click()
        expect(button("Download notes.txt")).to_be_enabled()
        with page.expect_download() as result:
            button("Download notes.txt").click()
        assert result.value.path().read_bytes() == b"original"


def interrupted_move(browser, fixture, width):
    root = fixture.directory / "safe"
    (root / "Archive").mkdir()
    for name in ("first.txt", "second.txt", "third.txt"):
        (root / name).write_text(name)
    with browser.new_page(viewport={"width": width, "height": 840}) as page:
        page.set_default_timeout(6000)
        prepare(page)
        page.goto("http://" + fixture.server.authority + "/#" + fixture.server.token)
        button = lambda name: page.get_by_role("button", name=name, exact=True)
        item = lambda name: page.get_by_role("treeitem", name=name, exact=True)
        button(files_label).click()
        button("Local Safe").click()
        item("first.txt").click()
        if width < 650:
            button("Back to explorer").click()
        item("third.txt").click(modifiers=["Shift"])
        button("Move to…").click()
        button("Archive").click()
        files = fixture.broker.stores["safe"]
        move = files.move
        attempted = []

        def limited(path, *args, **kwargs):
            attempted.append(path)
            if len(attempted) in (2, 3):
                raise MoveDeadline("Work limit")
            return move(path, *args, **kwargs)

        files.move = limited
        button("Move here").click()
        panel = page.locator(".hc-file-operation")
        expect(panel).to_contain_text("No progress")
        assert attempted == ["first.txt", "second.txt", "second.txt"]
        assert (root / "Archive/first.txt").read_text() == "first.txt"
        button("Refresh both folders").click()

        def lose_response(route):
            assert route.fetch().ok
            route.abort("connectionreset")

        page.route("**/api/files/move?**", lose_response)
        button("Continue remaining").click()
        expect(panel).to_contain_text("Check both locations")
        assert attempted[3:] == ["second.txt", "third.txt"]
        assert all((root / "Archive" / name).read_text() == name for name in attempted)
        button("Refresh both folders").click()
        button("Close").click()
        assert len(attempted) == 5


def selection_actions(browser, fixture, width):
    root = fixture.directory / "safe"
    (root / "Docs/empty").mkdir(parents=True)
    (root / "Docs/a.txt").write_text("first")
    (root / "Docs/b.txt").write_text("sibling")
    (root / "other.txt").write_text("second")
    with closing(browser.new_page(viewport={"width": width, "height": 760})) as page:
        page.set_default_timeout(8000)
        prepare(page)
        page.goto("http://" + fixture.server.authority + "/#" + fixture.server.token)
        button = lambda name: page.get_by_role("button", name=name, exact=True)
        item = lambda name: page.get_by_role("treeitem", name=name, exact=True)
        panel = page.locator(".hc-file-operation")
        button(files_label).click()
        button("Local Safe").click()
        item("Docs").click()
        button("Download").click()
        expect(panel.get_by_label("File name")).to_have_value(re.compile(r"safe-\d{8}-\d{4}\.zip"))
        button("Cancel").click()
        item("a.txt").click()
        if width < 650:
            button("Back to explorer").click()
        item("b.txt").click(modifiers=["Control"])
        expect(page.get_by_label("Upload to Local Safe / Docs", exact=True)).to_have_count(1)
        button("Download").click()
        with page.expect_download() as pair:
            panel.get_by_role("button", name="Download", exact=True).click()
        with ZipFile(pair.value.path()) as archive:
            assert sorted(archive.namelist()) == ["Docs/a.txt", "Docs/b.txt"]
        button("Close").click()
        item("Docs").click(modifiers=["Control"])
        item("a.txt").click(modifiers=["Control"])
        item("other.txt").click(modifiers=["Control"])
        expect(button("Upload here")).to_be_disabled()
        button("Download").click()
        expect(panel.locator("li")).to_have_count(2)
        panel.get_by_label("File name").fill("chosen")
        with page.expect_download() as download:
            panel.get_by_role("button", name="Download", exact=True).click()
        assert download.value.suggested_filename == "chosen.zip"
        with ZipFile(download.value.path()) as archive:
            assert sorted(archive.namelist()) == ["Docs/", "Docs/a.txt", "Docs/b.txt", "Docs/empty/", "other.txt"]
        button("Close").click()
        button("Delete").click()
        button("Cancel").click()
        assert (root / "Docs/a.txt").exists() and (root / "other.txt").exists()
        button("Delete").click()
        button("Delete permanently").click()
        expect(panel).to_contain_text("Docs · Deleted")
        expect(panel).to_contain_text("other.txt · Deleted")
        button("Close").click()
        expect(item("Docs")).to_have_count(0)
        assert not list(root.iterdir())
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def folder_lifecycle(browser, fixture, width):
    with patch.object(managed_runtime, "AGENT", (os.getuid(), os.getgid())):
        enable_folders(fixture)
        original = fixture.directory / "library/retired/note.txt"
        original.write_text("reference")
        page = browser.new_page(viewport={"width": width, "height": 760}, accept_downloads=True)
        page.set_default_timeout(6000)
        prepare(page)
        page.goto("http://" + fixture.server.authority + "/#" + fixture.server.token)
        button = lambda name: page.get_by_role("button", name=name, exact=True)
        button(files_label).click()
        for status in ("active", "retained", "review", "unassigned"):
            expect(page.locator(f'[data-status="{status}"]')).to_be_visible()
        badge = page.locator('[data-status="retained"]')
        badge.click()
        button("Archive").click()
        button("Confirm archive").click()
        button("Archives (1)").click()
        assert not original.exists()
        with page.expect_download() as download:
            button("Download ZIP").click()
        with ZipFile(download.value.path()) as archive:
            assert archive.read("retired/note.txt") == b"reference"
        button("Restore").click()
        button("Confirm restore").click()
        badge.click()
        assert original.read_text() == "reference"
        button("Delete permanently").click()
        button("Confirm delete").click()
        expect(page.get_by_role("dialog")).to_contain_text("Type the folder name exactly")
        page.get_by_role("dialog").locator("input").fill("retired")
        button("Confirm delete").click()
        expect(page.get_by_role("dialog")).to_have_count(0)
        assert not original.exists()
        button("Local Safe").click()
        page.get_by_role("treeitem", name=re.compile("retired")).click()
        button("Manage retained folder").click()
        button("Reassign to agent").click()
        button("Confirm reassignment").click()
        expect(page.get_by_role("dialog")).to_have_count(0)
        assert (fixture.directory / "safe/default/retired").is_dir()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.close()


if __name__ == "__main__":
    os.environ["HCM_UI"] = "preserved"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), headless=True)
        for width in (1340, 420):
            for check in (folder_lifecycle, exercise, direct_upload, queue, queued_download, interrupted_move, selection_actions):
                with tempfile.TemporaryDirectory() as directory, closing(FilesFixture(Path(directory))) as fixture:
                    check(browser, fixture, width)
        browser.close()
    print("PASS: separate stores, inert Markdown, FIFO, stale exports, move interruption, keyboard navigation, oversized-folder recovery, upload destinations, ZIP and deletion")
