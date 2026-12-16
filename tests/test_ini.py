import unittest
from hcm.ini import merge


class ConfigEditTest(unittest.TestCase):
    def test_hardening_keeps_existing_environment(self):
        existing = "# heading\n[boot]\nSystemd = false # comment\ncommand=/usr/local/bin/test\n\n[user]\ndefault=dev\n"
        expected = ("# heading\n[boot]\nSystemd = true # comment\ncommand=/usr/local/bin/test\n\n[user]\ndefault=dev\n"
                    "\n[automount]\nenabled=false\n\n[interop]\nenabled=false\n")
        self.assertEqual(merge(existing), expected)
        self.assertEqual(merge(expected), expected)

    def test_preserves_crlf_and_existing_spacing(self):
        self.assertEqual(merge("[wsl2]\r\nnetworkingMode = NAT  ; comment\r\n",
                               (("wsl2", "networkingMode", "mirrored"),)),
                         "[wsl2]\r\nnetworkingMode = mirrored  ; comment\r\n")

    def test_rejects_ambiguous_edits(self):
        for existing in ("[boot]\n[boot]\n", "[boot]\nsystemd=false\nSystemd=true\n",
                         "[boot]\nunknown syntax\n"):
            with self.assertRaises(ValueError):
                merge(existing)
