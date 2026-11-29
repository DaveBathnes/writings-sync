"""Create cached, page-aware Markdown notes from synced PDFs."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
from pathlib import Path, PurePosixPath
from typing import Any

if __package__:
    from .integrations.gemini import (
        GeminiTranscriber,
        TransientGeminiError,
        _is_transient_gemini_error,
    )
    from .publish_remarkable_pdfs import format_typed_pages
else:
    from integrations.gemini import (
        GeminiTranscriber,
        TransientGeminiError,
        _is_transient_gemini_error,
    )
    from publish_remarkable_pdfs import format_typed_pages


PENDING_SOURCES_KEY = "_pending_sources"
MARKDOWN_FORMAT_VERSION = 2
DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"


def _safe_component(value: str) -> str:
    """Convert a note path component into a portable, non-reserved filename part."""
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip().rstrip(".")
    if not value or value in {".", ".."}:
        value = "untitled"
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", value):
        value = f"_{value}"
    return value


def _safe_relative_path(relative: Path) -> Path:
    """Sanitize every component of a relative path before writing generated files."""
    return Path(*(_safe_component(part) for part in relative.parts))


def _split_frontmatter(markdown: str) -> tuple[dict[str, Any], str]:
    """Separate YAML frontmatter from Markdown content, tolerating invalid metadata."""
    lines = markdown.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, markdown
    for end in range(1, len(lines)):
        if lines[end].strip() == "---":
            try:
                import yaml

                metadata = yaml.safe_load("\n".join(lines[1:end])) or {}
            except Exception:
                metadata = {}
            body = "\n".join(lines[end + 1 :]).strip()
            return metadata if isinstance(metadata, dict) else {}, body
    return {}, markdown


def format_page_transcriptions(pages: list[tuple[int, str]]) -> str:
    """Format page text with explicit separators, including blank pages."""
    sections = []
    for page_number, text in pages:
        content = text.strip() or "[No readable text on this page.]"
        sections.append(f"### Page {page_number}\n\n{content}")
    return "\n\n---\n\n".join(sections)


def _render_pdf_pages(pdf_path: Path, image_dir: Path, dpi: int = 144) -> list[Path]:
    """Render each PDF page as a JPEG image and return the generated image paths."""
    try:
        import pymupdf as fitz
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError("Install the packages listed in requirements.txt") from exc

    image_dir.mkdir(parents=True, exist_ok=True)
    rendered: list[Path] = []
    scale = dpi / 72
    with fitz.open(pdf_path) as document:
        for index, page in enumerate(document, start=1):
            pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            image_path = image_dir / f"page-{index:03d}.jpg"
            with Image.open(io.BytesIO(pixmap.tobytes("png"))) as image:
                image.convert("RGB").save(image_path, "JPEG", quality=88, optimize=True)
            rendered.append(image_path)
    if not rendered:
        raise RuntimeError(f"PDF contains no pages: {pdf_path}")
    return rendered


def _find_pdf_files(source_dir: Path) -> list[Path]:
    """Find PDF files regardless of extension casing on the runner platform."""
    return sorted(
        path
        for path in source_dir.rglob("*")
        if path.is_file() and path.suffix.casefold() == ".pdf"
    )


def _load_native_markdown(remarks_dir: Path | None, pdf_path: Path) -> tuple[dict[str, Any], str]:
    """Load matching Remarks Markdown and return its metadata and body if available."""
    if remarks_dir is None or not remarks_dir.is_dir():
        return {}, ""
    pdf_stem = pdf_path.stem.casefold()
    candidates = sorted(
        path
        for path in remarks_dir.rglob("*")
        if path.is_file()
        and path.suffix.casefold() == ".md"
        and path.stem.casefold() in {pdf_stem, f"{pdf_stem} _obsidian"}
    )
    if not candidates:
        return {}, ""
    text = candidates[0].read_text(encoding="utf-8")
    return _split_frontmatter(text)


def _load_prior_page_transcriptions(note_path: Path) -> dict[str, str]:
    """Recover page results from an existing note created before cache state saved them."""
    if not note_path.is_file():
        return {}
    try:
        _, body = _split_frontmatter(note_path.read_text(encoding="utf-8"))
    except OSError:
        return {}
    heading = re.search(r"(?m)^## Handwriting transcription\s*$", body)
    if heading is None:
        return {}
    section = body[heading.end() :]
    next_section = re.search(r"(?m)^## (?!Handwriting transcription)[^\n]*\s*$", section)
    if next_section is not None:
        section = section[: next_section.start()]
    page_headings = list(re.finditer(r"(?m)^### Page (\d+)\s*$", section))
    pages = {}
    for index, page_heading in enumerate(page_headings):
        end = (
            page_headings[index + 1].start()
            if index + 1 < len(page_headings)
            else len(section)
        )
        text = section[page_heading.end() : end].strip()
        if text:
            pages[page_heading.group(1)] = text
    return pages


def _load_typed_text(
    remarks_dir: Path | None,
    output_dir: Path,
    relative_parent: Path,
    title: str,
) -> str:
    """Load paragraph-preserving native text emitted alongside Remarks output."""
    marker_directories = [output_dir / ".remarkable-typed-text" / relative_parent]
    if remarks_dir is not None:
        marker_directories.insert(0, remarks_dir / relative_parent)
    for marker_directory in marker_directories:
        if not marker_directory.is_dir():
            continue
        for marker in sorted(marker_directory.glob("*.typed-text.json")):
            try:
                payload = json.loads(marker.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if (
                not isinstance(payload, dict)
                or str(payload.get("title", "")).casefold() != title.casefold()
            ):
                continue
            try:
                return format_typed_pages(payload.get("pages"))
            except (TypeError, ValueError):
                continue
    return ""


def _load_google_drive_metadata(google_drive_dir: Path, pdf_path: Path) -> dict[str, Any]:
    """Read the sync manifest entry associated with a Google Drive source PDF."""
    index_path = google_drive_dir / ".google-drive-sync.json"
    if not index_path.is_file():
        return {}
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(index, dict):
        return {}
    relative = pdf_path.relative_to(google_drive_dir).as_posix()
    files = index.get("files", {})
    if not isinstance(files, dict):
        return {}
    metadata = files.get(relative, {})
    if not isinstance(metadata, dict):
        return {}
    return {key: value for key, value in metadata.items() if key != "md5_checksum"}


def _write_json(path: Path, value: dict[str, Any]) -> None:
    """Persist JSON through a temporary file so updates are atomic."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _pending_sources(state: dict[str, Any]) -> set[str]:
    """Read source names whose transcription must be retried on a later run."""
    pending = state.get(PENDING_SOURCES_KEY, [])
    if not isinstance(pending, list):
        return set()
    return {source for source in pending if source in {"reMarkable", "Google Drive"}}


