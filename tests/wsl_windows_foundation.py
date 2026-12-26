"""Windows side of the first WSL checks, on a disposable hosted runner. No Hermes and no real model.

first      which model servers HCM recognises at Windows' own addresses and what Cloud then reaches, opening the
           helper from Ubuntu, and the transfer pattern through WSL's NAT connection
installed  the paired helper with the installed service
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import product_fixture
from windows_model_route import Helper, Vendor

DISTRO, SOURCE = "Ubuntu-24.04", "/var/tmp/hcm-browser-source"
KINDS = ("ollama", "llama", "llama-key", "lmstudio", "lmstudio-token", "nas", "silent")
# Stands in for HCM's service. The helper connects to it, then proves itself with its certificate.
LISTEN = """
import hashlib, socket, ssl, sys, time
context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT); context.check_hostname = False; context.verify_mode = ssl.CERT_NONE
limit = time.monotonic() + 120
with socket.create_server(("127.0.0.1", 12431)) as listener:
    print("listening", flush=True)
    while (left := limit - time.monotonic()) > 0:
        listener.settimeout(left)
        try:
            raw, _ = listener.accept(); raw.settimeout(10)
            with context.wrap_socket(raw, server_hostname="localhost") as tls:
                print(hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest(), flush=True); raise SystemExit
        except OSError as error: print("retry " + type(error).__name__, flush=True)
"""


def wsl(*arguments, user="root", **options):
    return subprocess.run(["wsl.exe", "--distribution", DISTRO, "--user", user, "--cd", SOURCE, "--exec", *arguments],
                          text=True, errors="replace", **options)


def powershell(command):
    return subprocess.run(["powershell.exe", "-NoProfile", "-Command", command], check=True, capture_output=True, text=True).stdout.strip()


def identity():
    ethernet = powershell("$i = (Get-NetRoute -DestinationPrefix '0.0.0.0/0' | Sort-Object RouteMetric | Select-Object -First 1).InterfaceIndex; "
                          "(Get-NetIPAddress -AddressFamily IPv4 -InterfaceIndex $i | Select-Object -First 1).IPAddress")
    ports, seen = {kind: 31690 + number for number, kind in enumerate(KINDS)}, []
    powershell("New-NetFirewallRule -DisplayName hcm-products -Direction Inbound -Action Allow -Protocol TCP -LocalPort 31690-31699")
    listeners = product_fixture.serve("0.0.0.0", ports.items(), seen)
    try:
        done = wsl("env", "HCM_DISPOSABLE=1", "python3", "tests/cloud_boundary_proof.py", "--windows", ethernet, json.dumps(ports),
                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    finally:
        for listener in listeners:
            listener.close()
    print(done.stdout.replace(ethernet, "<ethernet>"), flush=True)
    done.check_returncode()
    # Windows' own record of what arrived. Cloud's markers name the address and server that it asked for.
    marked = [text.strip() for _, text in seen if not text.startswith("GET / HTTP/1.1\r\n")]
    cloud = [text for text in marked if not text.startswith("control-")]
    assert len(marked) - len(cloud) == 6 and len(cloud) == 4, marked
    assert all(text.startswith("opened-") and text.split("-", 3)[1:3] == text.rsplit("-", 2)[1:] for text in cloud), cloud
    print("PASS Windows servers are recognised by product, and Cloud's requests arrive only at the approved one", flush=True)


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
    query = ("ConvertTo-Json -Compress @(Get-CimInstance Win32_Process -Filter \"Name = 'powershell.exe'\" | Where-Object { $_.CommandLine -match "
             "'-ManagedModel' -and $_.ProcessId -ne $PID } | ForEach-Object { [pscustomobject]@{ id = $_.ProcessId; command = $_.CommandLine } })")
    assert not json.loads(powershell(query)), "A helper was already open."
    found = []
    with subprocess.Popen(["wsl.exe", "--distribution", DISTRO, "--user", "root", "--exec", "python3", "-c", LISTEN],
                          stdout=subprocess.PIPE, text=True) as listener:
        try:
            assert listener.stdout.readline().strip() == "listening"
            done = wsl("sh", "-c", "cd /home/hcm-window/hcm && exec python3 -c 'from hcm.server import windows_helper as w; print(w()); print(w(start=True))'",
                       user="hcm-window", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90)
            print(done.stdout, flush=True)
            done.check_returncode()
            lines = [line.strip() for line in listener.stdout]
            found = json.loads(powershell(query))
            print(lines, found, flush=True)
            assert lines and len(lines[-1]) == 64, "OPENING THE HELPER FAILED: it never connected to Ubuntu"
            script, = [item["command"] for item in found]
            assert "hcm-window" in script and "hermes-config-manager-windows.ps1" in script and "-ManagedModel" in script, script
            # The certificate that arrived in Ubuntu is the one this helper created for the Windows account.
            owned = powershell("$s = [Security.Cryptography.SHA256]::Create(); Get-ChildItem Cert:\\CurrentUser\\My | ForEach-Object "
                               "{ [BitConverter]::ToString($s.ComputeHash($_.RawData)).Replace('-', '').ToLower() }").split()
            assert lines[-1] in owned, "The connection did not come from this account's helper."
        finally:
            for item in found or json.loads(powershell(query)):
                subprocess.run(["taskkill", "/PID", str(item["id"]), "/T", "/F"], capture_output=True)
            listener.kill()
    print("PASS an ordinary Ubuntu user opened the helper from HCM's folder, and it made its secure connection to Ubuntu. "
          "Whether a person can see the window is for the Windows 11 check", flush=True)


def link_fixture(directory, port):
    """The disposable Windows login uses only a temporary synthetic status program."""
    binary = directory / ".lmstudio/bin/lms.exe"
    binary.parent.mkdir(parents=True)
    source = directory / "Status.cs"
    source.write_text(r"""
