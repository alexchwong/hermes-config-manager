#!/bin/sh
# Run on an ephemeral native Ubuntu runner. Trace the product installer path.
set -eu
sudo apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=25 update -qq
sudo apt-get install -y -qq strace libatomic1 xauth xvfb git curl dbus-user-session iproute2 >/dev/null
desktop="${HCM_QUALIFY_DESKTOP:-0}"
agents="${HCM_QUALIFY_AGENTS:-0}"
removal="${HCM_QUALIFY_PROFILE_REMOVAL:-0}"
if [ "$desktop" = 1 ]; then
    sudo apt-get install -y -qq build-essential xdotool libgtk-3-0t64 libnss3 libasound2t64 >/dev/null
fi
sudo useradd -m -s /bin/bash hcmvendor
if [ "$agents" = 1 ] || [ "$removal" = 1 ]; then
    sudo apt-get install -y -qq python3-yaml >/dev/null
    sudo usermod -aG docker hcmvendor
    sudo -u hcmvendor /usr/bin/docker --host unix:///var/run/docker.sock ps --quiet >/dev/null
fi
if [ "$agents" = 1 ] || [ "$removal" = 1 ]; then
    sudo -u hcmvendor /usr/bin/docker --host unix:///var/run/docker.sock pull nousresearch/hermes-sandbox:desktop
fi
sudo install -d -o hcmvendor -g hcmvendor /home/hcmvendor/fixture
sudo cp -R assets hcm tests hermes-config-manager /home/hcmvendor/fixture/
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
    HCM_QUALIFY_DESKTOP="$desktop" HCM_QUALIFY_AGENTS="$agents" HCM_QUALIFY_PROFILE_REMOVAL="$removal" PYTHONUNBUFFERED=1 \
    xvfb-run -a strace -qq -f -e trace=execve,execveat \
    -o /home/hcmvendor/exec.trace python3 tests/vendor_gui.py || status=$?
if sudo grep -Eq 'execve(at)?\([^)]*/sudo(-rs|edit)?"' /home/hcmvendor/exec.trace; then
    echo "Refused: product installer path attempted to execute sudo."
    exit 1
fi
exit "$status"
