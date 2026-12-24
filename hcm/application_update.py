"""Verify and replace an owner-installed HCM package without changing its data."""
import hashlib
from http.client import HTTPException
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import urllib.request
from urllib.parse import urlsplit
import zipfile

from hcm import versions
from hcm.privilege import progress, transfer_progress, write_record
from hcm.publication import descriptor, exchange
from hcm.store_files import DIRECTORY


PROJECT = "alexchwong/hermes-container-manager"
PACKAGE = "hermes-config-manager.zip"
MAX_PACKAGE = 16 * 1024**2
REQUIRED = {"VERSION", "hermes-config-manager", "hcm/server.py", "hcm/app.js", "hcm/index.html", "hcm/style.css"}
ROOT_FILES = REQUIRED | {"README.md", "NEWS.md", "LICENSE", "hermes-config-manager-windows.ps1"}


def release():
    data = json.loads(versions.fetch("api.github.com", f"/repos/{PROJECT}/releases/latest"))
    tag = data.get("tag_name", "")
    if data.get("draft") is not False or data.get("prerelease") is not False or not re.fullmatch(rf"v{versions.RELEASE}", tag):
        raise ValueError("No official stable HCM release is available.")
    assets = [row for row in data.get("assets", []) if row.get("name") == PACKAGE and row.get("state") == "uploaded"]
    url = f"https://github.com/{PROJECT}/releases/download/{tag}/{PACKAGE}"
    if len(assets) != 1:
        raise ValueError("The release does not identify one HCM package.")
    asset, = assets
    digest, size = asset.get("digest"), asset.get("size")
    if (asset.get("browser_download_url") != url or not isinstance(digest, str)
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest) or type(size) is not int or not 0 < size <= MAX_PACKAGE):
        raise ValueError("The published HCM package integrity record is unavailable.")
    return {"version": tag[1:], "sha256": digest.split(":", 1)[1], "size": size, "url": url}


def target(home):
    path = home / ".local/share/hermes-config-manager"
    if path != Path(__file__).resolve().parent.parent or path.resolve(strict=True) != path:
        raise ValueError("Use the standard owner installation path before reviewing an HCM package update.")
    for parent in (path, path.parent, path.parent.parent):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise PermissionError("Verify ownership of the HCM installation path before updating.")
    return path


def identity(path):
    with descriptor(path, DIRECTORY) as directory:
        info = os.fstat(directory)
        return [info.st_dev, info.st_ino, info.st_ctime_ns]


