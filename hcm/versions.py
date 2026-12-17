"""Explicit, informational checks only. No redirects, installers or update operations."""
import http.client
import json
import platform
import re

from hcm.confinement import private_text


RELEASE = r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}"
BUILD = RELEASE + r"(?:-[0-9]{1,9})?"


def hermes_version(checkout):
    try:
        if checkout.resolve(strict=True) != checkout:
            return None
        try:
            stamp = json.loads(private_text(checkout / "install-stamp.json", 16384).lstrip("\ufeff"))
            version = stamp.get("baseVersion") if isinstance(stamp, dict) else None
        except FileNotFoundError:
            cli = checkout / "hermes_cli"
            if cli.is_symlink():
                return None
            text = private_text(cli / "__init__.py", 65536)
            matches = re.findall(rf'''^__version__\s*=\s*['"]({RELEASE})['"]\s*$''', text, re.M)
            version = matches[0] if len(matches) == 1 else None
        if isinstance(version, str) and re.fullmatch(RELEASE, version) and version != "0.0.0":
            return version
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def fetch(host, path, method="GET"):
    connection = http.client.HTTPSConnection(host, timeout=5)
    try:
        connection.request(method, path, headers={"User-Agent": "Hermes-Config-Manager"})
        with connection.getresponse() as response:
            if method == "HEAD":
                return response.getheader("Location", "") if response.status in (302, 307) else ""
            if response.status == 200:
                body = response.read(262145)
                if len(body) <= 262144:
                    return body.decode("utf-8")
            raise ValueError("Release metadata unavailable.")
    finally:
        connection.close()


def latest(app):
    if app == "studio":
        arch = {"x86_64": "x64", "aarch64": "arm64"}.get(platform.machine())
        if arch:
            target = fetch("lmstudio.ai", f"/download/latest/linux/{arch}", "HEAD")
            match = re.fullmatch(rf"https://installers\.lmstudio\.ai/linux/{arch}/({BUILD})/"
                                 rf"LM-Studio-\1-{arch}\.AppImage", target)
            return match[1] if match else None
    elif app == "llm":
        text = fetch("lmstudio.ai", "/install.sh")
        if re.findall(r"^APP_NAME=.*$", text, re.M) == ['APP_NAME="llmster"']:
            lines = re.findall(r"^APP_VERSION=.*$", text, re.M)
            if len(lines) == 1 and (match := re.fullmatch(rf'APP_VERSION="({BUILD})"', lines[0])):
                return match[1]
    elif app == "hermes":
        data = json.loads(fetch("api.github.com", "/repos/NousResearch/hermes-agent/releases/latest"))
        if isinstance(data, dict) and data.get("prerelease") is False and data.get("draft") is False:
            match = re.fullmatch(rf"v?({RELEASE})", str(data.get("tag_name")))
            return match[1] if match else None
    return None


def check(app, installed):
    if app not in ("studio", "llm", "hermes"):
        raise ValueError("Unsupported application.")
    try:
        candidate = latest(app)
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        candidate = None
    status = "Check unavailable"
    if candidate:
        status = "Installed version unknown" if not installed else "Comparison unavailable"
        if isinstance(installed, str) and re.fullmatch(RELEASE if app == "hermes" else BUILD, installed):
            local, remote = [tuple(map(int, re.split(r"[.-]", v))) for v in (installed, candidate)]
            if local[:3] != remote[:3] or len(local) == len(remote):
                status = ("Newer version available" if local < remote else
                          "Installed version is newer" if local > remote else "Up to date")
    return {"latest": candidate, "status": status}