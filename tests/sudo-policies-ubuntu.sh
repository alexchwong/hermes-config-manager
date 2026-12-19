#!/bin/sh
# Exercise disposable sudo policies on Ubuntu CI without installing Hermes.
set -eu
if [ "${1:-}" = 26.04 ]; then
    docker run --rm --volume "$PWD:/source:ro" ubuntu:26.04 sh -ec '
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -qq
        apt-get install -y -qq sudo-rs python3 >/dev/null
        sudo --version | grep -F "sudo-rs 0.2.13-"
        useradd -m -G sudo hcmpolicy
        export HCM_FIXTURE_PASSWORD=$(python3 -c "import secrets; print(secrets.token_hex(16))")
        printf "%s:%s\n" hcmpolicy "$HCM_FIXTURE_PASSWORD" | chpasswd
        export PYTHONPATH=/source
        check() { runuser -u hcmpolicy -- python3 /source/tests/sudo_policy_pty.py sudo "$1"; }
        check password
        policy() { printf "%s\n" "$@" >/etc/sudoers; }
        policy "%sudo ALL=(ALL:ALL) NOPASSWD: ALL"
        check passwordless
        policy "%sudo ALL=(ALL:ALL) ALL" "hcmpolicy ALL=(root) NOPASSWD: /usr/bin/id -u"
        check mixed
        policy "%sudo ALL=(ALL:ALL) /usr/bin/true"
        check denied
    '
    exit 0
fi
docker run --rm --volume "$PWD:/source:ro" ubuntu:24.04 sh -ec '
    export DEBIAN_FRONTEND=noninteractive
    printf "%s\n" "deb http://archive.ubuntu.com/ubuntu noble main universe" >/tmp/hcm-noble.list
    apt() {
        apt-get -o Dir::Etc::sourcelist=/tmp/hcm-noble.list -o Dir::Etc::sourceparts=- \
            -o Acquire::Retries=1 -o Acquire::http::Timeout=25 "$@"
    }
    apt update -qq
    apt install -y -qq sudo sudo-rs python3 >/dev/null
    useradd -m -G sudo hcmpolicy
    mkdir /home/hcmpolicy/fixture
    cp -R /source/hcm /home/hcmpolicy/fixture/
    cp /source/tests/sudo_policy_pty.py /home/hcmpolicy/fixture/
    chown -R hcmpolicy:hcmpolicy /home/hcmpolicy/fixture
    cd /home/hcmpolicy/fixture
    export HCM_FIXTURE_PASSWORD=$(python3 -c "import secrets; print(secrets.token_hex(16))")
    printf "%s:%s\n" hcmpolicy "$HCM_FIXTURE_PASSWORD" | chpasswd
    configure_classic() {
        printf "%s\n" "$@" >/etc/sudoers.d/99-hcm-fixture
        chmod 0440 /etc/sudoers.d/99-hcm-fixture
    }
    runuser -u hcmpolicy -- python3 sudo_policy_pty.py sudo password
    configure_classic "hcmpolicy ALL=(ALL:ALL) NOPASSWD: ALL"
    runuser -u hcmpolicy -- python3 sudo_policy_pty.py sudo passwordless
    configure_classic "hcmpolicy ALL=(root) NOPASSWD: /usr/bin/id -u"
    runuser -u hcmpolicy -- python3 sudo_policy_pty.py sudo mixed
    configure_classic "hcmpolicy ALL=(ALL:ALL) !/usr/bin/id"
    runuser -u hcmpolicy -- python3 sudo_policy_pty.py sudo denied
    configure_classic "Defaults:hcmpolicy timestamp_type=ppid"
    runuser -u hcmpolicy -- python3 sudo_policy_pty.py sudo unknown
    rm /etc/sudoers.d/99-hcm-fixture
    configure_rust() {
        printf "%s\n" "root ALL=(ALL:ALL) ALL" "$@" >/etc/sudoers-rs
        chmod 0440 /etc/sudoers-rs
    }
    configure_rust "%sudo ALL=(ALL:ALL) ALL"
    runuser -u hcmpolicy -- python3 sudo_policy_pty.py sudo-rs password
    configure_rust "%sudo ALL=(ALL:ALL) NOPASSWD: ALL"
    runuser -u hcmpolicy -- python3 sudo_policy_pty.py sudo-rs passwordless
    configure_rust "%sudo ALL=(ALL:ALL) ALL" "hcmpolicy ALL=(root) NOPASSWD: /usr/bin/id -u"
    runuser -u hcmpolicy -- python3 sudo_policy_pty.py sudo-rs mixed
    configure_rust "%sudo ALL=(ALL:ALL) /usr/bin/true"
    runuser -u hcmpolicy -- python3 sudo_policy_pty.py sudo-rs denied
    rm /etc/sudoers-rs
    mkdir /etc/sudoers-rs
    runuser -u hcmpolicy -- python3 sudo_policy_pty.py sudo-rs unknown
'
