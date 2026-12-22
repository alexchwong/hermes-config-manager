"""Plan a fresh, loopback-only SSH service for native Windows Desktop."""
import base64
import binascii
import hashlib
import ipaddress
import os
from pathlib import Path
import pwd
import re
import socket
import stat
import struct
import subprocess
import tempfile

SYSTEMCTL = "/usr/bin/systemctl"
SSHD = "/usr/sbin/sshd"
PORT = 2222
DROP_IN = Path("/etc/ssh/sshd_config.d/00-hermes-config-manager.conf")


def valid_port(port):
    if type(port) is not int or not 1024 <= port <= 65535 or port in {1234, 8642, 9119}:
        raise ValueError("Choose an SSH port from 1024 to 65535 outside the reserved Hermes and model ports.")
    return port


def content(owner, port=PORT):
    return (f"Port {valid_port(port)}\nListenAddress 127.0.0.1\nAddressFamily inet\n"
            "PermitRootLogin no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n"
            "PubkeyAuthentication yes\nAuthenticationMethods publickey\n"
            "AllowTcpForwarding local\nPermitOpen 127.0.0.1:* localhost:*\n"
            "GatewayPorts no\nX11Forwarding no\nAllowAgentForwarding no\n"
            f"AllowUsers {owner}\n")


def managed_port(owner):
    info = DROP_IN.lstat()
    if (DROP_IN.resolve() != DROP_IN or info.st_uid != 0 or not stat.S_ISREG(info.st_mode)
            or info.st_mode & 0o022 or info.st_size > 4096):
        raise ValueError("The installed SSH drop-in is outside the supported policy. Keep Desktop disconnected and review conflicting SSH settings before restoring loopback-only, key-only access.")
    raw = DROP_IN.read_text()
    port_line = re.match(r"Port ([0-9]{4,5})\n", raw)
    if port_line is None:
        raise ValueError("The installed SSH drop-in differs from the managed policy. Keep Desktop disconnected and review conflicting SSH settings before restoring loopback-only, key-only access.")
    port = valid_port(int(port_line[1]))
    if raw != content(owner, port):
        raise ValueError("The installed SSH drop-in differs from the managed policy. Keep Desktop disconnected and review conflicting SSH settings before restoring loopback-only, key-only access.")
    return port


def plan_parts(state, nonce, port=PORT):
    port = valid_port(port)
    if not isinstance(nonce, str) or not re.fullmatch("[a-f0-9]{32}", nonce):
        raise ValueError("Invalid SSH plan identifier. Refresh SSH settings and request a new plan.")
    owner = pwd.getpwuid(os.getuid()).pw_name
    if not re.fullmatch("[a-z_][a-z0-9_-]{0,31}", owner):
        raise ValueError("This account name is unsuitable for the SSH allowlist. Have your administrator review the Ubuntu account name before configuring SSH.")
    for path in (Path("/etc/ssh/sshd_config"), DROP_IN, Path(SSHD)):
        if os.path.lexists(path):
            raise ValueError("An existing SSH installation needs an explicit migration plan. Back up and review existing SSH settings before migrating to local-only Desktop access.")
    for parent in (Path("/etc/ssh"), DROP_IN.parent):
        if os.path.lexists(parent):
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError("SSH configuration directory is not trusted. Have your administrator review /etc/ssh and /etc/ssh/sshd_config.d/ before setup.")
    if any(DROP_IN.parent.glob("*.conf")):
        raise ValueError("Existing SSH drop-ins could override the loopback or authentication policy. Have your administrator review /etc/ssh and /etc/ssh/sshd_config.d/ before setup.")
    for root in (Path("/etc/systemd/system"), Path("/run/systemd/system")):
        for name in ("ssh.service", "ssh.socket", "ssh.service.d", "ssh.socket.d"):
            if os.path.lexists(root / name):
                raise ValueError("Existing SSH service overrides or masks need inspection. Check systemctl status ssh.service ssh.socket and review overrides with your administrator.")
    with socket.socket() as server:
        try:
            server.bind(("127.0.0.1", port))
        except OSError:
            raise ValueError("The planned SSH port is already occupied. Choose another free port.") from None
    for name in ("ssh.service", "ssh.socket"):
        result = subprocess.run([SYSTEMCTL, "show", "-p", "LoadState", "--value", name],
                                capture_output=True, text=True, timeout=8)
        if result.stdout.strip() != "not-found":
            raise ValueError("The systemd SSH unit state cannot be verified as absent. Check systemctl status ssh.service ssh.socket and review overrides with your administrator.")
    source = state / f"ssh-input-{nonce}"
    check = [SSHD, "-T", "-C", f"user={owner},host=localhost,addr=127.0.0.1,laddr=127.0.0.1,lport={port}"]
    steps = [
        [SYSTEMCTL, "mask", "--runtime", "ssh.service", "ssh.socket"],
        ["/usr/bin/install", "-d", "-m", "0755", str(DROP_IN.parent)],
        ["/usr/bin/install", "-m", "0644", "--", str(source), str(DROP_IN)],
        ["/usr/bin/apt-get", "install", "-y", "--no-remove", "openssh-server"],
        [SYSTEMCTL, "disable", "--now", "ssh.socket"],
        ["/usr/bin/install", "-d", "-m", "0755", "/run/sshd"],
        [SSHD, "-t"], check,
        [SYSTEMCTL, "unmask", "--runtime", "ssh.service"],
        [SYSTEMCTL, "enable", "--now", "ssh.service"],
    ]
    recovery = [SYSTEMCTL, "disable", "--now", "ssh.service", "ssh.socket"]
    return owner, source, steps, check, recovery


