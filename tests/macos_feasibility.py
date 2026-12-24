"""Boot a disposable ARM64 Linux guest under QEMU TCG on a hosted Mac, run Hermes in it and report bounded evidence.

Hosted use only: the workflow "macOS feasibility · Re-run all jobs" runs it. See tests/README.md.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time

import macos_feasibility_probe as probe

ROOT = Path(__file__).resolve().parents[1]
IMAGE_NAME = "ubuntu-26.04-server-cloudimg-arm64.img"
IMAGE_BASE = "https://cloud-images.ubuntu.com/releases/resolute/release-20261212/"
IMAGE_SHA256 = "7fd0f52ad740e2ab1b174b3019eded655ed9334a5815098eb0e8c0056b9ee950"
HERMES_COMMIT = "bfc3c81caa2837c53baa6930c3c9a458b1c0acc0"
BUDGET = 54 * 60  # The job stops at 60 minutes. Leave time for cleanup and publication.
BOOT_LIMIT = 10 * 60
SHUTDOWN_LIMIT = 3 * 60
INSTALL_LIMIT = 30 * 60
MARKER = "/home/ubuntu/feasibility-marker"
PROVISION = ("command -v git >/dev/null && command -v curl >/dev/null || "
             "{ sudo apt-get update -qq && sudo apt-get install -y -qq git curl; } >/dev/null 2>&1")
# Git exits 128 for every fetch failure. These messages match curl codes 6, 7 and 22.
GIT_OUTAGE = re.compile(r"Could not resolve host|Could(?:n't| not) connect to server|Connection refused|"
                        r"requested URL returned error: [45]\d\d")
SERIAL_MILESTONES = {"kernel": b"Linux version", "systemd": b"systemd[1]", "cloudInit": b"cloud-init", "login": b"login:"}


class Failed(Exception):
    """A check failed or execution broke. The message is fixed text, safe to publish."""


class Blocked(Exception):
    """Separate evidence shows that a prerequisite was unavailable."""


class TimedOut(Failed):
    """An active step used up its time. This alone is not evidence of an outage."""

    def __init__(self, message, output=""):
        super().__init__(message)
        self.output = output  # What the command had printed. For parsing only, never for publication.


class Report:
    """One result object for both the Actions summary and the JSON artifact."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.started = clock, clock()
        self.active = self.failed_after = None
        self.data = {
            "run": {name: os.environ.get(variable, "local") for name, variable in
                    (("sha", "GITHUB_SHA"), ("id", "GITHUB_RUN_ID"), ("attempt", "GITHUB_RUN_ATTEMPT"))},
            "stages": {name: {"status": "NOT RUN", "firstFailure": None, "failedStep": None,
                              "failedStepSeconds": None, "lastSuccess": None}
                       for name in ("A", "B")},
            "seconds": {name: None for name in
                        ("firstBoot", "repeatBoot", "hermesInstall", "agentStartup", "firstCall", "laterCallsMedian",
                         "laterCallsMaximum", "laterCalls", "estimatedFirstAnswerAfterRestart")},
            "steps": [], "host": {}, "guest": {}, "hermes": {}, "checks": {}, "cleanup": None, "nextCheck": None,
        }

    def remaining(self):
        return BUDGET - (self.clock() - self.started)

    @contextmanager
    def step(self, name):
        self.active, begun = name, self.clock()
        print(f"[{begun - self.started:6.0f} s] {name} ...", flush=True)
        try:
            yield
        except BaseException:
            self.failed_after = round(self.clock() - begun, 1)
            raise
        seconds = round(self.clock() - begun, 1)
        self.data["steps"].append({"name": name, "seconds": seconds})
        print(f"[{self.clock() - self.started:6.0f} s] {name}: done in {seconds} s", flush=True)
        self.active = None

    @contextmanager
    def stage(self, name):
        entry = self.data["stages"][name]
        first = len(self.data["steps"])
        try:
            yield
            entry["status"] = "PASS"
        except Blocked as error:
            entry.update(status="BLOCKED", firstFailure=str(error))
        except Failed as error:
            entry.update(status="FAIL", firstFailure=str(error))
        except KeyboardInterrupt:
            entry.update(status="FAIL", firstFailure="The attempt was cancelled and is incomplete.")
        except Exception as error:  # Only the type is safe to publish.
            entry.update(status="FAIL", firstFailure=f"Unexpected {type(error).__name__}")
        steps = self.data["steps"][first:]
        entry["lastSuccess"] = steps[-1]["name"] if steps else None
        if entry["status"] != "PASS":
            entry.update(failedStep=self.active, failedStepSeconds=self.failed_after)
            self.data["nextCheck"] = f"Inspect stage {name}, step: {self.active}."
        print(f"Stage {name}: {entry['status']}" + (f". {entry['firstFailure']}" if entry["firstFailure"] else ""), flush=True)
        self.save()

    def passed(self, name):
        return self.data["stages"][name]["status"] == "PASS"

    def green(self):
        """Both stages passed and nothing was left behind."""
        cleanup = self.data["cleanup"]
        return all(self.passed(name) for name in ("A", "B")) and bool(cleanup and cleanup["complete"])

    def save(self):
        times = self.data["seconds"]
        terms = [times[name] for name in ("repeatBoot", "agentStartup", "firstCall")]
        times["estimatedFirstAnswerAfterRestart"] = None if None in terms else round(sum(terms), 1)
        target = ROOT / "report/macos-feasibility/result.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.data, indent=2) + "\n", encoding="utf-8")
        return target

    def summary(self):
        data = self.data
        known = lambda value: "unknown" if value is None else str(value)
        lines = [f"# macOS feasibility · attempt {data['run']['attempt']}", ""]
        lines += ["| Stage | Result | First failure | Failed step | Its seconds | Last success |",
                  "| --- | --- | --- | --- | --- | --- |"]
        for name, entry in data["stages"].items():
            lines.append(f"| {name} | {entry['status']} | {entry['firstFailure'] or '-'} | "
                         f"{entry['failedStep'] or '-'} | "
                         f"{'-' if entry['failedStepSeconds'] is None else entry['failedStepSeconds']} | {entry['lastSuccess'] or '-'} |")
        lines += ["", "| Measurement | Seconds |", "| --- | --- |"]
        lines += [f"| {name} | {known(value)} |" for name, value in data["seconds"].items()]
        lines += ["", "The estimate is repeat boot + agent start-up + first call, with Hermes already installed. "
                  "It excludes installation, other setup between the steps and real model generation."]
        for title in ("host", "guest", "hermes", "checks", "cleanup"):
            lines += ["", f"**{title}** · " + (", ".join(f"{k}: {v}" for k, v in (data[title] or {}).items()) or "none")]
        lines += ["", "| Step | Seconds |", "| --- | --- |"]
        lines += [f"| {step['name']} | {step['seconds']} |" for step in data["steps"]]
        lines += ["", f"Next check: {data['nextCheck'] or 'none'}", "", f"Commit {data['run']['sha']}, run {data['run']['id']}"]
        return "\n".join(lines) + "\n"

    def publish(self):
        self.save()
        target = os.environ.get("GITHUB_STEP_SUMMARY")
        if target:
            with open(target, "a", encoding="utf-8") as output:
                output.write(self.summary())
        print(self.summary(), flush=True)


