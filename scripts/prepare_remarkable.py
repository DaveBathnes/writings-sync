"""Prepare rmapi notebook archives for the standalone Remarks processor."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import stat
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

if __package__:
    from .common import sha256_file
else:
    from common import sha256_file


ARCHIVE_SUFFIXES = {".rmdoc", ".zip"}


@dataclass(frozen=True)
class RemarkableArchiveDocument:
    """Describe one deduplicated reMarkable document in the raw archive."""

    document_id: str
    archive_path: Path | None
    logical_path: Path
    last_modified: int
    visible_name: str
    seen_archives: tuple[str, ...]
    created_time: int = 0


def _safe_member_path(name: str) -> PurePosixPath | None:
    """Normalize an archive member path, rejecting absolute and traversal paths."""
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return None
    parts = normalized.split("/")
    if any(part in {"..", ""} for part in parts if part != ""):
        return None
    safe_parts = tuple(part for part in parts if part not in {"", "."})
    if not safe_parts:
        return None
    return PurePosixPath(*safe_parts)


def _validate_document_id(document_id: str, source_label: str) -> None:
    """Reject empty or path-traversing document identifiers."""
    if (
        document_id in {"", ".", ".."}
        or "/" in document_id
        or "\\" in document_id
    ):
        raise RuntimeError(f"Invalid reMarkable document ID: {source_label}")


def _parse_metadata_bytes(raw: bytes, fallback_name: str) -> tuple[int, int, str]:
    """Extract createdTime, lastModified timestamps and visibleName from .metadata JSON."""
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return 0, 0, fallback_name
    if not isinstance(payload, dict):
        return 0, 0, fallback_name
    try:
        created_time = int(payload.get("createdTime", 0))
    except (TypeError, ValueError):
        created_time = 0
    try:
        last_modified = int(payload.get("lastModified", 0))
    except (TypeError, ValueError):
        last_modified = 0
    visible_name = str(payload.get("visibleName") or fallback_name).strip() or fallback_name
    return created_time, last_modified, visible_name


def _extract_archive(archive: Path, target_dir: Path, only_document_id: str | None = None) -> int:
    """Extract safe regular files from an archive and return the file count."""
    target_root = target_dir.resolve()
    extracted = 0
    try:
        with zipfile.ZipFile(archive) as source:
            for entry in source.infolist():
                if entry.is_dir() or stat.S_ISLNK(entry.external_attr >> 16):
                    continue
                member_path = _safe_member_path(entry.filename)
                if member_path is None:
                    continue
                if only_document_id is not None:
                    first = member_path.parts[0]
                    if len(member_path.parts) == 1:
                        if not first.startswith(f"{only_document_id}."):
                            continue
                    elif first != only_document_id:
                        continue
                output_path = target_dir.joinpath(*member_path.parts)
                if not output_path.resolve().is_relative_to(target_root):
                    continue
                output_path.parent.mkdir(parents=True, exist_ok=True)
                with source.open(entry) as input_file, output_path.open("wb") as output_file:
                    shutil.copyfileobj(input_file, output_file)
                extracted += 1
    except zipfile.BadZipFile as exc:
        raise RuntimeError(f"Invalid reMarkable archive: {archive}") from exc
    return extracted


def discover_remarkable_documents(
    source_dir: Path,
    previous_documents: Mapping[str, Any] | None = None,
) -> dict[str, RemarkableArchiveDocument]:
    """Find all reMarkable documents in source_dir and deduplicate by document UUID.

    When a note is moved or renamed on reMarkable Cloud, incremental `rmapi mget -i`
    retains the older `.rmdoc` alongside the newer one in `Raw/reMarkable`. Grouping
    by internal document UUID and selecting the latest `lastModified` metadata (breaking
    ties in favor of newly added archive paths, then sorted path) keeps `Raw/reMarkable`
    non-destructive while preventing duplicate rendered outputs.
    """
    if not source_dir.is_dir():
        return {}

    previous_documents = previous_documents or {}
    candidates: dict[str, list[tuple[tuple[int, int, str], Path | None, Path, int, int, str, str]]] = {}

    for archive in sorted(source_dir.rglob("*")):
        if (
            not archive.is_file()
            or archive.is_symlink()
            or archive.suffix.casefold() not in ARCHIVE_SUFFIXES
        ):
            continue
        relative_posix = archive.relative_to(source_dir).as_posix()
        logical_path = archive.relative_to(source_dir).with_suffix("")
        try:
            with zipfile.ZipFile(archive) as zf:
                for entry in zf.infolist():
                    if entry.is_dir() or stat.S_ISLNK(entry.external_attr >> 16):
                        continue
                    member_path = _safe_member_path(entry.filename)
                    if (
                        member_path is None
                        or len(member_path.parts) != 1
                        or member_path.suffix.casefold() != ".metadata"
                    ):
                        continue
                    document_id = member_path.stem
                    _validate_document_id(document_id, entry.filename)
                    created_time, last_modified, visible_name = _parse_metadata_bytes(
                        zf.read(entry), logical_path.name
                    )
                    prev_entry = previous_documents.get(document_id)
                    prev_seen = (
                        set(prev_entry.get("seen_archives", ()))
                        if isinstance(prev_entry, Mapping)
                        else set()
                    )
                    is_newly_seen = 1 if (prev_seen and relative_posix not in prev_seen) else 0
                    rank = (last_modified, is_newly_seen, relative_posix)
                    candidates.setdefault(document_id, []).append(
                        (
                            rank,
                            archive,
                            logical_path,
                            created_time,
                            last_modified,
                            visible_name,
                            relative_posix,
                        )
                    )
        except zipfile.BadZipFile as exc:
            raise RuntimeError(f"Invalid reMarkable archive: {archive}") from exc

    # Also support already-expanded root-level .metadata files if present.
    for metadata_file in sorted(source_dir.glob("*.metadata")):
        if not metadata_file.is_file() or metadata_file.is_symlink():
            continue
        document_id = metadata_file.name.removesuffix(".metadata")
        _validate_document_id(document_id, metadata_file.name)
        if document_id in candidates:
            continue
        created_time, last_modified, visible_name = _parse_metadata_bytes(
            metadata_file.read_bytes(), document_id
        )
        relative_posix = metadata_file.relative_to(source_dir).as_posix()
        rank = (last_modified, 0, relative_posix)
        candidates[document_id] = [
            (
                rank,
                None,
                Path(visible_name),
                created_time,
                last_modified,
                visible_name,
                relative_posix,
            )
        ]

    selected: dict[str, RemarkableArchiveDocument] = {}
    for document_id, doc_candidates in sorted(candidates.items()):
        seen = tuple(sorted({item[6] for item in doc_candidates}))
        _, archive_path, logical_path, created_time, last_modified, visible_name, _ = max(
            doc_candidates, key=lambda item: item[0]
        )
        selected[document_id] = RemarkableArchiveDocument(
            document_id=document_id,
            archive_path=archive_path,
            logical_path=logical_path,
            last_modified=last_modified,
            visible_name=visible_name,
            seen_archives=seen,
            created_time=created_time,
        )
    return selected


def document_content_sha256(source_dir: Path, doc: RemarkableArchiveDocument) -> str:
    """Compute a content SHA-256 for an archived or expanded reMarkable document."""
    if doc.archive_path is not None:
        return sha256_file(doc.archive_path)
    digest = hashlib.sha256()
    files: list[Path] = [
        item
        for item in sorted(source_dir.iterdir())
        if item.is_file() and item.name.startswith(f"{doc.document_id}.")
    ]
    page_dir = source_dir / doc.document_id
    if page_dir.is_dir():
        files.extend(sorted(item for item in page_dir.rglob("*") if item.is_file()))
    for path in files:
        rel = path.relative_to(source_dir).as_posix().encode("utf-8")
        digest.update(len(rel).to_bytes(8, "big"))
        digest.update(rel)
        digest.update(sha256_file(path).encode("ascii"))
    return digest.hexdigest()


def stage_selected_documents(
    source_dir: Path,
    documents: list[RemarkableArchiveDocument],
    destination_root: Path,
) -> list[Path]:
    """Extract or copy only selected documents directly into isolated Xochitl folders."""
    destination_root.mkdir(parents=True, exist_ok=True)
    staged_dirs: list[Path] = []
    for doc in documents:
        _validate_document_id(doc.document_id, doc.document_id)
        doc_dir = destination_root / doc.document_id
        if doc_dir.exists():
            shutil.rmtree(doc_dir)
        doc_dir.mkdir(parents=True)
        if doc.archive_path is not None:
            _extract_archive(doc.archive_path, doc_dir, only_document_id=doc.document_id)
        else:
            for source_file in sorted(source_dir.iterdir()):
                if source_file.is_file() and source_file.name.startswith(
                    f"{doc.document_id}."
                ):
                    shutil.copy2(source_file, doc_dir / source_file.name)
            page_directory = source_dir / doc.document_id
            if page_directory.is_dir():
                shutil.copytree(page_directory, doc_dir / doc.document_id)
        staged_dirs.append(doc_dir)
    return staged_dirs


def prepare_remarkable(source_dir: Path, destination: Path) -> int:
    """Unpack deduplicated archives into a Xochitl-compatible root and copy expanded files."""
    if not source_dir.is_dir():
        raise FileNotFoundError(f"reMarkable source directory does not exist: {source_dir}")
    destination.mkdir(parents=True, exist_ok=True)
    count = 0

    discovered = discover_remarkable_documents(source_dir)
    archived_ids = {
        doc.document_id for doc in discovered.values() if doc.archive_path is not None
    }
    for doc in discovered.values():
        if doc.archive_path is not None:
            count += _extract_archive(
                doc.archive_path, destination, only_document_id=doc.document_id
            )

    for source_file in sorted(source_dir.rglob("*")):
        if not source_file.is_file() or source_file.suffix.casefold() in ARCHIVE_SUFFIXES:
            continue
        stem_prefix = source_file.name.split(".", 1)[0]
        if stem_prefix in archived_ids or source_file.parts[len(source_dir.parts)] in archived_ids:
            continue
        relative = source_file.relative_to(source_dir)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_file, target)
        count += 1

    return count


def remarkable_document_paths(source_dir: Path) -> dict[str, Path]:
    """Map document IDs to their active deduplicated archive paths without extension."""
    return {
        document_id: doc.logical_path
        for document_id, doc in discover_remarkable_documents(source_dir).items()
        if doc.archive_path is not None
    }


def split_remarkable_documents(source_dir: Path, destination_root: Path) -> list[Path]:
    """Copy each document into an isolated Xochitl root for Remarks processing."""
    if not source_dir.is_dir():
        raise FileNotFoundError(f"Prepared reMarkable directory does not exist: {source_dir}")

    metadata_files = sorted(source_dir.glob("*.metadata"))
    if not metadata_files:
        raise RuntimeError(f"No root-level reMarkable metadata found in {source_dir}")

    destination_root.mkdir(parents=True, exist_ok=True)
    if any(destination_root.iterdir()):
        raise FileExistsError(f"Document staging directory is not empty: {destination_root}")

    document_directories = []
    for metadata_file in metadata_files:
        document_id = metadata_file.name.removesuffix(".metadata")
        _validate_document_id(document_id, metadata_file.name)
        document_directory = destination_root / document_id
        document_directory.mkdir()

        for source_file in sorted(source_dir.iterdir()):
            if source_file.is_file() and source_file.name.startswith(
                f"{document_id}."
            ):
                shutil.copy2(source_file, document_directory / source_file.name)

        page_directory = source_dir / document_id
        if page_directory.is_dir():
            shutil.copytree(page_directory, document_directory / document_id)

        document_directories.append(document_directory)

    return document_directories


def main() -> None:
    """Parse command-line paths and prepare the reMarkable source files."""
    parser = argparse.ArgumentParser()
    parser.add_argument("source_dir", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    count = prepare_remarkable(args.source_dir, args.destination)
    print(f"Prepared {count} reMarkable source file(s) for Remarks.")


if __name__ == "__main__":
    main()
