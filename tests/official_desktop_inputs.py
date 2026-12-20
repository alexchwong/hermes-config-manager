"""Check availability and integrity of official Desktop inputs on a disposable runner."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import urllib.request
from urllib.parse import urljoin, urlsplit


ASSETS = "hermes-assets.nousresearch.com"
API = "https://api.github.com/repos/NousResearch/hermes-agent/releases/latest"


class OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).netloc != urlsplit(req.full_url).netloc or urlsplit(newurl).scheme != "https":
            raise ValueError("Official release input redirected outside its HTTPS origin.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def request(url, method="GET"):
    opener = urllib.request.build_opener(OfficialRedirect())
    headers = {"User-Agent": "hcm-qualification"}
    if url == API and (token := os.environ.get("HCM_RELEASE_API_TOKEN")):
        headers["Authorization"] = f"Bearer {token}"
    return opener.open(urllib.request.Request(url, method=method, headers=headers), timeout=45)


def verify_linux(package, version, feed_url, metadata, output):
    import yaml

    document = yaml.safe_load(metadata)
    assert document["version"] == version.removeprefix("v"), "The stable feed and release versions differ."
    filename = urlsplit(package).path.rsplit("/", 1)[1]
    files = [entry for entry in document["files"]
             if entry["url"] == filename or urljoin(feed_url, entry["url"]) == package]
    assert len(files) == 1, "The stable feed did not identify one official package."
    expected_digest = base64.b64decode(files[0]["sha512"], validate=True)
    expected_size = files[0]["size"]
    assert len(expected_digest) == 64 and type(expected_size) is int and 0 < expected_size <= 2 * 1024**3
    digest = hashlib.sha512()
    size = 0
    with output.open("xb") as staged, request(package) as response:
        while chunk := response.read(1 << 20):
            size += len(chunk)
            if size > expected_size:
                raise ValueError("The package exceeds the stable feed's reviewed size.")
            digest.update(chunk)
            staged.write(chunk)
    if size != expected_size or digest.digest() != expected_digest:
        raise ValueError("Package bytes differ from the official stable feed.")
    print(f"Verified official Linux package ({size} bytes) against the matched release entry.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-linux", type=Path, metavar="APPIMAGE")
    args = parser.parse_args()
    if args.verify_linux and args.verify_linux.exists():
        parser.error("Choose a fresh output path.")
    with request(API) as response:
        release = json.load(response)
    system = platform.system()
    arm = platform.machine().lower() in {"arm64", "aarch64"}
    if system == "Linux":
        suffix = "-linux-arm64.AppImage" if arm else "-linux-x86_64.AppImage"
    elif system == "Windows":
        suffix = "-win-arm64.msixbundle" if arm else "-win-x64.msixbundle"
    else:
        raise ValueError(f"No probe for {system}.")
    urls = re.findall(r"https://hermes-assets\.nousresearch\.com/releases/tag/[^\s()<>]+",
                      release["body"])
    candidates = {url for url in urls if url.endswith(suffix)}
    if len(candidates) != 1:
        raise ValueError(f"Expected exactly one official release link for {suffix}.")
    package = candidates.pop()
    print(f"Official release {release['tag_name']} on {system} {platform.machine()}", flush=True)
    if system == "Linux":
        feed = "stable-linux-arm64.yml" if arm else "stable-linux.yml"
        feed_url = f"https://{ASSETS}/releases/linux/stable/{feed}"
        with request(feed_url) as response:
            metadata = response.read(1 << 20).decode()
        filename = urlsplit(package).path.rsplit("/", 1)[1]
        if filename not in metadata or not re.search(r"(?m)^\s*sha512:\s*\S+\s*$", metadata):
            raise ValueError("The official stable feed did not include the package name and SHA-512 metadata.")
        print("Official Linux release metadata available", flush=True)
        if args.verify_linux:
            try:
                verify_linux(package, release["tag_name"], feed_url, metadata, args.verify_linux)
            except Exception:
                args.verify_linux.unlink(missing_ok=True)
                raise
    with request(package, method="HEAD") as response:
        print(f"Official package available at {response.url}, bytes {response.headers.get('Content-Length')}")


if __name__ == "__main__":
    main()
