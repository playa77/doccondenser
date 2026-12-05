"""Tests for the YouTube transcript fetcher (port of yttget.py logic).

No network: the ``youtube_transcript_api`` boundary is faked per test and all
sleeps are no-ops. Politeness constants are pinned against yttget.py.
"""

import io
import json
import threading
from pathlib import Path

import pytest
from youtube_transcript_api import NoTranscriptFound, RequestBlocked

from doccondenser.domain.errors import CancelledError, TranscriptFetchError
from doccondenser.youtube import fetcher
from doccondenser.youtube.fetcher import (
    MIN_GAP_SECONDS,
    RETRY_WAITS,
    TITLE_GAP_SECONDS,
    filename_for,
    fetch_transcript,
    join_captions,
    polite_pause,
    video_id_from,
)

VID = "dQw4w9WgXcQ"  # 11 chars, valid shape


# -- fakes -------------------------------------------------------------------

class FakeSeg:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeTranscript:
    def __init__(self, lines, *, is_generated=False, language_code="en") -> None:
        self._lines = list(lines)
        self.is_generated = is_generated
        self.language_code = language_code

    def __iter__(self):
        return iter(FakeSeg(text) for text in self._lines)


class FakeTrack:
    def __init__(self, transcript, *, is_generated=False) -> None:
        self._transcript = transcript
        self.is_generated = is_generated

    def fetch(self):
        return self._transcript


class FakeListing:
    def __init__(self, tracks) -> None:
        self._tracks = list(tracks)

    def __iter__(self):
        return iter(self._tracks)


def make_api_factory(calls, fetch_result=None, fetch_exc=None, listing=None):
    """Factory standing in for YouTubeTranscriptApi at the library boundary."""

    class _FakeApi:
        def __init__(self, http_client=None) -> None:
            # A browser-like session must be injected (never python-requests UA).
            assert http_client is not None
            self.http_client = http_client

        def fetch(self, video_id, languages=None):
            calls.append("captions")
            if fetch_exc is not None:
                raise fetch_exc
            return fetch_result

        def list(self, video_id):
            calls.append("list")
            return listing

    return _FakeApi


def patch_api(monkeypatch, api_cls) -> None:
    import youtube_transcript_api as yta

    monkeypatch.setattr(yta, "YouTubeTranscriptApi", api_cls)


def no_waits(monkeypatch):
    """No politeness gap, no real sleeps; fetch_title stubbed by each test."""
    monkeypatch.setattr(fetcher, "polite_pause", lambda *a, **k: None)
    monkeypatch.setattr(fetcher.time, "sleep", lambda *_: None)


def patch_title(monkeypatch, calls, title="Test Video"):
    def fake_title(video_id):
        calls.append("title")
        return title

    monkeypatch.setattr(fetcher, "fetch_title", fake_title)


# -- politeness constants (pinned against yttget.py) --------------------------

def test_politeness_constants_match_yttget():
    assert MIN_GAP_SECONDS == 2.0
    assert TITLE_GAP_SECONDS == 1.0
    assert RETRY_WAITS == (10, 30)


