#!/usr/bin/env python3
# Fetch metadata from MusicBrainz and tag MP3 files.
#
# python metafetcher.py track.mp3            – print found tags (dry run)
# python metafetcher.py --write track.mp3    – write ID3 tags to file
# python metafetcher.py [--write] mp3/       – process folder recursively
#
# Install: pip install requests mutagen

import argparse
import logging
import re
import sys
import time
from pathlib import Path
from typing import Optional

import requests
from mutagen.id3 import (
    ID3, ID3NoHeaderError,
    TIT2, TPE1, TPE2, TALB, TDRC, TRCK, TCON, TPUB,
)

_MB_API = "https://musicbrainz.org/ws/2"
_USER_AGENT = "metafetcher/1.0 (yt_download project)"
_RATE_LIMIT = 1.1  # MusicBrainz ToS: max 1 request/second

_session = requests.Session()
_session.headers.update({"User-Agent": _USER_AGENT, "Accept": "application/json"})
_last_req_time = 0.0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _throttle():
    global _last_req_time
    wait = _RATE_LIMIT - (time.monotonic() - _last_req_time)
    if wait > 0:
        time.sleep(wait)
    _last_req_time = time.monotonic()


def parse_filename(path: Path):
    """Return (artist, title) from 'Artist - Title [yt_id].mp3'.
    Returns None if no 'ARTIST - SONG' separator is found (file is skipped).
    Handles bpm.py suffix: 'Track [ytid] 173.2bpm.mp3'.
    """
    stem = path.stem
    # Strip BPM suffix added by bpm.py (may appear before or after yt_id)
    stem = re.sub(r'\s+\d+(?:\.\d+)?bpm$', '', stem, flags=re.IGNORECASE).strip()
    # Strip YouTube ID
    stem = re.sub(r'\s*\[[A-Za-z0-9_\-]{11}\]$', '', stem).strip()
    # Strip BPM again in case it was before the yt_id
    stem = re.sub(r'\s+\d+(?:\.\d+)?bpm$', '', stem, flags=re.IGNORECASE).strip()
    parts = stem.rsplit(" - ", 1)
    if len(parts) == 2:
        artist, title = parts[0].strip(), parts[1].strip()
        if artist and title:
            return artist, title
    return None


def _normalise(s: str) -> str:
    """Lowercase, strip punctuation/parens/feat clauses for fuzzy comparison."""
    s = s.lower()
    s = re.sub(r'[(\[][^)\]]*[)\]]', '', s)          # remove parentheticals
    s = re.sub(r'\b(?:feat|ft|vs)\.?\b.*', '', s)    # remove feat. onwards
    s = re.sub(r'[^a-z0-9\s]', '', s)                # strip punctuation
    return s.strip()


def _artist_match(filename_artist: str, meta_artist: str,
                  threshold: float = 0.5) -> bool:
    """Return True if filename artist and MB artist are close enough.
    Checks both full string similarity and whether any token from the
    filename artist appears in the meta artist (covers 'BCee' in
    'BCee & Charlotte Haining').
    """
    fa = _normalise(filename_artist)
    ma = _normalise(meta_artist)
    if not fa or not ma:
        return False

    # Simple character-level overlap ratio
    def _ratio(a: str, b: str) -> float:
        if not a or not b:
            return 0.0
        common = sum((a.count(c) + b.count(c) - abs(a.count(c) - b.count(c)))
                     for c in set(a))
        return common / (len(a) + len(b))

    if _ratio(fa, ma) >= threshold:
        return True

    # Token overlap: at least one significant token from filename matches meta
    fa_tokens = {t for t in fa.split() if len(t) > 2}
    ma_tokens = {t for t in ma.split() if len(t) > 2}
    if fa_tokens & ma_tokens:
        return True

    return False


def _pick_release(releases: list) -> Optional[dict]:
    """Prefer single > album > EP over compilation/broadcast."""
    if not releases:
        return None
    priority = {"single": 0, "album": 1, "ep": 2}
    def score(r):
        pt = r.get("release-group", {}).get("primary-type", "").lower()
        return priority.get(pt, 9)
    return min(releases, key=score)


# ---------------------------------------------------------------------------
# MusicBrainz API
# ---------------------------------------------------------------------------

_MIN_SCORE = 50  # Minimum confidence score to accept a result


