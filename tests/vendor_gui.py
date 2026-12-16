"""Run the actual GUI installer through a disposable non-root session."""
import http.client
import json
import os
import secrets
from pathlib import Path
import subprocess
import time
from urllib.parse import urlsplit


def main():
    with subprocess.Popen(["./hermes-config-manager", "--no-open"], stdout=subprocess.PIPE, text=True) as app:
        try:
            url = urlsplit(app.stdout.readline().strip())
            assert url.hostname == "127.0.0.1" and url.fragment

            def call(path, data=None):
                connection = http.client.HTTPConnection(url.hostname, url.port, timeout=20)
                try:
                    connection.request("POST" if data is not None else "GET", path,
                                       json.dumps(data) if data is not None else None,
                                       {"X-HCM-Token": url.fragment, "Content-Type": "application/json"})
                    response = connection.getresponse()
                    payload = json.loads(response.read())
                    assert response.status < 300, payload.get("error", "HTTP request failed")
                    return payload
                finally:
                    connection.close()

            plan = call("/api/hermes/plan", {})
            assert call("/api/hermes/apply", {"code": plan["code"]})["status"] == "pending"
            deadline = time.monotonic() + 1050
            while time.monotonic() < deadline:
                result = call("/api/hermes/result")
                if result["status"] != "pending":
                    assert result["status"] in {"verified", "installed with findings"}, result["message"]
                    print("PASS: actual GUI plan, official Hermes install and version check")
                    print(result["message"])
                    break
                time.sleep(3)
            else:
                raise AssertionError("Hermes installation did not finish within the fixture timeout.")

            # The disposable account needs only a synthetic, loopback-only API adapter.
            envfile = Path.home() / ".hermes/.env"
            envfile.write_text("API_SERVER_KEY=" + secrets.token_hex(32) + "\nAPI_SERVER_PORT=18642\n")
            envfile.chmod(0o600)
            for kind in ("gateway-install", "gateway-start"):
                gateway = call("/api/service/plan", {"kind": kind})
                assert call("/api/service/apply", {"code": gateway["code"]})["status"] == "pending"
                deadline = time.monotonic() + 120
                while time.monotonic() < deadline:
                    result = call("/api/service/result")
                    if result["status"] != "pending":
                        assert result["status"] == "verified", result["message"]
                        break
                    time.sleep(2)
                else:
                    raise AssertionError(f"{kind} did not finish.")
            print("PASS: real Hermes user gateway installed and running under systemd")

            if os.environ.get("HCM_QUALIFY_DESKTOP") == "1":
                desktop = call("/api/service/plan", {"kind": "desktop"})
                assert call("/api/service/apply", {"code": desktop["code"]})["status"] == "pending"
                deadline = time.monotonic() + 540
                while time.monotonic() < deadline:
                    result = call("/api/service/result")
                    assert result["status"] != "failed", result["message"]
                    windows = subprocess.run(["xdotool", "search", "--onlyvisible", "--name", "Hermes"],
                                             capture_output=True, text=True, timeout=10)
                    if windows.returncode == 0 and windows.stdout.strip():
                        print("PASS: visible Hermes Desktop window in Xvfb")
                        return
                    time.sleep(3)
                raise AssertionError("The visible Desktop window could not be verified.")
        finally:
            app.terminate()


if __name__ == "__main__":
    main()
