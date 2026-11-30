"""Shared filesystem, hashing, and JSON persistence helpers."""

from __future__ import annotations

from datetime import datetime, timezone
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


def format_epoch_ms(value: object) -> str | None:
    """Convert a positive millisecond Unix timestamp to an ISO-8601 UTC string."""
    if isinstance(value, bool):
        return None
    try:
        millis = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if millis <= 0:
        return None
    return datetime.fromtimestamp(millis / 1000, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def obscure_name(value: str) -> str:
    """Return a short deterministic opaque tag so logs do not leak note names."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


def write_private_log(log_path: Path, message: str) -> None:
    """Start a fresh private log file for the current run."""
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entry = f"{timestamp} {message.strip()}"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = log_path.with_name(f"{log_path.name}.tmp")
    temporary.write_text(entry + "\n", encoding="utf-8")
    os.replace(temporary, log_path)


def append_private_log(log_path: Path, message: str) -> None:
    """Append a UTC-timestamped line to the current run's private log file."""
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entry = f"{timestamp} {message.strip()}"
    try:
        existing = (
            log_path.read_text(encoding="utf-8").splitlines()
            if log_path.is_file()
            else []
        )
    except OSError:
        existing = []
    lines = [*existing, entry]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = log_path.with_name(f"{log_path.name}.tmp")
    temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(temporary, log_path)
