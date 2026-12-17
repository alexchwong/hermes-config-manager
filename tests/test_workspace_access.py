import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hcm import access, agents, confinement, folders
from hcm.privilege import write_record
from hcm.workspace import Workspace


class AccessTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.state = self.home / "state"
        self.root = self.home / "hermes-work"
        self.ws = Workspace(self.home, self.state)
        self.ws.apply(self.ws.preview(str(self.root)), "fixture")
        for name, provider in (
            ("default", "ollama"),
            ("writer", "openai-codex"),
            ("research", "lmstudio"),
            ("unresolved", "custom"),
        ):
            folder = self.home / ".hermes"
            if name != "default":
                folder = folder / "profiles" / name
            folder.mkdir(parents=True, exist_ok=True)
            write_record(folder / "config.yaml", {"model": {"provider": provider}, "unrelated": [1, 2]})
        for target, value in (
            ("hcm.access.trusted_hermes", "hermes"),
            ("hcm.access.hermes_assets.require_paused", None),
            ("hcm.access.query", ""),
            ("hcm.agents.sandbox_image_id", "sha256:" + "a" * 64),
        ):
            mock = patch(target, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def assign(self, name):
        body = {"name": name, "input": "input", "output": "output"}
        plan = folders.preview(self.home, self.state, body)
        folders.apply(self.home, self.state, plan)
        return Path(plan["folder"])

    def test_paths_follow_provider_for_default_and_external_profiles(self):
        self.assertEqual(self.assign("default"), self.root / "local-agents/default")
        self.assertEqual(self.assign("writer"), self.root / "cloud-agents/writer")
        self.assertEqual(self.assign("research"), self.root / "local-agents/research")
        self.assertEqual(set(p.name for p in self.root.iterdir()), {"local-agents", "cloud-agents"})
        with self.assertRaisesRegex(ValueError, "inference provider"):
            self.assign("unresolved")
        self.assertIsNone(folders.profile(self.home, self.state, "unresolved", self.root)["folder"])

    def test_workspace_root_must_be_standard(self):
        other = self.home / "work"
        self.ws.apply(self.ws.preview(str(other)), "new")
        with self.assertRaisesRegex(ValueError, "hermes-work"):
            agents.select_workspace(self.home, self.state)
        with self.assertRaises(ValueError):
            self.assign("writer")

    def test_exact_mount_sets(self):
        for mode, group in (("cloud", "cloud-agents"), ("docker", "local-agents")):
            volumes = confinement.settings("writer", mode, self.root)["docker_volumes"]
            expected = [
                f"{self.root}/{group}/writer:/workspace/work:rw",
                f"{self.root}/cloud-agents:/workspace/shared/cloud-agents:ro",
            ]
            if mode == "docker":
                expected.append(f"{self.root}/local-agents:/workspace/shared/local-agents:ro")
            self.assertCountEqual(volumes, expected)
        with self.assertRaises(ValueError):
            confinement.agent_directory(self.root, "../escape", "cloud")

    @patch("hcm.agents.check_docker_probe")
    def test_access_backup_probe_and_drift(self, probe):
        self.assign("default")
        target = self.home / ".hermes/config.yaml"
        before = target.read_text()
        plan = access.preview(self.home, self.state, {"name": "default"})
        self.assertEqual(target.read_text(), before)
        operation = self.state / ("agent-operation-" + "a" * 64 + ".json")
        access.run(self.home, self.state, plan, operation)
        self.assertEqual(json.loads(operation.read_text())["status"], "verified")
        probe.assert_called_once_with(self.home, self.home / ".hermes", plan)
        self.assertEqual((self.state / (operation.stem + "-backup/config.yaml")).read_text(), before)
        config = confinement.load_config(target)
        self.assertEqual(config["unrelated"], [1, 2])
        self.assertEqual(config["terminal"], confinement.settings("default", "docker", self.root))
        with patch("hcm.confinement.verify_global_policy"):
            self.assertEqual(
                folders.profile(self.home, self.state, "default", self.root)["access"], "Configured"
            )
        config["model"]["provider"] = "anthropic"
        write_record(target, config)
        observed = folders.profile(self.home, self.state, "default", self.root)
        self.assertEqual(observed["access"], "Review")
        self.assertFalse(observed["ready"])
        self.assertEqual(observed["folder"], str(self.root / "cloud-agents/default"))
        with self.assertRaises(ValueError):
            confinement.require_provider(config, "docker")

    @patch("hcm.agents.check_docker_probe", side_effect=ValueError("Mount mismatch"))
    def test_failed_probe_restores_configuration(self, probe):
        self.assign("writer")
        target = self.home / ".hermes/profiles/writer/config.yaml"
        before = target.read_bytes()
        plan = access.preview(self.home, self.state, {"name": "writer"})
        operation = self.state / "agent-operation-test.json"
        access.run(self.home, self.state, plan, operation)
        self.assertEqual(json.loads(operation.read_text())["status"], "failed")
        self.assertEqual(target.read_bytes(), before)
        self.assertFalse((self.state / "agent-writer.json").exists())

    @unittest.skipUnless(confinement.safe_load, "YAML support unavailable")
    def test_access_update_preserves_other_yaml_settings(self):
        raw = "# header\nterminal:\n  backend: local\nmodel:\n  provider: ollama\n"
        terminal = confinement.settings("default", "docker", self.root)
        proposed = access.replace_terminal(raw, confinement.safe_load(raw), terminal)
        self.assertIn("# header\n", proposed)
        self.assertIn("model:\n  provider: ollama\n", proposed)
        self.assertEqual(confinement.safe_load(proposed)["terminal"], terminal)