def _store_pending_sources(state: dict[str, Any], pending: set[str]) -> None:
    """Persist or clear the source-level retry marker in the transcription cache."""
    if pending:
        state[PENDING_SOURCES_KEY] = sorted(pending)
    else:
        state.pop(PENDING_SOURCES_KEY, None)


def _remove_stale_note_files(
    source: str,
    stale_keys: set[str],
    state: dict[str, Any],
    output_dir: Path,
    active_note_paths: set[str],
    active_asset_paths: set[str],
) -> bool:
    """Remove generated Markdown and page assets for source PDFs that disappeared."""
    changed = False
    note_root = output_dir / source
    asset_root = output_dir / "assets" / source
    for cache_key in stale_keys:
        state.pop(cache_key, None)
        changed = True
        relative_name = cache_key[len(source) + 1 :]
        if "\\" in relative_name or ":" in relative_name:
            continue
        relative = PurePosixPath(relative_name)
        if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
            continue
        safe_relative = _safe_relative_path(Path(*relative.parts))
        note_path = note_root / safe_relative.with_suffix(".md")
        note_key = note_path.relative_to(output_dir).as_posix().casefold()
        try:
            note_path.resolve().relative_to(note_root.resolve())
        except ValueError:
            continue
        if (
            note_key not in active_note_paths
            and note_path.is_file()
            and not note_path.is_symlink()
        ):
            note_path.unlink()
        asset_path = asset_root / safe_relative.with_suffix("")
        asset_key = asset_path.relative_to(output_dir).as_posix().casefold()
        try:
            asset_path.resolve().relative_to(asset_root.resolve())
        except ValueError:
            continue
        if (
            asset_key not in active_asset_paths
            and asset_path.is_dir()
            and not asset_path.is_symlink()
        ):
            shutil.rmtree(asset_path)
        for parent, root in ((note_path.parent, note_root), (asset_path.parent, asset_root)):
            while parent != root and parent.is_dir() and not parent.is_symlink():
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
    return changed


