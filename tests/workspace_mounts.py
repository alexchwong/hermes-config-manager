"""Check real Linux bind mount permissions using a disposable Ubuntu container."""

import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from hcm.confinement import settings

CHECK = r"""
set -eu
cd /workspace/work
echo owned >output/result
echo owned >input/item
test ! -e /workspace/shared/root-private
for tree in /workspace/shared/*; do
    test "$(cat "$tree/peer/input/item")" = readable
    test "$(cat "$tree/peer/output/item")" = readable
    if touch "$tree/peer/output/denied" 2>/dev/null; then exit 1; fi
    if touch "$tree/denied" 2>/dev/null; then exit 1; fi
done
test -d /workspace/shared/cloud-agents
if [ "$1" = cloud ]; then
    test ! -e /workspace/shared/local-agents
else
    test -d /workspace/shared/local-agents
fi
"""


def exercise(workspace, mode):
    for group in ("local-agents", "cloud-agents"):
        for agent in ("self", "peer"):
            for leaf in ("input", "output"):
                path = workspace / group / agent / leaf
                path.mkdir(parents=True, mode=0o700)
                (path / "item").write_text("readable")
    (workspace / "root-private").write_text("private")
    options = settings("self", mode, workspace)
    command = [
        "docker",
        "--host",
        "unix:///var/run/docker.sock",
        "run",
        "--rm",
        "--network=none",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
    ]
    for spec in options["docker_volumes"]:
        command.extend(["--volume", spec])
    subprocess.run([*command, "ubuntu:24.04", "sh", "-c", CHECK, "sh", mode], check=True, timeout=60)
    own_group = "cloud-agents" if mode == "cloud" else "local-agents"
    assert (workspace / own_group / "self/output/result").read_text() == "owned\n"
    assert not list(workspace.rglob("denied"))
    print("PASS", mode, "workspace read and write permissions")


if __name__ == "__main__":
    for mode in ("cloud", "docker"):
        with TemporaryDirectory(dir=Path.cwd().parent) as directory:
            exercise(Path(directory) / "hermes-work", mode)
