#!/usr/bin/env python3
# python3 script.py /Volumes/USB/collection.xml /Volumes/USB --dry-run

import argparse
import os
import subprocess
from typing import Optional
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

from pyrekordbox.rbxml import RekordboxXml


def location_to_path(location: str) -> Path:
    if location.startswith("file://"):
        parsed = urlparse(location)
        path = unquote(parsed.path)
    else:
        path = unquote(location)
    if path and not path.startswith("/"):
        path = "/" + path
    return Path(path)


def get_track_value(track, *names):
    for name in names:
        try:
            value = track[name]
            if value not in (None, ""):
                return value
        except Exception:
            pass

        try:
            value = getattr(track, name)
            if value not in (None, ""):
                return value
        except Exception:
            pass

    return None


def bpm_to_tbpm(value) -> Optional[str]:
    if value in (None, ""):
        return None

    try:
        bpm = float(value)
    except ValueError:
        return None

    if bpm <= 0:
        return None

    return str(round(bpm))


def run_id3v2(path: Path, bpm: str, dry_run: bool) -> bool:
    cmd = ["id3v2", "--TBPM", bpm, str(path)]

    if dry_run:
        print("DRY:", " ".join(f'"{x}"' if " " in x else x for x in cmd))
        return True

    result = subprocess.run(cmd, capture_output=True, text=True)

    if result.returncode != 0:
        print(f"ERROR: {path}", file=sys.stderr)
        print(result.stderr.strip(), file=sys.stderr)
        return False

    return True


def main():
    parser = argparse.ArgumentParser(
        description="Write Rekordbox XML BPM values into MP3 ID3v2 TBPM tags using id3v2."
    )
    parser.add_argument(
        "xml",
        help="Path to rekordbox.xml",
    )
    parser.add_argument(
        "root",
        nargs="?",
        default=None,
        help="Only process files under this folder, e.g. /Volumes/USB",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print id3v2 commands without writing tags",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Limit number of written files for testing",
    )

    args = parser.parse_args()

    xml_path = Path(args.xml).expanduser()
    root = Path(args.root).expanduser().resolve() if args.root else None

    if not xml_path.exists():
        raise SystemExit(f"XML not found: {xml_path}")

    if subprocess.run(["which", "id3v2"], capture_output=True).returncode != 0:
        raise SystemExit("id3v2 not found. Install with: brew install id3v2")

    db = RekordboxXml(str(xml_path))

    written = 0
    skipped = 0
    failed = 0

    for track in db.get_tracks():
        location = get_track_value(track, "Location")
        bpm_raw = get_track_value(track, "AverageBpm", "AverageBPM", "BPM")

        if not location:
            print(f"SKIP no-location")
            skipped += 1
            continue

        bpm = bpm_to_tbpm(bpm_raw)
        if not bpm:
            print(f"SKIP no-bpm  {location}")
            skipped += 1
            continue

        path = location_to_path(location)

        if path.suffix.lower() != ".mp3":
            print(f"SKIP not-mp3  {path}")
            skipped += 1
            continue

        try:
            resolved = path.resolve()
        except FileNotFoundError:
            print(f"SKIP missing (resolve)  {path}")
            skipped += 1
            continue

        if root and not str(resolved).startswith(str(root) + os.sep):
            print(f"SKIP out-of-root  {resolved}")
            skipped += 1
            continue

        if not resolved.exists():
            print(f"SKIP missing (exists)  {resolved}")
            skipped += 1
            continue

        ok = run_id3v2(resolved, bpm, args.dry_run)

        if ok:
            print(f"TBPM={bpm}  {resolved}")
            written += 1
        else:
            failed += 1

        if args.limit and written >= args.limit:
            break

    print()
    print(f"written={written}")
    print(f"skipped={skipped}")
    print(f"failed={failed}")


if __name__ == "__main__":
    main()
