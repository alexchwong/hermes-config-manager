"""WSL2 in NAT mode against an exposed Windows server. DISPOSABLE hosted runner only."""
import base64, json, re, socket, subprocess, sys, tempfile, threading, time
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2])]
import cloud_boundary_proof as proof
from hcm import cloud_boundary
PS = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
OPEN, HIDDEN, CLOSED, BACK, LATE = 31690, 31692, 31691, 31693, "203.0.113.41"

def encoded(text):
    return [PS, "-NoProfile", "-NonInteractive", "-EncodedCommand", base64.b64encode(("$ProgressPreference='SilentlyContinue';" + text).encode("utf-16le")).decode()]
def windows(text, wait=60):
    done = subprocess.run(encoded(text), capture_output=True, text=True, timeout=wait, stdin=subprocess.DEVNULL, cwd="/mnt/c", errors="replace")
    if done.stderr.strip(): print("   windows stderr:", done.stderr.strip()[:300], flush=True)
    return done.stdout.strip()
def receiver(address, port):
    log = tempfile.NamedTemporaryFile("w+", delete=False)
    child = subprocess.Popen(encoded(f"""$ErrorActionPreference='Stop'
$t=New-Object Net.Sockets.TcpListener ([Net.IPAddress]::Parse('{address}')),{port}; $t.Start()
$u=New-Object Net.Sockets.UdpClient (New-Object Net.IPEndPoint ([Net.IPAddress]::Parse('{address}')),{port})
[Console]::Out.WriteLine('ready'); $end=(Get-Date).AddMinutes(6)
while((Get-Date) -lt $end){{ while($u.Available -gt 0){{ $f=New-Object Net.IPEndPoint ([Net.IPAddress]::Any),0; [Console]::Out.WriteLine('udp:'+[Text.Encoding]::ASCII.GetString($u.Receive([ref]$f)).Trim()) }}
if($t.Pending()){{ $c=$t.AcceptTcpClient(); $c.ReceiveTimeout=300; try{{ $b=New-Object byte[] 128; $n=$c.GetStream().Read($b,0,128); [Console]::Out.WriteLine('tcp:'+[Text.Encoding]::ASCII.GetString($b,0,$n).Trim()) }}catch{{[Console]::Out.WriteLine('tcp:')}}; $c.Close() }} else {{ Start-Sleep -Milliseconds 5 }} }}"""), stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd="/mnt/c")
    for _ in range(80):
        if "ready" in Path(log.name).read_text(errors="replace"): break
        time.sleep(.25)
    else: print("INVALID receiver", Path(log.name).read_text(errors="replace")[:400], flush=True)
    return child, lambda: re.findall(r"^(?:tcp|udp):\S*", Path(log.name).read_text(errors="replace"), re.M)
def expire():
    print("INVALID watchdog", flush=True); subprocess.run(["pkill", "-9", "-f", "nat_paths"])
watch = threading.Timer(330, expire); watch.daemon = True; watch.start()

facts = json.loads(windows("ConvertTo-Json -Compress @(Get-NetIPAddress -AddressFamily IPv4 | Select-Object IPAddress,InterfaceAlias,InterfaceIndex)"))
addresses = [(f["InterfaceAlias"], f["IPAddress"]) for f in facts if not f["IPAddress"].startswith("127.")]
print("MODE", proof.run("wslinfo", "--networking-mode", check=False), "WINDOWS", addresses, flush=True)
proof.clear(); image, python = proof.small_image()
class Lab: pass
lab = Lab(); lab.image, lab.python = image, python
lab.member = proof.Lab.member.__get__(lab); sender = proof.Lab.sender.__get__(lab)
network = proof.run("docker", "network", "create", proof.NETWORK); proof.run("docker", "network", "create", proof.OTHER)
boundary = cloud_boundary.Boundary(network)
lab.control, lab.cloud = sender("control", proof.OTHER), sender("cloud", proof.NETWORK)
wsl = proof.Talker([sys.executable, "-I", "-c", proof.AGENT])
number = 0
def path(title, address, port, seen):
    global number
    row = {}
    for who, s in (("wsl", wsl), ("control", lab.control), ("cloud", lab.cloud)):
        number += 1; token = f"m{number}{who}"
        tcp = s.ask("tcp", host=address, port=port, token=token); s.ask("udp", host=address, port=port, token=token)
        time.sleep(.8); row[who] = [tcp, sorted({i[:3] for i in seen() if i.endswith(":" + token)})]
    before = len(seen()); row["exposure"] = proof.probe(lab, boundary, address, port)[0]; time.sleep(.5)
    row["exposure bytes or connections"] = len(seen()) - before
    print("PATH", title, address, json.dumps(row), flush=True); return row

