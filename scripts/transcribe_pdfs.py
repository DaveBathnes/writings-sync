"""Create cached, page-aware Markdown notes from synced PDFs."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from itertools import zip_longest
import json
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping

if __package__:
    from .common import (
        append_private_log,
        format_epoch_ms,
        obscure_name,
        read_json_dict,
        safe_component,
        safe_relative_path,
        write_json_atomic,
    )
    from .integrations.gemini import (
        EmptyGeminiResponseError,
        GeminiTranscriber,
        TransientGeminiError,
        _gemini_pages_per_batch,
        _is_transient_gemini_error,
    )
    from .prepare_remarkable import discover_remarkable_documents
    from .publish_remarkable_pdfs import format_typed_pages
else:
    from common import (
        append_private_log,
        format_epoch_ms,
        obscure_name,
        read_json_dict,
        safe_component,
        safe_relative_path,
        write_json_atomic,
    )
    from integrations.gemini import (
        EmptyGeminiResponseError,
        GeminiTranscriber,
        TransientGeminiError,
        _gemini_pages_per_batch,
        _is_transient_gemini_error,
    )
    from prepare_remarkable import discover_remarkable_documents
    from publish_remarkable_pdfs import format_typed_pages


PENDING_SOURCES_KEY = "_pending_sources"
MARKDOWN_FORMAT_VERSION_KEY = "_markdown_format_version"
DAILY_REQUESTS_KEY = "_daily_requests"
MARKDOWN_FORMAT_VERSION = 3
GEMINI_MODEL_TIERS: tuple[str, ...] = (
    "gemini-4-carbon",
    "gemini-4-hydrogen",
    "gemini-4-neon",
)
DEFAULT_GEMINI_MODEL = GEMINI_MODEL_TIERS[0]
DEFAULT_GEMINI_MAX_RUNTIME_SECONDS = 300.0
DEFAULT_GEMINI_MAX_REQUESTS_PER_RUN = 20
DEFAULT_GEMINI_MAX_REQUESTS_PER_DAY = 50
DEFAULT_GEMINI_CHECKPOINT_NOTES = 5


def _env_nonnegative_float(name: str, default: float) -> float:
    """Return a non-negative float env var, falling back to default."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return max(0.0, value)


def _env_nonnegative_int(name: str, default: int) -> int:
    """Return a non-negative integer env var, falling back to default."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(0, value)


def _gemini_max_runtime_seconds() -> float:
    """Return the configured Gemini transcription time budget in seconds (0 disables)."""
    return _env_nonnegative_float(
        "GEMINI_MAX_RUNTIME_SECONDS", DEFAULT_GEMINI_MAX_RUNTIME_SECONDS
    )


def _gemini_max_requests_per_run() -> int:
    """Return the configured Gemini API request budget per run (0 disables)."""
    return _env_nonnegative_int(
        "GEMINI_MAX_REQUESTS_PER_RUN", DEFAULT_GEMINI_MAX_REQUESTS_PER_RUN
    )


def _gemini_max_requests_per_day() -> int:
    """Return the configured Gemini API request budget per UTC day (0 disables)."""
    return _env_nonnegative_int(
        "GEMINI_MAX_REQUESTS_PER_DAY", DEFAULT_GEMINI_MAX_REQUESTS_PER_DAY
    )


def _today_utc() -> str:
    """Return today's UTC date string (YYYY-MM-DD)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _load_daily_requests(state: Mapping[str, Any], today: str) -> int:
    """Return today's recorded Gemini request count from transcription state."""
    entry = state.get(DAILY_REQUESTS_KEY)
    if not isinstance(entry, Mapping) or entry.get("date") != today:
        return 0
    try:
        return max(0, int(entry.get("count", 0)))
    except (TypeError, ValueError):
        return 0


def _record_daily_requests(state: dict[str, Any], today: str, count: int) -> None:
    """Persist today's Gemini request count in transcription state."""
    state[DAILY_REQUESTS_KEY] = {"date": today, "count": max(0, count)}


def _gemini_checkpoint_notes() -> int:
    """Return how many completed notes trigger a mid-run checkpoint (0 disables)."""
    return _env_nonnegative_int(
        "GEMINI_CHECKPOINT_NOTES", DEFAULT_GEMINI_CHECKPOINT_NOTES
    )


def model_fallback_chain(primary_model: str) -> list[str]:
    """Return the ordered list of models to try, starting with primary_model."""
    if primary_model in GEMINI_MODEL_TIERS:
        return list(GEMINI_MODEL_TIERS[GEMINI_MODEL_TIERS.index(primary_model) :])
    return [primary_model, *GEMINI_MODEL_TIERS]
_safe_component = safe_component
_safe_relative_path = safe_relative_path
_write_json = write_json_atomic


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


