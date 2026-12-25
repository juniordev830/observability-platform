"""The local bundle is reproducible and preserves existing outputs."""
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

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
