import os
import unittest
from unittest.mock import patch

from hcm.discovery import safe_load
from hcm.models import edit_profile_model, verify


@unittest.skipIf(os.environ.get("HCM_SKIP_MODEL_TESTS") == "1", "llmster and GGUF testing waived")
class ModelsTest(unittest.TestCase):
    def test_requires_exact_generation_and_checks_observed_context(self):
        entry = {"source": "native", "model": "fixture", "context": 2048}
        with patch("hcm.models.observed_models", return_value=["fixture"]), \
             patch("hcm.models.request", return_value={"choices": [{"message": {"content": "NOT OK"}}]}):
            with self.assertRaisesRegex(ValueError, "exactly OK"):
                verify(entry)
        with patch("hcm.models.observed_models", return_value=["fixture"]), \
             patch("hcm.models.request", return_value={"choices": [{"message": {"content": "OK"}}]}), \
             patch("hcm.models.loaded_context", return_value=1024):
            with self.assertRaisesRegex(ValueError, "1024"):
                verify(entry)

    @unittest.skipUnless(safe_load, "Preserving YAML parser unavailable")
    def test_updates_model_fields_without_dropping_other_settings(self):
        raw = "# profile\r\nmodel:\r\n  provider: old  # handoff\r\n  temperature: 0.6\r\nterminal: {}\r\n"
        result = edit_profile_model(raw, safe_load(raw), {"model": "fixture", "context": 2048})
        self.assertIn('  provider: "lmstudio"  # handoff\r\n', result)
        self.assertIn("  temperature: 0.6\r\nterminal: {}\r\n", result)
        self.assertEqual(safe_load(result)["model"]["context_length"], 2048)
