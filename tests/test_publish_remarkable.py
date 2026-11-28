"""Tests for publishing Remarks PDF fallbacks without replacing preferred PDFs."""

import tempfile
import unittest
from pathlib import Path

from scripts.publish_remarkable_pdfs import publish_fallback_pdfs


class PublishRemarkablePdfsTests(unittest.TestCase):
    """Verify fallback files are copied only when no preferred PDF exists."""

    def test_publishes_fallback_and_preserves_preferred_pdf(self):
        """Publish a fallback PDF and leave an existing preferred PDF unchanged."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            remarks = root / "remarks"
            output = root / "reMarkable"
            remarks.mkdir()
            output.mkdir()
            (remarks / "Fallback _remarks.pdf").write_bytes(b"fallback")
            (remarks / "Preferred _remarks.pdf").write_bytes(b"fallback copy")
            (output / "Preferred.pdf").write_bytes(b"preferred")

            copied = publish_fallback_pdfs(remarks, output)

            self.assertEqual(copied, 1)
            self.assertEqual((output / "Fallback.pdf").read_bytes(), b"fallback")
            self.assertEqual((output / "Preferred.pdf").read_bytes(), b"preferred")


if __name__ == "__main__":
    unittest.main()