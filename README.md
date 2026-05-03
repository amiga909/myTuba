# yt_download — DJ Audio Toolkit

A collection of Python scripts for downloading YouTube audio, normalizing loudness, detecting BPM, fetching metadata, and syncing with Rekordbox. Designed for DJ use.

---

## Requirements

```
pip install yt-dlp mutagen requests essentia pyrekordbox
brew install ffmpeg id3v2   # macOS
```

Python 3.9+, macOS.

---

## Scripts

### `playlist.py` — Extract a YouTube playlist to JSON

Fetches all video IDs and titles from a YouTube playlist. Skips deleted, private, or unavailable videos. Outputs a JSON file consumed by `ytdl.py`.

```bash
# Extract playlist to playlist.json
python playlist.py "https://www.youtube.com/playlist?list=PLxxx" -o playlist.json

# Custom output file
python playlist.py "https://www.youtube.com/playlist?list=PLxxx" -o my_set.json
```

**Output format** (`playlist.json`):

```json
[
  {
    "name": "Artist - Track Title",
    "urls": ["https://www.youtube.com/watch?v=..."]
  }
]
```

---

### `ytdl.py` — Download YouTube audio as MP3

Downloads audio in the best available format (prefers ~160k Opus, falls back through AAC). Skips previously downloaded URLs via a SQLite database. Saves originals to `source/`, normalizes loudness inline, and replaces existing files only if the new version is larger.

**Format priority:** fmt 251 (audio-only ~160k Opus) → HLS AAC → progressive mp4.

```bash
# Download from a playlist JSON
python ytdl.py -i playlist.json

# Download single URLs
python ytdl.py "https://www.youtube.com/watch?v=abc123"

# Custom output directory
python ytdl.py -i playlist.json -o /Volumes/USB/mp3

# Allow poor quality formats (fmt 18 etc.)
python ytdl.py -i playlist.json --allow-poor

# Pass browser cookies if YouTube blocks headless access
python ytdl.py -i playlist.json --cookies-from-browser safari

# Verbose mode (shows yt-dlp debug output)
python ytdl.py -i playlist.json -v
```

**What it does per track:**

1. Inspects available formats via yt-dlp (`android_vr` + `web_safari` clients)
2. Downloads best format and converts to MP3
3. Copies raw file to `source/`
4. Normalizes loudness to –6 LUFS (EBU R128 two-pass ffmpeg)
5. Moves final MP3 to output directory
6. Records in `mp3/downloads.db` to skip on re-runs

---

### `normalize.py` — EBU R128 loudness normalization

Two-pass ffmpeg `loudnorm` filter. Target: **–6 LUFS / –1 dBTP**, tolerance ±1.5 LU. Writes normalized files to a `<dir>-normalized/` sibling folder. Originals are never modified.

```bash
# Normalize a directory (output: mp3-normalized/)
python normalize.py mp3/

# Multiple directories in one run (shared progress counter)
python normalize.py _chill+liquid/ _hard/ _techno-ish.neuro/

# Measure only, no output written
python normalize.py mp3/ --dry-run

# Custom target loudness
python normalize.py mp3/ --target -9.0

# Verbose (shows LUFS measurements per file)
python normalize.py mp3/ -v
```

Also importable:

```python
import normalize as norm
norm.normalize_file(src_path, dst_path)           # returns True if normalized
norm.normalize_file(src_path, dst_path, target_lufs=-9.0)
```

---

### `bpm.py` — BPM detection and tagging

Detects BPM using Essentia's `RhythmExtractor2013 (multifeature)`. Writes the `TBPM` ID3 tag and appends the BPM to the filename. Skips files that already have a `TBPM` tag. Auto-corrects half/double-tempo values to stay within 110–200 BPM.

```bash
# Process a directory (recursive)
python bpm.py mp3/

# Process a single file
python bpm.py "mp3/Artist - Track [ytid].mp3"

# Detect only, no rename or tag written
python bpm.py mp3/ --dry-run

# Verbose
python bpm.py mp3/ -v
```

