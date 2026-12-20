"""Explicit release checks and verified, side-by-side AppImage downloads."""
import base64
import errno
import grp
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import pwd
import re
import stat
import subprocess
import tempfile
import time
from urllib.parse import urljoin

from hcm.confinement import private_text


RELEASE = r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}"
BUILD = RELEASE + r"(?:-[0-9]{1,9})?"
STUDIO_HOST = "installers.lmstudio.ai"
HERMES_ASSETS = "hermes-assets.nousresearch.com"
HERMES_RELEASE_PATH = "/repos/NousResearch/hermes-agent/releases/latest"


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
            raise ValueError("Release metadata unavailable. Check internet access and refresh the update check.")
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


def llmster_installer():
    url = "https://lmstudio.ai/install.sh"
    try:
        result = subprocess.run(["/usr/bin/curl", "--fail", "--silent", "--location", "--disallow-username-in-url", "--proto", "=https",
                                 "--proto-redir", "=https", "--max-filesize", str(1024**2), "--max-time", "30", url],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                check=True, timeout=40)
        source = result.stdout
        valid = source.startswith(b"#!") and len(source) <= 1024**2
    except (OSError, ValueError, subprocess.SubprocessError):
        valid = False
    if not valid:
        raise ValueError("The official llmster installer is unavailable or could not be verified. Check the vendor site and retry the download.")
    return source


def official_hermes_release():
    data = json.loads(fetch("api.github.com", HERMES_RELEASE_PATH))
    if isinstance(data, dict) and data.get("prerelease") is False and data.get("draft") is False:
        match = re.fullmatch(rf"v?({RELEASE})", str(data.get("tag_name")))
        if match:
            return data, match[1]
    return None, None


def linux_desktop_package(release, version, arch, feed_url, metadata):
    """Read the bounded, single-artifact subset of the official Linux feed."""
    failure = "The official Linux feed does not identify one matching Desktop package."
    filename = f"HermesBundled-{version}-linux-{arch}.AppImage"
    if not isinstance(release.get("body"), str):
        raise ValueError(failure)
    links = set(re.findall(
        rf"https://{re.escape(HERMES_ASSETS)}/releases/tag/[A-Za-z0-9_.-]+/{re.escape(filename)}(?=\))",
        release["body"],
    ))
    if len(links) != 1:
        raise ValueError(failure)
    package = links.pop()
    metadata = metadata.replace("\r\n", "\n")
    files = re.findall(r"(?ms)^files:[ \t]*\n(.*?)(?=^[A-Za-z][A-Za-z0-9]*:|\Z)", metadata)
    if len(files) != 1 or len(re.findall(r"(?m)^[ ]*- ", files[0])) != 1:
        raise ValueError(failure)

    def field(text, prefix, name):
        matches = list(re.finditer(rf"(?m)^{prefix}{name}:[ \t]*([^\n]*)$", text))
        if len(matches) != 1:
            raise ValueError(failure)
        match = matches[0]
        value = match[1].strip()
        if not value:
            # The upstream emitter can put long scalars on the next line.
            line = text[match.end() + 1:].partition("\n")[0]
            indent = len(match[0]) - len(match[0].lstrip(" "))
            if len(line) - len(line.lstrip(" ")) <= indent:
                raise ValueError(failure)
            value = line.strip()
        return value.strip("'\"")

    url = field(files[0], r" *(?:- )?", "url")
    digest = field(files[0], r" *(?:- )?", "sha512")
    size = field(files[0], r" *(?:- )?", "size")
    if (field(metadata, "", "version") != version or field(metadata, "", "path") != url
            or field(metadata, "", "sha512") != digest or urljoin(feed_url, url) != package
            or len(base64.b64decode(digest, validate=True)) != 64
            or not re.fullmatch(r"[0-9]{1,10}", size) or not 0 < int(size) <= 2 * 1024**3):
        raise ValueError(failure)
    return {"version": version, "architecture": arch, "url": package, "sha512": digest, "size": int(size)}


