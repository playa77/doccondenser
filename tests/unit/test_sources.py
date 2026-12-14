"""SourceMaterial, adapters, and output policies (design §2.1; v1.3 intermediates)."""

import threading
from datetime import date

from doccondenser.domain.models import (
    ExtractionResult,
    LengthTarget,
    SourceKind,
    SourceMaterial,
)
from doccondenser.files.writer import OutputWriter
from doccondenser.sources.adapters import FileSource, PasteSource
from doccondenser.sources.policies import DailyPolicy, FilePolicy, StemPolicy
from doccondenser.text.word_counter import VisibleWordCounter

CANCEL = threading.Event()


class FakeExtractor:
    def __init__(self, text="extracted words", words=42):
        self._text = text
        self._words = words

    def extract(self, path):
        return ExtractionResult(self._text, self._words)


class ExplodingExtractor:
    def extract(self, path):
        raise AssertionError("extraction must not run when the intermediate is fresh")


def make_material(kind=SourceKind.FILE, name="book", text="text", words=10, tmp_path=None):
    local = tmp_path / f"{name}.txt" if tmp_path is not None else None
    return SourceMaterial(
        kind=kind, display_name=name, local_path=local,
        plain_text=text, visible_words=words,
    )


class TestFileSource:
    def test_materializes_via_extractor_to_intermediate(self, tmp_path):
        source = tmp_path / "book.epub"
        source.write_text("raw bytes-ish", "utf-8")
        adapter = FileSource(
            FakeExtractor("chapter words", 2), source, tmp_path, OutputWriter()
        )
        material = adapter.materialize(CANCEL)

        assert material.kind is SourceKind.FILE
        assert material.display_name == "book"
        assert material.local_path == tmp_path / "book.source.md"
        assert material.plain_text == "chapter words"
        assert material.visible_words == 2

        content = (tmp_path / "book.source.md").read_text("utf-8")
        assert content.startswith("---\nsource_kind: file\n")
        assert f"origin: {source}" in content
        assert "words: 2" in content
        assert content.endswith("chapter words")

        assert source.read_text("utf-8") == "raw bytes-ish"  # original untouched
        assert not (tmp_path / "book.txt").exists()  # the original IS the raw source

    def test_reuses_existing_intermediate_without_reextracting(self, tmp_path):
        source = tmp_path / "book.epub"
        source.write_text("raw bytes-ish", "utf-8")
        adapter = FileSource(
            FakeExtractor("chapter words", 2), source, tmp_path, OutputWriter()
        )
        first = adapter.materialize(CANCEL)
        dest = tmp_path / "book.source.md"
        stamp = dest.stat().st_mtime_ns

        # A later run: the intermediate is fresh, so extraction never happens.
        strict = FileSource(ExplodingExtractor(), source, tmp_path, OutputWriter())
        second = strict.materialize(CANCEL)

        assert second.local_path == dest
        assert second.plain_text == first.plain_text
        assert second.visible_words == first.visible_words == 2  # from the header
        assert dest.stat().st_mtime_ns == stamp

    def test_corrupt_intermediate_is_regenerated(self, tmp_path):
        source = tmp_path / "book.epub"
        source.write_text("raw bytes-ish", "utf-8")
        # A file with an unclosed header block is not a valid intermediate.
        (tmp_path / "book.source.md").write_text("---\nwords: 999\n", encoding="utf-8")

        adapter = FileSource(
            FakeExtractor("chapter words", 2), source, tmp_path, OutputWriter()
        )
        material = adapter.materialize(CANCEL)

        assert material.plain_text == "chapter words"  # regenerated, not trusted
        content = (tmp_path / "book.source.md").read_text("utf-8")
        assert "source_kind: file" in content


