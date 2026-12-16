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
        with patch("hcm.privilege.invoke", return_value=result(stdout="sudo-rs 0.2.5")) as invoke:
            with self.assertRaises(ValueError):
                verify_policy({"actions": []})
            self.assertEqual(invoke.call_count, 1)
