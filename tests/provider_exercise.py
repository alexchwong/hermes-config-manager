"""Acquisition boundary for the six isolated, opt-in provider jobs."""
import argparse
import re

STUDIO = {
    "linux-studio": ("python3", "tests/qualify_real_studio.py"),
    "windows-studio-wsl": ("pwsh", "-File", "tests/windows-vendor.ps1", "-Vendor", "studio"),
}
RELEASES = {
    "linux-ollama": ("ollama/ollama", r"ollama-linux-amd64\.tar\.zst"),
    "windows-ollama-wsl": ("ollama/ollama", r"ollama-windows-amd64\.zip"),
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
    # A partial vendor exercise cannot establish Q1. Check before boot or acquisition.
    raise SystemExit(f"Incomplete installed routing and startup exercise for {job}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("job", choices=sorted(STUDIO | RELEASES))
    parser.add_argument("--require-complete", action="store_true")
    args = parser.parse_args()
    require_complete(args.job)
    if not args.require_complete and args.job in RELEASES:
        from provider_native import qualify
        qualify(args.job, acquire)
