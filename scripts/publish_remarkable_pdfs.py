"""Publish Remarks PDFs and native typed Markdown for reMarkable notes."""

from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path

if __package__:
    from .common import safe_component
else:
    from common import safe_component


def _is_list_item(paragraph: str) -> bool:
    """Recognize common Markdown list markers, including indented sub-items."""
    return bool(re.match(r"\s*(?:[-*+]\s|\d+[.)]\s)", paragraph))


def format_typed_pages(pages: list) -> str:
    """Format page paragraph data as Markdown while preserving paragraph breaks."""
    if not isinstance(pages, list) or not pages:
        raise ValueError("Typed reMarkable note has no pages.")

    page_sections = []
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("paragraphs"), list):
            raise ValueError("Typed reMarkable note contains invalid page data.")
        paragraphs = [
            paragraph.rstrip()
            for paragraph in page["paragraphs"]
            if isinstance(paragraph, str) and paragraph.strip()
        ]
        if not paragraphs:
            continue
        section = paragraphs[0]
        for previous, paragraph in zip(paragraphs, paragraphs[1:]):
            separator = (
                "\n"
                if _is_list_item(previous) and _is_list_item(paragraph)
                else "\n\n"
            )
            section += f"{separator}{paragraph}"
        page_sections.append(section)

    body = "\n\n".join(page_sections)
    if not body:
        raise ValueError("Typed reMarkable note has no readable text.")
    return body


def _format_typed_note(payload: dict) -> str:
    """Format native typed text as readable Markdown with one block per paragraph."""
    title = str(payload.get("title") or "Untitled")
    pages = payload.get("pages")
    body = format_typed_pages(pages)
    extra = ""
    if payload.get("created_time"):
        extra += f"created: {payload['created_time']}\n"
    if payload.get("modified_time"):
        extra += f"source_modified: {payload['modified_time']}\n"
    return (
        "---\n"
        f"title: {json.dumps(title, ensure_ascii=False)}\n"
        "source: reMarkable\n"
        f"pages: {len(pages)}\n"
        f"{extra}"
        "generated_by: writings-sync (edits may be overwritten)\n"
        "---\n\n"
        f"# {title}\n\n{body}\n"
    )


def publish_fallback_pdfs(
    remarks_dir: Path,
    pdf_dir: Path,
    markdown_dir: Path | None = None,
    overwrite_pdfs: bool = False,
) -> int:
    """Copy rendered PDFs, persist sidecars, and publish typed-only Markdown notes."""
    if not remarks_dir.is_dir():
        return 0

    sidecar_root = (
        markdown_dir / ".remarkable-typed-text" if markdown_dir is not None else None
    )

    typed_only_markers = sorted(
        path
        for path in remarks_dir.rglob("*.typed-only.json")
        if path.is_file() and not path.is_symlink()
    )
    for marker in typed_only_markers:
        payload = json.loads(marker.read_text(encoding="utf-8"))
        title = safe_component(
            str(payload.get("title") or marker.name.removesuffix(".typed-only.json"))
        )
        relative_parent = marker.relative_to(remarks_dir).parent
        typed_pdf = pdf_dir / relative_parent / f"{title}.pdf"
        typed_pdf.unlink(missing_ok=True)
        if markdown_dir is not None:
            note_path = markdown_dir / "reMarkable" / relative_parent / f"{title}.md"
            note_path.parent.mkdir(parents=True, exist_ok=True)
            note_path.write_text(_format_typed_note(payload), encoding="utf-8")
        if sidecar_root is not None:
            target = sidecar_root / marker.relative_to(remarks_dir)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(marker, target)

    if sidecar_root is not None:
        for pattern in ("*.typed-text.json", "*.md"):
            for sidecar in sorted(
                path
                for path in remarks_dir.rglob(pattern)
                if path.is_file() and not path.is_symlink()
            ):
                target = sidecar_root / sidecar.relative_to(remarks_dir)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sidecar, target)

    copied = 0
    for source in sorted(
        path
        for path in remarks_dir.rglob("*")
        if path.is_file() and path.suffix.casefold() == ".pdf"
    ):
        name = source.name
        if name.casefold().endswith(" _remarks.pdf"):
            suffix = " _remarks.pdf"
        elif name.casefold().endswith("_remarks.pdf"):
            suffix = "_remarks.pdf"
        else:
            continue
        target_name = name[: -len(suffix)] + ".pdf"
        target = pdf_dir / source.relative_to(remarks_dir).with_name(target_name)
        if target.exists() and not overwrite_pdfs:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied += 1
    return copied


def main() -> None:
    """Parse source and destination directories and publish Remarks outputs."""
    parser = argparse.ArgumentParser()
    parser.add_argument("remarks_dir", type=Path)
    parser.add_argument("pdf_dir", type=Path)
    parser.add_argument("markdown_dir", type=Path, nargs="?")
    args = parser.parse_args()
    typed_only_count = (
        sum(
            1
            for path in args.remarks_dir.rglob("*.typed-only.json")
            if path.is_file() and not path.is_symlink()
        )
        if args.remarks_dir.is_dir()
        else 0
    )
    copied = publish_fallback_pdfs(args.remarks_dir, args.pdf_dir, args.markdown_dir)
    print(
        f"Published {typed_only_count} typed-only Markdown note(s) and "
        f"{copied} rendered PDF(s)."
    )


if __name__ == "__main__":
    main()
