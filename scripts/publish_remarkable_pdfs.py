"""Use Remarks PDFs only when the preferred reMarkable PDF is unavailable."""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path


def publish_fallback_pdfs(remarks_dir: Path, pdf_dir: Path) -> int:
    """Copy Remarks-rendered PDFs only where the preferred PDF is absent."""
    if not remarks_dir.is_dir():
        return 0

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
    args = parser.parse_args()
    print(f"Published {publish_fallback_pdfs(args.remarks_dir, args.pdf_dir)} fallback PDF(s).")


if __name__ == "__main__":
    main()