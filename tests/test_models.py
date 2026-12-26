"""Replay and interruption at the retired model boundaries."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from hcm import maintenance, managed_guard, managed_service, models, privilege


class Retirement(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.state = self.home / "state"
        self.state.mkdir()
        self.route = self.state / "model-route.json"
        self.enterContext(patch.multiple(managed_service, STATE=self.state, MODEL_ROUTE=self.route))

    def test_replay(self):
        for vendor in ("llmster", "windows-llmster"):
            for operation in ("model-bind", "model-reconnect"):
                with self.assertRaisesRegex(ValueError, "supported Local"):
                    privilege.current_plan(self.state, dict(kind="managed", operation=operation, modelVendor=vendor))
            with self.assertRaises(PermissionError):
                managed_service.select_model("old", "local", vendor)
        for action in ("watchdog", "start", "restart", "repair"):
            result = subprocess.run([sys.executable, "-m", "hcm.models", str(self.state), action],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("retired", result.stderr)
        self.assertFalse(list(self.state.iterdir()))

    def test_private_evidence_survives_interruption(self):
        for source in ("llmster", "windows-llmster", "lmstudio"):
            history = self.state / "retired-model.json"
            old = dict(role="local", enabled=True, source=source, evidence={"model": "one"})
            if source == "lmstudio":
                old["evidence"]["localOnly"] = True
            write = managed_guard.durable_record
            write(self.route, old)

            def interrupt(path, record):
                if path == history:
                    raise OSError("interrupted")
                write(path, record)

            with patch.object(managed_guard, "durable_record", interrupt), self.assertRaises(OSError):
                managed_service.retire_binding(old)
            frozen = managed_guard.private_record(self.route)
            self.assertFalse(frozen["enabled"])
            disabled = managed_service.retire_binding(frozen)
            self.assertEqual(disabled, {"role": "local", "enabled": False})
            self.assertEqual(managed_guard.private_record(history), old)
            self.assertEqual(managed_service.retire_binding(old), disabled)
            history.unlink()
        for source in ("lmstudio", "windows-lmstudio"):
            current = dict(role="local", enabled=True, source=source, evidence={"model": "one"})
            self.assertIs(managed_service.retire_binding(current), current)

    def test_user_units(self):
        active = {models.TIMER, models.SERVICE}
        hooks = []
        links = {}
        for name, contents in models.unit_files(self.state).items():
            path = models.unit_path(self.home, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(contents)
            if name in active:
                target = "timers" if name == models.TIMER else "default"
                links[name] = path.parent / (target + ".target.wants") / name
                links[name].parent.mkdir()
                links[name].symlink_to(path)

        fields = dict(LoadState="loaded", MainPID="0", ControlPID="0", DropInPaths="", NeedDaemonReload="no")

        def show(command):
            name = command[-1]
            values = dict(fields, FragmentPath=models.unit_path(self.home, name),
                          ActiveState="active" if name in active else "inactive",
                          UnitFileState=("static" if name not in links else
                                         "enabled" if links[name].is_symlink() else "disabled"))
            return "\n".join(f"{k}={v}" for k, v in values.items())

        def stop(command):
            if command[-1] != "daemon-reload":
                self.assertEqual(command[-2], "stop")
                hooks.append(command[-1])
                active.remove(command[-1])

        self.enterContext(patch.object(maintenance, "query", show))
        self.enterContext(patch.object(models, "call", stop))
        from installed_user_units import private_folder

        folder = models.unit_path(self.home, models.TIMER).parent
        folder.chmod(0o775)
        folder.mkdir(mode=0o700, exist_ok=True)
        with self.assertRaisesRegex(ValueError, "Cannot verify"):
            maintenance.preview(self.home, self.state, dict(action="retire-model-units"))
        private_folder(folder)
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        plan = maintenance.preview(self.home, self.state, dict(action="retire-model-units"))
        for key, value in (("DropInPaths", "/tmp/unit"), ("MainPID", "456"), ("NeedDaemonReload", "yes")):
            with patch.dict(fields, {key: value}), self.assertRaises(ValueError):
                maintenance.retire_units(self.home, self.state, plan, [])
        service = models.unit_path(self.home, models.SERVICE)
        original = service.read_text()
        service.write_text(original + "ExecStop=/bin/false\n")
        with self.assertRaises(ValueError):
            maintenance.retire_units(self.home, self.state, plan, [])
        service.write_text(original)
        marker = self.state / "model-daemon.json"
        marker.write_text(json.dumps(dict(pid=9999)))
        with patch("hcm.managed_inference.process_start", return_value="42"), self.assertRaises(ValueError):
            maintenance.retire_units(self.home, self.state, plan, [])
        self.assertFalse(hooks)
        marker.unlink()
        maintenance.retire_units(self.home, self.state, plan, [])
        self.assertEqual(hooks, [models.TIMER, models.SERVICE])
        self.assertFalse(any(link.is_symlink() for link in links.values()))
        self.assertEqual(service.read_text(), original)
