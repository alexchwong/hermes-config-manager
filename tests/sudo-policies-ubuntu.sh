#!/bin/sh
# Exercise disposable sudo policies on Ubuntu CI without installing Hermes.
set -eu
docker run --rm --volume "$PWD:/source:ro" ubuntu:24.04 sh -ec '
    export DEBIAN_FRONTEND=noninteractive
    apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=25 update -qq
    apt-get install -y -qq sudo sudo-rs python3 >/dev/null
    useradd -m -G sudo hcmpolicy
    mkdir /home/hcmpolicy/fixture
    cp -R /source/hcm /home/hcmpolicy/fixture/
    chown -R hcmpolicy:hcmpolicy /home/hcmpolicy/fixture
    cd /home/hcmpolicy/fixture
    printf "%s\n" "hcmpolicy ALL=(root) NOPASSWD: /usr/bin/apt-get install -y docker.io" >/etc/sudoers.d/99-hcm-fixture
    chmod 0440 /etc/sudoers.d/99-hcm-fixture
    runuser -u hcmpolicy -- python3 -c "
from hcm.privilege import verify_policy
try:
    verify_policy({\"actions\": [[\"/usr/bin/apt-get\", \"install\", \"-y\", \"docker.io\"]]})
except ValueError as error:
    assert \"planned command\" in str(error), error
else:
    raise AssertionError(\"Mixed policy was accepted.\")
print(\"PASS: classic sudo refused mixed passwordless policy before authentication\")
"
    runuser -u hcmpolicy -- python3 -c "
from hcm import privilege
privilege.SUDO = \"/usr/bin/sudo-rs\"
try:
    privilege.verify_policy({\"actions\": [[\"/usr/bin/apt-get\", \"install\", \"-y\", \"docker.io\"]]})
except ValueError as error:
    assert \"no verified policy adapter\" in str(error), error
else:
    raise AssertionError(\"Unqualified sudo-rs policy was accepted.\")
print(\"PASS: unqualified sudo-rs refused before any privileged action\")
"
'
