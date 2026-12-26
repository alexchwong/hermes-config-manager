"""Kernel denial of Cloud traffic to private addresses, and the WSL networking mode it relies on."""
import array
import ctypes
import ipaddress
import json
import os
import re
import select
import socket
import subprocess
import time

NFT = "/usr/sbin/nft"
WSLINFO = "/usr/bin/wslinfo"
IP = "/usr/sbin/ip"
TABLES = ("hcm_cloud_a", "hcm_cloud_b")
BRIDGE = re.compile(r"br-[0-9a-f]{12}\Z")
ENVIRONMENT = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
# The largest TCP segment that cannot carry data: a 20 byte IPv4 header and a full TCP header.
EMPTY_SYN = 60
PROBE_SECONDS = 5
# An approved server is renewed every five seconds. If the service stops, the kernel closes it.
REMOTE_SECONDS = 15
# Every range that is not the public internet. Cloud reaches these only through an approved server.
PRIVATE = ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
           "192.0.0.0/24", "192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/3")
PRODUCTS = ("ollama", "llama.cpp")
REPAIR = ("Keep Cloud stopped. Check that nftables is installed and that the kernel supports owned tables, "
          "then review the protected service in Checks.")


class BoundaryRefused(RuntimeError):
    """Direct Cloud traffic to this computer could not be proven denied."""


def network_mode():
    """None outside WSL2. Otherwise "nat", another mode WSL reports, or "unknown"."""
    if "wsl2" not in os.uname().release.lower():
        return None
    if os.path.lexists("/sys/class/net/loopback0"):
        return "mirrored"
    try:
        done = subprocess.run([WSLINFO, "--networking-mode"], capture_output=True, timeout=5, check=True, env=ENVIRONMENT)
        found = done.stdout.decode("ascii").strip().lower()
    except (OSError, ValueError, subprocess.SubprocessError):
        return "unknown"
    return found if re.fullmatch(r"[a-z]{2,20}", found) else "unknown"


def mode_refusal(mode):
    """Why Cloud and Windows model servers stay closed in this mode, or None."""
    if mode in {None, "nat"}:
        return None
    if mode == "unknown":
        return ("The WSL networking mode could not be read. Cloud and Windows model servers stay closed. Save your work, "
                "run wsl --update and wsl --shutdown in Windows PowerShell, then reopen Ubuntu.")
    return (f"WSL uses {mode} networking, which this version does not support. Cloud and Windows model servers stay closed. "
            "Remove the networkingMode line from .wslconfig in your Windows user folder, save your work, "
            "run wsl --shutdown in Windows PowerShell, then reopen Ubuntu.")


def private_address(value):
    """An address Cloud reaches only through an approved server. Loopback is always this computer."""
    address = ipaddress.IPv4Address(value)
    return not address.is_loopback and any(address in ipaddress.ip_network(block) for block in PRIVATE)


def bridge_name(network):
    name = "br-" + network[:12]
    if not BRIDGE.fullmatch(name) or not re.fullmatch(r"[0-9a-f]{64}", network):
        raise BoundaryRefused("The Cloud network identity is invalid. " + REPAIR)
    return name


def rules(table, bridge):
    """One complete policy. Cloud reaches public addresses and unexpired approved servers only."""
    if table not in TABLES or not BRIDGE.fullmatch(bridge):
        raise ValueError("Invalid Cloud boundary.")
    # One empty SYN from one held socket. Every later packet of that connection is denied.
    probe = (f'iifname "{bridge}" tcp flags & (fin | syn | rst | ack) == syn meta length <= {EMPTY_SYN} '
             'ip saddr . tcp sport . ip daddr . tcp dport @probe accept')
    return f"""table inet {table} {{
 flags owner;
 set probe {{ type ipv4_addr . inet_service . ipv4_addr . inet_service; flags timeout; }}
 set remote {{ type ipv4_addr . inet_service; flags timeout; }}
 chain arrive {{
  type filter hook prerouting priority -310; policy accept;
  {probe}
  iifname "{bridge}" fib daddr type {{ local, broadcast, multicast, anycast }} drop
 }}
 chain deliver {{
  type filter hook input priority -310; policy accept;
  {probe}
  iifname "{bridge}" drop
 }}
 chain pass {{
  type filter hook forward priority -310; policy accept;
  {probe}
  iifname "{bridge}" ip daddr . tcp dport @remote accept
  iifname "{bridge}" meta nfproto != ipv4 drop
  iifname "{bridge}" ip daddr {{ {", ".join(PRIVATE)} }} drop
 }}
}}
"""


