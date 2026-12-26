#!/bin/sh
# Use only on a fresh, disposable Ubuntu host or Ubuntu WSL2 distro.
# Usage: --disposable PART. Every part installs its own service and needs a new host.
#   files      stores, interruption, restart, drift, removal and reinstall
#   upgrade-maintenance  mixed versions, migrations and uninstall choices
#   restore-reinstall    clean restore and portable round trip
#   deletion-recovery    removal, archive restoration and update recovery
#   failure-recovery     manual compatibility selector for both parts
#   desktop    models, Desktop clients, switching and Local settings
#   windows-relay   prepare real withdrawn Ubuntu grants before the Windows helper exercise
#   recovery   manual combined run of writer-recovery, cloud-recovery, model-routing, server-moves, cloud-routing and assignment-recovery
set -eu

if [ "$(id -u)" != 0 ] || [ "${1:-}" != --disposable ]; then
    echo "Run as root with --disposable on a fresh Ubuntu system." >&2
    exit 2
fi
part=${2:-}
after_reboot=false
baseline_source=
case $part in
    files|recovery|writer-recovery|cloud-recovery|model-routing|server-moves|cloud-routing|assignment-recovery|windows-relay|restore-reinstall|deletion-recovery|failure-recovery|--install-only) ;;
    upgrade-maintenance) baseline_source=${HCM_TEST_COMPAT_SOURCE:?Upgrade testing needs the older source} ;;
    desktop) : "${HCM_TEST_OFFICIAL_DESKTOP:?The desktop part needs the official package}" ;;
    --after-reboot) after_reboot=true ;;
    *) echo "Choose files, upgrade-maintenance, restore-reinstall, deletion-recovery, failure-recovery, desktop, recovery, writer-recovery, cloud-recovery, model-routing, server-moves, cloud-routing, assignment-recovery, windows-relay, --install-only or --after-reboot." >&2; exit 2 ;;
esac
owner=hcm-browser-owner
unit=hermes-config-manager.service
protected=/var/lib/hermes-config-manager
fixture=/var/tmp/hcm-installed-browser
boot_id=/proc/sys/kernel/random/boot_id
app_pid=
group=
begin_group() {
    group=$1
    started=$(date +%s)
    echo "::group::$group"
}
end_group() {
    if [ -n "$group" ]; then
        echo "::endgroup::"
        echo "$group: $(($(date +%s) - started))s"
        group=
    fi
}
stop_browser() {
    if [ -n "$app_pid" ]; then
        kill "$app_pid" 2>/dev/null || true
        wait "$app_pid" 2>/dev/null || true
        app_pid=
    fi
}
start_browser() {
    : >"$fixture/launcher-output"
    runuser -u "$owner" -- env HCM_UI=preserved DISPLAY=:99 "${1:-$fixture/candidate/hermes-config-manager}" --no-open >"$fixture/launcher-output" &
    app_pid=$!
    attempt=0
    until grep -Em 1 '^http://127[.]0[.]0[.]1:[0-9]+/#[A-Za-z0-9_-]{43}$' "$fixture/launcher-output" >"$fixture/session"; do
        attempt=$((attempt + 1))
        if [ "$attempt" -ge 150 ] || ! kill -0 "$app_pid"; then
            echo "The packaged launcher did not publish a loopback session URL." >&2
            exit 1
        fi
        sleep .2
    done
}
browser_python=${HCM_BROWSER_PYTHON:-python3}
browser_test() {
    "$browser_python" tests/browser_files_installed.py --session-file "$fixture/session" "$@"
}
finish() {
    local result=$?
    end_group
    stop_browser
    if [ "$result" != 0 ]; then
        systemctl show docker.service "$unit" -p Id -p ActiveState -p SubState -p Result -p NRestarts >&2 || true
        if [ -f "$protected/incident.json" ]; then
            python3 - "$protected/incident.json" <<'PYTHON' >&2 || true
import json, sys
with open(sys.argv[1]) as source:
    record = json.load(source)
print("Incident present. Scope:", "both" if record.get("scope") == "both" else "unknown",
      "Stop verified:", record.get("stopVerified") is True)
PYTHON
        else
            echo "No protected incident record found." >&2
        fi
        journalctl --unit "$unit" --lines 40 --no-pager >&2 || true
    fi
}
trap finish EXIT
if "$after_reboot"; then
    test -f "$fixture/created"
    test "$(cat "$fixture/boot-id")" != "$(cat "$boot_id")"
    attempt=0
    until systemctl is-active --quiet "$unit"; do
        attempt=$((attempt + 1))
        test "$attempt" -lt 40
        sleep 2
    done
