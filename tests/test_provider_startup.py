"""Exercise real unit and link changes in an isolated user directory."""
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from hcm import provider_startup as startup
from hcm.managed_service import server_key


class UserStartup(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.units = self.home / ".config/systemd/user"
        self.units.mkdir(parents=True)
        self.binary = self.home / "llama-server"
        shutil.copyfile("/usr/bin/true", self.binary)
        self.binary.chmod(0o700)
        self.model = self.home / "cold model.gguf"
        self.model.touch()
        self.args = [str(self.binary), "-m", str(self.model)]
        self.digest = hashlib.sha256(self.binary.read_bytes()).hexdigest()
        self.key = server_key(os.getuid(), 8080, self.digest, "llama.cpp")

    def target(self, args=None):
        return startup.user_target(self.home, self.key, "llama.cpp", 8080, self.digest, args or self.args, {})

    def test_exact_reversal_does_not_start_or_remove_the_server(self):
        target = self.target()
        self.assertEqual(target.mode, "single")
        target.install()
        self.assertEqual(target.status(), "off")
        target.toggle(True)
        self.assertEqual(target.status(), "on")
        self.assertTrue(target.link.samefile(target.unit))
        self.assertIn('"-m" "' + str(self.model) + '"', target.unit.read_text())
        with self.assertRaises(ValueError):
            target.toggle(True)
        self.binary.unlink()
        target.toggle(False)
        self.assertFalse(target.link.is_symlink())
        self.assertTrue(target.unit.is_file())
        self.assertTrue(self.model.is_file())

    def test_changed_binary_or_unit_and_foreign_link_refuse(self):
        target = self.target()
        target.install()
        self.binary.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            target.toggle(True)
        self.assertFalse(os.path.lexists(target.link))
        shutil.copyfile("/usr/bin/true", self.binary)
        target.link.parent.mkdir(exist_ok=True)
        target.link.symlink_to(self.model)
        with self.assertRaises(ValueError):
            target.toggle(False)
        self.assertTrue(target.link.samefile(self.model))
        target.link.unlink()
        target.unit.write_text("[Service]\nExecStart=/bin/false\n")
        with self.assertRaises(ValueError):
            target.toggle(True)
        self.assertFalse(os.path.lexists(target.link))

    def test_rejects_credentials_expansion_and_remote_or_unknown_options(self):
        for extra in (["--api-key", "fixture-123456789"], ["--host", "0.0.0.0"], ["--agent"],
                      ["--alias", "hello\nExecStart=/bin/false"]):
            with self.subTest(extra=extra), self.assertRaises((ValueError, RuntimeError)):
                self.target(self.args + extra)
        self.assertFalse(list(self.units.iterdir()))
        self.assertEqual(self.target([str(self.binary), "--offline", "--models-dir", str(self.home)]).mode, "router")


    def test_manager_overrides_stale_observations_and_replay(self):
        target = self.target()
        target.install()
        overrides = {}

        def report(argv):
            if argv[-1] == "show-environment":
                return "HOME=/home/owner"
            enabled = target.link.is_symlink()
            fields = dict(LoadState="loaded", FragmentPath=str(target.unit), DropInPaths="",
                          NeedDaemonReload="no", Transient="no", Names=target.unit.name,
                          UnitFileState="enabled" if enabled else "disabled", ControlPID="0",
                          MainPID="0", ActiveState="inactive", RequiredBy="", TriggeredBy="",
                          WantedBy="default.target" if enabled else "")
            fields.update(overrides)
            return "\n".join(f"{key}={value}" for key, value in fields.items())

        with patch.object(startup, "query", side_effect=report), patch.object(startup.models, "call") as invoke:
            before = target.observed()
            for key, value in (("DropInPaths", "/foreign"), ("TriggeredBy", "other.timer"),
                               ("Names", "alias.service"), ("NeedDaemonReload", "yes")):
                overrides[key] = value
                with self.assertRaises(ValueError):
                    target.apply(True, before)
                overrides.clear()
            invoke.assert_not_called()
            enabled = target.apply(True, before)
            with self.assertRaises(ValueError):
                target.apply(True, before)
            target.link.unlink()
            target.link.symlink_to(target.unit)
            with self.assertRaises(ValueError):
                target.apply(False, enabled)
            self.assertTrue(target.link.exists())
            target.apply(False, target.observed())
            self.assertEqual(invoke.call_count, 2)
            invoke.assert_called_with(["/usr/bin/systemctl", "--user", "daemon-reload"])

    def test_real_listener_identity_and_replaced_binary(self):
        import subprocess
        from hcm.managed_service import server_candidates
        # The copied Python fixture listens on loopback, but is not an eligible server command.
        shutil.copyfile("/usr/bin/python3", self.binary)
        code = ("import socket, time; s=socket.create_server(('127.0.0.1',0));"
                "print(s.getsockname()[1],flush=True);time.sleep(30)")
        with subprocess.Popen([self.binary, "-c", code], stdout=subprocess.PIPE, text=True) as process:
            try:
                port = int(process.stdout.readline())
                key, row = next((k, v) for k, v in server_candidates(os.getuid()).items()
                                if v["port"] == port and v["pid"] == process.pid)
                with self.assertRaises(ValueError):
                    startup.live_user_target(self.home, key, row)
                self.binary.rename(self.home / "previous")
                shutil.copyfile("/usr/bin/true", self.binary)
                self.binary.chmod(0o700)
                with self.assertRaises((ValueError, OSError)):
                    startup.live_user_target(self.home, key, row)
                self.assertFalse(list(self.units.iterdir()))
            finally:
                process.terminate()

    @unittest.skipIf(os.getuid() == 0, "Startup requires an ordinary user")
    def test_maintenance_rechecks_review_and_can_disable_after_server_loss(self):
        from hcm import maintenance, managed_guard
        import json
        state = self.home / "state"
        state.mkdir(mode=0o700)
        journal = state / "review.json"
        target = self.target()
        request = dict(action="provider-startup", server=self.key, enable=True)
        row = dict(port=8080, source="llama.cpp", pid=10)
        def report(argv):
            if "is-active" in argv:
                return "active"
            if "--value" in argv:
                return "not-found"
            if "show-environment" in argv:
                return ""
            enabled = target.link.is_symlink()
            return (f"LoadState=loaded\nFragmentPath={target.unit}\nDropInPaths=\nNeedDaemonReload=no\nTransient=no\n"
                    f"Names={target.unit.name}\nUnitFileState={'enabled' if enabled else 'disabled'}\nControlPID=0\n"
                    f"RequiredBy=\nTriggeredBy=\nWantedBy={'default.target' if enabled else ''}\nMainPID=0\nActiveState=inactive")
        with (patch.object(startup, "query", side_effect=report), patch.object(startup.models, "call"),
              patch.object(startup, "server_candidates", return_value={self.key: row}) as scan,
              patch.object(startup, "live_user_target", return_value=target)):
            plan = maintenance.preview(self.home, state, request)
            self.assertIn("occupies memory", plan["effect"])
            row["pid"] += 1
            maintenance.run(self.home, state, plan, journal)
            self.assertEqual(json.loads(journal.read_bytes())["status"], "failed")
            self.assertFalse(target.unit.exists())
            plan = maintenance.preview(self.home, state, request)
            maintenance.run(self.home, state, plan, journal)
            self.assertEqual(managed_guard.private_record(journal)["status"], "verified")
            self.assertEqual(target.status(), "on")
            maintenance.run(self.home, state, plan, journal)
            self.assertEqual(managed_guard.private_record(journal)["status"], "failed")
            off = maintenance.preview(self.home, state, dict(request, enable=False))
            with patch.object(startup.models, "call", side_effect=TimeoutError()):
                maintenance.run(self.home, state, off, journal)
            self.assertEqual(managed_guard.private_record(journal)["status"], "failed")
            self.assertEqual(target.status(), "off")
            retry = maintenance.preview(self.home, state, request)
            maintenance.run(self.home, state, retry, journal)
            self.assertEqual(managed_guard.private_record(journal)["status"], "verified")
            scan.side_effect = AssertionError("Off attempted to contact a missing provider")
            self.binary.unlink()
            plan = maintenance.preview(self.home, state, dict(request, enable=False))
            maintenance.run(self.home, state, plan, journal)
            self.assertEqual(managed_guard.private_record(journal)["status"], "verified")
            self.assertEqual(target.status(), "off")
