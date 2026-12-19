"""Carry the native Windows relay into WSL loopback on NAT-only CI runners."""
from contextlib import contextmanager
import subprocess
import time


SOURCE = "/var/tmp/hcm-browser-source"
SSHD_PORT = 12432


def wsl_exec(distro, *args):
    return ["wsl.exe", "--distribution", distro, "--user", "root", "--cd", SOURCE, "--exec", *args]


class WslRelayForward:
    def __init__(self, distro, owner, directory):
        self.distro, self.owner = distro, owner
        key = directory / "wsl-relay-key"
        known_hosts = directory / "known-hosts"
        config = directory / "ssh-config"
        config.touch()
        subprocess.run(["ssh-keygen.exe", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                       check=True, timeout=15)
        authorized = key.with_suffix(".pub").read_text().strip()
        host_key = subprocess.run(wsl_exec(distro, "sh", "tests/wsl-relay-ssh.sh", owner, str(SSHD_PORT)),
                                  input=authorized.encode("ascii") + b"\n", stdout=subprocess.PIPE,
                                  check=True, timeout=40).stdout.decode("ascii").split()
        assert host_key[0] == "ssh-ed25519"
        known_hosts.write_text(f"[127.0.0.1]:{SSHD_PORT} {host_key[0]} {host_key[1]}\n", encoding="ascii")
        self.ssh = ["ssh.exe", "-F", str(config), "-i", str(key), "-p", str(SSHD_PORT), "-NT",
                    "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                    "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=15",
                    "-o", f"UserKnownHostsFile={known_hosts.as_posix()}"]

    @contextmanager
    def connect(self, port):
        args = [*self.ssh, "-R", f"127.0.0.1:{port}:127.0.0.1:{port}", f"{self.owner}@127.0.0.1"]
        with subprocess.Popen(args, stdin=subprocess.DEVNULL) as tunnel:
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    if tunnel.poll() is not None:
                        raise RuntimeError(f"The WSL test forward exited with status {tunnel.returncode}.")
                    sockets = subprocess.check_output(wsl_exec(self.distro, "ss", "-Hln4t", "sport", "=", f":{port}"),
                                                      text=True, timeout=15)
                    if any(row.split()[3] == f"127.0.0.1:{port}" for row in sockets.splitlines() if row.strip()):
                        break
                    time.sleep(0.5)
                else:
                    raise TimeoutError("The WSL test forward did not listen on guest loopback.")
                yield
            finally:
                tunnel.terminate()