def _title_variants(title: str) -> list:
    """Return progressively simplified versions of a title to broaden search."""
    seen: list = []

    def add(t: str):
        t = t.strip()
        if t and t not in seen:
            seen.append(t)

    add(title)
    # Strip feat. clause: "Title (feat. X & Y)" → "Title"
    no_feat = re.sub(r'\s*[\(\[]feat\.[^\)\]]*[\)\]]', '', title, flags=re.IGNORECASE)
    add(no_feat)
    # Strip remix marker: "Title (X Remix)" → "Title"
    no_remix = re.sub(r'\s*[\(\[][^\(\[]*\bremix\b[^\)\]]*[\)\]]', '', no_feat, flags=re.IGNORECASE)
    add(no_remix)
    # Strip all parentheticals
    bare = re.sub(r'\s*[\(\[][^\(\[]*[\)\]]', '', title)
    add(bare)
    return seen


def _artist_variants(artist: str) -> list:
    """Return artist and simplified forms (first name before & / feat.)"""
    seen = [artist]
    first = re.split(r'\s*[&,]\s*|\s+(?:feat|ft|vs)\.?\s+', artist,
                     flags=re.IGNORECASE)[0].strip()
    if first and first != artist:
        seen.append(first)
    return seen


def _search_once(artist: str, title: str) -> Optional[dict]:
    """Single MusicBrainz recording search attempt. Returns best match or None."""
    parts = []
    if artist:
        parts.append(f'artist:"{artist}"')
    if title:
        parts.append(f'recording:"{title}"')
    if not parts:
        return None

    _throttle()
    try:
        resp = _session.get(
            f"{_MB_API}/recording",
            params={"query": " AND ".join(parts), "fmt": "json",
                    "limit": 5, "inc": "releases"},
            timeout=15,
        )
        resp.raise_for_status()
    except requests.RequestException as exc:
        logging.warning("MusicBrainz request failed: %s", exc)
        return None

    hits = [r for r in resp.json().get("recordings", [])
            if r.get("score", 0) >= _MIN_SCORE]
    return hits[0] if hits else None


def search_recording(artist: str, title: str) -> Optional[dict]:
    """Try multiple search strategies; returns first good match or None."""
    if not title and not artist:
        return None

    title_vars = _title_variants(title) if title else [title]
    artist_vars = _artist_variants(artist) if artist else [artist]

    attempts: list = []
    # artist variants × title variants
    for a in artist_vars:
        for t in title_vars:
            attempts.append((a, t))
    # No title-only fallback: we require an artist to avoid false positives

    seen: set = set()
    for a, t in attempts:
        key = (a, t)
        if key in seen:
            continue
        seen.add(key)
        logging.debug("  Trying: artist=%r title=%r", a, t)
        result = _search_once(a, t)
        if result:
            return result
    return None


def _lookup(endpoint: str, params: dict) -> Optional[dict]:
    """Generic throttled GET to a MusicBrainz lookup endpoint."""
    _throttle()
    try:
        resp = _session.get(f"{_MB_API}/{endpoint}",
                            params={**params, "fmt": "json"}, timeout=15)
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as exc:
        logging.debug("MusicBrainz lookup failed (%s): %s", endpoint, exc)
        return None


def fetch_genres(recording_id: str, rg_id: Optional[str] = None) -> list:
    """Return genre names sorted by vote count. Falls back to release-group."""
    def _extract(data: Optional[dict]) -> list:
        if not data:
            return []
        return [
            g["name"] for g in sorted(
                data.get("genres", []), key=lambda g: g.get("count", 0), reverse=True
            )
        ]

    genres = _extract(_lookup(f"recording/{recording_id}", {"inc": "genres"}))
    if not genres and rg_id:
        genres = _extract(_lookup(f"release-group/{rg_id}", {"inc": "genres"}))
    return genres


def fetch_label(release_id: str) -> Optional[str]:
    """Return the primary record label name for a release."""
    data = _lookup(f"release/{release_id}", {"inc": "labels"})
    if not data:
        return None
    for li in data.get("label-info", []):
        name = li.get("label", {}).get("name", "")
        if name and name != "[no label]":
            return name
    return None


def extract_tags(recording: dict) -> dict:
    """Build a flat tag dict from a MusicBrainz recording object."""
    tags: dict = {}

    tags["title"] = recording.get("title", "")

    # Artist from credit string
    credits = recording.get("artist-credit", [])
    if credits:
        tags["artist"] = "".join(
            (ac.get("name") or ac.get("artist", {}).get("name", ""))
            + ac.get("joinphrase", "")
            for ac in credits
        ).strip()

    release = _pick_release(recording.get("releases", []))
    if release:
        tags["album"] = release.get("title", "")
        date = release.get("date", "")
        if date:
            tags["year"] = date[:4]
        # Track number
        for medium in release.get("media", []):
            for track in medium.get("tracks", []):
                if track.get("recording", {}).get("id") == recording.get("id"):
                    tags["track"] = track.get("number", "")

    return {k: v for k, v in tags.items() if v}


# ---------------------------------------------------------------------------
# Per-file logic
# ---------------------------------------------------------------------------

