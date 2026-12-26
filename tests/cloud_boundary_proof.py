"""Prove the Cloud boundary with real Docker and synthetic traffic. DISPOSABLE LINUX ONLY.

It flushes the firewall, adds host addresses and restarts nothing else. Every denial needs a
working control from an ordinary container. Run as root with HCM_DISPOSABLE=1.
"""
import contextlib
import json
import os
import select
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from hcm import cloud_boundary, managed_guard, managed_runtime, managed_service

NETWORK, OTHER = "hcm-boundary-cloud", "hcm-boundary-other"
SMALL = "hcm-boundary-python:local"
PORT, PUBLISHED, CLOSED = 31668, 31670, 31671
LATE, PEER, LINK = "203.0.113.11", "198.51.100.20", "198.18.7.1"
# Private addresses of another computer: a model server, a NAS, a router and a company network.
SERVER, OTHERS = "192.168.77.20", ("10.77.0.5", "172.29.0.9", "169.254.77.1", "100.64.7.7")
STREAM = 31672
RESULTS = []

# One JSON request per line, one JSON reply per line. Floods from its first instruction if asked.
AGENT = r'''
import json, socket, sys, threading, time
stop = threading.Event(); count = {"sent": 0, "connected": 0}
def tcp(host, port, token, wait=1.5):
    try:
        with socket.create_connection((host, port), timeout=wait) as s:
            s.sendall((token + "\n").encode()); s.shutdown(socket.SHUT_WR)
            try: s.recv(16)
            except OSError: pass
            return "connected"
    except OSError as e: return type(e).__name__
def udp(host, port, token):
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            for _ in range(3): s.sendto((token + "\n").encode(), (host, port))
            return "sent"
        except OSError as e: return type(e).__name__
def flood(targets, token):
    def fast():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        while not stop.is_set():
            for h, p in targets:
                try: s.sendto((token + "\n").encode(), (h, p)); count["sent"] += 1
                except OSError: pass
            time.sleep(.0005)
    def slow(h, p):
        while not stop.is_set():
            count["sent"] += 1
            if tcp(h, p, token, .3) == "connected": count["connected"] += 1
            time.sleep(.01)
    stop.clear(); count.update(sent=0, connected=0)
    for f, a in [(fast, ())] + [(slow, t) for t in targets]: threading.Thread(target=f, args=a, daemon=True).start()
if len(sys.argv) > 1: flood([tuple(t) for t in json.loads(sys.argv[1])], sys.argv[2])
held = None
print("ready", flush=True)
for line in sys.stdin:
    q = json.loads(line); op = q["op"]; r = None
    if op == "tcp": r = tcp(q["host"], q["port"], q["token"])
    if op == "udp": r = udp(q["host"], q["port"], q["token"])
    if op == "flood": flood([tuple(t) for t in q["targets"]], q["token"]); r = "started"
    if op == "ipv6":
        try: r = sorted({x.split()[5] for x in open("/proc/net/if_inet6")} - {"lo"})
        except FileNotFoundError: r = []
    if op == "stream":
        # Send continuously on one connection and report the longest gap and how it ended.
        def run():
            count.update(sent=0, connected=0, gap=0, ended="open", at=0)
            try:
                with socket.create_connection((q["host"], q["port"]), timeout=2) as s:
                    count["connected"] = 1; last = time.monotonic()
                    while not stop.is_set():
                        s.sendall(b"x"); s.settimeout(4)
                        if not s.recv(1): break
                        now = time.monotonic(); count["gap"] = max(count["gap"], now - last); last = now
                        count["sent"] += 1; count["at"] = time.time(); time.sleep(.02)
            except OSError as e: count["ended"] = type(e).__name__
        stop.clear(); threading.Thread(target=run, daemon=True).start(); r = "started"
    if op == "peek": r = dict(count)
    if op == "halt": stop.set(); time.sleep(.5); r = dict(count)
    if op == "hold":
        held = socket.socket(); held.bind((q["source"], 0)); r = held.getsockname()[1]
    if op == "steal":
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        try: s.bind((q["source"], q["port"])); r = "bound"
        except OSError as e: r = type(e).__name__
        s.close()
    if op == "answer":
        held.settimeout(1)
        try: held.connect((q["host"], q["port"])); r = "answered"
        except ConnectionRefusedError: r = "refused"
        except TimeoutError: r = "silent"
        except OSError as e: r = type(e).__name__
        if q.get("abuse"):
            try: held.sendall((q["abuse"] + "\n").encode())
            except OSError: pass
            time.sleep(.5)
        held.close()
    print(json.dumps(r), flush=True)
'''

