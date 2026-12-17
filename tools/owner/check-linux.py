#!/usr/bin/env python3
"""Read-only owner checks for an Ubuntu VM or a WSL2 Ubuntu guest."""
import argparse
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

REVISION = "587df3f409c33249a3fbf87fc59f4509d0973f00"
DIGEST = "7f1eebb4b64d6d4920dc14136cac17359b53dcccdfe235ff8ca49f848074065b"
MODEL = "qwen2.5-0.5b-instruct"
MANUAL = {
    "AC1.2": "Observe the real popup, authentication, cancellation and ticket cleanup.",
    "AC1.3": "Compare original and resulting config and inspect recovery after a failed write.",
    "AC1.4": "Inspect installed assets and confirm the read-only discovery boundary.",
    "AC1.6": "Complete vendor installs and interrupted recovery through the GUI.",
    "AC1.7": "Observe gateway persistence after logout, reboot or Windows sign-in.",
    "AC2.1-2.10": "Exercise the agents, confinement, skill, dispatch and credential checklist.",
    "AC3.1-3.4": "Run the applicable default-agent, model context, watchdog and update checks.",
    "AC4.1": "Exercise legacy llmster migration only if included in the owner test scope.",
    "AC4.2-4.5": "Exercise replacement, selected removal, recovery and repair in disposable state.",
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, destination):
        return None


def now():
    return datetime.now(timezone.utc).isoformat()


def command(*argv, timeout=10):
    try:
        result = subprocess.run(argv, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=timeout, check=False)
        return result.returncode, result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None, ""


def probe_json(endpoint, path, *, token=None, data=None, headers=None, timeout=5):
    fields = {"Content-Type": "application/json", **(headers or {})}
    if token:
        fields["X-HCM-Token"] = token
    request = Request(endpoint + path, headers=fields,
                      data=json.dumps(data).encode() if data is not None else None)
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, json.loads(response.read(262144))
    except HTTPError as error:
        return error.code, None
    except (OSError, ValueError):
        return None, None


def loopback_port(port):
    status, output = command("ss", "-H", "-ltn", f"sport = :{port}")
    addresses = [line.split()[3] for line in output.splitlines() if len(line.split()) >= 4]
    return None if status != 0 else addresses


