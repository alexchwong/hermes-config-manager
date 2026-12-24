"""Private test client for a disposable packaged HCM session. No token in arguments or logs."""
from getpass import getpass
from http.client import HTTPConnection
import json
import re
import time
from urllib.parse import urlsplit


class WorkflowClient:
    def __init__(self, launch_url):
        parsed = urlsplit(launch_url)
        if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
                or parsed.netloc != f"127.0.0.1:{parsed.port}" or parsed.path != "/" or parsed.query
                or not re.fullmatch(r"[A-Za-z0-9_-]{43}", parsed.fragment)):
            raise ValueError("Use the private loopback launch URL for the disposable installation.")
        self.port = parsed.port
        self.token = parsed.fragment

    def request(self, route, payload=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=45)
        try:
            connection.request("GET" if payload is None else "POST", "/api/" + route,
                               body=None if payload is None else json.dumps(payload),
                               headers={"Content-Type": "application/json", "X-HCM-Token": self.token})
            response = connection.getresponse()
            if response.status not in (200, 202):
                raise RuntimeError(f"Operation refused ({response.status}). Review current state in HCM.")
            return json.loads(response.read())
        finally:
            connection.close()

    def managed(self, operation, approve, **fields):
        """Review an exact selection. Never pass file paths, credentials or terminal answers."""
        if set(fields) - {"backup", "environment", "reference", "profile", "choice", "removalMode", "modelVendor", "model"}:
            raise ValueError("Unsupported review fields.")
        plan = self.request("managed/plan", {"operation": operation, **fields})
        if not approve(plan):
            return None
        request = {"code": plan["code"]}
        if operation in {"cloud-provider-online", "cloud-add-openrouter"}:
            request["confirmation"] = "cloud-online"
        if plan.get("approval", {}).get("authentication") == "disabled":
            request["confirmation"] = "local-only"
        self.request("managed/apply", request)
        deadline = time.monotonic() + 7200
        while time.monotonic() < deadline:
            result = self.request("managed/result")
            if result["status"] != "pending":
                return result
            time.sleep(1)
        raise TimeoutError("Inspect the current operation before retrying.")

    def workflow(self, operation, approve):
        plan = self.request("workflow/plan", {"operation": operation})
        while plan.get("steps"):
            if not approve(plan):
                return self.request("workflow/cancel", {"code": plan["code"]})
            self.request("workflow/apply", {"code": plan["code"]})
            if plan["steps"][0]["kind"] == "hcm":
                return {"status": "relaunch", "next": "Inspect workflow/result in the new session."}
            result = {"status": "pending"}
            while result["status"] == "pending":
                time.sleep(1)
                result = self.request("workflow/result")
            if result["status"] != "paused":
                return result
            plan = result["next"]
        return plan

    def storage(self, approve):
        plan = self.request("managed/plan", {"operation": "inspect-storage"})
        if plan["operation"] != "inspect-storage" or not approve(plan["effect"]):
            return None
        self.request("managed/apply", {"code": plan["code"]})
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            result = self.request("managed/result")
            if result["status"] != "pending":
                if result["status"] != "verified" or "storage" not in result:
                    raise RuntimeError("No verified storage result. Check the private terminal and rescan.")
                return result["storage"]
            time.sleep(1)
        raise TimeoutError("Inspection still pending. Check the terminal before starting another operation.")


if __name__ == "__main__":
    client = WorkflowClient(getpass("Disposable HCM launch URL: "))
    print(json.dumps(client.request("models/rescan"), indent=2))
    report = client.storage(lambda effect: input(effect + " Type INSPECT to proceed: ") == "INSPECT")
    if report is not None:
        print(json.dumps(report, indent=2))
