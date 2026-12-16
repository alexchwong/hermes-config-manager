#!/bin/sh
# Qualify the real Docker context, refreshed group membership and sandbox pull.
set -eu
test "${GITHUB_ACTIONS:-}" = true
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
sudo useradd -m -s /bin/bash hcmengine
sudo usermod -aG docker hcmengine
sudo install -d -o hcmengine -g hcmengine /home/hcmengine/fixture
sudo cp -R hcm /home/hcmengine/fixture/
sudo chown -R hcmengine:hcmengine /home/hcmengine/fixture
cd /home/hcmengine/fixture
sudo -u hcmengine python3 - <<'PY'
from pathlib import Path
import json
import os

from hcm import services

home = Path.home()
state = home / ".hcm-fixture"
state.mkdir(mode=0o700)
record = state / "engine.json"
plan = services.preview(home, "engine")
services.run(home, plan, record)
result = json.loads(record.read_text())
assert result["status"] == "verified", result["message"]
print("PASS: refreshed Docker group, local Ubuntu engine, hello-world and sandbox image")
PY
