#!/bin/sh
set -eu
candidate=/var/tmp/hcm-installed-browser/candidate
test -f "$candidate/hcm/desktop_client.py"
useradd --create-home --shell /bin/bash hcm-progress
install -m 0644 tests/installed_progress.py /var/tmp/hcm-installed-browser/progress.py
cd /var/tmp/hcm-installed-browser
runuser -u hcm-progress -- env PYTHONPATH="$candidate" xvfb-run -a python3 -u progress.py
