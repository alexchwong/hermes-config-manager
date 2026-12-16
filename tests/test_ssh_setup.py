import base64
from pathlib import Path
import struct
import tempfile
import unittest

from hcm.ssh_setup import apply_key, content, key_plan, verify_effective, verify_listeners


class SSHSetupTest(unittest.TestCase):
    def test_public_key_preview_backup_and_replay(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            state = home / "state"
            state.mkdir(mode=0o700)
            ssh = home / ".ssh"
            ssh.mkdir(mode=0o700)
            authorized = ssh / "authorized_keys"
            authorized.write_text("# retained\n")
            raw = struct.pack(">I", 11) + b"ssh-ed25519" + struct.pack(">I", 32) + bytes(range(32))
            public = "ssh-ed25519 " + base64.b64encode(raw).decode()
            plan = key_plan(home, public)
            self.assertEqual(authorized.read_text(), "# retained\n")
            self.assertEqual(apply_key(home, state, plan, "test")["port"], 2222)
            self.assertTrue(authorized.read_text().startswith('# retained\nfrom="127.0.0.1,::1" '))
            self.assertEqual((state / "authorized-keys-test.bak").read_text(), "# retained\n")
            with self.assertRaises(ValueError):
                apply_key(home, state, plan, "test")

    def test_effective_policy_and_listeners(self):
        output = ("port 2222\nlistenaddress 127.0.0.1:2222\npasswordauthentication no\n"
                  "kbdinteractiveauthentication no\npermitrootlogin no\nauthenticationmethods publickey\n")
        verify_effective(output)
        for bad in (output.replace("127.0.0.1", "0.0.0.0"), output.replace("authentication no", "authentication yes")):
            with self.assertRaises(ValueError):
                verify_effective(bad)
        verify_listeners("LISTEN 0 128 127.0.0.1:2222 0.0.0.0:*\n")
        with self.assertRaises(ValueError):
            verify_listeners("LISTEN 0 128 0.0.0.0:22 0.0.0.0:*\n")

    def test_alternate_port_keeps_the_same_listener_boundary(self):
        port = 4222
        self.assertTrue(content("operator", port).startswith("Port 4222\nListenAddress 127.0.0.1\n"))
        effective = ("port 4222\nlistenaddress 127.0.0.1:4222\npasswordauthentication no\n"
                     "kbdinteractiveauthentication no\npermitrootlogin no\nauthenticationmethods publickey\n")
        verify_effective(effective, port)
        verify_listeners("LISTEN 0 128 127.0.0.1:4222 0.0.0.0:*\n", port)
        with self.assertRaises(ValueError):
            verify_listeners("LISTEN 0 128 127.0.0.1:2222 0.0.0.0:*\n", port)
        with self.assertRaises(ValueError):
            verify_listeners("LISTEN 0 128 0.0.0.0:4222 0.0.0.0:*\n", port)
        for invalid in (22, 1234, 9119, 65536, "4222", True):
            with self.assertRaises(ValueError):
                content("operator", invalid)
