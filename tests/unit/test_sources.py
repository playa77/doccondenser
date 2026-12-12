"""SourceMaterial, adapters, and output policies (design §2.1)."""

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


def make_material(kind=SourceKind.FILE, name="book", text="text", words=10, tmp_path=None):
    local = tmp_path / f"{name}.txt" if tmp_path is not None else None
    return SourceMaterial(
        kind=kind, display_name=name, local_path=local,
        plain_text=text, visible_words=words,
    )


class TestFileSource:
    def test_materializes_via_extractor(self, tmp_path):
        source = tmp_path / "book.epub"
        source.write_text("raw bytes-ish", "utf-8")
        adapter = FileSource(FakeExtractor("chapter words", 2), source)
        material = adapter.materialize(CANCEL)
        assert material.kind is SourceKind.FILE
        assert material.display_name == "book"
        assert material.local_path == source
        assert material.plain_text == "chapter words"
        assert material.visible_words == 2


class TestPasteSource:
    def test_materializes_in_memory_without_file(self):
        adapter = PasteSource("pasted words here", VisibleWordCounter())
        material = adapter.materialize(CANCEL)
        assert material.kind is SourceKind.PASTE
        assert material.local_path is None
        assert material.plain_text == "pasted words here"
        assert material.visible_words == 3

    def test_save_source_copy_writes_daily_txt(self, tmp_path):
        adapter = PasteSource("pasted words to analyze", VisibleWordCounter())
        writer = OutputWriter()
        first = adapter.save_source_copy(tmp_path, writer)
        today = date.today().isoformat()
        assert first == tmp_path / f"{today}-001.txt"
        assert first.read_text("utf-8") == "pasted words to analyze"

        second = PasteSource("more pasted words", VisibleWordCounter())
        assert second.save_source_copy(tmp_path, writer) == tmp_path / f"{today}-002.txt"

    def test_save_source_copy_does_not_collide_with_md_outputs(self, tmp_path):
        (tmp_path / f"{date.today().isoformat()}-001.md").write_text("summary", "utf-8")
        adapter = PasteSource("pasted words", VisibleWordCounter())
        writer = OutputWriter()
        path = adapter.save_source_copy(tmp_path, writer)
        assert path.name == f"{date.today().isoformat()}-001.txt"
        assert path.exists()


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
