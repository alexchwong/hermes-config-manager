import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from hcm import desktop_client as desk, privilege as priv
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

    @staticmethod
    def release(v, bs):
        architecture = "arm64" if os.uname().machine == "aarch64" else "x86_64"
        return dict(
            version=v,
            architecture=architecture,
            sha512=base64.b64encode(hashlib.sha512(bs).digest()).decode(),
            size=len(bs),
            url=f"https://{desk.HERMES_ASSETS}/releases/tag/v{v}/HermesBundled-{v}-linux-{architecture}.AppImage",
        )

    def test_stop_refusal_and_gateway_timeout_both_return_conflict(self):
        def stop():
            return self.request("/api/managed/desktop/stop", "POST",
                                dict(environment="cloud", reference="a" * 64), **self.auth())

        with patch("hcm.managed_files.owner_token", return_value="fixture"), \
                patch.object(desk, "open_gateway", side_effect=TimeoutError("private detail")) as gateway:
            with self.server.lock:
                code, reply = stop()
            self.assertEqual(code, 409)
            self.assertIn("Another change is in progress.", reply["error"])
            gateway.assert_not_called()
            code, reply = stop()
            self.assertEqual(code, 409)
            self.assertIn("timed out", reply["error"])
            self.assertNotIn("private detail", reply["error"])
            gateway.assert_called_once()

    def test_grouped_upgrade_consumes_one_review_and_rescans(self):
        from hcm import server
        self.server.app_version = "0.1.0"
        request = lambda action, data: self.request("/api/workflow/" + action, "POST", data, **self.auth())
        package = {"version": "0.1.0"}
        self.enterContext(patch("hcm.application_update.release", return_value=package))
        self.enterContext(patch("hcm.inventory.managed_installation", return_value="Installed"))
        version = self.enterContext(patch("hcm.managed_service.service_version", return_value="different"))
        desktop = self.enterContext(patch.object(desk, "installed_package_evidence",
                                   return_value={"version": "1.0.0", "status": "installed"}))
        self.enterContext(patch.object(server, "workflow_status", return_value={"reference": "a"*64}))
        self.enterContext(patch("hcm.versions.official_hermes_release", return_value=({}, "1.2.3")))
        release = self.enterContext(patch("hcm.versions.linux_desktop_release", return_value=self.release("1.1.0", b"x")))
        status, plan = request("plan", {"operation": "upgrade"})
        self.assertEqual(status, 200, plan)
        self.assertEqual([step["kind"] for step in plan["steps"]], ["managed", "desktop"])
        code = {"code": plan["code"]}
        self.assertEqual(request("cancel", code)[0], 200)
        self.assertEqual(request("apply", code)[0], 409)
        _, plan = request("plan", {"operation": "upgrade"})
        release.return_value = self.release("1.1.0", b"changed")
        with patch.object(server.subprocess, "Popen") as process:
            self.assertEqual(request("apply", {"code": plan["code"]})[0], 202)
            self.server.vendor_job[0].join(5)
            self.assertEqual(self.request("/api/workflow/result", **self.auth())[1]["status"], "interrupted")
            process.assert_not_called()
        version.return_value = "current"
        desktop.return_value = {"status": "installed", "version": "1.1.0"}
        _, done = request("plan", {"operation": "upgrade"})
        self.assertEqual(done["stage"], "complete")
        self.assertNotIn("code", done)
        self.assertFalse(self.server.plans)

    def test_release_check_keeps_plan_and_matches_update(self):
        from hcm import application_update, managed_service
        locations = self.request("/api/overview", **self.auth())[1]["locations"]
        self.assertEqual(locations, {"hcm": str(Path(__file__).resolve().parents[1]),
                                     "service": str(managed_service.CODE),
                                     "backups": str(managed_service.STATE / "backups")})
        def check(**body):
            return self.request("/api/versions/check", "POST", body, **self.auth())

        def plan():
            return self.request("/api/hcm-update/plan", "POST", {}, **self.auth())

        for platform in ("Ubuntu", "Ubuntu WSL2"):
            self.server.platform = platform
            self.assertEqual(check(app="hcm", extra=True)[0], 409)
            for installed, allowed in (("1.0.0", True), ("1.1.0", False), ("1.1.0-dev", True), ("2.0.0", False)):
                self.server.app_version = installed
                self.server.plans["held"] = ("code", {})
                package = dict(version="1.1.0", url="https://example.org/package", sha256="a"*64)
                with patch.object(application_update, "release", return_value=package):
                    code, result = check(app="hcm")
                    self.assertEqual(code, 200)
                    self.assertEqual(result["status"] == "Update available", allowed)
                    self.assertEqual(result["url"], package["url"])
                    self.assertIn("held", self.server.plans)
                    self.assertIn("standard owner", plan()[1]["error"])
                    with patch.object(application_update, "target", return_value=self.home), patch.object(application_update, "identity", return_value={}):
                        self.assertEqual(plan()[0] == 200, allowed)
            self.server.plans["held"] = ("code", {})
            with patch.object(application_update, "release", side_effect=ValueError):
                self.assertIsNone(check(app="hcm")[1]["latest"])
                self.assertEqual(plan()[0], 409)
            with patch("hcm.versions.linux_desktop_release", return_value=dict(package, architecture="x86_64")):
                self.assertEqual(check(app="desktop-linux")[1]["url"], package["url"])
            with patch("hcm.versions.linux_desktop_release", side_effect=ValueError):
                self.assertNotIn("url", check(app="desktop-linux")[1])
            self.assertIn("held", self.server.plans)

    def test_recovery_overview_requires_matching_inspection_after_lost_reply(self):
        marker = self.server.workspace.state / "managed-retained.json"
        record = self.server.workspace.state / "privilege-result.json"

        def overview():
            status, result = self.request("/api/overview", **self.auth())
            self.assertEqual(status, 200)
            return result["managedInstallation"], result["managedRetained"], result["managedRemovalMode"]

        review = ("Review required", None, None)
        with patch("hcm.server.inventory.managed_installation", return_value="Missing"):
            priv.write_record(marker, {"status": "retained", "mode": "delete"})
            self.assertEqual(overview(), review)
            self.server.popup = (None, record)
            for status, state in (("removing", "legacy-removing"), ("retained", "legacy-removed")):
                priv.write_record(marker, {"status": status, "mode": "keep"})
                priv.write_record(record, {"status": "verified", "recovery": {"state": state, "mode": "keep"}})
                self.assertEqual(overview(), ("Missing", status, None))
                priv.write_record(marker, {"status": status, "mode": "delete"})
                self.assertEqual(overview(), review)
            for mode in ("backup", "delete"):
                priv.write_record(marker, {"status": "retained", "mode": mode})
                priv.write_record(record, {"status": "verified", "recovery": {"state": "removed", "mode": mode}})
                self.assertEqual(overview(), ("Missing", "retained", mode))
            for detail in ("uncertain", "incompatible", "backups-only"):
                priv.write_record(record, {"status": "verified", "detailState": detail})
                self.assertEqual(overview(), review)
            priv.write_record(record, {"status": "verified", "detailState": "incomplete"})
            with patch("hcm.server.inventory.managed_installation", return_value="Incomplete"):
                self.assertEqual(overview(), ("Incomplete", None, None))

    def test_bare_keep_actions_bind_to_exact_recovery_without_snapshot_fallback(self):
        record = self.server.workspace.state / "privilege-result.json"
        self.server.popup = (unittest.mock.Mock(poll=lambda: 0), record)
        for state, operation, key, value in (("legacy-removing", "resume-removal", "removalMode", "keep"),
                                              ("legacy-removed", "reinstall", "choice", "reuse")):
            priv.write_record(record, {"status": "verified", "recovery": {"state": state, "mode": "keep",
                                                                         "reference": "a" * 64}})
            with patch("hcm.server.sudo_terminal", return_value="/usr/bin/xterm"):
                code, plan = self.request("/api/managed/plan", "POST", {"operation": operation}, **self.auth())
                self.assertEqual(code, 200, plan)
                self.assertEqual(plan[key], value)
                self.assertEqual(plan["reference"], "a" * 64)
                for changed in ({"reference": "b" * 64}, {"removalMode": "delete"}, {"choice": "fresh"}):
                    code, _ = self.request("/api/managed/plan", "POST", {"operation": operation, **changed}, **self.auth())
                    self.assertEqual(code, 409)

    def test_desktop_overview_evidence(self):
        state = self.server.workspace.state
        directory = state / "desktop-packages"
        directory.mkdir(mode=0o700)
        receipt = directory / "current.json"
        meta = self.release("1.9.0", b"old")
        package = directory / desk.package_name(meta)

        def check(expected):
            code, body = self.request("/api/overview", **self.auth())
            self.assertEqual(code, 200)
            pair = ("1.9.0", str(package)) if expected == "installed" else (None, None)
            self.assertEqual(
                (body["desktopPackageStatus"], body["desktopVersion"], body["desktopPath"]), (expected, *pair)
            )

        check("absent")
        with patch.object(self.server, "desktop", object()):
            check("absent")
        receipt.write_text("{")
        receipt.chmod(0o600)
        check("unverified")
        priv.write_record(receipt, meta)
        check("unverified")
        package.write_bytes(b"old")
        check("installed")
        real = Path.lstat

        def foreign_package(path):
            info = real(path)
            return os.stat_result((*info[:4], info.st_uid + 1, *info[5:])) if path == package else info

        with patch.object(Path, "lstat", autospec=True, side_effect=foreign_package):
            check("unverified")
        priv.write_record(receipt, dict(meta, architecture="wrong"))
        check("unverified")
        priv.write_record(receipt, meta)
        package.write_bytes(b"size mismatch")
        check("unverified")
        package.write_bytes(b"old")
        for item in (package, receipt):
            saved = item.rename(item.with_suffix(".saved"))
            item.symlink_to(saved)
            check("unverified")
            item.unlink()
            saved.rename(item)
        with patch("hcm.server.versions.linux_desktop_release", return_value=self.release("1.10.0", b"new")):
            code, body = self.request("/api/desktop/plan", "POST", {"operation": "repair"}, **self.auth())
            self.assertEqual(code, 409)
            self.assertIn("Check official Linux release", body["error"])
        with patch("hcm.server.versions.linux_desktop_release", side_effect=OSError):
            self.assertEqual(self.request("/api/desktop/plan", "POST", {}, **self.auth())[0], 409)

    def test_receipt_changed_during_staging(self):
        state = self.server.workspace.state
        old, new, changed = (
            self.release(v, bs) for v, bs in [("1.9.0", b"old"), ("1.10.0", b"new"), ("1.11.0", b"newer")]
        )
        directory = state / "desktop-packages"
        directory.mkdir(mode=0o700)
        receipt = directory / "current.json"
        (directory / desk.package_name(old)).write_bytes(b"old")
        (directory / desk.package_name(changed)).write_bytes(b"newer")
        priv.write_record(receipt, old)
        src = state / "source"
        src.write_bytes(b"new")
        pen = state / "result"
        plan = {"release": new, "source": str(src), "installedPackage": desk.installed_package_evidence(state)}
        assert plan["installedPackage"]["version"] == "1.9.0"
        desk.check_install_receipt(state, plan)
        with (
            patch.object(desk, "linux_desktop_release", return_value=new),
            patch.object(desk, "BWRAP", str(src)),
            patch.object(desk, "unpack", return_value=None),
            patch.object(desk, "cache_mark", side_effect=lambda *args: priv.write_record(receipt, changed)),
            patch.object(desk, "register_desktop_entries", side_effect=AssertionError("no registration")),
        ):
            desk.install_package(state, plan, pen)
        assert not (directory / desk.package_name(new)).exists() and json.loads(receipt.read_text()) == changed
        self.assertIn("changed after review", json.loads(pen.read_text())["message"])

    def test_retired_docker_removal_preserves_other_approval(self):
        self.server.plans["ssh"] = ("fixture-code", {})
        for endpoint in ("plan", "apply"):
            for package in ("docker.io", "docker-ce", "snap-docker"):
                with self.subTest(endpoint=endpoint, package=package), patch("hcm.server.sudo_terminal") as terminal:
                    status, result = self.request("/api/docker-remove/" + endpoint, "POST",
                                                  {"package": package, "replace": True}, **self.auth())
                    self.assertEqual(status, 409)
                    self.assertIn("no longer removes or replaces Docker", result["error"])
                    self.assertEqual(set(self.server.plans), {"ssh"})
                    terminal.assert_not_called()

    def test_desktop_apply_refuses_changed_installed_receipt(self):
        original = {"status": "installed", "version": "1.9.0", "path": "/fixture/old.AppImage"}
        changed = {"status": "installed", "version": "1.11.0", "path": "/fixture/new.AppImage"}
        release = {"version": "1.10.0", "sha512": "fixture", "architecture": "x86_64",
                   "url": "https://example.invalid/fixture", "size": 10}
        with (patch("hcm.desktop_client.installed_package_evidence", side_effect=[original, changed]),
              patch("hcm.server.versions.linux_desktop_release", return_value=release),
              patch("hcm.desktop_client.install_package") as install):
            status, plan = self.request("/api/desktop/plan", "POST", {"operation": "update"}, **self.auth())
            self.assertEqual(status, 200)
            self.assertEqual(plan["comparison"], "Newer version available")
            status, result = self.request("/api/desktop/apply", "POST", {"code": plan["code"]}, **self.auth())
            self.assertEqual(status, 409)
            self.assertIn("changed after review", result["error"])
            install.assert_not_called()

    def test_local_appimage_chooser(self):
        route = "/api/desktop/choose"
        package = self.home / "Hermes Desktop.AppImage"
        package.touch()
        with patch("hcm.server.subprocess.run") as run:
            self.assertEqual(self.request(route, "POST", {})[0], 403)
            run.assert_not_called()
            run.return_value.returncode = 1
            self.assertEqual(self.request(route, "POST", {}, **self.auth()), (200, {"source": None}))
            run.return_value.returncode = 0
            run.return_value.stdout = os.fsencode(package) + b"\n"
            self.assertEqual(self.request(route, "POST", {}, **self.auth()), (200, {"source": str(package)}))
            self.assertIn("--file-selection", run.call_args.args[0])
            run.side_effect = FileNotFoundError
            self.assertEqual(self.request(route, "POST", {}, **self.auth())[0], 409)
        self.assertFalse(self.server.plans)

    def test_desktop_reset_requires_confirmation_and_closed_role(self):
        from hcm.desktop_client import desktop_lock, preference_path
        state = self.server.workspace.state
        local, cloud = (preference_path(state, role) for role in ("local", "cloud"))
        for path in (local, cloud):
            path.write_text("{}")
        route = "/api/managed/desktop/reset"
        body = {"environment": "local", "confirm": True}
        self.assertEqual(self.request(route, "POST", body)[0], 403)
        for invalid in ({"environment": "local"}, dict(body, confirm=1), dict(body, environment="../cloud")):
            self.assertEqual(self.request(route, "POST", invalid, **self.auth())[0], 409)
        with desktop_lock(state, "local"):
            self.assertEqual(self.request(route, "POST", body, **self.auth())[0], 409)
        self.assertTrue(local.exists())
        with desktop_lock(state, "cloud"):
            self.assertEqual(self.request(route, "POST", body, **self.auth())[0], 200)
        self.assertFalse(local.exists())
        self.assertTrue(cloud.exists())

    def test_rejects_cross_origin_wrong_host_and_missing_token(self):
        self.assertEqual(self.request("/api/overview")[0], 403)
        self.assertEqual(self.request("/api/overview", **self.auth(Host="other.test"))[0], 403)
        self.assertEqual(self.request("/api/overview", **self.auth(Origin="http://other.test"))[0], 403)
        self.assertEqual(self.request("/api/overview", **self.auth())[0], 200)

    def test_workspace_preview_confirmation_and_replay(self):
        workspace = self.home / "work"
        for operation in ("plan", "apply", "apply"):
            status, _ = self.request("/api/workspace/" + operation, "POST", {"path": str(workspace)}, **self.auth())
            self.assertEqual(status, 410)
        self.assertFalse(workspace.exists())

    def test_changed_state_symlink_and_parallel_confirmation(self):
        path = self.home / "work"
        path.mkdir()
        (path / "local-agents").symlink_to(self.home, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.server.workspace.preview(str(path))
        with self.server.lock:
            self.assertEqual(self.request("/api/workspace/plan", "POST", {}, **self.auth())[0], 409)

    def test_existing_permissions_preserved_on_retired_plan(self):
        path = self.home / "existing"
        path.mkdir()
        path.chmod(0o755)
        status, _ = self.request("/api/workspace/plan", "POST", {"path": str(path)}, **self.auth())
        self.assertEqual(status, 410)
        self.assertEqual(path.stat().st_mode & 0o777, 0o755)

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

    def test_install_progress_and_worker_exit(self):
        from hcm.privilege import transfer_progress
        record = self.home / "test.json"
        report = transfer_progress(record, "Downloading Desktop", 100)
        with patch("time.monotonic", return_value=1e10):
            report(42)
        self.server.vendor_job = threading.current_thread(), record
        _, value = self.request("/api/desktop/result", **self.auth())
        self.assertEqual(value, {"status": "pending", "message": "Downloading Desktop",
                                 "bytesDone": 42, "bytesTotal": 100})
        self.server.vendor_job = threading.Thread(), record
        self.assertEqual(self.request("/api/desktop/result", **self.auth())[1]["status"], "interrupted")
        record.write_text('{"status": "verified", "message": "Installed"}')
        self.assertEqual(self.request("/api/desktop/result", **self.auth())[1]["status"], "verified")

    def test_install_preview_does_not_inspect_owner_docker_access(self):
        with (patch("hcm.server.shutil.which", return_value="/usr/bin/xterm"),
              patch("os.getgrouplist", return_value=[100, 101]) as groups,
              patch("hcm.server.subprocess.Popen") as popup):
            status, reply = self.request("/api/managed/plan", "POST", {"operation": "install"}, **self.auth())
            self.assertEqual(status, 200, reply)
            self.assertIn("managed", self.server.plans)
            groups.assert_not_called()
            popup.assert_not_called()

    @patch("hcm.server.sudo_terminal", new=lambda: "/usr/bin/xterm")
    def test_workflow_client_reads_only_verified_storage(self):
        from workflow_client import WorkflowClient

        with self.assertRaises(ValueError):
            WorkflowClient("http://localhost:1234/#" + self.server.token)
        client = WorkflowClient("http://" + self.server.authority + "/#" + self.server.token)
        with patch("hcm.server.subprocess.Popen") as launch:
            self.assertIsNone(client.storage(lambda _: False))
            launch.assert_not_called()

        def finish(*_):
            process, record = self.server.popup
            priv.write_record(record, {"status": "verified", "storage": {"logicalBytes": 14}})
            process.poll.return_value = 0

        with (patch("hcm.server.subprocess.Popen") as launch, patch("workflow_client.time.sleep", finish)):
            launch.return_value.poll.return_value = None
            self.assertEqual(client.storage(lambda _: True), {"logicalBytes": 14})
            launch.assert_called_once()
        with patch("hcm.models.rescan_engines", return_value=[]) as scan:
            self.assertEqual(self.request("/api/models/rescan")[0], 403)
            scan.assert_not_called()
            self.assertEqual(client.request("models/rescan"), {"engines": [], "protectedSelection": None})

    @patch("hcm.server.sudo_terminal", new=lambda: "/usr/bin/xterm")
    def test_inspection_plan_apply_and_result(self):
        from workflow_client import WorkflowClient
        client = WorkflowClient("http://" + self.server.authority + "/#" + self.server.token)
        rows = [dict(profile=name, raw="openrouter", selected="openrouter", state="configured")
                for name in ("default", "work")]

        def finish(*_):
            process, record = self.server.popup
            priv.write_record(record, {"status": status, "providers": providers})
            process.poll.return_value = 0

        with patch("hcm.server.subprocess.Popen") as launch, patch("workflow_client.time.sleep", finish):
            self.assertIsNone(client.managed("inspect-cloud", lambda _: False))
            launch.assert_not_called()
            for status, providers, expected in (("verified", rows, rows), ("failed", rows, []),
                    ("verified", [dict(rows[0], token="secret-canary")], [])):
                launch.reset_mock(return_value=True)
                launch.return_value.poll.return_value = None
                result = client.managed("inspect-cloud", lambda plan: True)
                self.assertEqual(result.get("providers", []), expected)
                self.assertNotIn("secret-canary", json.dumps(result))

    @patch("hcm.server.sudo_terminal", new=lambda: "/usr/bin/xterm")
    def test_expired_managed_review_cannot_be_replayed(self):
        _, plan = self.request("/api/managed/plan", "POST",
                               dict(operation="update", reference="a" * 64), **self.auth())
        with patch("hcm.server.subprocess.Popen") as launch:
            self.server.managed_deadline = 0
            for _ in range(2):
                status, _ = self.request("/api/managed/apply", "POST", {"code": plan["code"]}, **self.auth())
                self.assertEqual(status, 409)
                self.assertNotIn("managed", self.server.plans)
            launch.assert_not_called()

    def test_managed_apply_conflict_only_before_launch(self):
        from hcm.server import Handler

        reply = Handler.reply

        def lose_ack(handler, status, value):
            if status == 202:
                raise OSError("Lost launch acknowledgement")
            reply(handler, status, value)

        with (patch("hcm.server.sudo_terminal", return_value="/usr/bin/xterm"),
              patch("hcm.server.subprocess.Popen") as launch,
              patch.object(Handler, "reply", lose_ack),
              patch.object(self.server, "handle_error")):
            status, plan = self.request("/api/managed/plan", "POST",
                                        dict(operation="update", reference="a" * 64), **self.auth())
            self.assertEqual(status, 200)
            self.assertEqual(self.request("/api/managed/apply", "POST", dict(code="expired"), **self.auth()),
                             (409, {"error": "Review this plan before confirming."}))
            launch.assert_not_called()
            with self.assertRaises(http.client.RemoteDisconnected):
                self.request("/api/managed/apply", "POST", dict(code=plan["code"]), **self.auth())
            launch.assert_called_once()
            self.assertIs(self.server.popup[0], launch.return_value)
            self.assertNotIn("managed", self.server.plans)

    def test_deletion_needs_a_fresh_single_use_confirmation_for_the_same_plan(self):
        def post(route, **body):
            return self.request("/api/managed/" + route, "POST", body, **self.auth())

        body = {"operation": "remove-managed", "reference": "a" * 64}
        with (patch("hcm.server.shutil.which", return_value="/usr/bin/xterm"),
              patch("hcm.server.subprocess.Popen") as popup):
            popup.return_value.poll.return_value = 0
            self.assertEqual(post("plan", **body, removalMode="other")[0], 409)
            backup = post("plan", **body, removalMode="backup")[1]
            self.assertEqual(post("confirm-delete", code=backup["code"])[0], 409)
            plan = post("plan", **body, removalMode="delete")[1]
            for confirmation in (None, "", "DELETE", "x" * 43):
                self.assertEqual(post("apply", code=plan["code"], confirmation=confirmation)[0], 409)
                plan = post("plan", **body, removalMode="delete")[1]
            token = post("confirm-delete", code=plan["code"])[1]["confirmation"]
            changed = post("plan", **body, removalMode="delete")[1]
            self.assertEqual(post("apply", code=changed["code"], confirmation=token)[0], 409)
            plan = post("plan", **body, removalMode="delete")[1]
            token = post("confirm-delete", code=plan["code"])[1]["confirmation"]
            post("confirm-delete", cancel=True)
            self.assertEqual(post("apply", code=plan["code"], confirmation=token)[0], 409)
            plan = post("plan", **body, removalMode="delete")[1]
            token = post("confirm-delete", code=plan["code"])[1]["confirmation"]
            with patch("hcm.server.time.monotonic", return_value=1e12):
                self.assertEqual(post("apply", code=plan["code"], confirmation=token)[0], 409)
            popup.assert_not_called()
            plan = post("plan", **body, removalMode="delete")[1]
            token = post("confirm-delete", code=plan["code"])[1]["confirmation"]
            self.assertEqual(post("apply", code=plan["code"], confirmation=token)[0], 202)
            self.assertEqual(post("apply", code=plan["code"], confirmation=token)[0], 409)
            popup.assert_called_once()

    def test_second_launch_reuses_the_live_session_and_stores_no_address(self):
        from hcm import server
        state, url = self.server.workspace.state, "http://127.0.0.1:1234/#" + "a" * 43
        with server.session_handoff(state, url):
            self.assertEqual(server.live_session(state), url)
            self.assertEqual((state / server.SESSION_SOCKET).stat().st_mode & 0o777, 0o600)
            self.assertFalse([path for path in state.iterdir() if path.is_file() and url[-43:] in path.read_text(errors="replace")])
        self.assertFalse((state / server.SESSION_SOCKET).exists())
        with patch("hcm.server.time.sleep"), self.assertRaisesRegex(ValueError, "did not answer"):
            server.live_session(state)

    def test_second_launcher_exits_and_closing_the_owner_ends_the_session(self):
        import signal
        import socket
        import subprocess
        import sys
        from urllib.parse import urlsplit
        root = Path(__file__).resolve().parent.parent
        env = {**os.environ, "HOME": str(self.home), "PYTHONPATH": str(root)}
        env.pop("XDG_STATE_HOME", None)

        def launch():
            process = subprocess.Popen([sys.executable, "-m", "hcm.server", "--no-open"], cwd=root, env=env,
                                       stdout=subprocess.PIPE, text=True)
            self.addCleanup(process.stdout.close)
            self.addCleanup(process.kill)
            for line in process.stdout:
                if line.startswith("http://127.0.0.1:"):
                    return process, line.strip()
            self.fail("The launcher published no address.")

        def reachable(url):
            try:
                socket.create_connection(("127.0.0.1", urlsplit(url).port), 1).close()
                return True
            except OSError:
                return False

        owner, first = launch()
        second, again = launch()
        self.assertEqual(again, first)
        self.assertEqual(second.wait(timeout=10), 0)
        self.assertTrue(owner.poll() is None and reachable(first))
        owner.send_signal(signal.SIGHUP)
        owner.wait(timeout=10)
        self.assertFalse(reachable(first))
        fresh, url = launch()
        self.assertNotEqual(url, first)
        fresh.send_signal(signal.SIGHUP)
        fresh.wait(timeout=10)

    def test_menu_entry_belongs_to_the_standard_installation_only(self):
        from hcm import server
        package = self.home / ".local/share/hermes-config-manager"
        entry = self.home / ".local/share/applications" / server.APPLICATION_ENTRY
        with patch.dict("os.environ"):
            os.environ.pop("XDG_DATA_HOME", None)
            server.register_menu(self.home, "Native Ubuntu")
            self.assertFalse(entry.exists())
            with patch("hcm.application_update.target", return_value=package):
                server.register_menu(self.home, "WSL2 Ubuntu")
                self.assertFalse(entry.exists())
                server.register_menu(self.home, "Native Ubuntu")
                self.assertEqual(list(entry.parent.glob("hcm-hermes-*.desktop")), [])
                content = entry.read_text()
                self.assertIn("Terminal=true\n", content)
                self.assertIn(f'Exec="{package}/hermes-config-manager"\n', content)
                self.assertNotIn("http", content)
                entry.write_text("[Desktop Entry]\nName=Someone else\n")
                server.register_menu(self.home, "Native Ubuntu")
                self.assertEqual(entry.read_text(), "[Desktop Entry]\nName=Someone else\n")

    def test_docker_group_membership_changes_are_not_offered(self):
        for kind in ("group", "remove-group"):
            with self.subTest(kind=kind):
                status, reply = self.request("/api/prerequisite/plan", "POST", {"kind": kind}, **self.auth())
                self.assertEqual(status, 410)
                self.assertIn("Existing access is preserved", reply["error"])
                self.assertNotIn("prerequisite", self.server.plans)

    def test_startup_review_bound_to_receipt_direction_and_one_use_expiry(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        import io
        key = "hcm-" + "9"*16
        row = dict(id=key, product="Ollama", port=11434, role="neither", windows=False, listening=True)
        status = dict(localServers=[row])
        body = dict(action="provider-startup", server=key, enable=True, reference="b"*64)
        target = SimpleNamespace(mode="serve", unit=Path("ollama.service"))

        def evidence(*args):
            reply = io.StringIO(json.dumps(status))
            reply.status = 200
            return nullcontext(reply)

        def inspect(home, state, server, enable):
            if not enable:
                raise ValueError("Off already")
            return body, target, None, None, dict(source="ollama", port=11434)

        def post(name, request):
            return self.request("/api/maintenance/" + name, "POST", request, **self.auth())

        with patch("hcm.managed_files.FileClient.request", side_effect=evidence), \
                patch("hcm.privilege.system_startup_status", side_effect=ValueError), \
                patch("hcm.provider_startup.inspect_user", side_effect=inspect), \
                patch("hcm.provider_startup.change_user") as change:
            code, result = self.request("/api/models/startup", **self.auth())
            self.assertEqual(code, 200)
            self.assertEqual(result["rows"][0]["host"], "user")
            self.assertFalse(result["rows"][0]["enabled"])
            self.assertEqual(post("plan", dict(body, command="bad"))[0], 409)
            self.assertEqual(post("plan", dict(body, reference="c"*64))[0], 409)
            code, first = post("plan", body)
            self.assertEqual(code, 200)
            self.server.startup_deadline = 0
            self.assertEqual(post("apply", {"code": first["code"]})[0], 409)
            change.assert_not_called()
            _, latest = post("plan", body)
            self.assertNotEqual(first["code"], latest["code"])
            self.assertEqual(post("apply", {"code": latest["code"]})[0], 202)
            self.server.vendor_job[0].join(5)
            change.assert_called_once()
            self.assertEqual(post("apply", {"code": latest["code"]})[0], 409)

    def test_server_assignments_revalidate_and_consume_review_before_terminal(self):
        from contextlib import nullcontext
        import io

        key = "hcm-" + "a" * 16
        status = {"serverReview": "a" * 64,
                  "environments": [{"environment": name, "running": False} for name in ("local", "cloud")],
                  "localServers": [{"id": key, "port": 1235, "role": "neither", "listening": True}]}
        change = {"operation": "assign-servers", "reference": status["serverReview"], "assignments": {key: "local"}}

        def evidence(*args):
            reply = io.StringIO(json.dumps(status))
            reply.status = 200
            return nullcontext(reply)

        def post(name, request):
            return self.request("/api/managed/" + name, "POST", request, **self.auth())

        with patch("hcm.server.sudo_terminal", return_value="xterm"), patch("hcm.server.subprocess.Popen") as terminal, \
                patch("hcm.managed_service.service_version", return_value="current"), \
                patch("hcm.managed_files.FileClient.request", side_effect=evidence):
            self.assertEqual(post("plan", dict(change, port=9999))[0], 409)
            self.assertEqual(post("plan", dict(change, assignments={key: "cloud"}))[0], 409)
            code, first = post("plan", change)
            self.assertEqual(code, 200)
            self.assertIn("1235", first["settings"][0])
            status["environments"][0]["running"] = True
            self.assertEqual(post("apply", {"code": first["code"]})[0], 409)
            status["environments"][0]["running"] = False
            self.assertEqual(post("apply", {"code": first["code"]})[0], 409)
            terminal.assert_not_called()
            _, latest = post("plan", change)
            self.assertEqual(post("apply", {"code": latest["code"]})[0], 202)
            terminal.assert_called_once()
            self.assertEqual(post("apply", {"code": latest["code"]})[0], 409)
            terminal.assert_called_once()

    def test_missing_xterm_explains_install_at_preview_and_apply(self):
        request = {"operation": "restore", "backup": "a" * 32, "reference": "b" * 64}
        with patch("hcm.server.shutil.which", return_value=None) as which:
            status, error = self.request("/api/managed/plan", "POST", request, **self.auth())
            self.assertEqual(status, 409)
            self.assertIn("sudo apt install xterm", error["error"])
            which.return_value = "/usr/bin/xterm"
            _, plan = self.request("/api/managed/plan", "POST", request, **self.auth())
            which.return_value = None
            approved = {"code": plan["code"], "confirmation": "RESTORE"}
            status, error = self.request("/api/managed/apply", "POST", approved, **self.auth())
            self.assertEqual(status, 409)
            self.assertIn("sudo apt install xterm", error["error"])

    def test_retired_plans_are_refused_before_starting_a_terminal(self):
        with patch("hcm.server.subprocess.Popen") as terminal:
            for source in ("llmster", "windows-llmster", "lmstudio", "windows-lmstudio"):
                request = dict(operation="model-bind", modelVendor=source, environment="local", reference="a"*64)
                self.assertEqual(self.request("/api/managed/plan", "POST", request, **self.auth())[0], 409)
            for action in ("install", "configure", "start", "load-saved", "update", "apply-reload"):
                self.assertEqual(self.request("/api/models/plan", "POST", {"action": action}, **self.auth())[0], 409)
            terminal.assert_not_called()

    def test_local_only_requires_explicit_current_review_before_terminal(self):
        code = "a" * 64
        plan = {"operation": "model-bind", "approval": {"authentication": "disabled", "service": "legacy"}}
        self.server.plans["managed"] = (code, plan)
        self.server.managed_deadline = float("inf")
        with (patch("hcm.server.subprocess.Popen") as terminal, patch("hcm.server.sudo_terminal", return_value="/usr/bin/xterm"),
              patch("hcm.server.current_plan", return_value=plan)):
            approve = {"code": code, "confirmation": "local-only"}
            self.assertEqual(self.request("/api/managed/apply", "POST", approve, **self.auth())[0], 409)
            plan["approval"]["service"] = "current"
            self.assertEqual(self.request("/api/managed/apply", "POST", {"code": code}, **self.auth())[0], 409)
            terminal.assert_not_called()
            self.assertEqual(self.request("/api/managed/apply", "POST", approve, **self.auth())[0], 409)
            terminal.assert_not_called()

    def test_online_provider_requires_review_and_waits_for_terminal_acknowledgement(self):
        request = {"operation": "cloud-provider-online", "environment": "cloud", "reference": "a" * 64}
        with patch("hcm.server.subprocess.Popen") as popup, patch("hcm.server.sudo_terminal", return_value="/usr/bin/xterm"):
            status, plan = self.request("/api/managed/plan", "POST", request, **self.auth())
            self.assertEqual(status, 200)
            body = {"code": plan["code"]}
            self.assertEqual(self.request("/api/managed/apply", "POST", body, **self.auth())[0], 409)
            popup.assert_not_called()
            body["confirmation"] = "cloud-online"
            self.assertEqual(self.request("/api/managed/apply", "POST", body, **self.auth())[0], 202)
            popup.assert_called_once()
            process, record = self.server.popup
            process.poll.return_value = None
            record.write_text(json.dumps({"status": "unchanged", "providerFinished": True,
                                          "message": "No changes.", "private": "fixture-secret"}))
            _, waiting = self.request("/api/managed/result", **self.auth())
            self.assertEqual(waiting["status"], "pending")
            self.assertIn("Enter", waiting["message"])
            process.poll.return_value = 1
            _, finished = self.request("/api/managed/result", **self.auth())
            self.assertEqual(finished["status"], "unchanged")
            self.assertNotIn("fixture-secret", json.dumps(finished))
            self.assertEqual(self.request("/api/managed/apply", "POST", body, **self.auth())[0], 409)

    def test_managed_restore_requires_exact_confirmation_and_consumes_review(self):
        request = {"operation": "restore", "backup": "a" * 32, "reference": "b" * 64}
        with patch("hcm.server.subprocess.Popen") as terminal, patch("hcm.server.shutil.which", return_value="/usr/bin/xterm"):
            status, plan = self.request("/api/managed/plan", "POST", request, **self.auth())
            self.assertEqual(status, 200)
            self.assertEqual(plan["actions"][0][-2:], ["--backup", request["backup"]])
            status, _ = self.request("/api/managed/apply", "POST", {"code": plan["code"]}, **self.auth())
            self.assertEqual(status, 409)
            terminal.assert_not_called()
            approved = {"code": plan["code"], "confirmation": "RESTORE"}
            self.assertEqual(self.request("/api/managed/apply", "POST", approved, **self.auth())[0], 202)
            terminal.assert_called_once()
            self.assertEqual(self.request("/api/managed/apply", "POST", approved, **self.auth())[0], 409)

    def test_retired_request_revokes_only_matching_review(self):
        unit = self.home / ".config/systemd/user/hermes-gateway.service"
        unit.parent.mkdir(parents=True)
        unit.write_text("owner")
        def post(route, **body):
            return self.request("/api/" + route, "POST", body, **self.auth())

        with (patch("hcm.services.read_state") as inspect, patch("hcm.services.run_bounded") as execute,
              patch("hcm.server.sudo_terminal") as terminal):
            execute.return_value = (0, "")
            for slot, route in (("dispatch", "agents/dispatch"), ("workspace", "workspace")):
                for operation in ("plan", "apply"):
                    inspect.side_effect = [str(unit), str(unit), "inactive"]
                    status, review = post("service/plan", kind="gateway-stop")
                    self.assertEqual(status, 200)
                    self.server.plans[slot] = ("old", {})
                    self.assertEqual(post(route + "/" + operation, code="old")[0], 410)
                    self.assertNotIn(slot, self.server.plans)
                    execute.assert_not_called()
                    self.assertEqual(post("service/apply", code="wrong")[0], 409)
                    self.assertEqual(post("service/apply", code=review["code"])[0], 202)
                    worker, record = self.server.vendor_job
                    worker.join(5)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(json.loads(record.read_text())["status"], "verified")
                    execute.assert_called_once()
                    execute.reset_mock()
                    self.assertEqual(post("service/apply", code=review["code"])[0], 409)
            inspect.side_effect = [str(unit), "/changed.service"]
            status, review = post("service/plan", kind="gateway-stop")
            self.assertEqual(status, 200)
            self.assertEqual(post("workspace/plan")[0], 410)
            self.assertEqual(post("service/apply", code=review["code"])[0], 202)
            worker, record = self.server.vendor_job
            worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(json.loads(record.read_text())["status"], "failed")
            execute.assert_not_called()

            for slot, request, old, supported in (
                ("legacy-gateway-migrate", {"remove": False}, {"removeOnly": False}, {"removeOnly": True}),
                ("prerequisite", {"kind": "group"}, {"kind": "group"}, {"kind": "linger"}),
            ):
                for plan in (old, supported):
                    self.server.plans[slot] = ("prior", plan)
                    self.assertEqual(post(slot + "/plan", **request)[0], 410)
                    self.assertEqual(slot in self.server.plans, plan == supported)
            terminal.assert_not_called()

    @patch("hcm.server.subprocess.Popen")
    def test_old_profile_plans_are_revoked_and_independent_data_preserved(self, launch):
        profile = self.home / ".hermes"
        profile.mkdir()
        config = profile / "config.yaml"
        config.write_text("independent")
        self.assertEqual(self.request("/api/inventory")[0], 403)
        self.server.plans["ssh"] = ("keep", {})
        for kind in ("access", "folders", "credentials", "delete", "modify", "dispatch"):
            for operation in ("apply", "plan"):
                self.server.plans[kind] = ("old", {})
                status, _ = self.request(f"/api/agents/{kind}/{operation}", "POST", {"code": "old"}, **self.auth())
                self.assertEqual(status, 410)
                self.assertNotIn(kind, self.server.plans)
                self.assertEqual(self.server.plans["ssh"], ("keep", {}))
                self.assertIsNone(self.server.vendor_job)
        launch.assert_not_called()
        self.assertEqual(config.read_text(), "independent")
        self.assertFalse((self.home / "hermes-work").exists())

    def test_report_exports_only_sanitized_operation_status(self):
        state = self.server.workspace.state
        record = state / ("privilege-" + "c" * 64 + ".json")
        record.write_text(json.dumps({"status": "failed", "message": "synthetic-private-value",
                                      "plan": {"kind": "managed", "operation": "restore", "environment": "synthetic-private-role"},
                                      "completed": [["synthetic-private-argument"]], "remaining": [["other"]]}))
        record.chmod(0o600)
        self.assertEqual(self.request("/api/report")[0], 403)
        status, payload = self.request("/api/report", **self.auth())
        self.assertEqual(status, 200)
        row, = payload["operations"]
        self.assertRegex(row.pop("updatedAt"), r"^\d{4}-\d{2}-\d{2}T")
        self.assertEqual(row, {"category": "privilege", "id": "cccccccccccc", "operation": "Restore managed data",
                              "status": "failed", "completed": 1, "remaining": 1})
        self.assertNotIn("synthetic-private", json.dumps(payload))

    def test_retired_setup_endpoints_refuse_old_plans(self):
        state = self.server.workspace.state
        launcher = self.home / ".local/bin/hermes-agent-setup"
        launcher.parent.mkdir(parents=True)
        launcher.write_bytes(b"# owner modified helper\n")
        profiles = self.home / ".hermes/profiles"
        profiles.mkdir(parents=True)
        before = profiles.stat().st_mtime_ns
        for kind in ("create", "tooling"):
            self.server.plans[kind] = ("old-approval", {"name": "retired-fixture"})
            path = f"/api/agents/{kind}"
            self.assertEqual(self.request(path + "/apply", "POST", {"code": "old-approval"}, **self.auth())[0], 410)
            self.assertNotIn(kind, self.server.plans)
            self.assertEqual(self.request(path + "/plan", "POST", {}, **self.auth())[0], 410)
        self.assertEqual(list(state.glob("agent-operation-*")), [])
        self.assertEqual(profiles.stat().st_mtime_ns, before)
        self.assertEqual(launcher.read_bytes(), b"# owner modified helper\n")
        self.assertEqual(self.request("/api/prerequisite/plan", "POST", {"kind": "group"}, **self.auth())[0], 410)

    def test_retired_host_installers_and_services_leave_home_untouched(self):
        for action in ("hermes", "hermes-upgrade"):
            for operation in ("plan", "apply"):
                path = f"/api/{action}/{operation}"
                body = {"code": "a" * 64} if operation == "apply" else {}
                self.assertEqual(self.request(path, "POST", body, **self.auth())[0], 410)
        for kind in ("engine", "desktop"):
            self.assertEqual(self.request("/api/service/plan", "POST", {"kind": kind}, **self.auth())[0], 409)
        self.assertEqual(self.request("/api/service/apply", "POST", {"code": "a" * 64}, **self.auth())[0], 409)
        self.assertFalse((self.home / ".hermes").exists())
        self.assertFalse((self.home / ".local/bin/hermes").exists())

    def test_retired_gateway_actions_leave_independent_gateway_alone(self):
        unit = self.home / ".config/systemd/user/hermes-gateway.service"
        unit.parent.mkdir(parents=True)
        unit.write_text("existing independent gateway")
        self.server.plans["unrelated"] = ("prior", {})
        service = self.enterContext(patch("hcm.server.services.preview"))
        maintenance = self.enterContext(patch("hcm.server.maintenance.preview"))
        for path, payload, result in [
            ("legacy-gateway-migrate", {"remove": False}, 410),
            ("service", {"kind": "gateway-install"}, 409),
            ("service", {"kind": "gateway-start"}, 409),
            ("service", {"kind": "gateway-restart"}, 409),
            ("service", {"kind": "gateway-repair"}, 409),
            ("maintenance", {"action": "gateway-repair"}, 409),
        ]:
            with self.subTest(path=path, payload=payload):
                status, _ = self.request("/api/" + path + "/plan", "POST", payload, **self.auth())
                self.assertEqual(status, result)
                self.assertEqual(self.server.plans, {"unrelated": ("prior", {})})
                self.assertEqual(unit.read_text(), "existing independent gateway")
                self.assertFalse((self.home / ".hermes").exists())
        service.assert_not_called()
        maintenance.assert_not_called()
