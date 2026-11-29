"""Tests for native reMarkable typed text detection and Markdown formatting."""

import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts.remarks_renderer import (
    _is_typed_only,
    _render_typed_paragraph,
    _typed_text_payload,
)


class RemarksRendererTests(unittest.TestCase):
    """Keep typed-only detection conservative and typed paragraph structure intact."""

    def test_only_text_notebooks_bypass_pdf_rendering(self):
        """A document with drawn page content or a non-notebook type keeps its PDF."""
        text_only_pages = [{"paragraphs": ["Typed text"], "has_page_content": False}]
        mixed_pages = [{"paragraphs": ["Typed text"], "has_page_content": True}]

        self.assertTrue(_is_typed_only("notebook", text_only_pages))
        self.assertFalse(_is_typed_only("pdf", text_only_pages))
        self.assertFalse(_is_typed_only("notebook", mixed_pages))
        self.assertFalse(
            _is_typed_only(
                "notebook",
                [{"paragraphs": [], "has_page_content": False}],
            )
        )

    def test_typed_paragraphs_use_readable_markdown_styles(self):
        """Preserve headings, list markers, and inline emphasis with useful hierarchy."""
        styles = SimpleNamespace(
            HEADING=1,
            BOLD=2,
            BULLET=3,
            BULLET2=4,
            CHECKBOX=5,
            CHECKBOX_CHECKED=6,
        )

        def paragraph(text, style, bold=False, italic=False):
            segment = SimpleNamespace(
                text=text,
                formatting=SimpleNamespace(bold=bold, italic=italic),
            )
            return SimpleNamespace(
                contents=[segment],
                style=SimpleNamespace(legacy_style=SimpleNamespace(value=style)),
            )

        self.assertEqual(
            _render_typed_paragraph(paragraph("Section", 1), styles),
            "## Section",
        )
        self.assertEqual(
            _render_typed_paragraph(paragraph("item", 3, bold=True, italic=True), styles),
            "- _**item**_",
        )
        self.assertEqual(
            _render_typed_paragraph(paragraph("nested item", 4), styles),
            "  - nested item",
        )
        self.assertEqual(
            _render_typed_paragraph(paragraph("Task", 5), styles),
            "- [ ] Task",
        )
        self.assertEqual(
            _render_typed_paragraph(paragraph("Done", 6), styles),
            "- [x] Done",
        )

    def test_mixed_notebook_retains_native_typed_paragraphs(self):
        """Keep typed paragraph structure available when page layers need rendering."""
        segment = SimpleNamespace(
            text="First paragraph.",
            formatting=SimpleNamespace(bold=False, italic=False),
        )
        paragraph = SimpleNamespace(
            contents=[segment],
            style=SimpleNamespace(legacy_style=SimpleNamespace(value=0)),
        )
        renderer = SimpleNamespace(
            paragraphs=[paragraph],
            config=SimpleNamespace(),
            layers=[SimpleNamespace(lines=[object()], images=[], glyph_ranges=[])],
        )
        pylibrm_lines = types.ModuleType("pylibrm_lines")
        pylibrm_lines.SceneTree = SimpleNamespace(
            from_document=Mock(return_value="scene-tree")
        )
        pylibrm_lines.Renderer = Mock(return_value=renderer)
        text_module = types.ModuleType("pylibrm_lines.text")
        text_module.ParagraphStyle = SimpleNamespace(
            HEADING=1,
            BOLD=2,
            BULLET=3,
            BULLET2=4,
            CHECKBOX=5,
            CHECKBOX_CHECKED=6,
        )
        pylibrm_lines.text = text_module

        document = SimpleNamespace(
            doc_type="notebook",
            name="Mixed note",
            pages=Mock(return_value=[("page-id", 0, None)]),
        )
        remarks_package = types.ModuleType("remarks")
        remarks_package.__path__ = []
        remarks_document = types.ModuleType("remarks.Document")
        remarks_document.Document = Mock(return_value=document)
        rm_api_package = types.ModuleType("rm_api")
        rm_api_package.__path__ = []
        rm_api_models = types.ModuleType("rm_api.models")
        rm_api_models.LocalDocument = SimpleNamespace(
            load_rmdoc=Mock(return_value="local-document")
        )

        with tempfile.TemporaryDirectory() as temporary:
            input_directory = Path(temporary)
            (input_directory / "document-id.metadata").touch()
            with patch.dict(
                sys.modules,
                {
                    "pylibrm_lines": pylibrm_lines,
                    "pylibrm_lines.text": text_module,
                    "remarks": remarks_package,
                    "remarks.Document": remarks_document,
                    "rm_api": rm_api_package,
                    "rm_api.models": rm_api_models,
                },
            ):
                payload = _typed_text_payload(input_directory)

        self.assertIsNotNone(payload)
        self.assertFalse(payload["typed_only"])
        self.assertEqual(payload["pages"][0]["paragraphs"], ["First paragraph."])


if __name__ == "__main__":
    unittest.main()