_HEADING = re.compile(r"^(#{1,6})(\s+\S.*)$")
_BLANK_PAGE_MARKER = "[No readable text on this page.]"


def normalize_headings(text: str, top_level: int = 2) -> str:
    """Shift headings so the shallowest one is `top_level`, leaving the title as the only H1."""
    lines = text.splitlines()
    in_fence = False
    levels = []
    for line in lines:
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        elif not in_fence and (match := _HEADING.match(line)):
            levels.append(len(match.group(1)))
    if not levels or min(levels) >= top_level:
        return text
    shift = top_level - min(levels)
    in_fence = False
    result = []
    for line in lines:
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        elif not in_fence and (match := _HEADING.match(line)):
            line = "#" * min(len(match.group(1)) + shift, 6) + match.group(2)
        result.append(line)
    return "\n".join(result)


def _strip_duplicate_title(text: str, title: str) -> str:
    """Remove a leading Markdown heading if it simply repeats the document title."""
    lines = text.splitlines()
    if not lines:
        return text
    match = _HEADING.match(lines[0].strip())
    if match and match.group(2).strip().casefold() == title.strip().casefold():
        return "\n".join(lines[1:]).lstrip("\n")
    return text


def _clean_markdown_body(text: str) -> str:
    """Unwrap stray outer markdown fences, normalize bullets, and collapse blank lines."""
    stripped = text.strip()
    fence_match = re.fullmatch(r"```(?:markdown|md)?\s*\n(.*?)\n```", stripped, re.DOTALL)
    if fence_match:
        stripped = fence_match.group(1).strip()

    in_fence = False
    cleaned_lines = []
    for line in stripped.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        elif not in_fence:
            line = re.sub(r"^(\s*)[*+]\s+", r"\1- ", line)
        cleaned_lines.append(line.rstrip())

    normalized = "\n".join(cleaned_lines)
    return re.sub(r"\n{3,}", "\n\n", normalized).strip()


def _extract_sole_leading_h1(text: str) -> tuple[str | None, str]:
    """If text starts with a single H1 heading (and no other H1s), return (title, rest)."""
    lines = text.splitlines()
    if not lines:
        return None, text
    first_match = _HEADING.match(lines[0].strip())
    if not first_match or len(first_match.group(1)) != 1:
        return None, text

    in_fence = False
    h1_count = 0
    for line in lines:
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        elif not in_fence and (match := _HEADING.match(line)) and len(match.group(1)) == 1:
            h1_count += 1
            if h1_count > 1:
                return None, text

    return first_match.group(2).strip(), "\n".join(lines[1:]).lstrip("\n")


def format_page_transcriptions(
    pages: list[tuple[int, str]], normalize: bool = True
) -> str:
    """Join non-empty page transcriptions into one continuous Markdown document."""
    sections = []
    for _page_number, text in pages:
        content = _clean_markdown_body(text)
        if not content or content == _BLANK_PAGE_MARKER:
            continue
        sections.append(normalize_headings(content) if normalize else content)
    return _clean_markdown_body("\n\n".join(sections))


def _render_pdf_pages(
    pdf_path: Path,
    image_dir: Path,
    dpi: int = 144,
    reuse_existing: bool = False,
) -> list[Path]:
    """Render each PDF page directly to JPEG, reusing intact images when unchanged."""
    try:
        import pymupdf as fitz
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError("Install the packages listed in requirements.txt") from exc

    scale = dpi / 72
    matrix = fitz.Matrix(scale, scale)
    with fitz.open(pdf_path) as document:
        page_count = len(document)
        if page_count == 0:
            raise RuntimeError(f"PDF contains no pages: {pdf_path}")

        expected = [
            image_dir / f"page-{index:03d}.jpg"
            for index in range(1, page_count + 1)
        ]
        if image_dir.is_dir():
            expected_names = {path.name for path in expected}
            for stale_image in image_dir.glob("page-*.jpg"):
                if stale_image.name not in expected_names and not stale_image.is_symlink():
                    stale_image.unlink()

        if reuse_existing and all(
            path.is_file() and path.stat().st_size > 0 for path in expected
        ):
            return expected

        image_dir.mkdir(parents=True, exist_ok=True)
        for page, image_path in zip(document, expected):
            if reuse_existing and image_path.is_file() and image_path.stat().st_size > 0:
                continue
            pixmap = page.get_pixmap(matrix=matrix, alpha=False)
            image = Image.frombytes(
                "RGB", (pixmap.width, pixmap.height), pixmap.samples
            )
            image.save(image_path, "JPEG", quality=88, optimize=True)
        return expected


def _find_pdf_files(source_dir: Path) -> list[Path]:
    """Find PDF files regardless of extension casing on the runner platform."""
    return sorted(
        path
        for path in source_dir.rglob("*")
        if path.is_file() and path.suffix.casefold() == ".pdf"
    )


