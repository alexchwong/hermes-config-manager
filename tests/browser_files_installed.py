"""Exercise the packaged launcher against an installed protected service."""
import argparse
import http.client
import json
import re
import socket
import secrets
import shutil
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright


def interrupt_upload(url, store, name):
    """Send only part of a reviewed replacement, then close the connection."""
    target = urlencode({"store": store, "path": name})
    headers = {"X-HCM-Token": url.fragment}
    with_request = http.client.HTTPConnection(url.netloc, timeout=30)
    try:
        with_request.request("POST", "/api/files/review?" + target, b"", headers)
        response = with_request.getresponse()
        assert response.status == 200, response.status
        approval = json.loads(response.read())["approval"]
        with_request.putrequest("POST", "/api/files/upload?" + target)
        with_request.putheader("X-HCM-Token", url.fragment)
        with_request.putheader("X-HCM-Upload-Approval", approval)
        with_request.putheader("Content-Length", "4096")
        with_request.endheaders(b"partial data")
        with_request.sock.shutdown(socket.SHUT_WR)
        response = with_request.getresponse()
        assert response.status >= 400, response.status
        response.read()
    finally:
        with_request.close()


def check_unavailable(address, status=503):
    url = urlsplit(address)
    for store in ("library", "safe"):
        connection = http.client.HTTPConnection(url.netloc, timeout=30)
        try:
            path = "/api/files/list?" + urlencode({"store": store, "path": ""})
            connection.request("GET", path, headers={"X-HCM-Token": url.fragment})
            response = connection.getresponse()
            assert response.status == status, (store, response.status)
            response.read()
        finally:
            connection.close()
    print(f"PASS browser server refused both store listings (HTTP {status})")


def exercise_compatibility(page, address, *, older_service):
    page.goto(address)
    page.get_by_role("button", name="File Browser", exact=True).click()
    for label, store in (("Local Safe", "safe"),):
        page.get_by_role("button", name=label, exact=True).click()
        original = f"hcm-mixed-{store}.md"
        content = f"# Original {label} bytes\n"
        name = original if older_service else f"hcm-mixed-legacy-ui-{store}.md"
        upload = page.locator('input[name="hcmFile"]')
        upload.set_input_files({"name": name, "mimeType": "text/markdown", "buffer": content.encode()})
        with page.expect_response(lambda response: "/api/files/upload?" in response.url) as result:
            page.get_by_role("button", name="Confirm upload", exact=True).click()
        assert result.value.ok, result.value.status
        if older_service:
            page.get_by_role("button", name="Close", exact=True).click()
            page.get_by_role("treeitem", name=original, exact=True).click()
            expect(page.get_by_role("button", name="Move to…", exact=True)).to_be_disabled()
            expect(page.get_by_role("button", name="Go to Managed Hermes", exact=True)).to_be_visible()
        else:
            page.get_by_role("button", name=f"Preview {original}", exact=True).click()
        expect(page.get_by_role("heading", name=f"Original {label} bytes", exact=True)).to_be_visible()
        with page.expect_download() as result:
            page.get_by_role("button", name=f"Download {original}", exact=True).click()
        assert Path(result.value.path()).read_bytes() == content.encode()
    print("PASS unchanged preview, reviewed upload and download in Local Safe with " +
          ("older protected service" if older_service else "older HCM UI"))


