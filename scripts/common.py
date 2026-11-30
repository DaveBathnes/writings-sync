"""Shared filesystem, hashing, and JSON persistence helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

_UNSAFE_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAME = re.compile(
    r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?"
)


def safe_component(value: str) -> str:
    """Convert a path component into a portable, non-reserved filename part."""
    cleaned = _UNSAFE_PATH_CHARS.sub("_", value).strip().rstrip(".")
    if not cleaned or cleaned in {".", ".."}:
        cleaned = "untitled"
    if _WINDOWS_RESERVED_NAME.fullmatch(cleaned):
        cleaned = f"_{cleaned}"
    return cleaned


def safe_relative_path(relative: Path) -> Path:
    """Sanitize every component of a relative path before writing generated files."""
    return Path(*(safe_component(part) for part in relative.parts))


def sha256_file(path: Path) -> str:
    """Stream a file from disk and return its hex SHA-256 digest."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json_dict(path: Path) -> dict[str, Any]:
    """Read a JSON object from disk, returning an empty dict if missing or invalid."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def write_json_atomic(path: Path, value: Any) -> None:
    """Persist JSON atomically via a sibling temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(
        json.dumps(value, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)
