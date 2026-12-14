"""Tests for DirectoryScanner (spec §8.6, FR-02/03/05/06)."""

from pathlib import Path

import pytest

from doccondenser.domain.models import LengthTarget
from doccondenser.files.scanner import DirectoryScanner


@pytest.fixture()
def folder(tmp_path):
    d = tmp_path / "docs"
    d.mkdir()
    return d


def make_file(folder: Path, name: str, content: str = "some words here") -> Path:
    p = folder / name
    p.write_text(content, encoding="utf-8")
    return p


class TestTopLevelOnly:
    def test_subdirectories_and_nested_files_ignored(self, folder):
        make_file(folder, "top.txt")
        (folder / "subdir").mkdir()
        make_file(folder, "subdir/nested.txt")

        result = DirectoryScanner().scan(folder, LengthTarget.from_ratio(10))
        names = [d.source_path.name for d in result.pending]
        assert names == ["top.txt"]

    def test_symlink_to_dir_ignored(self, folder, tmp_path):
        make_file(folder, "real.txt")
        other = tmp_path / "other"
        other.mkdir()
        (folder / "link").symlink_to(other)

        result = DirectoryScanner().scan(folder, LengthTarget.from_ratio(10))
        assert [d.source_path.name for d in result.pending] == ["real.txt"]


class TestExtensionWhitelist:
    @pytest.mark.parametrize(
        "name",
        [
            "a.txt", "b.md", "c.rst", "d.html", "e.htm", "f.tex", "g.org",
            "h.adoc", "i.pdf", "j.docx", "k.odt", "l.rtf", "m.epub", "n.fb2",
        ],
    )
    def test_all_supported_extensions_accepted(self, folder, name):
        make_file(folder, name)
        result = DirectoryScanner().scan(folder, LengthTarget.from_ratio(10))
        assert [d.source_path.name for d in result.pending] == [name]

    @pytest.mark.parametrize(
        "name", ["data.csv", "cfg.json", "conf.yaml", "x.ini", "run.log", "noext"]
    )
    def test_structured_and_unknown_extensions_ignored(self, folder, name):
        make_file(folder, name)
        result = DirectoryScanner().scan(folder, LengthTarget.from_ratio(10))
        assert result.pending == []
        assert result.skipped_existing == []

    def test_uppercase_extension_accepted(self, folder):
        make_file(folder, "BOOK.PDF")
        result = DirectoryScanner().scan(folder, LengthTarget.from_ratio(10))
        assert [d.source_path.name for d in result.pending] == ["BOOK.PDF"]


class TestSelfExclusion:
    @pytest.mark.parametrize("name", ["book.5x.md", "book.10x.md", "book.20x.md"])
    def test_summary_outputs_excluded(self, folder, name):
        make_file(folder, name)
        result = DirectoryScanner().scan(folder, LengthTarget.from_ratio(10))
        assert result.pending == []

    @pytest.mark.parametrize("name", ["BOOK.10X.MD", "book.10x.MD"])
    def test_summary_outputs_excluded_case_insensitive(self, folder, name):
        make_file(folder, name)
        result = DirectoryScanner().scan(folder, LengthTarget.from_ratio(10))
        assert result.pending == []

    @pytest.mark.parametrize(
        "name", ["2026-12-01-001.md", "2026-01-01-042.md", "2026-12-01-1000.md"]
    )
    def test_paste_outputs_excluded(self, folder, name):
        make_file(folder, name)
        result = DirectoryScanner().scan(folder, LengthTarget.from_ratio(10))
        assert result.pending == []

    def test_plain_md_still_scanned(self, folder):
        make_file(folder, "notes.md")
        result = DirectoryScanner().scan(folder, LengthTarget.from_ratio(10))
        assert [d.source_path.name for d in result.pending] == ["notes.md"]


class TestTargetPartitioning:
    def test_target_path_uses_ratio(self, folder):
        make_file(folder, "book.epub")
        result = DirectoryScanner().scan(folder, LengthTarget.from_ratio(20))
        assert result.pending[0].target_path == folder / "book.20x.md"
        assert result.pending[0].stem == "book"
        assert result.pending[0].extension == ".epub"

    def test_existing_target_goes_to_skipped(self, folder):
        make_file(folder, "book.txt")
        make_file(folder, "book.10x.md", content="already summarized")
        result = DirectoryScanner().scan(folder, LengthTarget.from_ratio(10))
        assert [d.source_path.name for d in result.pending] == []
        assert [d.source_path.name for d in result.skipped_existing] == ["book.txt"]

    def test_sorted_case_insensitively(self, folder):
        make_file(folder, "Zebra.txt")
        make_file(folder, "apple.txt")
        make_file(folder, "Mango.txt")
        result = DirectoryScanner().scan(folder, LengthTarget.from_ratio(10))
        names = [d.source_path.name for d in result.pending]
        assert names == ["apple.txt", "Mango.txt", "Zebra.txt"]

    def test_scan_result_metadata(self, folder):
        make_file(folder, "a.txt")
        target = LengthTarget.from_ratio(5)
        result = DirectoryScanner().scan(folder, target)
        assert result.folder == folder
        assert result.target == target


class TestWordTargets:
    def test_target_path_uses_words_tag(self, folder):
        make_file(folder, "book.txt")
        result = DirectoryScanner().scan(folder, LengthTarget.from_words(300))
        assert result.pending[0].target_path == folder / "book.300w.md"

    def test_existing_words_target_goes_to_skipped(self, folder):
        make_file(folder, "book.txt")
        make_file(folder, "book.300w.md", content="done")
        result = DirectoryScanner().scan(folder, LengthTarget.from_words(300))
        assert result.pending == []
        assert [d.source_path.name for d in result.skipped_existing] == ["book.txt"]


class TestNewSelfExclusions:
    @pytest.mark.parametrize(
        "name",
        [
            "a.300w.md", "a.1200w.md", "x.analysis.md", "y.research.md",
            "BOOK.300W.MD", "x.source.md", "X.SOURCE.MD",
        ],
    )
    def test_v1_2_outputs_excluded(self, folder, name):
        make_file(folder, name)
        result = DirectoryScanner().scan(folder, LengthTarget.from_ratio(10))
        assert result.pending == []
        assert result.skipped_existing == []


class TestScanAll:
    def test_returns_supported_paths_only(self, folder):
        make_file(folder, "one.txt")
        make_file(folder, "two.md")
        make_file(folder, "one.10x.md")  # self-generated
        make_file(folder, "2026-12-12-001.md")  # paste output
        make_file(folder, "three.analysis.md")  # analysis copy
        make_file(folder, "four.source.md")  # intermediate source file
        make_file(folder, "skip.csv")  # unsupported
        (folder / "sub").mkdir()
        make_file(folder, "sub/nested.txt")  # not top-level
        paths = DirectoryScanner().scan_all(folder)
        assert [p.name for p in paths] == ["one.txt", "two.md"]