using System;
class Status {
    static int Main(string[] args) {
        if (String.Join(" ", args) != "link status --json --port PORT") return 1;
        Console.WriteLine(@"{""issues"":[""deviceDisabled""],""peers"":[],""status"":""offline""}");
        return 0;
    }
}
""".replace("PORT", str(port)))
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([compiler, "/nologo", "/out:" + str(binary), source], check=True, timeout=30)


def installed(directory, reboot=False):
    folder = directory / "windows-lmstudio"
    folder.mkdir()
    vendor, helper = Vendor("windows-lmstudio", folder), None
    try:
        link_fixture(directory, vendor.port)
        helper = Helper("powershell.exe", 12431, profile=directory)
        with subprocess.Popen(["wsl.exe", "--distribution", DISTRO, "--user", "root", "--cd", SOURCE, "--exec", "python3",
                               "tests/installed_model_route.py",
                               "--prepare-disconnected-wsl" if reboot else "--disposable-windows",
                               "hcm-browser-owner", "windows-lmstudio"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, errors="replace") as inside:
            inside.stdin.write(f"{helper.code} {vendor.port}\n")
            inside.stdin.flush()
            for line in inside.stdout:
                print(line, end="", flush=True)
                if line.strip() == "CLOSE-HELPER":
                    # Close between checks. Interrupting a paired report must stop Cloud.
                    helper.report_sent.clear()
                    if not helper.report_sent.wait(45):
                        inside.stdin.close()
                        raise AssertionError("No fresh paired listener report.")
                    helper.stop()
                    inside.stdin.write("closed\n")
                    inside.stdin.flush()
            assert inside.wait(60) == 0, "The installed helper exercise failed."
        assert vendor.seen() == ["installed WSL Windows model marker", "after service restart", "Windows server approval"], vendor.seen()
    except BaseException:
        print("Helper window:\n" + "".join(line for line in (helper.lines[-20:] if helper else []) if "Pairing code:" not in line), flush=True)
        raise
    finally:
        if helper:
            helper.stop()
        vendor.stop()


def installed_and_reboot(directory):
    if (os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted" or os.environ.get("RUNNER_OS") != "Windows"
            or os.environ.get("GITHUB_ACTIONS") != "true"):
        raise RuntimeError("Changing WSL mode requires a disposable hosted Windows runner.")
    installed(directory, reboot=True)
    config = Path.home() / ".wslconfig"
    previous = config.read_bytes() if config.exists() else None
    boot = ("cat", "/proc/sys/kernel/random/boot_id")
    before = wsl(*boot, capture_output=True, timeout=30, check=True).stdout.strip()
    subprocess.run(["wsl.exe", "--shutdown"], timeout=90, check=True)
    try:
        config.write_bytes(b"[wsl2]\r\nnetworkingMode=none\r\n")
        after = wsl(*boot, capture_output=True, timeout=90, check=True).stdout.strip()
        assert before and after and before != after, "WSL did not reboot."
        wsl("python3", "tests/installed_model_route.py", "--disconnected-wsl", "hcm-browser-owner",
            timeout=420, check=True)
    finally:
        if previous is None:
            config.unlink(missing_ok=True)
        else:
            config.write_bytes(previous)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("first", "installed", "installed-and-reboot"))
    stage = parser.parse_args().stage
    failures = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        directory = Path(tmp).resolve()
        # Each check answers a separate question, so one failure does not hide the others.
        last = installed_and_reboot if stage == "installed-and-reboot" else installed
        for check in ((identity, window, lambda: transfers(directory)) if stage == "first" else (lambda: last(directory),)):
            try:
                check()
            except (AssertionError, OSError, ValueError, subprocess.SubprocessError) as error:
                failures.append(repr(error)[:600])
                print("FAIL", failures[-1], flush=True)
    sys.exit(bool(failures))