def examine(args, add):
    wsl = "microsoft" in platform.release().lower()
    add("Host environment", "AC1.1", "PASS" if wsl == (args.platform == "wsl") else "FAIL",
        "WSL kernel detected." if wsl else "Native Linux kernel detected.")
    release = platform.freedesktop_os_release()
    supported = release.get("ID") == "ubuntu" and tuple(map(int, release.get("VERSION_ID", "0").split("."))) >= (24, 4)
    add("Ubuntu version", "AC1.1", "PASS" if supported else "FAIL",
        release.get("PRETTY_NAME", "OS version unavailable."))
    if args.source:
        status, revision = command("git", "-C", str(args.source), "rev-parse", "HEAD")
        clean = command("git", "-C", str(args.source), "diff", "--quiet", "HEAD", "--")[0] == 0
        valid = status == 0 and revision == REVISION and clean
        add("Candidate source revision", "AC1.6", "PASS" if valid else "FAIL",
            f"Expected clean tracked source at {REVISION}.")
        if not valid:
            return
    else:
        with args.archive.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != DIGEST:
            add("Candidate ZIP", "AC1.6", "FAIL", f"Observed SHA-256 {digest}. Expected {DIGEST}. Further checks skipped.")
            return
        add("Candidate ZIP", "AC1.6", "PASS", f"SHA-256 {digest}.")
    systemd = Path("/proc/1/comm").read_text().strip() == "systemd"
    add("PID 1", "AC1.5", "PASS" if systemd else "FAIL", "systemd" if systemd else "PID 1 is not systemd.")
    popup = bool(shutil.which("xterm") and (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")))
    add("Popup prerequisites", "AC1.2", "PASS" if popup else "BLOCKED",
        "Graphical session and xterm detected." if popup else "Open a graphical guest session with xterm installed.")
    if wsl:
        wslg = Path("/mnt/wslg").is_dir()
        add("WSLg mount", "AC1.2", "PASS" if wslg else "FAIL", "/mnt/wslg is present." if wslg else "/mnt/wslg is missing.")
        if args.phase == "ready":
            mounted = any(row.split()[4] == "/mnt/c" for row in Path("/proc/self/mountinfo").read_text().splitlines())
            add("Windows drive automount", "AC1.5", "FAIL" if mounted else "PASS", f"/mnt/c mounted: {mounted}.")
            interop = Path("/proc/sys/fs/binfmt_misc/WSLInterop")
            evidence = interop.read_text().splitlines()[:1] if interop.exists() else []
            registry = Path("/proc/sys/fs/binfmt_misc/status").is_file()
            add("Interop registration", "AC1.5", "FAIL" if evidence == ["enabled"] else ("PASS" if registry else "BLOCKED"),
                "Enabled interop handler detected." if evidence == ["enabled"] else
                "No enabled interop handler shown." if registry else "binfmt registrations unavailable. Verify interop manually.")
    if args.phase == "ready":
        _, linger = command("loginctl", "show-user", "-p", "Linger", "--value", str(os.getuid()))
        add("User linger", "AC1.7", "PASS" if linger == "yes" else "FAIL", f"Linger: {linger if linger in {'yes', 'no'} else 'unknown'}.")
        _, gateway = command("systemctl", "--user", "is-active", "hermes-gateway.service")
        add("Gateway at time of check", "AC1.7", "PASS" if gateway == "active" else "FAIL",
            f"User gateway: {gateway if gateway in {'active', 'inactive', 'failed'} else 'unknown'}. Persistence is a separate check.")
        docker = ["docker", "--host", "unix:///var/run/docker.sock"]
        result, engine = command(*docker, "info", "--format", "{{.OperatingSystem}}")
        local_engine = result == 0 and engine.startswith("Ubuntu")
        add("In-distro Docker engine", "AC1.6", "PASS" if local_engine else "BLOCKED",
            "The local socket reports an Ubuntu engine." if local_engine else "Ubuntu Docker engine was not confirmed.")
        result, image = command(*docker, "image", "inspect", "--format", "{{.Id}}", "nousresearch/hermes-sandbox:desktop")
        found = result == 0 and re.fullmatch(r"sha256:[a-f0-9]{64}", image)
        add("Standard sandbox image", "AC1.6", "PASS" if found else "NOT RUN",
            image if found else "Standard tag unavailable. Verify any alternate image in the app.")
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "hermes-config-manager"
    directories = list(state.glob("*-backup"))
    if directories:
        invalid = sum(1 for base in directories if base.is_symlink() or not base.is_dir()
                      or base.stat().st_uid != os.getuid() or stat.S_IMODE(base.stat().st_mode) != 0o700)
        add("Private backup directories", "AC1.3", "FAIL" if invalid else "PASS",
            f"Observed {len(directories)} backup directories. Unexpected ownership or mode: {invalid}.")
    else:
        add("Private backup directories", "AC1.3", "NOT RUN", "No backup directory was observed.")
    if args.ssh_port:
        addresses = loopback_port(args.ssh_port)
        expected = [f"127.0.0.1:{args.ssh_port}"]
        add("WSL Desktop SSH listener", "AC1.8", "PASS" if addresses == expected else "FAIL",
            f"Expected {expected[0]}. Matching listeners: {len(addresses) if addresses is not None else 'unknown'}.")
        port22 = loopback_port(22)
        add("Unexpected SSH port 22", "AC1.8", "BLOCKED" if port22 is None else "FAIL" if port22 else "PASS",
            f"Listeners on port 22: {len(port22) if port22 is not None else 'unknown'}.")
    if args.app:
        try:
            address = urlsplit(getpass.getpass("Paste the app's printed loopback URL (input hidden): "))
            if (address.scheme != "http" or address.hostname != "127.0.0.1" or not address.port
                    or address.username or address.password or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", address.fragment)):
                raise ValueError
        except ValueError:
            add("App request boundaries", "AC1.1", "BLOCKED", "A valid tokenized loopback URL was not supplied.")
        else:
            endpoint = f"http://127.0.0.1:{address.port}"
            addresses = loopback_port(address.port)
            add("App TCP binding", "AC1.1", "PASS" if addresses == [endpoint[7:]] else "FAIL",
                "The selected app port must have exactly one IPv4 loopback listener.")
            for label, token, headers, expected in (
                ("Authorized overview", address.fragment, {}, 200),
                ("No token", None, {}, 403),
                ("Foreign Origin", address.fragment, {"Origin": "https://other.invalid"}, 403),
                ("Foreign Host", address.fragment, {"Host": "other.invalid"}, 403),
            ):
                status, _ = probe_json(endpoint, "/api/overview", token=token, headers=headers)
                add(label, "AC1.1", "PASS" if status == expected else "FAIL", f"HTTP {status or 'unavailable'}. Expected {expected}.")
    if args.model_id:
        model = args.model_id
        if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,160}", model):
            raise ValueError("The model ID must match the identifier shown by lms.")
        status, listing = probe_json("http://127.0.0.1:1234", "/v1/models")
        entries = listing.get("data") if isinstance(listing, dict) else None
        found = any(isinstance(row, dict) and row.get("id") == model for row in entries or []) if isinstance(entries, list) else False
        add("Small-model endpoint", "AC3.1", "PASS" if found else "BLOCKED",
            f"HTTP {status or 'unavailable'}. Selected model present: {found}.")
        if found:
            status, reply = probe_json("http://127.0.0.1:1234", "/v1/chat/completions", timeout=45,
                                       data={"model": model, "max_tokens": 8, "temperature": 0,
                                             "messages": [{"role": "user", "content": "Reply with exactly OK"}]})
            try:
                passed = reply["choices"][0]["message"]["content"].strip() == "OK"
            except (AttributeError, IndexError, KeyError, TypeError):
                passed = False
            add("Direct small-model generation", "AC3.1", "PASS" if passed else "FAIL",
                f"HTTP {status or 'unavailable'}. Exact OK: {passed}. Default Hermes agent and CPU/GPU remain separate checks.")
    else:
        add("Small-model probe", "AC3.1", "NOT RUN", f"Opt in with --model-id after loading {MODEL} or providing the actual ID.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=("native", "wsl"), required=True)
    package = parser.add_mutually_exclusive_group(required=True)
    package.add_argument("--archive", type=Path)
    package.add_argument("--source", type=Path, help="Verify and check a pinned source checkout.")
    parser.add_argument("--phase", choices=("preflight", "ready"), default="preflight")
    parser.add_argument("--app", action="store_true", help="Prompt for the running app's URL without recording its token.")
    parser.add_argument("--ssh-port", type=int, choices=range(1024, 65536), metavar="PORT")
    parser.add_argument("--model-id", help="Opt in to a generation probe on a running loopback model.")
    parser.add_argument("--output", type=Path, default=Path("report/owner"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    started = now()
    entries = []

    def add(name, criterion, status, evidence):
        entries.append({"name": name, "criterion": criterion, "status": status, "evidence": evidence})

    try:
        examine(args, add)
    except KeyboardInterrupt:
        add("Check interrupted", "Runner", "BLOCKED", "Interrupted by the operator.")
    except (OSError, ValueError) as error:
        add("Check stopped", "Runner", "BLOCKED", f"{type(error).__name__}. Verify input paths and guest tools.")
    finally:
        for criterion, instruction in MANUAL.items():
            add("Owner observation", criterion, "NOT RUN", instruction)
        report = {"schema": 1, "candidate": REVISION, "expectedSha256": DIGEST if args.archive else None,
                  "input": "archive" if args.archive else "source", "platform": args.platform,
                  "phase": args.phase, "kernel": platform.release(), "startedUtc": started, "finishedUtc": now(),
                  "results": entries}
        directory = args.output / f"{args.platform}-{args.phase}-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}"
        directory.mkdir(mode=0o700)
        for filename, text in (("results.json", json.dumps(report, indent=2)),
                               ("results.txt", "\n".join([f"Candidate {REVISION}", f"Started {started}",
                                *[f"{row['status']} | {row['criterion']} | {row['name']} | {row['evidence']}" for row in entries]]))):
            path = directory / filename
            with path.open("x", encoding="utf-8") as stream:
                os.fchmod(stream.fileno(), stat.S_IRUSR | stat.S_IWUSR)
                stream.write(text + "\n")
        print(directory)
    return 1 if any(row["status"] == "FAIL" for row in entries) else 2 if any(row["status"] == "BLOCKED" for row in entries) else 0


if __name__ == "__main__":
    sys.exit(main())