else
    if [ -e /var/lib/hermes-config-manager ] || [ -e /usr/local/lib/hermes-config-manager ] ||
        id "$owner" >/dev/null 2>&1; then
        echo "This test requires a fresh service and a disposable owner." >&2
        exit 2
    fi
    PYTHONPATH=. python3 tests/image_storage.py
    mkdir -m 0755 "$fixture"
    cat "$boot_id" >"$fixture/boot-id"
    systemctl is-active --quiet docker
    useradd --create-home "$owner"
    owner_home=$(getent passwd "$owner" | cut -d: -f6)
    state="$owner_home/.local/state/hermes-config-manager"
    runuser -u "$owner" -- /usr/bin/bwrap --unshare-all --cap-drop ALL --ro-bind / / /usr/bin/true
    echo "PASS Bubblewrap initialized private loopback as the ordinary owner"
    runuser -u "$owner" -- mkdir -m 0700 -p "$state"
    python3 tools/build-zip.py "$fixture/candidate.zip"
    sha256sum "$fixture/candidate.zip"
    python3 -m zipfile -e "$fixture/candidate.zip" "$fixture/candidate"
    chmod 0755 "$fixture/candidate/hermes-config-manager"
    installer="$fixture/candidate"
    if [ -n "$baseline_source" ]; then
        python3 "$baseline_source/tools/build-zip.py" "$fixture/baseline.zip"
        python3 -m zipfile -e "$fixture/baseline.zip" "$fixture/baseline"
        chmod 0755 "$fixture/baseline/hermes-config-manager"
        installer="$fixture/baseline"
    fi
    if [ "$part" = files ]; then
        (
            umask 077
            if [ "${HCM_TEST_DESKTOP_WSLG:-}" = 1 ]; then
                export WAYLAND_DISPLAY=wayland-0 XDG_RUNTIME_DIR=/mnt/wslg/runtime-dir
            fi
            start_browser
            trap stop_browser EXIT
            browser_test --fresh-review
        )
        SUDO_UID=$(id -u "$owner") python3 tests/interrupt_install.py --disposable "$installer" "$state"
        # Use the packaged UI as the owner. Review only, never grant the browser root.
        (
            umask 077
            if [ "${HCM_TEST_DESKTOP_WSLG:-}" = 1 ]; then
                export WAYLAND_DISPLAY=wayland-0 XDG_RUNTIME_DIR=/mnt/wslg/runtime-dir
            fi
            start_browser
            trap stop_browser EXIT
            browser_test --resume
        )
    fi
    case $part in
        upgrade-maintenance) begin_group 'Install pinned older service' ;;
        restore-reinstall|failure-recovery)
            begin_group 'Restore on a clean host and verify installation'
            "$browser_python" tests/installed_lifecycle.py --disposable "$owner" "$fixture/candidate" --clean
            systemctl stop "$unit"
            ;;
    esac
    SUDO_UID=$(id -u "$owner") python3 -I "$installer/hcm/managed_service.py" install "$state"
    if [ -f "$fixture/owner-before" ]; then
        test "$(cat "$fixture/owner-before")" = "$(stat -c %i "$protected/owner.json")"
        safe=$(docker volume inspect --format '{{.Mountpoint}}' hcm-local-safe)
        test "$(cat "$safe/files/initial-setup.txt")" = "before resume"
        echo "PASS resumed installation preserved the same owner identity and Local Safe contents"
    fi
    echo "Installed service from the packaged payload."
    systemctl is-active --quiet "$unit"
    end_group
    for volume in hcm-local-safe hcm-cloud-library; do
        root=$(docker volume inspect --format '{{.Mountpoint}}' "$volume")
        install -d -o 10000 -g 10000 -m 700 "$root/files/Archive" "$root/files/Uploads" "$root/files/Uploads/Nested"
    done
