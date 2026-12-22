import pathlib
import runpy
import subprocess
import sys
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
                self.assertFalse(any("spawn-agent" in name or name.endswith("/hermes-agent-setup")
                                     for name in archive.namelist()))
                self.assertIn("hcm/managed_service.py", archive.namelist())
                for variant in ("cloud-blue", "local-red"):
                    for size in (48, 256):
                        png = archive.read(f"hcm/icons/hermes-{variant}-{size}.png")
                        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
                        self.assertEqual(png[16:24], size.to_bytes(4, "big") * 2)
                for name in archive.namelist():
                    if name.endswith(".py"):
                        compile(archive.read(name), name, "exec")
                archive.extractall(directory)
            # Exercise startup using only the archived modules and a disposable home.
            subprocess.run([sys.executable, "-I", "-c", """
from pathlib import Path
import sys
from unittest.mock import patch
sys.path.insert(0, str(Path.cwd()))
from hcm import server

state = Path("state")
state.mkdir(mode=0o700)
with patch.object(server.LocalServer, "serve_forever") as loop:
    assert server.serve(Path.cwd(), state.resolve(), "Ubuntu", True) == 0
    loop.assert_called_once_with()
"""], cwd=directory, check=True, stdout=subprocess.DEVNULL, timeout=15)