def listed():
    # nft can print a listing twice when the ruleset changes while it reads. Text names tolerate that.
    try:
        done = subprocess.run([NFT, "list", "tables", "inet"], capture_output=True, timeout=10,
                              check=True, env=ENVIRONMENT)
        return set(re.findall(r"^table inet (\S+)$", done.stdout.decode("utf-8"), re.MULTILINE))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise BoundaryRefused("The kernel firewall could not be inspected. " + REPAIR) from error


def listing(table):
    """The table as nft prints it, without the values that change while it is in use."""
    # The JSON form omits table flags in supported nftables versions.
    try:
        done = subprocess.run([NFT, "-s", "list", "table", "inet", table], capture_output=True,
                              timeout=10, check=True, env=ENVIRONMENT)
        return done.stdout.decode("ascii")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise BoundaryRefused("The Cloud boundary is missing. " + REPAIR) from error


def structure(text):
    # nft names the owning process in a comment while that process runs.
    text = re.sub(r"[ \t]*# progname [^\n]*", "", text)
    return re.sub(r"\n\s*elements = \{[^}]*\}", "", text)


def permitted(text):
    """The approved servers the kernel currently admits."""
    found = re.search(r"set remote \{(?:(?!\n\t\}).)*?elements = \{([^}]*)\}", text, re.DOTALL)
    return {(address, int(port)) for address, port in
            re.findall(r"(\d+\.\d+\.\d+\.\d+) \. (\d+)", found[1])} if found else set()


def sockets():
    found = set()
    for name in os.listdir("/proc/self/fd"):
        try:
            if os.readlink("/proc/self/fd/" + name).startswith("socket:"):
                found.add(int(name))
        except OSError:
            continue
    return found


class Boundary:
    """A table that only this socket can change. The kernel keeps it until the last copy of fd closes."""

    def __init__(self, network):
        self.bridge = bridge_name(network)
        free = [name for name in TABLES if name not in listed()]
        if not free:
            raise BoundaryRefused("Two Cloud boundaries already exist. " + REPAIR)
        self.table = free[0]
        self.context = None
        self.remote = {}
        try:
            self.library = ctypes.CDLL("libnftables.so.1")
        except OSError as error:
            raise BoundaryRefused("The nftables library is missing. " + REPAIR) from error
        self.library.nft_ctx_new.restype = ctypes.c_void_p
        self.library.nft_ctx_new.argtypes = [ctypes.c_uint32]
        self.library.nft_ctx_free.argtypes = [ctypes.c_void_p]
        self.library.nft_ctx_buffer_error.argtypes = [ctypes.c_void_p]
        self.library.nft_run_cmd_from_buffer.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        before = sockets()
        self.context = self.library.nft_ctx_new(0)
        opened = sockets() - before
        try:
            if not self.context or len(opened) != 1:
                raise BoundaryRefused("The firewall connection could not be identified. " + REPAIR)
            self.fd = opened.pop()
            self.library.nft_ctx_buffer_error(self.context)
            self.run(rules(self.table, self.bridge))
            self.expected = self.settled()
        except BaseException:
            self.close()
            raise

    def run(self, text):
        if not self.context or self.library.nft_run_cmd_from_buffer(self.context, text.encode("ascii")):
            raise BoundaryRefused("The kernel refused the Cloud boundary. " + REPAIR)

    def observed(self):
        return structure(listing(self.table))

    def settled(self):
        """Two equal readings, so a listing interrupted by another firewall change is never recorded."""
        found = self.observed()
        for _ in range(5):
            again = self.observed()
            if again == found and re.search(r"^\s*flags owner\b", found, re.MULTILINE):
                return found
            found = again
        raise BoundaryRefused("The Cloud boundary could not be verified. " + REPAIR)

    def check(self):
        for _ in range(3):
            text = listing(self.table)
            # An expired server is only unavailable. One that was never approved is possible exposure.
            if structure(text) == self.expected and permitted(text) <= self.remote.keys():
                return
        raise BoundaryRefused("The Cloud boundary changed. " + REPAIR)

    def element(self, source, port, destination, target):
        values = [ipaddress.IPv4Address(source), ipaddress.IPv4Address(destination)]
        if any(type(number) is not int or not 0 < number < 65536 for number in (port, target)):
            raise ValueError("Invalid exposure test.")
        return f"{values[0]} . {port} . {values[1]} . {target}"

    def allow(self, *connection):
        """Admit one empty SYN. The caller holds the source port, and the kernel expires the entry."""
        self.run(f"add element inet {self.table} probe {{ {self.element(*connection)} timeout {PROBE_SECONDS}s }}\n")

    def withdraw(self):
        self.run(f"flush set inet {self.table} probe\n")

    def permit(self, servers, keep=()):
        """Open or renew servers in one step. Those in keep only live out their remaining time. All others close now."""
        now = time.monotonic()
        ends = {server: end for server, end in self.remote.items() if server in keep and end - now > .1}
        ends.update((server, now + REMOTE_SECONDS) for server in servers)
        values = []
        for (address, port), end in sorted(ends.items()):
            if type(port) is not int or not 0 < port < 65536:
                raise ValueError("Invalid approved server.")
            values.append(f"{ipaddress.IPv4Address(address)} . {port} timeout {int((end - now) * 1000)}ms")
        text = f"flush set inet {self.table} remote\n"
        if values:
            text += f"add element inet {self.table} remote {{ {', '.join(values)} }}\n"
        # Widen the record before the kernel admits a server, and narrow it only afterwards.
        self.remote = {**self.remote, **ends}
        self.run(text)
        self.remote = ends

    def close(self):
        if self.context:
            self.library.nft_ctx_free(self.context)
            self.context = None