class TestPasteSource:
    def test_materialize_saves_raw_txt_and_intermediate(self, tmp_path):
        adapter = PasteSource(
            "pasted words here", VisibleWordCounter(), tmp_path, OutputWriter()
        )
        material = adapter.materialize(CANCEL)

        today = date.today().isoformat()
        assert material.kind is SourceKind.PASTE
        assert material.display_name == "pasted text"
        assert material.local_path == tmp_path / f"{today}-001.source.md"
        assert material.plain_text == "pasted words here"
        assert material.visible_words == 3

        raw = tmp_path / f"{today}-001.txt"
        assert raw.read_text("utf-8") == "pasted words here"  # original kept
        body = (tmp_path / f"{today}-001.source.md").read_text("utf-8")
        assert body.startswith("---\nsource_kind: paste\n")
        assert "pasted words here" in body

    def test_materialize_allocates_next_daily_number(self, tmp_path):
        first = PasteSource(
            "a words", VisibleWordCounter(), tmp_path, OutputWriter()
        ).materialize(CANCEL)
        second = PasteSource(
            "b words", VisibleWordCounter(), tmp_path, OutputWriter()
        ).materialize(CANCEL)

        today = date.today().isoformat()
        assert first.local_path.name == f"{today}-001.source.md"
        assert second.local_path.name == f"{today}-002.source.md"
        assert (tmp_path / f"{today}-002.txt").read_text("utf-8") == "b words"

    def test_materialize_txt_does_not_collide_with_md_outputs(self, tmp_path):
        (tmp_path / f"{date.today().isoformat()}-001.md").write_text("summary", "utf-8")
        PasteSource(
            "pasted words", VisibleWordCounter(), tmp_path, OutputWriter()
        ).materialize(CANCEL)
        assert (tmp_path / f"{date.today().isoformat()}-001.txt").exists()


class TestOutputPolicies:
    def test_file_policy_uses_stem_and_tag(self, tmp_path):
        material = make_material(tmp_path=tmp_path)
        policy = FilePolicy()
        path = policy.output_path(tmp_path, material, LengthTarget.from_words(300), None)
        assert path == tmp_path / "book.300w.md"
        assert policy.skip_if_exists is True

    def test_file_policy_ratio_tag_matches_legacy_naming(self, tmp_path):
        material = make_material(tmp_path=tmp_path)
        path = FilePolicy().output_path(
            tmp_path, material, LengthTarget.from_ratio(10), None
        )
        assert path == tmp_path / "book.10x.md"

    def test_stem_policy_uses_display_name(self, tmp_path):
        material = make_material(
            kind=SourceKind.URL, name="Some Page Title", tmp_path=tmp_path
        )
        path = StemPolicy().output_path(
            tmp_path, material, LengthTarget.from_ratio(5), None
        )
        assert path == tmp_path / "Some Page Title.5x.md"
        assert StemPolicy().skip_if_exists is True

    def test_daily_policy_allocates_and_never_skips(self, tmp_path):
        material = make_material(kind=SourceKind.PASTE, name="pasted text")
        policy = DailyPolicy()
        path = policy.output_path(
            tmp_path, material, LengthTarget.from_ratio(10), OutputWriter()
        )
        today = date.today().isoformat()
        assert path == tmp_path / f"{today}-001.md"
        assert policy.skip_if_exists is False


class TestUrlSource:
    def _adapter(self, tmp_path, fetcher, stages=None):
        from doccondenser.sources.adapters import UrlSource

        return UrlSource(
            fetcher,
            OutputWriter(),
            VisibleWordCounter(),
            tmp_path,
            "https://docs.example.org/page",
            on_stage=(stages.append if stages is not None else None),
        )

    def test_fetch_saves_raw_txt_and_intermediate(self, tmp_path):
        from doccondenser.web.fetcher import PageResult

        stages = []

        def fake_fetch(url, *, cancel_event=None, exa_key="", on_stage=None):
            return PageResult(title="My Page Title", text="page words here\n")

        material = self._adapter(tmp_path, fake_fetch, stages).materialize(CANCEL)

        assert material.kind is SourceKind.URL
        assert material.display_name == "My Page Title"
        assert material.local_path == tmp_path / "My Page Title.source.md"
        assert (tmp_path / "My Page Title.txt").read_text("utf-8") == "page words here\n"

        body = (tmp_path / "My Page Title.source.md").read_text("utf-8")
        assert body.startswith("---\nsource_kind: url\n")
        assert "origin: https://docs.example.org/page" in body
        assert body.endswith("page words here\n")

        assert material.plain_text == "page words here\n"
        assert material.visible_words == 3
        assert any("My Page Title.txt saved" in s for s in stages)
        assert any("My Page Title.source.md written" in s for s in stages)

    def test_reuses_existing_txt_then_intermediate(self, tmp_path):
        from doccondenser.web.fetcher import PageResult

        (tmp_path / "My Page Title.txt").write_text("cached page words", "utf-8")
        stages = []
        fetched = []

        def fake_fetch(url, *, cancel_event=None, exa_key="", on_stage=None):
            fetched.append(url)
            return PageResult(title="My Page Title", text="fresh words that lose")

        adapter = self._adapter(tmp_path, fake_fetch, stages)
        first = adapter.materialize(CANCEL)

        assert fetched == ["https://docs.example.org/page"]  # one request
        assert first.plain_text == "cached page words"
        assert any("Reusing existing page text" in s for s in stages)

        dest = tmp_path / "My Page Title.source.md"
        stamp = dest.stat().st_mtime_ns
        stages.clear()
        fetched.clear()
        second = adapter.materialize(CANCEL)

        assert second.plain_text == "cached page words"
        assert any("Reusing intermediate" in s for s in stages)
        assert dest.stat().st_mtime_ns == stamp  # intermediate reused, not rewritten

    def test_title_fallback_uses_domain(self, tmp_path):
        from doccondenser.web.fetcher import PageResult

        def fake_fetch(url, *, cancel_event=None, exa_key="", on_stage=None):
            return PageResult(title="", text="words\n")

        material = self._adapter(tmp_path, fake_fetch).materialize(CANCEL)
        assert material.display_name == "docs.example.org"
        assert (tmp_path / "docs.example.org.txt").exists()
        assert material.local_path == tmp_path / "docs.example.org.source.md"


