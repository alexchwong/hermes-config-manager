"""Exercise the pinned gateway process in an offline runner container."""

import http.client
import json
import os
import time


def request(token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    connection = http.client.HTTPConnection("127.0.0.1", 19120, timeout=3)
    try:
        connection.request("GET", "/api/profiles", headers=headers)
        with connection.getresponse() as response:
            return response.status, response.read(1 << 20)
    finally:
        connection.close()


def main():
    assert os.geteuid() == 10000, "Run only as the contained fixture user."
    assert set(os.listdir("/sys/class/net")) == {"lo"}, "The fixture must be disconnected."
    deadline = time.monotonic() + 50
    while True:
        try:
            denied, _ = request()
            break
        except (OSError, http.client.HTTPException):
            if time.monotonic() >= deadline:
                raise RuntimeError("The pinned gateway HTTP listener did not become reachable.") from None
            time.sleep(0.5)
    assert denied == 401, f"Unauthenticated profiles request returned {denied}."
    allowed, result = request(os.environ["HERMES_DASHBOARD_SESSION_TOKEN"])
    assert allowed == 200, f"Authenticated profiles request returned {allowed}."
    assert any(row.get("name") == "default" for row in json.loads(result)["profiles"])
    print("PASS pinned Hermes gateway's own listener serves authenticated profiles in the offline container.")


if __name__ == "__main__":
    main()
