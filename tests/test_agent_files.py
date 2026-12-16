import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from hcm.dispatch import edit_list, recover_interrupted
from hcm.discovery import safe_load
from hcm.privacy import remove_keys


class AgentFilesTest(unittest.TestCase):
    def test_copied_key_removal_preserves_crlf_and_unrelated_text(self):
        original = '# header\r\nexport LM_API_KEY="temporary"\r\nOTHER=value  # comment\r\n'
        self.assertEqual(remove_keys(original, {"LM_API_KEY"}), '# header\r\nOTHER=value  # comment\r\n')
        with self.assertRaisesRegex(ValueError, "multiline"):
            remove_keys('LM_API_KEY="line 1\nline 2"\n', {"LM_API_KEY"})

    @unittest.skipUnless(safe_load, "Preserving YAML editor unavailable")
    def test_dispatch_edit_preserves_header_comments_and_other_kanban_settings(self):
        original = ("# header\r\nkanban:  # profile policies\r\n"
                    "  dispatch_profiles: [default]  # owners\r\n  enabled: true\r\nterminal: {}\r\n")
        edited = edit_list(original, safe_load(original), ["briefing"])
        self.assertEqual(edited, original.replace("[default]", '["briefing"]'))

    def test_dispatch_list_can_be_changed_twice_in_an_app_generated_config(self):
        config = {"model": {"default": "fixture"}, "terminal": {"backend": "docker"}}
        raw = json.dumps(config) + "\n"
        added = edit_list(raw, config, ["default"])
        updated = edit_list(added, json.loads(added), [])
        self.assertEqual(json.loads(updated), {**config, "kanban": {"dispatch_profiles": []}})
        self.assertTrue(updated.endswith("\n"))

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
            after = edit_list(before, json.loads(before), [])
            old = hashlib.sha256(before.encode()).hexdigest()
            new = hashlib.sha256(after.encode()).hexdigest()
            config.write_text(after)
            operation.write_text(json.dumps({"status": "pending", "plan": {
                "files": {str(config): old}, "names": [], "units": []}}))
            manifest = {str(config): [old, new, 0o600]}
            (backup / "rollback.json").write_text(json.dumps(manifest))
            (backup / (hashlib.sha256(bytes(config)).hexdigest() + ".yaml")).write_text(before)
            recover_interrupted(home, state)
            self.assertEqual(config.read_text(), before)
            self.assertEqual(json.loads(operation.read_text())["status"], "restored")
