"""Tests for publishing Remarks PDF fallbacks without replacing preferred PDFs."""

import json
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

    def test_publishes_typed_only_note_without_pdf_and_preserves_source_folder(self):
        """Keep typed text as structured Markdown, not a redundant rendered PDF."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            remarks = root / "remarks" / "Work" / "Projects"
            output = root / "reMarkable" / "Work" / "Projects"
            markdown = root / "Markdown"
            remarks.mkdir(parents=True)
            output.mkdir(parents=True)
            (output / "Typed note.pdf").write_bytes(b"redundant pdf")
            (remarks / "note-id.typed-only.json").write_text(
                json.dumps(
                    {
                        "document_id": "note-id",
                        "title": "Typed note",
                        "pages": [
                            {
                                "page": 1,
                                "paragraphs": [
                                    "First clear paragraph.",
                                    "Second clear paragraph.",
                                    "- First item",
                                    "  - Nested item",
                                    "2. Final item",
                                ],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            copied = publish_fallback_pdfs(
                root / "remarks", root / "reMarkable", markdown
            )

            note = markdown / "reMarkable" / "Work" / "Projects" / "Typed note.md"
            content = note.read_text(encoding="utf-8")
            self.assertEqual(copied, 0)
            self.assertFalse((output / "Typed note.pdf").exists())
            self.assertIn("generated_by: writings-sync", content)
            self.assertNotIn("[!WARNING]", content)
            self.assertLess(content.index("generated_by:"), content.index("# Typed note"))
            self.assertIn("First clear paragraph.\n\nSecond clear paragraph.", content)
            self.assertIn(
                "- First item\n  - Nested item\n2. Final item", content
            )

    def test_persists_mixed_document_typed_text_sidecar(self):
        """Keep paragraph data available after the temporary renderer output is gone."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            remarks = root / "remarks" / "Work"
            remarks.mkdir(parents=True)
            sidecar = remarks / "document-id.typed-text.json"
            payload = {
                "document_id": "document-id",
                "title": "Introduction",
                "typed_only": False,
                "pages": [
                    {
                        "page": 1,
                        "paragraphs": ["First paragraph.", "Second paragraph."],
                    }
                ],
            }
            sidecar.write_text(json.dumps(payload), encoding="utf-8")
            markdown = root / "Markdown"

            publish_fallback_pdfs(root / "remarks", root / "reMarkable", markdown)

            persisted = (
                markdown
                / ".remarkable-typed-text"
                / "Work"
                / "document-id.typed-text.json"
            )
            self.assertEqual(json.loads(persisted.read_text(encoding="utf-8")), payload)


if __name__ == "__main__":
    unittest.main()