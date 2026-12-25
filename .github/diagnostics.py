"""Retain only bounded status data, never logs, environment dumps or probe output."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


CONCLUSIONS = ("success", "failure", "skipped", "cancelled")
INNER_STEPS = {
    "installed-ubuntu": ("dependencies", "apparmor", "package", "baseline", "image", "installed"),
    "installed-wsl": ("package", "baseline", "installed"),
    "worker": ("trace", "mounts", "worker"),
    "browser": ("chromium", "journeys"),
    "desktop": ("entrypoints", "policy", "package", "gateway"),
}


def inner_conclusions():
    raw = os.environ.get("HCM_INNER_STEPS", "")
    if not raw or len(raw) > 1024:
        return {}
    try:
        results = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(results, dict):
        return {}
    allowed = INNER_STEPS.get(os.environ.get("GITHUB_JOB"), ())
    return {key: results[key] for key in allowed if results.get(key) in CONCLUSIONS}


def status(*command):
    try:
        return subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL, timeout=8).returncode
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError:
        return "unavailable"


if __name__ == "__main__":
    steps = json.loads(os.environ.get("STEP_RESULTS") or "[]") or []
    report = {
        "platform": sys.platform,
        "python": list(sys.version_info[:3]),
        "freeMiB": shutil.disk_usage(Path.cwd()).free // (1024 * 1024),
        "stepConclusions": [s for s in steps if s in CONCLUSIONS],
        "innerStepConclusions": inner_conclusions(),
    }
    if sys.platform == "win32":
        report["wslStatus"] = status("wsl.exe", "--status")
        report["wslList"] = status("wsl.exe", "--list", "--running", "--quiet")
    else:
        for unit in ("docker.service", "hermes-config-manager.service"):
            report[unit] = status("systemctl", "is-active", "--quiet", unit)
        report["dockerInfo"] = status("docker", "info")
    target = Path("report/ci/diagnostics.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")