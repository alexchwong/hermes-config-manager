"""Windows side of the first WSL checks, on a disposable hosted runner. No Hermes and no real model.

first      the one-hop test, the transfer pattern through WSL's NAT connection, and opening the helper window
installed  the paired helper with the installed service
"""
import argparse
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

from windows_model_route import Helper, Vendor, until

DISTRO, SOURCE = "Ubuntu-24.04", "/var/tmp/hcm-browser-source"
OPEN, CLOSED = 31690, 31691
IDENTIFY = """
import json, socket, subprocess, sys
sys.path.insert(0, ".")
from hcm import cloud_boundary as b
ethernet, opened, closed = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
gateway = b.windows_gateway()
public = next(row[4][0] for row in socket.getaddrinfo("archive.ubuntu.com", 80, socket.AF_INET, socket.SOCK_STREAM))
targets = [[gateway, opened], [gateway, closed], [ethernet, opened], [ethernet, closed], [public, 80], [public, 81]]
for number in range(3):
    print(json.dumps({"mode": b.network_mode(), "routes": {a: b.route(a) for a in (gateway, ethernet, public)},
                      "one hop": [[("gateway", "gateway", "ethernet", "ethernet", "public", "public")[i], row[1], row[2]]
                                  for i, row in enumerate(sorted(b.one_shot(b.HOP_TEST, [gateway, targets], 3), key=lambda r: targets.index(r[:2])))]}),
          flush=True)
"""


def wsl(*arguments, user="root", **options):
    return subprocess.run(["wsl.exe", "--distribution", DISTRO, "--user", user, "--cd", SOURCE, "--exec", *arguments],
                          text=True, errors="replace", **options)


def powershell(command):
    return subprocess.run(["powershell.exe", "-NoProfile", "-Command", command], check=True, capture_output=True, text=True).stdout.strip()


def identity():
    ethernet = powershell("$i = (Get-NetRoute -DestinationPrefix '0.0.0.0/0' | Sort-Object RouteMetric | Select-Object -First 1).InterfaceIndex; "
                          "(Get-NetIPAddress -AddressFamily IPv4 -InterfaceIndex $i | Select-Object -First 1).IPAddress")
    powershell(f"New-NetFirewallRule -DisplayName hcm-one-hop -Direction Inbound -Action Allow -Protocol TCP -LocalPort {OPEN},{CLOSED}")
    accepted = []
    with socket.create_server(("0.0.0.0", OPEN)) as listener:
        def accept():
            while True:
                try:
                    client, _ = listener.accept()
                except OSError:
                    return
                with client:
                    client.settimeout(1)
                    try:
                        accepted.append(client.recv(16))
                    except OSError:
                        accepted.append(b"")
        threading.Thread(target=accept, daemon=True).start()
        done = wsl("python3", "-c", IDENTIFY, ethernet, str(OPEN), str(CLOSED), stdout=subprocess.PIPE, timeout=90)
        print(done.stdout.replace(ethernet, "<ethernet>"), flush=True)
        done.check_returncode()
        time.sleep(1.5)
    rows = [json.loads(line) for line in done.stdout.splitlines()]
    assert all(row["mode"] == "nat" for row in rows)
    wanted = ["own", "own", "own", "own", "remote", "remote"]
    for row in rows:
        assert [item[2] for item in row["one hop"]] == wanted, ("ONE-HOP TEST FAILED", row["one hop"])
    assert not any(accepted), "The one-hop test sent data."
    print("PASS Windows answers for its own addresses and reports time exceeded for a computer behind it", flush=True)


def transfers(directory):
    folder = directory / "windows-ollama"
    folder.mkdir()
    vendor, helper = Vendor("windows-ollama", folder), None
    try:
        helper = Helper("powershell.exe", 12431)
        wsl("python3", "tests/windows_model_route.py", "--hold", vendor.id, input=helper.code + "\n", timeout=400, check=True)
    except BaseException:
        print("Helper window:\n" + "".join(helper.lines[-20:] if helper else []), flush=True)
        raise
    finally:
        if helper:
            helper.stop()
        vendor.stop()


def window():
    """The ordinary Ubuntu user opens the helper from HCM's own folder, as the button does."""
    wsl("sh", "-ec", "id hcm-window 2>/dev/null || useradd --create-home hcm-window; rm -rf /home/hcm-window/hcm; mkdir /home/hcm-window/hcm; "
        "cp -r hcm hermes-config-manager-windows.ps1 /home/hcm-window/hcm/; chown -R hcm-window /home/hcm-window/hcm", check=True, timeout=60)
    query = ("Get-CimInstance Win32_Process -Filter \"Name = 'powershell.exe'\" | Where-Object { $_.CommandLine -match '-ManagedModel' -and "
             "$_.ProcessId -ne $PID } | ForEach-Object { $p = Get-Process -Id $_.ProcessId; "
             "[pscustomobject]@{ id = $p.Id; title = $p.MainWindowTitle; window = [int64]$p.MainWindowHandle; command = $_.CommandLine } } | ConvertTo-Json -Compress")
    assert not powershell(query), "A helper window was already open."
    done = wsl("sh", "-c", "cd /home/hcm-window/hcm && exec python3 -c 'from hcm.server import windows_helper as w; print(w()); print(w(start=True))'",
               user="hcm-window", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90)
    print(done.stdout, flush=True)
    done.check_returncode()
    found = {}

    def shown():
        text = powershell(query)
        found.update(json.loads(text) if text else {})
        # The script sets this title itself, so it ran from the Ubuntu folder.
        return found.get("window") and "HCM Windows helper" in (found.get("title") or "")
    try:
        until(shown, 60, "OPENING THE HELPER FAILED")
    finally:
        print(found, flush=True)
        if found.get("id"):
            subprocess.run(["taskkill", "/PID", str(found["id"]), "/T", "/F"], capture_output=True)
    print("PASS an ordinary Ubuntu user opened the helper window from HCM's folder", flush=True)


def installed(directory):
    folder = directory / "windows-lmstudio"
    folder.mkdir()
    vendor, helper = Vendor("windows-lmstudio", folder), None
    try:
        helper = Helper("powershell.exe", 12431)
        with subprocess.Popen(["wsl.exe", "--distribution", DISTRO, "--user", "root", "--cd", SOURCE, "--exec", "python3",
                               "tests/installed_model_route.py", "--disposable-windows", "hcm-browser-owner", "windows-lmstudio"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, errors="replace") as inside:
            inside.stdin.write(f"{helper.code} {vendor.port}\n")
            inside.stdin.flush()
            for line in inside.stdout:
                print(line, end="", flush=True)
                if line.strip() == "CLOSE-HELPER":
                    helper.stop()
                    inside.stdin.write("closed\n")
                    inside.stdin.flush()
            assert inside.wait(60) == 0, "The installed helper exercise failed."
        assert vendor.seen() == ["installed WSL Windows model marker", "after service restart"], vendor.seen()
    except BaseException:
        print("Helper window:\n" + "".join(helper.lines[-20:] if helper else []), flush=True)
        raise
    finally:
        if helper:
            helper.stop()
        vendor.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("first", "installed"))
    stage = parser.parse_args().stage
    failures = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        directory = Path(tmp).resolve()
        # Each check answers a separate question, so one failure does not hide the others.
        for check in ((identity, lambda: transfers(directory), window) if stage == "first" else (lambda: installed(directory),)):
            try:
                check()
            except (AssertionError, OSError, ValueError, subprocess.SubprocessError) as error:
                failures.append(repr(error)[:600])
                print("FAIL", failures[-1], flush=True)
    sys.exit(bool(failures))
