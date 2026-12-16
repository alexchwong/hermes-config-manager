#!/bin/sh
# Run on an ephemeral native Ubuntu runner. Trace the product installer path.
set -eu
sudo apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=25 update -qq
sudo apt-get install -y -qq strace libatomic1 xauth xvfb git curl >/dev/null
sudo useradd -m -s /bin/bash hcmvendor
sudo install -d -o hcmvendor -g hcmvendor /home/hcmvendor/fixture
sudo cp -R hcm tests hermes-config-manager /home/hcmvendor/fixture/
sudo chown -R hcmvendor:hcmvendor /home/hcmvendor/fixture
cd /home/hcmvendor/fixture
sudo loginctl enable-linger hcmvendor
runtime="/run/user/$(id -u hcmvendor)"
attempt=0
while [ ! -S "$runtime/bus" ] && [ "$attempt" -lt 20 ]; do
    sleep 1
    attempt=$((attempt + 1))
done
test -S "$runtime/bus"
status=0
sudo -u hcmvendor env XDG_RUNTIME_DIR="$runtime" DBUS_SESSION_BUS_ADDRESS="unix:path=$runtime/bus" xvfb-run -a strace -qq -f -e trace=execve,execveat   -o /home/hcmvendor/exec.trace python3 tests/vendor_gui.py || status=$?
if sudo grep -Eq 'execve(at)?\([^)]*/sudo(-rs|edit)?"' /home/hcmvendor/exec.trace; then
    echo "Refused: product installer path attempted to execute sudo."
    exit 1
fi
exit "$status"
