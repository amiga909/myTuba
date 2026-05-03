#!/usr/bin/env python3
# Post-process MP3s: normalize loudness then fetch MusicBrainz metadata.
#
# python postprocess.py mp3/
# python postprocess.py _chill+liquid/ _hard/
# python postprocess.py --dry-run mp3/

import argparse
import logging
import sys
from pathlib import Path

import normalize as norm
import metafetcher as meta
from mutagen.id3 import ID3, TXXX

_NORM_DESC = "NORMALIZED"


def _is_normalized(path: Path) -> bool:
    try:
        tags = ID3(str(path))
        return any(f.desc == _NORM_DESC for f in tags.getall("TXXX"))
    except Exception:
        return False


def _mark_normalized(path: Path) -> None:
    try:
        tags = ID3(str(path))
        tags.add(TXXX(encoding=3, desc=_NORM_DESC, text=["1"]))
        tags.save(v2_version=3)
    except Exception:
        pass


def process_file(path: Path, dry_run: bool) -> dict:
    result = {"norm": "skip", "input_lufs": None, "meta": "skip"}

    # --- Measure + normalize in-place ---
    if _is_normalized(path):
        logging.info("  Already normalized, skipping.")
    else:
        tmp = path.with_stem(path.stem + "_norm_tmp")
        try:
            measured = norm._measure(path, norm.LUFS_TARGET)
            input_lufs = float(measured["input_i"])
            result["input_lufs"] = input_lufs
            gain = norm.LUFS_TARGET - input_lufs

            logging.info("  Loudness: %.1f LUFS  (target %.1f, gain %+.1f dB)",
                         input_lufs, norm.LUFS_TARGET, gain)

            if not dry_run:
                norm._apply(path, tmp, measured, norm.LUFS_TARGET)
                tmp.replace(path)   # overwrite original
                _mark_normalized(path)
                result["norm"] = "ok"
                logging.info("  Written: %s", path.name)
            else:
                result["norm"] = "dry"
                logging.info("  [dry] Would normalize.")
        except Exception as e:
            tmp.unlink(missing_ok=True)
            logging.warning("  Normalize failed: %s", e)
            result["norm"] = "fail"

    # --- Fetch + write metadata ---
    try:
        found = meta.process_file(path, dry_run=dry_run)
        result["meta"] = "ok" if found else "not found"
    except Exception as e:
        logging.warning("  Metafetch failed: %s", e)
        result["meta"] = "fail"

    return result


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Normalize loudness + fetch MusicBrainz tags for MP3 files."
    )
    ap.add_argument("paths", nargs="+", help="MP3 file(s) or folder(s)")
    ap.add_argument("--dry-run", action="store_true",
                    help="Measure/search only, do not write anything")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%H:%M:%S",
    )

    files = []
    for p in args.paths:
        path = Path(p)
        if path.is_file() and path.suffix.lower() == ".mp3":
            files.append(path)
        elif path.is_dir():
            files.extend(f for f in sorted(path.rglob("*.mp3"))
                         if "source" not in f.parts
                         and "_norm_tmp" not in f.stem)
        else:
            logging.error("Not an MP3 file or directory: %s", p)

    if not files:
        logging.error("No MP3 files found.")
        return 2

    total = len(files)
    mode = "[DRY RUN]" if args.dry_run else ""
    logging.info("Found %d MP3 file%s %s", total, "s" if total != 1 else "", mode)

    norm_ok = norm_skip = norm_fail = 0
    meta_ok = meta_miss = meta_fail = 0

    for idx, f in enumerate(files, 1):
        logging.info("[%d/%d] %s", idx, total, f.name)
        r = process_file(f, args.dry_run)

        if r["norm"] in ("ok", "dry"):
            norm_ok += 1
        elif r["norm"] == "fail":
            norm_fail += 1
        else:
            norm_skip += 1

        if r["meta"] == "ok":
            meta_ok += 1
        elif r["meta"] == "fail":
            meta_fail += 1
        else:
            meta_miss += 1

    print(f"\nDone ({total} files):")
    print(f"  Normalize : {norm_ok} normalized, {norm_skip} already ok, {norm_fail} failed")
    print(f"  Metadata  : {meta_ok} tagged, {meta_miss} not found, {meta_fail} failed")
    return 0 if (norm_fail + meta_fail) == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
