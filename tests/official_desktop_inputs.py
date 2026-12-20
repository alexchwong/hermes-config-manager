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
from urllib.parse import urlsplit

ASSETS = "hermes-assets.nousresearch.com"
PROJECT = "https://api.github.com/repos/NousResearch/hermes-agent/"
API = PROJECT + "releases/latest"


class OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).netloc != urlsplit(req.full_url).netloc or urlsplit(newurl).scheme != "https":
            raise ValueError("Official release input redirected outside its HTTPS origin.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def request(url, method="GET"):
    opener = urllib.request.build_opener(OfficialRedirect())
    headers = {"User-Agent": "hcm-qualification"}
    if url.startswith(PROJECT) and (token := os.environ.get("HCM_RELEASE_API_TOKEN")):
        headers["Authorization"] = f"Bearer {token}"
    return opener.open(urllib.request.Request(url, method=method, headers=headers), timeout=45)


def verify_linux(package, output):
    expected_digest = base64.b64decode(package["sha512"], validate=True)
    expected_size = package["size"]
    digest = hashlib.sha512()
    size = 0
    with output.open("xb") as staged, request(package["url"]) as response:
        while chunk := response.read(1 << 20):
            size += len(chunk)
            if size > expected_size:
                raise ValueError("The package exceeds the stable feed's reviewed size.")
            digest.update(chunk)
            staged.write(chunk)
    if size != expected_size or digest.digest() != expected_digest:
        raise ValueError("Package bytes differ from the official stable feed.")
    print(f"Verified official Linux package ({size} bytes) against the matched release entry.")


def verify_windows(release, arch):
    """Verify the signed-package bytes through the upstream final release receipt."""
    tag = release["tag_name"]
    assert re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag), "Expected a stable release tag."
    with request(PROJECT + "git/ref/tags/" + tag) as response:
        ref = json.load(response)["object"]
    assert ref["type"] == "tag" and re.fullmatch(r"[a-f0-9]{40}", ref["sha"])
    with request(PROJECT + "git/tags/" + ref["sha"]) as response:
        annotation = json.load(response)
    assert annotation["tag"] == tag and annotation["object"]["type"] == "commit"
    receipt = json.loads(annotation["message"])
    assert receipt["schema"] == 1 and receipt["releaseId"] == release["id"]
    assert receipt["version"] == tag.removeprefix("v") and receipt["commit"] == annotation["object"]["sha"]
    archive = receipt["archive"]
    assert archive == f"releases/tag/{receipt['claimTag']}/" and re.fullmatch(r"releases/tag/[A-Za-z0-9.-]+/", archive)
    origin = "https://" + ASSETS + "/" + archive
    with request(origin + "release-candidates.json") as response:
        data = response.read((1 << 20) + 1)
    assert len(data) <= 1 << 20 and hashlib.sha256(data).hexdigest() == receipt["candidateManifestSha256"]
    manifest = json.loads(data)
    assert (manifest["schema"], manifest["tag"], manifest["commit"], manifest["archive"]) == (
        2, tag, receipt["commit"], receipt["claimTag"],
    )
    rows = [item for item in manifest["packages"] if item["platform"] == "windows" and item["arch"] == arch]
    assert len(rows) == 1
    package = rows[0]["artifact"]
    assert re.fullmatch(re.escape(origin) + r"[A-Za-z0-9.-]+\.msixbundle", package["url"])
    digest = hashlib.sha256()
    size = 0
    with request(package["url"]) as response:
        while chunk := response.read(1 << 20):
            size += len(chunk)
            if size > 4 * 1024**3:
                raise ValueError("The Windows package exceeds the test's download limit.")
            digest.update(chunk)
    if size == 0 or digest.hexdigest() != package["sha256"]:
        raise ValueError("Windows package bytes differ from the official release receipt.")
    print(f"Verified the official Windows {arch} package ({size} bytes) against the release receipt.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-linux", type=Path, metavar="APPIMAGE")
    parser.add_argument("--metadata", type=Path)
    parser.add_argument("--verify-windows", action="store_true")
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
        from hcm.versions import linux_desktop_package

        feed = "stable-linux-arm64.yml" if arm else "stable-linux.yml"
        feed_url = f"https://{ASSETS}/releases/linux/stable/{feed}"
        with request(feed_url) as response:
            metadata = response.read(1 << 20).decode()
        try:
            verified = linux_desktop_package(release, release["tag_name"].removeprefix("v"),
                                            "arm64" if arm else "x86_64", feed_url, metadata)
        except ValueError:
            print("Public feed field layout:", [repr(line.partition(":")[0]) for line in metadata.splitlines()
                                                if re.match(r"^ *(- )?[A-Za-z][A-Za-z0-9]*:", line)][:20])
            raise
        print("Official Linux release metadata available", flush=True)
        if args.verify_linux:
            try:
                verify_linux(verified, args.verify_linux)
            except Exception:
                args.verify_linux.unlink(missing_ok=True)
                raise
            if args.metadata:
                with args.metadata.open("x") as output:
                    json.dump(verified, output)
    if system == "Windows" and args.verify_windows:
        verify_windows(release, "arm64" if arm else "x64")
    with request(package, method="HEAD") as response:
        print(f"Official package available at {response.url}, bytes {response.headers.get('Content-Length')}")


if __name__ == "__main__":
    main()
