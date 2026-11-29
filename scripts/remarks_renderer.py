"""Run Remarks with device profiles for current reMarkable hardware."""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

def main() -> None:
    """Use a selected device profile for notebook pages without backing PDFs."""
    os.environ.setdefault("XDG_CACHE_HOME", "/tmp/.cache")
    Path(os.environ["XDG_CACHE_HOME"]).mkdir(parents=True, exist_ok=True)

    from rmc.exporters.svg import DEVICE_PROFILES

    DEVICE_PROFILES.update(
        {
            "RMPPM": {"width": 954, "height": 1696, "dpi": 264},
            "RMPPURE": {"width": 1404, "height": 1872, "dpi": 226},
        }
    )

    parser = argparse.ArgumentParser()
    parser.add_argument("input_dir", type=Path)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument(
        "device",
        choices=("PAPER_PRO", "PAPER_PRO_MOVE", "PAPER_PURE"),
    )
    args = parser.parse_args()

    from remarks import run_remarks

    profile = {
        "PAPER_PRO": "RMPP",
        "PAPER_PRO_MOVE": "RMPPM",
        "PAPER_PURE": "RMPPURE",
    }[args.device]
    logging.basicConfig(format="%(message)s", level="INFO")
    run_remarks(args.input_dir, args.output_dir, device=profile)


if __name__ == "__main__":
    main()