def linux_desktop_release():
    arch = {"x86_64": "x86_64", "aarch64": "arm64"}.get(platform.machine())
    if not arch:
        raise ValueError("The upstream Linux Desktop is unavailable for this architecture.")
    release, version = official_hermes_release()
    if release is None:
        raise ValueError("The official stable Hermes release is unavailable.")
    feed_path = "/releases/linux/stable/stable-linux" + ("-arm64" if arch == "arm64" else "") + ".yml"
    return linux_desktop_package(release, version, arch, "https://" + HERMES_ASSETS + feed_path,
                                 fetch(HERMES_ASSETS, feed_path).replace("\r\n", "\n"))


def latest(app):
    if app == "studio":
        return studio_release()[0]
    elif app == "llm":
        return llmster_release(llmster_installer().decode("utf-8"))
    elif app == "hermes":
        return official_hermes_release()[1]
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


def private_user_group(uid, gid):
    """Recognize a user-private group, not just any group with one listed member."""
    try:
        owner, group = pwd.getpwuid(uid), grp.getgrgid(gid)
        return (group.gr_name == owner.pw_name and owner.pw_gid == gid
                and set(group.gr_mem) <= {owner.pw_name}
                and all(account.pw_uid == uid and account.pw_name == owner.pw_name
                        for account in pwd.getpwall() if account.pw_gid == gid))
    except (KeyError, OSError):
        return False


def studio_owner_path(path, *, directory):
    kind = "directory" if directory else "file"
    info = path.lstat()
    valid_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not valid_type(info.st_mode) or path.resolve(strict=True) != path:
        raise ValueError(f"{path} must be a real {kind}, not a symlink or redirected path. Choose a writable private folder in your Linux home without links or shared write access.")
    if info.st_uid != os.getuid():
        raise ValueError(f"{path} is not owned by your user. Choose a writable private folder in your Linux home without links or shared write access.")
    if info.st_mode & stat.S_IWOTH:
        raise ValueError(f"{path} is writable by other users. Choose a writable private folder in your Linux home without links or shared write access.")
    if info.st_mode & stat.S_IWGRP:
        # On Linux the group permission bits include the POSIX ACL mask. A
        # writable mask can give a named principal write access as well.
        try:
            os.getxattr(path, "system.posix_acl_access", follow_symlinks=False)
        except OSError as error:
            if error.errno not in (errno.ENODATA, errno.ENOTSUP):
                raise ValueError(f"Could not verify access permissions for {path}. Choose a writable private folder in your Linux home without links or shared write access.") from error
        else:
            raise ValueError(f"{path} has an access ACL with a writable group mask. Choose a writable private folder in your Linux home without links or shared write access.")
        if not private_user_group(info.st_uid, info.st_gid):
            raise ValueError(f"{path} is writable by a shared or unverified group. Choose a writable private folder in your Linux home without links or shared write access.")
    return info


def upgrade_directory(home):
    directory = home / "Applications"
    try:
        studio_owner_path(home, directory=True)
        destination = home
        if os.path.lexists(directory):
            studio_owner_path(directory, directory=True)
            destination = directory
        if not os.access(destination, os.W_OK | os.X_OK):
            raise ValueError(f"Your user cannot write to {destination}. Choose a writable private folder in your Linux home without links or shared write access.")
    except (OSError, RuntimeError) as error:
        raise ValueError(f"Could not verify the AppImage destination at {directory}. Choose a writable private folder in your Linux home without links or shared write access.") from error
    return directory


def studio_copy(home, path):
    from hcm.inventory import APPIMAGE

    if not isinstance(path, str) or not path or "\0" in path:
        return None
    candidate = Path(path)
    match = APPIMAGE.fullmatch(candidate.name)
    if not match or candidate.parent not in (home, home / "Applications", home / "Downloads"):
        return None
    try:
        studio_owner_path(home, directory=True)
        if candidate.parent != home:
            studio_owner_path(candidate.parent, directory=True)
        info = studio_owner_path(candidate, directory=False)
        if info.st_nlink != 1 or not os.access(candidate.parent, os.W_OK | os.X_OK):
            return None
    except (ValueError, OSError, RuntimeError):
        return None
    return {"path": path, "installedVersion": match[1],
            "identity": [info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns]}


