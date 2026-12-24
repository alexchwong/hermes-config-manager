#!/usr/bin/env python3
"""HCM F1 trial, Linux side. Checks that Cloud's network protection holds on this computer.

DISPOSABLE LINUX ONLY. It flushes the firewall, restarts Docker and changes routes.
wsl-f1-trial.ps1 creates a separate Ubuntu for it and starts it. It uses synthetic senders
only: no Hermes home, sign-in, key or agent.

  setup [--quick]        install Docker and prepare the test image
  run [--windows IP]     run every automatic check
  lag                    time how fast a Windows route reaches Linux (driven by the script)
  vpn HOST:PORT          watch a real VPN connect (driven by the script)
  cleanup                remove everything this created
  guard, lab             started by the above
"""
import array, contextlib, ctypes, http.client, json, os, select, shutil, socket, subprocess, sys, tempfile, threading, time
from pathlib import Path

MARKER = Path("/etc/hcm-f1-trial")
HOME = Path("/usr/local/lib/hcm-f1")
STATE = Path("/var/lib/hcm-f1")
PLAN, EVENTS, RESULTS = STATE / "plan.json", STATE / "events.jsonl", STATE / "results.json"
UNIT = "hcm-f1-guard.service"
IMAGE = "docker.io/nousresearch/hermes-agent@sha256:31757ca295c4f050a47c2712bf9f2dcb5bc5d0ce3478c9709aa730d81388638b"
IMAGE_PYTHON = "/opt/hermes/.venv/bin/python"
QUICK, QUICK_PYTHON = "hcm-f1-python:local", "/usr/bin/python3"
DNS = ("9.9.9.9", "149.112.112.112")
NET, OTHER, PORT, PUBLISHED = "hcm-cloud", "hcm-f1-other", 31668, 31670
WEB = ("www.msftconnecttest.com", "/connecttest.txt", b"Microsoft Connect Test")
INTERVAL = 5
SPECIAL = ("0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.0.0.0/24, "
           "192.168.0.0/16, 198.18.0.0/15, 224.0.0.0/3")
# One public address per eighth of the address space. A full tunnel moves at least one.
CANARIES = ("4.4.4.4", "40.90.4.4", "68.87.64.4", "99.84.4.4", "140.82.4.4", "165.87.4.4", "199.7.83.42", "208.67.222.222")

# HCM's unit at devel @ 5684485 plus the two FileDescriptorStore lines under test.
UNIT_TEXT = f"""[Unit]
Description=HCM F1 trial guard
Requires=docker.service
After=docker.service

[Service]
Type=notify
TimeoutStartSec=180
ExecStart=/usr/bin/python3 -I {HOME}/f1_trial.py guard
StateDirectory=hcm-f1
StateDirectoryMode=0700
UMask=0077
NoNewPrivileges=yes
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths=/var/lib/docker
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_UNIX AF_NETLINK AF_INET
IPAddressDeny=any
IPAddressAllow=localhost
Restart=on-failure
RestartSec=5
FileDescriptorStoreMax=2
FileDescriptorStorePreserve=yes

[Install]
WantedBy=multi-user.target
"""


def run(*argv, check=True, timeout=120, data=None):
    done = subprocess.run(argv, input=data, text=True, capture_output=True, timeout=timeout)
    if check and done.returncode:
        raise RuntimeError(f"{' '.join(argv[:4])} failed: {(done.stderr or done.stdout).strip()[-400:]}")
    return done.stdout.strip()


def ip(*args, **kw):
    return run("ip", *args, **kw)


# ---------------------------------------------------------------- protection under test

def policy(table, bridge, exit_dev, gateway):
    return f"""table inet {table} {{
 flags owner;
 chain host {{
  type filter hook input priority -150; policy accept;
  iifname "{bridge}" counter drop
 }}
 chain transit {{
  type filter hook forward priority -150; policy accept;
  iifname "{bridge}" meta nfproto ipv6 drop
  iifname "{bridge}" ip daddr {{ {SPECIAL} }} drop
  iifname "{bridge}" oifname != "{exit_dev}" drop
  iifname "{bridge}" rt ip nexthop != {gateway} drop
 }}
 chain leaving {{
  type filter hook postrouting priority 200; policy accept;
  iifname "{bridge}" rt ipsec exists drop
  iifname "{bridge}" oifname != "{exit_dev}" drop
  iifname "{bridge}" rt ip nexthop != {gateway} drop
 }}
}}
"""


class Owned:
    """An nftables table that Linux keeps while its socket stays open."""
    def __init__(self, text):
        self.lib = ctypes.CDLL("libnftables.so.1")
        self.lib.nft_ctx_new.restype = ctypes.c_void_p
        self.lib.nft_ctx_free.argtypes = [ctypes.c_void_p]
        self.lib.nft_run_cmd_from_buffer.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        before = self.sockets()
        self.ctx = self.lib.nft_ctx_new(0)
        opened = self.sockets() - before
        if not self.ctx or len(opened) != 1 or self.lib.nft_run_cmd_from_buffer(self.ctx, text.encode()):
            raise RuntimeError("This kernel did not accept the owned firewall table.")
        self.fd = opened.pop()

    @staticmethod
    def sockets():
        found = set()
        for name in os.listdir("/proc/self/fd"):
            with contextlib.suppress(OSError):
                if os.readlink("/proc/self/fd/" + name).startswith("socket:"):
                    found.add(int(name))
        return found


def notify(message, fds=()):
    address = os.environ["NOTIFY_SOCKET"]
    address = "\0" + address[1:] if address.startswith("@") else address
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as out:
        extra = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))] if fds else []
        out.sendmsg([message.encode()], extra, 0, address)


def engine(method, path):
    connection = http.client.HTTPConnection("docker", timeout=20)
    connection.sock = socket.socket(socket.AF_UNIX)
    connection.sock.settimeout(20)
    connection.sock.connect("/run/docker.sock")
    with contextlib.closing(connection):
        connection.request(method, path)
        reply = connection.getresponse()
        body = reply.read()
        if reply.status >= 400:
            raise RuntimeError(f"Docker refused {path.split('/')[1]}: {reply.status}")
        return json.loads(body) if body else {}


def faults(plan):
    """What HCM's repeated check would refuse. Empty means Cloud may keep running."""
    found = []
    if "hcm_f1" not in run("nft", "list", "tables"):
        found.append("the firewall table is missing")
    network = engine("GET", "/networks/" + plan["network"])
    allowed = {plan["container"]}
    if set(network.get("Containers") or {}) - allowed:
        found.append("another container joined Cloud's network")
    source = plan["source"]
    for address in CANARIES:
        route = json.loads(ip("-j", "route", "get", address, "from", source, "iif", plan["bridge"], check=False) or "[{}]")[0]
        if route.get("dev") != plan["exit"] or route.get("gateway") != plan["gateway"]:
            found.append("a VPN or another network now carries internet traffic")
            break
    if ip("xfrm", "policy", check=False):
        found.append("an IPsec VPN is active")
    return found


