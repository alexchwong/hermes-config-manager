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


def content(owner):
    return (f"Port {PORT}\nListenAddress 127.0.0.1\nAddressFamily inet\n"
            "PermitRootLogin no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n"
            "PubkeyAuthentication yes\nAuthenticationMethods publickey\n"
            "AllowTcpForwarding local\nPermitOpen 127.0.0.1:* localhost:*\n"
            "GatewayPorts no\nX11Forwarding no\nAllowAgentForwarding no\n"
            f"AllowUsers {owner}\n")


def plan_parts(state, nonce):
    if not re.fullmatch("[a-f0-9]{32}", nonce):
        raise ValueError("Invalid SSH plan identifier.")
    owner = pwd.getpwuid(os.getuid()).pw_name
    if not re.fullmatch("[a-z_][a-z0-9_-]{0,31}", owner):
        raise ValueError("This account name is unsuitable for the SSH allowlist.")
    for path in (Path("/etc/ssh/sshd_config"), DROP_IN, Path(SSHD)):
        if os.path.lexists(path):
            raise ValueError("An existing SSH installation needs an explicit migration plan.")
    for parent in (Path("/etc/ssh"), DROP_IN.parent):
        if os.path.lexists(parent):
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError("SSH configuration directory is not trusted.")
    if any(DROP_IN.parent.glob("*.conf")):
        raise ValueError("Existing SSH drop-ins could override the loopback or authentication policy.")
    for root in (Path("/etc/systemd/system"), Path("/run/systemd/system")):
        for name in ("ssh.service", "ssh.socket", "ssh.service.d", "ssh.socket.d"):
            if os.path.lexists(root / name):
                raise ValueError("Existing SSH service overrides or masks need inspection.")
    with socket.socket() as server:
        try:
            server.bind(("127.0.0.1", PORT))
        except OSError:
            raise ValueError("The planned SSH port is already occupied.") from None
    for name in ("ssh.service", "ssh.socket"):
        result = subprocess.run([SYSTEMCTL, "show", "-p", "LoadState", "--value", name],
                                capture_output=True, text=True, timeout=8)
        if result.returncode or result.stdout.strip() != "not-found":
            raise ValueError("The systemd SSH unit state cannot be verified as absent.")
    source = state / f"ssh-input-{nonce}"
    check = [SSHD, "-T", "-C", f"user={owner},host=localhost,addr=127.0.0.1"]
    steps = [
        [SYSTEMCTL, "mask", "--runtime", "ssh.service", "ssh.socket"],
        ["/usr/bin/install", "-d", "-m", "0755", str(DROP_IN.parent)],
        ["/usr/bin/install", "-m", "0644", "--", str(source), str(DROP_IN)],
        ["/usr/bin/apt-get", "install", "-y", "openssh-server"],
        [SYSTEMCTL, "disable", "--now", "ssh.socket"],
        ["/usr/bin/install", "-d", "-m", "0755", "/run/sshd"],
        [SSHD, "-t"], check,
        [SYSTEMCTL, "unmask", "--runtime", "ssh.service"],
        [SYSTEMCTL, "enable", "--now", "ssh.service"],
    ]
    recovery = [SYSTEMCTL, "disable", "--now", "ssh.service", "ssh.socket"]
    return owner, source, steps, check, recovery


def verify_effective(text):
    settings = {}
    for line in text.splitlines():
        key, _, value = line.partition(" ")
        settings.setdefault(key, []).append(value)
    wanted = {"port": [str(PORT)], "listenaddress": [f"127.0.0.1:{PORT}"],
              "passwordauthentication": ["no"], "kbdinteractiveauthentication": ["no"],
              "permitrootlogin": ["no"], "authenticationmethods": ["publickey"]}
    if any(settings.get(key) != value for key, value in wanted.items()):
        raise ValueError("Effective SSH settings do not match the loopback-only, key-only preview.")


def verify_listeners(text):
    found = False
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        endpoint = fields[3]
        address, _, port = endpoint.rpartition(":")
        if port not in ("22", str(PORT)):
            continue
        try:
            safe = ipaddress.ip_address(address.strip("[]")).is_loopback
        except ValueError:
            safe = False
        if not safe or port != str(PORT):
            raise ValueError("An unexpected SSH listener was found.")
        found = True
    if not found:
        raise ValueError("The loopback SSH listener was not detected.")


def key_plan(home, value):
    if not isinstance(value, str) or len(value) > 512:
        raise ValueError("Provide one Ed25519 public key.")
    fields = value.strip().split()
    if len(fields) < 2 or fields[0] != "ssh-ed25519" or "\n" in value.strip():
        raise ValueError("Provide the single Ed25519 public key generated on Windows.")
    try:
        raw = base64.b64decode(fields[1], validate=True)
    except binascii.Error:
        raise ValueError("Invalid public key encoding.") from None
    if len(raw) != 51 or raw[:15] != struct.pack(">I", 11) + b"ssh-ed25519" or raw[15:19] != struct.pack(">I", 32):
        raise ValueError("Invalid Ed25519 public key structure.")
    parent = home / ".ssh"
    path = parent / "authorized_keys"
    old = b""
    for candidate in (parent, path):
        if not os.path.lexists(candidate):
            continue
        info = candidate.lstat()
        mode = stat.S_ISDIR if candidate == parent else stat.S_ISREG
        if info.st_uid != os.getuid() or info.st_mode & 0o022 or not mode(info.st_mode):
            raise ValueError("SSH directory or key file has unsafe ownership or type.")
    if path.is_file():
        old = path.read_bytes()
        if len(old) > 65536:
            raise ValueError("The authorized key file exceeds the supported size.")
        if fields[1].encode() in old:
            raise ValueError("This public key already occurs in authorized_keys.")
    return {"target": str(path), "fingerprint": "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("="),
            "key": f'from="127.0.0.1,::1" ssh-ed25519 {fields[1]}',
            "previous_hash": hashlib.sha256(old).hexdigest(), "exists": path.exists()}


def apply_key(home, state, plan, code):
    bare_key = " ".join(plan["key"].split()[1:])
    if key_plan(home, bare_key) != plan:
        raise ValueError("Authorized key state changed after the preview.")
    target = Path(plan["target"])
    target.parent.mkdir(mode=0o700, exist_ok=True)
    old = target.read_bytes() if plan["exists"] else b""
    if hashlib.sha256(old).hexdigest() != plan["previous_hash"]:
        raise ValueError("Authorized key state changed during backup.")
    if plan["exists"]:
        fd = os.open(state / f"authorized-keys-{code}.bak", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as backup:
            backup.write(old)
    appended = old + (b"\n" if old and not old.endswith(b"\n") else b"") + plan["key"].encode() + b"\n"
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as replacement:
        replacement.write(appended)
    os.replace(replacement.name, target)
    if target.read_bytes() != appended:
        raise ValueError("The written key could not be verified.")
    return {"status": "verified", "fingerprint": plan["fingerprint"], "host": "127.0.0.1",
            "port": PORT, "user": home.owner()}
