#!/usr/bin/env python3
# python3 script.py -i playlist2.json
# caffeinate -dims python script.py playlist.json

import argparse
import json
import logging
import re
import shutil
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import yt  # YouTube-specific logic lives in yt.py
import postprocess as pp  # normalize + metadata in one step


_DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads (
    url           TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    format_id     TEXT,
    quality       TEXT,
    mp3_path      TEXT,
    mp3_size      INTEGER,
    downloaded_at TEXT NOT NULL
)
"""


@dataclass
class Entry:
    name: str
    urls: list


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def open_db(db_path):
    conn = sqlite3.connect(str(db_path))
    conn.execute(_DB_SCHEMA)
    conn.commit()
    return conn


def is_known(conn, url):
    return conn.execute(
        "SELECT 1 FROM downloads WHERE url = ?", (url,)
    ).fetchone() is not None


def record(conn, url, name, fmt_id, quality, mp3_path=None, mp3_size=None):
    conn.execute(
        "INSERT OR REPLACE INTO downloads "
        "(url, name, format_id, quality, mp3_path, mp3_size, downloaded_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (url, name, fmt_id, quality, mp3_path, mp3_size,
         datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()


def _safe(name, max_len=200):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)[:max_len]


def find_existing_mp3(output_dir, safe_name):
    for f in output_dir.glob("*.mp3"):
        if f.stem.startswith(safe_name + " ["):
            return f
    return None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(
        description="Download YouTube URLs as MP3, skipping poor-quality sources."
    )
    ap.add_argument("urls", nargs="*", help="YouTube URLs")
    ap.add_argument("-i", "--file", help="JSON file with {name, urls[]} entries")
    ap.add_argument("-o", "--output-dir", default="mp3")
    ap.add_argument("--allow-poor", action="store_true",
                    help="Download even if quality is below threshold")
    ap.add_argument("--cookies-from-browser", metavar="BROWSER",
                    help="Pass cookies from browser to bypass bot checks (e.g. safari, chrome)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%H:%M:%S",
    )

    entries = []
    for u in (args.urls or []):
        entries.append(Entry(name=u, urls=[u]))
    if args.file:
        with open(args.file, encoding="utf-8") as f:
            for item in json.load(f):
                entries.append(Entry(name=item["name"], urls=item["urls"]))
    if not entries:
        logging.error("No entries supplied.")
        return 2

    browser = args.cookies_from_browser
    priority = yt.FORMAT_PRIORITY.split("/")

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    conn = open_db(out_dir / "downloads.db")

    results = []
    downloaded = skipped = failed = 0
    total = len(entries)

    for idx, entry in enumerate(entries, 1):
        pending = [u for u in entry.urls if not is_known(conn, u)]
        if not pending:
            logging.info("[%d/%d] Skip (in DB): %s", idx, total, entry.name)
            skipped += 1
            continue

        logging.info("[%d/%d] Analyzing: %s", idx, total, entry.name)

        best_url = best_fid = best_info = None
        for url in pending:
            fid, finfo = yt.inspect_url(url, cookies_browser=browser)
            if fid is None:
                continue
            if best_fid is None or priority.index(fid) < priority.index(best_fid):
                best_url, best_fid, best_info = url, fid, finfo
            logging.info("  %s → fmt=%s (%s)", url, fid, finfo[3] if finfo else "?")

        if best_fid is None:
            logging.error("No usable format found: %s", entry.name)
            failed += 1
            for url in pending:
                record(conn, url, entry.name, None, "failed")
            continue

        quality_label, mp3_quality, acceptable, reason = best_info
        logging.info("Best: fmt=%s | %s | %s", best_fid, quality_label, reason)
        results.append((entry.name, best_fid, quality_label, acceptable, reason))

        if not acceptable and not args.allow_poor:
            logging.warning("Skipped (poor quality): %s", entry.name)
            skipped += 1
            for url in pending:
                record(conn, url, entry.name, best_fid, quality_label)
            continue

        safe = _safe(entry.name)
        with tempfile.TemporaryDirectory() as tmp:
            tpl = str(Path(tmp) / f"{safe} [%(id)s].%(ext)s")
            try:
                yt.download_mp3(best_url, best_fid, mp3_quality, tpl,
                                verbose=args.verbose, cookies_browser=browser)
            except Exception as e:
                logging.error("Download failed for %s: %s", entry.name, e)
                failed += 1
                continue

            mp3s = list(Path(tmp).glob("*.mp3"))
            if not mp3s:
                logging.error("No mp3 produced: %s", entry.name)
                failed += 1
                continue

            tmp_mp3 = mp3s[0]

            # Keep original in ./source/<filename>
            src_dir = out_dir.parent / "source"
            src_dir.mkdir(parents=True, exist_ok=True)
            src_copy = src_dir / tmp_mp3.name
            shutil.copy2(str(tmp_mp3), str(src_copy))
            logging.info("Source saved: %s", src_copy.name)

            # Normalize loudness + fetch MusicBrainz metadata
            pp.process_file(tmp_mp3, dry_run=False)

            new_size = tmp_mp3.stat().st_size
            existing = find_existing_mp3(out_dir, safe)

            if existing:
                old_size = existing.stat().st_size
                if new_size > old_size:
                    logging.info("Replacing with larger version: %s", existing.name)
                    shutil.move(str(tmp_mp3), str(existing))
                    final_path, final_size = existing, new_size
                else:
                    logging.info("Keeping existing (larger or equal): %s", existing.name)
                    final_path, final_size = existing, old_size
            else:
                final_path = out_dir / tmp_mp3.name
                shutil.move(str(tmp_mp3), str(final_path))
                final_size = new_size
                logging.info("Saved: %s (%d bytes)", final_path.name, final_size)

        for url in pending:
            record(conn, url, entry.name, best_fid, quality_label,
                   str(final_path), final_size)
        downloaded += 1

    conn.close()

    print("\nREPORT")
    print("=" * 85)
    for name, fid, qlabel, ok, reason in results:
        status = "OK  " if ok else "POOR"
        print(f"{status} | fmt={fid:>3} | {qlabel:8} | {reason:28} | {name}")
    print("=" * 85)
    print(f"Downloaded: {downloaded}  Skipped: {skipped}  Failed: {failed}  Total: {len(entries)}")

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
