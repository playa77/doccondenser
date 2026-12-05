"""YouTube transcript fetching — a port of Dan's yttget.py logic.

Same netizen etiquette as the CLI (docs/superpowers/specs/
2026-12-05-youtube-transcript-source-design.md): browser-like User-Agent and
Accept headers, two lightweight requests per run, a politeness gap kept in a
stamp file SHARED with the CLI at ``$XDG_CACHE_HOME/yttget/last-request``, and
bounded backoff on throttling — never a retry loop.

Flow differs from yttget.py in one deliberate way (spec §Ordering): the
oEmbed title lookup comes FIRST so an existing ``<title>.txt`` transcript in
the target folder can be reused and the caption request skipped entirely.
"""

from __future__ import annotations

import html
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Callable

from doccondenser.domain.errors import CancelledError, TranscriptFetchError

TITLE_MAX = 64
PARAGRAPH_WORDS = 100
PARAGRAPH_SLACK = 40
MIN_GAP_SECONDS = 2.0
TITLE_GAP_SECONDS = 1.0  # breathing room between the title and transcript calls
RETRY_WAITS = (10, 30)  # bounded backoff before attempt 2 and 3; never a loop
ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# Match the Chrome actually installed here; refresh the version when it updates.
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/156.0.8078.47 Safari/537.36"
)

_ERROR_HINTS = {
    "TranscriptsDisabled": "captions are disabled for this video",
    "NoTranscriptFound": "no caption track available",
    "VideoUnavailable": "video is unavailable or private",
    "AgeRestricted": "age-restricted video; needs signed-in cookies",
    "RequestBlocked": "YouTube served a bot-check page instead of the caption "
    "list - wait, do not retry in a loop",
    "IpBlocked": "the /api/timedtext endpoint is rate-limiting this IP (429) - "
    "temporary, usually clears within an hour; do not retry in a loop",
    "PoTokenRequired": "YouTube wants a proof-of-origin token for this video",
}


@dataclass(frozen=True)
class TranscriptResult:
    video_id: str
    title: str  # "" when the oEmbed lookup failed
    text: str  # clean, timestamp-free transcript paragraphs
    language_code: str
    generated: bool  # auto-captions (True) or author-written track (False)
    reused: bool = False  # text came from an existing <stem>.txt, not the net


def video_id_from(value: str) -> str:
    """Extract the 11-character video id; raise TranscriptFetchError otherwise."""
    value = value.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", value):
        return value
    url = value if "://" in value else "https://" + value
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    if qs.get("v"):
        candidate = qs["v"][0]
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate):
            return candidate
    m = re.search(r"/(?:shorts|embed|live|v|e)/([A-Za-z0-9_-]{11})", parsed.path)
    if m:
        return m.group(1)
    if (parsed.hostname or "").lower().endswith("youtu.be"):
        m = re.match(r"/([A-Za-z0-9_-]{11})", parsed.path)
        if m:
            return m.group(1)
    raise TranscriptFetchError(f"could not find a video id in: {value}")


def fetch_title(video_id: str) -> str:
    """Single oEmbed call - no auth, no bot check, tiny response."""
    query = urllib.parse.urlencode(
        {"url": f"https://www.youtube.com/watch?v={video_id}", "format": "json"}
    )
    req = urllib.request.Request(
        f"https://www.youtube.com/oembed?{query}",
        headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return (json_load(resp).get("title") or "").strip()
    except Exception:
        return ""


def json_load(resp):
    import json

    return json.load(resp)


def filename_for(title: str, video_id: str) -> str:
    """Filename stem (no extension) built from the video title."""
    name = unicodedata.normalize("NFKC", title)
    name = ILLEGAL.sub(" ", name)
    name = re.sub(r"\s+", " ", name).strip()
    name = name[:TITLE_MAX].strip(" .-_")
    return name or video_id


def http_session():
    """Browser-like session: the library otherwise sends python-requests' UA."""
    from requests import Session

    session = Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
    )
    return session


def _cancellable_sleep(seconds: float, cancel_event: Event | None) -> None:
    """Sleep that honors cooperative cancel in ≤0.25s slices."""
    if cancel_event is None:
        time.sleep(seconds)
        return
    deadline = time.monotonic() + seconds
    while True:
        if cancel_event.is_set():
            raise CancelledError("Cancelled during wait.")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.25, remaining))


def polite_pause(
    min_gap: float = MIN_GAP_SECONDS, cancel_event: Event | None = None
) -> None:
    """Keep consecutive runs (this app AND the yttget CLI) min_gap seconds apart."""
    stamp = (
        Path(_xdg_cache_home()) / "yttget" / "last-request"
    )
    try:
        elapsed = time.time() - float(stamp.read_text().strip())
    except (OSError, ValueError):
        elapsed = min_gap
    if elapsed < min_gap:
        _cancellable_sleep(min_gap - elapsed, cancel_event)
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(f"{time.time():.0f}")
    except OSError:
        pass


def _xdg_cache_home() -> str:
    import os

    return os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")


