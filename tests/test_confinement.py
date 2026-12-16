from copy import deepcopy
from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from hcm import confinement
from hcm.agent_tooling import edit_default_cwd
from hcm.agents import publish


class ConfinementTest(unittest.TestCase):
    def test_runtime_policy_refuses_unexpected_access(self):
        expected = confinement.settings("briefing", "cloud", Path("/home/fixture/work"))
        runtime = {
            "Config": {"User": "1001:1001", "Image": expected["docker_image"], "Labels": {
                "hermes-agent": "1", "hermes-profile": "briefing"}},
            "HostConfig": {"CapDrop": ["ALL"], "CapAdd": sorted(confinement.CAPABILITIES),
                           "SecurityOpt": ["no-new-privileges"], "NetworkMode": "bridge"},
            "Mounts": [],
        }
        for spec in expected["docker_volumes"]:
            source, target, mode = spec.split(":")
            runtime["Mounts"].append({"Type": "bind", "Propagation": "rprivate",
                                      "Source": source, "Destination": target, "RW": mode == "rw"})
        confinement.inspect_runtime(runtime, expected, "briefing", 1001, 1001)
        second_mount = runtime["Mounts"][1]
        self.assertEqual(second_mount["Source"], "/home/fixture/work/cloud-agents")
        self.assertFalse(second_mount["RW"])
        for check in ("privileged", "root", "capability", "extra mount", "writable share", "socket"):
            with self.subTest(check=check), self.assertRaises(ValueError):
                changed = deepcopy(runtime)
                if check == "privileged":
                    changed["HostConfig"]["Privileged"] = True
                elif check == "root":
                    changed["Config"]["User"] = "0:0"
                elif check == "capability":
                    changed["HostConfig"]["CapAdd"].append("SYS_ADMIN")
                elif check == "writable share":
                    changed["Mounts"][1]["RW"] = True
                elif check == "socket":
                    changed["Mounts"][1]["Source"] = "/var/run/docker.sock"
                else:
                    changed["Mounts"].append({"Type": "volume", "Destination": "/escape"})
                confinement.inspect_runtime(changed, expected, "briefing", 1001, 1001)

    def test_stopped_docker_config_and_host_drift_have_different_outcomes(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            workspace = home / "work"
            profile = home / ".hermes/profiles/briefing"
            profile.mkdir(parents=True)
            profile_config = profile / "config.yaml"
            terminal = confinement.settings("briefing", "docker", workspace)
            profile_config.write_text(json.dumps({"terminal": terminal}))
            with patch("hcm.confinement.query", return_value=""):
                result, _ = confinement.check_profile(home, profile, "briefing", "docker", workspace)
                self.assertEqual(result, "NOT RUN")
            terminal["backend"] = "local"
            profile_config.write_text(json.dumps({"terminal": terminal}))
            with self.assertRaisesRegex(ValueError, "backend"):
                confinement.check_profile(home, profile, "briefing", "docker", workspace)

    @unittest.skipUnless(confinement.safe_load, "Preserving YAML editor unavailable")
    def test_default_workspace_edit_preserves_comments_and_crlf(self):
        before = "# top\r\nterminal:\r\n  cwd: .  # work here\r\n  backend: local\r\nmodel: example\r\n"
        after = edit_default_cwd(before, confinement.safe_load(before), "/home/agent/work")
        self.assertEqual(after, before.replace("cwd: .", 'cwd: "/home/agent/work"'))

    def test_publish_preserves_competing_target(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            new = parent / "staged"
            live = parent / "published"
            new.mkdir()
            live.mkdir()
            owner = os.stat(live).st_ino
            with self.assertRaises(FileExistsError):
                publish(new, live)
            self.assertEqual(os.stat(live).st_ino, owner)
            self.assertTrue(new.is_dir())
