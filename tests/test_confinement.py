from copy import deepcopy
from pathlib import Path
import json
import os
import tempfile
import unittest
from subprocess import CompletedProcess
from unittest.mock import patch

from hcm import confinement
from hcm.agent_tooling import edit_default_cwd
from hcm.agents import profile_plan, provision, publish, verify_staging_root
from hcm.workspace import Workspace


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
        with tempfile.TemporaryDirectory() as temporary:
            profile = Path(temporary)
            cache = profile / "cache/images"
            cache.mkdir(parents=True)
            runtime["Mounts"].append({"Type": "bind", "Propagation": "rprivate", "Source": str(cache),
                                      "Destination": "/root/.hermes/cache/images", "RW": False})
            confinement.inspect_runtime(runtime, expected, "briefing", 1001, 1001, profile=profile)
            runtime["Mounts"][-1]["RW"] = True
            with self.assertRaises(ValueError):
                confinement.inspect_runtime(runtime, expected, "briefing", 1001, 1001, profile=profile)

    def test_stopped_docker_config_and_host_drift_have_different_outcomes(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            workspace = home / "hermes-work"
            (workspace / "local-agents/briefing").mkdir(parents=True)
            (workspace / "cloud-agents").mkdir()
            profile = home / ".hermes/profiles/briefing"
            profile.mkdir(parents=True)
            profile_config = profile / "config.yaml"
            terminal = confinement.settings("briefing", "docker", workspace)
            profile_config.write_text(json.dumps({"terminal": terminal, "model":{"provider":"lmstudio"}}))
            with patch("hcm.confinement.query", return_value=""):
                result, _ = confinement.check_profile(home, profile, "briefing", "docker", workspace)
                self.assertEqual(result, "NOT RUN")
            terminal["backend"] = "local"
            profile_config.write_text(json.dumps({"terminal": terminal, "model":{"provider":"lmstudio"}}))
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

    def test_staging_resolves_runtime_from_native_install_before_switching_home(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            native = home / ".hermes"
            stage = home / ".hcm-profile-fixture"
            with patch("hcm.agents.subprocess.run", side_effect=[
                CompletedProcess([], 0, "/usr/bin/python3\n", ""),
                CompletedProcess([], 0, str(stage) + "\n", ""),
            ]) as run:
                verify_staging_root(home, stage)
            self.assertEqual(run.call_args_list[0].kwargs["env"]["HERMES_HOME"], str(native))
            self.assertEqual(run.call_args_list[1].kwargs["env"]["HERMES_HOME"], str(stage))

    def test_staged_profile_is_hidden_until_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            state = home / ".state"
            workspace = Workspace(home, state)
            target = home / "hermes-work"
            workspace.apply(workspace.preview(str(target)), "fixture")
            profile_root = home / ".hermes"
            profile_root.mkdir()
            profile_root.joinpath("config.yaml").write_text(json.dumps({
                "model": {"provider": "lmstudio", "default": "fixture", "base_url": "http://127.0.0.1:1234/v1"}
            }))
            role = "Keep $(printf literal) and the next line verbatim.\nEOF"

            def fake_create(*args, env, **kwargs):
                stage = Path(env["HERMES_HOME"])
                self.assertNotIn(profile_root, (stage, *stage.parents))
                self.assertFalse((profile_root / "profiles/briefing").exists())
                (stage / "profiles/briefing").mkdir(parents=True)
                return 0, None

            with patch("hcm.agents.trusted_hermes", return_value="/fixture/hermes"), \
                 patch("hcm.agents.vendor_python", return_value=(profile_root, Path("/usr/bin/python3"))), \
                 patch("hcm.agents.query", return_value="sha256:" + "a" * 64), \
                 patch("hcm.agents.check_docker_probe") as probe, \
                 patch("hcm.agents.verify_local_generation"), \
                 patch("hcm.agents.verify_staging_root") as check, \
                 patch("hcm.agents.run_bounded", side_effect=fake_create):
                with self.assertRaisesRegex(ValueError, "Host mode"):
                    profile_plan(home, state, {"name": "briefing", "mode": "host", "role": role})
                plan = profile_plan(home, state, {"name": "briefing", "mode": "docker", "role": role})
                result = provision(home, state, plan)
            check.assert_called_once()
            probe.assert_called_once()
            for leaf in ("input", "output"):
                self.assertTrue((target / "local-agents/briefing" / leaf).is_dir())
            self.assertEqual(result["status"], "verified")
            final = profile_root / "profiles/briefing"
            self.assertEqual((final / "SOUL.md").read_text(), role + "\n")
            self.assertEqual(list(home.glob(".hcm-profile-*")), [])