def fetch_segments(video_id: str, languages: list[str] | None):
    from youtube_transcript_api import NoTranscriptFound, YouTubeTranscriptApi

    api = YouTubeTranscriptApi(http_client=http_session())
    try:
        return api.fetch(video_id, languages=languages or ["en"])
    except NoTranscriptFound:
        # non-English video, or different language codes than requested
        listing = api.list(video_id)
        chosen = next((t for t in listing if not t.is_generated), None)
        if chosen is None:
            chosen = next(iter(listing), None)
        if chosen is None:
            raise
        return chosen.fetch()


def fetch_with_backoff(
    video_id: str,
    languages: list[str] | None,
    cancel_event: Event | None = None,
    on_throttle: Callable[[float, int, int], None] | None = None,
):
    """One fetch, retried at most twice with growing waits on throttling."""
    from youtube_transcript_api import IpBlocked, RequestBlocked

    attempts = len(RETRY_WAITS) + 1
    for attempt in range(attempts):
        try:
            return fetch_segments(video_id, languages)
        except (IpBlocked, RequestBlocked):
            if attempt == attempts - 1:
                raise
            wait = RETRY_WAITS[attempt]
            if on_throttle is not None:
                on_throttle(wait, attempt + 1, attempts)
            _cancellable_sleep(wait, cancel_event)


def snippet_words(seg) -> list[str]:
    text = html.unescape(html.unescape(seg.text)).replace("\n", " ")
    return re.sub(r"\s+", " ", text).strip().split()


def join_captions(segments, generated: bool) -> list[str]:
    """Return paragraphs. Auto-captions roll over themselves, so drop the repeats;
    manual captions are authored per line and are left intact."""
    paras: list[str] = []
    current: list[str] = []
    words: list[str] = []
    prev = ""

    for seg in segments:
        new = snippet_words(seg)
        if not new:
            continue
        if generated:
            text = " ".join(new)
            if text == prev:  # identical consecutive caption
                prev = text
                continue
            prev = text
            limit = min(len(words), len(new), 20)
            for k in range(limit, 0, -1):
                if words[-k:] == new[:k]:  # rolling tail/head overlap
                    new = new[k:]
                    break
            if not new:
                continue

        words.extend(new)
        current.extend(new)
        ended = new[-1].rstrip("\"')]").endswith((".", "!", "?"))
        if len(current) >= PARAGRAPH_WORDS and ended:
            paras.append(" ".join(current))
            current = []
        elif len(current) >= PARAGRAPH_WORDS + PARAGRAPH_SLACK:
            paras.append(" ".join(current))
            current = []

    if current:
        paras.append(" ".join(current))
    return paras


def _friendly_fetch_error(exc: Exception) -> TranscriptFetchError:
    name = type(exc).__name__
    msg = str(exc).splitlines()[0][:300]
    hint = _ERROR_HINTS.get(name, "could not fetch transcript")
    return TranscriptFetchError(f"{hint} [{name}: {msg}]")


def _read_cached_transcript(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="latin-1")


def fetch_transcript(
    url_or_id: str,
    *,
    language: str = "en",
    cancel_event: Event | None = None,
    folder: Path | None = None,
    on_throttle: Callable[[float, int, int], None] | None = None,
) -> TranscriptResult:
    """Fetch a video's transcript politely; reuse an existing cached ``.txt``.

    Raises :class:`TranscriptFetchError` for anything the user can act on
    (disabled captions, bot-check, empty transcript, bad URL) and
    :class:`CancelledError` when ``cancel_event`` fires during a wait.
    """
    polite_pause(MIN_GAP_SECONDS, cancel_event)
    video_id = video_id_from(url_or_id)

    # Title FIRST (yttget.py does captions first): the reuse check needs the
    # stem, and a cache hit skips the caption request entirely.
    title = fetch_title(video_id)
    if folder is not None:
        stem = filename_for(title, video_id)
        existing = Path(folder) / f"{stem}.txt"
        if existing.is_file():
            text = _read_cached_transcript(existing)
            if text.strip():
                return TranscriptResult(
                    video_id=video_id,
                    title=title,
                    text=text,
                    language_code="?",
                    generated=False,
                    reused=True,
                )

    _cancellable_sleep(TITLE_GAP_SECONDS, cancel_event)
    try:
        fetched = fetch_with_backoff(
            video_id, [language] if language else None, cancel_event, on_throttle
        )
    except CancelledError:
        raise
    except Exception as exc:  # keep YouTube's own error text, it is informative
        raise _friendly_fetch_error(exc) from exc

    generated = bool(getattr(fetched, "is_generated", False))
    paras = join_captions(fetched, generated)
    text = "\n\n".join(paras).strip() + "\n" if paras else ""
    if not text.strip():
        raise TranscriptFetchError("transcript came back empty")
    return TranscriptResult(
        video_id=video_id,
        title=title,
        text=text,
        language_code=str(getattr(fetched, "language_code", "?")),
        generated=generated,
    )
