"""Exercise product routes through a disposable non-root GUI session."""
import http.client
import json
import os
from pathlib import Path
import subprocess
from urllib.parse import urlsplit


def main():
    with subprocess.Popen(["./hermes-config-manager", "--no-open"], stdout=subprocess.PIPE, text=True) as app:
        try:
            url = urlsplit(app.stdout.readline().strip())
            assert url.hostname == "127.0.0.1" and url.fragment

            def call(path, data=None, *, expected=None):
                connection = http.client.HTTPConnection(url.hostname, url.port, timeout=20)
                try:
                    connection.request("POST" if data is not None else "GET", path,
                                       json.dumps(data) if data is not None else None,
                                       {"X-HCM-Token": url.fragment, "Content-Type": "application/json"})
                    response = connection.getresponse()
                    payload = json.loads(response.read())
                    if expected is None:
                        assert response.status < 300, payload.get("error", "HTTP request failed")
                    else:
                        assert response.status == expected, (path, response.status, payload)
                    return payload
                finally:
                    connection.close()

            if os.environ.get("HCM_QUALIFY_AGENTS") == "1":
                from slice2_gui import qualify_agents
                qualify_agents(call)
            if os.environ.get("HCM_QUALIFY_PROFILE_REMOVAL") == "1":
                from slice2_gui import qualify_profile_removal
                qualify_profile_removal(call)
            if any(os.environ.get(key) == "1" for key in ("HCM_QUALIFY_AGENTS", "HCM_QUALIFY_PROFILE_REMOVAL")):
                return
            # Use the real HTTP endpoints and confirm that legacy install
            # actions cannot start an independent host runtime through HCM.
            home = Path.home()
            assert not (home / ".hermes").exists()
            for action in ("hermes", "hermes-upgrade"):
                result = call(f"/api/{action}/plan", {}, expected=410)
                assert "protected Hermes runtimes" in result["error"]
                call(f"/api/{action}/apply", {"code": "a" * 64}, expected=410)
            for kind in ("gateway-install", "gateway-start", "desktop"):
                result = call("/api/service/plan", {"kind": kind}, expected=409)
                assert "verified managed runtime" in result["error"]
            call("/api/service/apply", {"code": "a" * 64}, expected=409)
            assert not (home / ".hermes").exists()
            assert not (home / ".local/bin/hermes").exists()
            print("PASS: HCM refuses retired host installers and host execution paths")
        finally:
            app.terminate()


if __name__ == "__main__":
    main()
