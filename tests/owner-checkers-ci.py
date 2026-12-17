"""Exercise owner reporting on hosted runners without installing vendor apps."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
OWNER = ROOT / "tools/owner"
REPORT = ROOT / "report/owner-ci"


def candidate_identity():
    checker = (OWNER / "check-linux.py").read_text()
    revision = re.search(r'^REVISION = "([a-f0-9]{40})"$', checker, re.M)[1]
    expected = re.search(r'^DIGEST = "([a-f0-9]{64})"$', checker, re.M)[1]
    return revision, expected


def build_candidate(work, revision):
    tree = work / "source"
    tree.mkdir()
    tar = work / "source.tar"
    with tar.open("wb") as stream:
        subprocess.run(["git", "archive", revision], check=True, stdout=stream, timeout=20)
    with tarfile.open(tar) as archive:
        archive.extractall(tree, filter="data")
    zip_path = work / "hermes-config-manager.zip"
    subprocess.run([sys.executable, tree / "tools/build-zip.py", zip_path], check=True, timeout=20)
    return zip_path


def read_report(revision, directory):
    report_path, = directory.glob("*/results.json")
    if not report_path.with_suffix(".txt").is_file():
        raise AssertionError("Plain-text report is missing.")
    report = json.loads(report_path.read_text(encoding="utf-8-sig"))
    if report["candidate"] != revision or not report["startedUtc"] or not report["finishedUtc"]:
        raise AssertionError("The owner report does not identify the candidate and run.")
    rows = {row["name"]: row["status"] for row in report["results"]}
    if rows.get("Candidate ZIP") != "PASS" or "NOT RUN" not in rows.values():
        for row in report["results"]:
            print(f"{row['status']} | {row['name']} | {row['evidence']}", flush=True)
        raise AssertionError("Candidate verification or manual-check disposition is missing.")
    return rows


def check_ubuntu(work, revision, zip_path):
    extracted = work / "app"
    with ZipFile(zip_path) as archive:
        archive.extractall(extracted)
    environment = {**os.environ, "DISPLAY": ":99", "XDG_STATE_HOME": str(work / "state")}
    with subprocess.Popen(["sh", extracted / "hermes-config-manager", "--no-open"],
                          env=environment, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True) as app:
        try:
            import select

            if not select.select([app.stdout], [], [], 10)[0]:
                raise AssertionError("The extracted application did not start.")
            address = app.stdout.readline().strip()
            if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/#[A-Za-z0-9_-]{32,128}", address):
                raise AssertionError("The extracted application did not report a loopback URL.")
            run = subprocess.run([sys.executable, OWNER / "check-linux.py", "--platform", "native",
                                  "--archive", zip_path, "--app", "--output", REPORT],
                                 input=address + "\n", env=environment, text=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        finally:
            if app.poll() is None:
                app.terminate()
            app.wait(timeout=5)
    rows = read_report(revision, REPORT)
    for name in ("Host environment", "Ubuntu version", "App TCP binding", "Authorized overview",
                 "No token", "Foreign Origin", "Foreign Host"):
        if rows.get(name) != "PASS":
            raise AssertionError(f"Expected owner check to pass: {name}.")
    if run.returncode not in {0, 2} or "FAIL" in rows.values():
        raise AssertionError("Ubuntu checker reported a failure.")
    token = address.rpartition("#")[2]
    for path in REPORT.glob("*/*"):
        if token in path.read_text(encoding="utf-8-sig"):
            raise AssertionError("The owner report disclosed the loopback token.")


def check_windows(revision, zip_path):
    run = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                          "-File", OWNER / "check-windows.ps1", "-Archive", zip_path.resolve(), "-Output", REPORT],
                         timeout=30)
    rows = read_report(revision, REPORT)
    if rows.get("Windows version") != "FAIL" or run.returncode != 1:
        raise AssertionError("Windows Server must be reported outside the Windows 11 owner target.")
    if rows.get("Windows Desktop and WSLg") != "NOT RUN":
        raise AssertionError("Windows Desktop or WSLg unexpectedly counted as validated.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--save-candidate", type=Path)
    args = parser.parse_args()
    revision, expected = candidate_identity()
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary)
        archive = args.archive if args.archive is not None else build_candidate(work, revision)
        with archive.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise AssertionError("Candidate digest differs from owner guide.")
        if args.save_candidate is not None:
            args.save_candidate.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(archive, args.save_candidate)
        if os.name == "nt":
            check_windows(revision, archive)
        else:
            check_ubuntu(work, revision, archive)
    print("Owner checker created and verified reports under report/owner-ci/.")


if __name__ == "__main__":
    main()
