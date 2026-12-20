"""Interrupt the real packaged installer on the fresh run-installed-browser.sh fixture."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def interrupt(command, stage):
    # Observe the actual Docker child, without test hooks in the privileged installer.
    with subprocess.Popen(command, start_new_session=True) as process:
        children = Path(f"/proc/{process.pid}/task/{process.pid}/children")
        deadline = time.monotonic() + 960
        try:
            while process.poll() is None and time.monotonic() < deadline:
                for pid in children.read_text().split():
                    try:
                        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
                    except FileNotFoundError:
                        continue
                    if args[:5] == [b"/usr/bin/docker", b"--host", b"unix:///run/docker.sock", *stage]:
                        os.killpg(process.pid, signal.SIGHUP)
                        assert process.wait(timeout=15) == -signal.SIGHUP
                        print("PASS cancelled installer during", *stage, flush=True)
                        return
                time.sleep(.005)
            raise AssertionError(f"Installer did not reach {stage}, exit={process.poll()}")
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)


if __name__ == "__main__":
    fixture = Path("/var/tmp/hcm-installed-browser")
    protected = Path("/var/lib/hermes-config-manager")
    if (sys.argv[1:3] != ["--disposable", str(fixture / "candidate")] or protected.exists()
            or Path("/usr/local/lib/hermes-config-manager").exists()):
        raise SystemExit("Requires a fresh disposable installed-browser test machine.")
    command = ["/usr/bin/python3", "-I", sys.argv[2] + "/hcm/managed_service.py", "install", sys.argv[3]]
    interrupt(command, [b"image", b"pull"])
    identity = protected / "owner.json"
    # Keep only the inode number in the test fixture, never the owner key.
    original = identity.stat()
    (fixture / "owner-before").write_text(str(original.st_ino))
    interrupt(command, [b"network", b"ls"])  # all five volumes now exist
    assert os.path.samestat(original, identity.stat())
    assert not (protected / "boundary.json").exists()
    safe = subprocess.check_output(["docker", "volume", "inspect", "--format", "{{.Mountpoint}}",
                                    "hcm-local-safe"], text=True).strip()
    marker = Path(safe) / "files/initial-setup.txt"
    with marker.open("xb") as stream:
        stream.write(b"before resume")
        os.fchown(stream.fileno(), 10000, 10000)
