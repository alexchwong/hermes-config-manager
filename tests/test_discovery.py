import os
from pathlib import Path
import tempfile
import unittest

from hcm.discovery import model_files, pending_operations, profile_assets


class DiscoveryTest(unittest.TestCase):
    def test_inventory_reports_key_names_without_values(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            profile = home / ".hermes/profiles/example"
            profile.mkdir(parents=True)
            (profile / ".env").write_text('export API_KEY="sensitive-fixture-value"\n# DISABLED=secret\n')
            inventory = profile_assets(home, None)
            result = repr(inventory)
            self.assertIn("API_KEY", result)
            self.assertNotIn("sensitive-fixture-value", result)
            self.assertNotIn("DISABLED", result)

    @unittest.skipIf(os.environ.get("HCM_SKIP_MODEL_TESTS") == "1", "llmster and GGUF testing waived")
    def test_model_inventory_never_follows_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            models = home / "models"
            models.mkdir()
            (models / "qwen.gguf").write_bytes(b"fixture")
            (models / "alias.gguf").symlink_to(models / "qwen.gguf")
            self.assertIn("1 model files, 7 bytes", model_files(models))


    def test_pending_operations_report_no_private_plan_content(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            record = state / ("vendor-" + "a" * 64 + ".json")
            record.write_text('{"status":"pending","plan":{"private":"fixture"}}')
            record.chmod(0o600)
            result = pending_operations(state)
            self.assertEqual(len(result), 1)
            self.assertIn("Hermes installation aaaaaaaaaaaa", result[0])
            self.assertNotIn("fixture", result[0])
