import unittest
from unittest.mock import patch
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

    def test_sudo_rs_listing_requires_single_password_required_rule(self):
        default = ("User operator may run the following commands on host:\n\n"
                   "Sudoers entry:\n    RunAsUsers: ALL\n    RunAsGroups: ALL\n"
                   "    Commands:\n\tALL\n")
        self.assertTrue(supported_listing(default, "operator", rust=True))
        tagged = default.replace("    Commands:", "    Options: !authenticate\n    Commands:")
        self.assertFalse(supported_listing(tagged, "operator", rust=True))
        self.assertFalse(supported_listing(default + tagged, "operator", rust=True))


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
