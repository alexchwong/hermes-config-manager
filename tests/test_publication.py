import errno
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

from hcm.publication import PublicationError, Scan, refresh


class PublicationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.library = root / "library"
        self.copy = root / "copy"
        self.library.mkdir()
        self.copy.mkdir()
        self.current = self.copy / "current"

    def test_publishes_independent_files_and_converges_on_replacement(self):
        (self.library / "nested").mkdir()
        source = self.library / "nested/note.md"
        source.write_bytes(b"# A Cloud note\n")
        version = refresh(self.library, self.copy)
        first_copy = self.current / "nested/note.md"
        self.assertEqual(source.read_bytes(), first_copy.read_bytes())
        self.assertNotEqual(source.stat().st_ino, first_copy.stat().st_ino)
        self.assertEqual(version, refresh(self.library, self.copy, previous=version))

        source.rename(self.library / "moved.md")
        (self.library / "moved.md").write_bytes(b"updated")
        (self.library / "nested").rmdir()
        refresh(self.library, self.copy, previous=version)
        self.assertFalse(first_copy.exists())
        self.assertEqual((self.current / "moved.md").read_bytes(), b"updated")
        (self.library / "moved.md").unlink()
        refresh(self.library, self.copy)
        self.assertEqual(list(self.current.iterdir()), [])

    def test_publishes_no_live_objects_aliases_unsafe_names_or_executables(self):
        reference = self.library / "reference.md"
        reference.write_bytes(b"ordinary")
        reference.chmod(0o660)
        previous = self.library / "previous.md"
        previous.write_bytes(b"old")
        refresh(self.library, self.copy)
        previous.unlink()
        previous.symlink_to(reference)

        (self.library / "Name").touch()
        (self.library / "name").touch()
        (self.library / "bad\\name").touch()
        script = self.library / "script"
        script.write_bytes(b"#!/bin/sh\n")
        script.chmod(0o755)
        linked = self.library / "linked"
        linked.touch()
        os.link(linked, self.library / "second-link")
        os.mkfifo(self.library / "pipe")
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(self.library / "socket"))
            listener.listen()
            refresh(self.library, self.copy)
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(str(self.library / "socket"))
                client.sendall(b"live control")
                with listener.accept()[0] as accepted:
                    self.assertEqual(accepted.recv(100), b"live control")

        self.assertEqual({path.name for path in self.current.iterdir()}, {"reference.md"})
        self.assertEqual((self.current / reference.name).stat().st_mode & 0o777, 0o644)

    def test_interrupted_scan_or_publication_preserves_previous_generation(self):
        note = self.library / "note.md"
        note.write_bytes(b"old")
        refresh(self.library, self.copy)
        note.write_bytes(b"new")
        with self.assertRaises(PublicationError):
            refresh(self.library, self.copy, max_bytes=1)
        self.assertEqual((self.current / note.name).read_bytes(), b"old")

        copy_file = Scan.copy_file

        def replace_source(scan, handle, info, destination):
            copy_file(scan, handle, info, destination)
            note.rename(self.library / "renamed.md")

        with patch.object(Scan, "copy_file", replace_source):
            with self.assertRaises((FileNotFoundError, PublicationError)):
                refresh(self.library, self.copy)
        self.assertEqual((self.current / note.name).read_bytes(), b"old")
        with patch("hcm.publication.exchange", side_effect=OSError(errno.ENOSPC, "fixture")):
            with self.assertRaises(OSError):
                refresh(self.library, self.copy)
        self.assertEqual((self.current / note.name).read_bytes(), b"old")
        refresh(self.library, self.copy)
        self.assertEqual((self.current / "renamed.md").read_bytes(), b"new")

    def test_rejected_move_depth_retains_the_last_readable_copy(self):
        parent = self.library.joinpath(*(["dir"] * 31))
        parent.mkdir(parents=True)
        (parent / "note.md").write_bytes(b"published")
        refresh(self.library, self.copy)
        (parent / "deeper").mkdir()
        (parent / "note.md").write_bytes(b"pending")
        with self.assertRaises(PublicationError):
            refresh(self.library, self.copy)
        published = self.current / parent.relative_to(self.library) / "note.md"
        self.assertEqual(published.read_bytes(), b"published")
        (parent / "deeper").rmdir()
        refresh(self.library, self.copy)
        self.assertEqual(published.read_bytes(), b"pending")

    def test_rejects_missing_library_or_nested_publication(self):
        with self.assertRaises(FileNotFoundError):
            refresh(self.library / "missing", self.copy)
        self.assertFalse(self.current.exists())
        nested = self.library / "copy"
        nested.mkdir()
        with self.assertRaises(PublicationError):
            refresh(self.library, nested)
        self.assertEqual(list(nested.iterdir()), [])
