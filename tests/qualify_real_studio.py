"""Exercise the documented LM Studio token controls on a disposable runner."""
import argparse
from contextlib import contextmanager, suppress
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import subprocess
import tempfile
import time
from urllib.request import urlopen

from playwright.sync_api import Error, expect, sync_playwright

from hcm.vendor_model import valid_vendor_token
from provider_model import acquire_model, REPO
if os.name != "nt":
    from hcm import models
    from official_studio_input import verify_package
    from vendor_inference_live import exercise as exercise_protected_channel


MODEL = "hcm-studio-small"
MODEL_KEY = "qwen2.5-0.5b-instruct"
AGENT_CONTEXT = "16384"
PORT = 1234
PINNED_FAILURES = []


@contextmanager
def studio(package, home):
    with socket.socket() as endpoint:
        endpoint.bind(("127.0.0.1", 0))
        port = endpoint.getsockname()[1]
    env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
           "XDG_DATA_HOME": str(home / ".local/share"), "XDG_CACHE_HOME": str(home / ".cache"),
           "APPIMAGE_EXTRACT_AND_RUN": "1"}
    # Electron's namespace sandbox is unavailable for this AppImage on the disposable Ubuntu runner.
    with subprocess.Popen([str(package), "--disable-gpu", "--no-sandbox", f"--remote-debugging-port={port}"],
                          env=env, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as app:
        try:
            yield app, port, env
        finally:
            if app.poll() is None:
                os.killpg(app.pid, signal.SIGTERM)
                try:
                    app.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    os.killpg(app.pid, signal.SIGKILL)


def control(page, names):
    name = re.compile(names, re.I)
    return page.get_by_role("button", name=name).or_(page.get_by_title(name)).or_(page.get_by_text(name)).first


def api(path, token=None, body=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if body:
        headers["Content-Type"] = "application/json"
    connection = HTTPConnection("127.0.0.1", PORT, timeout=55)
    try:
        connection.request("POST" if body else "GET", path, json.dumps(body) if body else None, headers)
        with connection.getresponse() as response:
            return response.status, json.load(response)
    finally:
        connection.close()


def verify_hcm_route(token, source="lmstudio", model=MODEL):
    listener = subprocess.check_output(["/usr/bin/ss", "-H", "-ltnp", f"sport = :{PORT}"], text=True, timeout=10)
    processes = set(re.findall(r"pid=(\d+),", listener))
    assert len(processes) == 1, "The real model server did not identify exactly one Linux listener."
    pid = int(processes.pop())
    binary = Path(f"/proc/{pid}/exe").resolve(strict=True)
    with binary.open("rb") as process:
        digest = hashlib.file_digest(process, "sha256").hexdigest()
    if token:
        exercise_protected_channel(source, pid, PORT, model, token, digest if source == "lmstudio" else None)
    if os.environ.get("HCM_QUALIFY_PINNED_VENDOR") == "1" and model == MODEL:
        installed_route = Path(__file__).with_name("installed_model_route.py").resolve()
        outcome = subprocess.run(["sudo", "-n", "/usr/bin/python3", installed_route, "--disposable-linux-vendor",
                                  source, str(pid), model], text=True, input=token, check=False, timeout=450)
        if outcome.returncode:
            PINNED_FAILURES.append(source)


def create_token(page):
    try:
        control(page, r"^(?:Model Server|Developer(?: Mode)?)$").click(timeout=30_000)
        settings = control(page, r"^(?:Local )?Server Settings$")
        if os.name == "nt":
            # The Windows renderer opens a bottom sheet. Escape only closes the logs.
            settings.wait_for(state="visible", timeout=15_000)
            backdrop = page.locator("div.fixed.bottom-0.pointer-events-auto > div.absolute.inset-0").last
            if backdrop.is_visible():
                backdrop.click(position={"x": 8, "y": 8}, timeout=5000)
        settings.click(timeout=15_000)
        label = page.get_by_text(re.compile(r"^Require Authentication(?: for (?:each|all) requests)?$", re.I)).first
        label.wait_for(timeout=15_000)
        row = label.locator("xpath=ancestor::*[descendant::*[@role='switch']][1]")
        auth = row.get_by_role("switch").first
        if auth.get_attribute("aria-checked", timeout=5000) != "true":
            auth.click(timeout=10_000)
        expect(auth).to_have_attribute("aria-checked", "true")
    except Error as error:
        # No API tokens exist at this point. Record only labels from the disposable window.
        labels = page.locator("button, [role=button]").evaluate_all(
            "buttons => buttons.slice(0, 70).map(b => (b.getAttribute('aria-label') || b.title || b.innerText).trim()).filter(Boolean)")
        print("LM Studio visible control labels:", labels, flush=True)
        raise AssertionError("The documented LM Studio authentication panel could not be reached.") from error
    control(page, r"^Manage (?:API )?Tokens$").click(timeout=10_000)
    token_action = r"^(?:Create|Generate|Add|New) (?:an? |new )?(?:API )?Token(?:…|\.\.\.)?$"
    try:
        dialogs = page.get_by_role("dialog")
        control(dialogs.last if dialogs.count() else page, token_action).click(timeout=10_000)
        form = dialogs.last if dialogs.count() else page
        form.get_by_role("textbox").last.fill("HCM qualification", timeout=10_000)
    except Error as error:
        labels = page.locator("button, [role=button]").evaluate_all(
            "buttons => buttons.slice(-40).map(b => (b.getAttribute('aria-label') || b.title || b.innerText).trim()).filter(Boolean)")
        print("LM Studio token setup controls:", labels, flush=True)
        raise AssertionError("The token creation prompt could not be reached.") from error
    control(form, r"^(?:Create|Generate)(?: (?:API )?Token)?$").click(timeout=10_000)
    created = dialogs.last if dialogs.count() else page
    control(created, r"^Copy(?: (?:API )?Token)?$").click(timeout=10_000)
    fields = created.locator("input[readonly], textarea[readonly], code, pre").evaluate_all(
        "fields => fields.map(field => field.value || field.innerText || '')")
    token = ""
    for _ in range(12):
        clipboard = ["pwsh", "-NoProfile", "-Command", "Get-Clipboard"] if os.name == "nt" else ["xclip", "-selection", "clipboard", "-o"]
        read = subprocess.run(clipboard, text=True, capture_output=True, timeout=5)
        token = read.stdout.strip()
        match = next((value.strip().strip('`"') for value in [token, *fields]
                      if valid_vendor_token(value.strip().strip('`"'))), None)
        if match:
            token = match
            break
        time.sleep(.25)
    else:
        raise AssertionError(f"The token dialog did not expose a bearer token ({len(token)} clipboard characters, "
                             f"{sum(not char.isascii() for char in token)} non-ASCII, {len(fields)} visible code fields).")
    print("PASS created a dedicated API token through the real LM Studio interface", flush=True)

    return token


def exercise(package, home):
    model = acquire_model(home / ".lmstudio/models" / REPO)
    with model.open("rb") as loaded:
        assert loaded.read(4) == b"GGUF" and model.stat().st_size > 100_000_000
    with studio(package, home) as (app, port, env), sync_playwright() as playwright:
        deadline = time.monotonic() + 100
        while time.monotonic() < deadline and app.poll() is None:
            try:
                with urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as response:
                    if any(target.get("type") == "page" for target in json.load(response)):
                        browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=2000)
                        break
            except (OSError, ValueError, Error):
                pass
            time.sleep(1)
        else:
            raise AssertionError("The verified official LM Studio process did not expose its disposable renderer.")
        page = browser.contexts[0].pages[0]
        print("PASS the official LM Studio AppImage opened its native renderer", flush=True)
        cli = home / ".lmstudio/bin/lms"

        def run(*args, capture_errors=False):
            subprocess.run([str(cli), *args], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE if capture_errors else None, text=True, check=True, timeout=200)

        load = ("load", MODEL_KEY, "--identifier", MODEL, "--context-length", AGENT_CONTEXT, "--gpu", "off", "--yes")
        try:
            run(*load, capture_errors=True)
        except subprocess.CalledProcessError as error:
            if "No LM Runtime found for model format 'gguf'" not in error.stderr:
                raise AssertionError(f"LM Studio could not load the disposable GGUF model: {error.stderr.strip()}") from error
            run("runtime", "get", "llama.cpp", "--yes")
            run(*load)
        run("server", "start", "--bind", "127.0.0.1", "--port", str(PORT))
        try:
            for path in ("/api/v1/models", "/v1/models"):
                assert api(path)[0] == 200, "Start the disposable Studio server with authentication off."
            from provider_studio import check_startup_help, check_idle
            check_startup_help(page, control)
            check_idle(api, run, MODEL)
            run(*load)
            verify_hcm_route("")
            token = create_token(page)
            for path in ("/api/v1/models", "/v1/models"):
                anonymous = api(path)[0]
                assert anonymous in {401, 403}, f"The real vendor server answered anonymous {path} with HTTP {anonymous}."
                assert api(path, "synthetic:wrong-token")[0] in (401, 403)
                status, payload = api(path, token)
                assert status == 200 and MODEL in json.dumps(payload), f"The token or model check at {path} returned HTTP {status}."
            status, response = api("/v1/chat/completions", token, {
                "model": MODEL, "messages": [{"role": "user", "content": "What is two plus two?"}],
                "temperature": 0, "max_tokens": 24,
            })
            assert status == 200 and response["choices"][0]["message"]["content"].strip()
            print("PASS real LM Studio required a dedicated token and generated with the selected small GGUF on CPU", flush=True)
            verify_hcm_route(token)
        finally:
            if cli.is_file():
                with suppress(OSError, subprocess.SubprocessError):
                    run("server", "stop")
    return token


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runner_temp", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="hcm-studio-", dir=args.runner_temp, ignore_cleanup_errors=True) as staged:
        directory = Path(staged)
        package = verify_package(directory)
        if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted" or (Path.home() / ".lmstudio").exists():
            raise SystemExit("Use a fresh hosted account with no Studio settings.")
        exercise(package, Path.home())
        assert not PINNED_FAILURES, "Installed pinned Agent test failed for " + ", ".join(PINNED_FAILURES)
