"""Kernel denial of direct Cloud traffic to this computer, and its zero-byte exposure test."""
import ctypes
import ipaddress
import os
import re
import subprocess

NFT = "/usr/sbin/nft"
TABLES = ("hcm_cloud_a", "hcm_cloud_b")
BRIDGE = re.compile(r"br-[0-9a-f]{12}\Z")
ENVIRONMENT = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
# The largest TCP segment that cannot carry data: a 20 byte IPv4 header and a full TCP header.
EMPTY_SYN = 60
PROBE_SECONDS = 5
REPAIR = ("Keep Cloud stopped. Check that nftables is installed and that the kernel supports owned tables, "
          "then review the protected service in Checks.")


class BoundaryRefused(RuntimeError):
    """Direct Cloud traffic to this computer could not be proven denied."""


def bridge_name(network):
    name = "br-" + network[:12]
    if not BRIDGE.fullmatch(name) or not re.fullmatch(r"[0-9a-f]{64}", network):
        raise BoundaryRefused("The Cloud network identity is invalid. " + REPAIR)
    return name


def rules(table, bridge):
    """One complete policy. Traffic between Cloud and other computers never matches a drop."""
    if table not in TABLES or not BRIDGE.fullmatch(bridge):
        raise ValueError("Invalid Cloud boundary.")
    # One empty SYN from one held socket. Every later packet of that connection is denied.
    probe = (f'iifname "{bridge}" tcp flags & (fin | syn | rst | ack) == syn meta length <= {EMPTY_SYN} '
             'ip saddr . tcp sport . ip daddr . tcp dport @probe accept')
    return f"""table inet {table} {{
 flags owner;
 set probe {{ type ipv4_addr . inet_service . ipv4_addr . inet_service; flags timeout; }}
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
  iifname "{bridge}" oifname {{ "docker0", "br-*", "loopback0" }} drop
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
        # The JSON form omits table flags in supported nftables versions.
        try:
            done = subprocess.run([NFT, "-s", "list", "table", "inet", self.table], capture_output=True,
                                  timeout=10, check=True, env=ENVIRONMENT)
            text = done.stdout.decode("ascii")
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise BoundaryRefused("The Cloud boundary is missing. " + REPAIR) from error
        return re.sub(r"\n\s*elements = \{[^}]*\}", "", text)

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
            if self.observed() == self.expected:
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

    def close(self):
        if self.context:
            self.library.nft_ctx_free(self.context)
            self.context = None
