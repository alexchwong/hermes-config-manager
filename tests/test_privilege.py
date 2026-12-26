import os
import unittest
from unittest.mock import mock_open, patch
from subprocess import CompletedProcess

from hcm.privilege import DEFAULTS, SUDO, supported_listing, verify_policy


def listing(owner="operator"):
    return (f"Matching Defaults entries for {owner} on host:\n    {DEFAULTS}\n\n"
            f"User {owner} may run the following commands on host:\n\n"
            "Sudoers entry: /etc/sudoers\n"
            "    RunAsUsers: ALL\n    RunAsGroups: ALL\n    Commands:\n\tALL\n")


def result(status=0, stdout="", stderr=""):
    return CompletedProcess([], status, stdout, stderr)


class PrivilegeTest(unittest.TestCase):
    def test_accepts_only_qualified_default(self):
        default = listing()
        self.assertTrue(supported_listing(default, "operator"))
        self.assertFalse(supported_listing(default, "another"))
        for addition in ("timestamp_type=global", "!authenticate", "listpw=never"):
            self.assertFalse(supported_listing(default.replace("use_pty", "use_pty, " + addition), "operator"))
        self.assertFalse(supported_listing(default.replace("\tALL", "    Options: !authenticate\n\tALL"), "operator"))
        self.assertFalse(supported_listing(default + "Some unrecognised policy", "operator"))

    def test_mixed_policy_refuses_before_authentication(self):
        with patch("hcm.privilege.invoke", side_effect=[
            result(stdout="Sudo version 1.9.15"), result(),
            result(1, stderr="sudo: a password is required"), result()
        ]) as invoke:
            with self.assertRaises(ValueError):
                verify_policy({"actions": [["/usr/bin/apt-get", "install", "-y", "docker.io"]]})
            self.assertNotIn([SUDO, "-v"], [call.args[0] for call in invoke.call_args_list])

    def test_unqualified_sudo_rs_refuses_even_if_present(self):
        with patch("hcm.privilege.invoke", return_value=result(stderr="sudo-rs 0.2.5")) as invoke:
            with self.assertRaises(ValueError):
                verify_policy({"actions": []})
            self.assertEqual(invoke.call_count, 1)

    def test_ubuntu_2604_sudo_rs_requires_password_and_checks_cleanup(self):
        required = result(1, stderr="sudo: interactive authentication is required\n")
        policy = ("User operator may run the following commands on host:\n\n"
                  "Sudoers entry:\n    RunAsUsers: ALL\n    RunAsGroups: ALL\n    Commands:\n\tALL\n")
        plan = {"actions": [["/usr/bin/true"]], "cleanup": [["/usr/bin/id", "-u"]]}
        for suffix in ("", "-0ubuntu1", "-0ubuntu1.2", "-0ubuntu1.3"):
            with self.subTest(suffix=suffix), patch("hcm.privilege.pwd.getpwuid") as user, patch(
                    "hcm.privilege.invoke", side_effect=[result(stdout=f"sudo-rs 0.2.13{suffix}\n"),
                    result(), required, required, required, result(), result(stdout=policy)]) as invoke:
                user.return_value.pw_name = "operator"
                verify_policy(plan)
                self.assertEqual(invoke.call_args_list[4].args[0], [SUDO, "-n", "-l", "--", "/usr/bin/id", "-u"])
                self.assertEqual(invoke.call_args_list[5].args[0], [SUDO, "-v"])

    def test_modern_sudo_rs_fails_closed_before_prompt(self):
        version = result(stdout="sudo-rs 0.2.13-0ubuntu1.2\n")
        required = result(1, stderr="sudo: interactive authentication is required\n")
        for replies in ([result(stdout="sudo-rs 0.2.130")], [result(stdout="sudo-rs 0.2.13-custom")],
                        [result(stdout=version.stdout, stderr="warning")], [version, result(), result()],
                        [version, result(), result(1, stderr="unknown")], [version, result(), required, result()]):
            with self.subTest(replies=replies), patch("hcm.privilege.invoke", side_effect=replies) as invoke:
                with self.assertRaises(ValueError):
                    verify_policy({"actions": [["/usr/bin/id", "-u"]]})
                self.assertNotIn([SUDO, "-v"], [call.args[0] for call in invoke.call_args_list])

    def test_sudo_rs_listing_requires_single_password_required_rule(self):
        default = ("User operator may run the following commands on host:\n\n"
                   "Sudoers entry:\n    RunAsUsers: ALL\n    RunAsGroups: ALL\n"
                   "    Commands:\n\tALL\n")
        self.assertTrue(supported_listing(default, "operator", rust=True))
        tagged = default.replace("    Commands:", "    Options: !authenticate\n    Commands:")
        self.assertFalse(supported_listing(tagged, "operator", rust=True))
        self.assertFalse(supported_listing(default + tagged, "operator", rust=True))


    def test_protected_connection_accepts_owner_docker_group(self):
        import stat
        import struct
        from hcm import protected_engine

        with (patch("os.geteuid", return_value=0),
              patch("os.getgrouplist", return_value=[100, 101]) as groups,
              patch.object(protected_engine, "socket_snapshot", return_value=(1, 2, 101, stat.S_IFSOCK | 0o660)),
              patch.object(protected_engine.socket, "socket") as socket):
            connection = socket.return_value
            connection.getsockopt.return_value = struct.pack("3i", 42, 0, 0)
            self.assertIs(protected_engine.connect(1000), connection)
            connection.connect.assert_called_once_with(str(protected_engine.DOCKER_SOCKET))
            groups.assert_not_called()

    def test_protected_refusal_emits_only_safe_reason(self):
        import io
        from hcm import managed_service, protected_engine

        with (patch("sys.argv", ["managed_service.py", "install", "/private"]),
              patch("os.geteuid", return_value=0),
              patch.object(managed_service, "install", side_effect=lambda state: protected_engine.connect(1000)),
              patch.object(protected_engine, "socket_snapshot", side_effect=protected_engine.EngineRefused("unsafe socket")),
              patch("sys.stderr", new_callable=io.StringIO) as err):
            with self.assertRaisesRegex(SystemExit, "Cannot verify the Docker socket"):
                managed_service.main()
            self.assertEqual(err.getvalue(), "HCM-FAILURE:docker-socket\n")

    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_cloud_picker_waits_after_revoking_sudo_and_never_records_output(self):
        import json
        from pathlib import Path
        import tempfile
        from hcm import privilege, protected_engine

        for rc, status in [(0, "verified"), (1, "failed"), (protected_engine.PROVIDER_CANCELLED, "cancelled"),
                           (protected_engine.PROVIDER_INVALID, "failed"), (protected_engine.PROVIDER_UNCHANGED, "unchanged")]:
            with self.subTest(rc=rc), tempfile.TemporaryDirectory() as directory:
                state = Path(directory)
                plan = privilege.managed_plan(state, "nonce", "cloud-provider", "a" * 64, "cloud")
                code = privilege.code_for(plan)
                record = state / f"privilege-{code}.json"
                privilege.write_record(record, {"status": "pending", "plan": plan})

                def acknowledge(prompt):
                    self.assertEqual(invoke.call_args.args[0], [SUDO, "-k"])
                    self.assertIn("Enter", prompt)
                    self.assertNotIn("private-code", record.read_text())
                    saved = json.loads(record.read_text())
                    self.assertEqual(saved["status"], status)
                    self.assertTrue(saved["providerFinished"])

                with (patch("builtins.open", mock_open()), patch("builtins.print"),
                      patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
                      patch("signal.signal"), patch.object(privilege, "verify_policy"),
                      patch.object(privilege, "invoke", side_effect=[result(rc, "private-code", "private-code"), result()]) as invoke,
                      patch("builtins.input", side_effect=acknowledge) as pause):
                    self.assertEqual(privilege.run(state, code), int(rc != 0))
                    pause.assert_called_once()
                    self.assertFalse(invoke.call_args_list[0].kwargs["capture"])

    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_failed_step_saves_safe_reason_and_clears_ticket_before_pause(self):
        import json
        from pathlib import Path
        import tempfile
        from hcm import privilege, discovery

        for marker, reason in [("docker-socket", "Docker socket"), ("unknown", "administrator command failed")]:
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as directory:
                state = Path(directory)
                plan = {**privilege.with_sudo([["/usr/bin/false"]], "Test"), "kind": "managed"}
                code = privilege.code_for(plan)
                record = state / f"privilege-{code}.json"
                privilege.write_record(record, {"status": "pending", "plan": plan})

                def acknowledge(prompt):
                    self.assertIn("Enter", prompt)
                    self.assertEqual(invoke.call_args.args[0], [SUDO, "-k"])
                    saved = json.loads(record.read_text())
                    self.assertEqual(saved["status"], "failed")
                    self.assertIn(reason, saved["message"])
                    self.assertNotIn("secret", record.read_text())
                    saved["message"] = "secret"
                    privilege.write_record(record, saved)
                    report = discovery.diagnostic_report(state, "test")
                    self.assertNotIn("secret", json.dumps(report))
                    row = report["operations"][0]
                    self.assertEqual((row["exitCode"], row["completed"], row["remaining"]), (1, 0, 1))
                    self.assertIn(reason, row["reason"])

                failure = result(1, stdout="secret", stderr=f"secret\nHCM-FAILURE:{marker}\n")
                with (patch("builtins.open", mock_open()), patch("builtins.print"),
                      patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
                      patch("signal.signal"), patch.object(privilege, "current_plan", return_value=plan),
                      patch.object(privilege, "verify_policy"), patch.object(privilege, "invoke", side_effect=[failure, result()]) as invoke,
                      patch("builtins.input", side_effect=acknowledge) as pause):
                    self.assertEqual(privilege.run(state, code), 1)
                    self.assertTrue(invoke.call_args_list[0].kwargs["stream_stdout"])
                    self.assertTrue(invoke.call_args_list[0].kwargs["capture"])
                    pause.assert_called_once()

    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_batch_executes_every_confirmed_command_in_order(self):
        import json
        from pathlib import Path
        import tempfile

        from hcm.privilege import DPKG, code_for, run, with_sudo, write_record

        actions = [["/usr/bin/apt-get", "update"],
                   ["/usr/bin/apt-get", "install", "-y", "libatomic1"]]
        plan = {**with_sudo(actions, "Install the library."), "kind": "libatomic"}
        code = code_for(plan)
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            record = state / f"privilege-{code}.json"
            write_record(record, {"status": "pending", "plan": plan})
            completed = []

            def invoke(argv, **_):
                if argv[0] == DPKG:
                    return result(stdout="installed")
                if argv[:3] == [SUDO, "-n", "--"]:
                    completed.append(argv[3:])
                return result()

            with (patch("builtins.open", mock_open()),
                  patch("builtins.print"),
                  patch("hcm.privilege.sys.stdin.isatty", return_value=True),
                  patch("hcm.privilege.sys.stdout.isatty", return_value=True),
                  patch("hcm.privilege.signal.signal"),
                  patch("hcm.privilege.current_plan", return_value=plan),
                  patch("hcm.privilege.verify_policy"),
                  patch("hcm.privilege.invoke", side_effect=invoke)):
                self.assertEqual(run(state, code), 0)
            self.assertEqual(completed, actions)
            self.assertEqual(len(completed), 2)
            self.assertEqual(json.loads(record.read_text())["remaining"], [])


class LifecyclePlanTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        self.enterContext(patch.dict(os.environ, {"XDG_DATA_HOME": str(self.state / "data")}))

    def plan(self, operation, reference="a" * 64, **options):
        from hcm.privilege import current_plan, managed_plan
        plan = managed_plan(self.state, "nonce", operation, reference, **options)
        self.assertEqual(plan, current_plan(self.state, plan))
        return plan

    def test_only_live_server_choices_reach_the_private_terminal(self):
        from contextlib import nullcontext
        import io
        import json
        key = "hcm-" + "1" * 16
        row = dict(id=key, role="neither", port=1234, listening=True)
        status = dict(serverReview="a" * 64, localServers=[row],
                      environments=[dict(environment=role, running=False) for role in ("local", "cloud")])

        def evidence(*args):
            reply = io.StringIO(json.dumps(status))
            reply.status = 200
            return nullcontext(reply)

        with patch("hcm.managed_service.service_version", return_value="current"), \
                patch("hcm.managed_files.FileClient.request", side_effect=evidence):
            plan = self.plan("assign-servers", assignments={key: "local"})
            self.assertIn("assign-servers", plan["actions"][0])
            self.assertIn("1234", plan["settings"][0])
            status["environments"][0]["running"] = True
            for stop in (None, {"role": "cloud", "workers": 2}, {"role": "local", "workers": -1}):
                status["serverStop"] = stop
                with self.assertRaises(ValueError):
                    self.plan("assign-servers", assignments={key: "local"})
            status["serverStop"] = {"role": "local", "workers": 2}
            plan = self.plan("assign-servers", assignments={key: "local"})
            self.assertIn("2 active Kanban tasks", plan["settings"][-1])
            for changes in ({}, {key: "cloud"}, {key: "neither"}, {"hcm-" + "2" * 16: "local"}):
                with self.assertRaises(ValueError):
                    self.plan("assign-servers", assignments=changes)
            row["listening"] = False
            with self.assertRaises(ValueError):
                self.plan("assign-servers", assignments={key: "local"})

    def test_inspect_cloud_is_read_only(self):
        plan = self.plan("inspect-cloud", reference=None)
        self.assertEqual(plan["actions"][0][-1], "inspect-cloud")
        with self.assertRaises(ValueError):
            self.plan("inspect-cloud")

    def test_portable_operations_never_pass_owner_path_to_the_privileged_entry(self):
        import sys
        from hcm.privilege import export_portable
        for operation, backup in (("portable-create", None), ("portable-export", "b" * 32)):
            plan = self.plan(operation, reference=None, backup=backup)
            self.assertNotIn(str(self.state), " ".join(plan["actions"][0]))
        with self.assertRaises(ValueError):
            self.plan("portable-export", reference=None, backup="/tmp/external.zip")
        script = "import hashlib,sys; data=b'fixture'; print(hashlib.sha256(data).hexdigest(),flush=True); sys.stdout.buffer.write(data)"
        dest = self.state / "copy.zip"
        with self.assertRaises(ValueError):
            export_portable([sys.executable, "-c", script.replace("write(data)", "write(data[:1])")], dest)
        self.assertFalse(dest.exists())
        self.assertFalse(list(self.state.glob(".partial-*")))
        export_portable([sys.executable, "-c", script], dest)
        self.assertEqual(dest.read_bytes(), b"fixture")
        self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            export_portable([sys.executable, "-c", script], dest)

    def test_modes_are_explicit_and_paths_are_never_accepted(self):
        from hcm.managed_service import CODE
        action = self.plan("remove-managed", mode="delete")["actions"][0]
        self.assertEqual(action[2:], [str(CODE / "hcm/managed_service.py"), "remove-managed", "a" * 64, "--mode", "delete"])
        for operation, options in (("remove-managed", {"mode": ""}), ("remove-managed", {"mode": "all"}),
                                   ("uninstall-update", {}), ("uninstall-update", {"mode": "backup"}),
                                   ("resume-removal", {"mode": "purge"}), ("recover-update", {"mode": "delete"}),
                                   ("reinstall", {"choice": "../../etc"}), ("backup", {"choice": "fresh"}),
                                   ("remove-managed", {"mode": "delete", "reference": "short"})):
            with self.subTest(operation=operation, options=options), self.assertRaises(ValueError):
                self.plan(operation, **options)
        self.assertNotIn("--mode", self.plan("remove-managed")["actions"][0])

    def test_warning_names_the_temporary_archive_only_for_a_cancelled_update(self):
        temporary = "temporary backup for this cancelled update"
        self.assertNotIn(temporary, self.plan("remove-managed", mode="delete")["warnings"][0])
        self.assertIn(temporary, self.plan("uninstall-update", mode="delete")["warnings"][0])

    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_results_keep_hints_accurate_and_never_claim_a_failed_removal(self):
        import json
        from hcm import privilege
        for operation, options, rc, stderr, stdout, expected, hint in (
                ("remove-managed", {"mode": "delete"}, 1, "HCM-FAILURE:removal-changed\n", "", "failed", None),
                ("remove-managed", {"mode": "delete"}, 1, "HCM-FAILURE:removal-incomplete\n", "", "failed", "removing"),
                ("remove-managed", {"mode": "backup"}, 0, "", "", "verified", "retained"),
                ("inspect-recovery", {"reference": None}, 0, "", '{"state": "removing", "mode": "delete"}', "verified", "removing")):
            with self.subTest(operation=operation, rc=rc, stderr=stderr):
                (self.state / "managed-retained.json").unlink(missing_ok=True)
                plan = self.plan(operation, **options)
                code = privilege.code_for(plan)
                record = self.state / f"privilege-{code}.json"
                (self.state / f"claim-{code}").unlink(missing_ok=True)
                privilege.write_record(record, {"status": "pending", "plan": plan})

                def invoke(argv, **_):
                    return result(rc, stdout, stderr) if argv[:3] == [SUDO, "-n", "--"] else result()

                with (patch.object(privilege, "invoke", side_effect=invoke), patch.object(privilege, "verify_policy"),
                      patch("sys.stdin") as stdin, patch("sys.stdout") as output, patch("builtins.open", mock_open()),
                      patch("builtins.input"), patch.object(privilege, "private_directory")):
                    stdin.isatty.return_value = output.isatty.return_value = True
                    privilege.run(self.state, code)
                self.assertEqual(json.loads(record.read_text())["status"], expected)
                marker = self.state / "managed-retained.json"
                self.assertEqual(json.loads(marker.read_text())["status"] if marker.exists() else None, hint)


    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_failed_desktop_retirement_retries_only_that_step(self):
        import json
        from hcm import privilege
        from hcm.desktop_client import desktop_lock, register_desktop_entries
        register_desktop_entries()
        entries = self.state / "data/applications"
        self.assertEqual(len(list(entries.glob("hcm-hermes-*.desktop"))), 2)
        packages = self.state / "desktop-packages"
        packages.mkdir(mode=0o700)
        (packages / "Hermes.AppImage").write_text("synthetic")

        def run(plan, during=None, stdout=""):
            code = privilege.code_for(plan)
            record = self.state / f"privilege-{code}.json"
            privilege.write_record(record, {"status": "pending", "plan": plan})
            commands = []

            def invoke(argv, **_):
                if argv[:3] != [SUDO, "-n", "--"]:
                    return result()
                commands.append(argv[3:])
                if during:
                    during()
                return result(0, stdout)

            with (patch.object(privilege, "invoke", side_effect=invoke), patch.object(privilege, "verify_policy"),
                  patch("sys.stdin") as stdin, patch("sys.stdout") as output, patch("builtins.open", mock_open()),
                  patch("builtins.input"), patch.object(privilege, "private_directory")):
                stdin.isatty.return_value = output.isatty.return_value = True
                privilege.run(self.state, code)
            return json.loads(record.read_text()), commands

        opened = desktop_lock(self.state, "local")
        saved, _ = run(self.plan("remove-managed", mode="backup"), during=opened.__enter__)
        opened.__exit__(None, None, None)
        self.assertEqual((saved["status"], saved["failure"]), ("failed", "client-retirement"))
        self.assertTrue((packages / "Hermes.AppImage").exists())
        self.assertEqual(len(list(entries.glob("hcm-hermes-*.desktop"))), 2)

        saved, _ = run(self.plan("inspect-recovery", None), stdout='{"state": "removed", "mode": "backup"}')
        self.assertTrue(saved["recovery"]["clientPending"])

        retry = self.plan("resume-removal", mode="backup")
        saved, commands = run(retry)
        self.assertEqual(saved["status"], "verified", saved)
        self.assertEqual(commands, retry["actions"])
        self.assertFalse(packages.exists())
        self.assertFalse(list(entries.glob("hcm-hermes-*.desktop")))
        self.assertEqual((self.state / ("retired-desktop-nonce") / "Hermes.AppImage").read_text(), "synthetic")
        self.assertEqual(privilege.retained_status(self.state), "retained")

    def test_pending_update_hint_survives_until_recovery_verifies(self):
        from hcm.privilege import recovery_hints
        marker = self.state / "managed-update.json"
        recovery_hints(self.state, updating=True)
        recovery_hints(self.state)
        self.assertTrue(marker.exists())
        recovery_hints(self.state, updating=False)
        self.assertFalse(marker.exists())


