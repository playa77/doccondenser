"""Intermediate source file: header format, reuse and regeneration lifecycle."""

import os
import threading
from dataclasses import replace
from pathlib import Path

from doccondenser.domain.models import SourceKind, SourceMaterial
from doccondenser.files.intermediate import (
    INTERMEDIATE_SUFFIX,
    base_stem,
    ensure_intermediate,
    is_intermediate_name,
    read_body,
)
from doccondenser.files.writer import OutputWriter

CANCEL = threading.Event()


def raw_material(tmp_path, name="book", text="the full text\n", kind=SourceKind.FILE):
    raw = tmp_path / f"{name}.txt"
    raw.write_text(text, encoding="utf-8")
    material = SourceMaterial(
        kind=kind,
        display_name=name,
        local_path=raw,
        plain_text=text,
        visible_words=3,
    )
    return raw, material


class TestHeaderAndBody:
    def test_writes_header_and_body(self, tmp_path):
        raw, material = raw_material(tmp_path)
        out = ensure_intermediate(
            material,
            folder=tmp_path,
            writer=OutputWriter(),
            origin=str(raw),
            provenance={"format": "txt"},
        )

        dest = tmp_path / "book.source.md"
        assert out.local_path == dest
        assert out.plain_text == "the full text\n"
        content = dest.read_text(encoding="utf-8")
        assert content.startswith("---\nsource_kind: file\n")
        assert f"origin: {raw}" in content
        assert "captured: 20" in content
        assert "tool: doccondenser" in content
        assert "words: 3" in content
        assert "format: txt" in content
        assert content.endswith("the full text\n")

    def test_body_roundtrips_exactly(self, tmp_path):
        _, material = raw_material(tmp_path, text="line one\n\nline two\n")
        out = ensure_intermediate(material, folder=tmp_path, writer=OutputWriter())
        assert read_body(out.local_path) == "line one\n\nline two\n"

    def test_newlines_in_header_values_are_collapsed(self, tmp_path):
        _, material = raw_material(tmp_path)
        ensure_intermediate(
            material,
            folder=tmp_path,
            writer=OutputWriter(),
            origin="line one\nline two",
        )
        content = (tmp_path / "book.source.md").read_text(encoding="utf-8")
        assert "origin: line one line two" in content
        assert content.count("---") == 2  # exactly one header block

    def test_intermediate_keeps_raw_stem(self, tmp_path):
        _, material = raw_material(tmp_path, name="2026-12-14-001")
        out = ensure_intermediate(material, folder=tmp_path, writer=OutputWriter())
        assert out.local_path == tmp_path / "2026-12-14-001.source.md"

    def test_suffix_constant(self):
        assert INTERMEDIATE_SUFFIX == ".source.md"


class TestReuseLifecycle:
    def test_reuses_existing_intermediate_and_reads_from_disk(self, tmp_path):
        raw, material = raw_material(tmp_path, text="first version\n")
        ensure_intermediate(
            material, folder=tmp_path, writer=OutputWriter(), origin=str(raw)
        )
        dest = tmp_path / "book.source.md"
        stamp = dest.stat().st_mtime_ns

        # A later run passes different in-memory text; the intermediate is
        # still fresher than the untouched raw source, so disk wins.
        second = ensure_intermediate(
            replace(material, plain_text="second version\n"),
            folder=tmp_path,
            writer=OutputWriter(),
            origin=str(raw),
        )

        assert second.local_path == dest
        assert second.plain_text == "first version\n"
        assert dest.read_text(encoding="utf-8").endswith("first version\n")
        assert dest.stat().st_mtime_ns == stamp  # not rewritten

    def test_regenerates_when_raw_source_is_newer(self, tmp_path):
        raw, material = raw_material(tmp_path, text="old text\n")
        first = ensure_intermediate(material, folder=tmp_path, writer=OutputWriter())
        dest = tmp_path / "book.source.md"
        assert first.plain_text == "old text\n"

        # The raw source was edited after the intermediate was written.
        dest_mtime = dest.stat().st_mtime
        raw.write_text("edited text\n", encoding="utf-8")
        os.utime(raw, (dest_mtime + 10, dest_mtime + 10))

        second = ensure_intermediate(
            replace(material, plain_text="edited text\n"),
            folder=tmp_path,
            writer=OutputWriter(),
        )

        assert second.local_path == dest
        assert second.plain_text == "edited text\n"
        assert dest.read_text(encoding="utf-8").endswith("edited text\n")


    def test_corrupt_intermediate_is_regenerated(self, tmp_path):
        raw, material = raw_material(tmp_path)
        dest = tmp_path / "book.source.md"
        dest.write_text("---\nwords: 999\n", encoding="utf-8")  # unclosed header

        out = ensure_intermediate(material, folder=tmp_path, writer=OutputWriter())

        assert out.plain_text == "the full text\n"  # regenerated, not garbage
        assert "source_kind: file" in dest.read_text(encoding="utf-8")


class TestHelpers:
    def test_base_stem_strips_intermediate_suffix(self):
        assert base_stem(Path("title.source.md")) == "title"
        assert base_stem(Path("2026-12-14-001.source.md")) == "2026-12-14-001"
        assert base_stem(Path("plain.txt")) == "plain"
        assert base_stem(Path("not-source.md")) == "not-source"

    def test_is_intermediate_name_case_insensitive(self):
        assert is_intermediate_name("A.source.md")
        assert is_intermediate_name("B.SOURCE.MD")
        assert not is_intermediate_name("notes.md")
        assert not is_intermediate_name("a.source.txt")

    def test_read_body_returns_whole_file_without_header(self, tmp_path):
        path = tmp_path / "bare.md"
        path.write_text("no header here\n", encoding="utf-8")
        assert read_body(path) == "no header here\n"
