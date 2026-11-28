"""Tests for safe extraction and preparation of reMarkable source archives."""

import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.prepare_remarkable import prepare_remarkable


class PrepareRemarkableTests(unittest.TestCase):
    """Check archive extraction and copying of already-expanded source files."""

    def test_extracts_notebook_files_and_ignores_zip_slip_paths(self):
        """Extract notebook contents while preventing traversal outside the target."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "cloud"
            archive = source / "Work" / "Projects" / "notebook.rmdoc"
            archive.parent.mkdir(parents=True)
            with zipfile.ZipFile(archive, "w") as notebook:
                notebook.writestr("abc.content", "{}")
                notebook.writestr("pages/page-1.rm", "stroke data")
                notebook.writestr("../outside.txt", "must not escape")

            destination = root / "prepared"
            count = prepare_remarkable(source, destination)

            self.assertGreaterEqual(count, 2)
            content_files = list(destination.rglob("abc.content"))
            self.assertEqual(len(content_files), 1)
            self.assertEqual(content_files[0].relative_to(destination).parts[:2], ("Work", "Projects"))
            self.assertFalse((root / "outside.txt").exists())

    def test_copies_already_expanded_source_files(self):
        """Copy non-archive files into the prepared source directory."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "cloud"
            source.mkdir()
            (source / "note.content").write_text("{}", encoding="utf-8")

            destination = root / "prepared"
            self.assertEqual(prepare_remarkable(source, destination), 1)
            self.assertTrue((destination / "expanded-source" / "note.content").exists())


if __name__ == "__main__":
    unittest.main()