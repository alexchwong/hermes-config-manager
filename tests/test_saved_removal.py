from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, mock_open
import json
import os
import tempfile
import unittest
from contextlib import chdir

from hcm import privilege, services


class RemovalCompatibility(unittest.TestCase):
    def setUp(self):
        # Reproduce the relative backup path in the original signed-off plan.
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(temp))
        self.state = Path("state")
        self.state.mkdir(mode=0o700)
        self.target = Path("/etc/systemd/system") / services.GATEWAY_UNIT
        self.unit = b"fixture"
        self.commands = []
        self.fail_remove = False
        info = SimpleNamespace(st_mode=0o100644, st_uid=0, st_size=len(self.unit))
        lstat, read, exists = Path.lstat, Path.read_bytes, os.path.lexists
        for item in (
            patch.object(Path, "lstat", lambda path: info if path == self.target else lstat(path)),
            patch.object(Path, "read_bytes", lambda path: self.unit if path == self.target else read(path)),
            patch("os.path.lexists", lambda path: self.unit is not None if Path(path) == self.target else exists(path)),
            patch("pwd.getpwuid", return_value=SimpleNamespace(pw_dir="/home/fixture", pw_name="fixture")),
            patch.object(services, "trusted_hermes"), patch.object(services, "inspect_system_gateway", return_value="default"),
            patch.object(privilege, "invoke", side_effect=self.invoke),
        ):
            self.enterContext(item)

    def invoke(self, args, **kwargs):
        values = dict(FragmentPath=str(self.target), DropInPaths="", User="fixture",
                      ActiveState="active", UnitFileState="enabled")
        if args[0] == "/usr/bin/loginctl":
            return SimpleNamespace(returncode=0, stdout="yes")
        if args[1] == "show":
            return SimpleNamespace(returncode=0, stdout=values[args[3]])
        if args == [privilege.SUDO, "-k"]:
            return SimpleNamespace(returncode=0)
        self.commands.append(args[3:])
        if "/usr/bin/rm" in args:
            if self.fail_remove:
                return SimpleNamespace(returncode=1, stdout="", stderr="")
            self.unit = None
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def saved_plan(self):
        fixture = Path(__file__).resolve().parent / "fixtures/gateway-removal-7ee64dc.json"
        saved = json.loads(fixture.read_text())
        return saved["plan"], saved["code"]

    def execute(self, plan, code):
        record = self.state / f"privilege-{code}.json"
        privilege.write_record(record, {"status": "pending", "plan": plan})
        with (patch("builtins.open", mock_open()), patch("builtins.print"), patch("builtins.input"),
              patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
              patch("signal.signal"), patch.object(privilege, "verify_policy"), patch("hcm.models.call") as user):
            result = privilege.run(self.state, code)
            user.assert_not_called()
        return result, json.loads(record.read_text())

    def test_original_removal(self):
        plan, code = self.saved_plan()
        self.assertEqual(privilege.current_plan(self.state, plan), plan)
        self.assertEqual(self.execute(plan, code)[0], 0)
        self.assertEqual(self.commands, plan["actions"])
        self.assertIsNone(self.unit)
        self.assertEqual(Path(plan["backup"]).read_bytes(), b"fixture")

    def test_after_stop_failure(self):
        plan, code = self.saved_plan()
        self.fail_remove = True
        rc, record = self.execute(plan, code)
        self.assertEqual(rc, 1)
        self.assertEqual(self.commands, plan["actions"][:2])
        self.assertIn("prior unit remains", record["message"])
        backup = Path(plan["backup"])
        self.assertEqual(backup.read_bytes(), b"fixture")
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(backup.parent.stat().st_mode & 0o777, 0o700)

    def test_only_explicit_unchanged_removal(self):
        for flag in (False, None, 1, "true"):
            plan, _ = self.saved_plan()
            if flag is None:
                del plan["removeOnly"]
            else:
                plan["removeOnly"] = flag
            with self.assertRaises(ValueError):
                privilege.current_plan(self.state, plan)
            self.assertEqual(self.execute(plan, privilege.code_for(plan))[0], 1)
        plan, code = self.saved_plan()
        self.unit = b"changed"
        self.assertEqual(self.execute(plan, code)[0], 1)
        self.assertFalse(self.commands)
        self.assertFalse(Path(plan["backup"]).exists())
