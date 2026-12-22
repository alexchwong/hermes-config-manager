"""Exercise authenticated real Windows vendor connections on disposable CI."""
import json
import os
import re
from pathlib import Path
import subprocess
import time
import tempfile

from playwright.sync_api import sync_playwright
from hcm.vendor_model import WindowsVendorModel
from qualify_real_studio import api, control, create_token


def verify(source, token, forward):
    assert api("/api/v1/models")[0] in (401, 403)
    assert api("/api/v1/models", token)[0] == 200
    digest = subprocess.check_output(["pwsh", "-NoProfile", "-Command",
        "$id = (Get-NetTCPConnection -LocalPort 1234 -State Listen).OwningProcess; "
        "(Get-FileHash -LiteralPath (Get-Process -Id $id).Path).Hash"], text=True).strip().lower()
    with subprocess.Popen(["pwsh", "-NoProfile", "-File", "hermes-config-manager-windows.ps1",
                           "-ManagedModel", "-ModelSource", source, "-ModelDigest", digest, "-RelayPort", "12431"],
                          text=True, stdout=subprocess.PIPE) as helper:
        try:
            assert "bound to" in helper.stdout.readline()
            pairing = helper.stdout.readline().removeprefix("Pairing code: ").strip()
            target = WindowsVendorModel(source, 12431, "hcm-granite", token, pairing)
            assert target.identity["sha256"] == digest
            with target.connection() as client:
                client.request("POST", "/v1/chat/completions", json.dumps({
                    "model": "hcm-granite", "max_tokens": 24,
                    "messages": [{"role": "user", "content": "What is two plus two?"}]}),
                    {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
                with client.getresponse() as reply:
                    assert reply.status == 200 and json.load(reply)["choices"][0]["message"]["content"]
            print("PASS", source, "refused anonymous requests and generated through the authenticated HCM relay", flush=True)
            if forward:
                from wsl_relay_ssh import wsl_exec
                with forward.connect(12431):
                    subprocess.run(wsl_exec(forward.distro, "python3", "tests/installed_model_route.py",
                                            "--real-windows", forward.owner, source, "12431"),
                                   input=pairing + "\n" + token + "\n", text=True, timeout=600, check=True)
        finally:
            helper.terminate()


def exercise(directory):
    forward = None
    if os.getenv("HCM_REAL_WINDOWS_WSL") == "1":
        from wsl_relay_ssh import WslRelayForward
        forward = WslRelayForward("Ubuntu-24.04", "hcm-browser-owner", directory)
    studio_failure = None
    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp("http://127.0.0.1:19337")
        page = browser.contexts[0].pages[0]
        page.set_viewport_size({"width": 1440, "height": 960})
        # Fresh Windows installs open the welcome flow before Developer settings.
        for step in range(8):
            if control(page, r"^(?:Model Server|Developer(?: Mode)?)$").is_visible():
                break
            action = page.get_by_role("button", name=re.compile(
                r"^(Get Started|Skip(?: for now)?|Not now|Continue(?: to LM Studio)?|Next|Done|Go to the app|Start using LM Studio)$", re.I))
            if not action.count():
                break
            action.first.click(timeout=5000)
            page.wait_for_timeout(800)
        token = create_token(page)
        subprocess.run(["pwsh", "-NoProfile", "-Command", "Set-Clipboard -Value ''"], check=True)
        try:
            verify("windows-lmstudio", token, forward)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            studio_failure = error
            print("Studio route failed. Continuing with standalone llmster.", flush=True)
        browser.close()
    cli = Path.home() / ".lmstudio/bin/lms.exe"
    subprocess.run([cli, "server", "stop"], check=True)
    subprocess.run(["taskkill", "/IM", "LM Studio.exe", "/T", "/F"], check=True)
    time.sleep(2)
    subprocess.run(["pwsh", "-NoProfile", "-Command",
                    "Invoke-WebRequest https://lmstudio.ai/install.ps1 -OutFile $env:RUNNER_TEMP\\install-llmster.ps1; "
                    "& $env:RUNNER_TEMP\\install-llmster.ps1"], check=True, timeout=300)
    for args in (["daemon", "up"], ["load", "granite-3.1-1b-a400m-instruct", "--identifier", "hcm-granite",
                  "--context-length", "16384" if forward else "2048", "--gpu", "off", "--yes"],
                 ["server", "start", "--bind", "127.0.0.1", "--port", "1234"]):
        subprocess.run([cli, *args], check=True, timeout=180)
    verify("windows-llmster", token, forward)
    if studio_failure:
        raise studio_failure

if __name__ == "__main__":
    assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
    with tempfile.TemporaryDirectory() as directory:
        exercise(Path(directory))
