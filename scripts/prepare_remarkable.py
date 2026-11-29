"""Prepare rmapi notebook archives for the standalone Remarks processor."""

from __future__ import annotations

import argparse
import re
import shutil
import stat
import zipfile
from pathlib import Path, PurePosixPath


ARCHIVE_SUFFIXES = {".rmdoc", ".zip"}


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


def _extract_archive(archive: Path, target_dir: Path) -> int:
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


def prepare_remarkable(source_dir: Path, destination: Path) -> int:
    """Unpack archives into a Xochitl-compatible root and copy expanded files."""
    if not source_dir.is_dir():
        raise FileNotFoundError(f"reMarkable source directory does not exist: {source_dir}")
    destination.mkdir(parents=True, exist_ok=True)
    count = 0

    for archive in sorted(source_dir.rglob("*")):
        if not archive.is_file() or archive.suffix.casefold() not in ARCHIVE_SUFFIXES:
            continue
        count += _extract_archive(archive, destination)

    for source_file in sorted(source_dir.rglob("*")):
        if not source_file.is_file() or source_file.suffix.casefold() in ARCHIVE_SUFFIXES:
            continue
        relative = source_file.relative_to(source_dir)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_file, target)
        count += 1

    return count


def remarkable_document_paths(source_dir: Path) -> dict[str, Path]:
    """Map document IDs to their original archive paths without the extension."""
    if not source_dir.is_dir():
        return {}

    document_paths: dict[str, Path] = {}
    for archive in sorted(source_dir.rglob("*")):
        if (
            not archive.is_file()
            or archive.is_symlink()
            or archive.suffix.casefold() not in ARCHIVE_SUFFIXES
        ):
            continue
        try:
            with zipfile.ZipFile(archive) as source:
                document_ids = {
                    member_path.stem
                    for entry in source.infolist()
                    if not entry.is_dir()
                    and (member_path := _safe_member_path(entry.filename)) is not None
                    and len(member_path.parts) == 1
                    and member_path.suffix.casefold() == ".metadata"
                }
        except zipfile.BadZipFile as exc:
            raise RuntimeError(f"Invalid reMarkable archive: {archive}") from exc

        archive_path = archive.relative_to(source_dir).with_suffix("")
        for document_id in document_ids:
            # Match prepare_remarkable's sorted extraction order if an archived
            # document exists in more than one folder after a move.
            document_paths[document_id] = archive_path

    return document_paths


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
        if (
            document_id in {"", ".", ".."}
            or "/" in document_id
            or "\\" in document_id
        ):
            raise RuntimeError(f"Invalid reMarkable document ID: {metadata_file.name}")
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