"""Verify selective legacy gateway removal through the extracted candidate."""
import http.client
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import urlsplit

from ubuntu_popup import invoke, wait_until

UNIT = "hermes-hcm-maintenance.service"
ROUTE = "/api/legacy-gateway-migrate"


def main():
    with subprocess.Popen(["./hermes-config-manager", "--no-open"], stdout=subprocess.PIPE, text=True) as app:
        try:
            url = urlsplit(app.stdout.readline().strip())
            assert url.hostname == "127.0.0.1" and url.fragment

            def request(path, value=None, expected=200):
                conn = http.client.HTTPConnection(url.hostname, url.port, timeout=10)
                try:
                    conn.request("POST" if value is not None else "GET", path,
                                 None if value is None else json.dumps(value),
                                 {"X-HCM-Token": url.fragment, "Content-Type": "application/json"})
                    response = conn.getresponse()
                    result = json.loads(response.read())
                    assert response.status == expected, result.get("error", "HTTP failure")
                    return result
                finally:
                    conn.close()

            plan = request(ROUTE + "/plan", {"unit": UNIT, "remove": True})
            target = Path(plan["unit"])
            assert plan["sourceUnit"] == UNIT and target.is_file()
            request(ROUTE + "/apply", {"code": "wrong"}, expected=409)
            assert target.is_file()
            assert invoke(["systemctl", "is-active", UNIT]).stdout.strip() == "active"
            request(ROUTE + "/apply", {"code": plan["code"]}, expected=202)

            def terminal():
                result = invoke(["xdotool", "search", "--name", "^Hermes Container Manager$"], check=False)
                return result.stdout.strip() if result.returncode == 0 else None

            popup = wait_until(terminal, 20)
            time.sleep(2)
            invoke(["xdotool", "windowfocus", popup])
            invoke(["xdotool", "type", "--clearmodifiers", os.environ["HCM_FIXTURE_PASSWORD"]])
            invoke(["xdotool", "key", "Return"])

            def outcome():
                result = request(ROUTE + "/result")
                return result if result["status"] != "pending" else None

            result = wait_until(outcome, 40)
            assert result["status"] == "verified", result["message"]
            assert not target.exists()
            assert invoke(["systemctl", "is-active", UNIT], check=False).stdout.strip() == "inactive"
            assert Path(plan["backup"]).stat().st_mode & 0o777 == 0o600
            assert (Path.home() / ".hermes/.env").read_bytes() == b"KEY=synthetic-fixture\n"
            print("PASS: preview and refusal kept the service live. The real sudo popup removed only the confirmed root service.")
        finally:
            app.terminate()
            app.wait(timeout=5)


if __name__ == "__main__":
    main()
