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

    def test_paths_follow_provider_for_default_and_external_profiles(self):
        profiles = {p["name"]: p for p in folders.inventory(self.home, self.state)["agents"]}
        self.assertEqual(profiles["default"]["folder"], str(self.root / "local-agents/default"))
        self.assertEqual(profiles["writer"]["folder"], str(self.root / "cloud-agents/writer"))
        self.assertEqual(profiles["research"]["folder"], str(self.root / "local-agents/research"))
        self.assertIsNone(profiles["unresolved"]["folder"])
        for group in ("local-agents", "cloud-agents"):
            self.assertEqual(list((self.root / group).iterdir()), [])

    def test_workspace_root_must_be_standard(self):
        other = self.home / "work"
        self.ws.apply(self.ws.preview(str(other)), "new")
        with self.assertRaisesRegex(ValueError, "hermes-work"):
            agents.select_workspace(self.home, self.state)
        seen = folders.inventory(self.home, self.state)
        self.assertIsNone(seen["workspace"])
        self.assertFalse(any(p["ready"] or p["configured"] for p in seen["agents"]))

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

    def test_configured_profile_and_provider_drift(self):
        folder = self.root / "local-agents/default"
        folder.mkdir(mode=0o700)
        for leaf in ("input", "output"):
            (folder / leaf).mkdir(mode=0o700)
        target = self.home / ".hermes/config.yaml"
        config = confinement.load_config(target)
        config["terminal"] = confinement.settings("default", "docker", self.root)
        write_record(target, config)
        write_record(self.state / "agent-default.json", {
            "name": "default", "mode": "docker", "workspace": str(self.root), "status": "verified",
        })
        before = target.read_bytes()
        with patch("hcm.confinement.verify_global_policy"):
            observed = folders.profile(self.home, self.state, "default", self.root)
        self.assertEqual(observed["access"], "Configured")
        self.assertTrue(observed["ready"])
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(confinement.load_config(target)["unrelated"], [1, 2])
        config["model"]["provider"] = "anthropic"
        write_record(target, config)
        observed = folders.profile(self.home, self.state, "default", self.root)
        self.assertEqual(observed["access"], "Review")
        self.assertFalse(observed["ready"])
        self.assertEqual(observed["folder"], str(self.root / "cloud-agents/default"))
        with self.assertRaises(ValueError):
            confinement.require_provider(config, "docker")

    @unittest.skipUnless(confinement.safe_load, "YAML support unavailable")
    def test_access_update_preserves_other_yaml_settings(self):
        raw = "# header\nterminal:\n  backend: local\nmodel:\n  provider: ollama\n"
        terminal = confinement.settings("default", "docker", self.root)
        proposed = access.replace_terminal(raw, confinement.safe_load(raw), terminal)
        self.assertIn("# header\n", proposed)
        self.assertIn("model:\n  provider: ollama\n", proposed)
        self.assertEqual(confinement.safe_load(proposed)["terminal"], terminal)
