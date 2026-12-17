import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

from hcm.server import LocalServer


class LocalSessionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.server = LocalServer(self.home, self.home / "state", "Ubuntu test")
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, path, method="GET", body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        self.addCleanup(connection.close)
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, path, None if body is None else json.dumps(body), headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def auth(self, **extra):
        return {"X-HCM-Token": self.server.token, **extra}

    def test_rejects_cross_origin_wrong_host_and_missing_token(self):
        self.assertEqual(self.request("/api/overview")[0], 403)
        self.assertEqual(self.request("/api/overview", **self.auth(Host="other.test"))[0], 403)
        self.assertEqual(self.request("/api/overview", **self.auth(Origin="http://other.test"))[0], 403)
        self.assertEqual(self.request("/api/overview", **self.auth())[0], 200)

    def plan(self, path):
        return self.request("/api/workspace/plan", "POST", {"path": str(path)}, **self.auth())

    def apply(self, plan):
        return self.request("/api/workspace/apply", "POST",
                            {k: plan[k] for k in ("id", "code")}, **self.auth())

    def test_workspace_preview_confirmation_and_replay(self):
        workspace = self.home / "work"
        status, plan = self.plan(workspace)
        self.assertEqual(status, 200)
        self.assertFalse(workspace.exists())
        self.assertEqual(len(plan["actions"]), 3)
        self.assertEqual(self.apply(dict(plan, code="wrong"))[0], 409)
        self.assertEqual(self.apply(plan)[0], 200)
        self.assertEqual(self.apply(plan)[0], 409)
        self.assertEqual(set(os.listdir(workspace)), {"local-agents", "cloud-agents"})
        self.assertEqual(workspace.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.plan(workspace)[1]["actions"], [])

    def test_changed_state_symlink_and_parallel_confirmation(self):
        path = self.home / "work"
        _, plan = self.plan(path)
        path.mkdir()
        self.assertEqual(self.apply(plan)[0], 409)
        child = path / "local-agents"
        child.symlink_to(self.home, target_is_directory=True)
        self.assertEqual(self.plan(path)[0], 409)
        with self.server.lock:
            self.assertEqual(self.plan(self.home / "other")[0], 409)

    def test_existing_permissions_change_only_after_confirmation(self):
        path = self.home / "existing"
        path.mkdir(mode=0o755)
        path.chmod(0o755)
        _, plan = self.plan(path)
        self.assertEqual(path.stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.apply(plan)[0], 200)
        self.assertEqual(path.stat().st_mode & 0o777, 0o700)

    def test_backup_preview_cancel_and_apply_through_loopback(self):
        state = self.server.workspace.state
        directory = state / ("service-" + "a" * 64 + "-backup")
        directory.mkdir(mode=0o700)
        journal = directory.with_name(directory.name[:-7] + ".json")
        journal.write_text('{"status":"verified"}')
        journal.chmod(0o600)
        backup = directory / ".env"
        backup.write_text("KEY=synthetic-private-value\n")
        backup.chmod(0o600)
        status, inventory = self.request("/api/maintenance", **self.auth())
        self.assertEqual(status, 200)
        self.assertNotIn("synthetic-private-value", json.dumps(inventory))
        _, plan = self.request("/api/maintenance/plan", "POST",
                               {"action": "backups", "ids": [inventory["backups"][0]["id"]]}, **self.auth())
        self.assertTrue(backup.exists())
        self.assertEqual(self.request("/api/maintenance/apply", "POST", {"code": "wrong"}, **self.auth())[0], 409)
        self.assertTrue(backup.exists())
        self.assertEqual(self.request("/api/maintenance/apply", "POST", {"code": plan["code"]}, **self.auth())[0], 409)
        self.assertTrue(backup.exists())
        approval = {"code": plan["code"], "confirmation": "REMOVE BACKUPS"}
        self.assertEqual(self.request("/api/maintenance/apply", "POST", approval, **self.auth())[0], 202)
        self.server.vendor_job[0].join(timeout=3)
        self.assertEqual(self.request("/api/maintenance/result", **self.auth())[1]["status"], "verified")
        self.assertFalse(backup.exists())

    def test_folder_plans_are_private_single_use_and_exclusive(self):
        profile = self.home / ".hermes"
        profile.mkdir()
        (profile / "config.yaml").write_text('{"model":{"provider":"ollama"}}')
        self.assertEqual(self.request("/api/inventory")[0], 403)
        workspace = self.home / "hermes-work"
        _, plan = self.plan(workspace)
        self.apply(plan)
        body = {"name": "default", "input": "incoming", "output": "outgoing"}
        path = "/api/agents/folders/"
        status, first = self.request(path + "plan", "POST", body, **self.auth())
        self.assertEqual(status, 200)
        self.assertFalse((workspace / "local-agents/default").exists())
        self.plan(workspace)
        self.assertEqual(self.request(path + "apply", "POST", {"code": first["code"]}, **self.auth())[0], 409)
        _, plan = self.request(path + "plan", "POST", body, **self.auth())
        for status in (200, 409):
            self.assertEqual(self.request(path + "apply", "POST", {"code": plan["code"]}, **self.auth())[0], status)
        self.assertTrue((workspace / "local-agents/default/incoming").is_dir())
        self.assertEqual(self.plan(self.server.workspace.state / "other")[0], 409)

    def test_report_exports_only_sanitized_operation_status(self):
        state = self.server.workspace.state
        record = state / ("privilege-" + "c" * 64 + ".json")
        record.write_text(json.dumps({"status": "failed", "message": "synthetic-private-value",
                                      "completed": [["synthetic-private-argument"]], "remaining": [["other"]]}))
        record.chmod(0o600)
        self.assertEqual(self.request("/api/report")[0], 403)
        status, payload = self.request("/api/report", **self.auth())
        self.assertEqual(status, 200)
        self.assertEqual(payload["operations"], [{"category": "privilege", "id": "cccccccccccc",
                                                  "status": "failed", "completed": 1, "remaining": 1}])
        self.assertNotIn("synthetic-private", json.dumps(payload))
