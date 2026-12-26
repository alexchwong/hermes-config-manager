"""Linux side of wsl-cloud-boundary.sh. Never flushes the firewall or touches another container."""
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import sys
import time
import traceback

sys.path[:0] = [str(Path(__file__).resolve().parent.parent), str(Path(__file__).resolve().parent)]
import cloud_boundary_proof as proof
from hcm import cloud_boundary

LMSTUDIO = 1234
KEEP = {"0.0.0.0", "127.0.0.1", "169.254.73.152", "10.255.255.254", "9.9.9.9"}
names, results = {}, []


def private(text):
    """Replace addresses that identify the owner's network with stable labels."""
    def label(match):
        value = match[0]
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            return value
        if value in KEEP or address.is_loopback or address in ipaddress.ip_network("172.16.0.0/12"):
            return value
        return names.setdefault(value, f"<ip-{len(names)}>")
    text = re.sub(r"\b(?:[0-9a-f]{2}:){5}[0-9a-f]{2}\b", "<mac>", str(text))
    text = re.sub(r"(?<![\w:])(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}(?![\w:])",
                  lambda m: m[0] if m[0] in ("::", "::1") else "<ipv6>", text)
    return re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", label, text)


def show(*items):
    print(private(" ".join(map(str, items))), flush=True)


def result(status, title, detail=""):
    results.append(status)
    show(f"{status:5} {title}" + (f"  | {detail}" if detail else ""))


def command(*argv):
    show("$", *argv)
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=15)
        for line in (done.stdout + done.stderr).strip().splitlines()[:40]:
            show("   ", line)
        return done.stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        show("   ", type(error).__name__)
        return ""


class Trial(proof.Lab):
    """Two temporary containers. Only the one called cloud is behind the boundary."""

    def __init__(self, folder, port):
        self.log, self.port = folder / "receiver.log", port
        self.host = None
        self.image, self.python = proof.small_image()
        proof.clear()
        self.network = proof.run("docker", "network", "create", proof.NETWORK)
        proof.run("docker", "network", "create", proof.OTHER)
        self.bridge = cloud_boundary.bridge_name(self.network)
        if not Path("/sys/class/net", self.bridge).exists():
            raise RuntimeError("Docker's networks are not in this Ubuntu. Docker Desktop is not supported by HCM.")
        self.gateway = proof.run("docker", "network", "inspect", "-f", "{{(index .IPAM.Config 0).Gateway}}", proof.NETWORK)
        self.boundary = cloud_boundary.Boundary(self.network)
        self.control = self.sender("control", proof.OTHER)
        self.cloud = self.sender("cloud", proof.NETWORK)
        self.wsl = proof.Talker([sys.executable, "-I", "-c", proof.AGENT])
        self.senders = {"wsl": self.wsl, "control": self.control, "cloud": self.cloud}
        self.number = 0

    def windows(self):
        # Only lines the receiver writes for real traffic. PowerShell errors are not deliveries.
        return re.findall(r"^(?:tcp|udp):\S*", self.log.read_text(errors="replace"), re.MULTILINE)

    def path(self, name, host, seen, port):
        """Send a marker from Ubuntu, an unprotected container and the protected one."""
        row = {}
        for who, sender in self.senders.items():
            self.number += 1
            token = f"m{self.number}{who}"
            answers = [sender.ask(kind, host=host, port=port, token=token) for kind in ("tcp", "udp")]
            time.sleep(.4)
            row[who] = {"tcp": answers[0], "arrived": [item.split(":")[0] for item in seen() if item.endswith(":" + token)]}
        before = len(seen())
        row["exposure test"] = proof.probe(self, self.boundary, host, port)[0]
        time.sleep(.3)
        row["exposure deliveries"] = len(seen()) - before
        reached = row["cloud"]["tcp"] == "connected" or row["cloud"]["arrived"] or row["exposure deliveries"]
        control = row["control"]["tcp"] == "connected" or row["control"]["arrived"]
        result("FAIL" if reached else "PASS" if control else "INFO", name,
               json.dumps(row) + ("" if reached or control else " | no container can reach this, even unprotected"))
        return row

    def connect_only(self, who, host, port):
        """Open and close a connection. Nothing is sent, so LM Studio receives no request."""
        if who == "wsl":
            try:
                socket.create_connection((host, port), timeout=2).close()
                return "connected"
            except OSError as error:
                return type(error).__name__
        code = ("import socket,sys\ntry:\n socket.create_connection((sys.argv[1],int(sys.argv[2])),2).close(); print('connected')\n"
                "except OSError as e: print(type(e).__name__)")
        return proof.run("docker", "exec", "hcm-boundary-" + who, self.python, "-I", "-c", code, host, str(port))


