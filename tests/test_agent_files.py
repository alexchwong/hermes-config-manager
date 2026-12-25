import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hcm.dispatch import recover_interrupted
from hcm import dispatch, profile_management
from hcm.managed_profiles import remove_keys
from hcm.profile_management import safe_tree
from hcm.services import GATEWAY_UNIT


class AgentFilesTest(unittest.TestCase):
    def test_copied_key_removal_preserves_crlf_and_unrelated_text(self):
        original = '# header\r\nexport LM_API_KEY="temporary"\r\nOTHER=value  # comment\r\n'
        self.assertEqual(remove_keys(original, {"LM_API_KEY"}), '# header\r\nOTHER=value  # comment\r\n')
        with self.assertRaisesRegex(ValueError, "multiline"):
            remove_keys('LM_API_KEY="line 1\nline 2"\n', {"LM_API_KEY"})

    def test_interrupted_dispatch_restores_an_exact_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            state = home / "state"
            config = home / ".hermes/config.yaml"
            operation = state / ("agent-operation-" + "e" * 64 + ".json")
            backup = state / (operation.stem + "-backup")
            config.parent.mkdir()
            backup.mkdir(parents=True)
            before = '{"terminal": {"backend": "local"}}\n'
            after = before + "changed"
            old = hashlib.sha256(before.encode()).hexdigest()
            new = hashlib.sha256(after.encode()).hexdigest()
            config.write_text(after)
            operation.write_text(json.dumps({"status": "pending", "plan": {
                "files": {str(config): old}, "names": [], "units": []}}))
            manifest = {str(config): [old, new, 0o600]}
            (backup / "rollback.json").write_text(json.dumps(manifest))
            (backup / (hashlib.sha256(bytes(config)).hexdigest() + ".yaml")).write_text(before)
            pending = json.loads(operation.read_text())
            pending["plan"]["units"] = [GATEWAY_UNIT]
            operation.write_text(json.dumps(pending))
            with patch("subprocess.run") as service:
                for content in (before, after):
                    config.write_text(content)
                    recover_interrupted(home, state)
                    self.assertEqual(config.read_text(), content)
                    self.assertEqual(json.loads(operation.read_text()), pending)
                    self.assertTrue((backup / "rollback.json").exists())
                service.assert_not_called()
            pending["plan"]["units"] = []
            operation.write_text(json.dumps(pending))
            recover_interrupted(home, state)
            self.assertEqual(config.read_text(), before)
            self.assertEqual(json.loads(operation.read_text())["status"], "restored")

    def test_recursive_profile_target_refuses_symbolic_links(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            profile = home / "selected"
            profile.mkdir()
            unrelated = home / "elsewhere"
            unrelated.mkdir()
            link = profile / "link"
            link.symlink_to(unrelated, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "symlink"):
                safe_tree(home, profile)

    @unittest.skipIf(os.environ.get("HCM_SKIP_MODEL_TESTS") == "1", "llmster and GGUF testing waived")
    def test_recursive_profile_target_refuses_gguf_files(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            profile = home / "selected"
            profile.mkdir()
            (profile / "fixture.gguf").write_text("fixture")
            with self.assertRaisesRegex(ValueError, "model data"):
                safe_tree(home, profile)

    def test_retired_edits_leave_units_and_profiles_alone(self):
        with tempfile.TemporaryDirectory() as directory, patch("subprocess.run") as command:
            home = Path(directory)
            unit = home / GATEWAY_UNIT
            unit.write_text("owner")
            profile = home / "profile"
            profile.mkdir()
            record = home / "result.json"
            with self.assertRaisesRegex(ValueError, "retired"):
                dispatch.preview(home, [])
            with self.assertRaisesRegex(ValueError, "retired"):
                profile_management.preview(home, home, "delete", {})
            for module, plan in [(dispatch, {"units": [GATEWAY_UNIT], "names": []}),
                                 (profile_management, {"action": "delete", "defaultGateway": True,
                                                       "profile": str(profile)})]:
                module.run(home, home, plan, record)
                self.assertEqual(json.loads(record.read_text())["status"], "failed")
                self.assertEqual(list(profile.iterdir()), [])
                self.assertEqual(unit.read_text(), "owner")
            with profile_management.paused_profile(home, profile, {"action": "sandbox-prepare"}, []):
                pass
            self.assertTrue((profile / "gateway.parked").is_file())
            command.assert_not_called()
