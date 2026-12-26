"""Exercise real Git parsing and the fixed provider acquisition boundaries offline."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import provider_exercise as providers

spec = importlib.util.spec_from_file_location("selection", Path(__file__).resolve().parents[1] / ".github/selection.py")
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)


class Selection(unittest.TestCase):
    def test_every_job(self):
        for key, jobs in ci.REQUESTS.items():
            for job in jobs:
                ids = ci.parse(f"Title\n\n{key}: {job}\nSpec: example\n".encode())
                self.assertEqual(ids, [job])
                result = json.loads(ci.output(ids))
                group, _, part = job.partition(":")
                expected = ["writer-recovery", "cloud-recovery", "model-routing", "server-moves", "cloud-routing", "assignment-recovery"] if part == "recovery" else [part or job]
                if job == "installed-wsl:recovery":
                    expected.extend(["windows-relay", "windows-servers"])
                if job == "installed-wsl:files":
                    expected.append("windows-startup")
                self.assertEqual(result[group if part else "jobs"], expected)
        self.assertEqual(ci.parse(b"Title\n\nHCM-Long: worker,browser\n"), ["worker", "browser"])

    def test_recovery_jobs_are_independent_across_hosts(self):
        ids = ci.parse(b"Title\n\nHCM-Long: installed-wsl:model-routing,installed-ubuntu:recovery,desktop\n")
        value = json.loads(ci.output(ids))
        self.assertEqual(value["installed-wsl"], ["model-routing"])
        self.assertEqual(value["installed-ubuntu"], ["writer-recovery", "cloud-recovery", "model-routing", "server-moves", "cloud-routing", "assignment-recovery"])
        self.assertEqual(value["jobs"], ["desktop"])
        self.assertEqual(value["sudo-policy"], [])
        for host in ("installed-wsl", "installed-ubuntu"):
            for part in ("writer-recovery", "cloud-recovery", "model-routing", "server-moves", "cloud-routing", "assignment-recovery"):
                with self.assertRaises(ValueError):
                    ci.parse(f"Title\n\nHCM-Long: {host}:{part},{host}:recovery\n".encode())

    def test_reserved(self):
        for invalid in ("HCM-Long: installed-ubuntu:windows-startup",
                        "HCM-Long: installed-wsl:files,installed-wsl:windows-startup",
                        "HCM-Long: installed-ubuntu:windows-servers",
                        "HCM-Long: installed-wsl:recovery,installed-wsl:windows-servers",
                        "HCM-Long: installed-ubuntu:windows-relay",
                        "HCM-Long: installed-wsl:recovery,installed-wsl:windows-relay",
                        "HCM-Long: *", "HCM-Long: ", "HCM-Long: browser,", "HCM-Long: browser,browser",
                        "HCM-Long: installed-wsl:other", "HCM-Long: browser\nHCM-Providers: linux-studio",
                        "HCM-Long: browser\nHCM-Long: worker", "HCM-long: browser", "HCM-Long browser",
                        " HCM-Long: browser", "HCM-Long=browser", "HCM-Providers: browser",
                        "HCM-Long: linux-studio", "HCM-Long: browser\n continuation", "HCM-Providers: $(id)"):
            with self.subTest(invalid), self.assertRaises(ValueError):
                ci.parse(f"Title\n\n{invalid}\nSpec: v4\n".encode())
        for ignored in ("HCM-Long: browser", "Title\n\n> HCM-Long: browser",
                        "Title\n\nHCM-Long: worker\n\nSpec: v4", "Title\n\nExample: HCM-Long: browser"):
            self.assertEqual(ci.parse(ignored.encode()), [])

    def test_event_and_supersession(self):
        with tempfile.TemporaryDirectory() as path, patch.dict(os.environ, {"GIT_DIR": path}):
            ci.git("init", "--bare", "-q", "--initial-branch=devel")
            ci.git("remote", "add", "origin", path)
            tree = ci.git("mktree", data=b"").strip().decode()

            def commit(msg):
                sha = ci.git("-c", "user.name=test", "-c", "user.email=test@example.org", "commit-tree",
                             tree, "-m", msg).strip().decode()
                ci.git("update-ref", ci.BRANCH, sha)
                return sha

            old = commit("Title\n\n" + "message " * 10000 + "\n\nHCM-Long: browser")
            event = ("push", ci.REPOSITORY, ci.BRANCH)
            self.assertEqual(ci.selection(*event, old), ["browser"])
            self.assertTrue(ci.current(old))
            for index, other in enumerate(("pull_request", "fork/other", "refs/heads/diag/test")):
                changed = list(event)
                changed[index] = other
                self.assertFalse(ci.selection(*changed, old))
            self.assertFalse(ci.selection("release", *event[1:], old))
            head = commit("Ordinary short only")
            self.assertFalse(ci.current(old))
            self.assertTrue(ci.current(head))
            with self.assertRaises(ValueError):
                ci.selection(*event, old)
            self.assertFalse(ci.selection(*event, head))

    def test_provider_boundary(self):
        expected = {"linux-ollama": "ollama-linux-amd64.tar.zst", "windows-ollama-wsl": "OllamaSetup.exe",
                    "linux-llama-cpp": "llama-b9000-bin-ubuntu-x64.tar.gz",
                    "windows-llama-cpp-wsl": "llama-b9000-bin-win-cpu-x64.zip"}
        self.assertEqual(ci.PROVIDERS, expected.keys() | providers.STUDIO.keys())
        for job in ci.PROVIDERS:
            providers.require_complete(job)
            with self.subTest(job), patch.object(Path, "read_text", return_value="def exercise(): pass"), \
                    self.assertRaisesRegex(SystemExit, "Incomplete"):
                providers.require_complete(job)
            metadata, download, invoke = Mock(), Mock(), Mock()
            if job in providers.STUDIO:
                providers.acquire(job, metadata, download, invoke)
                self.assertIn("tests/" + ("windows-vendor.ps1" if job.startswith("windows") else "qualify_real_studio.py"),
                              invoke.call_args.args[0])
                download.assert_not_called()
                continue
            project, tag = ("ollama/ollama", "v0.40.26") if "ollama" in job else ("ggml-org/llama.cpp", "b9000")
            url = f"https://github.com/{project}/releases/download/{tag}/{expected[job]}"
            asset = dict(name=expected[job], browser_download_url=url, digest="sha256:" + "a" * 64)
            metadata.return_value = dict(assets=[asset], tag_name=tag)
            providers.acquire(job, metadata, download, invoke)
            selector = "tags/v0.40.26" if "ollama" in job else "latest"
            metadata.assert_called_once_with(f"https://api.github.com/repos/{project}/releases/{selector}")
            download.assert_called_once_with(url, "a" * 64)
            asset["browser_download_url"] = "https://invalid.example"
            with self.assertRaises(ValueError):
                providers.acquire(job, metadata, download, invoke)
            download.assert_called_once()
            invoke.assert_not_called()

    def test_graph_contract(self):
        import yaml

        root = Path(ci.__file__).parent / "workflows"
        app = yaml.safe_load((root / "app.yml").read_text())["jobs"]
        selected = app["selected"]
        graph = yaml.safe_load((root / "selected.yml").read_text())["jobs"]
        short = {"selection", "model-logic", "offline", "owner-checkers", "windows-helper", "syntax"}
        self.assertEqual(set(selected["needs"]), short)
        self.assertEqual(set(graph), {item.partition(":")[0] for item in ci.LONG | ci.PROVIDERS})
        for job in short:
            self.assertNotIn("needs", app[job])
            self.assertNotIn("concurrency", app[job])
        self.assertNotIn("always()", selected["if"])
        self.assertTrue(app["supersede"]["concurrency"]["cancel-in-progress"])
        self.assertFalse(selected["concurrency"]["cancel-in-progress"])
        for job in ("installed-ubuntu", "installed-wsl"):
            step, = [step for step in graph[job]["steps"] if "part" in step.get("with", {})]
            self.assertEqual(step["with"]["part"], "${{ matrix.part }}")
            self.assertFalse(graph[job]["strategy"]["fail-fast"])
        wsl = {step.get("id"): step for step in graph["installed-wsl"]["steps"]}
        for step in ("wsl-foundation", "wsl-relay"):
            self.assertEqual(wsl[step]["if"], "matrix.part == 'windows-relay'")
        for job in ci.PROVIDERS:
            self.assertEqual(graph[job]["steps"][2]["run"].split(),
                             ["python", "tests/provider_exercise.py", job, "--require-complete"])

    def test_startup_console_inherits_the_native_helpers_windows_powershell_environment(self):
        import yaml

        root = Path(ci.__file__).parent
        actions = yaml.safe_load((root / "actions/wsl-installed/action.yml").read_text())["runs"]["steps"]
        startup, = [s for s in actions if s.get("id") == "startup"]
        self.assertEqual(startup["if"], "inputs.part == 'windows-startup'")
        dependency, = [s for s in actions if "pywinpty" in s.get("run", "")]
        self.assertEqual(dependency["if"], startup["if"])
        installed, = [s for s in actions if s.get("id") == "installed"]
        self.assertIn("'windows-startup') { $part = '--install-only' }", installed["run"])
        parts = json.loads(ci.output(["installed-wsl:files"]))["installed-wsl"]
        self.assertEqual(parts, ["files", "windows-startup"])
        self.assertEqual(startup["shell"], "powershell")
        self.assertEqual(startup["run"], "./tests/windows-startup-owner.ps1")
        graph = yaml.safe_load((root / "workflows/selected.yml").read_text())["jobs"]
        for job in ("windows-ollama-wsl", "windows-llama-cpp-wsl"):
            exercise, = [s for s in graph[job]["steps"] if s.get("run") == "python tests/provider_exercise.py " + job]
            self.assertEqual(exercise.get("shell"), "powershell")
