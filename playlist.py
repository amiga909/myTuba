#!/usr/bin/env python3

# python playlist.py https://www.youtube.com/playlist?list=... -o playlist.json

import argparse
import json
import re
import sys

import yt_dlp


def _normalize_url(url: str) -> str:
    m = re.search(r"[?&]list=([A-Za-z0-9_-]+)", url)
    if m:
        return f"https://www.youtube.com/playlist?list={m.group(1)}"
    return url


def extract_playlist(url: str) -> list:
    url = _normalize_url(url)
    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)

    entries = info.get("entries") or []
    result = []
    skipped = 0
    for entry in entries:
        video_id = entry.get("id")
        title = entry.get("title") or video_id
        if not video_id:
            skipped += 1
            continue
        # yt-dlp marks unavailable videos with these sentinel titles and/or
        # an availability field of "private" / "needs_auth" / "unavailable".
        availability = entry.get("availability") or ""
        if title in ("[Deleted video]", "[Private video]") or \
                availability in ("private", "needs_auth", "unavailable"):
            print(f"  Skipping unavailable: {title} ({video_id})")
            skipped += 1
            continue
        result.append({
            "name": title,
            "urls": [f"https://www.youtube.com/watch?v={video_id}"],
        })
    if skipped:
        print(f"Skipped {skipped} unavailable/private/deleted video(s).")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Extract video URLs from a YouTube playlist into a JSON file."
    )
    parser.add_argument("playlist_url", help="YouTube playlist URL")
    parser.add_argument(
        "-o", "--output", default="playlist.json", help="Output JSON file (default: playlist.json)"
    )
    args = parser.parse_args()

    print(f"Fetching playlist: {args.playlist_url}")
    entries = extract_playlist(args.playlist_url)

    if not entries:
        print("No entries found.", file=sys.stderr)
        return 1

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)

    print(f"Saved {len(entries)} entries to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
