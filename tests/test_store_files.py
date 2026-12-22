import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from hcm.store_files import DIRECTORY, MAX_UPLOAD, FileRequestError, StoreFiles, directory_identity


class StoreFilesTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name) / "root"
        self.root.mkdir()
        self.stage = Path(scratch.name) / "private"
        self.stage.mkdir(mode=0o700)
        root = os.open(self.root, DIRECTORY)
        self.addCleanup(os.close, root)
        stage = os.open(self.stage, DIRECTORY)
        self.addCleanup(os.close, stage)
        self.files = StoreFiles(root, stage)
        self.owner = os.getuid(), os.getgid()

    def test_folder_identity_matches_existing_protected_records(self):
        created = subprocess.check_output(["/usr/bin/stat", "--format=%w", self.root],
                                          text=True, env={**os.environ, "LC_ALL": "C"})
        info = self.root.stat()
        self.assertEqual(directory_identity(self.files.root), [info.st_dev, info.st_ino, created])

    def test_selection_refuses_protected_roots_and_unsafe_subtrees(self):
        folder = self.root / "docs"
        folder.mkdir()
        (folder / "keep").write_bytes(b"safe")
        (folder / "link").symlink_to(self.stage)
        item = {"path": "docs", "sourceRef": "ok"}
        reference = lambda *_: "ok"
        with self.assertRaises(FileRequestError), self.files.archive([item], reference):
            self.fail("unsafe archive")
        for path in ("", "docs", "../private"):
            with self.assertRaises(FileRequestError):
                self.files.delete(dict(item, path=path), reference, set(), float("inf"), lambda: None)
        self.assertEqual((folder / "keep").read_bytes(), b"safe")
        (folder / "link").unlink()
        with self.assertRaises(FileRequestError):
            self.files.delete(item, reference, {"docs"}, float("inf"), lambda: None)
        with (folder / "large").open("wb") as source:
            source.truncate(MAX_UPLOAD + 1)
        with self.assertRaises(FileRequestError), self.files.archive([item], reference):
            self.fail("oversized archive")
        self.assertEqual(list(self.stage.iterdir()), [])

    def upload(self, path, content, expected=None):
        if expected is None:
            expected = self.files.review_upload(path)
        with self.files.stage_upload(io.BytesIO(content), len(content)) as staged:
            self.files.commit_upload(path, staged, expected, self.owner)

    def test_list_preview_download_and_atomic_overwrite(self):
        (self.root / "folder").mkdir()
        self.upload("folder/note.md", b"# Synthetic data")
        self.assertEqual(self.files.list(), [{"name": "folder", "directory": True}])
        self.assertEqual(self.files.preview("folder/note.md"), "# Synthetic data")
        self.upload("folder/note.md", b"revised")
        with self.files.download("folder/note.md") as (stream, size):
            self.assertEqual(size, len(b"revised"))
            self.assertEqual(stream.read(), b"revised")
        self.assertEqual(list(self.stage.iterdir()), [])

    def test_refusal_before_rename_and_uncertainty_after_rename(self):
        from unittest.mock import patch
        from hcm.store_files import FileCommitUncertain

        self.upload("note.md", b"old")
        with patch("hcm.store_files.os.replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            self.upload("note.md", b"refused")
        self.assertEqual((self.root / "note.md").read_bytes(), b"old")
        sync = os.fsync

        def fail_directory(fd):
            if os.path.isdir(f"/proc/self/fd/{fd}"):
                raise OSError("sync failed")
            sync(fd)

        with patch("hcm.store_files.os.fsync", fail_directory), self.assertRaises(FileCommitUncertain):
            self.upload("note.md", b"new")
        self.assertEqual((self.root / "note.md").read_bytes(), b"new")
        self.assertEqual(list(self.stage.iterdir()), [])

    def test_stale_target_and_switched_path_leave_files_intact(self):
        self.upload("note.md", b"first")
        review = self.files.review_upload("note.md")
        (self.root / "note.md").write_bytes(b"intervening change")
        with self.assertRaisesRegex(ValueError, "destination changed"):
            self.upload("note.md", b"replacement", review)
        with self.assertRaisesRegex(ValueError, "destination changed"):
            self.upload("switched.md", b"replacement", self.files.review_upload("missing.md"))
        self.assertFalse((self.root / "switched.md").exists())
        self.assertEqual((self.root / "note.md").read_bytes(), b"intervening change")
        self.assertEqual(list(self.stage.iterdir()), [])

    def test_aliases_special_files_and_interrupted_transfers(self):
        outside = self.root.parent / "private-note.md"
        outside.write_bytes(b"private")
        (self.root / "alias.md").symlink_to(outside)
        (self.root / "folder").symlink_to(outside.parent, target_is_directory=True)
        os.mkfifo(self.root / "pipe.md")
        os.link(outside, self.root / "linked.md")
        self.assertEqual(self.files.list(), [])
        for request in ("alias.md", "pipe.md", "linked.md", "../private-note.md", "folder/private-note.md"):
            with self.subTest(request=request), self.assertRaises((OSError, ValueError)):
                self.files.preview(request)

        with self.assertRaisesRegex(ValueError, "ended before"):
            with self.files.stage_upload(io.BytesIO(b"x"), 2):
                self.fail("An incomplete upload must not be staged.")
        with self.assertRaisesRegex(ValueError, "limit"):
            with self.files.stage_upload(io.BytesIO(), MAX_UPLOAD + 1):
                self.fail("An oversized upload must not be staged.")
        self.assertEqual(list(self.stage.iterdir()), [])
        self.assertEqual(outside.read_bytes(), b"private")