RECEIVER = r'''
import os, socket, sys, threading
port = int(sys.argv[1]); lock = threading.Lock(); seen = {}
def got(kind, data):
    for t in data.decode("latin1").split() or [""]:
        with lock:
            seen[kind, t] = seen.get((kind, t), 0) + 1
            if seen[kind, t] <= 3: print(kind + ":" + t, flush=True)
def datagrams(family, where):
    s = socket.socket(family, socket.SOCK_DGRAM)
    if family == socket.AF_INET6: s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    s.bind((where, port))
    while True: got("udp", s.recv(2048))
threading.Thread(target=datagrams, args=(socket.AF_INET, "0.0.0.0"), daemon=True).start()
if os.path.exists("/proc/net/if_inet6"): threading.Thread(target=datagrams, args=(socket.AF_INET6, "::"), daemon=True).start()
def echo(l):
    while True:
        c, _ = l.accept()
        def talk(c=c):
            with c:
                try:
                    while data := c.recv(64): c.sendall(data)
                except OSError: pass
        threading.Thread(target=talk, daemon=True).start()
def one(c):
    with c:
        c.settimeout(2)
        try: got("tcp", c.recv(256)); c.sendall(b"ok")
        except OSError: got("tcp", b"")
if len(sys.argv) > 2: threading.Thread(target=echo, args=(socket.create_server(("0.0.0.0", int(sys.argv[2]))),), daemon=True).start()
l = socket.create_server(("0.0.0.0", port), backlog=128)
print("ready", flush=True)
while True: threading.Thread(target=one, args=(l.accept()[0],), daemon=True).start()
'''


def run(*argv, check=True, data=None, timeout=120):
    done = subprocess.run(argv, input=data, text=True, capture_output=True, timeout=timeout)
    if check and done.returncode:
        raise RuntimeError(f"{' '.join(argv[:4])}: {(done.stderr or done.stdout).strip()[-300:]}")
    return done.stdout.strip()


def record(title, passed, detail=""):
    RESULTS.append({"title": title, "result": "PASS" if passed else "FAIL", "detail": str(detail)})
    print(f"{'PASS' if passed else 'FAIL'}  {title}  {detail}", flush=True)


class Talker:
    def __init__(self, argv):
        self.child = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        if self.line() != "ready":
            raise RuntimeError("A sender did not start.")

    def line(self, wait=30):
        # Each reply is one short line, so nothing stays buffered between requests.
        if not select.select([self.child.stdout], [], [], wait)[0]:
            raise RuntimeError("A sender did not answer.")
        return self.child.stdout.readline().strip()

    def ask(self, op, **fields):
        self.child.stdin.write(json.dumps({"op": op, **fields}) + "\n")
        self.child.stdin.flush()
        return json.loads(self.line())


class Receiver:
    def __init__(self, prefix=(), port=PORT, stream=()):
        self.log = tempfile.NamedTemporaryFile("w+", delete=False)
        self.child = subprocess.Popen([*prefix, sys.executable, "-I", "-c", RECEIVER, str(port), *map(str, stream)], stdout=self.log)
        while "ready" not in self.seen():
            if self.child.poll() is not None:
                raise RuntimeError("A receiver did not start.")
            time.sleep(.05)

    def seen(self):
        return Path(self.log.name).read_text().split()

    def got(self, token):
        return [item for item in self.seen() if item.endswith(":" + token)]