class Lab:
    """Real host, emulator and guest operations. Offline checks replace this class."""

    def __init__(self, report):
        self.report = report
        self.directory = Path(tempfile.mkdtemp(prefix="hcm-macos-", dir=os.environ.get("RUNNER_TEMP")))
        self.process = self.port = None

    def allow(self, limit):
        limit = min(limit, self.report.remaining())
        if limit <= 0:
            raise TimedOut("No time was left for this step.")
        return limit

    def run(self, command, limit, data=None, **options):
        limit = self.allow(limit)
        try:
            return subprocess.run(command, input=data or "", capture_output=True, text=True,
                                  errors="replace", timeout=limit, **options)
        except subprocess.TimeoutExpired as error:
            raise TimedOut("The step ran out of time. The cause is not established.",
                           (error.output or b"").decode(errors="replace")) from None  # Bytes even in text mode.

    def output(self, command, limit=30):
        result = self.run(command, limit)
        return result.stdout.strip() if result.returncode == 0 else None

    def host(self):
        facts = {"system": platform.system(), "machine": platform.machine()}
        if facts == {"system": "Darwin", "machine": "arm64"}:
            memory = self.output(["sysctl", "-n", "hw.memsize"])
            facts.update(macOS=self.output(["sw_vers", "-productVersion"]),
                         image=os.environ.get("ImageOS"), imageVersion=os.environ.get("ImageVersion"),
                         cpus=os.cpu_count(), memoryGiB=round(int(memory or 0) / 2**30, 1),
                         freeDiskGiB=round(shutil.disk_usage(self.directory).free / 2**30, 1))
        return facts

    def emulator(self):
        if not shutil.which("qemu-system-aarch64"):
            result = self.run(["brew", "install", "--quiet", "qemu"], 15 * 60,
                              env={**os.environ, "HOMEBREW_NO_AUTO_UPDATE": "1", "HOMEBREW_NO_INSTALL_CLEANUP": "1"})
            if result.returncode or not shutil.which("qemu-system-aarch64"):
                raise Blocked("Homebrew could not provide QEMU.")
        version = re.search(r"version (\d+[\d.]*)", self.output(["qemu-system-aarch64", "--version"]) or "")
        if not version or "tcg" not in (self.output(["qemu-system-aarch64", "-accel", "help"]) or "").split():
            raise Blocked("QEMU does not offer TCG.")
        share = Path(shutil.which("qemu-system-aarch64")).resolve().parent.parent / "share/qemu"
        self.firmware, variables = share / "edk2-aarch64-code.fd", share / "edk2-arm-vars.fd"
        if not (self.firmware.is_file() and variables.is_file()):
            raise Blocked("QEMU's ARM64 UEFI firmware is missing.")
        shutil.copyfile(variables, self.directory / "vars.fd")
        return version[1]

    def download(self, url, target, limit):
        result = self.run(["curl", "--fail", "--silent", "--location", "--proto", "=https", "--output", str(target), url], limit)
        if result.returncode in (6, 7, 22):  # Name lookup, connection or HTTP error from the service.
            raise Blocked(f"A pinned download was unavailable (curl {result.returncode}).")
        if result.returncode:
            raise Failed(f"A download broke (curl {result.returncode}).")

    def image(self):
        sums, image = self.directory / "SHA256SUMS", self.directory / "base.img"
        self.download(IMAGE_BASE + "SHA256SUMS", sums, 120)
        self.download(IMAGE_BASE + IMAGE_NAME, image, 10 * 60)
        published = [line.split()[0] for line in sums.read_text().splitlines()
                     if line.split()[1:] in (["*" + IMAGE_NAME], [IMAGE_NAME])]
        with image.open("rb") as source:
            return published, hashlib.file_digest(source, "sha256").hexdigest()

    def disks(self):
        key, seed = self.directory / "key", self.directory / "seed"
        seed.mkdir()
        commands = [["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", str(key)],
                    ["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", str(self.directory / "base.img"),
                     str(self.directory / "disk.qcow2"), "12G"],
                    ["hdiutil", "makehybrid", "-quiet", "-iso", "-joliet", "-default-volume-name", "cidata",
                     "-o", str(self.directory / "seed.iso"), str(seed)]]
        for index, command in enumerate(commands):
            if index == 2:
                (seed / "meta-data").write_text("instance-id: feasibility\nlocal-hostname: feasibility\n")
                (seed / "user-data").write_text("#cloud-config\nssh_authorized_keys:\n  - "
                                                + key.with_suffix(".pub").read_text().strip() + "\n")
            if self.run(command, 120).returncode:
                raise Failed(f"Could not prepare the guest with {command[0]}.")

    def launch(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        place = self.directory
        self.process = subprocess.Popen(
            ["qemu-system-aarch64", "-machine", "virt", "-accel", "tcg", "-cpu", "max", "-smp", "2", "-m", "3072",
             "-display", "none", "-monitor", "none", "-serial", f"file:{place / 'serial.log'}",
             "-drive", f"if=pflash,format=raw,readonly=on,file={self.firmware}",
             "-drive", f"if=pflash,format=raw,file={place / 'vars.fd'}",
             "-drive", f"if=none,id=disk,format=qcow2,file={place / 'disk.qcow2'}",
             "-device", "virtio-blk-pci,drive=disk,bootindex=0",
             "-drive", f"if=none,id=seed,format=raw,readonly=on,file={place / 'seed.iso'}",
             "-device", "virtio-blk-pci,drive=seed",
             "-netdev", f"user,id=net,hostfwd=tcp:127.0.0.1:{self.port}-:22",
             "-device", "virtio-net-pci,netdev=net,romfile=", "-device", "virtio-rng-pci"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def milestones(self):
        try:
            log = (self.directory / "serial.log").read_bytes()
        except OSError:
            log = b""
        return " ".join(name for name, text in SERIAL_MILESTONES.items() if text in log) or "none"

    def alive(self):
        return self.process is not None and self.process.poll() is None

    def ssh(self, command, limit, data=None):
        return self.run(["ssh", "-F", "/dev/null", "-i", str(self.directory / "key"), "-p", str(self.port),
                         "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=20",
                         "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={self.directory / 'known'}",
                         "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=8", "ubuntu@127.0.0.1", command], limit, data)

    def wait_exit(self, limit):
        try:
            return self.process.wait(timeout=max(1, limit))
        except subprocess.TimeoutExpired:
            return None

    def pause(self):
        time.sleep(2)

    def close(self):
        """Power off, stop only this attempt's emulator, then remove its files."""
        stopped = "not running"
        if self.alive():
            try:
                subprocess.run(["ssh", "-F", "/dev/null", "-i", str(self.directory / "key"), "-p", str(self.port),
                                "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=yes",
                                "-o", f"UserKnownHostsFile={self.directory / 'known'}", "ubuntu@127.0.0.1",
                                "sudo systemctl poweroff"], timeout=30, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired):
                pass  # The forced stop below still applies.
            stopped = "normal" if self.wait_exit(90) == 0 else "forced"
            for stop in (self.process.terminate, self.process.kill):
                if self.alive():
                    stop()
                    self.wait_exit(10)
        shutil.rmtree(self.directory, ignore_errors=True)
        return {"guest": stopped, "complete": not self.alive() and not self.directory.exists()}


def check_guest(report, lab, boot):
    """Return once a working ordinary session answers a fresh challenge from the expected guest."""
    begun, challenge = report.clock(), secrets.token_hex(16)
    left = lambda: BOOT_LIMIT - (report.clock() - begun)
    with report.step(f"{boot}: start and reach a session"):
        lab.launch()
        while True:
            if not lab.alive():
                raise Failed("QEMU stopped before the guest was reachable.")
            if left() <= 0:
                raise TimedOut("The guest did not become reachable in time.")
            try:
                if lab.ssh("true", min(45, left())).returncode == 0:
                    break
            except TimedOut:
                if report.remaining() <= 0:
                    raise
            lab.pause()
    with report.step(f"{boot}: wait for cloud-init"):
        if left() <= 0 or lab.ssh("cloud-init status --wait >/dev/null", left()).returncode not in (0, 2):
            raise Failed("cloud-init did not finish.")  # 2 means finished with recoverable warnings.
    with report.step(f"{boot}: check identity"):
        answer = lab.ssh(f"printf %s {challenge} | sha256sum | cut -d' ' -f1; uname -s; uname -m; id -u; "
                         ". /etc/os-release; echo $ID; echo $VERSION_ID; uname -r; systemd-detect-virt", min(60, left()))
        lines = answer.stdout.split()
        expected = [hashlib.sha256(challenge.encode()).hexdigest(), "Linux", "aarch64"]
        if lines[:3] != expected or lines[4:6] != ["ubuntu", "26.04"] or not re.fullmatch(r"[1-9]\d*", lines[3]):
            raise Failed("The guest identity or challenge did not match.")
        report.data["seconds"][boot] = round(report.clock() - begun, 1)
        report.data["guest"] = {"system": "Linux", "machine": "aarch64", "release": "ubuntu 26.04", "uid": int(lines[3]),
                                "kernel": re.sub(r"[^\w.+-]", "", "".join(lines[6:7]))[:60],
                                "emulation": "".join(lines[7:8]) if lines[7:8] in (["qemu"], ["kvm"], ["none"]) else "unknown"}
        report.data["checks"][f"{boot}Identity"] = True


def stage_a(report, lab):
    with report.step("check the host"):
        report.data["host"] = lab.host()
        if (report.data["host"]["system"], report.data["host"]["machine"]) != ("Darwin", "arm64"):
            raise Blocked("This is not a native ARM64 Mac.")
    with report.step("provide QEMU"):
        report.data["host"].update(qemu=lab.emulator(), accelerator="tcg", guestCpu="max", guestCpus=2, guestMiB=3072)
    with report.step("fetch and verify the guest image"):
        published, actual = lab.image()
        if published != [IMAGE_SHA256] or actual != IMAGE_SHA256:
            raise Failed("The guest image does not match its pinned and published digest.")
        report.data["checks"]["imageDigest"] = True
    with report.step("prepare the guest"):
        lab.disks()
    try:
        check_guest(report, lab, "firstBoot")
        with report.step("write the marker and power off"):
            marker = secrets.token_hex(16)
            if lab.ssh(f"echo {marker} > {MARKER} && sync", 60).returncode:
                raise Failed("Could not write the marker.")
            lab.ssh("sudo systemctl poweroff", 60)
            if lab.wait_exit(min(SHUTDOWN_LIMIT, report.remaining())) != 0:
                raise Failed("The guest did not shut down normally.")
            report.data["checks"]["normalShutdown"] = True
        check_guest(report, lab, "repeatBoot")
        with report.step("check the marker"):
            if lab.ssh(f"cat {MARKER}", 60).stdout.strip() != marker:
                raise Failed("The marker did not survive the restart.")
            report.data["checks"]["markerSurvived"] = True
    finally:
        report.data["guest"]["serialMilestones"] = lab.milestones()


def stage_b(report, lab):
    begun = report.clock()

    def left():
        return INSTALL_LIMIT - (report.clock() - begun)

    def guest(command, problem, data=None):
        answer = lab.ssh(command, left(), data)
        if answer.returncode:
            raise Failed(problem)
        return answer.stdout.strip()

    with report.step("provide checkout tools"):
        guest(PROVISION, "Could not provide git and curl in the guest.")
    with report.step("fetch the pinned Hermes source"):
        fetched = lab.ssh("git init -q hermes-agent && cd hermes-agent && git fetch -q --depth 1 "
                          f"https://github.com/NousResearch/hermes-agent.git {HERMES_COMMIT} && git checkout -q FETCH_HEAD", left())
        if fetched.returncode == 128 and GIT_OUTAGE.search(fetched.stderr):
            raise Blocked("The pinned Hermes source was unavailable.")
        if fetched.returncode:
            raise Failed("Could not fetch the pinned Hermes source.")
        if guest("cd hermes-agent && git rev-parse HEAD && git status --porcelain", "Could not read the checkout.") != HERMES_COMMIT:
            raise Failed("The Hermes checkout does not match its pin.")
        report.data["hermes"]["commit"] = HERMES_COMMIT
    with report.step("fetch and verify uv"):
        pin = guest("python3 -", "Could not read the pinned uv release.", data=(
            "import json\n"
            "item = json.load(open('hermes-agent/pm/lock.json'))['packages']['uv']['artifacts']['linux-arm64']\n"
            "print(item['url'], item['sha256'])\n")).split()
        if (len(pin) != 2 or not re.fullmatch(r"[0-9a-f]{64}", pin[1]) or
                not re.fullmatch(r"https://github\.com/astral-sh/uv/releases/download/[\d.]+/uv-aarch64-unknown-linux-gnu\.tar\.gz", pin[0])):
            raise Failed("The pinned uv release was not recognised.")
        fetched = lab.ssh(f"curl -fsSL -o uv.tar.gz {pin[0]}", left())
        if fetched.returncode in (6, 7, 22):
            raise Blocked(f"The pinned uv download was unavailable (curl {fetched.returncode}).")
        if fetched.returncode:
            raise Failed(f"The uv download broke (curl {fetched.returncode}).")
        if guest("sha256sum uv.tar.gz | cut -d' ' -f1", "Could not check uv.") != pin[1]:
            raise Failed("The uv archive does not match its pinned digest.")
        guest("mkdir -p uv && tar -xzf uv.tar.gz -C uv --strip-components=1", "Could not unpack uv.")
    with report.step("install Hermes"):
        guest("cd hermes-agent && ../uv/uv sync --frozen --python 3.14 >/dev/null 2>&1", "The Hermes installation failed.")
        facts = guest("cd hermes-agent && sha256sum uv.lock | cut -d' ' -f1 && .venv/bin/python -c 'import platform, sys; "
                      "from importlib.metadata import version; print(platform.python_version(), sys.executable, version(\"hermes-agent\"))'",
                      "The installed Hermes could not be identified.").split()
        if len(facts) != 4 or not facts[1].startswith("3.14.") or not all(re.fullmatch(r"[\w./+-]{1,120}", fact) for fact in facts):
            raise Failed("The installed Hermes was not recognised.")
        report.data["hermes"].update(zip(("lockSha256", "python", "executable", "declaredVersion"), facts))
        report.data["seconds"]["hermesInstall"] = round(report.clock() - begun, 1)
    with report.step("run six Hermes tool turns"):
        if lab.ssh("cat > probe.py", 60, Path(probe.__file__).read_text(encoding="utf-8")).returncode:
            raise Failed("Could not copy the probe.")
        # The turns decide the result, not the exit status: a probe that stops early leaves turns missing.
        timeout = None
        try:
            output = lab.ssh("hermes-agent/.venv/bin/python probe.py 2>/dev/null", 15 * 60).stdout
        except TimedOut as error:
            output, timeout = error.output, error
        evidence = probe.read(output)
        good, problem = probe.judge(evidence)
        calls = [turn["seconds"] for turn in evidence["turns"][:good]]
        times = report.data["seconds"]
        report.data["checks"]["toolTurns"] = f"{good}/{probe.TURNS}"
        if probe.valid_time(evidence["startup"]):
            times["agentStartup"] = evidence["startup"]
        if calls:
            times.update(firstCall=calls[0], laterCalls=calls[1:] or None)
        if timeout or problem:
            raise timeout or Failed(problem)
        report.data["checks"]["perTurn"] = " ".join(probe.CHECKS)
        times.update(laterCallsMedian=round(statistics.median(calls[1:]), 3), laterCallsMaximum=max(calls[1:]))


STAGES = {"A": stage_a, "B": stage_b}


def experiment(report, lab):
    try:
        for name, run in STAGES.items():
            with report.stage(name):
                run(report, lab)
            if not report.passed(name):
                break
    finally:
        try:
            report.data["cleanup"] = lab.close()
        except Exception as error:
            report.data["cleanup"] = {"guest": f"cleanup raised {type(error).__name__}", "complete": False}
        if not report.data["cleanup"]["complete"] and not report.data["nextCheck"]:
            report.data["nextCheck"] = "Inspect cleanup. The guest or its files may have been left behind."
        report.publish()
    return 0 if report.green() else 1


def interrupted(*_):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    evidence = Report()
    sys.exit(experiment(evidence, Lab(evidence)))
