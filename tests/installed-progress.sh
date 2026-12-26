#!/bin/sh
set -eu
fixture=/var/tmp/hcm-installed-browser
candidate=$fixture/candidate
# Reuse the installed harness's package, or build one on a clean host.
if [ ! -e "$fixture" ]; then
    mkdir -m 0755 "$fixture"
    python3 tools/build-zip.py "$fixture/candidate.zip"
    sha256sum "$fixture/candidate.zip"
    python3 -m zipfile -e "$fixture/candidate.zip" "$candidate"
fi
test -f "$candidate/hcm/desktop_client.py"
useradd --create-home --shell /bin/bash hcm-progress
install -m 0644 tests/installed_progress.py "$fixture/progress.py"
cd "$fixture"
runuser -u hcm-progress -- env PYTHONPATH="$candidate" xvfb-run -a python3 -u progress.py