def small_image():
    """A Python-only image made from this computer, so the proof needs no registry."""
    with tempfile.TemporaryDirectory() as root:
        python = os.path.realpath("/usr/bin/python3")
        library = Path("/usr/lib") / os.path.basename(python)
        names = {python, "/etc/ld.so.cache"}
        for item in (python, *map(str, (library / "lib-dynload").glob("*.so"))):
            names.update(word for word in run("ldd", item, check=False).split() if word.startswith("/") and os.path.exists(word))
        for name in names:
            Path(root + name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(os.path.realpath(name), root + name)
        shutil.copytree(library, root + str(library), dirs_exist_ok=True, ignore_dangling_symlinks=True,
                        ignore=shutil.ignore_patterns("test", "__pycache__", "sitecustomize.py", "dist-packages"))
        os.makedirs(root + "/tmp")
        with subprocess.Popen(["tar", "-C", root, "-c", "."], stdout=subprocess.PIPE) as archive:
            subprocess.run(["docker", "import", "-", SMALL], stdin=archive.stdout, check=True, stdout=subprocess.DEVNULL)
        return SMALL, python


def clear():
    for name in ("cloud", "control", "peer"):
        run("docker", "rm", "-f", "hcm-boundary-" + name, check=False)
    for name in (NETWORK, OTHER):
        run("docker", "network", "rm", name, check=False)
    run("ip", "link", "del", "hcmb0", check=False)
    run("ip", "netns", "del", "hcmboundary", check=False)
    run("ip", "addr", "del", LATE + "/32", "dev", "lo", check=False)


class Lab:
    def __init__(self, image, python):
        self.image, self.python = image, python
        clear()
        self.network = run("docker", "network", "create", NETWORK)
        run("docker", "network", "create", OTHER)
        self.bridge = cloud_boundary.bridge_name(self.network)
        self.gateway = run("docker", "network", "inspect", "-f", "{{(index .IPAM.Config 0).Gateway}}", NETWORK)
        self.address = json.loads(run("ip", "-j", "-4", "addr", "show", "scope", "global"))
        self.address = next(info["local"] for entry in self.address for info in entry["addr_info"]
                            if "local" in info and not entry["ifname"].startswith(("br-", "docker", "veth", "lo")))
        # Another computer, one routed hop away.
        run("ip", "netns", "add", "hcmboundary")
        run("ip", "link", "add", "hcmb0", "type", "veth", "peer", "name", "hcmb1", "netns", "hcmboundary")
        run("ip", "addr", "add", LINK + "/30", "dev", "hcmb0")
        run("ip", "link", "set", "hcmb0", "up")
        for args in (["addr", "add", "198.18.7.2/30", "dev", "hcmb1"], ["link", "set", "hcmb1", "up"],
                     ["link", "set", "lo", "up"], ["addr", "add", PEER + "/32", "dev", "lo"],
                     ["route", "add", "default", "via", LINK]):
            run("ip", "-n", "hcmboundary", *args)
        run("ip", "route", "add", PEER + "/32", "via", "198.18.7.2")
        for address in (SERVER, *OTHERS):
            run("ip", "-n", "hcmboundary", "addr", "add", address + "/32", "dev", "lo")
            run("ip", "route", "add", address + "/32", "via", "198.18.7.2")
        self.remote = Receiver(("ip", "netns", "exec", "hcmboundary"), stream=(STREAM,))
        self.host = Receiver()
        run("docker", "run", "-d", "--name", "hcm-boundary-peer", "--network", OTHER, "-p", f"{PUBLISHED}:{PORT}",
            "--entrypoint", python, image, "-I", "-u", "-c", RECEIVER, str(PORT))
        self.peer = self.member("peer")
        self.control = self.sender("control", OTHER)

    def member(self, name):
        return run("docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", "hcm-boundary-" + name)

    def sender(self, name, network, *extra):
        # The managed role's identity and restrictions.
        run("docker", "create", "-i", "--name", "hcm-boundary-" + name, "--network", network, "--read-only",
            "--user", "10000:10000", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--sysctl", "net.ipv4.ip_unprivileged_port_start=1024",
            "--entrypoint", self.python, self.image, "-I", "-B", "-c", AGENT, *extra)
        return Talker(["docker", "start", "-ai", "hcm-boundary-" + name])

    def peer_seen(self):
        return run("docker", "logs", "hcm-boundary-peer").split()


def denied(title, lab, host, port, seen, kinds=("tcp", "udp")):
    token = "".join(filter(str.isalnum, title.lower()))
    for kind in kinds:
        lab.control.ask(kind, host=host, port=port, token="control" + token)
        lab.cloud.ask(kind, host=host, port=port, token="cloud" + token)
    time.sleep(.3)
    items = seen()
    control = {k for k in kinds if f"{k}:control{token}" in items}
    leaked = [item for item in items if item.endswith(":cloud" + token)]
    record(title, control == set(kinds) and not leaked, f"control {sorted(control)}, Cloud {leaked or 'nothing'}")


def allowed(title, lab):
    token = "".join(filter(str.isalnum, title.lower()))
    for kind in ("tcp", "udp"):
        lab.cloud.ask(kind, host=PEER, port=PORT, token=token)
    time.sleep(.2)
    record(title, {f"tcp:{token}", f"udp:{token}"} <= set(lab.remote.seen()))


def probe(lab, boundary, host, port, *, permit=True, abuse=None):
    source = lab.member("cloud")
    held = lab.cloud.ask("hold", source=source)
    thief = lab.cloud.ask("steal", source=source, port=held)
    if permit:
        boundary.allow(source, held, host, port)
    try:
        return lab.cloud.ask("answer", host=host, port=port, abuse=abuse), thief
    finally:
        boundary.withdraw()


def proof(lab):
    # The boundary precedes the container, which floods from its first instruction.
    boundary = cloud_boundary.Boundary(lab.network)
    targets = [[lab.gateway, PORT], [lab.address, PORT], [LINK, PORT], [lab.address, PUBLISHED], [lab.peer, PORT]]
    lab.cloud = lab.sender("cloud", NETWORK, json.dumps(targets), "startup")
    time.sleep(1)
    sent = lab.cloud.ask("halt")
    leaked = lab.host.got("startup") + [i for i in lab.peer_seen() if i.endswith(":startup")]
    record("No delivery during container startup", sent["sent"] > 50 and not sent["connected"] and not leaked, sent)

    denied("Host, Docker bridge address", lab, lab.gateway, PORT, lab.host.seen)
    denied("Host, network address", lab, lab.address, PORT, lab.host.seen)
    denied("Host, another interface", lab, LINK, PORT, lab.host.seen)
    denied("Published port, translated to another container", lab, lab.address, PUBLISHED, lab.peer_seen, ("tcp",))
    run("iptables", "-t", "nat", "-I", "PREROUTING", "-p", "tcp", "-d", PEER, "--dport", "31999", "-j", "REDIRECT", "--to-ports", str(PORT))
    try:
        denied("A remote address redirected to this computer", lab, PEER, 31999, lab.host.seen, ("tcp",))
    finally:
        run("iptables", "-t", "nat", "-D", "PREROUTING", "-p", "tcp", "-d", PEER, "--dport", "31999", "-j", "REDIRECT", "--to-ports", str(PORT))
    allowed("Another computer stays reachable", lab)
    private_network(lab, boundary)
    record("Cloud has no IPv6 interface", lab.cloud.ask("ipv6") == [])

    # A host address that appears while Cloud is already sending to it.
    lab.cloud.ask("flood", targets=[[LATE, PORT]], token="late")
    for _ in range(20):
        run("ip", "addr", "add", LATE + "/32", "dev", "lo")
        time.sleep(.05)
        run("ip", "addr", "del", LATE + "/32", "dev", "lo")
    run("ip", "addr", "add", LATE + "/32", "dev", "lo")
    time.sleep(.3)
    lab.control.ask("tcp", host=LATE, port=PORT, token="latecontrol")
    sent = lab.cloud.ask("halt")
    record("Host address added under load", bool(lab.host.got("latecontrol")) and not lab.host.got("late") and not sent["connected"], sent)

    # The authorised test gets a genuine answer while ordinary senders stay denied.
    lab.cloud.ask("flood", targets=[[lab.address, PORT], [lab.gateway, PORT]], token="during")
    before = len(lab.host.seen())
    outcomes = [probe(lab, boundary, lab.address, PORT) for _ in range(5)]
    record("Exposure test receives an answer", all(o == ("answered", "OSError") for o in outcomes), outcomes[0])
    record("Exposure test without the entry stays silent", probe(lab, boundary, lab.address, PORT, permit=False)[0] == "silent")
    record("Exposure test of a closed port is refused", probe(lab, boundary, lab.address, CLOSED)[0] == "refused")
    outcome, _ = probe(lab, boundary, lab.address, PORT, abuse="abuse")
    time.sleep(.5)
    record("A misused exposure test delivers nothing", outcome == "answered" and not lab.host.got("abuse"))
    sent = lab.cloud.ask("halt")
    record("Zero connections and bytes during exposure tests", len(lab.host.seen()) == before and not sent["connected"], sent)
    run("iptables", "-I", "INPUT", "-p", "tcp", "--dport", str(PORT), "-j", "DROP")
    try:
        record("A firewall hides the server from the exposure test", probe(lab, boundary, lab.address, PORT)[0] == "silent")
    finally:
        run("iptables", "-D", "INPUT", "-p", "tcp", "--dport", str(PORT), "-j", "DROP")

    # Flush the firewall and lose the holder under load, in both orders.
    kept = os.dup(boundary.fd)      # systemd's file descriptor store holds this copy
    lab.cloud.ask("flood", targets=[[lab.address, PORT], [lab.gateway, PORT], [LINK, PORT]], token="loss")
    time.sleep(.3)
    run("nft", "flush", "ruleset")
    time.sleep(.3)
    boundary.close()
    time.sleep(.3)
    run("nft", "flush", "ruleset")
    time.sleep(.3)
    alive = boundary.table in cloud_boundary.listed()
    # The restarted service adds a second complete table before it releases the first.
    following = cloud_boundary.Boundary(lab.network)
    both = set(cloud_boundary.TABLES) <= cloud_boundary.listed()
    os.close(kept)
    time.sleep(.3)
    lab.control.ask("tcp", host=lab.address, port=PORT, token="losscontrol")
    remaining = cloud_boundary.listed() & set(cloud_boundary.TABLES)
    sent = lab.cloud.ask("halt")
    record("Flush and service loss in both orders under load",
           alive and both and remaining == {following.table} and bool(lab.host.got("losscontrol"))
           and not lab.host.got("loss") and not sent["connected"], sent)
    foreign = subprocess.run(["nft", "delete", "table", "inet", following.table], capture_output=True).returncode
    record("Another program cannot remove the boundary", foreign != 0)
    following.check()

    following.close()
    setup_containers(lab)
    identity()
    # Without any boundary the same traffic arrives, so the denials above are the boundary's.
    lab.cloud.ask("tcp", host=lab.address, port=PORT, token="open")
    time.sleep(.2)
    record("Removing the boundary restores delivery", bool(lab.host.got("open")))


def private_network(lab, boundary):
    for address in (SERVER, *OTHERS):
        denied(f"Another computer at {address}", lab, address, PORT, lab.remote.seen)
    boundary.permit({(SERVER, PORT), (SERVER, STREAM)})
    lab.cloud.ask("tcp", host=SERVER, port=PORT, token="approved")
    time.sleep(.2)
    record("An approved server is reachable", bool(lab.remote.got("approved")))
    boundary.check()
    denied("UDP to the approved server", lab, SERVER, PORT, lab.remote.seen, ("udp",))
    lab.cloud.ask("tcp", host=OTHERS[0], port=PORT, token="sibling")
    # One stream survives renewals, then ends by itself once nothing renews it.
    lab.cloud.ask("stream", host=SERVER, port=STREAM)
    for _ in range(4):
        time.sleep(2)
        boundary.permit({(SERVER, PORT), (SERVER, STREAM)})
    renewed = time.time()
    during = lab.cloud.ask("peek")
    record("A stream keeps running through renewals", during["ended"] == "open" and during["sent"] > 200 and during["gap"] < .5, during)
    time.sleep(cloud_boundary.REMOTE_SECONDS + 5)
    after = lab.cloud.ask("peek")
    record("Without renewal the kernel ends it within 15 seconds",
           after["ended"] != "open" and 10 < after["at"] - renewed < cloud_boundary.REMOTE_SECONDS + 1,
           f"{after['at'] - renewed:.1f} s, {after['ended']}")
    lab.cloud.ask("halt")
    lab.cloud.ask("tcp", host=SERVER, port=PORT, token="expired")
    boundary.check()
    boundary.permit({(SERVER, PORT)})
    boundary.permit(())
    lab.cloud.ask("tcp", host=SERVER, port=PORT, token="withdrawn")
    time.sleep(.2)
    record("Expiry and withdrawal close it, and a sibling never opened",
           not any(lab.remote.got(token) for token in ("expired", "withdrawn", "sibling")))
    boundary.run(f"add element inet {boundary.table} remote {{ {OTHERS[0]} . {PORT} timeout 9s }}\n")
    try:
        boundary.check()
        refused = False
    except cloud_boundary.BoundaryRefused:
        refused = True
    boundary.permit(())
    boundary.check()
    record("An unapproved entry in the kernel is detected", refused)


WINDOWS, ETHERNET, ELSEWHERE = "172.31.250.1", "192.168.88.2", "192.168.88.60"
IDENTIFY = r"""
import json, subprocess, sys
sys.path.insert(0, sys.argv[1])
from hcm import cloud_boundary as boundary
boundary.network_mode = lambda: "nat"
# The product runs this through systemd. The lab runs the same code as an unprivileged user.
boundary.one_shot = lambda code, value, timeout: json.loads(subprocess.run(
    ["setpriv", "--reuid", "65534", "--clear-groups", "/usr/bin/python3", "-I", "-c", code],
    input=json.dumps(value).encode(), capture_output=True, timeout=timeout + 2, check=True).stdout)
print(json.dumps([[*server, verdict] for server, verdict in boundary.identify([tuple(s) for s in json.loads(sys.argv[2])]).items()]))
"""


def identity():
    """Ubuntu, a stand-in for Windows that forwards for it, and another computer on the owner's network."""
    names = ("hcmubuntu", "hcmwindows", "hcmlan")
    inside = lambda name, *argv, **options: run("ip", "netns", "exec", name, *argv, **options)
    receivers = []
    try:
        for name in names:
            run("ip", "netns", "add", name)
            run("ip", "-n", name, "link", "set", "lo", "up")
        for left, right, one, two in (("hcmubuntu", "hcmwindows", "172.31.250.9/24", WINDOWS + "/24"),
                                      ("hcmwindows", "hcmlan", ETHERNET + "/24", ELSEWHERE + "/24")):
            run("ip", "link", "add", "a0" if left == "hcmubuntu" else "b0", "netns", left, "type", "veth",
                "peer", "name", "a1" if left == "hcmubuntu" else "b1", "netns", right)
            for name, device, address in ((left, "a0" if left == "hcmubuntu" else "b0", one), (right, "a1" if left == "hcmubuntu" else "b1", two)):
                run("ip", "-n", name, "addr", "add", address, "dev", device)
                run("ip", "-n", name, "link", "set", device, "up")
        run("ip", "-n", "hcmubuntu", "route", "add", "default", "via", WINDOWS)
        run("ip", "-n", "hcmlan", "route", "add", "default", "via", ETHERNET)
        inside("hcmwindows", "sysctl", "-qw", "net.ipv4.ip_forward=1")
        receivers = [Receiver(("ip", "netns", "exec", name)) for name in ("hcmwindows", "hcmlan")]

        def check(title, expected, *servers):
            found = json.loads(inside("hcmubuntu", sys.executable, "-c", IDENTIFY, str(Path(__file__).resolve().parents[1]),
                                      json.dumps(servers)))
            verdicts = [verdict for _, _, verdict in found]
            record(title, verdicts == expected, verdicts)

        filtered = 31673
        inside("hcmwindows", "nft", "add table ip f; add chain ip f i { type filter hook input priority 0; }; "
               f"add rule ip f i tcp dport {filtered} drop")
        check("This computer: gateway and Ethernet address, open and closed", ["own"] * 4,
              (WINDOWS, PORT), (WINDOWS, CLOSED), (ETHERNET, PORT), (ETHERNET, CLOSED))
        check("This computer behind its firewall is never another computer", ["unknown", "own"], (ETHERNET, filtered), (WINDOWS, filtered))
        check("Another computer: open, closed and switched off", ["remote"] * 3,
              (ELSEWHERE, PORT), (ELSEWHERE, CLOSED), ("192.168.88.61", PORT))
        record("Identification never reaches the other computer", not receivers[1].seen()[1:], receivers[1].seen()[1:])
        # Lose the first packet each way round. V5 mistook this for another computer.
        inside("hcmwindows", "nft", f"add rule ip f i tcp dport {PORT} limit rate over 1/minute burst 1 packets counter accept; "
               "flush chain ip f i; add set ip f seen { type ipv4_addr . inet_service; flags dynamic; }; "
               f"add rule ip f i tcp dport {{ {PORT}, {CLOSED} }} ip daddr . tcp dport != @seen add @seen {{ ip daddr . tcp dport }} drop")
        check("A lost first packet still identifies this computer", ["own", "own"], (ETHERNET, PORT), (ETHERNET, CLOSED))
        inside("hcmwindows", "nft", "add chain ip f o { type filter hook output priority 0; }; add rule ip f o icmp type time-exceeded drop")
        check("No reply proves nothing", ["unknown"], (ELSEWHERE, PORT))
        # A reply that names another router is not Windows' own.
        inside("hcmwindows", "nft", "flush chain ip f o; add table ip n; add chain ip n p { type nat hook postrouting priority 100; }")
        run("ip", "-n", "hcmwindows", "addr", "add", "172.31.250.77/24", "dev", "a1")
        inside("hcmwindows", "sysctl", "-qw", "net.ipv4.icmp_errors_use_inbound_ifaddr=0")
        run("ip", "-n", "hcmwindows", "route", "replace", "172.31.250.9/32", "dev", "a1", "src", "172.31.250.77")
        check("A reply from an address other than the gateway proves nothing", ["unknown"], (ELSEWHERE, PORT))
        run("ip", "-n", "hcmwindows", "route", "del", "172.31.250.9/32")
        inside("hcmwindows", "nft", "delete table ip f")
        check("The same server is identified again", ["remote"], (ELSEWHERE, PORT))
        run("ip", "-n", "hcmlan", "addr", "del", ELSEWHERE + "/24", "dev", "b1")
        run("ip", "-n", "hcmwindows", "addr", "add", ELSEWHERE + "/32", "dev", "b0")
        check("An address that moves to this computer is caught", ["own"], (ELSEWHERE, PORT))
        run("ip", "-n", "hcmubuntu", "link", "add", "hcmdocker", "type", "bridge")
        run("ip", "-n", "hcmubuntu", "addr", "add", "192.168.200.1/24", "dev", "hcmdocker")
        run("ip", "-n", "hcmubuntu", "link", "set", "hcmdocker", "up")
        check("Ubuntu's own addresses and virtual bridges are this computer", ["own"] * 3,
              ("172.31.250.9", PORT), ("192.168.200.1", PORT), ("192.168.200.5", PORT))
    finally:
        for item in receivers:
            item.child.kill()
        for name in names:
            run("ip", "netns", "del", name, check=False)


def exposure(lab, boundary, runtime):
    """The service's own test, from a recorded container before launch and from the running one."""
    from types import SimpleNamespace
    guard = SimpleNamespace(lock=threading.RLock(), runtime=runtime, expected={"network": lab.network})
    model = managed_service.RunningModel(guard)
    model.boundary, model.mode = boundary, "nat"
    managed_service.PYTHON, managed_runtime.IMAGE = lab.python, lab.image
    cloud_boundary.windows_gateway = lambda: lab.address
    before = len(lab.host.seen())

    def test(ports, container=None):
        try:
            model.probe_exposure(ports, container)
            return "closed"
        except PermissionError:
            return "open"
        except RuntimeError as error:
            return "failed: " + str(error)[:60]

    running = run("docker", "inspect", "-f", "{{.Id}}", "hcm-boundary-cloud")
    for name, container in (("before launch", None), ("while Cloud runs", running)):
        run("iptables", "-I", "INPUT", "-p", "tcp", "--dport", "31674", "-j", "DROP")
        try:
            found = [test([CLOSED], container), test([PORT], container), test([CLOSED, 31674, PORT], container), test([31674], container)]
        finally:
            run("iptables", "-D", "INPUT", "-p", "tcp", "--dport", "31674", "-j", "DROP")
        record(f"Exposure test {name}: closed, open, mixed and filtered", found == ["closed", "open", "open", "closed"], found)
    record("The exposure test delivers nothing and leaves no container", len(lab.host.seen()) == before
           and not (managed_service.STATE / managed_service.CLOUD_SETUP).exists()
           and not run("docker", "ps", "-aq", "--filter", f"label={managed_service.SETUP_LABEL}"))
    managed_service.PYTHON = "/missing"
    record("A test that cannot run is a failure", test([CLOSED]).startswith("failed") and test([CLOSED], running).startswith("failed"))


def setup_containers(lab):
    """A setup terminal that dies leaves a container behind a complete table, and the service removes it."""
    boundary = cloud_boundary.Boundary(lab.network)
    runtime = managed_runtime.ManagedDocker(1000, "a" * 32)
    runtime.network = lambda: lab.network
    with tempfile.TemporaryDirectory() as folder:
        managed_service.STATE = Path(folder)
        managed_guard.durable_record(managed_service.STATE / managed_service.CLOUD_TABLE,
                                     {"table": boundary.table, "bridge": boundary.bridge, "rules": boundary.expected})
        targets = json.dumps([[lab.gateway, PORT], [SERVER, PORT]])
        arguments = ("-i", "--entrypoint", lab.python, lab.image, "-I", "-B", "-c", AGENT, targets, "setup")
        child = os.fork()
        if not child:
            with managed_service.setup_container(runtime, lab.network, *arguments) as identity:
                run("docker", "start", identity)
                time.sleep(1)
                os._exit(0)
        os.waitpid(child, 0)
        left = managed_guard.private_record(managed_service.STATE / managed_service.CLOUD_SETUP)["id"]
        survived = run("docker", "inspect", "-f", "{{.State.Running}}", left) == "true"
        time.sleep(1)
        managed_service.remove_setup(runtime)
        gone = left not in run("docker", "ps", "-aq", "--no-trunc")
        leaked = lab.host.got("setup") + lab.remote.got("setup")
        record("A killed setup terminal leaves nothing uncovered or behind", survived and gone and not leaked,
               f"survived {survived}, removed {gone}, delivered {leaked or 'nothing'}")
        exposure(lab, boundary, runtime)
        boundary.close()
        try:
            with managed_service.setup_container(runtime, lab.network, *arguments):
                created = True
        except cloud_boundary.BoundaryRefused:
            created = False
        record("No setup container without the table", not created)


def main():
    if os.geteuid() or os.environ.get("HCM_DISPOSABLE") != "1":
        raise SystemExit("Refused. Run as root on a disposable computer with HCM_DISPOSABLE=1.")
    image = os.environ.get("HCM_PROOF_IMAGE")
    lab = Lab(image, "/opt/hermes/.venv/bin/python") if image else Lab(*small_image())
    try:
        proof(lab)
    finally:
        for item in (lab.host, lab.remote):
            item.child.kill()
        clear()
    failed = [item for item in RESULTS if item["result"] != "PASS"]
    print(f"RESULT {len(RESULTS) - len(failed)} of {len(RESULTS)} passed on {os.uname().release}")
    raise SystemExit(bool(failed))


if __name__ == "__main__":
    main()