def _load_native_markdown(
    remarks_dir: Path | None,
    output_dir: Path,
    relative_parent: Path,
    pdf_path: Path,
) -> tuple[dict[str, Any], str]:
    """Load folder-scoped Remarks Markdown from live output or persisted sidecars."""
    pdf_stem = pdf_path.stem.casefold()
    valid_stems = {pdf_stem, f"{pdf_stem} _obsidian"}

    candidate_dirs = [output_dir / ".remarkable-typed-text" / relative_parent]
    if remarks_dir is not None and remarks_dir.is_dir():
        candidate_dirs.insert(0, remarks_dir / relative_parent)
        if relative_parent != Path("."):
            candidate_dirs.append(remarks_dir)

    for folder in candidate_dirs:
        if not folder.is_dir():
            continue
        matches = sorted(
            path
            for path in folder.iterdir()
            if path.is_file()
            and path.suffix.casefold() == ".md"
            and path.stem.casefold() in valid_stems
        )
        if matches:
            return _split_frontmatter(matches[0].read_text(encoding="utf-8"))
    return {}, ""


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
            payload = read_json_dict(marker)
            if str(payload.get("title", "")).casefold() != title.casefold():
                continue
            try:
                return format_typed_pages(payload.get("pages"))
            except (TypeError, ValueError):
                continue
    return ""


def _active_typed_only_note_paths(
    output_dir: Path, remarks_dir: Path | None
) -> set[str]:
    """Return lowercase output-relative paths of active typed-only reMarkable notes."""
    protected: set[str] = set()
    render_state = read_json_dict(output_dir / ".remarkable-render-state.json")
    docs = render_state.get("documents", {})
    if isinstance(docs, Mapping):
        for entry in docs.values():
            if isinstance(entry, Mapping) and entry.get("typed_only"):
                rel = entry.get("typed_note_path")
                if isinstance(rel, str) and rel:
                    protected.add(f"remarkable/{rel}".casefold())

    marker_roots = [output_dir / ".remarkable-typed-text"]
    if remarks_dir is not None and remarks_dir.is_dir():
        marker_roots.append(remarks_dir)
    for root in marker_roots:
        if not root.is_dir():
            continue
        for marker in root.rglob("*.typed-only.json"):
            if not marker.is_file() or marker.is_symlink():
                continue
            payload = read_json_dict(marker)
            title = safe_component(
                str(payload.get("title") or marker.name.removesuffix(".typed-only.json"))
            )
            rel_parent = marker.relative_to(root).parent
            note_rel = (Path("reMarkable") / rel_parent / f"{title}.md").as_posix()
            protected.add(note_rel.casefold())
    return protected


def _load_google_drive_manifest(google_drive_dir: Path) -> dict[str, Any]:
    """Load the Google Drive sync manifest once for all PDFs in a run."""
    index = read_json_dict(google_drive_dir / ".google-drive-sync.json")
    files = index.get("files", {})
    return files if isinstance(files, dict) else {}


