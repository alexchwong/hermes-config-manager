#!/bin/sh
# This runs logins and package installation only in a throwaway Ubuntu container.
set -eu
docker run --rm --volume "$PWD:/source:ro" --workdir /source ubuntu:24.04 sh -ec '
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq sudo python3 xterm xvfb xauth xdotool >/dev/null
  useradd -m -G sudo operator
  fixture_password=$(python3 -c "import secrets; print(secrets.token_hex(16))")
  printf "%s:%s\n" operator "$fixture_password" | chpasswd
  export HCM_FIXTURE_PASSWORD="$fixture_password"
  exec runuser -u operator -- xvfb-run -a python3 tests/ubuntu_popup.py
'