def fetch_tags(path: Path) -> Optional[dict]:
    """Look up MusicBrainz tags for path. Returns dict or None if not found."""
    parsed = parse_filename(path)
    if parsed is None:
        logging.info("  Skipped (no 'Artist - Title' format)")
        return None
    artist, title = parsed

    logging.debug("  Querying: artist=%r title=%r", artist, title)
    recording = search_recording(artist, title)
    if not recording:
        return None

    tags = extract_tags(recording)

    # Reject if the returned artist doesn't match the filename artist
    meta_artist = tags.get("artist", "")
    if meta_artist and not _artist_match(artist, meta_artist):
        logging.debug("  Rejected: artist mismatch %r vs %r", artist, meta_artist)
        return None
    tags["_score"] = recording.get("score", 0)

    # Enrich with genres and label (1-2 extra API calls each)
    recording_id = recording.get("id")
    release = _pick_release(recording.get("releases", []))
    rg_id = release.get("release-group", {}).get("id") if release else None
    release_id = release.get("id") if release else None

    if recording_id:
        genres = fetch_genres(recording_id, rg_id)
        if genres:
            tags["genre"] = "; ".join(genres[:3])

    if release_id:
        label = fetch_label(release_id)
        if label:
            tags["label"] = label

    return tags


def write_tags(path: Path, tags: dict) -> None:
    """Write ID3 tags to MP3 (creates header if missing)."""
    try:
        id3 = ID3(str(path))
    except ID3NoHeaderError:
        id3 = ID3()

    mapping = {
        "title":  lambda v: TIT2(text=v),
        "artist": lambda v: TPE1(text=v),
        "album":  lambda v: TALB(text=v),
        "year":   lambda v: TDRC(text=v),
        "track":  lambda v: TRCK(text=str(v)),
        "genre":  lambda v: TCON(text=v),
        "label":  lambda v: TPUB(text=v),
    }
    frame_ids = {
        "title": "TIT2", "artist": "TPE1", "album": "TALB",
        "year": "TDRC", "track": "TRCK", "genre": "TCON", "label": "TPUB",
    }
    for key, make_frame in mapping.items():
        if key in tags:
            id3[frame_ids[key]] = make_frame(tags[key])
    # Mirror TPE1 → TPE2 (album artist)
    if "artist" in tags:
        id3["TPE2"] = TPE2(text=tags["artist"])

    id3.save(str(path))


_META_TAG_DESC = "metaV1"


def _is_meta_tagged(path: Path) -> bool:
    try:
        from mutagen.id3 import ID3
        tags = ID3(str(path))
        return any(f.desc == _META_TAG_DESC for f in tags.getall("TXXX"))
    except Exception:
        return False


def _mark_meta_tagged(path: Path) -> None:
    try:
        from mutagen.id3 import ID3, TXXX
        tags = ID3(str(path))
        tags.add(TXXX(encoding=3, desc=_META_TAG_DESC, text=["1"]))
        tags.save(v2_version=3)
    except Exception:
        pass


def process_file(path: Path, dry_run: bool) -> bool:
    """Fetch and print tags for one file. Writes unless dry_run=True.
    Returns True if a match was found."""
    if not dry_run and _is_meta_tagged(path):
        logging.info("  Already tagged, skipping.")
        return True

    tags = fetch_tags(path)
    if tags is None:
        logging.info("  Not found")
        return False

    score = tags.pop("_score", 0)
    print(f"  score={score}")
    for k, v in tags.items():
        print(f"    {k:<10}: {v}")

    if dry_run:
        logging.info("  [dry run] Tags not written.")
    else:
        write_tags(path, tags)
        _mark_meta_tagged(path)
        logging.info("  Tags written.")

    return True


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(
        description="Fetch MusicBrainz metadata and tag MP3 files."
    )
    ap.add_argument("paths", nargs="+", help="MP3 file(s) or folder(s)")
    ap.add_argument("--dry-run", action="store_true",
                    help="Print tags only, do not write to files")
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
                         if "source" not in f.parts)
        else:
            logging.error("Not an MP3 file or directory: %s", p)

    if not files:
        logging.error("No MP3 files found.")
        return 2

    total = len(files)
    mode = "DRY RUN" if args.dry_run else "WRITE"
    logging.info("Found %d MP3 file%s [%s]", total, "s" if total != 1 else "", mode)

    found = not_found = 0
    for idx, f in enumerate(files, 1):
        logging.info("[%d/%d] %s", idx, total, f.name)
        if process_file(f, args.dry_run):
            found += 1
        else:
            not_found += 1

    print(f"\nDone: {found} found, {not_found} not found, {total} total")
    return 0


if __name__ == "__main__":
    sys.exit(main())
