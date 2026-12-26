"""Shared public CPU model for explicitly selected provider qualification only."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

REPO = "Qwen/Qwen2.5-0.5B-Instruct-GGUF"
FILE = "qwen2.5-0.5b-instruct-q4_k_m.gguf"
METADATA = f"https://huggingface.co/api/models/{REPO}?blobs=true"


def model_source(metadata):
    """Pin the download to the exact revision whose LFS digest was reviewed."""
    revision = metadata["sha"]
    matches = [row for row in metadata["siblings"] if row["rfilename"] == FILE]
    if metadata["id"] != REPO or len(matches) != 1 or not re.fullmatch("[a-f0-9]{40}", revision):
        raise ValueError("Expected one model at a verified Qwen revision.")
    record = matches[0]["lfs"]
    size, digest = record["size"], record["sha256"]
    if (type(size) is not int or not 100_000_000 < size <= 2**31 or size != matches[0]["size"]
            or not re.fullmatch("[a-f0-9]{64}", digest)):
        raise ValueError("Check the model size and published SHA-256 before qualification.")
    return f"https://huggingface.co/{REPO}/resolve/{revision}/{FILE}", size, digest


def verify_model(path, size, digest):
    with path.open("rb") as stream:
        if path.stat().st_size != size or stream.read(4) != b"GGUF":
            raise ValueError("Unexpected model format or size.")
        stream.seek(0)
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("Model SHA-256 mismatch.")


def acquire_model(directory):
    if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise SystemExit("Use a selected provider job on a disposable hosted runner.")
    curl = ["curl.exe" if os.name == "nt" else "curl", "--fail", "--silent", "--show-error",
            "--location", "--proto", "=https", "--proto-redir", "=https"]
    data = subprocess.check_output([*curl, "--max-time", "30", "--max-filesize", "2097152", METADATA], timeout=35)
    url, size, digest = model_source(json.loads(data))
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    result = directory / FILE
    with tempfile.TemporaryDirectory(dir=directory) as staging:
        path = Path(staging) / "input"
        subprocess.run([*curl, "--max-time", "300", "--max-filesize", str(size), "-o", path, url],
                       check=True, timeout=310)
        verify_model(path, size, digest)
        os.link(path, result)
    print(f"Verified {url} SHA-256 {digest}", flush=True)
    return result


if __name__ == "__main__":
    directory, = sys.argv[1:]
    acquire_model(Path(directory))