**Before:** `Artist - Track [ytid].mp3`  
**After:** `Artist - Track [ytid] 174.0bpm.mp3` + TBPM tag set to `174`

---

### `metafetcher.py` — MusicBrainz metadata tagging

Searches MusicBrainz for each MP3 by its filename (`Artist - Title` format). If a confident match is found and the returned artist is close enough to the filename artist, writes ID3 tags to the file.

**Tags written:** `TIT2` (title), `TPE1/TPE2` (artist/album artist), `TALB` (album), `TDRC` (year), `TRCK` (track number), `TCON` (genre), `TPUB` (label).

**Skips files** that don't have an `Artist - Title` separator in the filename (e.g. `SomeMix [ytid].mp3`).

```bash
# Tag a single file (writes tags immediately)
python metafetcher.py "mp3/BCee - Endlessly Unlimited (LSB Remix) [ytid].mp3"

# Tag all MP3s in a folder (recursive)
python metafetcher.py mp3/

# Multiple folders
python metafetcher.py _chill+liquid/ _hard/

# Preview only, no tags written
python metafetcher.py --dry-run mp3/

# Verbose (shows MusicBrainz search attempts)
python metafetcher.py -v mp3/
```

**Example output:**

```
[14/900] BCee & Charlotte Haining - Endlessly Unlimited (LSB Remix) [ytid].mp3
  score=100
    title     : Endlessly Unlimited (LSB remix)
    artist    : BCee & Charlotte Haining
    album     : Life as We Knew It
    year      : 2021
    genre     : drum and bass; liquid funk
    label     : Spearhead Records
  Tags written.
```

Requires `pip install requests mutagen`. Respects MusicBrainz rate limit (1 req/s).

---

### `pyrekordbox.py` — Import Rekordbox BPM values into MP3 tags

Reads a `rekordbox.xml` export and writes `TBPM` tags to matching MP3 files using the `id3v2` CLI tool. Useful for syncing Rekordbox-analysed BPM back to files on disk.

```bash
# Dry run (prints commands, no writes)
python pyrekordbox.py /Volumes/USB/rekordbox.xml /Volumes/USB --dry-run

# Write TBPM tags to all MP3s referenced in the XML
python pyrekordbox.py /Volumes/USB/rekordbox.xml /Volumes/USB

# Limit to first N files (for testing)
python pyrekordbox.py rekordbox.xml --limit 10

# Scope to a specific folder
python pyrekordbox.py rekordbox.xml /Volumes/USB/DnB
```

Requires `brew install id3v2` and `pip install pyrekordbox`.

---

### `yt.py` — YouTube download module (internal)

Not run directly. Imported by `ytdl.py`. Contains:

- `FORMAT_PRIORITY` — ordered list of preferred format IDs
- `FORMAT_INFO` — quality metadata per format
- `PLAYER_CLIENTS = ["android_vr", "web_safari"]` — expose fmt 251 without PO tokens
- `inspect_url(url)` → `(format_id, format_info)`
- `download_mp3(url, fmt_id, quality, out_template, ...)`

---

## Typical Workflow

```bash
# 1. Extract playlist
python playlist.py "https://www.youtube.com/playlist?list=PLxxx" -o playlist.json

# 2. Download + normalize
python ytdl.py -i playlist.json -o mp3/

# 3. Detect BPM
python bpm.py mp3/

# 4. Fetch MusicBrainz metadata
python metafetcher.py mp3/

# 5. (Optional) Extra normalization pass on specific folders
python normalize.py mp3/ --target -6.0
```

## File Layout

```
mp3/                   final MP3s (normalized, BPM-tagged, metadata-tagged)
mp3/downloads.db       SQLite skip list
source/                raw pre-normalization copies
<dir>-normalized/      output from standalone normalize.py runs
```
