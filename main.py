"""Offline sandbox entrypoint for the predicted-stocks-week-01 entry.

The grading sandbox runs this file with no network and no secrets. Its one
job is to hand the bind receipt to the grader: copy PREDICTED.json from the
repository root into the output directory. Live paper trading happens
outside the sandbox, in bot.py, on our own machine.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys

RECEIPT_NAME = "PREDICTED.json"


def receipt_source() -> Path:
    """Where the committed bind receipt lives inside the sandbox."""
    root = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    return root / RECEIPT_NAME


def receipt_destination() -> Path:
    """Where the grader expects to pick the receipt up."""
    out = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    return out / RECEIPT_NAME


def main() -> int:
    src = receipt_source()
    dst = receipt_destination()
    if not src.is_file():
        print(f"missing bind receipt: {src}", file=sys.stderr)
        return 1
    dst.parent.mkdir(parents=True, exist_ok=True)
    # Copy through a sibling temp file, then rename, so the grader can
    # never observe a half-written receipt if the copy is interrupted.
    staging = dst.with_suffix(dst.suffix + ".tmp")
    try:
        shutil.copyfile(src, staging)
        if staging.stat().st_size != src.stat().st_size:
            staging.unlink(missing_ok=True)
            print("receipt copy size mismatch; aborting", file=sys.stderr)
            return 1
        staging.replace(dst)
    except OSError as err:
        staging.unlink(missing_ok=True)
        print(f"could not copy {src} to {dst}: {err}", file=sys.stderr)
        return 1
    print(f"copied {RECEIPT_NAME} ({dst.stat().st_size} bytes) to {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