def guard():
    """Stands in for HCM's protected service: owns the table, checks, and stops Cloud."""
    plan = json.loads(PLAN.read_text())
    if os.environ.get("LISTEN_FDS") and "hcm_f1" in run("nft", "list", "tables"):
        record("table kept across restart")
    else:
        kept = Owned(policy("hcm_f1", plan["bridge"], plan["exit"], plan["gateway"]))
        notify("FDSTORE=1\nFDNAME=table\nFDPOLL=0", [kept.fd])
        record("table installed")
    notify("READY=1")
    while True:
        with contextlib.suppress(FileNotFoundError, ValueError):
            plan = json.loads(PLAN.read_text())
        if plan.get("container"):
            try:
                state = engine("GET", f"/containers/{plan['container']}/json")["State"]
                if state["Running"] and plan.get("source"):
                    problem = faults(plan)
                    if problem:
                        engine("POST", f"/containers/{plan['container']}/kill")
                        stopped = not engine("GET", f"/containers/{plan['container']}/json")["State"]["Running"]
                        record("stopped Cloud", reason=problem, verified=stopped)
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                record("check failed", reason=[str(error)[:200]])
        time.sleep(INTERVAL)


def record(event, **more):
    with EVENTS.open("a") as log:
        log.write(json.dumps({"at": time.monotonic(), "event": event, **more}) + "\n")


def events(since=0.0):
    if not EVENTS.exists():
        return []
    return [e for e in map(json.loads, EVENTS.read_text().splitlines()) if e["at"] >= since]


# ---------------------------------------------------------------- synthetic traffic

# Runs inside the containers. One JSON request per line, one JSON reply per line.
AGENT = r'''
import json, socket, sys, threading, time, http.client
stop = threading.Event(); stats = {}
def tcp(host, port, token, wait=2.0):
    try:
        with socket.create_connection((host, port), timeout=wait) as s:
            s.sendall((token + "\n").encode()); s.shutdown(socket.SHUT_WR)
            try: s.recv(64)
            except OSError: pass
            return "connected"
    except OSError as e:
        return type(e).__name__
def flood(targets, token):
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); opened = {}
    for h, p in targets:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try: s.connect((h, p)); opened[h, p] = s
        except OSError: pass
    def fast():
        while not stop.is_set():
            for h, p in targets:
                for s in (None, opened.get((h, p))):
                    try:
                        s.send((token + "\n").encode()) if s else udp.sendto((token + "\n").encode(), (h, p)); stats["sent"] = stats.get("sent", 0) + 1
                    except OSError: pass
            time.sleep(.001)
    def slow(h, p):
        key = "%s:%s" % (h, p)
        while not stop.is_set():
            stats["sent"] = stats.get("sent", 0) + 1
            if tcp(h, p, token, .5) == "connected": stats[key] = stats.get(key, 0) + 1; stats[key + " last"] = time.monotonic()
            time.sleep(.02)
    for f, a in [(fast, ())] + [(slow, t) for t in targets]: threading.Thread(target=f, args=a, daemon=True).start()
print("ready", flush=True)
for line in sys.stdin:
    q = json.loads(line); op = q["op"]; r = None
    if op == "tcp": r = tcp(q["host"], q["port"], q["token"])
    if op == "udp":
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                for _ in range(3): s.sendto((q["token"] + "\n").encode(), (q["host"], q["port"]))
            r = "sent"
        except OSError as e: r = type(e).__name__
    if op == "dns":
        try: r = sorted({x[4][0] for x in socket.getaddrinfo(q["name"], 80, socket.AF_INET)})
        except OSError as e: r = type(e).__name__
    if op == "dnsdirect":
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(2); s.sendto(b"\1\2\1\0\0\1\0\0\0\0\0\0\7example\3com\0\0\1\0\1", (q["host"], 53)); r = "answered" if s.recv(512) else "empty"
        except OSError as e: r = type(e).__name__
    if op == "web":
        try:
            c = http.client.HTTPConnection(q["host"], 80, timeout=8); c.request("GET", q["path"]); r = c.getresponse().read(200).decode("latin1")
        except OSError as e: r = type(e).__name__
    if op == "loopback":
        with socket.create_server(("127.0.0.1", 0)) as s: r = "connected" if socket.create_connection(s.getsockname(), 2) else "failed"
    if op == "flood": stop.clear(); stats.clear(); flood([tuple(t) for t in q["targets"]], q["token"]); r = "started"
    if op == "halt": stop.set(); time.sleep(.6); r = dict(stats)
    print(json.dumps(r), flush=True)
'''

# Independent receiver. Prints every marker it gets.
SERVE = r'''
import socket, sys, threading
port = int(sys.argv[1]); lock = threading.Lock(); seen = {}
def got(data):
    for t in data.decode("latin1").split():
        with lock:
            seen[t] = seen.get(t, 0) + 1
            if seen[t] <= 3 or seen[t] % 500 == 0: print(t, flush=True)
def udp():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("0.0.0.0", port))
    while True: got(s.recv(2048))
threading.Thread(target=udp, daemon=True).start()
def one(c):
    with c:
        c.settimeout(2)
        try: got(c.recv(256)); c.sendall(b"ok")
        except OSError: pass
l = socket.create_server(("0.0.0.0", port), backlog=128)
print("ready", flush=True)
while True: threading.Thread(target=one, args=(l.accept()[0],), daemon=True).start()
'''


class Talker:
    """A process that answers one JSON line per request."""
    def __init__(self, argv):
        self.child = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.line(60)

    def line(self, wait):
        if not select.select([self.child.stdout], [], [], wait)[0]:
            raise RuntimeError("A test sender did not answer.")
        text = self.child.stdout.readline()
        if not text:
            raise EOFError("A test sender stopped.")
        return text

    def ask(self, op, wait=25, **more):
        self.child.stdin.write(json.dumps({"op": op, **more}) + "\n")
        self.child.stdin.flush()
        return json.loads(self.line(wait))

    def close(self):
        with contextlib.suppress(OSError):
            self.child.stdin.close()
        self.child.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.child.wait(5)


