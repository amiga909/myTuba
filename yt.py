"""YouTube inspection and download helpers (yt-dlp wrapper).

This module is intentionally separate from the main script so it can be
debugged or swapped out independently when YouTube changes its API.

Player clients: android_vr + web_safari
  - android_vr exposes audio-only DASH streams (fmt 251 ~160k opus) without PO tokens.
  - web_safari provides fallback formats when android_vr is insufficient.
  - If YouTube blocks headless access, pass --cookies-from-browser safari.
"""

import logging
import yt_dlp


# Format priority: yt-dlp picks the first ID that is actually available.
# Prefer audio-only DASH opus streams (251/250/249) over muxed HLS (96-93)
# over the old progressive mp4 (18).
#
#  251: ~160k opus  audio-only DASH  (best)
#  250: ~ 70k opus  audio-only DASH
#  249: ~ 50k opus  audio-only DASH
#   96: ~128k AAC   HLS muxed (video+audio)
#   95: ~128k AAC   HLS muxed
#   94: ~ 96k AAC   HLS muxed
#   93: ~ 96k AAC   HLS muxed (HE-AAC at low res)
#   18:   44k AAC   progressive mp4  (worst)
FORMAT_PRIORITY = "251/96/95/250/94/93/249/18"

# (quality_label, mp3_vbr_quality, acceptable, description)
FORMAT_INFO = {
    "251": ("excellent",  "0", True,  "audio-only ~160k Opus"),
    "250": ("decent",     "4", True,  "audio-only ~70k Opus"),
    "249": ("borderline", "6", True,  "audio-only ~50k Opus"),
    "96":  ("good",       "2", True,  "HLS ~128k AAC-LC"),
    "95":  ("good",       "2", True,  "HLS ~128k AAC-LC"),
    "94":  ("decent",     "3", True,  "HLS ~96k AAC-LC"),
    "93":  ("decent",     "4", True,  "HLS ~96k AAC (HE at low res)"),
    "18":  ("poor",       "7", False, "muxed 44k AAC-LC"),
}

PLAYER_CLIENTS = ["android_vr", "web_safari"]

_NOISE = (
    "Deprecated",
    "SABR streaming",
    "PO Token",
    "NotOpenSSL",
    "Sign in to confirm",
    "Signature solving failed",
    "n challenge solving failed",
    "challenge solver script",
)


class _Log:
    """Route yt-dlp log output to Python logging, suppressing operational noise."""
    def debug(self, m):
        logging.debug("yt-dlp: %s", m)

    def info(self, m):
        logging.debug("yt-dlp: %s", m)

    def warning(self, m):
        if any(n in m for n in _NOISE):
            logging.debug("yt-dlp: %s", m)
        else:
            logging.warning("yt-dlp: %s", m)

    def error(self, m):
        if any(n in m for n in _NOISE):
            logging.warning("yt-dlp: %s", m)
        else:
            logging.error("yt-dlp: %s", m)


def _opts(quiet=True, cookies_browser=None):
    o = {
        "quiet": quiet,
        "no_warnings": quiet,
        "noplaylist": True,
        "extractor_args": {"youtube": {"player_client": PLAYER_CLIENTS}},
        "logger": _Log(),
    }
    if cookies_browser:
        o["cookiesfrombrowser"] = (cookies_browser,)
    return o


def inspect_url(url, cookies_browser=None):
    """Inspect a YouTube URL and return (format_id, format_info_tuple).

    Returns (None, None) if no usable format is found or an error occurs.
    format_info_tuple is (quality_label, mp3_vbr_quality, acceptable, description).
    """
    try:
        with yt_dlp.YoutubeDL(_opts(cookies_browser=cookies_browser)) as ydl:
            info = ydl.extract_info(url, download=False)
        available = {str(f["format_id"]) for f in info.get("formats", [])}
        for fid in FORMAT_PRIORITY.split("/"):
            if fid in available:
                return fid, FORMAT_INFO.get(fid, ("unknown", "5", False, "unknown format"))
    except Exception as e:
        logging.error("Inspect failed for %s: %s", url, e)
    return None, None


def download_mp3(url, fmt_id, mp3_quality, out_template, verbose=False, cookies_browser=None):
    """Download url using fmt_id and convert to mp3.

    out_template should be a yt-dlp output template string, e.g.
    '/tmp/xyz/%(title)s [%(id)s].%(ext)s'.
    Raises yt_dlp.utils.DownloadError on failure.
    """
    opts = {
        **_opts(quiet=not verbose, cookies_browser=cookies_browser),
        "format": fmt_id,
        "outtmpl": out_template,
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": mp3_quality,
        }],
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
