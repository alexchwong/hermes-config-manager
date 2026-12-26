"""Linux side of the Windows path probes. Reads one JSON command per line from Windows."""
import json, os, subprocess, sys, time
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[2])]
import cloud_boundary_proof as proof
from hcm import cloud_boundary

def say(**fields):
    print(json.dumps(fields), flush=True)

image, python = proof.small_image()
proof.clear()
network = proof.run("docker", "network", "create", proof.NETWORK)
proof.run("docker", "network", "create", proof.OTHER)
class Lab: pass
lab = Lab(); lab.image, lab.python = image, python
lab.member = proof.Lab.member.__get__(lab)
sender = proof.Lab.sender.__get__(lab)
boundary = cloud_boundary.Boundary(network)
lab.control = sender("control", proof.OTHER)
lab.cloud = sender("cloud", network and proof.NETWORK)
host = proof.Talker([sys.executable, "-I", "-c", proof.AGENT])
say(event="ready", mode=proof.run("wslinfo", "--networking-mode", check=False), kernel=os.uname().release,
    addresses=proof.run("ip", "-br", "addr").splitlines(), rules=proof.run("ip", "rule").splitlines(),
    routes=proof.run("ip", "route", "show", "table", "all").splitlines()[:60],
    nft=proof.run("nft", "--version"), systemd=proof.run("systemctl", "--version").splitlines()[0])
who = {"control": lab.control, "cloud": lab.cloud, "wsl": host}
for line in sys.stdin:
    q = json.loads(line)
    op = q.pop("op")
    try:
        if op == "send":
            say(result=who[q["who"]].ask(q["kind"], host=q["host"], port=q["port"], token=q["token"]))
        elif op == "flood":
            say(result=who[q["who"]].ask("flood", targets=q["targets"], token=q["token"]))
        elif op == "halt":
            say(result=who[q["who"]].ask("halt"))
        elif op == "probe":
            say(result=proof.probe(lab, boundary, q["host"], q["port"])[0])
        elif op == "route":
            say(result=proof.run("ip", "route", "get", q["host"], "from", lab.member("cloud"), "iif", boundary.bridge, check=False))
        elif op == "exit":
            break
    except Exception as error:
        say(result="error " + type(error).__name__ + " " + str(error)[:200])
boundary.close(); proof.clear(); say(event="closed")
