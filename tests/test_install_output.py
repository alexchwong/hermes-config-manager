import os
from pathlib import Path
import selectors
import subprocess
import sys
import tempfile
import time
import unittest


class InstallOutputTest(unittest.TestCase):
    def test_output_is_visible_before_install_command_exits(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "installer"
            fixture.write_text("#!/bin/sh\nprintf 'installer stdout\\n'\nprintf 'installer stderr\\n' >&2\nread status\nexit \"$status\"\n")
            fixture.chmod(0o700)
            commands = {
                "package": "from hcm.privilege import invoke; raise SystemExit(invoke([sys.argv[1]]).returncode)",
                "protected": (
                    "from hcm import privilege\n"
                    "source = 'from hcm import managed_runtime as r; r.DOCKER = ' + repr(sys.argv[1])\n"
                    "source += '; r.run_engine(\\\"image\\\", \\\"pull\\\", r.IMAGE, show_pull_output=True)'\n"
                    "raise SystemExit(privilege.invoke([sys.executable, '-c', source], "
                    "capture=True, stream_stdout=True).returncode)"
                ),
            }
            for name, command in commands.items():
                for status in (0, 1):
                    with self.subTest(path=name, status=status), subprocess.Popen(
                        [sys.executable, "-c", "import sys\n" + command, str(fixture)],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    ) as process, selectors.DefaultSelector() as selector:
                        try:
                            selector.register(process.stdout, selectors.EVENT_READ)
                            output = b""
                            deadline = time.monotonic() + 5
                            while b"installer stdout\n" not in output or b"installer stderr\n" not in output:
                                self.assertTrue(selector.select(max(0, deadline - time.monotonic())), output)
                                chunk = os.read(process.stdout.fileno(), 4096)
                                self.assertTrue(chunk, output)
                                output += chunk
                            self.assertIsNone(process.poll())
                            process.communicate(f"{status}\n".encode(), timeout=5)
                            self.assertEqual(process.returncode, status)
                        finally:
                            if process.poll() is None:
                                process.kill()