"""Exercise authenticated real Windows vendor connections on disposable CI."""
import json
import os
import re
from pathlib import Path
import subprocess
import time
import tempfile

from playwright.sync_api import sync_playwright
from hcm.vendor_model import WindowsHelper, WindowsVendorModel
from windows_model_route import Helper, until
from qualify_real_studio import api, control, create_token


def verify(source, token, distro):
    for path in ("/api/v1/models", "/v1/models"):
        if token:
            assert api(path)[0] in (401, 403)
            assert api(path, "synthetic:wrong-token")[0] in (401, 403)
        assert api(path, token)[0] == 200
    helper, hub = Helper("powershell.exe", 12431), WindowsHelper()
    try:
        if not distro:
            hub.hold(helper.code, seconds=60)
            until(lambda: hub.state() == "connected", 60)
            target = WindowsVendorModel(source, 1234, "hcm-small", token, hub)
            with target.connection() as client:
                client.request("POST", "/v1/chat/completions", json.dumps({
                    "model": "hcm-small", "max_tokens": 24,
                    "messages": [{"role": "user", "content": "What is two plus two?"}]}),
                    {"Authorization": "Bearer " + token, "Content-Type": "application/json", "Connection": "close"})
                with client.getresponse() as reply:
                    assert reply.status == 200 and json.load(reply)["choices"][0]["message"]["content"]
            print("PASS", source, "refused anonymous requests and generated through the authenticated HCM helper", flush=True)
        else:
            subprocess.run(["wsl.exe", "--distribution", distro, "--user", "root", "--cd", "/var/tmp/hcm-browser-source", "--exec",
                            "python3", "tests/installed_model_route.py", "--real-windows", "hcm-browser-owner", source],
                           input=f"{helper.code} 1234\n{token}\n", text=True, timeout=600, check=True)
    finally:
        hub.release()
        helper.stop()


def exercise(directory):
    distro = "Ubuntu-24.04" if os.getenv("HCM_REAL_WINDOWS_WSL") == "1" else None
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
        if distro:
            from provider_studio import check_startup_help, check_idle
            cli = Path.home() / ".lmstudio/bin/lms.exe"
            def run(*args):
                subprocess.run([cli, *args], check=True, timeout=200)
            check_startup_help(page, control)
            check_idle(api, run, "hcm-small")
            run("load", "qwen2.5-0.5b-instruct", "--identifier", "hcm-small", "--context-length", "16384",
                "--gpu", "off", "--yes")
            verify("windows-lmstudio", "", distro)
        token = create_token(page)
        subprocess.run(["pwsh", "-NoProfile", "-Command", "Set-Clipboard -Value ''"], check=True)
        verify("windows-lmstudio", token, distro)
        browser.close()
    cli = Path.home() / ".lmstudio/bin/lms.exe"
    subprocess.run([cli, "server", "stop"], check=True)
    subprocess.run(["taskkill", "/IM", "LM Studio.exe", "/T", "/F"], check=True)

if __name__ == "__main__":
    assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
    with tempfile.TemporaryDirectory() as directory:
        exercise(Path(directory))
