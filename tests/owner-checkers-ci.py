"""Run hosted portions of the v7 owner guide from pinned source, without installers."""
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
OWNER = ROOT / "tools/owner"
REPORT = ROOT / "report/owner-ci"
MANUAL = [
    ("AC1.2", "Actual WSLg sudo popup, password entry and ticket handling"),
    ("AC1.4–1.8", "Live discovery on installed layouts, vendor installs, Windows Desktop, and reboot or sign-in"),
    ("AC2.1–2.10", "Live agent, Desktop skill, credential and Docker confinement workflows"),
    ("AC3.1–4.1", "Model generation, hardware, watchdog, updater and legacy llmster"),
    ("AC4.2–4.5", "Vendor or engine replacement, recovery and repair on installed systems"),
]


def read_report(revision):
    report_path, = REPORT.glob("*/results.json")
    if not report_path.with_suffix(".txt").is_file():
        raise AssertionError("Plain-text report is missing.")
    report = json.loads(report_path.read_text(encoding="utf-8-sig"))
    if (report["candidate"] != revision or report["input"] != "source"
            or not report["startedUtc"] or not report["finishedUtc"]):
        raise AssertionError("The owner report does not identify the pinned source and run.")
    rows = {row["name"]: row["status"] for row in report["results"]}
    if rows.get("Candidate source revision") != "PASS" or "NOT RUN" not in rows.values():
        for row in report["results"]:
            print(f"{row['status']} | {row['name']} | {row['evidence']}", flush=True)
        raise AssertionError("Source verification or manual-check disposition is missing.")
    return rows


