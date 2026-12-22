"""Retain only bounded status data, never logs, environment dumps or probe output."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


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
        "stepConclusions": [s for s in steps if s in ("success", "failure", "skipped", "cancelled")],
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