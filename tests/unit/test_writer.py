"""Tests for OutputWriter (spec §8.8, §5.3)."""

import os
from datetime import date

import pytest

from doccondenser.domain.errors import OutputWriteError
from doccondenser.files.writer import OutputWriter


@pytest.fixture()
def writer():
    return OutputWriter()


class TestAtomicWrite:
    def test_tmp_file_created_0600(self, writer, tmp_path, monkeypatch):
        """Plaintext-key-adjacent tmp file must never be group/other-readable (#review-4)."""
        import stat as stat_module

        target = tmp_path / "secret.md"
        seen = {}
        real_replace = os.replace

        def spying_replace(src, dst, **kwargs):
            seen["mode"] = stat_module.S_IMODE(os.stat(src).st_mode)
            return real_replace(src, dst, **kwargs)

        monkeypatch.setattr(os, "replace", spying_replace)
        writer.write_markdown(target, "words")
        assert seen["mode"] == 0o600

    def test_writes_utf8_lf_content(self, writer, tmp_path):
        target = tmp_path / "book.10x.md"
        result = writer.write_markdown(target, "# Summary\n\ncafé words")
        assert result == target
        assert target.read_text(encoding="utf-8") == "# Summary\n\ncafé words"

    def test_no_temp_files_left_behind(self, writer, tmp_path):
        target = tmp_path / "out.md"
        writer.write_markdown(target, "content words")
        leftovers = [p.name for p in tmp_path.iterdir() if p.name != "out.md"]
        assert leftovers == []

    def test_overwrite_replaces_content(self, writer, tmp_path):
        target = tmp_path / "out.md"
        writer.write_markdown(target, "old content words")
        writer.write_markdown(target, "new content")
        assert target.read_text(encoding="utf-8") == "new content"

    def test_fallback_write_on_replace_failure(self, writer, tmp_path, monkeypatch):
        target = tmp_path / "mount.md"
        real_replace = os.replace

        def failing_replace(src, dst, **kwargs):
            if str(dst) == str(target):
                raise OSError("Invalid exchange (EXDEV simulated)")
            return real_replace(src, dst, **kwargs)

        monkeypatch.setattr(os, "replace", failing_replace)
        result = writer.write_markdown(target, "fallback words here")
        assert result == target
        assert target.read_text(encoding="utf-8") == "fallback words here"

    def test_total_failure_raises_output_write_error(self, writer, tmp_path):
        missing_dir = tmp_path / "vanished"
        with pytest.raises(OutputWriteError):
            writer.write_markdown(missing_dir / "out.md", "words")


class TestNextPastePath:
    def test_empty_folder_returns_001(self, writer, tmp_path):
        today = date(2026, 12, 1)
        path = writer.next_paste_path(tmp_path, today=today)
        assert path == tmp_path / "2026-12-01-001.md"

    def test_sequential_after_production_write(self, writer, tmp_path):
        today = date(2026, 12, 1)
        first = writer.next_paste_path(tmp_path, today=today)
        writer.write_markdown(first, "paste one words")
        second = writer.next_paste_path(tmp_path, today=today)
        assert second == tmp_path / "2026-12-01-002.md"

    def test_max_plus_one_skips_gaps(self, writer, tmp_path):
        today = date(2026, 12, 1)
        writer.write_markdown(tmp_path / "2026-12-01-005.md", "words")
        path = writer.next_paste_path(tmp_path, today=today)
        assert path == tmp_path / "2026-12-01-006.md"

    def test_ignores_other_dates_and_ratios(self, writer, tmp_path):
        today = date(2026, 12, 1)
        writer.write_markdown(tmp_path / "2026-11-30-007.md", "words")
        writer.write_markdown(tmp_path / "book.10x.md", "words")
        path = writer.next_paste_path(tmp_path, today=today)
        assert path == tmp_path / "2026-12-01-001.md"

    def test_defaults_to_today(self, writer, tmp_path):
        path = writer.next_paste_path(tmp_path)
        assert path.name.startswith(date.today().isoformat())

    def test_expands_past_999(self, writer, tmp_path):
        today = date(2026, 12, 1)
        writer.write_markdown(tmp_path / "2026-12-01-999.md", "words")
        path = writer.next_paste_path(tmp_path, today=today)
        assert path == tmp_path / "2026-12-01-1000.md"