fi
if runuser -u "$owner" -- docker info >/dev/null 2>&1; then
    echo "The ordinary owner unexpectedly has engine access." >&2
    exit 1
fi
# A dedicated vendor job uses the same clean package installation and owner.
if [ "$part" = --install-only ]; then
    exit 0
fi
umask 077
model_route() {
    HCM_TEST_DESKTOP_LAUNCHER="$fixture/candidate/hermes-config-manager" \
        python3 tests/installed_model_route.py --disposable "$owner" "$1"
}

case $part in
    desktop|recovery|writer-recovery|cloud-recovery|model-routing|server-moves|cloud-routing|assignment-recovery|windows-relay)
        model_route "--$part"
        exit 0 ;;
esac

run_lifecycle() {
    "$browser_python" tests/installed_lifecycle.py --disposable "$owner" "$fixture/candidate" "$@"
}
if [ "$part" = files ] && ! "$after_reboot"; then
    run_lifecycle --keep
fi
case $part in
    restore-reinstall|deletion-recovery|failure-recovery)
        run_lifecycle "--$part"
        exit 0
        ;;
esac
if [ "$part" = upgrade-maintenance ]; then
    begin_group 'Replace HCM and cancel the fresh service review'
    cp tests/installed_self_update.py tests/workflow_client.py "$fixture/"
    chmod 0644 "$fixture/installed_self_update.py" "$fixture/workflow_client.py" "$fixture/candidate.zip"
    before=$(systemctl show "$unit" -p MainPID -p ActiveEnterTimestampMonotonic)
    runuser -u "$owner" -- env DISPLAY=:99 python3 "$fixture/installed_self_update.py" "$fixture/candidate.zip" review
    test "$before" = "$(systemctl show "$unit" -p MainPID -p ActiveEnterTimestampMonotonic)"
    end_group
    begin_group 'Check current UI against older service'
    start_browser
    browser_test --compatibility older-service
    stop_browser
    end_group
    begin_group 'Verify one-way user automation retirement'
    uid=$(id -u "$owner")
    loginctl enable-linger "$owner"
    systemctl start "user@$uid.service"
    cp tests/installed_user_units.py "$fixture/"
    chmod 0644 "$fixture/installed_user_units.py"
    runuser -u "$owner" -- env XDG_RUNTIME_DIR="/run/user/$uid" PYTHONPATH="$fixture/candidate" \
        python3 "$fixture/installed_user_units.py"
    loginctl disable-linger "$owner"
    end_group
    run_lifecycle --baseline "$fixture/baseline"
    begin_group 'Check older UI against upgraded service'
    start_browser "$fixture/baseline/hermes-config-manager"
    browser_test --compatibility older-ui
    stop_browser
    end_group
    begin_group 'Check backups, migrations and repair'
    python3 tests/installed_maintenance.py --disposable
    end_group
    begin_group 'Verify model connectivity after migration'
    model_route --check
    end_group
    run_lifecycle --upgrade-maintenance
    exit 0
fi

startup_test() {
    PYTHONPATH="$fixture/candidate" python3 tests/installed_startup.py --disposable "$1"
}
start_browser
if "$after_reboot"; then
    startup_test reboot
    browser_test --verify "$fixture/created"
    echo "PASS protected service and both stores survived a new kernel boot"
    if [ -f "$fixture/reconnect" ]; then
        model_route --after-reboot
    fi
    exit 0