def _build_markdown(
    title: str,
    source: str,
    pdf_path: Path,
    note_path: Path,
    page_images: list[Path],
    page_transcriptions: list[tuple[int, str]],
    native_metadata: dict[str, Any],
    native_body: str,
    source_metadata: dict[str, Any],
    pdf_hash: str,
) -> str:
    """Build one note's YAML metadata, native text, page transcription, and images."""
    import yaml

    try:
        pdf_reference = Path(os.path.relpath(pdf_path, note_path.parent)).as_posix()
    except ValueError:
        pdf_reference = pdf_path.as_posix()
    metadata = dict(native_metadata)
    metadata.update(
        {
            "title": title,
            "source": source,
            "source_pdf": pdf_reference,
            "pages": len(page_images),
            "pdf_sha256": pdf_hash,
        }
    )
    if source_metadata.get("modified_time"):
        metadata["source_modified"] = source_metadata["modified_time"]
    if source_metadata.get("source_path"):
        metadata["source_path"] = source_metadata["source_path"]
    if source_metadata.get("drive_file_id"):
        metadata["drive_file_id"] = source_metadata["drive_file_id"]

    frontmatter = yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False).rstrip()
    content = native_body.strip() or f"# {title}"
    transcript = format_page_transcriptions(page_transcriptions)
    image_sections = []
    for page_number, image_path in enumerate(page_images, start=1):
        relative_image = Path(os.path.relpath(image_path, note_path.parent)).as_posix()
        image_sections.append(f"### Page {page_number}\n\n![Page {page_number}](<{relative_image}>)")
    images = "\n\n---\n\n".join(image_sections)

    warning = (
        "> [!WARNING] **Do not edit this generated file**\n"
        "> This file is generated from the source document and may be overwritten during a future sync.\n\n"
    )
    return (
        f"---\n{frontmatter}\n---\n\n{warning}{content}\n\n"
        f"## Handwriting transcription\n\n{transcript}\n\n"
        f"## Original pages\n\n{images}\n"
    )


