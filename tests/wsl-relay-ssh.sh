#!/bin/sh
# Test-only SSH server. Windows Server CI uses WSL NAT with localhost forwarding.
set -eu
umask 077
owner=$1
port=$2
test "$(id -u)" = 0
id "$owner" >/dev/null
directory=/run/hcm-test-model-ssh
install -d -m 0755 "$directory" /run/sshd
cat >"$directory/authorized_keys"
chmod 0644 "$directory/authorized_keys"
ssh-keygen -q -t ed25519 -N '' -f "$directory/host_key"
cat >"$directory/sshd_config" <<EOF
ListenAddress 127.0.0.1
Port $port
HostKey $directory/host_key
PidFile $directory/sshd.pid
AuthorizedKeysFile $directory/authorized_keys
AllowUsers $owner
UsePAM yes
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
MaxSessions 0
AllowTcpForwarding remote
PermitListen 127.0.0.1:*
GatewayPorts no
AllowAgentForwarding no
X11Forwarding no
EOF
/usr/sbin/sshd -f "$directory/sshd_config"
cat "$directory/host_key.pub"