def notify(message, fds=()):
    """Send one message to systemd, with descriptors for its store."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        raise BoundaryRefused("The service manager is unavailable. " + REPAIR)
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as manager:
        manager.connect("\0" + address[1:] if address.startswith("@") else address)
        attached = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))] if fds else []
        manager.sendmsg([message.encode("ascii")], attached)


def settle_notifications():
    """Wait until systemd has handled every earlier message."""
    reading, writing = os.pipe2(os.O_CLOEXEC)
    try:
        notify("BARRIER=1", [writing])
        os.close(writing)
        writing = None
        # systemd closes its copy once it reaches this message, which ends the pipe.
        if not select.select([reading], [], [], 10)[0]:
            raise BoundaryRefused("The service manager did not answer. " + REPAIR)
    finally:
        for item in (reading, writing):
            if item is not None:
                os.close(item)


def inherited():
    """Tables that systemd kept from an earlier run of this service."""
    if os.environ.pop("LISTEN_PID", None) != str(os.getpid()):
        return {}
    count, names = int(os.environ.pop("LISTEN_FDS", "0")), os.environ.pop("LISTEN_FDNAMES", "").split(":")
    found = {}
    for offset in range(count):
        os.set_inheritable(3 + offset, False)
        found.setdefault(names[offset] if offset < len(names) else "", []).append(3 + offset)
    return found


def stored_count(service):
    try:
        done = subprocess.run(["/usr/bin/systemctl", "show", service, "-p", "NFileDescriptorStore",
                               "-p", "FileDescriptorStorePreserve"], capture_output=True, timeout=10, check=True, env=ENVIRONMENT)
        found = dict(line.split("=", 1) for line in done.stdout.decode("ascii").splitlines())
        if found["FileDescriptorStorePreserve"] == "yes":
            return int(found["NFileDescriptorStore"])
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    raise BoundaryRefused("Ubuntu's service manager cannot keep the Cloud boundary. " + REPAIR)


def release(stored, name):
    """Drop one kept table. Its last descriptor closes when systemd and this process let go."""
    notify(f"FDSTOREREMOVE=1\nFDNAME={name}")
    settle_notifications()
    for fd in stored.pop(name):
        os.close(fd)


def establish(network, stored, service):
    """Add and store a complete table before releasing an earlier one, so Cloud is never uncovered."""
    bridge = bridge_name(network)
    for name in stored.keys() - listed():
        release(stored, name)
    if set(TABLES) <= stored.keys():
        # A restart was interrupted between storing the new table and releasing the old one. Both are complete.
        release(stored, next((name for name in TABLES if f'"{bridge}"' not in listing(name)), TABLES[0]))
    boundary = Boundary(network)
    try:
        notify(f"FDSTORE=1\nFDNAME={boundary.table}\nFDPOLL=0", [boundary.fd])
        settle_notifications()
        if stored_count(service) < 1 + sum(name in TABLES for name in stored):
            raise BoundaryRefused("Ubuntu's service manager did not keep the Cloud boundary. " + REPAIR)
        for name in [name for name in stored if name != boundary.table]:
            release(stored, name)
        boundary.check()
    except BaseException:
        try:
            notify(f"FDSTOREREMOVE=1\nFDNAME={boundary.table}")
        except (OSError, BoundaryRefused):
            pass
        boundary.close()
        raise
    return boundary


def verify_stored(record, network):
    """Prove from another process that a stopped service left complete protection and no approved server."""
    if (not isinstance(record, dict) or set(record) != {"table", "bridge", "rules"} or record["table"] not in TABLES
            or record["bridge"] != bridge_name(network) or f'"{record["bridge"]}"' not in record["rules"]):
        raise BoundaryRefused("The stored Cloud boundary could not be identified. " + REPAIR)
    for _ in range(3):
        text = listing(record["table"])
        if structure(text) == record["rules"] and "elements" not in text:
            return
    raise BoundaryRefused("The stored Cloud boundary is incomplete. " + REPAIR)


# Runs outside the service, which cannot send to the network. It asks each approved server for its front page,
# without a key, prompt or chat data, follows no redirect and reads a short reply. Only Ollama's fixed sentence
# or llama.cpp's own name in the Server header counts. A refusal for a missing key still carries that name.
PRODUCT_TEST = r"""
import json, os, socket, sys, threading, time
servers = json.load(sys.stdin); deadline = time.monotonic() + 2; found = ["silent"] * len(servers)
def product(reply, ended):
    head, complete, body = reply.partition(b"\r\n\r\n")
    if not complete: return "other" if ended or len(reply) >= 16384 else None
    first, *lines = head.decode("latin-1").split("\r\n")
    if not first.startswith("HTTP/1."): return "other"
    headers = [(name.strip().lower(), value.strip()) for name, _, value in (line.partition(":") for line in lines)]
    if [value for name, value in headers if name == "server"] == ["llama.cpp"]: return "llama.cpp"
    size = [value for name, value in headers if name == "content-length"]
    if first.split(" ")[1:2] != ["200"] or size not in ([], ["17"]): return "other"
    if not ended and len(body) < 17: return None
    return "ollama" if body == b"Ollama is running" else "other"