def verify_effective(text, port=PORT):
    settings = {}
    for line in text.splitlines():
        key, _, value = line.partition(" ")
        settings.setdefault(key, []).append(value)
    wanted = {"port": [str(port)], "listenaddress": [f"127.0.0.1:{port}"],
              "passwordauthentication": ["no"], "kbdinteractiveauthentication": ["no"],
              "permitrootlogin": ["no"], "authenticationmethods": ["publickey"]}
    if any(settings.get(key) != value for key, value in wanted.items()):
        raise ValueError("Effective SSH settings do not match the loopback-only, key-only preview. Keep Desktop disconnected and review conflicting SSH settings before restoring loopback-only, key-only access.")


def verify_listeners(text, port=PORT):
    target = str(valid_port(port))
    found = False
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        endpoint = fields[3]
        address, _, observed = endpoint.rpartition(":")
        if observed not in ("22", target):
            continue
        try:
            safe = ipaddress.ip_address(address.strip("[]")).is_loopback
        except ValueError:
            safe = False
        if not safe or observed != target or address != "127.0.0.1":
            raise ValueError("An unexpected SSH listener was found. Run sudo ss -ltnp and resolve unintended network exposure before connecting Desktop.")
        found = True
    if not found:
        raise ValueError("The loopback SSH listener was not detected. Check systemctl status ssh.service ssh.socket and verify the selected port is free.")


def key_plan(home, value, port=PORT):
    port = valid_port(port)
    if not isinstance(value, str) or len(value) > 512:
        raise ValueError("Provide one Ed25519 public key.")
    fields = value.strip().split()
    if len(fields) < 2 or fields[0] != "ssh-ed25519" or "\n" in value.strip():
        raise ValueError("Provide the single Ed25519 public key generated on Windows.")
    try:
        raw = base64.b64decode(fields[1], validate=True)
    except binascii.Error:
        raise ValueError("Invalid public key encoding. Copy the complete ssh-ed25519 line from the Windows .pub file. Never paste the private key.") from None
    if len(raw) != 51 or raw[:15] != struct.pack(">I", 11) + b"ssh-ed25519" or raw[15:19] != struct.pack(">I", 32):
        raise ValueError("Invalid Ed25519 public key structure. Copy the complete ssh-ed25519 line from the Windows .pub file. Never paste the private key.")
    parent = home / ".ssh"
    path = parent / "authorized_keys"
    old = b""
    for candidate in (parent, path):
        if not os.path.lexists(candidate):
            continue
        info = candidate.lstat()
        mode = stat.S_ISDIR if candidate == parent else stat.S_ISREG
        if info.st_uid != os.getuid() or info.st_mode & 0o022 or not mode(info.st_mode):
            raise ValueError("SSH directory or key file has unsafe ownership or type. Verify that ~/.ssh and authorized_keys belong to your account and are not links.")
    if path.is_file():
        old = path.read_bytes()
        if len(old) > 65536:
            raise ValueError("The authorized key file exceeds the supported size. Back up authorized_keys privately and review duplicate or obsolete keys.")
        if fields[1].encode() in old:
            raise ValueError("This public key already occurs in authorized_keys. Check the existing restrictions and test Desktop rather than adding the same key again.")
    return {"target": str(path), "port": port, "fingerprint": "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("="),
            "key": f'from="127.0.0.1,::1" ssh-ed25519 {fields[1]}',
            "previous_hash": hashlib.sha256(old).hexdigest(), "exists": path.exists()}


def apply_key(home, state, plan, code):
    bare_key = " ".join(plan["key"].split()[1:])
    if key_plan(home, bare_key, plan["port"]) != plan:
        raise ValueError("Authorized key state changed after the preview. Close other key editors and preview the current key list again.")
    target = Path(plan["target"])
    target.parent.mkdir(mode=0o700, exist_ok=True)
    old = target.read_bytes() if plan["exists"] else b""
    if hashlib.sha256(old).hexdigest() != plan["previous_hash"]:
        raise ValueError("Authorized key state changed during backup. Close other key editors and preview the current key list again.")
    if plan["exists"]:
        fd = os.open(state / f"authorized-keys-{code}.bak", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as backup:
            backup.write(old)
    appended = old + (b"\n" if old and not old.endswith(b"\n") else b"") + plan["key"].encode() + b"\n"
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as replacement:
        replacement.write(appended)
    os.replace(replacement.name, target)
    if target.read_bytes() != appended:
        raise ValueError("The written key could not be verified. Compare authorized_keys with its private backup before connecting Desktop.")
    return {"status": "verified", "fingerprint": plan["fingerprint"], "host": "127.0.0.1",
            "port": plan["port"], "user": home.owner()}
