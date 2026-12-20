"""Playwright check of the real File Browser and its protected service transport."""
from pathlib import Path
import shutil
import tempfile
import threading

from playwright.sync_api import expect, sync_playwright

from test_managed_files import FilesFixture


def exercise(browser, fixture, width):
    page = browser.new_page(viewport={"width": width, "height": 760}, accept_downloads=True)
    page.set_default_timeout(8000)
    page.on("pageerror", lambda error: print("Browser error:", error))
    requests = []
    mark = threading.Event()
    release = threading.Event()
    previous = fixture.broker.preflight

    def delay_library(store):
        if store == "library" and not mark.is_set():
            mark.set()
            release.wait(10)

    page.on("request", lambda request: requests.append(request.url))
    page.goto("http://" + fixture.server.authority + "/#" + fixture.server.token)
    try:
        fixture.broker.preflight = delay_library
        page.get_by_role("button", name="File Browser", exact=True).click()
        library = page.get_by_role("button", name="Cloud Library", exact=True)
        safe = page.get_by_role("button", name="Local Safe", exact=True)
        expect(library).to_have_attribute("aria-pressed", "true")
        assert mark.wait(5)
        expect(page.locator('input[name="hcmFile"]')).to_have_count(0)
        release.set()
        expect(page.get_by_text("This folder is empty.")).to_be_visible()
        fixture.broker.preflight = previous
        mark.clear()
        release.clear()

        page.locator('input[name="hcmFile"]').set_input_files({
            "name": "note.md",
            "mimeType": "text/markdown",
            "buffer": b"# Synthetic heading\n\n- First\n\n<img src=https://example.test/no>\n",
        })
        page.get_by_role("button", name="Confirm upload", exact=True).click()
        page.get_by_role("button", name="Check publication in Agents").click()
        expect(page.get_by_text("Library copy", exact=True)).to_be_visible()
        page.get_by_role("button", name="File Browser", exact=True).click()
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
        assert (fixture.directory / "library/note.md").read_bytes().startswith(b"# Synthetic heading\n")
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
        assert (fixture.directory / "library/note.md").read_bytes().startswith(b"# Synthetic heading")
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


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), headless=True)
        for width in (1340, 420):
            with tempfile.TemporaryDirectory() as directory:
                fixture = FilesFixture(Path(directory))
                try:
                    exercise(browser, fixture, width)
                finally:
                    fixture.close()
        browser.close()
    print("PASS: separate stores, inert Markdown, transfers, keyboard navigation and oversized-folder recovery")
