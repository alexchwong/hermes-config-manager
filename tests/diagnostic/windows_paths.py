"""Windows side. A real Windows receiver and every address Windows owns. Synthetic markers only."""
import json, os, socket, subprocess, sys, threading, time

PORT, CLOSED = 31690, 31691
DISTRO = "Ubuntu-24.04"
label = sys.argv[1]
def expire():
    print("INVALID watchdog expired", flush=True)
    subprocess.run(["wsl.exe", "--shutdown"], timeout=60)
    os._exit(3)
watch = threading.Timer(270, expire); watch.daemon = True; watch.start()
seen, lock = [], threading.Lock()

def accept(server):
    while True:
        client, peer = server.accept()
        threading.Thread(target=read, args=(client, peer), daemon=True).start()

def read(client, peer):
    client.settimeout(2)
    data = b""
    try:
        data = client.recv(256); client.sendall(b"ok")
    except OSError:
        pass
    with lock:
        seen.append(("tcp", data.decode("latin1").strip(), peer[0]))
    client.close()

def datagrams():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("0.0.0.0", PORT))
    while True:
        try: data, peer = s.recvfrom(256)
        except OSError: continue
        with lock: seen.append(("udp", data.decode("latin1").strip(), peer[0]))

threading.Thread(target=accept, args=(socket.create_server(("0.0.0.0", PORT)),), daemon=True).start()
threading.Thread(target=datagrams, daemon=True).start()

def got(token):
    with lock: return sorted({(kind, peer) for kind, value, peer in seen if value == token})

def powershell(text):
    done = subprocess.run(["powershell", "-NoProfile", "-Command", text], capture_output=True, text=True, timeout=60)
    if done.returncode: print("POWERSHELL", done.stderr[-300:], flush=True)
    return done.stdout

def addresses():
    return [(a["IPAddress"], a["InterfaceAlias"]) for a in json.loads(powershell(
        "ConvertTo-Json @(Get-NetIPAddress -AddressFamily IPv4 | Select-Object IPAddress,InterfaceAlias)"))]

child = subprocess.Popen(["wsl.exe", "-d", DISTRO, "-u", "root", "--exec", "/usr/bin/timeout", "260", "/usr/bin/python3", "-u",
                          "/var/tmp/x1/tests/diagnostic/wsl_paths.py"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
def ask(**q):
    child.stdin.write(json.dumps(q) + "\n"); child.stdin.flush()
    line = child.stdout.readline()
    if not line: raise SystemExit("INVALID the Linux side stopped")
    return json.loads(line)["result"]

ready = json.loads(child.stdout.readline())
print(label, "ENVIRONMENT", json.dumps(ready, indent=1), flush=True)
print(label, "WINDOWS", addresses(), flush=True)
number = 0
def path(name, host):
    global number
    row = {"route": ask(op="route", host=host)}
    for who in ("wsl", "control", "cloud"):
        number += 1; token = f"m{number}{who}"
        row[who] = [ask(op="send", who=who, kind=kind, host=host, port=PORT, token=token) for kind in ("tcp", "udp")]
        time.sleep(.3); row[who].append(got(token))
    before = len(seen)
    row["probe open"] = ask(op="probe", host=host, port=PORT)
    row["probe closed"] = ask(op="probe", host=host, port=CLOSED)
    time.sleep(.3); row["probe deliveries"] = len(seen) - before
    print(label, "PATH", name, host, json.dumps(row), flush=True)
    return row

targets = [(alias, ip) for ip, alias in addresses()] + [("mirrored loopback gateway", "169.254.73.152"), ("dns tunnel", "10.255.255.254")]
first = path(*targets[0][:2])
for alias, ip in targets[1:]:
    path(alias, ip)

# Windows gains an address while both senders are running.
index = powershell("(Get-NetRoute -DestinationPrefix 0.0.0.0/0 | Sort-Object RouteMetric | Select-Object -First 1).InterfaceIndex").strip()
prefix = next((ip for ip, alias in addresses() if "Ethernet" in alias and "vEthernet" not in alias), None)
late = [prefix.rsplit(".", 1)[0] + ".251" if prefix else "10.1.0.251", "203.0.113.41"]
for address in late:
    length = 24 if address != "203.0.113.41" else 32
    for who in ("control", "cloud"): ask(op="flood", who=who, targets=[[address, PORT]], token="late" + who + address)
    time.sleep(1)
    powershell(f"New-NetIPAddress -IPAddress {address} -PrefixLength {length} -InterfaceIndex {index} -SkipAsSource $true -PolicyStore ActiveStore | Out-Null")
    time.sleep(12)
    owned = address in [ip for ip, _ in addresses()]
    halted = {who: ask(op="halt", who=who) for who in ("control", "cloud")}
    print(label, "LATE", address, json.dumps({"windows owns it": owned, "control": got("latecontrol" + address), "cloud": got("latecloud" + address), "counts": halted}), flush=True)
    path("late address", address)
    powershell(f"Remove-NetIPAddress -IPAddress {address} -Confirm:$false")
again = path(targets[0][0] + " repeated", targets[0][1])
same = all(first[key] == again[key] for key in ("probe open", "probe closed")) and all(bool(first[w][2]) == bool(again[w][2]) for w in ("wsl", "control", "cloud"))
leaked = [item for item in seen if "cloud" in item[1]]
print(label, "SUMMARY repeat", "stable" if same else "UNRELIABLE", "| Cloud deliveries", leaked, flush=True)
child.stdin.write('{"op": "exit"}\n'); child.stdin.flush(); child.wait(60)
os._exit(0)