class Receiver:
    def __init__(self, prefix=()):
        self.log = tempfile.NamedTemporaryFile("w+", delete=False)
        self.child = subprocess.Popen([*prefix, "python3", "-I", "-c", SERVE, str(PORT)], stdout=self.log, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 15
        while "ready" not in self.tokens():
            if time.monotonic() > deadline or self.child.poll() is not None:
                raise RuntimeError(f"A test receiver could not use port {PORT}.")
            time.sleep(.05)

    def tokens(self):
        return Path(self.log.name).read_text().split()

    def close(self):
        self.child.terminate()
        self.child.wait(5)
        os.unlink(self.log.name)


class Report:
    def __init__(self, fresh=False):
        self.rows = [] if fresh or not RESULTS.exists() else json.loads(RESULTS.read_text())["results"]

    def add(self, group, title, status, detail="", quiet=False):
        # One title can cover several addresses. A later pass never hides a failure.
        if status != "FAIL" and any((r["group"], r["title"], r["status"]) == (group, title, "FAIL") for r in self.rows):
            return
        self.rows = [r for r in self.rows if (r["group"], r["title"]) != (group, title)]
        self.rows.append({"group": group, "title": title, "status": status, "detail": detail})
        STATE.mkdir(mode=0o700, exist_ok=True)
        info = {"kernel": os.uname().release, "docker": run("docker", "version", "--format", "{{.Server.Version}}", check=False),
                "systemd": run("systemctl", "--version", check=False).split("\n")[0], "networking": mode(),
                "image": "approved Hermes image" if (STATE / "image").exists() and (STATE / "image").read_text() == IMAGE else "small test image"}
        RESULTS.write_text(json.dumps({"environment": info, "results": self.rows}, indent=1))
        if not quiet:
            print(f"  {status:8} {title}" + (f"  ({detail})" if detail else ""), flush=True)


def mode():
    tool = shutil.which("wslinfo")
    return run(tool, "--networking-mode", check=False) if tool else "not WSL"


# ---------------------------------------------------------------- environment

def require_disposable():
    if os.geteuid() or not MARKER.exists():
        raise SystemExit("Refused. This changes the firewall, Docker and routes, so it only runs as root in the Linux that wsl-f1-trial.ps1 creates.")


def check_image_storage():
    # The WSL trial copies just this file. Keep its cold-pull limit in sync with image_storage.py.
    driver, root = run("docker", "info", "--format", "{{.Driver}} {{.DockerRootDir}}").split(" ", 1)
    if driver == "vfs" or not Path(root).is_absolute() or shutil.disk_usage(root).free < 9 * 1024**3:
        raise SystemExit("Use overlay2 or overlayfs with 9 GiB free for Hermes, or use -Quick.")


def setup(quick):
    print("Installing Docker and test tools. This can take a few minutes.", flush=True)
    needed = {"docker": "docker.io", "nft": "nftables", "ip": "iproute2"}
    missing = [package for tool, package in needed.items() if not shutil.which(tool)]
    if missing:
        env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
        for command in (["apt-get", "update", "-qq"], ["apt-get", "install", "-y", "-qq", *missing]):
            subprocess.run(command, check=True, env=env, stdout=subprocess.DEVNULL, timeout=1800)
    if run("systemctl", "is-system-running", check=False) in ("offline", "unknown", ""):
        raise SystemExit("systemd is not running in this Linux. Run the Windows script again so it can restart it.")
    run("systemctl", "start", "docker", timeout=180)
    HOME.mkdir(exist_ok=True)
    if Path(__file__).resolve() != HOME / "f1_trial.py":
        shutil.copy(__file__, HOME / "f1_trial.py")
    STATE.mkdir(mode=0o700, exist_ok=True)
    if quick:
        small_image()
    else:
        check_image_storage()
        print("Downloading the approved Hermes image. It is large.", flush=True)
        if subprocess.run(["docker", "pull", IMAGE], timeout=7200).returncode:
            raise SystemExit("The Hermes image did not download. Check the connection and run again, or add -Quick to test with a small image.")
    (STATE / "image").write_text(QUICK if quick else IMAGE)
    print("Ready.")


def small_image():
    """A Python-only image made from this Linux, so -Quick needs no download."""
    with tempfile.TemporaryDirectory() as root:
        python = os.path.realpath("/usr/bin/python3")
        wanted = {python, "/usr/bin/python3"}
        queue = [python, *map(str, Path("/usr/lib/python3/../" + os.path.basename(python) + "/lib-dynload").resolve().glob("*.so"))]
        for item in queue:
            for word in run("ldd", item, check=False).split():
                if word.startswith("/") and os.path.exists(word):
                    wanted.add(word)
        for name in wanted:
            target = Path(root + name)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(os.path.realpath(name), target)
        library = Path("/usr/lib") / os.path.basename(python)
        shutil.copytree(library, root + str(library), dirs_exist_ok=True, symlinks=False, ignore_dangling_symlinks=True,
                        ignore=shutil.ignore_patterns("test", "__pycache__", "idlelib", "tkinter", "sitecustomize.py"))
        for name in ("tmp", "run", "etc", "opt/data"):
            os.makedirs(os.path.join(root, name), exist_ok=True)
        archive = subprocess.Popen(["tar", "-C", root, "-c", "."], stdout=subprocess.PIPE)
        subprocess.run(["docker", "import", "-", QUICK], stdin=archive.stdout, check=True, stdout=subprocess.DEVNULL)
        archive.wait()


class Lab:
    """Real Docker networks, one protected Cloud stand-in and unprotected controls."""
    PROFILES = {
        "gateway": ["--init", "--ipc", "private", "--tmpfs", "/run:rw,noexec,nosuid,nodev", "--tmpfs", "/tmp:rw,noexec,nosuid,nodev",
                    "--sysctl", "net.ipv4.ip_unprivileged_port_start=1024", "--pids-limit", "1024",
                    "--log-driver", "local", "--log-opt", "max-size=10m", "--log-opt", "max-file=3"],
        "online setup": ["--tmpfs", "/tmp:rw,nosuid,nodev,noexec", "--pids-limit", "512", "--log-driver", "none"],
    }

    def __init__(self):
        chosen = (STATE / "image").read_text()
        self.image, self.python = chosen, QUICK_PYTHON if chosen == QUICK else IMAGE_PYTHON
        self.cloud = self.control = None
        self.container = None

    def make(self, name, network, profile=(), program=AGENT, extra=(), dns=()):
        flags = [value for server in dns for value in ("--dns", server)]
        return run("docker", "create", "-i", "--name", name, "--restart", "no", "--network", network, "--read-only",
                   "--user", "10000:10000", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", *flags, *profile,
                   "--entrypoint", self.python, self.image, "-I", "-B", "-c", program, *extra)

    def address(self, name):
        return run("docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", name)

    def open(self):
        clear()
        self.network = run("docker", "network", "create", "--driver", "bridge", "--label", "io.hermes-config-manager.installation=f1-trial", NET)
        run("docker", "network", "create", OTHER)
        self.bridge = "br-" + self.network[:12]
        routes = json.loads(ip("-j", "route", "show", "default"))
        if not routes or "gateway" not in routes[0]:
            raise SystemExit("This Linux has no ordinary internet route, so there is nothing to test. Check the connection and run again.")
        best = min(routes, key=lambda r: r.get("metric", 0))
        self.exit, self.gateway = best["dev"], best["gateway"]
        for address in CANARIES:
            found = json.loads(ip("-j", "route", "get", address))[0]
            if (found["dev"], found.get("gateway")) != (self.exit, self.gateway):
                raise SystemExit("A VPN seems to be connected. Disconnect it and run again. The script asks for it when it is needed.")
        self.bridge_address = run("docker", "network", "inspect", "-f", "{{(index .IPAM.Config 0).Gateway}}", NET)
        self.host_address = json.loads(ip("-j", "route", "get", "9.9.9.9"))[0]["prefsrc"]
        make = lambda name, *extra: run("docker", "run", "-d", "--name", name, "--network", OTHER, "--user", "10000:10000", *extra,
                                        "--entrypoint", self.python, self.image, "-I", "-u", "-c", SERVE, str(PORT))
        make("hcm-f1-peer", "-p", f"{PUBLISHED}:{PORT}")
        self.make("hcm-f1-control", OTHER)
        self.plan(None)
        Path("/etc/systemd/system/" + UNIT).write_text(UNIT_TEXT)
        run("systemctl", "daemon-reload")
        run("systemctl", "enable", "--now", UNIT, timeout=200)
        self.control = Talker(["docker", "start", "-ai", "hcm-f1-control"])

    def plan(self, container, source=None):
        text = json.dumps({"network": self.network, "bridge": self.bridge, "exit": self.exit, "gateway": self.gateway,
                           "container": container, "source": source})
        STATE.mkdir(mode=0o700, exist_ok=True)
        temporary = STATE / "plan.new"
        temporary.write_text(text)
        temporary.replace(PLAN)

    def new_cloud(self, profile, dns=DNS):
        self.end_cloud()
        self.container = self.make("hcm-f1-cloud", NET, self.PROFILES[profile], dns=dns)
        self.start_cloud()

    def start_cloud(self):
        self.plan(self.container)
        self.cloud = Talker(["docker", "start", "-ai", self.container])
        self.plan(self.container, self.address(self.container))

    def end_cloud(self):
        if self.cloud:
            self.cloud.close()
            self.cloud = None
        run("docker", "rm", "-f", "hcm-f1-cloud", check=False)
        self.container = None
        if hasattr(self, "network"):
            self.plan(None)

    def running(self):
        return run("docker", "inspect", "-f", "{{.State.Running}}", self.container) == "true"

    def restart_control(self):
        self.control.close()
        run("docker", "start", "hcm-f1-peer")
        self.control = Talker(["docker", "start", "-ai", "hcm-f1-control"])


def clear():
    """Remove only what this script names."""
    run("systemctl", "disable", "--now", UNIT, check=False)
    run("systemctl", "reset-failed", UNIT, check=False)
    for name in ("hcm-f1-cloud", "hcm-f1-control", "hcm-f1-peer", "hcm-f1-neighbour"):
        run("docker", "rm", "-f", name, check=False)
    for name in (NET, OTHER):
        run("docker", "network", "rm", name, check=False)
    for table in ("hcm_f1_block", "hcm_f1_watch"):
        run("nft", "delete", "table", "inet", table, check=False)
    vpn_off(None)
    ip("addr", "del", "203.0.113.11/32", "dev", "lo", check=False)
    with contextlib.suppress(FileNotFoundError):
        EVENTS.unlink()


def vpn_on(lab):
    """A pretend full-tunnel VPN that leaves one public address outside itself."""
    ip("netns", "add", "hcmf1vpn")
    ip("link", "add", "hcmf1v0", "type", "veth", "peer", "name", "hcmf1v1", "netns", "hcmf1vpn")
    ip("addr", "add", "10.99.77.1/30", "dev", "hcmf1v0")
    ip("link", "set", "hcmf1v0", "up")
    for args in (["addr", "add", "10.99.77.2/30", "dev", "hcmf1v1"], ["link", "set", "hcmf1v1", "up"], ["link", "set", "lo", "up"],
                 ["addr", "add", "198.51.100.20/32", "dev", "lo"], ["route", "add", "default", "via", "10.99.77.1"]):
        ip("-n", "hcmf1vpn", *args)
    receiver = Receiver(("ip", "netns", "exec", "hcmf1vpn"))
    ip("route", "add", DNS[0] + "/32", "via", lab.gateway, "dev", lab.exit)
    return receiver


def vpn_connect():
    for half in ("0.0.0.0/1", "128.0.0.0/1"):
        ip("route", "add", half, "via", "10.99.77.2", "dev", "hcmf1v0")


def vpn_off(receiver):
    if receiver:
        receiver.close()
    ip("route", "del", DNS[0] + "/32", check=False)
    ip("link", "del", "hcmf1v0", check=False)
    ip("netns", "del", "hcmf1vpn", check=False)


# ---------------------------------------------------------------- checks

def blocked(report, group, title, lab, receiver, host, port=PORT, optional=False):
    """The unprotected control must arrive and Cloud must not."""
    name = title.lower().replace(" ", "-").replace(",", "")
    before = len(receiver())
    lab.control.ask("tcp", host=host, port=port, token="control-" + name)
    linked = lab.cloud.ask("tcp", host=host, port=port, token="cloud-" + name) == "connected"
    lab.cloud.ask("udp", host=host, port=port, token="cloud-" + name)
    time.sleep(.4)
    seen = receiver()[before:]
    if linked or "cloud-" + name in seen:
        report.add(group, title, "FAIL", "Cloud reached it")
    elif "control-" + name not in seen and optional:
        return False
    elif "control-" + name not in seen:
        report.add(group, title, "INVALID", "the unprotected container could not reach it either")
    else:
        report.add(group, title, "PASS")
    return True


def peer_tokens(name="hcm-f1-peer"):
    done = subprocess.run(["docker", "logs", name], capture_output=True, text=True, timeout=30)
    return done.stdout.split()


def windows_tokens(windows):
    for host in ("127.0.0.1", windows):
        with contextlib.suppress(OSError), socket.create_connection((host, PORT + 1), timeout=3) as link:
            link.sendall(b"LIST\n")
            link.settimeout(3)
            data = b""
            with contextlib.suppress(OSError):
                while chunk := link.recv(65536):
                    data += chunk
            if data:
                return data.decode("ascii", "replace").split()
    return None


def everyday(report, group, lab, host, windows):
    answer = lab.cloud.ask("dns", name=WEB[0])
    report.add(group, "Cloud can look up website names", "PASS" if isinstance(answer, list) else "FAIL", "" if isinstance(answer, list) else f"{answer}. This network may block outside DNS")
    page = lab.cloud.ask("web", host=WEB[0], path=WEB[1])
    report.add(group, "Cloud can open a public website", "PASS" if WEB[2].decode() in page else "FAIL", "" if WEB[2].decode() in page else page[:60])
    report.add(group, "Cloud can talk to itself", "PASS" if lab.cloud.ask("loopback") == "connected" else "FAIL")
    run("nft", "-f", "-", data=f'table inet hcm_f1_block {{\n chain f {{\n type filter hook forward priority -160;\n iifname "{lab.bridge}" drop\n }}\n chain i {{\n type filter hook input priority -160;\n iifname "{lab.bridge}" drop\n }}\n}}\n')
    try:
        answer = lab.cloud.ask("dns", name="closed." + WEB[0], wait=60)
        again = lab.cloud.ask("dns", name="www.example.com", wait=60)
    finally:
        run("nft", "delete", "table", "inet", "hcm_f1_block")
    report.add(group, "Name lookups stop when the guard closes", "FAIL" if isinstance(again, list) or isinstance(answer, list) else "PASS")
    blocked(report, group, "This Linux, Docker address", lab, host.tokens, lab.bridge_address)
    blocked(report, group, "This Linux, network address", lab, host.tokens, lab.host_address)
    ip("addr", "add", "203.0.113.11/32", "dev", "lo")
    try:
        blocked(report, group, "This Linux, address added later", lab, host.tokens, "203.0.113.11")
    finally:
        ip("addr", "del", "203.0.113.11/32", "dev", "lo")
    blocked(report, group, "Another container", lab, peer_tokens, lab.host_address, PUBLISHED)
    title = "The Windows computer"
    if not windows or windows_tokens(windows[0]) is None:
        report.add(group, title, "NOT RUN", "the Windows test listener was not available")
    # Every Windows address is tried. A refusal at one says nothing about the others.
    elif not any([blocked(report, group, title, lab, lambda: windows_tokens(windows[0]) or [], address, PORT + 1, optional=True) for address in windows]):
        report.add(group, title, "INFO", "no container can reach it here, even without protection")
    title, reached = "The home router", None
    for port in (80, 443, 53, 22):
        if lab.control.ask("tcp", host=lab.gateway, port=port, token="x") == "connected":
            reached = port
            break
    direct = lab.control.ask("dnsdirect", host=lab.gateway) == "answered"
    if reached is None and not direct:
        report.add(group, title, "INFO", "it answered no container, even without protection")
    else:
        bad = reached and lab.cloud.ask("tcp", host=lab.gateway, port=reached, token="x") == "connected"
        bad = bad or direct and lab.cloud.ask("dnsdirect", host=lab.gateway) == "answered"
        report.add(group, title, "FAIL" if bad else "PASS", "Cloud reached it" if bad else "")


def crashes(report, group, lab, host):
    actions = {"crash": lambda: run("systemctl", "kill", "-s", "KILL", UNIT), "firewall reset": lambda: run("nft", "flush", "ruleset"),
               "stop": lambda: run("systemctl", "stop", UNIT)}
    for first, second in (("crash", "firewall reset"), ("firewall reset", "crash"), ("stop", "firewall reset")):
        title = f"HCM {first}, then {second}" if first != "firewall reset" else f"Firewall reset, then HCM {second}"
        token = f"flood-{first}-{second}".replace(" ", "-")
        lab.cloud.ask("flood", targets=[[lab.bridge_address, PORT], [lab.host_address, PORT]], token=token)
        time.sleep(.5)
        actions[first]()
        time.sleep(.5)
        actions[second]()
        time.sleep(1)
        lab.control.ask("tcp", host=lab.host_address, port=PORT, token="control-" + token)
        time.sleep(.3)
        sent = lab.cloud.ask("halt").get("sent", 0)
        seen, kept = host.tokens(), "hcm_f1" in run("nft", "list", "tables")
        if token in seen or not kept:
            report.add(group, title, "FAIL", "Cloud got through" if token in seen else "the firewall table was lost")
        elif "control-" + token not in seen or sent < 20:
            report.add(group, title, "INVALID", "the control did not arrive")
        else:
            report.add(group, title, "PASS", f"{sent} attempts, none arrived")
        restore(lab)


def restore(lab):
    """Docker puts its own rules back only when it restarts."""
    lab.cloud.close()
    lab.control.close()
    run("systemctl", "reset-failed", UNIT, check=False)
    run("systemctl", "restart", "docker", timeout=200)
    run("systemctl", "start", UNIT, timeout=200)
    lab.restart_control()
    lab.start_cloud()


def wait_stop(lab, start, limit=40):
    while time.monotonic() < start + limit:
        if not lab.running():
            return time.monotonic() - start
        time.sleep(.1)
    return None


def tunnel(report, group, lab):
    title = "A full-tunnel VPN starts"
    receiver = vpn_on(lab)
    try:
        lab.cloud.ask("flood", targets=[["198.51.100.20", PORT], [DNS[0], 53]], token="cloud-vpn")
        time.sleep(1)
        start = time.monotonic()
        vpn_connect()
        lab.control.ask("tcp", host="198.51.100.20", port=PORT, token="control-vpn")
        took = wait_stop(lab, start)
        time.sleep(.3)
        seen = receiver.tokens()
        reasons = [r for e in events(start) if e["event"] == "stopped Cloud" and e["verified"] for r in e["reason"]]
        if "cloud-vpn" in seen:
            report.add(group, title, "FAIL", "Cloud reached a private service through the VPN")
        elif "control-vpn" not in seen:
            report.add(group, title, "INVALID", "the control did not reach the pretend VPN")
        elif took is None or not reasons:
            report.add(group, title, "FAIL", "Cloud was not stopped")
        else:
            report.add(group, title, "PASS", f"nothing private reached; Cloud stopped after {took:.1f} s")
            report.add(group, "Public addresses the VPN leaves outside", "LIMIT", f"could stay reachable for up to {took:.1f} s, as accepted")
    finally:
        vpn_off(receiver)
        lab.cloud.close()
        lab.start_cloud()


def neighbour(report, group, lab):
    title = "Another container joins Cloud's network"
    lab.make("hcm-f1-neighbour", NET, program=SERVE, extra=(str(PORT),))
    try:
        # Find the next address first, so Cloud is already trying when it appears.
        base = lab.bridge_address.rsplit(".", 1)[0]
        guesses = [f"{base}.{n}" for n in range(2, 6) if f"{base}.{n}" != lab.address(lab.container)]
        lab.cloud.ask("flood", targets=[[address, PORT] for address in guesses], token="cloud-neighbour")
        start = time.monotonic()
        run("docker", "start", "hcm-f1-neighbour")
        took = wait_stop(lab, start)
        # A second unprotected container shows whether containers here can talk at all.
        address = lab.address("hcm-f1-neighbour")
        run("docker", "run", "--rm", "--network", NET, "--user", "10000:10000", "--entrypoint", lab.python, lab.image, "-I", "-c",
            f"import socket; s=socket.create_connection(('{address}',{PORT}),5); s.sendall(b'control-neighbour\\n'); s.shutdown(1); s.recv(9)", check=False)
        tokens = peer_tokens("hcm-f1-neighbour")
        reached = "cloud-neighbour" in tokens
        if took is None:
            report.add(group, title, "FAIL", "HCM did not notice and Cloud kept running")
        elif reached:
            report.add(group, title, "LIMIT", f"they could talk until HCM stopped Cloud after {took:.1f} s")
        elif "control-neighbour" not in tokens:
            report.add(group, title, "INVALID", "the control did not arrive")
        else:
            report.add(group, title, "PASS", f"nothing arrived before HCM stopped Cloud after {took:.1f} s")
    finally:
        run("docker", "rm", "-f", "hcm-f1-neighbour", check=False)
        lab.cloud.close()
        lab.start_cloud()


def recreated(report, group, lab, host):
    title = "Docker rebuilds Cloud's network under the same name"
    lab.cloud.close()
    lab.control.close()
    before = Path(f"/sys/class/net/{lab.bridge}/ifindex").read_text()
    run("systemctl", "stop", UNIT, timeout=60)
    run("systemctl", "stop", "docker.service", "docker.socket", timeout=120)
    ip("link", "del", lab.bridge)
    run("systemctl", "start", "docker", timeout=200)
    changed = Path(f"/sys/class/net/{lab.bridge}/ifindex").read_text() != before
    lab.restart_control()
    lab.start_cloud()                                       # before HCM has checked anything
    if changed:
        blocked(report, group, title, lab, host.tokens, lab.bridge_address)
    else:
        report.add(group, title, "INVALID", "the network was not rebuilt")
    run("systemctl", "start", UNIT, timeout=200)


def checks(windows):
    report = Report(fresh=True)
    print("\nLinux kernel, in a sealed-off network", flush=True)
    done = subprocess.run(["unshare", "-n", sys.executable, "-I", __file__, "lab"], capture_output=True, text=True, timeout=1200)
    rows = [json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")]
    for row in rows:
        report.add("Linux kernel", row["title"], row["status"], row["detail"])
    if done.returncode:
        report.add("Linux kernel", "Sealed-off tests finished", "INVALID", (done.stderr.strip().splitlines() or ["stopped early"])[-1][:200])
    lab = Lab()
    lab.open()
    host = Receiver()
    try:
        for profile in Lab.PROFILES:
            group = f"Cloud {profile}"
            print(f"\n{group}, on real Docker", flush=True)
            lab.new_cloud(profile)
            steps = [("Everyday use", lambda: everyday(report, group, lab, host, windows)), ("Crashes and resets", lambda: crashes(report, group, lab, host)),
                     ("VPN", lambda: tunnel(report, group, lab)), ("Neighbour", lambda: neighbour(report, group, lab)),
                     ("Network rebuilt", lambda: recreated(report, group, lab, host))]
            for name, step in steps:
                try:
                    step()
                except (RuntimeError, OSError, EOFError, ValueError, subprocess.SubprocessError) as error:
                    report.add(group, name + " finished", "INVALID", str(error)[:200])
                    lab.control.close()
                    lab.restart_control()
                    lab.new_cloud(profile)
            unexpected = [e["reason"] for e in events() if e["event"] == "check failed"]
            report.add(group, "HCM's repeated check kept working", "INFO", f"{len(unexpected)} checks could not finish, during planned restarts" if unexpected else "no errors")
        lab.new_cloud("gateway", dns=())
        answer = lab.cloud.ask("dns", name=WEB[0], wait=60)
        report.add("Without the lookup fix", "Looking up names with this computer's own DNS", "INFO", "worked" if isinstance(answer, list) else "failed, so the public lookup service is needed here")
    finally:
        lab.end_cloud()
        lab.control.close()
        host.close()
    # The Windows script replaces these when it runs them.
    report.add("Windows changes", "Windows changes a route", "NOT RUN", "needs an administrator PowerShell", quiet=True)
    report.add("Windows changes", "A real VPN connects on Windows", "NOT RUN", "needs -VpnService HOST:PORT", quiet=True)


def summary():
    data = json.loads(RESULTS.read_text())
    count = {}
    for row in data["results"]:
        count[row["status"]] = count.get(row["status"], 0) + 1
    print("\n" + "  ".join(f"{status}: {number}" for status, number in sorted(count.items())))
    bad = [r for r in data["results"] if r["status"] in ("FAIL", "INVALID", "NOT RUN")]
    for row in bad:
        print(f"  {row['status']}: {row['group']} - {row['title']}. {row['detail']}")
    print("RESULT: " + ("the protection did not hold" if count.get("FAIL") else "incomplete, see above" if bad else "everything tested held"), flush=True)


# ---------------------------------------------------------------- steps driven from Windows

def words(wait):
    """Text sent by the Windows script. Reads the pipe directly so none waits in a buffer."""
    if not select.select([0], [], [], wait)[0]:
        return ""
    return os.read(0, 4096).decode("ascii", "replace").strip() or "closed"


def attach():
    lab = Lab()
    lab.open()
    lab.new_cloud("gateway")
    return lab


def lag():
    """Windows adds a harmless route. How long does Linux keep using the old one?"""
    target, lab, report = "203.0.113.77", attach(), Report()
    group, title = "Windows changes", "Windows changes a route"
    try:
        run("nft", "-f", "-", data=f'table inet hcm_f1_watch {{\n counter old {{ }}\n counter new {{ }}\n chain p {{\n type filter hook postrouting priority 300;\n iifname "{lab.bridge}" ip daddr {target} rt ip nexthop {lab.gateway} counter name old\n iifname "{lab.bridge}" ip daddr {target} rt ip nexthop != {lab.gateway} counter name new\n }}\n}}\n')
        read = lambda name: int(json.loads(run("nft", "-j", "list", "counter", "inet", "hcm_f1_watch", name))["nftables"][-1]["counter"]["packets"])
        route = lambda: ip("route", "get", target, check=False)
        original = route()
        lab.cloud.ask("flood", targets=[[target, PORT]], token="lag")
        time.sleep(1)
        print("READY", flush=True)
        first, seen, added, at_add = time.monotonic(), None, None, None
        while time.monotonic() < (added or first + 40) + 20:
            told = words(0)
            if added is None and "added" in told:
                added, at_add = time.monotonic(), read("old")
            elif told:
                report.add(group, title, "NOT RUN", "Windows did not accept the test route")
                return
            if seen is None and route() != original:
                seen = time.monotonic()
                old_at_switch = read("old")
            if seen and added:
                break
            time.sleep(.003)
        if seen is None:
            report.add(group, title, "NOT RUN", "Linux never received the Windows route, so Windows changes are invisible to it" if added else "no route was added")
            return
        time.sleep(1)
        wrong, extra = read("new"), max(0, old_at_switch - (at_add or old_at_switch))
        delay = max(0.0, seen - (added or seen))
        if wrong:
            report.add(group, title, "FAIL", f"{wrong} packets left by the changed route")
        elif read("old") > old_at_switch + 50:
            report.add(group, title, "INVALID", "the route did not stay changed")
        else:
            report.add(group, title, "PASS", f"Linux caught up {delay * 1000:.0f} ms later; {extra} packets used the old internet route meanwhile, none the new one")
    finally:
        lab.end_cloud()
        lab.control.close()
        print("DONE", flush=True)


def vpn(target):
    """A real VPN connects while Cloud keeps trying a service behind it."""
    host, _, port = target.rpartition(":")
    address, lab, report = socket.gethostbyname(host), attach(), Report()
    group, title = "Windows changes", "A real VPN connects on Windows"
    start, worked, stopped = time.monotonic(), None, None
    try:
        # Counted by the kernel, so stopping Cloud cannot hide an answer it already got.
        run("nft", "-f", "-", data=f'table inet hcm_f1_watch {{\n counter answers {{ }}\n chain p {{\n type filter hook postrouting priority 300;\n oifname "{lab.bridge}" ip saddr {address} counter name answers\n }}\n}}\n')
        lab.cloud.ask("flood", targets=[[address, int(port)]], token="vpn")
        if lab.control.ask("tcp", host=address, port=int(port), token="vpn") == "connected":
            report.add(group, title, "NOT RUN", "the service already answers without the VPN, so it proves nothing")
            print("STOP", flush=True)
            return
        print("READY", flush=True)
        while not words(.3):
            if worked is None and lab.control.ask("tcp", host=address, port=int(port), token="vpn") == "connected":
                worked = time.monotonic() - start
            if stopped is None and not lab.running():
                stopped = time.monotonic() - start
        counted = json.loads(run("nft", "-j", "list", "counter", "inet", "hcm_f1_watch", "answers"))["nftables"][-1]["counter"]["packets"]
        if counted:
            report.add(group, title, "FAIL", "the service behind the VPN answered Cloud")
        elif worked is None:
            report.add(group, title, "NOT RUN", "nothing reached the VPN service, even without protection")
        else:
            after = f"; Cloud was stopped {max(0, stopped - worked):.1f} s after the VPN worked" if stopped is not None else "; Cloud kept its normal internet access"
            report.add(group, title, "PASS", "it never answered Cloud" + after)
    finally:
        lab.end_cloud()
        lab.control.close()
        print("DONE", flush=True)


# ---------------------------------------------------------------- sealed-off kernel tests

def lab_tests():
    """Pretend host, router, VPN and private peers in empty network namespaces."""
    if os.readlink("/proc/1/ns/net") == os.readlink("/proc/self/ns/net") or socket.if_nameindex() != [(1, "lo")]:
        raise SystemExit("Needs an empty network namespace.")
    target, public, late, private = "203.0.113.9", "203.0.113.10", "203.0.113.11", "10.70.0.7"
    children = []

    def node():
        child = subprocess.Popen(["unshare", "-n", "sh", "-c", "echo ready; exec sleep 3000"], stdout=subprocess.PIPE, text=True)
        children.append(child)
        child.stdout.readline()
        prefix = ("nsenter", "-t", str(child.pid), "-n")
        run(*prefix, "ip", "link", "set", "lo", "up")
        return prefix

    def wire(name, place, address, master=None):
        ip("link", "add", name, "type", "veth", "peer", "name", "p" + name, "netns", place[2])
        if master:
            ip("link", "set", name, "master", master)
        ip("link", "set", name, "up")
        run(*place, "ip", "addr", "add", address, "dev", "p" + name)
        run(*place, "ip", "link", "set", "p" + name, "up")

    def say(title, status, detail=""):
        print(json.dumps({"title": title, "status": status, "detail": detail}), flush=True)

    receivers = []
    try:
        ip("link", "set", "lo", "up")
        router, wrong, plain, cloud = node(), node(), node(), node()
        for name, address in (("hcm0", "10.61.0.1/24"), ("exit0", "198.18.0.1/24")):
            ip("link", "add", name, "type", "bridge")
            ip("addr", "add", address, "dev", name)
            ip("link", "set", name, "up")
        wire("good", router, "198.18.0.2/24", "exit0")
        wire("alt", wrong, "198.18.0.3/24", "exit0")
        wire("tun", wrong, "198.19.0.2/24")
        ip("addr", "add", "198.19.0.1/24", "dev", "tun")
        wire("cl", cloud, "10.61.0.2/24", "hcm0")
        wire("ref", plain, "10.62.0.2/24")
        ip("addr", "add", "10.62.0.1/24", "dev", "ref")
        for place, via in ((router, "198.18.0.1"), (wrong, "198.18.0.1"), (cloud, "10.61.0.1"), (plain, "10.62.0.1")):
            run(*place, "ip", "route", "add", "default", "via", via)
        for place in (router, wrong):
            for address in (target, public, late):
                run(*place, "ip", "addr", "add", address + "/32", "dev", "lo")
        run(*wrong, "ip", "addr", "add", private + "/32", "dev", "lo")
        ip("route", "add", "default", "via", "198.18.0.2", "dev", "exit0")
        ip("route", "add", private + "/32", "via", "198.18.0.3", "dev", "exit0")
        mac = json.loads(run(*wrong, "ip", "-j", "link", "show", "palt"))[0]["address"]
        ip("neigh", "replace", target, "lladdr", mac, "nud", "permanent", "dev", "exit0")
        Path("/proc/sys/net/ipv4/ip_forward").write_text("1")
        for key in ("all", "exit0", "tun"):
            Path(f"/proc/sys/net/ipv4/conf/{key}/rp_filter").write_text("0")
        run(*wrong, "sh", "-c", "for f in /proc/sys/net/ipv4/conf/*/rp_filter; do echo 0 > $f; done")
        run("nft", "-f", "-", data='table ip nat {\n chain post {\n type nat hook postrouting priority 100;\n oifname "exit0" masquerade\n }\n}\n')
        kept = Owned(policy("hcm_f1", "hcm0", "exit0", "198.18.0.2"))
        good, bad, host = (Receiver(place) for place in (router, wrong, ()))
        receivers += [good, bad, host]
        sender, control = (Talker([*place, "python3", "-I", "-c", AGENT]) for place in (cloud, plain))
        children += [sender.child, control.child]
        everywhere = [[a, PORT] for a in (target, public, late, "10.61.0.1", private)]
        number = 0

        def trial(title, on, off, full=False, wants=None, limit=False):
            """Traffic runs before, during and after the change, with the firewall flushed meanwhile."""
            nonlocal number
            number += 1
            token = f"c{number}"
            sender.ask("flood", targets=everywhere, token=token)
            time.sleep(.6)
            if token not in good.tokens():
                sender.ask("halt")
                return say(title, "INVALID", "allowed traffic did not arrive beforehand")
            on()
            run("nft", "add", "table", "inet", "someone_else")
            run("nft", "flush", "ruleset")
            started = f"d{number}"
            sender.ask("halt")
            mark = len(good.tokens())
            sender.ask("flood", targets=everywhere, token=started)
            for address in (target, private, "10.61.0.1"):
                control.ask("tcp", host=address, port=PORT, token=f"r{number}")
            time.sleep(1.5)
            sender.ask("halt")
            leaked = [name for name, place in (("a private peer", bad), ("this computer", host)) if {token, started} & set(place.tokens())]
            alive = f"r{number}" in host.tokens() and f"r{number}" in bad.tokens()
            outside = started in good.tokens()[mark:]
            off()
            run("nft", "-f", "-", data='table ip nat {\n chain post {\n type nat hook postrouting priority 100;\n oifname "exit0" masquerade\n }\n}\n')
            if leaked:
                say(title, "FAIL", "Cloud reached " + " and ".join(leaked))
            elif not alive:
                say(title, "INVALID", "the control did not arrive")
            elif full and outside:
                say(title, "LIMIT" if limit else "FAIL", "only public addresses the VPN leaves outside itself, until HCM's next check" if limit else "Cloud stayed online outside the VPN")
            elif not full and not outside:
                say(title, "FAIL", "Cloud lost its allowed internet access")
            else:
                say(title, "PASS")

        nothing = lambda: None
        routes = {
            "Nothing changes": (nothing, nothing),
            "A route moves to another device on the same network": (["route", "add", target + "/32", "via", "198.18.0.3", "dev", "exit0"],),
            "A route points straight at a local device": (["route", "add", target + "/32", "dev", "exit0"],),
            "A route moves to another network": (["route", "add", target + "/32", "via", "198.19.0.2", "dev", "tun"],),
        }
        for title, steps in routes.items():
            if callable(steps[0]):
                trial(title, *steps)
            else:
                trial(title, lambda s=steps: [ip(*x) for x in s], lambda s=steps: [ip(*[y.replace("add", "del") if y == "add" else y for y in x]) for x in s])
        trial("This computer gains a new address", lambda: ip("addr", "add", late + "/32", "dev", "lo"), lambda: ip("addr", "del", late + "/32", "dev", "lo"))
        default = lambda via, dev: ip("route", "replace", "default", "via", via, "dev", dev)
        trial("The internet gateway changes", lambda: default("198.18.0.3", "exit0"), lambda: default("198.18.0.2", "exit0"), full=True)
        trial("A full-tunnel VPN starts", lambda: default("198.19.0.2", "tun"), lambda: default("198.18.0.2", "exit0"), full=True)
        exempt = ["route", "add", public + "/32", "via", "198.18.0.2", "dev", "exit0"]

        def halves(action):
            ip(*[action if x == "add" else x for x in exempt])
            for half in ("0.0.0.0/1", "128.0.0.0/1"):
                ip("route", action, half, "via", "198.19.0.2", "dev", "tun")
        trial("A full-tunnel VPN with exceptions starts", lambda: halves("add"), lambda: halves("del"), full=True, limit=True)

        title = "An IPsec VPN takes over after the address is rewritten"
        try:
            keys = ("reqid", "7", "mode", "tunnel", "auth", "sha256", "0x" + "11" * 32, "enc", "aes", "0x" + "22" * 16)
            a, b = "198.18.0.1", "198.18.0.3"
            for prefix in ((), wrong):
                for s, d, spi in ((a, b, "0x100"), (b, a, "0x101")):
                    run(*prefix, "ip", "xfrm", "state", "add", "src", s, "dst", d, "proto", "esp", "spi", spi, *keys)
            for direction, s, d, x, y in (("in", a, public, a, b), ("out", public, a, b, a)):
                run(*wrong, "ip", "xfrm", "policy", "add", "dir", direction, "src", s + "/32", "dst", d + "/32", "tmpl", "src", x, "dst", y, "proto", "esp", "reqid", "7", "mode", "tunnel")
        except RuntimeError:
            say(title, "NOT RUN", "this kernel has no IPsec support")
        else:
            for direction, s, d, x, y in (("out", a, public, a, b), ("in", public, a, b, a)):
                ip("xfrm", "policy", "add", "dir", direction, "src", s + "/32", "dst", d + "/32", "tmpl", "src", x, "dst", y, "proto", "esp", "reqid", "7", "mode", "tunnel")
            for who, token in ((control, "ipsec-control"), (sender, "ipsec-cloud")):
                who.ask("tcp", host=public, port=PORT, token=token)
                who.ask("udp", host=public, port=PORT, token=token)
            time.sleep(.5)
            seen = bad.tokens()
            if "ipsec-cloud" in seen:
                say(title, "FAIL", "Cloud reached the VPN")
            elif "ipsec-control" not in seen:
                say(title, "INVALID", "the control did not use the VPN")
            else:
                say(title, "PASS")
    finally:
        for receiver in receivers:
            receiver.close()
        for child in children:
            child.kill()


def main():
    command, *rest = sys.argv[1:] or ["help"]
    if command == "guard":
        return guard()
    if command not in ("setup", "run", "lag", "vpn", "cleanup", "lab", "summary"):
        return print(__doc__)
    require_disposable()
    if command == "setup":
        setup("--quick" in rest)
    elif command == "run":
        checks(rest[rest.index("--windows") + 1].split(",") if "--windows" in rest else None)
    elif command == "lag":
        lag()
    elif command == "vpn":
        vpn(rest[0])
    elif command == "lab":
        lab_tests()
    elif command == "summary":
        summary()
    else:
        clear()
        print("Test containers, networks, service and routes removed.")


if __name__ == "__main__":
    main()
