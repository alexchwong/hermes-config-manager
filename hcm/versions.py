"""Explicit release checks and verified, side-by-side AppImage downloads."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
import stat
import tempfile
import time

from hcm.confinement import private_text


RELEASE = r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}"
BUILD = RELEASE + r"(?:-[0-9]{1,9})?"
STUDIO_HOST = "installers.lmstudio.ai"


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


def studio_release():
    arch = {"x86_64": "x64", "aarch64": "arm64"}.get(platform.machine())
    if arch:
        target = fetch("lmstudio.ai", f"/download/latest/linux/{arch}", "HEAD")
        match = re.fullmatch(rf"https://installers\.lmstudio\.ai(/linux/{arch}/({BUILD})/"
                             rf"LM-Studio-\2-{arch}\.AppImage)", target)
        if match:
            return match[2], match[1]
    return None, None


def llmster_release(text):
    if re.findall(r"^APP_NAME=.*$", text, re.M) == ['APP_NAME="llmster"']:
        lines = re.findall(r"^APP_VERSION=.*$", text, re.M)
        if len(lines) == 1 and (match := re.fullmatch(rf'APP_VERSION="({BUILD})"', lines[0])):
            return match[1]
    return None


def latest(app):
    if app == "studio":
        return studio_release()[0]
    elif app == "llm":
        return llmster_release(fetch("lmstudio.ai", "/install.sh"))
    elif app == "hermes":
        data = json.loads(fetch("api.github.com", "/repos/NousResearch/hermes-agent/releases/latest"))
        if isinstance(data, dict) and data.get("prerelease") is False and data.get("draft") is False:
            match = re.fullmatch(rf"v?({RELEASE})", str(data.get("tag_name")))
            return match[1] if match else None
    return None


def comparison(app, installed, candidate):
    if not candidate:
        return "Check unavailable"
    if not installed:
        return "Installed version unknown"
    pattern = RELEASE if app == "hermes" else BUILD
    if all(isinstance(v, str) and re.fullmatch(pattern, v) for v in (installed, candidate)):
        local, remote = [tuple(map(int, re.split(r"[.-]", v))) for v in (installed, candidate)]
        if local[:3] != remote[:3] or len(local) == len(remote):
            return ("Newer version available" if local < remote else
                    "Installed version is newer" if local > remote else "Up to date")
    return "Comparison unavailable"


def check(app, installed):
    if app not in ("studio", "llm", "hermes"):
        raise ValueError("Unsupported application.")
    try:
        candidate = latest(app)
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        candidate = None
    return {"latest": candidate, "status": comparison(app, installed, candidate)}


def upgrade_directory(home):
    directory = home / "Applications"
    if os.path.lexists(directory):
        meta = directory.lstat()
        if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o022:
            raise ValueError("Applications must be an owner-controlled, non-symlink directory. Use the official download instead.")
    return directory


def studio_plan(home, expected):
    from hcm.inventory import studio_paths, installation_details, newest_version

    installed = newest_version(installation_details(studio_paths(home)))
    try:
        release, path = studio_release()
        if release != expected or comparison("studio", installed, release) != "Newer version available":
            raise ValueError("The installed or offered version changed. Rescan and check again.")
        checksum = fetch(STUDIO_HOST, path + ".sha512").strip()
    except (OSError, http.client.HTTPException) as error:
        raise ValueError("The official AppImage or checksum could not be verified. Use the official download instead.") from error
    if not re.fullmatch(r"[a-fA-F0-9]{128}", checksum):
        raise ValueError("The published AppImage checksum is unavailable. Use the official download instead.")
    destination = upgrade_directory(home) / Path(path).name
    if os.path.lexists(destination):
        raise ValueError("That AppImage path already exists. HCM will not replace it.")
    return {"effect": "Download and verify the new AppImage alongside existing installations. Do not launch it or change shortcuts.",
            "installedVersion": installed, "targetVersion": release, "artifact": path,
            "url": "https://" + STUDIO_HOST + path, "sha512": checksum.lower(), "path": str(destination)}


def download_appimage(path, stream):
    connection = http.client.HTTPSConnection(STUDIO_HOST, timeout=15)
    digest = hashlib.sha512()
    remaining = 4 * 1024**3
    deadline = time.monotonic() + 1800
    try:
        connection.request("GET", path, headers={"User-Agent": "Hermes-Config-Manager"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError("The pinned AppImage download was unavailable.")
            while block := response.read1(1024 * 1024):
                remaining -= len(block)
                if remaining < 0 or time.monotonic() > deadline:
                    raise ValueError("The AppImage download exceeded its size or time limit.")
                digest.update(block)
                stream.write(block)
    finally:
        connection.close()
    return digest.hexdigest()


def apply_studio(home, plan, record):
    from hcm.privilege import write_record

    result = {"status": "failed", "message": "LM Studio upgrade did not complete."}
    try:
        if studio_plan(home, plan["targetVersion"]) != plan:
            raise ValueError("The AppImage plan changed. Review a new plan.")
        directory = upgrade_directory(home)
        directory.mkdir(mode=0o700, exist_ok=True)
        upgrade_directory(home)
        with tempfile.TemporaryDirectory(prefix=".hcm-appimage-", dir=directory) as temp:
            partial = Path(temp) / "appimage"
            with partial.open("xb") as stream:
                checksum = download_appimage(plan["artifact"], stream)
            if checksum != plan["sha512"]:
                raise ValueError("The AppImage failed checksum verification. Nothing was installed.")
            partial.chmod(0o700)
            upgrade_directory(home)
            os.link(partial, plan["path"])
        result.update(status="verified", message="Verified AppImage installed alongside existing versions. No application was launched.")
    except ValueError as error:
        result["message"] = str(error)
    except (OSError, http.client.HTTPException):
        result["message"] = "The AppImage could not be downloaded or saved without replacing an existing file."
    finally:
        write_record(record, result)