class WslRestoreTest(unittest.TestCase):
    def test_restore_uses_only_recorded_content_and_refuses_drift(self):
        import hashlib
        import json
        from pathlib import Path
        import tempfile
        from types import SimpleNamespace

        from hcm.privilege import wsl_restore_plan

        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            config = state / "wsl.conf"
            original = "[boot]\nsystemd=false\n"
            changed = "[boot]\nsystemd=true\n"
            config.write_text(changed)
            code = "a" * 64
            journal = state / f"privilege-{code}.json"
            journal.write_text(json.dumps({
                "status": "restart required", "kind": "wsl", "backup": None,
                "original_hash": hashlib.sha256(original.encode()).hexdigest(),
                "result_hash": hashlib.sha256(changed.encode()).hexdigest(),
            }))
            journal.chmod(0o600)
            nonce = "b" * 32
            with (patch("hcm.privilege.os.uname", return_value=SimpleNamespace(release="fixture-WSL2")),
                  patch("hcm.privilege.Path", side_effect=lambda path: config if path == "/etc/wsl.conf" else Path(path)),
                  patch("hcm.privilege.observed_wsl_config", side_effect=config.read_text)):
                plan = wsl_restore_plan(state, nonce)
                self.assertEqual(plan["actions"], [["/usr/bin/rm", "--", str(config)]])
                self.assertEqual(plan["source_code"], code)
                config.write_text(changed + "# owner edit")
                with self.assertRaises(ValueError):
                    wsl_restore_plan(state, nonce)
