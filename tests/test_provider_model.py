"""No external service or vendor action in ordinary jobs."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import provider_model as model


class ProviderModelTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.digest = "b" * 64
        self.revision = "a" * 40
        self.asset = {"rfilename": model.FILE, "size": 314159265, "lfs": {"size": 314159265, "sha256": self.digest}}
        self.metadata = {"id": model.REPO, "sha": self.revision, "siblings": [self.asset]}

    def test_only_the_reviewed_revision_and_exact_file(self):
        url, size, digest = model.model_source(self.metadata)
        self.assertEqual(url, f"https://huggingface.co/{model.REPO}/resolve/{self.revision}/{model.FILE}")
        self.assertEqual((size, digest), (314159265, self.digest))
        for bad in ({"sha": "main"}, {"id": "other"}, {"siblings": []}, {"siblings": [self.asset]*2},
                    {"siblings": [dict(self.asset, size=123)]},
                    {"siblings": [dict(self.asset, lfs={"size": 314159265, "sha256": "not a digest"})]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                model.model_source({**self.metadata, **bad})

    def test_verify_the_whole_file_including_magic(self):
        data = b"GGUFsynthetic"
        path = self.directory / "input"
        path.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        model.verify_model(path, len(data), digest)
        for wrong in (data + b"+", b"GGUFdifferent", b"xxxxsynthetic"):
            path.write_bytes(wrong)
            with self.assertRaises(ValueError):
                model.verify_model(path, len(data), digest)

    def test_no_publication_after_a_failed_verification(self):
        with (patch.dict(model.os.environ, {"RUNNER_ENVIRONMENT": "github-hosted"}),
              patch.object(model.subprocess, "check_output", return_value=json.dumps(self.metadata)),
              patch.object(model.subprocess, "run", side_effect=lambda args, **kw: args[-2].write_bytes(b"GGUF"))):
            with self.assertRaises(ValueError):
                model.acquire_model(self.directory)
        self.assertFalse(list(self.directory.iterdir()))

    def test_non_hosted_run_does_not_acquire_anything(self):
        with (patch.dict(model.os.environ, {}, clear=True), patch.object(model.subprocess, "check_output") as fetch,
              self.assertRaises(SystemExit)):
            model.acquire_model(self.directory)
        fetch.assert_not_called()


class InstalledStudioTest(unittest.TestCase):
    def test_fixed_listener_link_authentication_and_withdrawal_after_failure(self):
        from types import SimpleNamespace
        from unittest.mock import call
        import installed_model_route as route
        import hcm.managed_service as service
        from vendor_api_fixture import TOKEN

        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        owner = SimpleNamespace(pw_uid=1000, pw_dir=str(home))
        cli = home / ".lmstudio/bin/lms"
        cli.parent.mkdir(parents=True)
        cli.write_bytes(b"synthetic")
        digest = hashlib.sha256(cli.read_bytes()).hexdigest()
        for source in ("lmstudio", "windows-lmstudio"):
            for token in ("", TOKEN):
                candidates = {"key": {"source": source, "port": 1234, "pid": 456},
                              "unrelated": {"source": source, "port": 8765, "pid": 123}}
                approval = {"authenticated": bool(token),
                            "authority": {"source": source, "role": "local", "linkDigest": digest}}
                with (self.subTest(source=source, authenticated=bool(token)),
                      patch.object(service, "server_candidates", return_value=candidates),
                      patch.object(route, "wait_for_profiles"),
                      patch.object(route.managed_guard, "private_record", return_value={"servers": {"key": approval}}),
                      patch.object(route, "installed_assign") as assign,
                      patch.object(route, "real_agent_test", side_effect=RuntimeError("Client failed")) as chat):
                    with self.assertRaisesRegex(RuntimeError, "Client failed"):
                        route.real_studio(owner, source, "fixture", token, pid=456 if source == "lmstudio" else None)
                    answers = [] if source == "windows-lmstudio" else [("Reviewed SHA-256 of ~/.lmstudio/bin/lms: ", digest)]
                    if token:
                        answers.append(("Dedicated vendor API token: ", token))
                    self.assertEqual(assign.call_args_list, [call(owner, {"key": "local"}, answers),
                                                            call(owner, {"key": "neither"})])
                    chat.assert_called_once_with(owner, "key", "LM Studio", 1234, "fixture")


class NativeQualificationTest(unittest.TestCase):
    def test_commands_use_only_fixed_programs_and_local_inputs(self):
        import provider_native as native
        from hcm.vendor_model import llama_mode
        path = Path("/fixture/models/cold.gguf")
        self.assertEqual(native.launch("ollama", "ollama", "serve", path, 11434), ["ollama", "serve"])
        for mode in ("single", "router"):
            command = native.launch("llama-server", "llama.cpp", mode, path, 8080)
            self.assertEqual(llama_mode(list(map(str, command[1:])), {}, 8080), mode)
            self.assertIn("--offline", command)
        with self.assertRaises(ValueError):
            native.launch("llama-server", "llama.cpp", "other", path, 8080)
        with patch.dict(model.os.environ, {}, clear=True), self.assertRaises(SystemExit):
            native.qualify("linux-ollama", self.fail)

    def test_ordinary_console_is_paired_only_with_selected_installed_modes(self):
        from io import StringIO
        from types import SimpleNamespace
        import provider_exercise as driver
        import provider_native as native
        import windows_startup as startup
        for job, modes in (("windows-ollama-wsl", ["serve"]), ("windows-llama-cpp-wsl", ["single", "router"])):
            env = {"RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_JOB": job}
            with (patch.object(driver, "os", SimpleNamespace(name="nt", environ=env)),
                  patch.object(driver.subprocess, "run") as run, patch.object(driver.sys, "stdout", StringIO()) as result,
                  patch.object(native, "qualify") as qualify, patch.object(startup, "ordinary_profile") as profile,
                  patch.object(driver.sys, "stdin", StringIO())):
                driver.run_native(job, None)
                command = run.call_args.args[0]
                self.assertTrue(command[-3].endswith("windows-startup-owner.ps1"))
                self.assertEqual(command[-2:], ["-Exercise", job])
                run.reset_mock()
                driver.run_native(job, "peer")
                self.assertEqual([call.args[0] for call in run.call_args_list],
                                 [native.installed(True, job.removesuffix("-wsl"))] * len(modes))
                self.assertEqual(result.getvalue().splitlines(), ["DONE " + mode for mode in modes])
                qualify.assert_not_called()
                driver.run_native(job, "ordinary")
                profile.assert_called_once()
                qualify.assert_called_once_with(job, driver.acquire)
                env["GITHUB_JOB"] = "files"
                with self.assertRaises(SystemExit):
                    driver.run_native(job, "ordinary")

    def test_all_four_native_paths_recheck_instance_and_withdraw(self):
        from io import StringIO
        from types import SimpleNamespace
        import installed_model_route as route
        import installed_boundary as boundary
        import hcm.managed_service as service

        for source in ("ollama", "windows-ollama", "llama.cpp", "windows-llama-cpp"):
            history = []
            record = {"servers": {}}
            starts = iter(["1", "1", "1", "2", "2", "3", "3", "4"])

            def candidates(owner):
                return {"key": {"source": source, "port": 12000, "start": next(starts)}}

            def assign(owner, changes, answers=()):
                role = changes["key"]
                history.append((role, answers))
                if role == "neither":
                    record.update(servers={}, enabled=False)
                elif role in record.get("pendingServers", {}).values():
                    record.update(servers={"key": {"authority": {"role": role}}}, pendingServers={}, enabled=True)
                else:
                    record.update(servers={}, pendingServers={"key": role}, enabled=False)

            mode = "serve" if source.endswith("ollama") else "router"
            header = json.dumps(["synthetic", 12000, "fixture", source == "ollama", mode])
            with (self.subTest(source=source), patch.object(route.sys, "stdin", StringIO(header + "\n" + "ready\n"*3)),
                  patch.object(route.sys, "stdout", StringIO()), patch.object(route, "wait_for_profiles"),
                  patch.object(boundary, "terminal", return_value=(0, "")), patch.object(route, "command"),
                  patch.object(boundary, "proof_until", side_effect=lambda check, *_: self.assertTrue(check())),
                  patch.object(route, "qualify_startup") as startup,
                  patch.object(route, "MODEL_ROUTE") as path,
                  patch.object(route.managed_guard, "private_record", side_effect=lambda current: record if current is path
                               else {"roles": {"cloud": "container"}}),
                  patch.object(service, "server_candidates", side_effect=candidates),
                  patch.object(route, "installed_assign", side_effect=assign),
                  patch.object(route, "activate_role"), patch.object(route, "real_agent_test") as local,
                  patch.object(route.managed_runtime, "run_engine") as cloud):
                route.qualify_native(SimpleNamespace(pw_uid=1000), source)
                startup.assert_called_once_with(SimpleNamespace(pw_uid=1000), source, "key", 12000, mode)
                self.assertEqual([role for role, _ in history], ["local", "local", "cloud", "cloud", "neither",
                                                               "local", "local", "neither"])
                self.assertEqual(bool(history[0][1]), source == "ollama")
                self.assertEqual(local.call_count, 2)
                self.assertEqual(cloud.call_count, 1)
                self.assertFalse(record["enabled"])


class StudioStartupTest(unittest.TestCase):
    def test_idle_to_first_request_and_wrong_state(self):
        from unittest.mock import Mock, call
        from provider_studio import check_idle, check_startup_help

        page, control, api, run = Mock(), Mock(), Mock(), Mock()
        check_startup_help(page, control)
        self.assertEqual(control.call_count, 7)
        self.assertEqual(page.keyboard.press.call_args_list, [call("Control+,"), call("Escape"), call("Escape")])
        self.assertIn("Require Authentication", [args.args[1] for args in control.call_args_list])
        idle = dict(type="llm", loaded_instances=[], key="fixture")
        active = dict(idle, loaded_instances=[dict(id="loaded")])
        api.side_effect = [(200, dict(models=[idle])), (200, dict(choices=[dict(message=dict(content="Hi"))])),
                           (200, dict(models=[active]))]
        check_idle(api, run, "model")
        self.assertEqual(run.call_args_list, [call("unload", "model"), call("unload", "loaded")])
        self.assertEqual(api.call_args_list[1].args[2]["model"], "fixture")
        api.side_effect = [(200, dict(models=[active]))]
        with self.assertRaises(AssertionError):
            check_idle(api, run, "model")
