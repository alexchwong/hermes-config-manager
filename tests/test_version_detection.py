import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hcm import models, versions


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