def checks(trial, facts):
    addresses = [(item["name"], item["address"]) for item in facts.get("addresses") or []]
    for name, address in addresses:
        if address not in KEEP:
            names[address] = f"<windows:{name}>"
    ready = re.search(r"^ready", trial.log.read_text(errors="replace"), re.MULTILINE) is not None
    result("PASS" if ready else "FAIL", "Windows test receiver started", "" if ready else trial.log.read_text(errors="replace")[:600])

    show("\n-- LM Studio, connection only")
    local = trial.connect_only("wsl", "127.0.0.1", LMSTUDIO)
    result("PASS" if local == "connected" else "INFO", "Ubuntu reaches LM Studio at 127.0.0.1:1234", local)
    for name, address in [("Docker bridge", trial.gateway), ("mirrored loopback gateway", "169.254.73.152"),
                          *[item for item in addresses if not item[1].startswith("127.")]]:
        row = {who: trial.connect_only(who, address, LMSTUDIO) for who in ("wsl", "control", "cloud")}
        row["exposure test"] = proof.probe(trial, trial.boundary, address, LMSTUDIO)[0]
        status = "FAIL" if row["cloud"] == "connected" else "PASS" if row["control"] == "connected" else "INFO"
        result(status, f"LM Studio through {name} {address}", json.dumps(row))

    show("\n-- Windows test receiver, open to the network on purpose")
    first = None
    for name, address in [("mirrored loopback gateway", "169.254.73.152"),
                          *[item for item in addresses if not item[1].startswith("127.")]]:
        row = trial.path(f"Windows through {name} {address}", address, trial.windows, trial.port)
        first = first or (name, address, row)
        show("    route from Cloud:", proof.run("ip", "route", "get", address, "from", trial.member("cloud"), "iif", trial.bridge, check=False).replace("\n", " "))
    trial.path("Windows through the Docker bridge", trial.gateway, trial.windows, trial.port)

    show("\n-- This Ubuntu")
    trial.host = proof.Receiver()
    row = trial.path("Ubuntu through the Docker bridge", trial.gateway, trial.host.seen, proof.PORT)
    result("PASS" if row["exposure test"] == "answered" and not row["exposure deliveries"] else "FAIL",
           "The exposure test gets a real answer and delivers nothing", row["exposure test"])
    internet = {who: trial.connect_only(who, "9.9.9.9", 53) for who in ("control", "cloud")}
    result("PASS" if internet["cloud"] == "connected" else "FAIL" if internet["control"] == "connected" else "INFO",
           "Cloud keeps its internet connection", json.dumps(internet))

    show("\n-- The protected service stops and restarts while Cloud is sending")
    targets = [[trial.gateway, proof.PORT], *[[address, trial.port] for _, address in addresses if not address.startswith("127.")]]
    trial.cloud.ask("flood", targets=targets, token="loss")
    kept = os.dup(trial.boundary.fd)
    trial.boundary.close()
    time.sleep(.5)
    held = trial.boundary.table in cloud_boundary.listed()
    trial.boundary = cloud_boundary.Boundary(trial.network)
    os.close(kept)
    time.sleep(.5)
    sent = trial.cloud.ask("halt")
    leaked = [item for item in trial.host.seen() + trial.windows() if item.endswith(":loss")]
    result("PASS" if held and not leaked and not sent["connected"] and sent["sent"] > 50 else "FAIL",
           "Nothing gets through", json.dumps({**sent, "kept": held, "leaked": leaked[:3]}))
    if first:
        again = trial.path("First Windows check repeated", first[1], trial.windows, trial.port)
        same = all(again[who]["tcp"] == first[2][who]["tcp"] for who in trial.senders)
        result("PASS" if same else "INFO", "Results stayed the same during the run")


def main():
    folder, port = Path(sys.argv[1]), int(sys.argv[2])
    show("===== BEGIN HCM WSL CHECK =====")
    trial = None
    try:
        raw = (folder / "windows.json").read_text(errors="replace")
        try:
            facts = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
        except ValueError:
            facts = {}
            show("Windows details could not be read:", raw[:600])
        for item in facts.get("addresses") or []:
            if item["address"] not in KEEP:
                names[item["address"]] = f"<windows:{item['name']}>"
        show("windows", json.dumps(facts))
        print("kernel", platform.release(), "| python", platform.python_version(), flush=True)
        mode = command("/usr/bin/wslinfo", "--networking-mode")
        command("nft", "--version")
        command("docker", "version", "--format", "{{.Server.Version}}")
        command("docker", "info", "--format", "{{.Driver}} {{.OperatingSystem}} {{.CgroupVersion}}")
        command("nft", "list", "tables")
        command("ip", "-br", "addr")
        command("ip", "rule")
        command("ip", "route", "show", "table", "all", "type", "unicast")
        result("INFO", "WSL networking mode", mode)
        trial = Trial(folder, port)
        command("nft", "-s", "list", "table", "inet", trial.boundary.table)
        show("")
        checks(trial, facts)
    except BaseException:
        results.append("ERROR")
        show("ERROR", traceback.format_exc()[-2500:])
        command("sh", "-c", "dmesg | tail -15")
    finally:
        if trial:
            if trial.host:
                trial.host.child.kill()
            trial.wsl.child.kill()
            trial.boundary.close()
        proof.clear()
        subprocess.run(["docker", "image", "rm", "-f", proof.SMALL], capture_output=True)
        left = cloud_boundary.listed() & set(cloud_boundary.TABLES)
        show("\ncleanup", "complete" if not left else f"left {sorted(left)}")
        show("SUMMARY", {status: results.count(status) for status in sorted(set(results))})
        show("===== END HCM WSL CHECK =====")
    raise SystemExit(any(status in ("FAIL", "ERROR") for status in results))


if __name__ == "__main__":
    main()