def exercise(page, address, stored_name=None):
    url = urlsplit(address)
    assert url.hostname == "127.0.0.1" and url.fragment
    name = stored_name or f"hcm-browser-{secrets.token_hex(8)}.md"
    headers = {"X-HCM-Token": url.fragment}
    api = url._replace(path="/api/files/list", query="store=library&path=", fragment="").geturl()
    assert page.request.get(api).status == 403
    assert page.request.get(api, headers=headers).status == 200
    status_api = url._replace(path="/api/files/status", query="store=library&path=", fragment="").geturl()
    evidence = page.request.get(status_api, headers=headers).json()
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", evidence.get("agentVersion") or ""), (
        "The reviewed packaged Agent did not expose its version."
    )

    page.goto(address)
    page.get_by_role("button", name="File Browser", exact=True).click()
    upload = page.locator('input[name="hcmFile"]')
    download = page.get_by_role("button", name=f"Download {name}", exact=True)
    preview = page.get_by_role("treeitem", name=name, exact=True)

    def put(heading, button):
        upload.set_input_files({"name": name, "mimeType": "text/markdown",
                                "buffer": f"# {heading}\n".encode()})
        if button == "Replace":
            page.get_by_role("button", name="Confirm upload", exact=True).click()
        with page.expect_response(lambda response: "/api/files/upload?" in response.url) as result:
            page.get_by_role("button", name=button, exact=True).click()
        assert result.value.status == 200, result.value.status
        page.get_by_role("button", name="Close", exact=True).click()

    def check(store, heading):
        back = page.get_by_role("button", name="Back to explorer", exact=True)
        if back.is_visible():
            back.click()
        # Switching stores can also preview its previously selected, moved file.
        expected = url._replace(path="/api/files/preview", fragment="",
                                query=urlencode({"store": store, "path": "default/" + name if store == "imports" else name})).geturl()
        # A click aborts any in-flight automatic preview, even of the same URL.
        # Wait for a completed body, not just headers of the superseded request.
        with page.expect_event("requestfinished", predicate=lambda req: req.url == expected) as result:
            preview.click()
        response = result.value.response()
        assert response.status == 200, response.status
        assert response.json()["markdown"] == f"# {heading}\n"
        expect(page.get_by_role("heading", name=heading, exact=True)).to_be_visible()
        with page.expect_download() as result:
            download.click()
        assert Path(result.value.path()).read_bytes() == f"# {heading}\n".encode()

    def exercise_nested(store, label):
        """R1: pick and drop at the root and two levels down reach exactly that folder."""
        def saved(path, content):
            link = url._replace(path="/api/files/download", query=urlencode({"store": store, "path": path}), fragment="")
            response = page.request.get(link.geturl(), headers=headers)
            assert response.ok and response.body() == content, (path, response.status)

        def confirm():
            with page.expect_response(lambda response: "/api/files/upload?" in response.url) as result:
                page.get_by_role("button", name="Confirm upload", exact=True).click()
            assert result.value.ok, result.value.status
            page.get_by_role("button", name="Close", exact=True).click()

        def drop(target, filename):
            page.locator(f'[data-path="{target}"]').wait_for(state="attached")
            page.evaluate("""([path, name]) => {
                const row = [...document.querySelectorAll("[data-path]")].find(item => item.dataset.path === path);
                const data = new DataTransfer();
                data.items.add(new File(["dropped"], name));
                DataTransferItem.prototype.webkitGetAsEntry = () => ({ isFile: true });
                for (const kind of ["dragover", "drop"])
                    row.dispatchEvent(new DragEvent(kind, { bubbles: true, cancelable: true, dataTransfer: data }));
            }""", [target, filename])

        root_pick, deep_pick, deep_drop = (kind + "-" + name for kind in ("root", "deep", "drop"))
        # Uploads land beside the selected file, which the move left in Archive.
        page.locator('[role="treeitem"][data-path=""]').click()
        expect(page.get_by_label(f"Upload to {label} root", exact=True)).to_have_count(1)
        upload.set_input_files({"name": root_pick, "mimeType": "text/plain", "buffer": b"at root"})
        confirm()
        saved(root_pick, b"at root")
        drop("Uploads", "into-" + name)
        confirm()
        saved("Uploads/into-" + name, b"dropped")
        drop("", "rootdrop-" + name)
        confirm()
        saved("rootdrop-" + name, b"dropped")
        # A drop can leave its folder open, so open it only when closed.
        folder = page.get_by_role("treeitem", name="Uploads")
        if folder.get_attribute("aria-expanded") != "true":
            folder.click()
        page.get_by_role("treeitem", name="Nested").click()
        expect(page.get_by_label(f"Upload to {label} / Uploads/Nested", exact=True)).to_have_count(1)
        upload.set_input_files({"name": deep_pick, "mimeType": "text/plain", "buffer": b"picked"})
        confirm()
        saved("Uploads/Nested/" + deep_pick, b"picked")
        drop("Uploads/Nested", deep_drop)
        confirm()
        saved("Uploads/Nested/" + deep_drop, b"dropped")
        page.reload()
        page.get_by_role("button", name="File Browser", exact=True).click()
        page.get_by_role("button", name=label, exact=True).click()
        print(f"PASS {label} root and nested uploads through installed service", flush=True)

    def exercise_move(label):
        moved_name = "move-" + name
        stored_bytes = f"Moved through {label}".encode()
        if stored_name is None:
            upload.set_input_files({"name": moved_name, "mimeType": "text/plain", "buffer": stored_bytes})
            page.get_by_role("button", name="Confirm upload", exact=True).click()
            page.get_by_role("button", name="Close", exact=True).click()
            page.get_by_role("treeitem", name=moved_name, exact=True).click()
            page.get_by_role("button", name="Move to…", exact=True).click()
            picker = page.get_by_role("group", name="Destination folders")
            picker.get_by_role("button", name="Archive", exact=True).press("Enter")
            commit = page.get_by_role("button", name="Move here", exact=True)
            expect(commit).to_be_enabled(timeout=30000)
            with page.expect_response(lambda response: "/api/files/move?" in response.url) as result:
                commit.press("Enter")
            assert result.value.ok, result.value.json()
            assert result.value.json()["results"][0]["outcome"] == "moved", result.value.json()
            expect(page.get_by_text(moved_name + " · Moved", exact=True)).to_be_visible()
            page.get_by_role("button", name="Close", exact=True).click()
        missing = url._replace(path="/api/files/preview",
                               query=urlencode({"store": store, "path": moved_name}), fragment="").geturl()
        moved = url._replace(path="/api/files/download",
                             query=urlencode({"store": store, "path": "Archive/" + moved_name}), fragment="").geturl()
        assert page.request.get(missing, headers=headers).status == 409
        downloaded = page.request.get(moved, headers=headers)
        assert downloaded.ok and downloaded.body() == stored_bytes

    for store, label in (("imports", "Cloud Imports"), ("safe", "Local Safe")):
        page.get_by_role("button", name=label, exact=True).click()
        if store == "imports":
            page.locator('[role="treeitem"][data-path="default"]').click()
        if stored_name is None:
            put(f"{label} original", "Confirm upload")
            check(store, f"{label} original")
            interrupt_upload(url, store, "default/" + name if store == "imports" else name)
            check(store, f"{label} original")
            put(f"{label} replacement", "Replace")
        check(store, f"{label} replacement")
        if store == "safe":
            exercise_move(label)
        if store == "safe" and stored_name is None:
            exercise_nested(store, label)
        print(f"PASS {label} bytes through installed service", flush=True)

    page.get_by_role("button", name="Cloud Library", exact=True).click()
    # The listing can wait behind slow Docker checks on WSL2. A failure reports the text shown instead.
    expect(page.locator(".hc-explorer-info")).to_contain_text("Cloud Library is read-only", timeout=30000)
    expect(upload).to_have_count(0)
    if stored_name:
        print("PASS installed File Browser: stored bytes in both stores survived maintenance")
    else:
        print("PASS installed File Browser: auth, preview, download, upload, interruption and replacement in both stores")
    return name


