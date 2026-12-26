"""Prove that systemd keeps the Cloud boundary across stop, kill and restart. DISPOSABLE SYSTEMD HOST ONLY.

It runs the product's own unit settings and boundary code in a small stand-in service, without Docker or Hermes.
Run as root with HCM_DISPOSABLE=1.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hcm import cloud_boundary, managed_service

NAME = "hcm-boundary-proof.service"
UNIT = Path("/etc/systemd/system") / NAME
STATE = Path("/var/lib/hermes-config-manager")
RECORD = STATE / "proof.json"
NETWORK = "ab" * 32


def serve():
    stored = cloud_boundary.inherited()
    boundary = cloud_boundary.establish(NETWORK, stored, NAME)
    boundary.permit({("10.9.8.7", 8080)})
    boundary.check()
    if (STATE / "interrupt").exists():
        # Leave a second stored table, as a crash between storing and releasing would.
        (STATE / "interrupt").unlink()
        extra = cloud_boundary.Boundary(NETWORK)
        cloud_boundary.notify(f"FDSTORE=1\nFDNAME={extra.table}\nFDPOLL=0", [extra.fd])
        cloud_boundary.settle_notifications()
    RECORD.write_text(json.dumps({"table": boundary.table, "bridge": boundary.bridge, "rules": boundary.expected}))
    import signal
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    cloud_boundary.notify("READY=1")
    try:
        while True:
            time.sleep(1)
    finally:
        boundary.permit(())
        boundary.close()


def run(*args, check=True):
    done = subprocess.run(args, capture_output=True, text=True, timeout=90)
    if check and done.returncode:
        print(done.stdout + done.stderr, subprocess.run(["journalctl", "-u", NAME, "-n", "30", "--no-pager"],
                                                        capture_output=True, text=True).stdout)
        raise SystemExit(f"FAIL {' '.join(args)}")
    return done.stdout.strip()


def tables():
    return cloud_boundary.listed() & set(cloud_boundary.TABLES)


def expect(title, condition):
    print(("PASS  " if condition else "FAIL  ") + title, flush=True)
    if not condition:
        raise SystemExit(1)


def main():
    if os.geteuid() or os.environ.get("HCM_DISPOSABLE") != "1" or tables():
        raise SystemExit("Refused. Run as root on a disposable systemd computer with HCM_DISPOSABLE=1.")
    unit = managed_service.UNIT.replace("Requires=docker.service\nAfter=docker.service\n", "")
    unit = unit.replace("ReadWritePaths=/var/lib/docker\n", "")
    start = next(line for line in unit.splitlines() if line.startswith("ExecStart="))
    UNIT.write_text(unit.replace(start, f"ExecStart=/usr/bin/python3 -I {Path(__file__).resolve()} serve"))
    UNIT.chmod(0o644)
    try:
        run("systemctl", "daemon-reload")
        # As installed. systemd forgets a stopped unit that nothing refers to, and its stored descriptors with it.
        run("systemctl", "enable", "--now", NAME)
        first = tables()
        expect("One table is stored before the service is ready", len(first) == 1)
        record = json.loads(RECORD.read_text())
        try:
            cloud_boundary.verify_stored(record, NETWORK)
            expect("An approved server is refused for setup", False)
        except cloud_boundary.BoundaryRefused:
            expect("An approved server is refused for setup", True)
        run("nft", "flush", "ruleset")
        expect("A firewall flush leaves the table", tables() == first)
        run("systemctl", "stop", NAME)
        cloud_boundary.verify_stored(record, NETWORK)
        expect("Stop keeps the complete table and closes approved servers", tables() == first)
        run("systemctl", "daemon-reload")
        time.sleep(1)
        expect("Reloading systemd while stopped keeps it", tables() == first)
        run("systemctl", "start", NAME)
        second = tables()
        expect("Restart replaces it with one new table", len(second) == 1 and second != first)
        run("systemctl", "kill", "-s", "KILL", NAME)
        time.sleep(1)
        expect("A crash keeps the table", tables() == second)
        time.sleep(cloud_boundary.REMOTE_SECONDS + 1)  # systemd restarts it after five seconds and renews once.
        expect("The restarted service replaces it", len(tables()) == 1 and run("systemctl", "is-active", NAME) == "active")
        (STATE / "interrupt").touch()
        run("systemctl", "restart", NAME)
        expect("An interrupted restart leaves two complete tables", len(tables()) == 2)
        run("systemctl", "restart", NAME)
        expect("The next start keeps one and never none", len(tables()) == 1)
        run("systemctl", "stop", NAME)
        expect("The table is still there after the last stop", len(tables()) == 1)
        run("systemctl", "clean", "--what=fdstore", NAME)
        expect("Removal releases the stored table", not tables())
        print("RESULT all passed on", os.uname().release, run("systemctl", "--version").splitlines()[0])
    finally:
        run("systemctl", "disable", "--now", NAME, check=False)
        run("systemctl", "clean", "--what=fdstore", NAME, check=False)
        UNIT.unlink(missing_ok=True)
        RECORD.unlink(missing_ok=True)
        run("systemctl", "daemon-reload", check=False)


if __name__ == "__main__":
    serve() if sys.argv[1:] == ["serve"] else main()
