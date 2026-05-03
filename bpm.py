#!/usr/bin/env python3

# python bpm.py mp3/
# python bpm.py mp3/ -v
# python bpm.py "mp3/some track [id].mp3"

import argparse
import logging
import re
import sys
from pathlib import Path

import essentia.standard as es
from mutagen.id3 import ID3, TBPM, ID3NoHeaderError


BPM_MIN = 110
BPM_MAX = 200


def _correct_bpm(bpm: float) -> float:
    while bpm < BPM_MIN:
        bpm *= 2
    while bpm > BPM_MAX:
        bpm /= 2
    return round(bpm, 1)


def detect_bpm(path: Path) -> float:
    loader = es.MonoLoader(filename=str(path), sampleRate=44100)
    audio = loader()
    rhythm_extractor = es.RhythmExtractor2013(method="multifeature")
    bpm, _, _, _, _ = rhythm_extractor(audio)
    raw = round(bpm, 1)
    corrected = _correct_bpm(raw)
    if corrected != raw:
        logging.info("  BPM corrected: %.1f -> %.1f", raw, corrected)
    return corrected


def write_bpm_tag(path: Path, bpm: float) -> None:
    try:
        tags = ID3(str(path))
    except ID3NoHeaderError:
        tags = ID3()
    tags["TBPM"] = TBPM(encoding=3, text=str(int(round(bpm))))
    tags.save(str(path))


def rename_with_bpm(path: Path, bpm: float) -> Path:
    stem = path.stem
    # Avoid double-stamping if already has a BPM suffix
    stem = re.sub(r"\s+\d+(\.\d+)?bpm$", "", stem, flags=re.IGNORECASE)
    new_name = f"{stem} {bpm}bpm{path.suffix}"
    new_path = path.parent / new_name
    path.rename(new_path)
    return new_path


def has_bpm_tag(path: Path) -> bool:
    try:
        tags = ID3(str(path))
        return bool(tags.get("TBPM"))
    except ID3NoHeaderError:
        return False


def process_file(path: Path, dry_run: bool) -> bool:
    if has_bpm_tag(path):
        logging.info("Skip (tag exists): %s", path.name)
        return True
    logging.info("Processing: %s", path.name)
    try:
        bpm = detect_bpm(path)
        logging.info("  BPM: %.1f", bpm)
        if dry_run:
            new_name = re.sub(r"\s+\d+(\.\d+)?bpm$", "", path.stem, flags=re.IGNORECASE)
            logging.info("  Would rename to: %s %sbpm%s", new_name, bpm, path.suffix)
            return True
        write_bpm_tag(path, bpm)
        new_path = rename_with_bpm(path, bpm)
        logging.info("  Renamed to: %s", new_path.name)
        return True
    except Exception as e:
        logging.error("  Failed: %s", e)
        return False


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Detect BPM with essentia RhythmExtractor2013, write TBPM tag, rename file."
    )
    parser.add_argument("paths", nargs="*", default=["."], help="MP3 file(s) or director(ies) (default: current directory)")
    parser.add_argument("--dry-run", action="store_true", help="Detect only, no rename or tag write")
    parser.add_argument("-v", "--verbose", action="store_true", help="Debug logging")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%H:%M:%S",
    )

    files: list[Path] = []
    for p in args.paths:
        path = Path(p)
        if path.is_dir():
            files.extend(f for f in sorted(path.rglob("*.mp3"))
                         if "source" not in f.parts)
        elif path.is_file():
            files.append(path)
        else:
            logging.error("Not found: %s", p)

    if not files:
        logging.error("No MP3 files found.")
        return 2

    ok = 0
    failed = 0
    for f in files:
        if process_file(f, args.dry_run):
            ok += 1
        else:
            failed += 1

    print(f"\nDone: {ok} ok, {failed} failed, {len(files)} total")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