def move_selection(page, address):
    """QT3. One shift selection, one confirmation, all subsequent batches driven by HCM."""
    page.goto(address)
    button = lambda name: page.get_by_role("button", name=name, exact=True)
    item = lambda name: page.get_by_role("treeitem", name=name, exact=True)
    button("File Browser").click()
    button("Local Safe").click()
    # Root folders also show their assignment badge, so match the path.
    page.locator('[role="treeitem"][data-path="hcm-pause-queue-source"]').click()
    item("measure-000.txt").click()
    tree = page.get_by_role("tree")
    tree.evaluate("el => el.scrollTop = el.scrollHeight")
    item("measure-204.txt").click(modifiers=["Shift"])
    button("Move to…").click()
    button("hcm-pause-queue-dest").click()
    requests = []
    page.on("request", lambda request: requests.append(request.url) if "/api/files/move?" in request.url else None)
    started = time.monotonic()
    button("Move here").click()
    heading = page.locator("#hc-transfer-heading")
    expect(heading).to_have_text(re.compile("Transfer results|Transfers stopped|Check both locations"), timeout=900000)
    assert heading.inner_text() == "Transfer results", page.locator(".hc-file-operation").inner_text()[-480:]
    outcomes = page.locator(".hc-transfer-list li > span")
    expect(outcomes).to_have_count(205)
    assert outcomes.all_text_contents() == [f"hcm-pause-queue-source/measure-{i:03}.txt · Moved" for i in range(205)]
    return {"seconds": time.monotonic() - started, "batches": len(requests)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session-file", required=True, type=Path,
                        help="File containing the disposable launcher's loopback session URL")
    data = parser.add_mutually_exclusive_group()
    data.add_argument("--resume", action="store_true")
    data.add_argument("--fresh-review", action="store_true")
    data.add_argument("--queue", action="store_true")
    data.add_argument("--record", type=Path, help="Write the generated fixture filename")
    data.add_argument("--verify", type=Path, help="Verify the existing fixture rather than creating another")
    data.add_argument("--expect-unavailable", action="store_true",
                      help="Require the running browser server to refuse listings in both stores")
    data.add_argument("--expect-incident", action="store_true",
                      help="Require the installed broker to refuse listings during an incident")
    data.add_argument("--compatibility", choices=("older-service", "older-ui"))
    args = parser.parse_args()
    address = args.session_file.read_text().strip()
    if args.expect_unavailable or args.expect_incident:
        check_unavailable(address, 409 if args.expect_incident else 503)
        raise SystemExit(0)
    with sync_playwright() as playwright:
        with playwright.chromium.launch(executable_path=shutil.which("chromium")) as browser:
            with browser.new_context(accept_downloads=True) as context:
                page = context.new_page()
                page.set_default_timeout(30000)
                if args.fresh_review:
                    page.goto(address)
                    endpoint = address.split("/#")[0] + "/api/"
                    headers = {"X-HCM-Token": urlsplit(address).fragment}
                    startup = page.request.get(endpoint + "overview", headers=headers).json()
                    engine = page.request.get(endpoint + "inventory", headers=headers).json()["parts"]["docker"]
                    print("Fresh packaged prerequisites:", {key: startup[key] for key in
                          ("managedInstallation", "clientIsolation", "desktopDisplay", "x11IsolationRequired")},
                          {key: engine.get(key) for key in ("status", "absence", "connection", "socketState", "snapState")},
                          flush=True)
                    with page.expect_response("**/api/managed/plan") as response:
                        page.get_by_role("button", name="Review installation", exact=True).click()
                    assert response.value.ok
                    panel = page.get_by_role("region", name="Review setup change")
                    expect(panel.get_by_text("Docker Engine 25", exact=False)).to_be_visible()
                    expect(panel.get_by_text("Server API 1.44", exact=False)).to_be_visible()
                    expect(panel.get_by_text("Ubuntu needs your password", exact=False)).to_be_visible()
                    expect(panel.locator("details[open]")).to_have_count(0)
                    panel.get_by_role("button", name="Cancel", exact=True).click()
                    page.get_by_role("button", name="Docker details", exact=True).click()
                    expect(page.get_by_text("Active containers · local engine", exact=True)).to_be_visible()
                    expect(page.get_by_text("Unavailable", exact=True).first).to_be_visible()
                    print("PASS fresh restricted Docker review was cancelled before apply")
                    raise SystemExit(0)
                if args.resume:
                    page.goto(address)
                    status = page.request.get(address.split("/#")[0] + "/api/overview",
                                              headers={"X-HCM-Token": urlsplit(address).fragment}).json()
                    print("Setup before resume:", {key: status[key] for key in
                          ("managedInstallation", "managedServiceInstalled", "clientIsolation", "desktopDisplay")}, flush=True)
                    assert status["managedInstallation"] == "Incomplete" and not status["managedServiceInstalled"]
                    with page.expect_response("**/api/managed/plan") as response:
                        page.get_by_role("button", name="Resume installation", exact=True).click()
                    assert response.value.ok and response.value.json()["actions"][0][-2] == "install"
                    expect(page.get_by_role("button", name="Continue in terminal")).to_be_visible()
                    print("PASS interrupted setup opened the packaged installer review as the original owner")
                    raise SystemExit(0)
                if args.queue:
                    print(json.dumps(move_selection(page, address)))
                    raise SystemExit(0)
                if args.compatibility:
                    exercise_compatibility(page, address, older_service=args.compatibility == "older-service")
                    raise SystemExit(0)
                name = exercise(page, address,
                                args.verify.read_text().strip() if args.verify else None)
                if args.record:
                    args.record.write_text(name + "\n")
