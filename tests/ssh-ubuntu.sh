#!/bin/sh
# This may replace SSH packages. Run only in the dedicated GitHub-hosted fixture.
set -eu
test "${GITHUB_ACTIONS:-}" = true
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
export DEBIAN_FRONTEND=noninteractive
sudo /usr/bin/systemctl disable --now ssh.socket ssh.service 2>/dev/null || :
if dpkg-query -W -f='${db:Status-Status}' openssh-server 2>/dev/null | grep -qx installed; then
    sudo apt-get purge -y openssh-server >/dev/null
fi
if [ -d /etc/ssh/sshd_config.d ]; then
    fixture_backup=$(mktemp -d)
    sudo mv /etc/ssh/sshd_config.d "$fixture_backup/sshd_config.d"
fi
sudo systemctl daemon-reload
sudo apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=25 update -qq
python3 - <<'PY'
from pathlib import Path
import subprocess
import tempfile

from hcm.ssh_setup import content, plan_parts, verify_effective, verify_listeners

with tempfile.TemporaryDirectory(prefix="hcm-ssh-fixture-") as state:
    owner, source, steps, check, recovery = plan_parts(Path(state), "f" * 32)
    source.write_text(content(owner))
    source.chmod(0o600)
    try:
        for step in steps:
            result = subprocess.run(["sudo", "-n", "--", *step], text=True, capture_output=True, timeout=180)
            if result.returncode:
                raise SystemExit(f"SSH fixture command failed: {step[0]} {step[1]} ({result.returncode})")
            if step == check:
                verify_effective(result.stdout)
            if step[0] == "/usr/bin/apt-get":
                listeners = subprocess.check_output(["/usr/bin/ss", "-H", "-ltn"], text=True)
                assert all(s.split()[3].rsplit(":", 1)[-1] not in {"22", "2222"} for s in listeners.splitlines())
        verify_listeners(subprocess.check_output(["/usr/bin/ss", "-H", "-ltn"], text=True))
        outcome = subprocess.run(["/usr/bin/ssh", "-p", "2222", "-o", "BatchMode=yes", "-o",
                                  "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                                  "-o", "PreferredAuthentications=password", "127.0.0.1", "true"],
                                 capture_output=True, text=True, timeout=10)
        assert outcome.returncode != 0 and "Permission denied (publickey)" in outcome.stderr
        print("PASS: package installation kept SSH stopped, then opened key-only IPv4 loopback")
    finally:
        subprocess.run(["sudo", "-n", "--", *recovery], check=False, capture_output=True, timeout=20)
PY
