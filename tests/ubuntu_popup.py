"""Exercise a real popup as a disposable Ubuntu fixture account."""
import http.client
import json
import os
import subprocess
import time
from urllib.parse import urlsplit


def invoke(command, check=True):
    return subprocess.run(command, check=check, capture_output=True, text=True, timeout=20)


def wait_until(function, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = function()
        if result:
            return result
        time.sleep(.25)
    raise AssertionError("Fixture timed out waiting for the expected result.")


def main():
    # Keep the display stable across short-lived xdotool clients and the popup.
    def ready():
        result = invoke(["xdotool", "getdisplaygeometry"], check=False)
        return result.stdout.strip() if result.returncode == 0 else None

    print("Authenticated X display geometry:", wait_until(ready, 10), flush=True)
    with subprocess.Popen(["./hermes-config-manager", "--no-open"], stdout=subprocess.PIPE, text=True) as app:
        try:
            url = urlsplit(app.stdout.readline().strip())
            assert url.hostname == "127.0.0.1" and url.fragment
            def api(path, value=None):
                connection = http.client.HTTPConnection(url.hostname, url.port, timeout=10)
                try:
                    connection.request("POST" if value is not None else "GET", path,
                                       None if value is None else json.dumps(value),
                                       {"X-HCM-Token": url.fragment, "Content-Type": "application/json"})
                    response = connection.getresponse()
                    result = json.loads(response.read())
                    assert response.status < 300, result.get("error", "HTTP failure")
                    return result
                finally:
                    connection.close()
            plan = api("/api/docker/plan", {})
            assert plan["actions"] == [["/usr/bin/apt-get", "install", "-y", "--no-remove", "docker.io"]]
            api("/api/docker/apply", {"code": plan["code"]})
            def terminal_window():
                result = invoke(["xdotool", "search", "--name", "^Hermes Container Manager$"], check=False)
                if result.returncode == 0:
                    return result.stdout.strip()
                status = api("/api/docker/result")
                assert status["status"] == "pending", status["message"]
                return None
            window = wait_until(terminal_window, 20)
            # Let the runner complete its read-only diagnostics and activate the prompt.
            time.sleep(2)
            invoke(["xdotool", "windowfocus", window])
            invoke(["xdotool", "type", "--clearmodifiers", os.environ["HCM_FIXTURE_PASSWORD"]])
            invoke(["xdotool", "key", "Return"])
            def outcome():
                result = api("/api/docker/result")
                return result if result["status"] != "pending" else None
            result = wait_until(outcome, 600)
            assert result["status"] == "verified", result["message"]
            assert invoke(["dpkg-query", "-W", "-f=${db:Status-Status}", "docker.io"]).stdout == "installed"
            print("PASS: real Xvfb popup, terminal authentication and verified docker.io installation")
        finally:
            app.terminate()


if __name__ == "__main__":
    main()
