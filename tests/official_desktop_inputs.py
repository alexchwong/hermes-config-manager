"""Check availability and integrity of official Desktop inputs on a disposable runner."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import tempfile
import urllib.request
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree
from zipfile import ZipFile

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


def verify_windows(release, arch, stage=None):
    """Verify the release and inspect its real Windows execution model."""
    from hcm.windows_desktop import windows_desktop_package

    def read(host, path):
        with request("https://" + host + path) as response:
            body = response.read((1 << 20) + 1)
        if len(body) > 1 << 20:
            raise ValueError("The Windows release receipt exceeds the supported size.")
        return body.decode("utf-8")

    package = windows_desktop_package(release, arch, read)
    digest = hashlib.sha256()
    size = 0
    with tempfile.TemporaryFile() as staged:
        with request(package["url"]) as response:
            while chunk := response.read(1 << 20):
                size += len(chunk)
                if size > 4 * 1024**3:
                    raise ValueError("The Windows package exceeds the test's download limit.")
                digest.update(chunk)
                staged.write(chunk)
        if size == 0 or digest.hexdigest() != package["sha256"]:
            raise ValueError("Windows package bytes differ from the official release receipt.")
        print(f"Verified the official Windows {arch} package ({size} bytes) against the release receipt.")
        inspect_windows_bundle(staged, arch, stage)


def inspect_windows_bundle(staged, arch, stage=None):
    def manifest(archive, name):
        with archive.open(name) as stream:
            data = stream.read((1 << 20) + 1)
        if len(data) > 1 << 20:
            raise ValueError("The Windows package manifest exceeds the inspection limit.")
        return ElementTree.fromstring(data)

    with ZipFile(staged) as bundle:
        entries = [entry for entry in manifest(bundle, "AppxMetadata/AppxBundleManifest.xml").findall("./{*}Packages/{*}Package")
                   if entry.get("Architecture") == arch and entry.get("Type") == "application"]
        if len(entries) != 1:
            raise ValueError("Expected one application package for the verified Windows architecture.")
        with bundle.open(entries[0].attrib["FileName"]) as child, ZipFile(child) as application:
            info = manifest(application, "AppxManifest.xml")
            has_payload = any("/agent-payload/" in "/" + name.replace("\\", "/").lower()
                              for name in application.namelist())
            if stage:
                apps = info.findall("./{*}Applications/{*}Application")
                if len(apps) != 1 or not has_payload:
                    raise ValueError("Review the changed Windows application layout.")
                exe = Path(apps[0].attrib["Executable"])
                stage.mkdir()
                for entry in application.infolist():
                    # MSIX uses URI-escaped OPC part names (e.g. Hermes%20Agent.exe).
                    path = Path(unquote(entry.filename, errors="strict"))
                    if path.anchor or ".." in path.parts or ":" in str(path):
                        raise ValueError("Invalid Windows package path.")
                    if ("agent-payload" not in path.as_posix().lower().split("/")
                            and path.is_relative_to(exe.parent)):
                        entry.filename = path.as_posix()
                        application.extract(entry, stage)
                if not exe.parts or exe.anchor or ".." in exe.parts or not (stage / exe).is_file():
                    raise ValueError("Missing Windows client executable.")
                (stage / "entry.txt").write_text(str(stage / exe), encoding="utf-8")
    capabilities = {entry.get("Name") for entry in info.findall("./{*}Capabilities/*")}
    for app in info.findall("./{*}Applications/{*}Application"):
        attrs = {name.rsplit("}", 1)[-1]: value for name, value in app.attrib.items()}
        print("Windows application entry:", {name: attrs.get(name) for name in
              ("Executable", "EntryPoint", "RuntimeBehavior", "TrustLevel")})
    print("Windows application declares runFullTrust:", "runFullTrust" in capabilities)
    print("Windows package contains bundled Agent payload:", has_payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-linux", type=Path, metavar="APPIMAGE")
    parser.add_argument("--metadata", type=Path)
    parser.add_argument("--verify-windows", action="store_true")
    parser.add_argument("--stage-windows", type=Path)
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
        verify_windows(release, "arm64" if arm else "x64", args.stage_windows)
    with request(package, method="HEAD") as response:
        print(f"Official package available at {response.url}, bytes {response.headers.get('Content-Length')}")


if __name__ == "__main__":
    main()
