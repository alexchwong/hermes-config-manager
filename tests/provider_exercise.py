"""Acquisition boundary for the six isolated, opt-in provider jobs."""
import argparse
import ast
from pathlib import Path
import re
import os
import subprocess
import sys

STUDIO = {
    "linux-studio": ("python3", "tests/qualify_real_studio.py"),
    "windows-studio-wsl": ("pwsh", "-File", "tests/windows-vendor.ps1", "-Vendor", "studio"),
}
RELEASES = {
    "linux-ollama": ("ollama/ollama", r"ollama-linux-amd64\.tar\.zst"),
    "windows-ollama-wsl": ("ollama/ollama", r"OllamaSetup\.exe"),
    "linux-llama-cpp": ("ggml-org/llama.cpp", r"llama-b[0-9]+-bin-ubuntu-x64\.tar\.gz"),
    "windows-llama-cpp-wsl": ("ggml-org/llama.cpp", r"llama-b[0-9]+-bin-win-cpu-x64\.zip"),
}


def acquire(job, metadata, download, invoke):
    if job in STUDIO:
        return invoke(STUDIO[job])
    project, pattern = RELEASES[job]
    selector = "tags/v0.40.26" if project == "ollama/ollama" else "latest"
    release = metadata(f"https://api.github.com/repos/{project}/releases/{selector}")
    matched = [asset for asset in release["assets"] if re.fullmatch(pattern, asset["name"])]
    if len(matched) != 1:
        raise ValueError("Expected one official CPU package")
    asset, = matched
    url = asset["browser_download_url"]
    tag = release["tag_name"]
    if (project == "ollama/ollama" and tag != "v0.40.26" or not re.fullmatch(r"[bv][0-9.]+", tag)
            or url != f"https://github.com/{project}/releases/download/{tag}/{asset['name']}"
            or not re.fullmatch("sha256:[a-f0-9]{64}", asset.get("digest") or "")):
        raise ValueError("Unverified provider release")
    return download(url, asset["digest"][7:])


def require_complete(job):
    """Check the fixed exercise entry points before provisioning, without importing vendor dependencies."""
    directory = Path(__file__).resolve().parent
    if job not in STUDIO | RELEASES:
        raise SystemExit("Unknown provider exercise")
    windows = job.startswith("windows-")
    if job in STUDIO:
        required = {"provider_studio.py": ("check_startup_help", "check_idle"),
                    "installed_model_route.py": ("windows_route" if windows else "real_linux_route",),
                    "qualify_real_studio.py": ("create_token", "api", "verify_hcm_route")}
        if windows:
            required["windows_vendor_auth.py"] = ("exercise", "verify")
            if not (directory / "windows-vendor.ps1").is_file():
                raise SystemExit(f"Incomplete Windows exercise for {job}")
        else:
            required["qualify_real_studio.py"] += ("exercise",)
    else:
        required = {"provider_native.py": ("qualify", "exercise", "launch", "wait_for_server"),
                    "installed_model_route.py": ("qualify_native", "qualify_startup", "real_agent_test")}
        if windows:
            required["windows_startup.py"] = ("open_console", "change_shortcut", "ordinary_profile")
            if not (directory / "windows-startup-owner.ps1").is_file():
                raise SystemExit(f"Incomplete Windows exercise for {job}")
    for filename, names in required.items():
        try:
            tree = ast.parse((directory / filename).read_text(encoding="utf-8"))
            implemented = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)
                           and any(isinstance(step, ast.Call) for step in ast.walk(node))}
            if set(names) - implemented:
                raise ValueError("Missing exercise")
        except (OSError, ValueError, SyntaxError) as error:
            raise SystemExit(f"Incomplete exercise for {job} in {filename}") from error


def run_native(job, side):
    from provider_native import qualify, installed
    if not job.startswith("windows-"):
        if side:
            raise SystemExit("Unexpected Windows option.")
        return qualify(job, acquire)
    if os.name != "nt" or os.environ.get("GITHUB_JOB") != job or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise SystemExit("Requires the selected Windows qualification job.")
    if side == "ordinary":
        from contextlib import redirect_stdout
        from windows_startup import ordinary_profile
        ordinary_profile()
        with redirect_stdout(sys.stderr):
            qualify(job, acquire)
        if sys.stdin.readline():
            raise ValueError("Unexpected trailing confirmation.")
    elif side == "peer":
        # Keep the distro under its registered owner. Each mode gets a fresh
        # installed process and the next cannot start before a successful exit.
        source = job.removesuffix("-wsl")
        for mode in (("serve",) if source == "windows-ollama" else ("single", "router")):
            subprocess.run(installed(True, source), check=True)
            print("DONE", mode, flush=True)
    else:
        subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                        str(Path(__file__).with_name("windows-startup-owner.ps1")), "-Exercise", job], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("job", choices=sorted(STUDIO | RELEASES))
    parser.add_argument("--require-complete", action="store_true")
    sides = parser.add_mutually_exclusive_group()
    for side in ("ordinary", "peer"):
        sides.add_argument("--" + side, dest="side", action="store_const", const=side)
    args = parser.parse_args()
    require_complete(args.job)
    if not args.require_complete and args.job in RELEASES:
        run_native(args.job, args.side)
