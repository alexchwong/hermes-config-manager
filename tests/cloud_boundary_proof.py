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
from hcm import cloud_boundary, managed_guard, managed_inference, managed_runtime, managed_service
import product_fixture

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
        try:
            data = c.recv(256)
            # HCM's product check sees llama.cpp. Every other request is recorded.
            if data.startswith(b"GET / "): c.sendall(b"HTTP/1.1 200 OK\r\nServer: llama.cpp\r\nContent-Length: 0\r\n\r\n"); return
            got("tcp", data); c.sendall(b"ok")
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
ASSESS = r"""
import json, os, subprocess, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hcm import cloud_boundary as boundary, managed_guard, managed_service as service
boundary.network_mode = lambda: "nat"
# The product runs this through systemd. The lab runs the same code as an unprivileged user.
boundary.one_shot = lambda code, value, timeout: json.loads(subprocess.run(
    ["setpriv", "--reuid", "65534", "--clear-groups", "/usr/bin/python3", "-I", "-c", code],
    input=json.dumps(value).encode(), capture_output=True, timeout=timeout + 2, check=True).stdout)
service.MODEL_ROUTE = Path(sys.argv[3])
print(json.dumps([[*server, *found] for server, found in service.assess_servers([tuple(s) for s in json.loads(sys.argv[2])]).items()]))
"""


def identity():
    """Cloud and Ubuntu, a stand-in for Windows that forwards for it, and another computer on the owner's network."""
    names = ("hcmubuntu", "hcmwindows", "hcmlan")
    inside = lambda name, *argv, **options: run("ip", "netns", "exec", name, *argv, **options)
    kinds = list(product_fixture.KINDS)
    ports = {kind: 32000 + number for number, kind in enumerate(kinds)}
    fixtures, record_path = [], Path(tempfile.mkdtemp()) / "model-route.json"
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
        for name in ("hcmwindows", "hcmlan"):
            log = tempfile.NamedTemporaryFile("w+", delete=False)
            fixtures.append((subprocess.Popen(["ip", "netns", "exec", name, sys.executable, product_fixture.__file__, "0.0.0.0",
                                               *(f"{kind}:{port}" for kind, port in ports.items())], stdout=log), log.name))
        for _, log in fixtures:
            while "ready" not in Path(log).read_text():
                time.sleep(.05)

        def assess(*servers):
            started = time.monotonic()
            found = json.loads(inside("hcmubuntu", sys.executable, "-c", ASSESS, str(Path(__file__).resolve().parents[1]),
                                      json.dumps(servers), str(record_path)))
            return [tuple(row[2:]) for row in found], time.monotonic() - started

        def requests(number):
            return [json.loads(line) for line in Path(fixtures[number][1]).read_text().splitlines() if line.startswith("[")]

        wanted = {"ollama": "ollama", "llama": "llama.cpp", "llama-key": "llama.cpp", "llama-loading": "llama.cpp", "silent": "silent"}
        for title, address in (("Windows gateway", WINDOWS), ("Windows Ethernet address", ETHERNET), ("Another computer", ELSEWHERE)):
            found, elapsed = assess(*((address, port) for port in ports.values()), (address, 32999))
            expected = [("windows", wanted.get(kind, "other")) for kind in kinds] + [("windows", "silent")]
            wrong = [(kind, item) for kind, item, good in zip([*kinds, "closed"], found, expected) if item != good]
            record(f"{title}: only Ollama and llama.cpp are recognised", not wrong and elapsed < 5, wrong or f"{len(found)} servers in {elapsed:.1f} s")
        sent = requests(0) + requests(1)
        plain = {text.replace(address, "A").replace(str(ports[kind]), "P") for kind, text in sent for address in (WINDOWS, ETHERNET, ELSEWHERE) if address in text}
        record("The check sends one plain request to each server and nothing else",
               len(sent) == 3 * len(kinds) and plain == {"GET / HTTP/1.1\r\nHost: A:P\r\nAccept: */*\r\nConnection: close\r\n\r\n"}, f"{len(sent)} requests")

        # Local holds llama.cpp's port in Windows, and an earlier Ubuntu server's port. Withdrawal alone frees neither.
        before = len(sent)
        start = managed_inference.process_start(os.getpid())
        managed_guard.durable_record(record_path, {"role": "local", "enabled": False, "withdrawnWindows": [ports["llama"]], "withdrawnUbuntu": [
            [ports["ollama"], managed_inference.BOOT_ID, os.getpid(), start], [ports["llama-key"], managed_inference.BOOT_ID, os.getpid(), start + "9"]]})
        found, _ = assess((WINDOWS, ports["llama"]), (ETHERNET, ports["ollama"]), (ELSEWHERE, ports["llama"]), (WINDOWS, ports["llama-key"]))
        record("A port reserved for Local stays closed through Windows until a proved restart, and is not contacted",
               found == [("windows", "clash")] * 3 + [("windows", "llama.cpp")] and len(requests(0) + requests(1)) == before + 1, found)
        run("ip", "link", "add", "c0", "netns", "hcmubuntu", "type", "veth", "peer", "name", "c1", "netns", "hcmlan")
        for name, device, address in (("hcmubuntu", "c0", "192.168.99.1/24"), ("hcmlan", "c1", "192.168.99.2/24")):
            run("ip", "-n", name, "addr", "add", address, "dev", device)
            run("ip", "-n", name, "link", "set", device, "up")
        found, _ = assess(("192.168.99.2", ports["llama"]))
        record("The same port on an ordinary Ubuntu route is another computer's own", found == [("direct", "llama.cpp")], found)
        run("ip", "-n", "hcmubuntu", "link", "add", "hcmdocker", "type", "bridge")
        run("ip", "-n", "hcmubuntu", "addr", "add", "192.168.200.1/24", "dev", "hcmdocker")
        run("ip", "-n", "hcmubuntu", "link", "set", "hcmdocker", "up")
        found, _ = assess(("172.31.250.9", PORT), ("192.168.200.1", PORT), ("192.168.200.5", PORT))
        record("Ubuntu's own addresses and virtual bridges stay refused", found == [("own", "own")] * 3, found)
        delivery(names, ports)
    finally:
        for child, _ in fixtures:
            child.kill()
        for name in names:
            run("ip", "netns", "del", name, check=False)