class OfficialDownload(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, destination):
        url = urlsplit(destination)
        if (url.scheme != "https" or url.netloc not in {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
                or url.fragment):
            raise ValueError("The HCM package redirected outside the official GitHub release storage.")
        return super().redirect_request(request, response, code, message, headers, destination)


def install(home, plan, record):
    staged = None
    committed = False
    try:
        path = target(home)
        package = plan["release"]
        if identity(path) != plan["identity"] or release() != package:
            raise ValueError("The installation or official HCM package changed. Review the current version again.")
        with urllib.request.build_opener(OfficialDownload()).open(package["url"], timeout=45) as response:
            report = transfer_progress(record, "Downloading HCM", package["size"])
            data = bytearray()
            while chunk := response.read(min(65536, package["size"] + 1 - len(data))):
                data.extend(chunk)
                report(len(data))
        progress(record, "Verifying HCM package…")
        if len(data) != package["size"] or hashlib.sha256(data).hexdigest() != package["sha256"]:
            raise ValueError("The downloaded HCM package differs from its authenticated release record.")
        progress(record, "Extracting and checking HCM files…")
        staged = Path(tempfile.mkdtemp(prefix=".hermes-config-manager-previous-", dir=path.parent))
        (staged / "hcm").mkdir(mode=0o700)
        (staged / "hcm/icons").mkdir(mode=0o700)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            names = {item.filename for item in members}
            if not REQUIRED <= names or len(names) != len(members) or len(members) > 128 or sum(m.file_size for m in members) > MAX_PACKAGE:
                raise ValueError("The HCM archive does not contain one complete installation.")
            for item in members:
                name = item.filename
                if (name not in ROOT_FILES and not re.fullmatch(r"hcm/[a-z_]+\.(py|js|css|html)", name)
                        and not re.fullmatch(r"hcm/icons/hermes-(cloud-blue|local-red)-(48|256)\.png", name)
                        or not stat.S_ISREG(item.external_attr >> 16)):
                    raise ValueError("The HCM archive contains an unsupported installation path.")
                with (staged / name).open("xb") as output, archive.open(item) as contents:
                    shutil.copyfileobj(contents, output)
                    os.fchmod(output.fileno(), 0o755 if name == "hermes-config-manager" else 0o644)
                    output.flush()
                    os.fsync(output.fileno())
        if (staged / "VERSION").read_text().strip() != package["version"] or identity(path) != plan["identity"]:
            raise ValueError("The package version or target installation no longer matches the review.")
        if plan.get("rescan"):
            if (b"def resume_upgrade(" not in (staged / "hcm/application_update.py").read_bytes()
                    or b"resume_upgrade(" not in (staged / "hcm/server.py").read_bytes()
                    or release() != package):
                raise ValueError("This release cannot resume the upgrade safely. Inspect releases separately.")
            successor = successor_identity(staged)
        progress(record, "Replacing HCM and preserving the previous version…")
        with descriptor(staged / "hcm/icons", DIRECTORY) as icons:
            os.fsync(icons)
        with descriptor(staged / "hcm", DIRECTORY) as modules, descriptor(staged, DIRECTORY) as pending, descriptor(path.parent, DIRECTORY) as parent:
            os.fsync(modules)
            os.fsync(pending)
            exchange(staged.name, path.name, parent)
            committed = True
            os.fsync(parent)
        if plan.get("rescan"):
            if successor_identity(path) != successor:
                raise ValueError("The installed successor changed. Inspect HCM before continuing.")
            write_record(record.parent / "upgrade-rescan.json",
                         {"identity": identity(path), "version": package["version"], "files": successor})
        write_record(record, {"status": "verified", "message": "HCM updated and the previous package was preserved. Relaunch HCM from its standard path."})
    except (OSError, ValueError, KeyError, TypeError, HTTPException, zipfile.BadZipFile) as error:
        message = "The package was not verified. Check the published release and available disk space."
        if isinstance(error, ValueError):
            message = str(error)
        if committed:
            message = "The application directory changed. Verify the installed version and previous package before opening HCM again."
        write_record(record, {"status": "failed", "message": message})
    finally:
        if staged is not None and not committed:
            shutil.rmtree(staged)
    return committed


def successor_identity(path):
    """Bind an automatic rescan to the installed package, excluding generated state."""
    digest = hashlib.sha256()
    for entry in sorted([*(path / name for name in ROOT_FILES), *(path / "hcm").glob("*.*"),
                         *(path / "hcm/icons").glob("*")]):
        if not entry.exists():
            continue
        if not stat.S_ISREG(entry.lstat().st_mode) or entry.stat().st_size > MAX_PACKAGE:
            raise ValueError("The replacement package cannot be verified. Inspect it before relaunch.")
        digest.update(str(entry.relative_to(path)).encode() + b"\0")
        digest.update(hashlib.sha256(entry.read_bytes()).digest())
    return digest.hexdigest()


def resume_upgrade(home, state, version):
    """One attempt, even on mismatch. No review, action or credential survives relaunch."""
    from hcm.confinement import private_text
    hint = state / "upgrade-rescan.json"
    try:
        raw = private_text(hint, 1024)
    except FileNotFoundError:
        return False
    hint.unlink()
    path = target(home)
    if json.loads(raw) != {"version": version, "identity": identity(path), "files": successor_identity(path)}:
        raise ValueError("The new installation changed. Inspect HCM before continuing the upgrade.")
    return True