fi

browser_test --record "$fixture/created"
systemctl restart "$unit"
browser_test --verify "$fixture/created"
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
browser_test --expect-unavailable
mv "$journal" "$fixture/synthetic-pending-policy.json"
systemctl start "$unit"
browser_test --verify "$fixture/created"
echo "PASS interrupted policy startup failed closed and preserved both stores"

# Change one installed service file while the browser session stays open.
service_dir=/usr/local/lib/hermes-config-manager
module="$service_dir/hcm/managed_backup.py"
test ! -e "$protected/incident.json"
cp "$module" "$fixture/original-module"
printf '\n# synthetic installed service drift\n' >>"$module"
review=$(python3 - "$service_dir" "$protected" <<'PYTEST'
from pathlib import Path
import sys
import time

sys.path.insert(0, sys.argv[1])
from hcm.managed_guard import private_record, reference

state = Path(sys.argv[2])
for attempt in range(30):
    try:
        incident = private_record(state / "incident.json")
    except FileNotFoundError:
        pass
    else:
        if incident["stopVerified"]:
            assert incident["scope"] == "both", incident
            print(reference([private_record(state / "boundary.json"), incident]))
            break
    time.sleep(1)
else:
    raise SystemExit("The incident did not record a verified stop.")
PYTEST
)
browser_test --expect-incident
cat "$fixture/original-module" >"$module"
browser_test --expect-incident
SUDO_UID=$(id -u "$owner") python3 -I "$service_dir/hcm/managed_service.py" recheck "$review"
test ! -e "$protected/incident.json"
test -f "$protected/incident-$review.json"
browser_test --verify "$fixture/created"
echo "PASS service identity drift revoked both stores until reviewed recovery"

# Simulate interruption after stopping the service, before the journal is written.
systemctl stop "$unit"
test ! -e "$protected/retained.json"
candidate="$fixture/candidate/hcm/managed_service.py"
if ! printf 'REMOVE\n' | SUDO_UID=$(id -u "$owner") script -qefc "/usr/bin/python3 -I '$candidate' resume-removal" /dev/null; then
    test ! -e "$protected/retained.json" || echo "Managed removal wrote the retained-data record."
    for volume in hcm-local-home hcm-cloud-home; do
        root=$(docker volume inspect --format '{{.Mountpoint}}' "$volume")
        sockets=$(find "$root" -xdev -type s -printf '%f\n' | wc -l)
        echo "Remaining runtime socket count in $volume is $sockets."
    done
    exit 1
fi
test ! -e "/etc/systemd/system/$unit"
test ! -e "$service_dir/hcm/managed_service.py"
test -z "$(docker ps -aq --filter name='^/hcm-local-hermes$' --filter name='^/hcm-cloud-hermes$')"
test -z "$(docker network ls --quiet --filter name='^hcm-cloud$')"
browser_test --expect-unavailable
owner_state="$(getent passwd "$owner" | cut -d: -f6)/.local/state/hermes-config-manager"
printf 'REINSTALL\n' | SUDO_UID=$(id -u "$owner") script -qefc "/usr/bin/python3 -I '$candidate' reinstall '$owner_state'" /dev/null
test ! -e "$protected/retained.json"
# Retry the same reviewed operation after data and service files were installed
# but activation or the UI's final result was interrupted.
systemctl stop "$unit"
printf 'REINSTALL\n' | SUDO_UID=$(id -u "$owner") script -qefc "/usr/bin/python3 -I '$candidate' reinstall '$owner_state'" /dev/null
browser_test --verify "$fixture/created"
echo "PASS interrupted managed removal and reinstall preserved the original stored bytes and backups"
if [ "${HCM_TEST_DESKTOP_WSLG:-}" = 1 ]; then
    startup_test prepare
    model_route --prepare-reboot
    touch "$fixture/reconnect"
else
    startup_test local
fi
