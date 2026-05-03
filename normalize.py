#!/usr/bin/env python3

# python normalize.py mp3/              -> writes to mp3-normalized/
# python normalize.py mp3/ --dry-run   -> measure only, no output
# python normalize.py mp3/ -v

import argparse
import json
import logging
import re
import subprocess
import sys
from pathlib import Path


LUFS_TARGET: float = -9.0       # loud for club use, headroom for clean limiting
TRUE_PEAK: float = -1.0         # dBTP hard ceiling
LRA: float = 11.0               # loudness range
LUFS_TOLERANCE: float = 1.5     # skip if already within ±1.5 LU of target


def _measure(path: Path, target_lufs: float) -> dict:
    """Pass 1: measure integrated loudness via ffmpeg loudnorm."""
    cmd = [
        "ffmpeg", "-hide_banner", "-i", str(path),
        "-af", f"loudnorm=I={target_lufs}:TP={TRUE_PEAK}:LRA={LRA}:print_format=json",
        "-f", "null", "-",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    m = re.search(r"\{[^{}]+\}", result.stderr, re.DOTALL)
    if not m:
        raise RuntimeError(f"Could not parse loudnorm output:\n{result.stderr[-1000:]}")
    return json.loads(m.group())


def _apply(src: Path, dst: Path, measured: dict, target_lufs: float) -> None:
    """Pass 2: linear normalization, re-encode to MP3."""
    loudnorm_filter = (
        f"loudnorm=I={target_lufs}:TP={TRUE_PEAK}:LRA={LRA}"
        f":measured_I={measured['input_i']}"
        f":measured_LRA={measured['input_lra']}"
        f":measured_TP={measured['input_tp']}"
        f":measured_thresh={measured['input_thresh']}"
        f":offset={measured['target_offset']}"
        f":linear=true:print_format=none"
    )
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-hide_banner", "-y",
        "-i", str(src),
        "-af", loudnorm_filter,
        "-c:a", "libmp3lame", "-q:a", "0",
        "-map_metadata", "0",
        str(dst),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr[-2000:])


def normalize_file(src: Path, dst: Path, target_lufs: float = LUFS_TARGET) -> bool:
    """Normalize loudness of src and write result to dst.

    Returns True if the file was normalized and dst was written.
    Returns False if the file was already within tolerance (dst NOT written).
    Raises on errors.
    """
    measured = _measure(src, target_lufs)
    input_lufs = float(measured["input_i"])

    if input_lufs == float("-inf"):
        raise ValueError(f"Silent or near-silent file: {src.name}")

    gain = target_lufs - input_lufs
    if abs(gain) <= LUFS_TOLERANCE:
        logging.debug("normalize_file: skip (%.1f LUFS within tolerance): %s", input_lufs, src.name)
        return False

    _apply(src, dst, measured, target_lufs)
    logging.debug("normalize_file: %.1f -> %+.1f dB: %s", input_lufs, gain, dst.name)
    return True


def process_file(src: Path, dst: Path, dry_run: bool, target_lufs: float) -> str:
    """Returns 'ok', 'skip', or 'fail'."""
    try:
        measured = _measure(src, target_lufs)
    except Exception as e:
        logging.error("  Measure failed: %s", e)
        return "fail"

    input_lufs = float(measured["input_i"])

    if input_lufs == float("-inf"):
        logging.warning("  Silent file, skipping: %s", src.name)
        return "skip"

    gain = target_lufs - input_lufs
    logging.info(
        "  %.1f LUFS  ->  %+.1f dB gain  ->  %.1f LUFS",
        input_lufs, gain, target_lufs,
    )

    if gain <= 0:
        logging.info("  Already at or above target, skipping.")
        return "skip"

    if gain <= LUFS_TOLERANCE:
        logging.info("  Within tolerance, skipping.")
        return "skip"

    if dry_run:
        return "ok"

    try:
        _apply(src, dst, measured, target_lufs)
        return "ok"
    except Exception as e:
        logging.error("  Apply failed: %s", e)
        return "fail"


def normalize_dir(
    src_dir: Path,
    out_dir: Path,
    dry_run: bool,
    target_lufs: float,
    counter: list = None,
    total: int = 0,
) -> tuple:
    """counter is a mutable [current] list so progress is shared across dirs."""
    files = sorted(f for f in src_dir.rglob("*.mp3")
                   if "source" not in f.parts)
    ok = skipped = failed = 0

    for src in files:
        if counter is not None:
            counter[0] += 1
            logging.info("[%d/%d] %s", counter[0], total, src.name)
        else:
            logging.info("Processing: %s", src.name)
        dst = out_dir / src.relative_to(src_dir)
        result = process_file(src, dst, dry_run, target_lufs)
        if result == "ok":
            ok += 1
        elif result == "skip":
            skipped += 1
        else:
            failed += 1

    return ok, skipped, failed


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            f"EBU R128 two-pass loudness normalization to {LUFS_TARGET} LUFS / "
            f"{TRUE_PEAK} dBTP. Output goes to <dir>-normalized/. Originals untouched."
        )
    )
    parser.add_argument("dirs", nargs="+", help="Source directories containing MP3s")
    parser.add_argument("--target", type=float, default=LUFS_TARGET,
                        help=f"Target LUFS (default: {LUFS_TARGET})")
    parser.add_argument("--dry-run", action="store_true",
                        help="Measure only, no output files written")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    target_lufs = args.target

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%H:%M:%S",
    )

    # Count total MP3s across all dirs upfront
    src_dirs = [Path(d) for d in args.dirs if Path(d).is_dir()]
    invalid_dirs = [Path(d) for d in args.dirs if not Path(d).is_dir()]
    for d in invalid_dirs:
        logging.error("Not a directory: %s", d)

    total_files = sum(
        len([f for f in d.rglob("*.mp3") if "source" not in f.parts])
        for d in src_dirs
    )
    logging.info("Found %d MP3s across %d director%s",
                 total_files, len(src_dirs), "y" if len(src_dirs) == 1 else "ies")

    counter = [0]  # mutable shared counter
    total_ok = total_skipped = total_failed = len(invalid_dirs)

    for src_dir in src_dirs:
        out_dir = src_dir.parent / f"{src_dir.name}-normalized"
        logging.info("--- %s  ->  %s ---", src_dir, out_dir)

        ok, skipped, failed = normalize_dir(
            src_dir, out_dir, args.dry_run, target_lufs, counter, total_files
        )
        total_ok += ok
        total_skipped += skipped
        total_failed += failed

        if not args.dry_run:
            logging.info("Written to: %s", out_dir)

    print(f"\nDone: {total_ok} normalized, {total_skipped} skipped, {total_failed} failed")
    return 0 if total_failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
