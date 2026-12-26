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

    @unittest.skipIf(os.getuid() == 0, "Startup requires an ordinary user")
    def test_existing_service_only_changes_one_link_and_checks_owner_and_invocation(self):
        state = self.home / "state"
        state.mkdir(mode=0o700)
        generated = self.target()
        unit = self.units / "my-provider.service"
        content = generated.content.replace(b"HCM provider", b"My server")
        unit.write_bytes(content)
        link = self.units / "default.target.wants" / unit.name
        row = dict(port=8080, source="llama.cpp", pid=42)

        def report(argv):
            if "is-active" in argv:
                return "active"
            if "show-environment" in argv:
                return ""
            self.assertEqual(argv[-1], unit.name)
            on = link.is_symlink()
            return (f"LoadState=loaded\nFragmentPath={unit}\nDropInPaths=\nNeedDaemonReload=no\nTransient=no\n"
                    f"Names={unit.name}\nUnitFileState={'enabled' if on else 'disabled'}\nControlPID=0\n"
                    f"RequiredBy=\nTriggeredBy=\nWantedBy={'default.target' if on else ''}\nMainPID=42\nActiveState=active")

        def live(home, key, candidate):
            return startup.existing_user_target(generated, unit.name, self.args, candidate["pid"])

        with (patch.object(startup, "query", side_effect=report), patch.object(startup.models, "call"),
              patch.object(startup, "server_candidates", return_value={self.key: row}) as scan,
              patch.object(startup, "live_user_target", side_effect=live)):
            for name, args, pid in (("../other.service", self.args, 42), (unit.name, self.args, 43),
                                    (unit.name, self.args + ["--offline"], 42)):
                with self.assertRaises(ValueError):
                    startup.existing_user_target(generated, name, args, pid)
            for directive in (b"ExecStartPre=/bin/true", b"Environment=LD_PRELOAD=x", b"Also=other.service"):
                unit.write_bytes(content + directive + b"\n")
                with self.assertRaises(ValueError):
                    live(self.home, self.key, row)
            unit.write_bytes(content)
            before = unit.stat()
            on = startup.inspect_user(self.home, state, self.key, True)[0]
            startup.change_user(self.home, state, on)
            self.assertTrue(link.samefile(unit))
            scan.side_effect = AssertionError("Offline withdrawal contacted the provider")
            off = startup.inspect_user(self.home, state, self.key, False)[0]
            startup.change_user(self.home, state, off)
            self.assertFalse(os.path.lexists(link))
            self.assertFalse(generated.unit.exists())
            self.assertEqual(unit.stat().st_ctime_ns, before.st_ctime_ns)
            self.assertEqual(unit.read_bytes(), content)


