import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from hcm.discovery import safe_load
from hcm import models
from hcm.models import edit_profile_model, verify


@unittest.skipIf(os.environ.get("HCM_SKIP_MODEL_TESTS") == "1", "llmster and GGUF testing waived")
class ModelsTest(unittest.TestCase):
    def test_accepts_any_reply_and_checks_observed_context(self):
        entry = {"source": "native", "model": "fixture", "context": 2048}
        with patch("hcm.models.observed_models", return_value=["fixture"]), \
             patch("hcm.models.loaded_context", return_value=2048), patch("hcm.models.request") as request:
            for reply in ("OK", "Okay, here you go!"):
                request.return_value = {"choices": [{"message": {"content": reply}}]}
                self.assertIn("replied", verify(entry))
            for reply in ("", " \n", None):
                request.return_value = {"choices": [{"message": {"content": reply}}]}
                with self.assertRaisesRegex(ValueError, "empty reply"):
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


class ModelTuningTest(unittest.TestCase):
    def test_windows_installer_handoff_requires_rescan(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, WSL_DISTRO_NAME="Ubuntu"):
            home = Path(tmp)
            plan = models.installer_plan(home, home, "WSL2", "install", "windows-llmster")
            record = home / "operation.json"
            models.apply(home, home, "WSL2", plan, record)
            self.assertEqual(json.loads(record.read_text())["status"], "waiting")

    def test_windows_model_never_uses_ubuntu_loopback_probe(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            models.write_record(state / "model-source.json", {"source": "windows-llmster", "model": "fixture"})
            with patch.object(models, "observed_models", side_effect=AssertionError("unpaired API request")):
                self.assertIn("paired Windows helper", models.status(state)["message"])
                with self.assertRaisesRegex(ValueError, "through Local Hermes"):
                    models.preview(state, state, "WSL2 Ubuntu", {"action": "verify"})

    def test_generation_validation_and_load_command(self):
        params = {"temperature": 0, "top_k": 40, "seed": 0}
        self.assertEqual(models.generation_settings(params), params)
        self.assertEqual(models.generation_settings({"temperature": 1}), {"temperature": 1})
        self.assertEqual(models.generation_settings({}), {})
        for invalid in ({"temperature": True}, {"temperature": float("nan")}, {"top_k": 2.5},
                        {"temperature": 1.01}, {"temperature": -.01}, {"max_tokens": 512},
                        {"seed": -1}, {"model": "other"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                models.generation_settings(invalid)
        entry = dict(model="fixture@q4", context=2048, gpu=.75, parallel=4, generation=params)
        self.assertEqual(models.load_command("lms", entry), ["lms", "load", "fixture@q4", "--identifier",
                         "fixture@q4", "--context-length", "2048", "--gpu", "0.75", "--parallel", "4", "--yes"])

    def test_legacy_cloud_selection_loads_as_unconfigured_and_preserves_presets(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            a = dict(source="native", model="first", context=8192, gpu="max", generation={"temperature": 0})
            b = dict(source="native", model="second", context=4096, gpu=.5, parallel=2)
            record = models.next_source(a, b)
            models.write_record(home / "model-source.json", models.next_source(record, {"source": "cloud"}))
            self.assertEqual(models.current(home), {"source": "unconfigured"})
            with patch("hcm.models.observed_models") as probe:
                self.assertEqual(models.status(home), {
                    "settings": {"source": "unconfigured"},
                    "presets": {"first": a, "second": b},
                    "message": "Not configured.",
                })
                probe.assert_not_called()
            reset = {k: v for k, v in a.items() if k != "generation"}
            self.assertEqual(models.next_source(models.source_record(home), reset)["presets"], {"first": reset, "second": b})

    def test_cloud_can_no_longer_be_selected_as_a_model_source(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            for platform in ("Ubuntu", "Ubuntu on WSL2"):
                with self.subTest(platform=platform), self.assertRaisesRegex(ValueError, "source is unavailable"):
                    models.preview(home, home, platform, {"action": "configure", "source": "cloud"})

    def test_save_preset_preserves_the_active_source_and_service(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            active = dict(source="native", model="fixture", context=4096, gpu="off")
            updated = dict(active, context=8192, generation={"seed": 42})
            other = dict(active, model="other")
            models.write_record(home / "model-source.json", dict(active, presets={"other": other}))
            record = home / "result.json"
            with patch.object(models, "verified_maximum", return_value=8192), patch.object(models, "call") as command:
                plan = models.preview(home, home, "Native Ubuntu", dict(updated, action="save-preset"))
                models.apply(home, home, "Native Ubuntu", plan, record)
                command.assert_not_called()
            self.assertEqual(json.loads(record.read_text())["status"], "verified")
            self.assertEqual(models.current(home), active)
            self.assertEqual(models.source_record(home)["presets"], {"fixture": updated, "other": other})

    def test_reload_requires_fresh_evidence_and_keeps_preset_after_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            active = dict(source="native", model="fixture", context=4096, gpu="off")
            proposed = dict(active, context=8192, gpu=.375)
            loaded = {"process": {"pid": 14, "startTime": "4"}, "executable": "/usr/bin/fixture", "context": 4096}
            reloaded = {**loaded, "process": {"pid": 15, "startTime": "9"}, "context": 8192}
            source = home / "model-source.json"
            result = home / "result.json"
            models.write_record(source, active)
            with (patch.object(models, "verified_maximum", return_value=8192),
                  patch.object(models, "verify_managed_units"), patch.object(models, "query", return_value="active"),
                  patch.object(models, "binding", return_value=[]), patch.object(models, "owned_model", return_value=loaded) as evidence,
                  patch.object(models, "call") as call):
                plan = models.preview(home, home, "Ubuntu", dict(proposed, action="apply-reload"))
                evidence.return_value = {**loaded, "context": 2048}
                models.apply(home, home, "Ubuntu", plan, result)
                self.assertEqual(json.loads(result.read_text())["status"], "failed")
                call.assert_not_called()
                self.assertEqual(models.source_record(home), active)

                evidence.side_effect = [loaded, loaded, ValueError("failed load")]
                models.apply(home, home, "Ubuntu", plan, result)
                self.assertIn("Saved context 8,192 tokens. Last verified loaded context 4,096 tokens.", result.read_text())
                self.assertEqual(models.current(home), active)
                self.assertEqual(models.source_record(home)["presets"]["fixture"], proposed)

                evidence.side_effect = [loaded, loaded, loaded, reloaded]
                plan = models.preview(home, home, "Ubuntu", dict(proposed, action="apply-reload"))
                call.reset_mock()
                models.apply(home, home, "Ubuntu", plan, result)
                self.assertEqual(json.loads(result.read_text())["status"], "verified")
                self.assertEqual(models.current(home), proposed)
                self.assertEqual([item.args[0][2:] for item in call.call_args_list], [
                    ["stop", models.TIMER, models.WATCHDOG], ["stop", models.SERVICE],
                    ["start", models.SERVICE], ["start", models.TIMER],
                ])

    def test_service_start_requires_listener_evidence_after_systemd_returns(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            result = home / "result.json"
            plan = {"action": "start", "entry": {"source": "native", "model": "fixture"},
                    "argv": [[*models.USER_SYSTEMCTL, "start", models.SERVICE, models.TIMER]]}
            with (patch.object(models, "preview", return_value=plan), patch.object(models, "call"),
                  patch.object(models, "cli", return_value="/verified/lms"), patch.object(models, "verify_managed_units"),
                  patch.object(models, "managed_listener_health", return_value="unreachable"),
                  patch.object(models.subprocess, "run") as run):
                models.apply(home, home, "Ubuntu", plan, result)
            self.assertEqual(json.loads(result.read_text())["status"], "failed")
            self.assertIn("listener did not stay available", result.read_text())
            run.assert_called_once_with([*models.USER_SYSTEMCTL, "disable", "--now", models.TIMER, models.SERVICE],
                                        timeout=40, capture_output=True)

    def test_stopping_the_managed_daemon_waits_for_the_original_process(self):
        with tempfile.TemporaryDirectory() as directory, subprocess.Popen(["/usr/bin/sleep", "15"]) as process:
            state = Path(directory)
            marker = state / "model-daemon.json"
            owner = {"pid": process.pid, "startTime": "fixture"}
            models.write_record(marker, owner)
            try:
                with (patch.object(models, "daemon_identity", side_effect=[owner, None]),
                      patch.object(models, "call", side_effect=lambda _: process.terminate()) as stop):
                    models.stop_owned_daemon("/verified/lms", state)
                stop.assert_called_once_with(["/verified/lms", "daemon", "down"])
                self.assertEqual(process.wait(timeout=.1), -15)
                self.assertFalse(marker.exists())
            finally:
                if process.poll() is None:
                    process.terminate()

    def test_reviewed_configure_repairs_only_the_known_previous_unit_format(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            result = home / "result.json"
            current = models.unit_files(home)
            for name, contents in models.unit_files(home, legacy=True).items():
                path = models.unit_path(home, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(contents)
            entry = dict(source="native", model="fixture", context=4096, gpu="off")
            with (patch.object(models, "verified_maximum", return_value=None), patch.object(models, "query", return_value="inactive"),
                  patch.object(models, "call")):
                plan = models.preview(home, home, "Ubuntu", dict(entry, action="configure"))
                models.apply(home, home, "Ubuntu", plan, result)
                self.assertEqual(json.loads(result.read_text())["status"], "verified")
                for name, contents in current.items():
                    self.assertEqual(models.unit_path(home, name).read_text(), contents)
                service = models.unit_path(home, models.SERVICE)
                altered = current[models.SERVICE] + "# independently changed\n"
                service.write_text(altered)
                models.apply(home, home, "Ubuntu", plan, result)
                self.assertEqual(json.loads(result.read_text())["status"], "failed")
                self.assertEqual(service.read_text(), altered)
            self.assertIn(f"WorkingDirectory={Path(models.__file__).resolve().parents[1]}\n", current[models.SERVICE])

    @unittest.skipUnless(safe_load, "Preserving YAML parser unavailable")
    def test_generation_route_preserves_other_providers_and_resets_to_builtin(self):
        raw = "# profile\nmodel:\n  default: old\nproviders:\n  other: {base_url: 'https://example.test/v1'} # keep\nterminal: {}\n"
        entry = dict(model="fixture", context=2048, generation={"temperature": 0, "seed": 42})
        tuned = edit_profile_model(raw, safe_load(raw), entry)
        self.assertEqual(safe_load(tuned)["providers"][models.TUNED_PROVIDER]["extra_body"], entry["generation"])
        self.assertEqual(safe_load(tuned)["model"]["provider"], "custom:hcm-llmster")
        entry["generation"] = {"top_p": .9}
        updated = edit_profile_model(tuned, safe_load(tuned), entry)
        self.assertEqual(safe_load(updated)["providers"][models.TUNED_PROVIDER]["extra_body"], {"top_p": .9})
        self.assertIn("  other: {base_url: 'https://example.test/v1'} # keep\nterminal: {}\n", updated)
        reset = edit_profile_model(updated, safe_load(updated), dict(model="fixture", context=2048))
        self.assertEqual(safe_load(reset)["model"]["provider"], "lmstudio")
        conflict = raw.replace("other:", "hcm-llmster:")
        with self.assertRaisesRegex(ValueError, "not an HCM tuning route"):
            edit_profile_model(conflict, safe_load(conflict), entry)
        inline = "model: {}\nproviders: {} # keep\n"
        self.assertEqual(safe_load(edit_profile_model(inline, safe_load(inline), entry))["model"]["default"], "fixture")

    def test_legacy_caps_are_dropped_without_clamping_temperature(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            entry = dict(source="native", model="fixture", context=2048, gpu="max",
                         generation={"temperature": 1.5, "max_tokens": 512})
            cap_only = dict(entry, model="other", generation={"max_tokens": 1024})
            models.write_record(state / "model-source.json", dict(entry, presets={"other": cap_only}))
            self.assertEqual(models.current(state)["generation"], {"temperature": 1.5})
            self.assertNotIn("generation", models.source_record(state)["presets"]["other"])

    @unittest.skipUnless(safe_load, "Preserving YAML parser unavailable")
    def test_apply_clears_legacy_hcm_cap_without_editing_independent_limits(self):
        raw = ('model:\n  max_tokens: 1024 # independent\nproviders:\n'
               '  other: {extra_body: {max_tokens: 999}}\n'
               '  hcm-llmster: {"base_url": "http://127.0.0.1:1234/v1", "api_mode": "chat_completions", '
               '"model": "fixture", "extra_body": {"max_tokens": 512}}\n')
        for generation in ({}, {"temperature": 0}):
            with self.subTest(generation=generation):
                entry = dict(model="fixture", context=2048, generation=generation)
                new = edit_profile_model(raw, safe_load(raw), entry)
                profile = safe_load(new)
                self.assertEqual(profile["providers"][models.TUNED_PROVIDER]["extra_body"], generation)
                self.assertEqual(profile["model"]["provider"], "custom:hcm-llmster" if generation else "lmstudio")
                self.assertIn("  max_tokens: 1024 # independent\n", new)
                self.assertIn("  other: {extra_body: {max_tokens: 999}}\n", new)
        unrelated = raw.replace('"model": "fixture",', '"model": "fixture", "enabled": true,')
        new = edit_profile_model(unrelated, safe_load(unrelated), dict(model="fixture", context=2048))
        self.assertEqual(safe_load(new)["providers"], safe_load(unrelated)["providers"])

class ManagedListenerHealthTest(unittest.TestCase):
    def test_authentication_challenge_requires_owned_process(self):
        owner = {"pid": 123, "startTime": "42"}
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            with patch.object(models, "observed_models", side_effect=models.ModelAuthenticationRequired) as observed, \
                 patch.object(models, "private_text", return_value='{"pid":123,"startTime":"42"}'), \
                 patch.object(models, "daemon_identity", return_value=owner), \
                 patch.object(models, "listener_identity", return_value=("123", state / "llmster", "42")) as listener:
                self.assertEqual(models.managed_listener_health(state, "lms", state, "sample"), "authentication-required")
                listener.return_value = ("123", state / "llmster", "43")
                observed.side_effect = None
                observed.return_value = ["sample"]
                self.assertEqual(models.managed_listener_health(state, "lms", state, "sample"), "unreachable")
                self.assertEqual(observed.call_count, 1)
