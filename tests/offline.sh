#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")/.."
python3 -m unittest discover -s tests -v
node --check hcm/assignments.js
node --check hcm/app.js
node --check hcm/manager.js
for script in hermes-config-manager tests/*.sh; do
    sh -n "$script"
done
"${HCM_TEST_PWSH:-pwsh}" -NoLogo -NoProfile -File tests/windows-offline.ps1