def test_polite_pause_writes_shared_stamp(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    polite_pause()
    stamp = tmp_path / "yttget" / "last-request"
    assert stamp.is_file()
    assert float(stamp.read_text().strip()) > 0


# -- video id + filename ------------------------------------------------------

@pytest.mark.parametrize(
    "value",
    [
        VID,
        f"https://www.youtube.com/watch?v={VID}&t=42s",
        f"https://youtu.be/{VID}",
        f"https://www.youtube.com/shorts/{VID}",
        f"https://www.youtube.com/embed/{VID}",
        f"https://www.youtube.com/live/{VID}",
    ],
)
def test_video_id_from_variants(value):
    assert video_id_from(value) == VID


def test_video_id_from_rejects_garbage():
    with pytest.raises(TranscriptFetchError, match="could not find a video id"):
        video_id_from("not a url")


def test_filename_for_sanitizes_like_yttget():
    assert filename_for('My: Video/Title?"*', VID) == "My Video Title"


def test_filename_for_falls_back_to_video_id():
    assert filename_for("   ", VID) == VID


# -- caption joining ----------------------------------------------------------

class TestJoinCaptions:
    def test_generated_dedupes_repeats_and_rolling_overlap(self):
        segments = [
            FakeSeg("one two three four five."),
            FakeSeg("one two three four five."),  # identical repeat → dropped
            FakeSeg("three four five. six seven"),  # rolling overlap → "six seven"
        ]
        paragraphs = join_captions(segments, generated=True)
        assert paragraphs == ["one two three four five. six seven"]

    def _segments_of(self, words, per=10):
        return [
            FakeSeg(" ".join(words[i : i + per]))
            for i in range(0, len(words), per)
        ]

    def test_generated_breaks_paragraph_at_sentence_after_100_words(self):
        words = [f"w{i}." if i == 99 else f"w{i}" for i in range(120)]
        paragraphs = join_captions(self._segments_of(words), generated=True)
        assert len(paragraphs) == 2
        assert len(paragraphs[0].split()) == 100
        assert len(paragraphs[1].split()) == 20

    def test_generated_hard_limit_breaks_without_sentence_end(self):
        words = [f"w{i}" for i in range(150)]  # no punctuation at all
        paragraphs = join_captions(self._segments_of(words), generated=True)
        assert len(paragraphs) == 2
        assert len(paragraphs[0].split()) == 140  # PARAGRAPH_WORDS + PARAGRAPH_SLACK

    def test_manual_keeps_repeats_intact(self):
        segments = [FakeSeg("hello there."), FakeSeg("hello there.")]
        assert join_captions(segments, generated=False) == [
            "hello there. hello there."
        ]

    def test_manual_no_overlap_trimming(self):
        segments = [FakeSeg("a b"), FakeSeg("b c")]
        assert join_captions(segments, generated=False) == ["a b b c"]


# -- title lookup --------------------------------------------------------------

def test_fetch_title_uses_oembed(monkeypatch):
    class FakeResp:
        def __enter__(self):
            return io.BytesIO(json.dumps({"title": "Real Title"}).encode())

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(
        fetcher.urllib.request, "urlopen", lambda req, timeout: FakeResp()
    )
    assert fetcher.fetch_title(VID) == "Real Title"


def test_fetch_title_tolerates_oembed_failure(monkeypatch):
    def boom(req, timeout):
        raise OSError("network down")

    monkeypatch.setattr(fetcher.urllib.request, "urlopen", boom)
    assert fetcher.fetch_title(VID) == ""


# -- fetch flow ----------------------------------------------------------------

def test_fetch_success_returns_result(monkeypatch, tmp_path):
    no_waits(monkeypatch)
    calls = []
    patch_title(monkeypatch, calls, "Test Video")
    patch_api(
        monkeypatch,
        make_api_factory(
            calls, fetch_result=FakeTranscript(["hello world.", "more words"])
        ),
    )

    result = fetch_transcript(f"https://youtu.be/{VID}", folder=tmp_path)

    assert result.video_id == VID
    assert result.title == "Test Video"
    assert result.text == "hello world. more words\n"
    assert result.language_code == "en"
    assert result.generated is False
    assert result.reused is False
    # Title first: the reuse check needs the stem before any caption request.
    assert calls == ["title", "captions"]
    assert not list(tmp_path.iterdir())  # the fetcher itself never writes


def test_reuses_existing_transcript_txt(monkeypatch, tmp_path):
    no_waits(monkeypatch)
    (tmp_path / "Test Video.txt").write_text("cached transcript text\n", encoding="utf-8")
    calls = []
    patch_title(monkeypatch, calls, "Test Video")
    patch_api(monkeypatch, make_api_factory(calls, fetch_result=FakeTranscript(["never fetched"])))

    result = fetch_transcript(VID, folder=tmp_path)

    assert result.reused is True
    assert result.text == "cached transcript text\n"
    assert calls == ["title"]  # caption request skipped entirely


def test_title_failure_falls_back_to_video_id_as_stem(monkeypatch, tmp_path):
    no_waits(monkeypatch)
    calls = []
    patch_title(monkeypatch, calls, "")  # oEmbed down / blocked
    patch_api(monkeypatch, make_api_factory(calls, fetch_result=FakeTranscript(["words here."])))

    result = fetch_transcript(VID, folder=tmp_path)

    assert result.title == ""
    assert result.text == "words here.\n"  # stem would be the video id (worker's job)


def test_empty_transcript_raises(monkeypatch, tmp_path):
    no_waits(monkeypatch)
    calls = []
    patch_title(monkeypatch, calls)
    patch_api(monkeypatch, make_api_factory(calls, fetch_result=FakeTranscript([""])))
    with pytest.raises(TranscriptFetchError, match="came back empty"):
        fetch_transcript(VID, folder=tmp_path)


def test_language_fallback_prefers_manual_track(monkeypatch, tmp_path):
    no_waits(monkeypatch)
    calls = []
    patch_title(monkeypatch, calls)
    manual = FakeTranscript(["real line"], is_generated=False, language_code="de")
    listing = FakeListing(
        [
            FakeTrack(FakeTranscript(["auto junk"]), is_generated=True),
            FakeTrack(manual),
        ]
    )

    class _ExcApi:
        def __init__(self, http_client=None) -> None:
            assert http_client is not None

        def fetch(self, video_id, languages=None):
            calls.append("captions")
            raise NoTranscriptFound(video_id, languages or [], listing)

        def list(self, video_id):
            calls.append("list")
            return listing

    patch_api(monkeypatch, _ExcApi)

    result = fetch_transcript(VID, folder=tmp_path)

    assert result.language_code == "de"
    assert result.generated is False
    assert result.text == "real line\n"
    assert "captions" in calls and "list" in calls


# -- throttling ----------------------------------------------------------------

def test_backoff_bounded_three_attempts(monkeypatch, tmp_path):
    no_waits(monkeypatch)
    calls = []
    throttles = []

    def on_throttle(wait, retry_index, total_attempts):
        throttles.append((wait, retry_index, total_attempts))

    patch_title(monkeypatch, calls)
    patch_api(monkeypatch, make_api_factory(calls, fetch_exc=RequestBlocked(VID)))

    with pytest.raises(TranscriptFetchError) as excinfo:
        fetch_transcript(VID, folder=tmp_path, on_throttle=on_throttle)

    assert throttles == [(10, 1, 3), (30, 2, 3)]
    assert calls.count("captions") == 3  # bounded: attempt, retry, retry — never a loop
    assert "bot-check" in str(excinfo.value)


def test_friendly_error_for_disabled_captions(monkeypatch, tmp_path):
    from youtube_transcript_api import TranscriptsDisabled

    no_waits(monkeypatch)
    calls = []
    patch_title(monkeypatch, calls)
    patch_api(
        monkeypatch, make_api_factory(calls, fetch_exc=TranscriptsDisabled(VID))
    )
    with pytest.raises(TranscriptFetchError, match="captions are disabled"):
        fetch_transcript(VID, folder=tmp_path)


def test_cancel_during_backoff_wait(monkeypatch, tmp_path):
    no_waits(monkeypatch)
    calls = []
    cancel = threading.Event()

    class _CancelMidThrottle:
        def __init__(self, http_client=None) -> None:
            assert http_client is not None

        def fetch(self, video_id, languages=None):
            calls.append("captions")
            cancel.set()  # the user hit Cancel while YouTube throttled us
            raise RequestBlocked(VID)

    patch_title(monkeypatch, calls)
    patch_api(monkeypatch, _CancelMidThrottle)

    with pytest.raises(CancelledError):
        fetch_transcript(VID, folder=tmp_path, cancel_event=cancel)

    assert calls.count("captions") == 1  # cancelled before the first retry sleep