class SystemStartup(unittest.TestCase):
    def setUp(self):
        from hcm import managed_service as service
        self.service = service
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(service, "STATE", self.root))
        self.enterContext(patch.object(service, "UNIT_PATH", self.root / service.SERVICE))
        self.override = {}
        self.reloads = 0
        self.enterContext(patch.object(service, "provider_systemctl", side_effect=self.manager))
        # Model the disposable test account as the owner of this isolated unit root.
        from types import SimpleNamespace
        original = Path.lstat
        def lstat(path):
            info = original(path)
            if not path.is_relative_to(self.root):
                return info
            return SimpleNamespace(st_uid=0, st_mode=info.st_mode, st_nlink=info.st_nlink,
                                   st_dev=info.st_dev, st_ino=info.st_ino, st_ctime_ns=info.st_ctime_ns)
        self.enterContext(patch.object(Path, "lstat", lstat))

    def manager(self, action, *args):
        if action == "daemon-reload":
            self.reloads += 1
            return ""
        if action == "show-environment":
            return ""
        if action == "get-default":
            return "multi-user.target"
        self.assertEqual(action, "show")
        name = args[-1]
        self.assertIn(name, self.service.SYSTEM_PROVIDERS)
        enabled = any(self.root.glob("*.wants/" + name))
        fields = dict(LoadState="loaded", FragmentPath=str(self.root / name), Names=name, DropInPaths="",
                      NeedDaemonReload="no", Transient="no", ControlPID="0", RequiredBy="", TriggeredBy="",
                      UnitFileState="enabled" if enabled else "disabled", MainPID="42", ActiveState="active",
                      WantedBy="multi-user.target" if enabled else "", User="ollama", Group="ollama")
        return "\n".join(f"{k}={v}" for k, v in {**fields, **self.override}.items())

    def test_only_exact_link_delta_no_other_units_reload_or_start(self):
        for name in self.service.SYSTEM_PROVIDERS:
            unit = self.root / name
            unit.write_text("fixture")
            link, before = self.service.system_provider_state(name)
            for key, value in (("Names", "alias.service"), ("Transient", "yes"), ("DropInPaths", "/changed"),
                               ("RequiredBy", "other.service"), ("TriggeredBy", "timer"), ("NeedDaemonReload", "yes")):
                with patch.dict(self.override, {key: value}), self.assertRaises(ValueError):
                    self.service.toggle_system_provider(name, before, True, self.fail)
                self.assertFalse(os.path.lexists(link))
            changes = []
            self.service.toggle_system_provider(name, before, True, changes.append)
            self.assertTrue(link.samefile(unit))
            with self.assertRaises(ValueError):
                self.service.toggle_system_provider(name, before, True, self.fail)
            self.service.toggle_system_provider(name, changes[-1], False, changes.append)
            self.assertFalse(os.path.lexists(link))
            self.assertEqual(unit.read_text(), "fixture")
            link.symlink_to(self.root / "foreign")
            with self.assertRaises(ValueError):
                self.service.system_provider_state(name)
            self.assertTrue(link.is_symlink())
        self.assertEqual(self.reloads, 4)
        with self.assertRaises(ValueError):
            self.service.system_provider_state("../other.service")

    def test_recheck_live_identity_and_withdraw_after_listener_loss(self):
        import time
        name = "ollama.service"
        (self.root / name).write_text("fixture")
        key = "hcm-" + "a"*16
        row = dict(pid=42, start=100, source="ollama")
        launch = dict(mode="serve", program="/usr/bin/ollama", port=11434, digest="f"*64)
        deadline = time.monotonic() + 60
        with (patch.object(self.service, "server_candidates", return_value={key: row}) as scan,
              patch.object(self.service, "verify_system_provider", return_value=launch)):
            review = self.service.system_startup(1000, name)[0]["reference"]
            row["start"] += 1
            with self.assertRaises(ValueError):
                self.service.change_system_startup(1000, name, review, True, deadline)
            review = self.service.system_startup(1000, name)[0]["reference"]
            self.service.change_system_startup(1000, name, review, True, deadline)
            scan.side_effect = AssertionError("Off must not contact the provider")
            self.override.update(MainPID="0", ActiveState="inactive")
            status = self.service.system_startup(1000, name)[0]
            self.assertTrue(status["enabled"])
            self.assertFalse(status["running"])
            self.service.change_system_startup(1000, name, status["reference"], False, deadline)
            self.assertFalse(self.service.system_provider_state(name)[0].is_symlink())
            self.assertFalse(list(self.root.glob("*.pending")))

    def test_system_review_has_no_program_arguments_and_rechecks_before_use(self):
        from hcm import privilege
        name = "llama-server.service"
        row = dict(unit=name, program="/usr/bin/llama-server", enabled=False, reference="b"*64,
                   mode="single", port=8080)
        with patch.object(privilege, "system_startup_status", return_value=row):
            plan = privilege.managed_plan(self.root, "nonce", "system-startup", row["reference"],
                                          assignments={name: True})
            self.assertEqual(plan, privilege.current_plan(self.root, plan))
            self.assertIn("occupies memory", plan["warnings"][-1])
            self.assertIn(name, plan["target"])
            row["reference"] = "c"*64
            with self.assertRaises(ValueError):
                privilege.current_plan(self.root, plan)
        with self.assertRaises(ValueError):
            privilege.managed_plan(self.root, "nonce", "system-startup", row["reference"],
                                   assignments={"other.service": True})


class LoginEventTest(unittest.TestCase):
    def test_disposable_login_uses_real_target_without_restarting_socket_dependencies(self):
        import installed_startup
        with patch.object(installed_startup, "systemctl") as system, patch("subprocess.run") as user:
            installed_startup.login_event(["as-owner"], "user@1002.service", False)
            system.assert_not_called()
            user.assert_called_once_with(["as-owner", "systemctl", "--user", "restart", "default.target"],
                                         check=True, timeout=30)
            installed_startup.login_event(["as-owner"], "user@1002.service", True)
            system.assert_called_once_with("restart", "user@1002.service")
            user.assert_called_once()
