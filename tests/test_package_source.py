"""The local bundle is reproducible and preserves existing outputs."""
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from zipfile import ZipFile

from tools import package_source
from tools.package_source import FILES, build


class SourcePackageTests(unittest.TestCase):
    def test_bundle_members_and_bytes_are_deterministic(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first.zip"
            second = Path(directory) / "second.zip"
            build(first)
            build(second)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            with ZipFile(first) as archive:
                self.assertIsNone(archive.testzip())
                self.assertEqual(archive.namelist(), sorted(FILES))
                self.assertIn("server.py", archive.namelist())
                self.assertIn("tools/resumo-http.awk", archive.namelist())
                self.assertIn("tests/test_metric_precision.py", archive.namelist())
                self.assertFalse(any(name.startswith((".git/", ".env"))
                                     for name in archive.namelist()))

    def test_existing_file_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "existing.zip"
            output.write_bytes(b"previous")
            with self.assertRaises(FileExistsError):
                build(output)
            self.assertEqual(output.read_bytes(), b"previous")

    def test_interrupted_write_never_publishes_partial_zip(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "new.zip"
            original = ZipFile.writestr
            def interrupted(archive, *args, **kwargs):
                original(archive, *args, **kwargs)
                raise OSError("synthetic write failure")
            with patch.object(ZipFile, "writestr", interrupted):
                with self.assertRaises(OSError):
                    build(output)
            self.assertFalse(output.exists())
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_source_size_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "VERSION").write_text("0.1.0")
            (root / "data.txt").write_bytes(b"x" * 2_000_000)
            with patch.object(package_source, "ROOT", root), patch.object(
                    package_source, "FILES", ("VERSION", "data.txt")):
                build(root / "ok.zip")
                (root / "data.txt").write_bytes(b"x" * 2_000_001)
                with self.assertRaises(ValueError):
                    build(root / "large.zip")
                self.assertFalse((root / "large.zip").exists())

    def test_mutation_during_staging_preserves_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "VERSION").write_text("0.1.0")
            source = root / "data.txt"
            source.write_bytes(b"old")
            output = root / "candidate.zip"
            original = ZipFile.writestr
            def mutate(archive, *args, **kwargs):
                original(archive, *args, **kwargs)
                source.write_bytes(b"changed size")
            with patch.object(package_source, "ROOT", root), patch.object(
                    package_source, "FILES", ("VERSION", "data.txt")), patch.object(
                    ZipFile, "writestr", mutate):
                with self.assertRaises(ValueError):
                    build(output)
            self.assertFalse(output.exists())
            self.assertEqual(sorted(p.name for p in root.iterdir()), ["VERSION", "data.txt"])
