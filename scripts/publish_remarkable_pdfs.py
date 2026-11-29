"""Publish Remarks PDFs and native typed Markdown for reMarkable notes."""

from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path


def _safe_component(value: str) -> str:
    """Make generated note names safe on Windows and POSIX filesystems."""
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip().rstrip(".")
    if not value or value in {".", ".."}:
        value = "untitled"
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", value):
        value = f"_{value}"
    return value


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
        if len(pages) > 1:
            section = f"## Page {page.get('page', '?')}\n\n{section}"
        page_sections.append(section)

    body = "\n\n---\n\n".join(page_sections)
    if not body:
        raise ValueError("Typed reMarkable note has no readable text.")
    return body


def _is_list_item(paragraph: str) -> bool:
    """Recognize common Markdown list markers, including indented sub-items."""
    return bool(re.match(r"\s*(?:[-*+]\s|\d+[.)]\s)", paragraph))


def _format_typed_note(payload: dict) -> str:
    """Format native typed text as readable Markdown with one block per paragraph."""
    title = str(payload.get("title") or "Untitled")
    pages = payload.get("pages")
    body = format_typed_pages(pages)
    return (
        "---\n"
        f"title: {json.dumps(title, ensure_ascii=False)}\n"
        "source: reMarkable\n"
        f"pages: {len(pages)}\n"
        "---\n\n"
        "> [!WARNING] **Do not edit this generated file**\n"
        "> Update the typed text on your reMarkable device; a later sync may overwrite edits here.\n\n"
        f"# {title}\n\n{body}\n"
    )


def publish_fallback_pdfs(
    remarks_dir: Path, pdf_dir: Path, markdown_dir: Path | None = None
) -> int:
    """Copy fallback PDFs and publish typed-only notes without generating PDFs."""
    if not remarks_dir.is_dir():
        return 0

    typed_only_markers = sorted(
        path
        for path in remarks_dir.rglob("*.typed-only.json")
        if path.is_file() and not path.is_symlink()
    )
    for marker in typed_only_markers:
        payload = json.loads(marker.read_text(encoding="utf-8"))
        title = _safe_component(
            str(payload.get("title") or marker.name.removesuffix(".typed-only.json"))
        )
        relative_parent = marker.relative_to(remarks_dir).parent
        typed_pdf = pdf_dir / relative_parent / f"{title}.pdf"
        typed_pdf.unlink(missing_ok=True)
        if markdown_dir is not None:
            note_path = markdown_dir / "reMarkable" / relative_parent / f"{title}.md"
            note_path.parent.mkdir(parents=True, exist_ok=True)
            note_path.write_text(_format_typed_note(payload), encoding="utf-8")

    if markdown_dir is not None:
        for marker in sorted(
            path
            for path in remarks_dir.rglob("*.typed-text.json")
            if path.is_file() and not path.is_symlink()
        ):
            target = markdown_dir / ".remarkable-typed-text" / marker.relative_to(remarks_dir)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(marker, target)

    copied = 0
    for source in sorted(
        path for path in remarks_dir.rglob("*") if path.is_file() and path.suffix.casefold() == ".pdf"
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
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied += 1
    return copied


def main() -> None:
    """Parse source and destination directories and publish fallback PDFs."""
    parser = argparse.ArgumentParser()
    parser.add_argument("remarks_dir", type=Path)
    parser.add_argument("pdf_dir", type=Path)
    parser.add_argument("markdown_dir", type=Path, nargs="?")
    args = parser.parse_args()
    typed_only_count = sum(
        1
        for path in args.remarks_dir.rglob("*.typed-only.json")
        if path.is_file() and not path.is_symlink()
    ) if args.remarks_dir.is_dir() else 0
    copied = publish_fallback_pdfs(args.remarks_dir, args.pdf_dir, args.markdown_dir)
    print(
        f"Published {typed_only_count} typed-only Markdown note(s) and "
        f"{copied} fallback PDF(s)."
    )


if __name__ == "__main__":
    main()