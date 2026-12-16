#!/bin/sh
# Provision a throwaway account and unit only on the dedicated GitHub runner.
set -eu
test "${GITHUB_ACTIONS:-}" = true
test "${RUNNER_ENVIRONMENT:-}" = github-hosted

export DEBIAN_FRONTEND=noninteractive
sudo apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=20 update -qq
sudo apt-get install -y -qq xterm xvfb xauth xdotool >/dev/null
owner=hcmmaintenance
owner_home=/home/$owner
service=hermes-hcm-maintenance.service
unit=/etc/systemd/system/$service
sudo useradd --create-home --groups sudo "$owner"
trap 'sudo systemctl disable --now "$service" >/dev/null 2>&1 || :; sudo rm -f "$unit"; sudo systemctl daemon-reload' EXIT
HCM_FIXTURE_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
export HCM_FIXTURE_PASSWORD
printf '%s:%s\n' "$owner" "$HCM_FIXTURE_PASSWORD" | sudo chpasswd

sudo install -d -o "$owner" -g "$owner" "$owner_home/candidate"
candidate=$(mktemp)
rm "$candidate"
python3 tools/build-zip.py "$candidate"
sudo install -o "$owner" -g "$owner" -m 600 "$candidate" "$owner_home/candidate.zip"
rm "$candidate"
sudo -u "$owner" unzip -q "$owner_home/candidate.zip" -d "$owner_home/candidate"
sudo install -d -o "$owner" -g "$owner" "$owner_home/.local" "$owner_home/.local/bin" "$owner_home/.hermes"
printf '#!/bin/sh\nexec /usr/bin/sleep 180\n' |
    sudo -u "$owner" tee "$owner_home/.local/bin/hermes" >/dev/null
sudo chmod 700 "$owner_home/.local/bin/hermes"
printf 'KEY=synthetic-fixture\n' | sudo -u "$owner" tee "$owner_home/.hermes/.env" >/dev/null
sudo chmod 600 "$owner_home/.hermes/.env"
sudo tee "$unit" >/dev/null <<EOF
[Unit]
Description=Hermes Gateway
[Service]
Type=simple
User=$owner
ExecStart=$owner_home/.local/bin/hermes gateway run
[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now "$service"
sudo install -m 644 tests/ubuntu_popup.py tests/slice4_maintenance.py "$owner_home/candidate/"
cd "$owner_home/candidate"
sudo --preserve-env=HCM_FIXTURE_PASSWORD -u "$owner" -H xvfb-run -a python3 slice4_maintenance.py