def _load_google_drive_metadata(
    google_drive_dir: Path,
    pdf_path: Path,
    manifest_files: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read the sync manifest entry associated with a Google Drive source PDF."""
    files = (
        manifest_files
        if manifest_files is not None
        else _load_google_drive_manifest(google_drive_dir)
    )
    relative = pdf_path.relative_to(google_drive_dir).as_posix()
    metadata = files.get(relative, {})
    if not isinstance(metadata, dict):
        return {}
    return {key: value for key, value in metadata.items() if key != "md5_checksum"}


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
        safe_relative = safe_relative_path(Path(*relative.parts))
        note_path = note_root / safe_relative.with_suffix(".md")
        note_key = note_path.relative_to(output_dir).as_posix().casefold()
        if note_root.is_dir():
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
        if asset_root.is_dir():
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
            if not root.is_dir():
                continue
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
    metadata = {
        key: value
        for key, value in native_metadata.items()
        if not str(key).casefold().startswith("scrybble_")
    }
    metadata.update(
        {
            "title": title,
            "source": source,
            "source_pdf": pdf_reference,
            "pages": len(page_images),
        }
    )
    if source_metadata.get("created_time"):
        metadata["created"] = source_metadata["created_time"]
    if source_metadata.get("modified_time"):
        metadata["source_modified"] = source_metadata["modified_time"]
    if source_metadata.get("source_path"):
        metadata["source_path"] = source_metadata["source_path"]
    if source_metadata.get("drive_file_id"):
        metadata["drive_file_id"] = source_metadata["drive_file_id"]

    if page_images:
        try:
            metadata["page_images"] = Path(
                os.path.relpath(page_images[0].parent, note_path.parent)
            ).as_posix()
        except ValueError:
            pass
    metadata["generated_by"] = "writings-sync (edits may be overwritten)"

    native_lines = native_body.strip().splitlines()
    if native_lines and re.match(r"^#\s", native_lines[0]):
        native_lines = native_lines[1:]
    raw_typed = "\n".join(native_lines).strip()
    raw_transcript = format_page_transcriptions(page_transcriptions, normalize=False)

    effective_title = title
    if raw_typed:
        explicit_title, remainder = _extract_sole_leading_h1(raw_typed)
        if explicit_title:
            effective_title = explicit_title
            raw_typed = remainder
    elif raw_transcript:
        explicit_title, remainder = _extract_sole_leading_h1(raw_transcript)
        if explicit_title:
            effective_title = explicit_title
            raw_transcript = remainder

    metadata["title"] = effective_title
    frontmatter = yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False).rstrip()

    typed = normalize_headings(
        _strip_duplicate_title(_clean_markdown_body(raw_typed), effective_title)
    )
    transcript = normalize_headings(
        _strip_duplicate_title(_clean_markdown_body(raw_transcript), effective_title)
    )
    parts = [f"# {effective_title}"]
    if typed and transcript:
        parts.append(f"{typed}\n\n---\n\n{transcript}")
    elif typed:
        parts.append(typed)
    elif transcript:
        parts.append(transcript)
    body = "\n\n".join(parts)
    return f"---\n{frontmatter}\n---\n\n{body}\n"


@dataclass(frozen=True)
class _PendingPdf:
    """Hold precomputed metadata and hashes for a PDF needing Markdown generation."""

    source: str
    source_relative: Path
    pdf_path: Path
    note_path: Path
    image_dir: Path
    title: str
    pdf_hash: str
    input_hash: str
    page_input_hash: str
    note_hash: str
    native_metadata: dict[str, Any]
    native_body: str
    has_native_typed_text: bool
    source_metadata: dict[str, Any]
    previous: dict[str, Any]


def _load_remarkable_timestamps(remarkable_dir: Path) -> dict[str, dict[str, str]]:
    """Map rendered reMarkable relative PDF stems to ISO-8601 created/modified timestamps."""
    raw_dir = remarkable_dir.parent / "Raw" / "reMarkable"
    if not raw_dir.is_dir():
        return {}
    timestamps: dict[str, dict[str, str]] = {}
    for doc in discover_remarkable_documents(raw_dir).values():
        entry: dict[str, str] = {}
        created = format_epoch_ms(doc.created_time)
        modified = format_epoch_ms(doc.last_modified)
        if created:
            entry["created_time"] = created
        if modified:
            entry["modified_time"] = modified
        if entry:
            key = safe_relative_path(doc.logical_path).as_posix().casefold()
            timestamps[key] = entry
    return timestamps


def _interleave_pending_pdfs(
    queues: list[list[_PendingPdf]],
) -> list[_PendingPdf]:
    """Alternate pending PDFs across sources so no single source starves another."""
    interleaved: list[_PendingPdf] = []
    for row in zip_longest(*queues):
        for item in row:
            if item is not None:
                interleaved.append(item)
    return interleaved


def _partial_cache_entry(
    item: _PendingPdf, model: str, cached_pages: dict[str, str], complete: bool = False
) -> dict[str, Any]:
    """Build a serializable transcription-state entry for a PDF."""
    entry: dict[str, Any] = {
        "input_hash": item.input_hash,
        "page_input_hash": item.page_input_hash,
        "note_hash": item.note_hash,
        "model": model,
        "pages": dict(cached_pages),
    }
    if not complete:
        entry["complete"] = False
    return entry


def _collect_pending_pdfs_for_source(
    source: str,
    source_dir: Path,
    google_drive_dir: Path,
    remarkable_dir: Path,
    remarks_dir: Path | None,
    output_dir: Path,
    model: str,
    state: dict[str, Any],
    state_path: Path,
) -> list[_PendingPdf]:
    """Scan one source directory, prune stale outputs, and return pending PDFs."""
    active_keys: set[str] = set()
    active_note_paths: set[str] = (
        _active_typed_only_note_paths(output_dir, remarks_dir)
        if source == "reMarkable"
        else set()
    )
    active_asset_paths: set[str] = set()
    drive_manifest = (
        _load_google_drive_manifest(google_drive_dir)
        if source == "Google Drive"
        else None
    )
    remarkable_timestamps = (
        _load_remarkable_timestamps(remarkable_dir)
        if source == "reMarkable"
        else {}
    )
    queue: list[_PendingPdf] = []

    for pdf_path in _find_pdf_files(source_dir):
        if pdf_path.name.casefold().endswith("_remarks.pdf"):
            continue
        source_relative = pdf_path.relative_to(source_dir)
        output_relative = safe_relative_path(source_relative).with_suffix(".md")
        note_path = output_dir / source / output_relative
        native_metadata, native_body = (
            _load_native_markdown(
                remarks_dir, output_dir, source_relative.parent, pdf_path
            )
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
            _load_google_drive_metadata(google_drive_dir, pdf_path, drive_manifest)
            if source == "Google Drive"
            else remarkable_timestamps.get(
                safe_relative_path(source_relative).with_suffix("").as_posix().casefold(),
                {},
            )
        )

        pdf_digest = hashlib.sha256()
        with pdf_path.open("rb") as pdf_file:
            for chunk in iter(lambda: pdf_file.read(1024 * 1024), b""):
                pdf_digest.update(chunk)
        pdf_hash = pdf_digest.hexdigest()
        cache_input = pdf_digest.copy()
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
        has_native_typed_text = False
        if source == "reMarkable":
            typed_text = _load_typed_text(
                remarks_dir, output_dir, source_relative.parent, title
            )
            if typed_text:
                native_body = f"# {title}\n\n{typed_text}"
                has_native_typed_text = True
        note_cache_input = hashlib.sha256()
        note_cache_input.update(input_hash.encode("utf-8"))
        note_cache_input.update(native_body.encode("utf-8"))
        note_cache_input.update(str(MARKDOWN_FORMAT_VERSION).encode("ascii"))
        note_hash = note_cache_input.hexdigest()
        previous = state.get(cache_key, {})
        if not isinstance(previous, dict):
            previous = {}
        image_relative = safe_relative_path(source_relative).with_suffix("")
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

        queue.append(
            _PendingPdf(
                source=source,
                source_relative=source_relative,
                pdf_path=pdf_path,
                note_path=note_path,
                image_dir=image_dir,
                title=title,
                pdf_hash=pdf_hash,
                input_hash=input_hash,
                page_input_hash=page_input_hash,
                note_hash=note_hash,
                native_metadata=native_metadata,
                native_body=native_body,
                has_native_typed_text=has_native_typed_text,
                source_metadata=source_metadata,
                previous=previous,
            )
        )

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
        write_json_atomic(state_path, state)

    return queue


def _error_status_code(error: Exception) -> int | None:
    """Return an HTTP status code from an exception or its response if present."""
    for candidate in (error, getattr(error, "response", None)):
        if candidate is None:
            continue
        for attribute in ("status_code", "code"):
            value = getattr(candidate, attribute, None)
            try:
                return int(value)
            except (TypeError, ValueError):
                continue
    return None


def _is_credit_exhausted_error(error: Exception) -> bool:
    """Return True when Gemini rejected the request due to depleted billing credits."""
    if _error_status_code(error) == 402:
        return True
    message = str(error).lower()
    return "prepayment credits are depleted" in message or (
        "resource_exhausted" in message and "credit" in message
    )


def _save_deferred_progress(
    state: dict[str, Any],
    state_path: Path,
    active_sources: list[str],
    deferred_sources: set[str],
    source: str | None = None,
) -> None:
    """Persist pending-source markers so deferred work resumes on the next run."""
    pending = _pending_sources(state)
    if source:
        pending.add(source)
        deferred_sources.add(source)
    pending.update(active_sources)
    _store_pending_sources(state, pending)
    write_json_atomic(state_path, state)


def _budget_reason(
    deadline: float | None,
    max_requests: int,
    request_count: list[int],
    max_daily_requests: int = 0,
    daily_used: list[int] | None = None,
    today: str = "",
) -> str | None:
    """Return the exceeded budget label, or None if within all budgets."""
    if (
        max_daily_requests > 0
        and daily_used is not None
        and daily_used[0] >= max_daily_requests
    ):
        return f"daily request budget ({max_daily_requests} request(s) on {today})"
    if max_requests > 0 and request_count[0] >= max_requests:
        return f"request budget ({max_requests} request(s))"
    if deadline is not None and time.monotonic() >= deadline:
        return "time budget"
    return None


def _transcribe_pending_pdf(
    item: _PendingPdf,
    page_images: list[Path],
    cached_pages: dict[str, str],
    transcribers: dict[str, GeminiTranscriber],
    unavailable_models: set[str],
    candidate_models: list[str],
    api_key: str,
    target_model: str,
    state: dict[str, Any],
    state_path: Path,
    active_sources: list[str],
    deferred_sources: set[str],
    deadline: float | None = None,
    max_requests: int = 0,
    request_count: list[int] | None = None,
    max_daily_requests: int = 0,
    daily_used: list[int] | None = None,
    today: str = "",
) -> tuple[str, str]:
    """Transcribe uncached pages across fallback model tiers.

    Returns ``(used_model, status)`` where ``status`` is ``"ok"``,
    ``"deferred"``, or ``"abort"``.
    """
    cache_key = f"{item.source}/{item.source_relative.as_posix()}"
    same_pdf_pages = (
        item.previous.get("page_input_hash") == item.page_input_hash
        or (
            "page_input_hash" not in item.previous
            and item.previous.get("input_hash") == item.input_hash
        )
    )

    available = [m for m in candidate_models if m not in unavailable_models]
    if not available:
        available = [candidate_models[0]]

    for model_index, active_model in enumerate(available):
        model_pages: dict[str, str] = (
            dict(cached_pages) if active_model == target_model else {}
        )
        if not model_pages and item.previous.get("model") == active_model and same_pdf_pages:
            prev_pages = item.previous.get("pages", {})
            if isinstance(prev_pages, dict):
                model_pages = {
                    str(page): text
                    for page, text in prev_pages.items()
                    if isinstance(text, str)
                }

        uncached_pages = [
            (page_number, image_path)
            for page_number, image_path in enumerate(page_images, start=1)
            if str(page_number) not in model_pages
        ]
        if not uncached_pages:
            cached_pages.clear()
            cached_pages.update(model_pages)
            return active_model, "ok"

        transcriber = transcribers.get(active_model)
        if transcriber is None:
            transcriber = GeminiTranscriber(api_key, active_model)
            transcribers[active_model] = transcriber

        batch_size = (
            _gemini_pages_per_batch()
            if isinstance(GeminiTranscriber, type)
            and isinstance(transcriber, GeminiTranscriber)
            else 1
        )

        model_failed = False
        counter = request_count if request_count is not None else [0]
        daily_counter = daily_used if daily_used is not None else [0]
        for start in range(0, len(uncached_pages), batch_size):
            reason = _budget_reason(
                deadline,
                max_requests,
                counter,
                max_daily_requests=max_daily_requests,
                daily_used=daily_counter,
                today=today,
            )
            if reason:
                if model_pages and (active_model == target_model or not item.previous):
                    state[cache_key] = _partial_cache_entry(
                        item, active_model, model_pages, complete=False
                    )
                _save_deferred_progress(
                    state, state_path, active_sources, deferred_sources, item.source
                )
                tag = obscure_name(cache_key)
                print(
                    f"Reached Gemini {reason} during {item.source} [{tag}]; "
                    "saved completed pages and deferring remaining documents to the next run."
                )
                return active_model, "abort"
            chunk = uncached_pages[start : start + batch_size]
            before_calls = (
                getattr(transcriber, "request_count", 0)
                if isinstance(GeminiTranscriber, type)
                and isinstance(transcriber, GeminiTranscriber)
                else 0
            )
            try:
                prev_text = model_pages.get(str(chunk[0][0] - 1), "")
                prev_lines = [line for line in prev_text.splitlines() if line.strip()]
                previous_context = "\n".join(prev_lines[-3:])
                if len(chunk) > 1:
                    batch_results = transcriber.transcribe_pages(
                        chunk,
                        item.title,
                        item.source,
                        item.has_native_typed_text,
                        previous_context,
                    )
                else:
                    page_number, image_path = chunk[0]
                    kwargs: dict[str, Any] = {}
                    if item.has_native_typed_text:
                        kwargs["has_native_typed_text"] = True
                    if (
                        previous_context
                        and isinstance(GeminiTranscriber, type)
                        and isinstance(transcriber, GeminiTranscriber)
                    ):
                        kwargs["previous_context"] = previous_context
                    batch_results = {
                        page_number: transcriber.transcribe_page(
                            image_path, page_number, item.title, item.source, **kwargs
                        )
                    }
            except Exception as error:
                used_calls = (
                    max(1, getattr(transcriber, "request_count", 0) - before_calls)
                    if isinstance(GeminiTranscriber, type)
                    and isinstance(transcriber, GeminiTranscriber)
                    else 1
                )
                counter[0] += used_calls
                daily_counter[0] += used_calls
                if today:
                    _record_daily_requests(state, today, daily_counter[0])
                is_model_unavailable = _is_transient_gemini_error(error) or (
                    _error_status_code(error) == 404
                )
                if active_model == target_model or not model_pages:
                    state[cache_key] = _partial_cache_entry(
                        item, active_model, model_pages, complete=False
                    )
                page_label = (
                    f"pages {chunk[0][0]}-{chunk[-1][0]}"
                    if len(chunk) > 1
                    else f"page {chunk[0][0]}"
                )
                tag = obscure_name(cache_key)
                if _is_credit_exhausted_error(error):
                    _save_deferred_progress(
                        state, state_path, active_sources, deferred_sources, item.source
                    )
                    append_private_log(
                        state_path.parent / ".sync.log",
                        f"[{tag}] Gemini credits depleted for {cache_key} {page_label}: {error}",
                    )
                    print(
                        f"Gemini credits depleted for {item.source} [{tag}] {page_label}; "
                        "saved completed pages and deferring remaining documents until credits are topped up."
                    )
                    return active_model, "abort"
                if not is_model_unavailable:
                    write_json_atomic(state_path, state)
                    raise

                has_next_model = model_index + 1 < len(available)
                if isinstance(error, EmptyGeminiResponseError):
                    if has_next_model:
                        next_model = available[model_index + 1]
                        append_private_log(
                            state_path.parent / ".sync.log",
                            f"[{tag}] {active_model} returned empty for {cache_key} {page_label}; trying {next_model}",
                        )
                        print(
                            f"Gemini model {active_model} returned empty for "
                            f"{item.source} [{tag}] {page_label}; trying {next_model}."
                        )
                        model_failed = True
                        break
                    if len(chunk) == 1:
                        append_private_log(
                            state_path.parent / ".sync.log",
                            f"[{tag}] Empty transcription on all models for {cache_key} {page_label}; treating page as blank",
                        )
                        print(
                            f"Empty transcription on all models for {item.source} [{tag}] "
                            f"{page_label}; treating page as blank."
                        )
                        model_pages[str(chunk[0][0])] = ""
                        if active_model == target_model:
                            state[cache_key] = _partial_cache_entry(
                                item, active_model, model_pages, complete=False
                            )
                            write_json_atomic(state_path, state)
                        continue

                unavailable_models.add(active_model)
                if has_next_model:
                    next_model = available[model_index + 1]
                    append_private_log(
                        state_path.parent / ".sync.log",
                        f"[{tag}] {active_model} unavailable for {cache_key} {page_label}: {error}; falling back to {next_model}",
                    )
                    print(
                        f"Gemini model {active_model} unavailable for "
                        f"{item.source} [{tag}] {page_label}: {error}; "
                        f"trying fallback model {next_model}."
                    )
                    model_failed = True
                    break

                pending = _pending_sources(state)
                pending.add(item.source)
                deferred_sources.add(item.source)
                if getattr(error, "defer_remaining", False):
                    pending.update(active_sources)
                _store_pending_sources(state, pending)
                write_json_atomic(state_path, state)
                append_private_log(
                    state_path.parent / ".sync.log",
                    f"[{tag}] Gemini unavailable for {cache_key} {page_label}: {error}",
                )
                print(
                    f"Gemini is temporarily unavailable for "
                    f"{item.source} [{tag}] {page_label}: {error} "
                    "(saved completed pages and will resume on a later run)."
                )
                return active_model, (
                    "abort" if getattr(error, "defer_remaining", False) else "deferred"
                )

            used_calls = (
                max(1, getattr(transcriber, "request_count", 0) - before_calls)
                if isinstance(GeminiTranscriber, type)
                and isinstance(transcriber, GeminiTranscriber)
                else 1
            )
            counter[0] += used_calls
            daily_counter[0] += used_calls
            if today:
                _record_daily_requests(state, today, daily_counter[0])
            for page_number, _image_path in chunk:
                model_pages[str(page_number)] = batch_results[page_number]
            if active_model == target_model:
                state[cache_key] = _partial_cache_entry(
                    item, active_model, model_pages, complete=False
                )
                write_json_atomic(state_path, state)

        if not model_failed:
            cached_pages.clear()
            cached_pages.update(model_pages)
            return active_model, "ok"

    return target_model, "deferred"


def _write_completed_note(
    item: _PendingPdf,
    page_images: list[Path],
    cached_pages: dict[str, str],
    used_model: str,
    target_model: str,
    state: dict[str, Any],
    state_path: Path,
) -> None:
    """Assemble and atomically write a completed Markdown note and update state."""
    page_transcriptions = [
        (page_number, cached_pages[str(page_number)])
        for page_number in range(1, len(page_images) + 1)
    ]
    item.note_path.parent.mkdir(parents=True, exist_ok=True)
    markdown = _build_markdown(
        item.title,
        item.source,
        item.pdf_path,
        item.note_path,
        page_images,
        page_transcriptions,
        item.native_metadata,
        item.native_body,
        item.source_metadata,
        item.pdf_hash,
    )
    temporary_note = item.note_path.with_name(f"{item.note_path.name}.tmp")
    temporary_note.write_text(markdown, encoding="utf-8")
    os.replace(temporary_note, item.note_path)
    cache_key = f"{item.source}/{item.source_relative.as_posix()}"
    state[cache_key] = _partial_cache_entry(item, used_model, cached_pages, complete=True)
    write_json_atomic(state_path, state)
    tag = obscure_name(cache_key)
    if used_model != target_model:
        append_private_log(
            state_path.parent / ".sync.log",
            f"[{tag}] Transcribed {cache_key} ({len(page_images)} page(s)) with fallback {used_model}; queued upgrade to {target_model}",
        )
        print(
            f"Transcribed {item.source} [{tag}] ({len(page_images)} page(s)) "
            f"with fallback {used_model}; will upgrade to {target_model} later."
        )
    else:
        append_private_log(
            state_path.parent / ".sync.log",
            f"[{tag}] Transcribed {cache_key} ({len(page_images)} page(s))",
        )
        print(
            f"Transcribed {item.source} [{tag}] "
            f"({len(page_images)} page(s))."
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
    fallback_models: tuple[str, ...] | list[str] | None = None,
    checkpoint_callback: Callable[[], None] | None = None,
) -> int:
    """Transcribe changed PDFs from both sources and return the number of notes updated."""
    transcribers: dict[str, GeminiTranscriber] = {}
    unavailable_models: set[str] = set()
    if fallback_models is not None:
        candidate_models = [model, *[m for m in fallback_models if m != model]]
    elif isinstance(GeminiTranscriber, type):
        candidate_models = model_fallback_chain(model)
    else:
        candidate_models = [model]

    state_path = output_dir / ".transcription-state.json"
    state = read_json_dict(state_path)
    processed = 0

    sources = [("Google Drive", google_drive_dir)] if include_google_drive else []
    if include_remarkable:
        sources.insert(0, ("reMarkable", remarkable_dir))

    per_source_queues: list[list[_PendingPdf]] = []
    deferred_sources: set[str] = set()
    active_sources: list[str] = []
    max_runtime = _gemini_max_runtime_seconds()
    deadline = time.monotonic() + max_runtime if max_runtime > 0 else None
    max_requests = _gemini_max_requests_per_run()
    request_count = [0]
    today = _today_utc()
    max_daily_requests = _gemini_max_requests_per_day()
    daily_used = [_load_daily_requests(state, today)]
    checkpoint_every = _gemini_checkpoint_notes()

    for source, source_dir in sources:
        if not source_dir.is_dir():
            continue
        active_sources.append(source)
        per_source_queues.append(
            _collect_pending_pdfs_for_source(
                source,
                source_dir,
                google_drive_dir,
                remarkable_dir,
                remarks_dir,
                output_dir,
                model,
                state,
                state_path,
            )
        )

    for item in _interleave_pending_pdfs(per_source_queues):
        reason = _budget_reason(
            deadline,
            max_requests,
            request_count,
            max_daily_requests=max_daily_requests,
            daily_used=daily_used,
            today=today,
        )
        if reason:
            _save_deferred_progress(
                state, state_path, active_sources, deferred_sources, item.source
            )
            print(
                f"Reached Gemini {reason}; saved {processed} "
                "completed note(s) and deferring remaining documents to the next run."
            )
            return processed
        same_pdf_pages = (
            item.previous.get("page_input_hash") == item.page_input_hash
            or (
                "page_input_hash" not in item.previous
                and item.previous.get("input_hash") == item.input_hash
            )
        )
        page_images = _render_pdf_pages(
            item.pdf_path, item.image_dir, reuse_existing=same_pdf_pages
        )
        cached_pages: dict[str, str] = {}
        previous_pages = item.previous.get("pages", {})
        if (
            item.previous.get("model") == model
            and same_pdf_pages
            and isinstance(previous_pages, dict)
        ):
            cached_pages = {
                str(page): text
                for page, text in previous_pages.items()
                if isinstance(text, str)
            }
            if not cached_pages:
                cached_pages = _load_prior_page_transcriptions(item.note_path)

        used_model, status = _transcribe_pending_pdf(
            item,
            page_images,
            cached_pages,
            transcribers,
            unavailable_models,
            candidate_models,
            api_key,
            model,
            state,
            state_path,
            active_sources,
            deferred_sources,
            deadline=deadline,
            max_requests=max_requests,
            request_count=request_count,
            max_daily_requests=max_daily_requests,
            daily_used=daily_used,
            today=today,
        )
        if status == "abort":
            return processed
        if status == "deferred":
            continue

        _write_completed_note(
            item, page_images, cached_pages, used_model, model, state, state_path
        )
        if used_model != model:
            deferred_sources.add(item.source)
        processed += 1
        if (
            checkpoint_callback is not None
            and checkpoint_every > 0
            and processed % checkpoint_every == 0
        ):
            checkpoint_callback()

    pending = _pending_sources(state)
    pending_changed = False
    for source in active_sources:
        if source in deferred_sources:
            if source not in pending:
                pending.add(source)
                pending_changed = True
        elif source in pending:
            pending.discard(source)
            pending_changed = True
    if pending_changed or (
        not deferred_sources
        and state.get(MARKDOWN_FORMAT_VERSION_KEY) != MARKDOWN_FORMAT_VERSION
    ):
        if not deferred_sources:
            state[MARKDOWN_FORMAT_VERSION_KEY] = MARKDOWN_FORMAT_VERSION
        _store_pending_sources(state, pending)
        write_json_atomic(state_path, state)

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
