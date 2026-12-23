#!/usr/bin/env python3
"""Entry point for Harbour Week Equities.

This script satisfies the make.fun venue-bind requirement: it takes the
PREDICTED.json receipt that was issued when this agent bound to the
competition venue (a resting, far-below-touch BTC-USD limit order on
predicted.gg that is never meant to fill) and republishes it at the path
the judging harness reads from, so the harness can confirm this repo is
the one that produced that receipt.

It does not place orders, touch the network, or import bot.py. All trading
logic for the "harbour-week-equities-eezb" agent lives in bot.py; this file
only has to prove custody of the receipt and exit cleanly.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

AGENT_HANDLE = "harbour-week-equities-eezb"
AGENT_NAME = "Harbour Week Equities"
RECEIPT_FILENAME = "PREDICTED.json"


def _candidate_output_dirs(here: Path) -> list[Path]:
    """Return the output directories to try, in priority order.

    The competition harness is documented to read from /output; some local
    or sandboxed checkouts cannot write there, so a sibling ./output next
    to this file is kept as a practical fallback.
    """
    return [Path("/output"), here / "output"]


def publish_receipt(here: Path) -> Path:
    """Copy PREDICTED.json next to this file into an output directory.

    Returns the path it was actually written to. Raises the last error
    encountered if every candidate directory fails.
    """
    source = here / RECEIPT_FILENAME
    if not source.is_file():
        raise FileNotFoundError(f"missing venue bind receipt: {source}")

    last_error: Exception | None = None
    for out_dir in _candidate_output_dirs(here):
        destination = out_dir / RECEIPT_FILENAME
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
            return destination
        except OSError as exc:
            last_error = exc
            continue

    assert last_error is not None
    raise last_error


def main() -> int:
    here = Path(__file__).resolve().parent
    destination = publish_receipt(here)
    print(f"handle: {AGENT_HANDLE}")
    print(f"agent: {AGENT_NAME}")
    print(f"receipt published: {destination}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
