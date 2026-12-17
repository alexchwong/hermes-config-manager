import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

from hcm import dispatch, folders, inventory, privilege
from hcm.workspace import Workspace


class InventoryTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.home = Path(root.name).resolve()
        self.state = self.home / "state"
        self.ws = Workspace(self.home, self.state)

    def file(self, name, contents=""):
        path = self.home / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(contents)
        path.chmod(0o600)
        return path

    @patch("hcm.inventory.shutil.which", return_value=None)
    @patch("hcm.discovery.query", return_value=None)
    def test_shared_cli_is_not_runtime_or_desktop_evidence(self, *_):
        self.file(".lmstudio/bin/lms")
        self.file(".config/systemd/user/hermes-gateway.service")
        apps = inventory.scan(self.home, self.state, "Ubuntu")["parts"]
        self.assertEqual(apps["llm"]["status"], "Unknown")
        self.assertEqual(apps["studio"]["status"], "Not detected")
        self.assertEqual(apps["gateway"]["status"], "Installed")
        self.assertIsNone(apps["gateway"]["runtime"])
        runtime = self.file(".lmstudio/llmster/0.1/llmster")
        desktop = self.file(".hermes/hermes-agent/apps/desktop/release/linux-unpacked/hermes")
        copies = [self.file(f"{root}/LM-Studio-1.AppImage") for root in ("Applications", "Downloads")]
        apps = inventory.scan(self.home, self.state, "Ubuntu")["parts"]
        self.assertEqual(apps["llm"]["status"], "Installed")
        self.assertIn(str(runtime), apps["llm"]["paths"])
        self.assertEqual(apps["desktop"]["paths"], [str(desktop)])
        self.assertEqual(set(apps["studio"]["paths"]), set(map(str, copies)))

    @patch.dict(os.environ, WSL_DISTRO_NAME="Ubuntu")
    def test_windows_uses_fresh_helper_evidence(self):
        payload = {
            "recordedAt": time.time(),
            "schema": 1,
            "distro": "Ubuntu",
            "configuredMode": "mirrored",
            "apps": {"studio": [r"C:\Apps\LM Studio.exe"], "winllm": []},
        }
        self.file("state/windows-status.json", json.dumps(payload))
        apps = inventory.windows(self.state)
        self.assertEqual(apps["studio"]["paths"], payload["apps"]["studio"])
        self.assertEqual(apps["winllm"]["status"], "Not detected")
        self.assertEqual(apps["windesktop"]["status"], "Unknown")
        for changes in ({"recordedAt": time.time() - 7200}, {"distro": "Debian"}):
            self.file("state/windows-status.json", json.dumps({**payload, **changes}))
            self.assertEqual(inventory.windows(self.state)["studio"]["status"], "Unknown")

    def test_inference_separate_from_execution_and_no_url_secrets(self):
        for name, model, expected in (
            ("default", {"provider": "lmstudio"}, "Local"),
            ("onhost", {"provider": "openai-codex"}, "Cloud"),
            ("cloud", {"provider": "custom", "base_url": "http://localhost:1234/v1"}, "Local"),
            ("mystery", {"provider": "custom", "base_url": "https://remote.invalid/secret"}, "Unknown"),
            ("override", {"provider": "lmstudio", "base_url": "https://remote.invalid"}, "Unknown"),
        ):
            base = ".hermes" if name == "default" else f".hermes/profiles/{name}"
            self.file(base + "/config.yaml", json.dumps({"model": model, "terminal": {"backend": "local"}}))
            seen = folders.inventory(self.home, self.state)
            agent = next(p for p in seen["agents"] if p["name"] == name)
            self.assertEqual(agent["execution"], "Host")
            self.assertEqual(agent["locality"], expected)
            self.assertNotIn("secret", json.dumps(seen))
        self.assertFalse((self.home / "hermes-work").exists())
        self.file(".hermes/profiles/remote/config.yaml", '{"model":{"provider":"anthropic"}}')
        config = dispatch.configuration(self.home)
        self.assertTrue(next(p for p in config if p["name"] == "remote")["cloud"])

    def test_managed_folder_mapping_is_confined_and_revalidated(self):
        workspace = self.home / "hermes-work"
        self.ws.apply(self.ws.preview(str(workspace)), "fixture")
        self.file(".hermes/profiles/agent/config.yaml", '{"model":{"provider":"openai-codex"}}')
        self.file(
            "state/agent-agent.json",
            json.dumps({"name": "agent", "mode": "cloud", "status": "verified", "workspace": str(workspace)}),
        )
        target = workspace / "cloud-agents/agent"
        target.mkdir(mode=0o700)
        request = {"name": "agent", "input": "in", "output": "out"}
        for bad in ("../outside", "out", "/", ".ssh", "foo/bar", ""):
            with self.assertRaises(ValueError):
                folders.preview(self.home, self.state, {**request, "input": bad})
        plan = folders.preview(self.home, self.state, request)
        self.assertFalse((target / "in").exists())
        (target / "in").symlink_to(self.home, target_is_directory=True)
        with self.assertRaises(ValueError):
            folders.apply(self.home, self.state, plan)
        (target / "in").unlink()
        folders.apply(self.home, self.state, plan)
        self.assertEqual((target / "out").stat().st_mode & 0o777, 0o700)
        self.assertEqual(folders.inventory(self.home, self.state)["agents"][0]["input"], "in")
        self.file("hermes-work/cloud-agents/agent/in/keep.txt", "retained")
        folders.apply(
            self.home, self.state, folders.preview(self.home, self.state, {**request, "input": "other"})
        )
        self.assertEqual((target / "in/keep.txt").read_text(), "retained")

    @patch("hcm.privilege.invoke")
    def test_package_refresh_is_allowlisted_and_isolated(self, invoke):
        installed = Mock(returncode=0, stdout="installed 12.1")
        isolated = Mock(returncode=0, stdout="Inst libatomic1 [12.1] (12.1 Ubuntu:24.04)")
        invoke.side_effect = [installed, isolated, installed, isolated]
        plan = privilege.prerequisite_plan("reinstall-libatomic")
        self.assertIn("--no-remove", plan["actions"][0])
        self.assertIn("libatomic1=12.1", plan["actions"][0])
        self.assertEqual(privilege.current_plan(self.state, {**plan, "nonce": "x"}), {**plan, "nonce": "x"})
        invoke.side_effect = [installed, Mock(returncode=0, stdout="Remv unrelated\nInst libatomic1")]
        with self.assertRaises(ValueError):
            privilege.prerequisite_plan("update-libatomic")
        with self.assertRaises(ValueError):
            privilege.prerequisite_plan("update-unrelated")
