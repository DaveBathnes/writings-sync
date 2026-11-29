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