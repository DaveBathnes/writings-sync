"""Tests for safe extraction and preparation of reMarkable source archives."""

import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.prepare_remarkable import prepare_remarkable


class PrepareRemarkableTests(unittest.TestCase):
    """Check archive extraction and copying of already-expanded source files."""

    def test_extracts_notebook_files_into_xochitl_root_and_ignores_zip_slip_paths(self):
        """Expose metadata at the root where Remarks searches for Xochitl files."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "cloud"
            archive = source / "Work" / "Projects" / "notebook.rmdoc"
            archive.parent.mkdir(parents=True)
            with zipfile.ZipFile(archive, "w") as notebook:
                notebook.writestr("abc.metadata", '{"type":"DocumentType"}')
                notebook.writestr("abc.content", "{}")
                notebook.writestr("abc/page-1.rm", "stroke data")
                notebook.writestr("../outside.txt", "must not escape")

            destination = root / "prepared"
            count = prepare_remarkable(source, destination)

            self.assertEqual(count, 3)
            self.assertTrue((destination / "abc.metadata").is_file())
            self.assertTrue((destination / "abc.content").is_file())
            self.assertTrue((destination / "abc" / "page-1.rm").is_file())
            self.assertFalse((root / "outside.txt").exists())

    def test_copies_already_expanded_source_files(self):
        """Copy non-archive files into the prepared source directory."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "cloud"
            source.mkdir()
            (source / "note.metadata").write_text("{}", encoding="utf-8")
            (source / "note.content").write_text("{}", encoding="utf-8")

            destination = root / "prepared"
            self.assertEqual(prepare_remarkable(source, destination), 2)
            self.assertTrue((destination / "note.metadata").exists())
            self.assertTrue((destination / "note.content").exists())


if __name__ == "__main__":
    unittest.main()