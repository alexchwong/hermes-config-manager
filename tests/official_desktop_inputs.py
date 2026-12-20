"""Check availability of the official Desktop inputs on a disposable runner."""

import json
import platform
import re
import urllib.request
from urllib.parse import urlsplit


ASSETS = "hermes-assets.nousresearch.com"
API = "https://api.github.com/repos/NousResearch/hermes-agent/releases/latest"


class OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).netloc != urlsplit(req.full_url).netloc or urlsplit(newurl).scheme != "https":
            raise ValueError("Official release input redirected outside its HTTPS origin.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def request(url, method="GET"):
    opener = urllib.request.build_opener(OfficialRedirect())
    return opener.open(urllib.request.Request(url, method=method, headers={
        "User-Agent": "hcm-qualification",
    }), timeout=45)


def main():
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
        with request(f"https://{ASSETS}/releases/linux/stable/{feed}") as response:
            metadata = response.read(1 << 20).decode()
        filename = urlsplit(package).path.rsplit("/", 1)[1]
        if filename not in metadata or not re.search(r"(?m)^\s*sha512:\s*\S+\s*$", metadata):
            raise ValueError("The official stable feed did not include the package name and SHA-512 metadata.")
        print("Official Linux release metadata available", flush=True)
    with request(package, method="HEAD") as response:
        print(f"Official package available at {response.url}, bytes {response.headers.get('Content-Length')}")


if __name__ == "__main__":
    main()