class TestYouTubeSource:
    def _adapter(self, tmp_path, fetcher, stages=None):
        from doccondenser.sources.adapters import YouTubeSource

        return YouTubeSource(
            fetcher,
            OutputWriter(),
            VisibleWordCounter(),
            tmp_path,
            "https://youtu.be/dQw4w9WgXcQ",
            on_stage=(stages.append if stages is not None else None),
        )

    @staticmethod
    def _result(**overrides):
        from doccondenser.youtube.fetcher import TranscriptResult

        base = dict(
            video_id="dQw4W9WgXcQ",
            title="Test Video",
            text="hello world. more words\n",
            language_code="en",
            generated=False,
        )
        base.update(overrides)
        return TranscriptResult(**base)

    def test_fetch_saves_raw_txt_and_intermediate(self, tmp_path):
        stages = []

        def fake_fetch(url, *, language="en", cancel_event=None, folder=None, on_throttle=None):
            return self._result()

        material = self._adapter(tmp_path, fake_fetch, stages).materialize(CANCEL)

        assert material.kind is SourceKind.YOUTUBE
        assert material.display_name == "Test Video"
        assert material.local_path == tmp_path / "Test Video.source.md"
        assert (tmp_path / "Test Video.txt").exists()

        body = (tmp_path / "Test Video.source.md").read_text("utf-8")
        assert body.startswith("---\nsource_kind: youtube\n")
        assert "video_id: dQw4W9WgXcQ" in body
        assert "captions: manual" in body
        assert "language: en" in body
        assert body.endswith("hello world. more words\n")

        assert any("Test Video.txt saved" in s for s in stages)
        assert any("Test Video.source.md written" in s for s in stages)
        assert any("Fetching transcript" in s for s in stages)

    def test_reused_transcript_not_rewritten(self, tmp_path):
        stages = []

        def fake_fetch(url, *, language="en", cancel_event=None, folder=None, on_throttle=None):
            return self._result(reused=True, text="cached transcript words\n")

        material = self._adapter(tmp_path, fake_fetch, stages).materialize(CANCEL)

        assert not (tmp_path / "Test Video.txt").exists()  # raw capture untouched
        assert material.plain_text == "cached transcript words\n"
        assert (tmp_path / "Test Video.source.md").exists()
        body = (tmp_path / "Test Video.source.md").read_text("utf-8")
        assert "captions: unknown" in body  # reused capture: caption provenance unknown
        assert any("Reusing existing transcript" in s for s in stages)

    def test_throttle_stage_forwarded(self, tmp_path):
        stages = []

        def fake_fetch(url, *, language="en", cancel_event=None, folder=None, on_throttle=None):
            on_throttle(10, 1, 3)
            return self._result()

        self._adapter(tmp_path, fake_fetch, stages).materialize(CANCEL)
        assert any("Throttled" in s and "10s" in s for s in stages)
