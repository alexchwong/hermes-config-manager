#!/usr/bin/env bash
# Use only on a fresh, disposable Ubuntu host or Ubuntu WSL2 distro.
set -euo pipefail

if [[ $EUID != 0 || ${1:-} != --disposable ]]; then
    echo "Run as root with --disposable on a fresh Ubuntu system." >&2
    exit 2
fi
if [[ -e /var/lib/hermes-config-manager || -e /usr/local/lib/hermes-config-manager ]] ||
    id hcm-browser-owner >/dev/null 2>&1; then
    echo "This test requires a fresh service and a disposable owner." >&2
    exit 2
fi
owner=hcm-browser-owner
unit=hermes-config-manager.service
fixture=$(mktemp -d)
app_pid=
finish() {
    local result=$?
    if [[ -n $app_pid ]]; then
        kill "$app_pid" 2>/dev/null || true
        wait "$app_pid" 2>/dev/null || true
    fi
    if (( result != 0 )); then
        journalctl --unit "$unit" --lines 40 --no-pager >&2 || true
    fi
}
trap finish EXIT
chmod 0755 "$fixture"
systemctl is-active --quiet docker
useradd --create-home "$owner"
owner_home=$(getent passwd "$owner" | cut -d: -f6)
state="$owner_home/.local/state/hermes-config-manager"
runuser -u "$owner" -- mkdir -m 0700 -p "$state"
python3 tools/build-zip.py "$fixture/candidate.zip"
python3 -m zipfile -e "$fixture/candidate.zip" "$fixture/candidate"
chmod 0755 "$fixture/candidate/hermes-config-manager"
SUDO_UID=$(id -u "$owner") python3 -I "$fixture/candidate/hcm/managed_service.py" install "$state"
echo "Installed service from the packaged payload."
systemctl is-active --quiet "$unit"
if runuser -u "$owner" -- docker info >/dev/null 2>&1; then
    echo "The ordinary owner unexpectedly has engine access." >&2
    exit 1
fi
umask 077
runuser -u "$owner" -- env DISPLAY=:99 "$fixture/candidate/hermes-config-manager" --no-open >"$fixture/session" &
app_pid=$!
for ((attempt=0; attempt<100 && $(wc -l < "$fixture/session") == 0; attempt++)); do
    kill -0 "$app_pid"
    sleep .2
done
browser_python=${HCM_BROWSER_PYTHON:-python3}
browser_test=("$browser_python" tests/browser_files_installed.py --session-file "$fixture/session")
"${browser_test[@]}" --record "$fixture/created"
systemctl restart "$unit"
"${browser_test[@]}" --verify "$fixture/created"
echo "PASS store contents survived protected service restart"

# Model a crash after the policy transaction durably recorded its pending state.
# Keep the journal on the disposable host if any assertion fails.
systemctl stop "$unit"
journal=/var/lib/hermes-config-manager/pending-policy.json
test ! -e "$journal"
printf '{}\n' >"$journal"
if systemctl start "$unit"; then
    echo "An interrupted policy transaction did not prevent service startup." >&2
    exit 1
fi
systemctl stop "$unit"
test -f "$journal"
mv "$journal" "$fixture/synthetic-pending-policy.json"
systemctl start "$unit"
"${browser_test[@]}" --verify "$fixture/created"
echo "PASS interrupted policy startup failed closed and preserved both stores"