def transcribe_pdf_sources(
    google_drive_dir: Path,
    remarkable_dir: Path,
    remarks_dir: Path | None,
    output_dir: Path,
    api_key: str,
    model: str = DEFAULT_GEMINI_MODEL,
    include_remarkable: bool = True,
    include_google_drive: bool = True,
) -> int:
    """Transcribe changed PDFs from both sources and return the number of notes updated."""
    transcriber: GeminiTranscriber | None = None
    state_path = output_dir / ".transcription-state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    except (OSError, json.JSONDecodeError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    processed = 0

    sources = [("Google Drive", google_drive_dir)] if include_google_drive else []
    if include_remarkable:
        sources.insert(0, ("reMarkable", remarkable_dir))
    for source, source_dir in sources:
        if not source_dir.is_dir():
            continue
        active_keys: set[str] = set()
        active_note_paths: set[str] = set()
        active_asset_paths: set[str] = set()
        source_has_deferred_work = False
        for pdf_path in _find_pdf_files(source_dir):
            if pdf_path.name.casefold().endswith("_remarks.pdf"):
                continue
            source_relative = pdf_path.relative_to(source_dir)
            output_relative = _safe_relative_path(source_relative).with_suffix(".md")
            note_path = output_dir / source / output_relative
            native_metadata, native_body = (
                _load_native_markdown(remarks_dir, pdf_path)
                if source == "reMarkable"
                else ({}, "")
            )
            if source == "reMarkable" and not native_metadata and note_path.is_file():
                try:
                    persisted_metadata, _ = _split_frontmatter(
                        note_path.read_text(encoding="utf-8")
                    )
                except OSError:
                    persisted_metadata = {}
                native_metadata = persisted_metadata
            source_metadata = (
                _load_google_drive_metadata(google_drive_dir, pdf_path)
                if source == "Google Drive"
                else {}
            )
            cache_input = hashlib.sha256()
            pdf_digest = hashlib.sha256()
            with pdf_path.open("rb") as pdf_file:
                for chunk in iter(lambda: pdf_file.read(1024 * 1024), b""):
                    pdf_digest.update(chunk)
                    cache_input.update(chunk)
            pdf_hash = pdf_digest.hexdigest()
            cache_input.update(native_body.encode("utf-8"))
            cache_input.update(
                json.dumps(native_metadata, sort_keys=True, default=str).encode("utf-8")
            )
            cache_input.update(
                json.dumps(source_metadata, sort_keys=True, default=str).encode("utf-8")
            )
            cache_key = f"{source}/{source_relative.as_posix()}"
            active_keys.add(cache_key)
            input_hash = cache_input.hexdigest()
            title = str(native_metadata.get("title") or pdf_path.stem)
            page_cache_input = hashlib.sha256()
            page_cache_input.update(pdf_hash.encode("utf-8"))
            page_cache_input.update(source.encode("utf-8"))
            page_cache_input.update(title.encode("utf-8"))
            page_input_hash = page_cache_input.hexdigest()
            if source == "reMarkable":
                typed_text = _load_typed_text(
                    remarks_dir, output_dir, source_relative.parent, title
                )
                if typed_text:
                    native_body = f"# {title}\n\n{typed_text}"
            note_cache_input = hashlib.sha256()
            note_cache_input.update(input_hash.encode("utf-8"))
            note_cache_input.update(native_body.encode("utf-8"))
            note_cache_input.update(str(MARKDOWN_FORMAT_VERSION).encode("ascii"))
            note_hash = note_cache_input.hexdigest()
            previous = state.get(cache_key, {})
            if not isinstance(previous, dict):
                previous = {}
            image_relative = _safe_relative_path(source_relative).with_suffix("")
            image_dir = output_dir / "assets" / source / image_relative
            active_note_paths.add(note_path.relative_to(output_dir).as_posix().casefold())
            active_asset_paths.add(image_dir.relative_to(output_dir).as_posix().casefold())
            if (
                previous.get("note_hash") == note_hash
                and previous.get("model") == model
                and previous.get("complete", True)
                and note_path.is_file()
            ):
                continue

            page_images = _render_pdf_pages(pdf_path, image_dir)
            cached_pages = {}
            previous_pages = previous.get("pages", {})
            if (
                previous.get("model") == model
                and (
                    previous.get("page_input_hash") == page_input_hash
                    or (
                        "page_input_hash" not in previous
                        and previous.get("input_hash") == input_hash
                    )
                )
                and isinstance(previous_pages, dict)
            ):
                cached_pages = {
                    str(page): text
                    for page, text in previous_pages.items()
                    if isinstance(text, str)
                }
                if not cached_pages:
                    cached_pages = _load_prior_page_transcriptions(note_path)

            page_transcriptions = []
            transcription_deferred = False
            for page_number, image_path in enumerate(page_images, start=1):
                page_key = str(page_number)
                if page_key in cached_pages:
                    text = cached_pages[page_key]
                else:
                    if transcriber is None:
                        transcriber = GeminiTranscriber(api_key, model)
                    try:
                        text = transcriber.transcribe_page(
                            image_path,
                            page_number,
                            str(native_metadata.get("title") or pdf_path.stem),
                            source,
                        )
                    except Exception as error:
                        if not _is_transient_gemini_error(error):
                            raise
                        state[cache_key] = {
                            "input_hash": input_hash,
                            "page_input_hash": page_input_hash,
                            "note_hash": note_hash,
                            "model": model,
                            "complete": False,
                            "pages": cached_pages,
                        }
                        pending = _pending_sources(state)
                        pending.add(source)
                        source_has_deferred_work = True
                        if getattr(error, "defer_remaining", False):
                            pending.update(
                                source_name for source_name, _ in sources
                            )
                        _store_pending_sources(state, pending)
                        _write_json(state_path, state)
                        print(
                            f"Gemini is temporarily unavailable for "
                            f"{source}/{source_relative.as_posix()} page {page_number}; "
                            "saved completed pages and will resume on a later run."
                        )
                        if getattr(error, "defer_remaining", False):
                            return processed
                        transcription_deferred = True
                        break
                    cached_pages[page_key] = text
                    state[cache_key] = {
                        "input_hash": input_hash,
                        "page_input_hash": page_input_hash,
                        "note_hash": note_hash,
                        "model": model,
                        "complete": False,
                        "pages": dict(cached_pages),
                    }
                    _write_json(state_path, state)
                page_transcriptions.append((page_number, text))

            if transcription_deferred:
                continue

            note_path.parent.mkdir(parents=True, exist_ok=True)
            markdown = _build_markdown(
                str(native_metadata.get("title") or pdf_path.stem),
                source,
                pdf_path,
                note_path,
                page_images,
                page_transcriptions,
                native_metadata,
                native_body,
                source_metadata,
                pdf_hash,
            )
            temporary_note = note_path.with_name(note_path.name + ".tmp")
            temporary_note.write_text(markdown, encoding="utf-8")
            os.replace(temporary_note, note_path)
            state[cache_key] = {
                "input_hash": input_hash,
                "page_input_hash": page_input_hash,
                "note_hash": note_hash,
                "model": model,
                "pages": dict(cached_pages),
            }
            _write_json(state_path, state)
            processed += 1
            print(f"Transcribed {source}/{source_relative.as_posix()} ({len(page_images)} page(s)).")

        stale_keys = {
            key
            for key in state
            if isinstance(key, str)
            and key.startswith(f"{source}/")
            and key not in active_keys
        }
        if _remove_stale_note_files(
            source,
            stale_keys,
            state,
            output_dir,
            active_note_paths,
            active_asset_paths,
        ):
            _write_json(state_path, state)

        pending = _pending_sources(state)
        source_was_pending = source in pending
        if source_has_deferred_work:
            pending.add(source)
        else:
            pending.discard(source)
        if source_was_pending or source_has_deferred_work:
            _store_pending_sources(state, pending)
            _write_json(state_path, state)

    return processed


def main() -> None:
    """Parse source/output settings and transcribe PDFs using the configured Gemini key."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--google-drive-dir",
        type=Path,
        default=Path(os.environ.get("GOOGLE_DRIVE_OUTPUT_DIR") or "GoogleDrive"),
    )
    parser.add_argument("--remarkable-dir", type=Path, default=Path("reMarkable"))
    parser.add_argument("--remarks-dir", type=Path)
    parser.add_argument("--output-dir", type=Path, default=Path("Markdown"))
    parser.add_argument("--skip-remarkable", action="store_true")
    parser.add_argument("--skip-google-drive", action="store_true")
    args = parser.parse_args()
    api_key = os.environ.get("GEMINI_API_KEY", "")
    model = os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
    processed = transcribe_pdf_sources(
        args.google_drive_dir,
        args.remarkable_dir,
        args.remarks_dir,
        args.output_dir,
        api_key,
        model,
        not args.skip_remarkable,
        not args.skip_google_drive,
    )
    print(f"Generated {processed} Markdown transcription(s).")


if __name__ == "__main__":
    main()