def delivery(names, ports):
    """Cloud behind Ubuntu reaches exactly the approved pair at a Windows address, through the product's own rules."""
    ask = ("import socket, sys\nfor item in sys.argv[1:]:\n h, p = item.split(':')\n try:\n  with socket.create_connection((h, int(p)), 1.5) as s:\n"
           "   s.sendall(b'GET /cloud HTTP/1.1\\r\\n\\r\\n'); print('yes' if s.recv(1) else 'no')\n except OSError: print('no')")
    bridge = "br-" + "c" * 12
    run("ip", "netns", "add", "hcmcloud")
    try:
        run("ip", "-n", "hcmubuntu", "link", "add", bridge, "type", "bridge")
        run("ip", "-n", "hcmubuntu", "addr", "add", "172.30.9.1/24", "dev", bridge)
        run("ip", "link", "add", "d0", "netns", "hcmubuntu", "type", "veth", "peer", "name", "d1", "netns", "hcmcloud")
        for name, *args in (("hcmubuntu", "link", "set", "d0", "master", bridge), ("hcmubuntu", "link", "set", "d0", "up"),
                            ("hcmubuntu", "link", "set", bridge, "up"), ("hcmcloud", "addr", "add", "172.30.9.2/24", "dev", "d1"),
                            ("hcmcloud", "link", "set", "d1", "up"), ("hcmcloud", "route", "add", "default", "via", "172.30.9.1")):
            run("ip", "-n", name, *args)
        run("ip", "netns", "exec", "hcmubuntu", "sysctl", "-qw", "net.ipv4.ip_forward=1")
        run("ip", "netns", "exec", "hcmubuntu", "nft", "add table ip n; add chain ip n p { type nat hook postrouting priority 100; }; add rule ip n p oifname a0 masquerade")
        targets = [f"{WINDOWS}:{ports['ollama']}", f"{ETHERNET}:{ports['ollama']}", f"{WINDOWS}:{ports['llama']}", f"{ELSEWHERE}:{ports['ollama']}", f"172.30.9.1:{PORT}"]
        reach = lambda: run("ip", "netns", "exec", "hcmcloud", sys.executable, "-c", ask, *targets).split()
        control = reach()
        hold = subprocess.Popen(["ip", "netns", "exec", "hcmubuntu", sys.executable, "-c",
            "import sys; sys.path.insert(0, sys.argv[1]); from hcm.cloud_boundary import Boundary; b = Boundary('c' * 64); print('ready', flush=True)\n"
            "for line in sys.stdin: b.permit({(a, int(p)) for a, p in (i.split(':') for i in line.split())}); b.check(); print('done', flush=True)",
            str(Path(__file__).resolve().parents[1])], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            hold.stdout.readline()
            found = [reach()]
            for approved in (targets[0], targets[1], ""):
                hold.stdin.write(approved + "\n")
                hold.stdin.flush()
                assert hold.stdout.readline().strip() == "done"
                found.append(reach())
        finally:
            hold.kill()
        wanted = [["yes" if index == opened else "no" for index in range(5)] for opened in (None, 0, 1, None)]
        record("Cloud reaches only the one approved Windows address and port", control[:4] == ["yes"] * 4 and found == wanted, f"control {control}, {found}")
    finally:
        run("ip", "netns", "del", "hcmcloud", check=False)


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


def windows(ethernet, ports):
    """Inside WSL, with the stand-ins of product_fixture.py listening in Windows. Uses the product's own systemd unit."""
    gateway, mode = cloud_boundary.windows_gateway(), cloud_boundary.network_mode()
    managed_service.MODEL_ROUTE = Path(tempfile.mkdtemp()) / "model-route.json"
    wanted = {"ollama": "ollama", "llama": "llama.cpp", "llama-key": "llama.cpp", "silent": "silent"}
    for name, address in (("Windows gateway", gateway), ("Windows Ethernet address", ethernet)):
        for number in range(3):
            found = managed_service.assess_servers({(address, port) for port in ports.values()})
            rows = {kind: found[address, port] for kind, port in ports.items()}
            record(f"{name}, round {number + 1}", mode == "nat" and rows == {kind: ("windows", wanted.get(kind, "other")) for kind in ports}, rows)
    clear()
    image, python = small_image()
    network = run("docker", "network", "create", NETWORK)
    run("docker", "network", "create", OTHER)
    boundary = cloud_boundary.Boundary(network)
    sender = Lab.__new__(Lab)
    sender.image, sender.python = image, python
    cloud, control = sender.sender("cloud", NETWORK), sender.sender("control", OTHER)
    try:
        targets = [(place, address, kind) for place, address in (("gateway", gateway), ("ethernet", ethernet)) for kind in ("ollama", "llama", "lmstudio")]

        def reached(talker, name):
            return {(place, kind) for place, address, kind in targets
                    if talker.ask("tcp", host=address, port=ports[kind], token=f"{name}-{place}-{kind}") == "connected"}
        everything = {(place, kind) for place, _, kind in targets}
        plain, closed, opened = reached(control, "control"), reached(cloud, "closed"), {}
        for place, address, kind in targets[:2] + targets[3:5]:
            boundary.permit({(address, ports[kind])})
            boundary.check()
            opened[place, kind] = reached(cloud, f"opened-{place}-{kind}")
        boundary.permit(())
        after = reached(cloud, "after")
        record("Cloud reaches only the approved Windows address and port", plain == everything and not closed and not after
               and all(found == {only} for only, found in opened.items()), f"control {len(plain)} of {len(everything)}, before {closed}, opened {opened}, after {after}")
    finally:
        boundary.close()
        clear()


def finish():
    failed = [item for item in RESULTS if item["result"] != "PASS"]
    print(f"RESULT {len(RESULTS) - len(failed)} of {len(RESULTS)} passed on {os.uname().release}", flush=True)
    raise SystemExit(bool(failed))


def main():
    if os.geteuid() or os.environ.get("HCM_DISPOSABLE") != "1":
        raise SystemExit("Refused. Run as root on a disposable computer with HCM_DISPOSABLE=1.")
    if sys.argv[1:2] == ["--windows"]:
        windows(sys.argv[2], json.loads(sys.argv[3]))
        finish()
    image = os.environ.get("HCM_PROOF_IMAGE")
    lab = Lab(image, "/opt/hermes/.venv/bin/python") if image else Lab(*small_image())
    try:
        proof(lab)
    finally:
        for item in (lab.host, lab.remote):
            item.child.kill()
        clear()
    finish()


if __name__ == "__main__":
    main()
