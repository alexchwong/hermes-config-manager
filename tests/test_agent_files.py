import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import call, patch

from hcm.dispatch import edit_list, recover_interrupted
from hcm.discovery import safe_load
from hcm.privacy import remove_keys
from hcm.profile_management import pause_default_gateway, safe_tree
from hcm.services import GATEWAY_UNIT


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

    def test_profile_removal_failure_restarts_the_previously_active_gateway(self):
        with patch("hcm.profile_management.dispatch.service_action") as action, \
             patch("hcm.profile_management.query", return_value="active"):
            with self.assertRaisesRegex(ValueError, "synthetic removal failed"):
                with pause_default_gateway({"defaultGateway": True}):
                    raise ValueError("synthetic removal failed")
        self.assertEqual(action.call_args_list, [call("stop", GATEWAY_UNIT), call("start", GATEWAY_UNIT)])