def ask(index, address, port):
    reply = b""
    try:
        with socket.create_connection((address, port), timeout=max(.1, deadline - time.monotonic())) as sock:
            sock.sendall(f"GET / HTTP/1.1\r\nHost: {address}:{port}\r\nAccept: */*\r\nConnection: close\r\n\r\n".encode())
            verdict = None
            while verdict is None:
                sock.settimeout(max(.01, deadline - time.monotonic()))
                data = sock.recv(4096)
                reply += data
                verdict = product(reply, not data) if reply else "silent"
            found[index] = verdict
    except OSError: pass
threads = [threading.Thread(target=ask, args=(index, *server), daemon=True) for index, server in enumerate(servers)]
for thread in threads: thread.start()
for thread in threads: thread.join(max(0, deadline - time.monotonic()))
print(json.dumps([[*server, verdict] for server, verdict in zip(servers, found)]), flush=True)
os._exit(0)
"""


# Runs on Cloud's own network as the agent's user. It holds its source ports before the service admits
# one empty packet from each. The rest of the handshake is denied, so no server accepts a connection.
EXPOSURE_TEST = r"""
import errno, json, select, socket, sys, time
targets = json.loads(sys.argv[1]); held = []; poll = select.poll(); found = [None] * len(targets)
route = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); route.connect(tuple(targets[0])); source = route.getsockname()[0]
for index, target in enumerate(targets):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM | socket.SOCK_NONBLOCK); sock.bind((source, 0)); held.append(sock)
print(json.dumps([source, [sock.getsockname()[1] for sock in held]]), flush=True)
if sys.stdin.readline() != "go\n": raise SystemExit(1)
deadline = time.monotonic() + 2.5
for index, sock in enumerate(held):
    code = sock.connect_ex(tuple(targets[index]))
    if code == errno.ECONNREFUSED: found[index] = "refused"
    elif code == errno.EINPROGRESS: poll.register(sock, select.POLLOUT)
    else: found[index] = "failed"
