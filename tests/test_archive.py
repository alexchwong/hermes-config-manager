import pathlib
import runpy
import tempfile
import unittest
import zipfile


class ArchiveTest(unittest.TestCase):
    def test_local_candidate_uses_manifest_and_executable_launcher(self):
        script = pathlib.Path(__file__).resolve().parents[1] / "tools/build-zip.py"
        builder = runpy.run_path(str(script))
        with tempfile.TemporaryDirectory() as directory:
            destination = pathlib.Path(directory) / "hermes.zip"
            builder["build"](destination)
            with zipfile.ZipFile(destination) as archive:
                self.assertIsNone(archive.testzip())
                self.assertEqual(tuple(archive.namelist()), builder["MANIFEST"])
                self.assertTrue(archive.getinfo("hermes-config-manager").external_attr >> 16 & 0o111)
                self.assertTrue(all(not name.startswith(".") for name in archive.namelist()))
                self.assertEqual([name for name in archive.namelist() if "spawn-agent" in name],
                                 ["assets/spawn-agent/SKILL.md"])
                self.assertNotIn("hermes-agent-setup", archive.namelist())
                for name in archive.namelist():
                    if name.endswith(".py"):
                        compile(archive.read(name), name, "exec")
