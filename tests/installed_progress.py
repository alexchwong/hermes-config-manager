"""Exercise the packaged installers in an isolated, disposable hosted account."""
import http.client
import json
import multiprocessing
import os
from pathlib import Path
import signal
import sys
import time
import unittest

from hcm import desktop_client, models

home = Path.home()
state = home / "progress-test"


class ObservedResponse(http.client.HTTPResponse):
    """Log only numeric status, bounded metadata length and quota, never response text."""
    def begin(self):
        super().begin()
        remaining = self.getheader("X-RateLimit-Remaining", "")
        print("Desktop HTTP", self.status, "quota remaining",
              remaining if remaining.isdecimal() else "unknown", flush=True)

    def read(self, amt=None):
        body = super().read(amt)
        if amt == 262145:
            print("Desktop metadata bytes read", len(body), flush=True)
        return body


def download(plan, record):
    try:
        desktop_client.install_package(state, plan, record)
    except KeyboardInterrupt:
        raise SystemExit(130)


class InstalledProgress(unittest.TestCase):
    def test_desktop(self):
        sys.addaudithook(lambda event, args: print("Desktop HTTPS host", args[1], flush=True)
                         if event == "http.client.connect" else None)
        http.client.HTTPSConnection.response_class = ObservedResponse
        print("Checking public Desktop release and stable feed", flush=True)
        release = desktop_client.linux_desktop_release()
        plan = {"release": release}
        record = state / "desktop-test.json"
        print("Starting Desktop", release["version"], release["size"], flush=True)
        for interrupt in (True, False):
            process = multiprocessing.Process(target=download, args=(plan, record))
            process.start()
            deadline = time.monotonic() + 450
            previous = None
            reported = 0
            while process.is_alive():
                if time.monotonic() > deadline:
                    process.kill()
                    process.join()
                    self.fail("Desktop exceeded test deadline")
                step = json.loads(record.read_text()) if record.exists() else {}
                done = step.get("bytesDone", 0)
                if done and done < release["size"] and not reported:
                    self.assertEqual(step["bytesTotal"], release["size"])
                    reported = done
                    print("Desktop download progress (bytes)", done, "of", step["bytesTotal"], flush=True)
                if step.get("message") != previous:
                    previous = step["message"]
                    print(previous, flush=True)
                staged = next(state.glob("desktop-packages/stage-*/Hermes.AppImage"), None)
                if interrupt and staged and staged.stat().st_size >= 1048576:
                    self.assertEqual(step.get("bytesTotal"), release["size"])
                    os.kill(process.pid, signal.SIGINT)
                    break
                process.join(.05)
            process.join(45)
            if interrupt:
                self.assertEqual(process.exitcode, 130)
                self.assertIsNone(desktop_client.installed_version(state))
                self.assertFalse(list(state.glob("desktop-packages/stage-*")))
                print("PASS interrupted real Desktop download before publication", flush=True)
            else:
                self.assertEqual(process.exitcode, 0)
                result = json.loads(record.read_text())
                self.assertEqual(result["status"], "verified", result.get("message"))
                self.assertEqual(desktop_client.installed_version(state), release["version"])
                print("PASS downloaded, verified, extracted and installed Desktop", flush=True)

    def test_llmster(self):
        platform = "WSL2 Ubuntu" if "microsoft" in os.uname().release.lower() else "Ubuntu"
        source = "wsl" if "WSL2" in platform else "native"
        record = state / "llmster-test.json"
        plan = models.installer_plan(home, state, platform, "install", source)
        print("Running vendor llmster installer via xterm", source, flush=True)
        models.apply(home, state, platform, plan, record)
        result = json.loads(record.read_text())
        self.assertEqual(result["status"], "verified", result.get("message"))
        print("PASS llmster installed via ordinary-user terminal and lms verified", flush=True)


if __name__ == "__main__":
    if home != Path("/home/hcm-progress") or not os.getuid():
        raise SystemExit("Requires the disposable hosted progress account.")
    state.mkdir(mode=0o700)
    unittest.main(verbosity=2)