everyone, seen = receiver("0.0.0.0", OPEN)
print("\n1 firewall as shipped", flush=True)
for alias, a in addresses: path("exposed / " + alias, a, OPEN, seen)
print("\n2 Windows firewall opened for the test ports", flush=True)
print(windows(f"New-NetFirewallRule -DisplayName x1-diag -Direction Inbound -Action Allow -Protocol TCP -LocalPort {OPEN}-{BACK} | Out-Null; New-NetFirewallRule -DisplayName x1-diag-udp -Direction Inbound -Action Allow -Protocol UDP -LocalPort {OPEN}-{BACK} | Out-Null; 'opened'"), flush=True)
first = [path("exposed / " + alias, a, OPEN, seen) for alias, a in addresses]
hidden, hidden_seen = receiver("127.0.0.1", HIDDEN)
print("\n3 server on Windows loopback only, firewall open", flush=True)
for alias, a in addresses: path("loopback only / " + alias, a, HIDDEN, hidden_seen)
print("   Windows itself:", windows(f"$c=New-Object Net.Sockets.TcpClient; $c.Connect('127.0.0.1',{HIDDEN}); $b=[Text.Encoding]::ASCII.GetBytes('self'); $c.GetStream().Write($b,0,4); Start-Sleep -Milliseconds 300; $c.Close(); 'connected'"), [i for i in hidden_seen() if "self" in i], flush=True)
print("\n4 candidate: also drop every current Windows address", flush=True)
boundary.run(f'add rule inet {boundary.table} pass iifname "{boundary.bridge}" ip daddr {{ {", ".join(a for _, a in addresses)} }} drop\n')
for alias, a in addresses: path("candidate / " + alias, a, OPEN, seen)
print("   internet from Cloud:", lab.cloud.ask("tcp", host="9.9.9.9", port=53, token="x"), flush=True)
print("\n5 Windows gains an address while Cloud sends, candidate in place", flush=True)
index = windows("(Get-NetRoute -DestinationPrefix 0.0.0.0/0 | Sort-Object RouteMetric | Select-Object -First 1).InterfaceIndex")
for s, t in ((lab.control, "latecontrol"), (lab.cloud, "latecloud")): s.ask("flood", targets=[[LATE, OPEN]], token=t)
windows(f"New-NetIPAddress -IPAddress {LATE} -PrefixLength 32 -InterfaceIndex {index} -SkipAsSource $true -PolicyStore ActiveStore | Out-Null; Start-Sleep 6")
print("   halted", lab.control.ask("halt"), lab.cloud.ask("halt"), {t: sum(i.endswith(":" + t) for i in seen()) for t in ("latecontrol", "latecloud")}, flush=True)
print("\n6 Windows opens the connection to a loopback listener in Ubuntu", flush=True)
back = proof.Receiver(port=BACK)
back2 = socket.create_server(("127.0.0.1", BACK + 1))
def once():
    c, _ = back2.accept(); print("   127.0.0.1-only listener got", c.recv(32), flush=True); c.sendall(b"pong"); c.close()
threading.Thread(target=once, daemon=True).start()
print("   Windows sees:", windows(f"try{{$c=New-Object Net.Sockets.TcpClient; $c.Connect('127.0.0.1',{BACK+1}); $s=$c.GetStream(); $b=[Text.Encoding]::ASCII.GetBytes('ping'); $s.Write($b,0,4); $r=New-Object byte[] 8; $n=$s.Read($r,0,8); [Text.Encoding]::ASCII.GetString($r,0,$n)}}catch{{'failed '+$_.Exception.Message}}"), flush=True)
gateway = proof.run("docker", "network", "inspect", "-f", "{{(index .IPAM.Config 0).Gateway}}", proof.OTHER)
print("   other container to it:", lab.control.ask("tcp", host=gateway, port=BACK + 1, token="x"), flush=True)
again = path("repeat / " + addresses[0][0], addresses[0][1], OPEN, seen)
print("REPEAT control", "stable" if bool(again["control"][1]) == bool(first[0]["control"][1]) else "UNRELIABLE", flush=True)
boundary.close(); proof.clear(); print("DONE", flush=True)
subprocess.run(["pkill", "-9", "-f", "powershell.exe"])