def studio_remove_plan(home, path):
    from hcm.inventory import inference_runtime, installation_details, studio_paths

    copy = studio_copy(home, path)
    if not copy or not Path("/usr/bin/gio").is_file():
        raise ValueError("This AppImage is not eligible for Move to Trash. Review the original owner-controlled file in your file manager before moving it.")
    observed = inference_runtime(os.getuid(), installation_details(studio_paths(home)), {})["studio"]
    if observed["runtime"] != "stopped":
        raise ValueError("Close LM Studio first. HCM must verify it is stopped before moving an AppImage.")
    if studio_copy(home, path) != copy:
        raise ValueError("The AppImage changed while checking for running processes. Refresh the installed copies and review the selection again.")
    return {**copy, "effect": "Move only this AppImage to Trash. Keep models, settings, and other installations."}


def apply_studio_remove(home, plan):
    if studio_remove_plan(home, plan["path"]) != plan:
        raise ValueError("The AppImage changed. Review the copy again.")
    result = subprocess.run(["/usr/bin/gio", "trash", "--", plan["path"]],
                            capture_output=True, timeout=15, check=False)
    if result.returncode or os.path.lexists(plan["path"]):
        raise ValueError("Could not verify that the selected copy moved to Trash. No permanent deletion was attempted. Check the original location and Trash before repeating the move.")
    return {"status": "verified", "message": "The selected AppImage moved to Trash."}


def studio_plan(home, expected):
    from hcm.inventory import studio_paths, installation_details, newest_version

    directory = upgrade_directory(home)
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
    destination = directory / Path(path).name
    if os.path.lexists(destination):
        raise ValueError("That AppImage path already exists. HCM will not replace it. Review the existing copy and rename it if appropriate before downloading another.")
    return {"effect": "Download and verify the new AppImage alongside existing installations. Do not launch it or change shortcuts.",
            "installedVersion": installed, "targetVersion": release, "artifact": path,
            "url": "https://" + STUDIO_HOST + path, "sha512": checksum.lower(), "path": str(destination)}


def download_appimage(path, stream, record=None):
    from hcm.privilege import transfer_progress
    connection = http.client.HTTPSConnection(STUDIO_HOST, timeout=15)
    digest = hashlib.sha512()
    remaining = 4 * 1024**3
    deadline = time.monotonic() + 1800
    try:
        connection.request("GET", path, headers={"User-Agent": "Hermes-Config-Manager"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError("The pinned AppImage download was unavailable. Refresh the release check, verify network access or use the official vendor download.")
            length = response.getheader("Content-Length", "")
            total = int(length) if length.isdecimal() and len(length) <= 10 else None
            report = transfer_progress(record, "Downloading LM Studio", total)
            while block := response.read1(1024 * 1024):
                remaining -= len(block)
                if remaining < 0 or time.monotonic() > deadline:
                    raise ValueError("The AppImage download exceeded its size or time limit. Refresh the release check, verify network access or use the official vendor download.")
                digest.update(block)
                stream.write(block)
                report(stream.tell())
    finally:
        connection.close()
    return digest.hexdigest()


def apply_studio(home, plan, record):
    from hcm.privilege import progress, write_record

    result = {"status": "failed", "message": "LM Studio upgrade did not complete. Check network access, disk space and existing files in the destination, then refresh installed versions."}
    try:
        progress(record, "Checking LM Studio release…")
        if studio_plan(home, plan["targetVersion"]) != plan:
            raise ValueError("The AppImage plan changed. Review a new plan.")
        directory = upgrade_directory(home)
        directory.mkdir(mode=0o700, exist_ok=True)
        upgrade_directory(home)
        with tempfile.TemporaryDirectory(prefix=".hcm-appimage-", dir=directory) as temp:
            partial = Path(temp) / "appimage"
            with partial.open("xb") as stream:
                checksum = download_appimage(plan["artifact"], stream, record)
            progress(record, "Verifying LM Studio checksum…")
            if checksum != plan["sha512"]:
                raise ValueError("The AppImage failed checksum verification. Nothing was installed. Do not run the file. Download a fresh verified copy from the vendor.")
            progress(record, "Installing verified LM Studio…")
            partial.chmod(0o700)
            upgrade_directory(home)
            os.link(partial, plan["path"])
        result.update(status="verified", message="Verified AppImage installed alongside existing versions. No application was launched.")
    except ValueError as error:
        result["message"] = str(error)
    except (OSError, http.client.HTTPException):
        result["message"] = "The AppImage could not be downloaded or saved without replacing an existing file. Check network access, disk space and existing files in the destination, then refresh installed versions."
    finally:
        write_record(record, result)
