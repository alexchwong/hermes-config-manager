import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hcm import inventory, models, versions


class VersionTest(unittest.TestCase):
    def test_stamp_and_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "hermes_cli").mkdir()
            (root / "hermes_cli/__init__.py").write_text('raise Exception()\n__version__ = "1.2.3"\n')
            self.assertEqual(versions.hermes_version(root), "1.2.3")
            stamp = root / "install-stamp.json"
            stamp.write_text('{"baseVersion":"1.2.4"}')
            self.assertEqual(versions.hermes_version(root), "1.2.4")
            for value in ("0.0.0", "1.2.4-beta", None):
                stamp.write_text(json.dumps({"baseVersion": value}))
                self.assertIsNone(versions.hermes_version(root))

    @patch("hcm.versions.platform.machine", return_value="x86_64")
    @patch("hcm.versions.fetch")
    def test_release_sources(self, fetch, machine):
        fetch.return_value = "https://installers.lmstudio.ai/linux/x64/0.4.31-10/LM-Studio-0.4.31-10-x64.AppImage"
        self.assertEqual(versions.check("studio", "0.4.31-9")["status"], "Newer version available")
        fetch.assert_called_once_with("lmstudio.ai", "/download/latest/linux/x64", "HEAD")
        self.assertEqual(versions.check("studio", "0.4.31")["status"], "Comparison unavailable")
        fetch.return_value = fetch.return_value.replace("x64.AppImage", "arm64.AppImage")
        self.assertIsNone(versions.latest("studio"))
        fetch.return_value = 'APP_NAME="llmster"\nAPP_VERSION="0.1.5-1"\n'
        self.assertEqual(versions.check("llm", "0.1.5-1")["status"], "Up to date")
        fetch.return_value += 'APP_VERSION="0.1.5-2"\n'
        self.assertIsNone(versions.latest("llm"))
        fetch.return_value = '{"tag_name":"v1.2.9","draft":false,"prerelease":false}'
        self.assertEqual(versions.check("hermes", "1.2.10")["status"], "Installed version is newer")
        self.assertEqual(versions.check("hermes", None)["status"], "Installed version unknown")
        fetch.return_value = fetch.return_value.replace("false", "true")
        self.assertIsNone(versions.latest("hermes"))
        fetch.side_effect = TimeoutError
        self.assertEqual(versions.check("hermes", "1.1.1")["status"], "Check unavailable")
        with self.assertRaises(ValueError):
            versions.check("arbitrary", None)


class ConfigureTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    @patch("hcm.models.query")
    def test_listener(self, query):
        proc = self.home / "proc"
        process = proc / "123"
        process.mkdir(parents=True)
        (process / "stat").write_text("123 (test)" + " 1" * 20)
        runtime = self.home / ".lmstudio/llmster/0.1.5-1/llmster"
        runtime.parent.mkdir(parents=True)
        runtime.touch()
        (process / "exe").symlink_to(runtime)
        line = 'LISTEN 0 512 127.0.0.1:1234 0.0.0.0:* users:(("llmster",pid=123,fd=1))'
        query.return_value = line
        self.assertIsNotNone(models.listener_identity(self.home, proc))
        for value in (None, line + "\n" + line, line.replace("127.0.0.1", "0.0.0.0")):
            query.return_value = value
            self.assertIsNone(models.listener_identity(self.home, proc))
        query.return_value = line
        (process / "exe").unlink()
        (process / "exe").symlink_to(process / "stat")
        self.assertIsNone(models.listener_identity(self.home, proc))

    @patch("hcm.models.listener_identity")
    @patch("hcm.models.request")
    def test_detection(self, request, listener):
        listener.return_value = None
        self.assertFalse(models.detect(self.home)["models"])
        request.assert_not_called()
        listener.return_value = (1, "fixture", 10)
        profile = self.home / ".hermes/config.yaml"
        profile.parent.mkdir()
        profile.write_text(json.dumps({"model": {"default": "foo", "provider": "lmstudio", "max_tokens": 512,
                                                "base_url": "http://127.0.0.1:1234/v1", "context_length": 8192}}))
        instance = {"config": {"context_length": 4096, "offload_kv_cache_to_gpu": True}}
        row = {"key": "foo", "type": "llm", "loaded_instances": [instance], "max_context_length": 32768}
        request.return_value = {"models": [None, {"type": "embedding", "key": "bar"}, row]}
        model, = models.detect(self.home)["models"]
        request.assert_called_once_with("/api/v1/models")
        self.assertEqual((model["maximum"], model["loaded"], model["kv"], model["gpu"]), (32768, 4096, True, None))
        self.assertEqual((model["profileOutput"], model["profileContext"]), (512, 8192))
        instance["config"]["gpu_offload"] = 0.5
        self.assertEqual(models.model_details(row)["gpu"], "50% (partial)")
        row["loaded_instances"].append(instance)
        self.assertIsNone(models.model_details(row)["loaded"])
        self.assertIsNone(models.model_details(row)["gpu"])
        listener.side_effect = [1, 2]
        self.assertFalse(models.detect(self.home)["models"])

    @patch("hcm.models.query", return_value="inactive")
    @patch("hcm.models.detect")
    def test_context_validation(self, detect, query):
        entry = dict(action="configure", source="native", model="foo", context=4096, gpu="off")
        detect.return_value = {"models": [{"key": "foo", "maximum": 2048}]}
        with self.assertRaisesRegex(ValueError, "2048 tokens"):
            models.preview(self.home, self.home, "Ubuntu", entry)
        detect.return_value = {"models": []}
        self.assertEqual(models.preview(self.home, self.home, "Ubuntu", entry)["entry"]["context"], 4096)


class UpgradeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def test_studio_pins_release_and_checksum_and_never_overwrites(self):
        previous = self.home / "LM-Studio-0.4.30-2-x64.AppImage"
        previous.write_bytes(b"keep me")
        artifact = "/linux/x64/0.4.31-1/LM-Studio-0.4.31-1-x64.AppImage"
        record = self.home / "record.json"
        with patch.object(inventory, "studio_paths", return_value=[previous]), \
             patch.object(versions, "studio_release", return_value=("0.4.31-1", artifact)), \
             patch.object(versions, "fetch", return_value="a" * 128) as fetch:
            plan = versions.studio_plan(self.home, "0.4.31-1")
            destination = Path(plan["path"])
            with patch.object(versions, "download_appimage", return_value="b" * 128) as download:
                fetch.return_value = "b" * 128
                versions.apply_studio(self.home, plan, record)
                download.assert_not_called()
                fetch.return_value = "a" * 128
                versions.apply_studio(self.home, plan, record)
                self.assertIn("failed checksum", json.loads(record.read_text())["message"])
                self.assertFalse(destination.exists())

                def succeed(path, stream):
                    stream.write(b"new appimage")
                    return "a" * 128

                download.side_effect = succeed
                versions.apply_studio(self.home, plan, record)
                self.assertEqual(json.loads(record.read_text())["status"], "verified")
                self.assertEqual(destination.read_bytes(), b"new appimage")
                self.assertEqual(previous.read_bytes(), b"keep me")
                with self.assertRaisesRegex(ValueError, "already exists"):
                    versions.studio_plan(self.home, "0.4.31-1")

    def test_llmster_drift_aborts_before_pause_and_install_failure_restores(self):
        script = b'#!/bin/sh\nAPP_NAME="llmster"\nAPP_VERSION="0.1.6-1"\n'
        with patch.object(models, "upgrade_layout", return_value="/fixture/lms"), \
             patch.object(models, "managed_runtime", return_value="0.1.5-1"), \
             patch.object(models, "update_script", return_value=script) as fetch, \
             patch.object(models, "query", side_effect=lambda args: "installed" if "dpkg-query" in args[0]
                          else "active" if args[-1] == models.TIMER else "inactive"), \
             patch.object(models, "daemon_identity", return_value=None), \
             patch.object(models, "call") as call, \
             patch.object(models, "run_installer", side_effect=ValueError("Fixture install failed")) as run:
            plan = models.installer_plan(self.home, self.home, "Ubuntu", "update", "native", "0.1.6-1")
            fetch.return_value += b"# updated script\n"
            with self.assertRaisesRegex(ValueError, "changed after preview"):
                models.apply_installer(self.home, self.home, "Ubuntu", plan)
            call.assert_not_called()
            run.assert_not_called()
            fetch.return_value = script
            with self.assertRaisesRegex(ValueError, "previous service state was restored"):
                models.apply_installer(self.home, self.home, "Ubuntu", plan)
            run.assert_called_once_with(self.home, self.home, script)
            self.assertEqual(call.call_args.args[0], [*models.USER_SYSTEMCTL, "start", models.TIMER])

    def test_docker_reports_baseline_without_a_vendor_lookup(self):
        for api, expected in (("1.43", "Below API baseline"), ("1.44", "Meets API baseline"),
                              ("1.100", "Meets API baseline"), ("", "Cannot verify"), ("unknown", "Cannot verify")):
            self.assertEqual(inventory.docker_compatibility(api), expected)