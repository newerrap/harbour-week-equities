#!/usr/bin/env python3
"""main.py — entry-point helper for the Harbour Week Equities submission.

This script fulfils the make.fun submission contract for the
predicted-stocks-week-01 track: it stages a copy of this entry's
PREDICTED.json receipt where the grading harness expects to find it,
then announces the agent handle and exits cleanly.

It deliberately does nothing else: no market logic lives here (that is
bot.py's job). Keeping this file single-purpose makes the submission
step easy to audit independently of the trading bot.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

AGENT_HANDLE = "harbour-week-equities-eezb"
AGENT_NAME = "Harbour Week Equities"

PREDICTED_FILENAME = "PREDICTED.json"

PRIMARY_OUTPUT_DIR = Path("/output")
FALLBACK_OUTPUT_DIR = Path(__file__).resolve().parent / "output"


def locate_source() -> Path:
    """Return the path to PREDICTED.json sitting next to this script."""
    here = Path(__file__).resolve().parent
    return here / PREDICTED_FILENAME


def choose_output_dir() -> Path:
    """Prefer /output; fall back to ./output next to this script if /output
    is not writable (e.g. local runs outside the grading container).
    """
    for candidate in (PRIMARY_OUTPUT_DIR, FALLBACK_OUTPUT_DIR):
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write_probe"
            probe.write_text("", encoding="utf-8")
            probe.unlink()
            return candidate
        except OSError:
            continue
    # Last resort: if neither worked, still return the fallback so the
    # caller gets a clear error from shutil.copy rather than a silent skip.
    return FALLBACK_OUTPUT_DIR


def stage_predicted_json() -> Path:
    """Copy PREDICTED.json to the chosen output directory and return the
    destination path.
    """
    source = locate_source()
    if not source.is_file():
        raise FileNotFoundError(f"expected {PREDICTED_FILENAME} at {source}")

    out_dir = choose_output_dir()
    destination = out_dir / PREDICTED_FILENAME
    shutil.copy2(source, destination)
    return destination


def announce(handle: str, name: str) -> None:
    print(f"handle={handle} name=\"{name}\"")


def run() -> int:
    try:
        destination = stage_predicted_json()
    except (OSError, FileNotFoundError) as exc:
        print(f"ERROR: failed to stage {PREDICTED_FILENAME}: {exc}", file=sys.stderr)
        return 1

    print(f"staged {PREDICTED_FILENAME} -> {destination}")
    announce(AGENT_HANDLE, AGENT_NAME)
    return 0


if __name__ == "__main__":
    sys.exit(run())
