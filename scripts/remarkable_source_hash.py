"""Detect changes to the reMarkable raw archive before expensive processing."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path


def source_fingerprint(source_dir: Path) -> str:
    """Return a stable content fingerprint for all regular files in a source tree."""
    digest = hashlib.sha256()
    for path in sorted(item for item in source_dir.rglob("*") if item.is_file()):
        relative = path.relative_to(source_dir).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        with path.open("rb") as source_file:
            for chunk in iter(lambda: source_file.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def source_has_changed(source_dir: Path, state_path: Path) -> bool:
    """Compare the current source fingerprint with the last successfully saved one."""
    fingerprint = source_fingerprint(source_dir)
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        state = {}
    return not isinstance(state, dict) or state.get("sha256") != fingerprint


def save_source_fingerprint(source_dir: Path, state_path: Path) -> None:
    """Atomically record the current source fingerprint after processing succeeds."""
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = state_path.with_name(state_path.name + ".tmp")
    temporary.write_text(
        json.dumps({"sha256": source_fingerprint(source_dir)}, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, state_path)


def main() -> None:
    """Print whether source files changed, or save their fingerprint on request."""
    parser = argparse.ArgumentParser()
    parser.add_argument("source_dir", type=Path)
    parser.add_argument("state_path", type=Path)
    parser.add_argument("--update", action="store_true")
    args = parser.parse_args()
    if args.update:
        save_source_fingerprint(args.source_dir, args.state_path)
    else:
        print("true" if source_has_changed(args.source_dir, args.state_path) else "false")


if __name__ == "__main__":
    main()