while None in found and (left := deadline - time.monotonic()) > 0:
    for number, _ in poll.poll(left * 1000):
        index = next(i for i, sock in enumerate(held) if sock.fileno() == number); poll.unregister(number)
        code = held[index].getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
        found[index] = {0: "answered", errno.ECONNREFUSED: "refused"}.get(code, "failed")
print(json.dumps([item or "silent" for item in found]), flush=True)
"""


def windows_gateway():
    """In NAT mode the default route always ends at Windows."""
    try:
        done = subprocess.run([IP, "-j", "-4", "route", "show", "default"], capture_output=True, timeout=5,
                              check=True, env=ENVIRONMENT)
        found, = json.loads(done.stdout)
        return str(ipaddress.IPv4Address(found["gateway"]))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        raise BoundaryRefused("The WSL gateway could not be identified. " + REPAIR) from error


def one_shot(code, value, timeout):
    """Run fixed code as a temporary unprivileged unit with its own deadline."""
    settings = ("DynamicUser=yes", "NoNewPrivileges=yes", "CapabilityBoundingSet=", "ProtectSystem=strict", "ProtectHome=yes",
                "PrivateDevices=yes", "RestrictAddressFamilies=AF_INET", f"RuntimeMaxSec={timeout}")
    done = subprocess.run(["/usr/bin/systemd-run", "--quiet", "--collect", "--wait", "--pipe",
                           *(item for setting in settings for item in ("--property", setting)),
                           "/usr/bin/python3", "-I", "-c", code], input=json.dumps(value).encode(),
                          capture_output=True, timeout=timeout + 2, check=True, env=ENVIRONMENT)
    if len(done.stdout) > 65536:
        raise ValueError("Unexpected output.")
    return json.loads(done.stdout)


def route(address):
    """Where the kernel sends it: "own" for this Ubuntu, "windows" through the WSL gateway, or "direct"."""
    def query(*arguments):
        done = subprocess.run([IP, "-j", "-4", "route", *arguments], capture_output=True, timeout=5, check=True, env=ENVIRONMENT)
        return json.loads(done.stdout)

    try:
        address = str(ipaddress.IPv4Address(address))
        found, = query("get", address)
        device = found["dev"]
        if found.get("type", "unicast") != "unicast" or device == "lo":
            return "own"
        bridge = os.path.join("/sys/class/net", device, "brif")
        if os.path.isdir(bridge) and not any(os.path.exists(os.path.join("/sys/class/net", port, "device"))
                                             for port in os.listdir(bridge)):
            return "own"  # A bridge without a physical adapter ends on this computer.
        if network_mode() is None:
            return "direct"
        default, = query("show", "default")
        if device != default["dev"]:
            return "direct"
        return "windows" if default["gateway"] in (address, found.get("gateway")) else "unknown"
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return "unknown"


def recognise(servers):
    """Map each approved server to "ollama", "llama.cpp", "other" or "silent". Only the first two may open."""
    servers, found = sorted(servers), {}
    if servers:
        try:
            for address, port, verdict in one_shot(PRODUCT_TEST, servers, 3):
                if (address, port) in servers and verdict in {*PRODUCTS, "other"}:
                    found[address, port] = verdict
        except (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError):
            pass
    return {server: found.get(server, "silent") for server in servers}
