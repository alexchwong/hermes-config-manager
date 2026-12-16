#!/bin/sh
# Run only on an ephemeral CI host with a fresh fixture account.
# The caller supplies the downloaded official installer, without executing it.
set -eu
installer=$1
reviewed_digest=834210f073bf44b46d7831cb909287a5582de9dcad322c76e8fd7a70339faa39
actual_digest=$(sha256sum "$installer" | cut -d' ' -f1)
if [ "$actual_digest" != "$reviewed_digest" ]; then
    echo "Installer digest $actual_digest differs from the reviewed upstream source. Review is required before execution."
    exit 1
fi
sudo apt-get update -qq
sudo apt-get install -y -qq strace libatomic1 >/dev/null
sudo useradd -m -s /bin/bash hcmvendor
sudo install -o hcmvendor -g hcmvendor -m 600 "$installer" /home/hcmvendor/installer.sh
sudo -u hcmvendor python3 - <<'PY'
from pathlib import Path
import os
import subprocess

home = Path("/home/hcmvendor")
tools = home / "qualification-tools"
tools.mkdir(mode=0o700)
for directory in (Path("/usr/bin"), Path("/usr/sbin")):
    for tool in directory.iterdir():
        executable = tool.resolve()
        if any("sudo" in name.lower() for name in (tool.name, executable.name)):
            continue
        if tool.is_file() and os.access(tool, os.X_OK) and not (tools / tool.name).exists():
            (tools / tool.name).symlink_to(tool)

env = {"HOME": str(home), "USER": "hcmvendor", "LOGNAME": "hcmvendor", "PATH": str(tools),
       "LC_ALL": "C.UTF-8", "TERM": "dumb"}
trace = home / "exec.trace"
vendor = ["/usr/bin/strace", "-qq", "-f", "-e", "trace=execve,execveat", "-o", str(trace),
          "/usr/bin/setpriv", "--no-new-privs", "/bin/bash", str(home / "installer.sh"),
          "--non-interactive", "--no-gateway-service", "--skip-browser", "--skip-computer-use"]
result = subprocess.run(vendor, cwd=home, env=env, stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        start_new_session=True, timeout=480)
if any(any(marker in line for marker in ('/sudo"', '/sudo-rs"', '/sudoedit"'))
       for line in trace.read_text().splitlines()):
    raise SystemExit("Refused: installer attempted to execute a sudo program.")
print(f"Installer exit status under no-new-privileges and sudo-free PATH: {result.returncode}")
if result.returncode:
    raise SystemExit(result.returncode)
hermes = home / ".local/bin/hermes"
subprocess.run([str(hermes), "--version"], cwd=home, env=env, check=True, timeout=30)
PY
