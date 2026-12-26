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

    def test_activity_uses_only_verified_fields_and_orders_records(self):
        import json
        from hcm.discovery import diagnostic_report
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            secret = "<b>private-canary</b>"
            states = ["verified", "cancelled", "failed", "refused", "pending", secret]
            for index, status in enumerate(states):
                path = root / ("privilege-" + str(index)*64 + ".json")
                path.write_text(json.dumps({"status": status, "message": secret, "failure": "helper-port",
                                            "plan": {"kind": "managed", "operation": "dispatch",
                                                     "environment": "local", "profiles": [secret]}}))
                path.chmod(0o600)
                os.utime(path, (100 + index, 100 + index))
            evidence = {"checkedAt": 50, "publication": {"status": "stale"}, "windowsHelper": {"problem": "upload"},
                        "environments": [{"environment": "cloud", "dispatch": [], "launchReason": secret,
                                          "privateServers": {"needApproval": 1, "closed": {"unknown": 1}}}],
                        "networkFindings": ["unsupported", "firewall", "own", "exposure", secret],
                        "localServers": [{"role": "local", "listening": False, "port": 12431, "pending": True}]}
            result = diagnostic_report(root, "Native Ubuntu", evidence)
            self.assertEqual([r["status"] for r in result["operations"]], ["unknown", *states[-2::-1]])
            self.assertTrue(all(r["operation"] == "Kanban dispatch" for r in result["operations"]))
            self.assertEqual({r["target"] for r in result["findings"]}, {"files", "local", "cloud", "dispatch"})
            for forbidden in ("private-canary", "12431", "127.0.0.1", "ss -", "/home/"):
                self.assertNotIn(forbidden, json.dumps(result))
            self.assertIn("stalled", json.dumps(result))
            self.assertEqual(diagnostic_report(root, "Native Ubuntu", {"incident": secret})["findings"][0]["target"],
                             "recovery")