def exercise_workspace(address, home):
    endpoint = urlsplit(address)

    def request(path, data=None):
        headers = {"X-HCM-Token": endpoint.fragment, "Content-Type": "application/json"}
        with closing(http.client.HTTPConnection("127.0.0.1", endpoint.port, timeout=5)) as connection:
            connection.request("GET" if data is None else "POST", path,
                               None if data is None else json.dumps(data), headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())

    path = home / "workspace"
    status, plan = request("/api/workspace/plan", {"path": str(path)})
    if status != 200 or path.exists():
        raise AssertionError("Workspace preview changed state or was unavailable.")
    approved = {key: plan[key] for key in ("id", "code")}
    if request("/api/workspace/apply", {**approved, "code": "wrong"})[0] != 409 or path.exists():
        raise AssertionError("Workspace changed before confirmation.")
    if request("/api/workspace/apply", approved)[0] != 200:
        raise AssertionError("Confirmed workspace creation failed.")
    if {child.name for child in path.iterdir()} != {"local-agents", "cloud-agents"}:
        raise AssertionError("The app did not create the expected workspace folders.")
    if request("/api/workspace/apply", approved)[0] != 409:
        raise AssertionError("A used workspace plan could be replayed.")
    status, report = request("/api/report")
    if status != 200 or report.get("platform") != "Native Ubuntu" or not isinstance(report.get("operations"), list):
        raise AssertionError("The app did not provide its diagnostic report.")
    (REPORT / "app-diagnostics.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def offline_fixtures(source, record):
    settings = {**os.environ, "HCM_SKIP_MODEL_TESTS": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    suites = (
        ("AC1.1–1.3, AC4.3", "Confirmation, backup privacy and diagnostic fixtures", "test_server.py"),
        ("AC1.2", "Sudo policy and command ordering fixtures", "test_privilege.py"),
        ("AC1.5", "Preserving WSL configuration fixtures", "test_ini.py"),
        ("AC1.8", "Alternate SSH port and key rules", "test_ssh_setup.py"),
        ("AC2.1–2.10", "Confinement, agent files and credential fixtures", "test_agent_files.py"),
        ("AC2.1–2.3", "Managed container and profile confinement fixtures", "test_confinement.py"),
        ("AC4.2–4.5", "Recovery and selective maintenance fixtures", "test_maintenance.py"),
        ("AC4.2–4.5", "Gateway unit recognition and backup fixtures", "test_services.py"),
    )
    for criterion, label, pattern in suites:
        test = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", pattern],
                              cwd=source, env=settings, text=True, capture_output=True, timeout=30)
        count = re.search(r"Ran (\d+) tests?", test.stderr)
        if test.returncode or count is None or int(count[1]) == 0:
            record(criterion, label, "FAIL", "See runner output.")
            print(test.stdout + test.stderr, flush=True)
            raise AssertionError(f"Offline fixture suite failed: {pattern}.")
        skipped = re.search(r"skipped=(\d+)", test.stderr)
        excluded = int(skipped[1]) if skipped else 0
        passed = int(count[1]) - excluded
        record(criterion, label, "PASS" if passed else "NOT RUN",
               f"{passed} offline fixture checks passed. {excluded} skipped.")


def check_ubuntu(work, source, revision, record):
    import select

    home = work / "home"
    home.mkdir(mode=0o700)
    environment = {**os.environ, "HOME": str(home), "DISPLAY": ":99",
                   "XDG_STATE_HOME": str(work / "state"), "PYTHONDONTWRITEBYTECODE": "1"}
    with subprocess.Popen(["sh", source / "hermes-config-manager", "--no-open"],
                          env=environment, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True) as app:
        try:
            if not select.select([app.stdout], [], [], 10)[0]:
                raise AssertionError("The source application did not start.")
            address = app.stdout.readline().strip()
            if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/#[A-Za-z0-9_-]{32,128}", address):
                raise AssertionError("The source application did not report a loopback URL.")
            exercise_workspace(address, home)
            record("AC1.1, AC1.6", "Source app confirmation and diagnostics", "PASS",
                   "Temporary workspace created only after correct confirmation. Replay refused. Report exported.")
            run = subprocess.run([sys.executable, OWNER / "check-linux.py", "--platform", "native",
                                  "--source", source, "--app", "--output", REPORT],
                                 input=address + "\n", env=environment, text=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        finally:
            if app.poll() is None:
                app.terminate()
            app.wait(timeout=5)
    rows = read_report(revision)
    for name in ("Host environment", "Ubuntu version", "App TCP binding", "Authorized overview",
                 "No token", "Foreign Origin", "Foreign Host"):
        if rows.get(name) != "PASS":
            raise AssertionError(f"Expected owner check to pass: {name}.")
    if run.returncode not in {0, 2} or "FAIL" in rows.values():
        raise AssertionError("Ubuntu checker reported a failure.")
    token = address.rpartition("#")[2]
    for path in REPORT.rglob("*"):
        if path.is_file() and token in path.read_text(encoding="utf-8-sig"):
            raise AssertionError("The owner report disclosed the loopback token.")
    offline_fixtures(source, record)


def check_windows(source, revision, record):
    powershell = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]
    run = subprocess.run([*powershell, OWNER / "check-windows.ps1", "-Source", source, "-Output", REPORT],
                         timeout=30)
    rows = read_report(revision)
    if rows.get("Windows version") != "FAIL" or run.returncode != 1:
        raise AssertionError("Windows Server must be reported outside the Windows 11 owner target.")
    if rows.get("Windows Desktop and WSLg") != "NOT RUN":
        raise AssertionError("Windows Desktop or WSLg unexpectedly counted as validated.")
    record("AC1.1, AC1.5", "Windows owner checker on Server", "PASS",
           "Pinned source verified and reports written. Windows Server rejection was expected.")
    subprocess.run([*powershell, source / "tests/windows-offline.ps1"], check=True, timeout=20)
    record("AC1.5, AC1.8", "Windows helper parsing and preserving configuration merge", "PASS",
           "Windows PowerShell checked parsing, preserving merge, repeat and duplicate-key refusal.")


def main():
    revision = re.search(r'^REVISION = "([a-f0-9]{40})"$',
                         (OWNER / "check-linux.py").read_text(), re.M)[1]
    REPORT.mkdir(parents=True, exist_ok=True)
    results = []

    def record(criterion, name, status, evidence):
        results.append({"criterion": criterion, "name": name, "status": status, "evidence": evidence})

    try:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            source = work / "app"
            subprocess.run(["git", "worktree", "add", "--detach", source, revision], check=True, timeout=20)
            try:
                if os.name == "nt":
                    check_windows(source, revision, record)
                else:
                    check_ubuntu(work, source, revision, record)
            finally:
                subprocess.run(["git", "worktree", "remove", "--force", source], check=True, timeout=20)
    except (AssertionError, OSError, subprocess.SubprocessError) as error:
        record("Runner", "Hosted owner checks", "FAIL", type(error).__name__)
        raise
    finally:
        for criterion, instruction in MANUAL:
            record(criterion, instruction, "NOT RUN", "Requires an owner or a disposable target machine.")
        report = {"candidate": revision, "input": "source", "results": results}
        (REPORT / "hosted-coverage.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        (REPORT / "hosted-coverage.txt").write_text("\n".join(
            f"{row['status']} | {row['criterion']} | {row['name']} | {row['evidence']}" for row in results
        ) + "\n", encoding="utf-8")
    print("Owner validation reports verified under report/owner-ci/.")


if __name__ == "__main__":
    main()
