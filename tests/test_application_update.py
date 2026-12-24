import hashlib
import io
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

from hcm import application_update


class ApplicationUpdateTest(unittest.TestCase):
    def test_disposable_installation_requires_private_parents(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            app = home / ".local/share/hermes-config-manager"
            app.mkdir(mode=0o700, parents=True)
            with patch.object(application_update, "__file__", str(app / "hcm/application_update.py")):
                for parent in (app.parent, app.parent.parent):
                    parent.chmod(0o775)
                    with self.assertRaises(PermissionError):
                        application_update.target(home)
                    parent.chmod(0o700)
                self.assertEqual(application_update.target(home), app)

    def test_verified_replacement_keeps_previous_package_and_rejects_changed_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            installed = home / "hermes-config-manager"
            installed.mkdir()
            (installed / "VERSION").write_text("0.1.0")
            (installed / "report").write_text("previous private report")
            record = home / "result.json"
            contents = io.BytesIO()
            with ZipFile(contents, "w") as archive:
                for path in application_update.REQUIRED | {"hcm/icons/hermes-cloud-blue-48.png"}:
                    item = ZipInfo(path)
                    item.external_attr = (stat.S_IFREG | 0o644) << 16
                    archive.writestr(item, "0.1.1" if path == "VERSION" else "fixture")
            data = contents.getvalue()
            release = {"version": "0.1.1", "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                       "url": "https://github.com/alexchwong/hermes-container-manager/releases/download/v0.1.1/hermes-config-manager.zip"}
            plan = {"release": release, "identity": application_update.identity(installed)}
            with patch.object(application_update, "target", return_value=installed), \
                    patch.object(application_update, "release", return_value=release), \
                    patch.object(application_update.urllib.request, "build_opener") as opener:
                opener.return_value.open.return_value = io.BytesIO(data[:-1])
                self.assertFalse(application_update.install(home, plan, record))
                self.assertEqual((installed / "VERSION").read_text(), "0.1.0")
                opener.return_value.open.return_value = io.BytesIO(data)
                self.assertTrue(application_update.install(home, plan, record))
            self.assertEqual((installed / "VERSION").read_text(), "0.1.1")
            self.assertEqual((installed / "hcm/icons/hermes-cloud-blue-48.png").read_text(), "fixture")
            self.assertEqual((installed / "hermes-config-manager").stat().st_mode & 0o777, 0o755)
            previous, = home.glob(".hermes-config-manager-previous-*")
            self.assertEqual((previous / "VERSION").read_text(), "0.1.0")
            self.assertEqual((previous / "report").read_text(), "previous private report")
            self.assertEqual(json.loads(record.read_text())["status"], "verified")

    def test_successor_rescan_is_single_use_and_refuses_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            package = home / "app"
            (package / "hcm").mkdir(parents=True)
            module = package / "hcm/server.py"
            module.write_text("original")
            hint = home / "upgrade-rescan.json"
            with patch.object(application_update, "target", return_value=package):
                def issue():
                    hint.write_text(json.dumps({"version": "1.1.0", "identity": application_update.identity(package),
                                                "files": application_update.successor_identity(package)}))
                issue()
                self.assertTrue(application_update.resume_upgrade(home, home, "1.1.0"))
                self.assertFalse(application_update.resume_upgrade(home, home, "1.1.0"))
                issue()
                module.write_text("changed")
                with self.assertRaises(ValueError):
                    application_update.resume_upgrade(home, home, "1.1.0")
                self.assertFalse(hint.exists())
