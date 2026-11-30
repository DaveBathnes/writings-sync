"""Run Remarks with device profiles for current reMarkable hardware."""

from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path

DEVICE_CODE_MAP = {
    "PAPER_PRO": "RMPP",
    "PAPER_PRO_MOVE": "RMPPM",
    "PAPER_PURE": "RMPPURE",
}


def _is_typed_only(document_type: str, pages: list[dict]) -> bool:
    """Return true only for notebooks with typed text and no page-layer content."""
    return (
        document_type == "notebook"
        and any(page["paragraphs"] for page in pages)
        and not any(page["has_page_content"] for page in pages)
    )


def _render_typed_paragraph(paragraph, paragraph_style) -> str:
    """Render typed paragraphs in readable Markdown rather than the compact upstream template."""
    segments = []
    for segment in paragraph.contents:
        text = segment.text
        if segment.formatting.bold:
            text = f"**{text}**"
        if segment.formatting.italic:
            text = f"_{text}_"
        segments.append(text)
    content = "".join(segments).strip()
    style = paragraph.style.legacy_style.value
    if style == paragraph_style.HEADING:
        return f"## {content}"
    if style == paragraph_style.BOLD:
        return f"**{content}**"
    if style in {paragraph_style.BULLET, paragraph_style.BULLET2}:
        indent = "  " if style == paragraph_style.BULLET2 else ""
        return f"{indent}- {content}"
    if style == paragraph_style.CHECKBOX:
        return f"- [ ] {content}"
    if style == paragraph_style.CHECKBOX_CHECKED:
        return f"- [x] {content}"
    return content


def _typed_text_payload(input_directory: Path) -> dict | None:
    """Read native typed paragraphs and identify documents that need no PDF."""
    try:
        import pylibrm_lines
        from pylibrm_lines.text import ParagraphStyle
        from remarks.Document import Document
        from rm_api.models import LocalDocument
    except ImportError:
        return None

    metadata_files = list(input_directory.glob("*.metadata"))
    if len(metadata_files) != 1:
        return None

    try:
        document = Document(metadata_files[0])
        if document.doc_type != "notebook":
            return None
        local_document = LocalDocument.load_rmdoc(input_directory)
        pages = []
        for page_uuid, page_index, _ in sorted(
            document.pages(), key=lambda page: page[1]
        ):
            tree = pylibrm_lines.SceneTree.from_document(local_document, page_uuid)
            renderer = pylibrm_lines.Renderer(tree)
            paragraphs = [
                rendered
                for paragraph in (renderer.paragraphs or [])
                if (rendered := _render_typed_paragraph(paragraph, ParagraphStyle))
            ]
            renderer.config.use_whitelist = True
            renderer.config.follow_rules_in_json = True
            page_layers = renderer.layers or []
            has_page_content = any(
                layer.lines or layer.images or layer.glyph_ranges
                for layer in page_layers
            )
            pages.append(
                {
                    "page": page_index + 1,
                    "paragraphs": paragraphs,
                    "has_page_content": has_page_content,
                }
            )
        if not any(page["paragraphs"] for page in pages):
            return None
    except Exception as error:
        logging.warning(
            "Could not safely identify typed-only content in %s; using the normal "
            "renderer instead: %s",
            metadata_files[0].name,
            error,
        )
        return None

    return {
        "document_id": metadata_files[0].stem,
        "title": document.name,
        "typed_only": _is_typed_only(document.doc_type, pages),
        "pages": [
            {"page": page["page"], "paragraphs": page["paragraphs"]}
            for page in pages
        ],
    }


def render_document(input_dir: Path, output_dir: Path, device: str, run_remarks_fn) -> None:
    """Extract native typed text and render PDF/Markdown output for one document."""
    output_dir.mkdir(parents=True, exist_ok=True)
    typed_text = _typed_text_payload(input_dir)
    if typed_text:
        suffix = ".typed-only.json" if typed_text["typed_only"] else ".typed-text.json"
        marker = output_dir / f"{typed_text['document_id']}{suffix}"
        marker.write_text(
            json.dumps(typed_text, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        if typed_text["typed_only"]:
            doc_tag = str(typed_text["document_id"])[:8]
            print(f"Using native Markdown for typed-only notebook [{doc_tag}].")
            return

    profile = DEVICE_CODE_MAP[device]
    run_remarks_fn(input_dir, output_dir, device=profile)


def main() -> None:
    """Use selected device profiles and render one document or a JSON batch."""
    os.environ.setdefault("XDG_CACHE_HOME", "/tmp/.cache")
    Path(os.environ["XDG_CACHE_HOME"]).mkdir(parents=True, exist_ok=True)

    from rmc.exporters.svg import DEVICE_PROFILES

    DEVICE_PROFILES.update(
        {
            "RMPPM": {"width": 954, "height": 1696, "dpi": 264},
            "RMPPURE": {"width": 1404, "height": 1872, "dpi": 226},
        }
    )

    parser = argparse.ArgumentParser()
    parser.add_argument("--batch", type=Path, help="JSON list of render jobs.")
    parser.add_argument("input_dir", type=Path, nargs="?")
    parser.add_argument("output_dir", type=Path, nargs="?")
    parser.add_argument(
        "device",
        nargs="?",
        choices=tuple(DEVICE_CODE_MAP),
    )
    args = parser.parse_args()

    from remarks import run_remarks

    logging.basicConfig(format="%(message)s", level="WARNING")

    if args.batch is not None:
        jobs = json.loads(args.batch.read_text(encoding="utf-8"))
        for job in jobs:
            device = job["device"]
            if device not in DEVICE_CODE_MAP:
                raise ValueError(f"Unsupported device profile in batch: {device!r}")
            render_document(
                Path(job["input_dir"]),
                Path(job["output_dir"]),
                device,
                run_remarks,
            )
        return

    if args.input_dir is None or args.output_dir is None or args.device is None:
        parser.error("Provide either --batch MANIFEST or input_dir output_dir device.")
    render_document(args.input_dir, args.output_dir, args.device, run_remarks)


if __name__ == "__main__":
    main()
