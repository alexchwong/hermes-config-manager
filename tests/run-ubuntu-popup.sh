#!/bin/sh
# This runs logins and package installation only in a throwaway Ubuntu container.
set -eu
docker run --rm --volume "$PWD:/source:ro" --workdir /source ubuntu:24.04 sh -ec '
  export DEBIAN_FRONTEND=noninteractive
  apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=25 update -qq
  apt-get install -y -qq sudo python3 xterm xvfb xauth xdotool >/dev/null
  useradd -m -G sudo hcmfixture
  fixture_password=$(python3 -c "import secrets; print(secrets.token_hex(16))")
  printf "%s:%s\n" hcmfixture "$fixture_password" | chpasswd
  export HCM_FIXTURE_PASSWORD="$fixture_password"
  mkdir /home/hcmfixture/fixture
  cp -R /source/hcm /source/tests /source/hermes-config-manager /home/hcmfixture/fixture/
  chown -R hcmfixture:hcmfixture /home/hcmfixture/fixture
  cd /home/hcmfixture/fixture
  runuser -u hcmfixture -- xvfb-run -a -e xvfb.log -s "-screen 0 1280x1024x24 -noreset" python3 tests/ubuntu_popup.py || { cat xvfb.log; exit 1; }
'
