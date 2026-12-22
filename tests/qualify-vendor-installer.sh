#!/bin/sh
# Run on an ephemeral native Ubuntu runner. Trace ordinary GUI requests.
set -eu
sudo apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=25 update -qq
sudo apt-get install -y -qq strace libatomic1 xauth xvfb git curl dbus-user-session iproute2 >/dev/null
sudo useradd -m -s /bin/bash hcmvendor
sudo install -d -o hcmvendor -g hcmvendor /home/hcmvendor/fixture
sudo cp -R hcm tests hermes-config-manager /home/hcmvendor/fixture/
sudo chown -R hcmvendor:hcmvendor /home/hcmvendor/fixture
cd /home/hcmvendor/fixture
sudo loginctl enable-linger hcmvendor
uid=$(id -u hcmvendor)
sudo systemctl start "user@$uid.service"
runtime="/run/user/$uid"
if sudo -u hcmvendor test -S "$runtime/bus"; then
    manager_socket="$runtime/bus"
elif sudo -u hcmvendor test -S "$runtime/systemd/private"; then
    manager_socket="$runtime/systemd/private"
else
    sudo systemctl show "user@$uid.service" -p ActiveState -p SubState -p Result
    echo 'The disposable systemd user manager has no control socket.'
    exit 1
fi
sudo -u hcmvendor env XDG_RUNTIME_DIR="$runtime" DBUS_SESSION_BUS_ADDRESS="unix:path=$manager_socket"     systemctl --user show-environment >/dev/null
status=0
sudo -u hcmvendor env XDG_RUNTIME_DIR="$runtime" DBUS_SESSION_BUS_ADDRESS="unix:path=$manager_socket" \
    PYTHONUNBUFFERED=1 \
    xvfb-run -a strace -qq -f -e trace=execve,execveat \
    -o /home/hcmvendor/exec.trace python3 tests/vendor_gui.py || status=$?
if sudo grep -Eq 'execve(at)?\([^)]*/sudo(-rs|edit)?"' /home/hcmvendor/exec.trace; then
    echo "Refused: an ordinary GUI request attempted to execute sudo."
    exit 1
fi
exit "$status"
