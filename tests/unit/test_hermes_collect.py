"""Hermes deliverable collection: report copy + summary extraction."""

from doccondenser.files.writer import OutputWriter
from doccondenser.hermes.collect import copy_report, extract_summary


class TestCopyReport:
    def test_copies_report_into_folder(self, tmp_path):
        report = tmp_path / "report.md"
        report.write_text("# Analysis\n\nbody words", encoding="utf-8")
        dest = copy_report(
            report, tmp_path / "out", "book.analysis.md", writer=OutputWriter()
        )
        assert dest == tmp_path / "out" / "book.analysis.md"
        assert dest.read_text(encoding="utf-8") == "# Analysis\n\nbody words"
        assert report.exists()  # original untouched


class TestExtractSummary:
    def test_numbered_section_headings(self):
        """The installed skill numbers its report sections (live spike finding).

        Junk text BEFORE the heading proves the heading path is taken — the
        first-paragraph fallback would return the junk.
        """
        report = (
            "Junk metadata paragraph before any heading.\n\n"
            "## 1. Bottom line\n\n"
            "The real numbered judgment.\n\n"
            "## 2. The question\n\nlater"
        )
        assert extract_summary(report) == "The real numbered judgment."

    def test_numbered_executive_summary_heading(self):
        report = "Junk first.\n\n## 2. Executive summary\n\nThe exec text.\n\n## 3. X\n\n"
        assert extract_summary(report) == "The exec text."

    def test_bottom_line_section(self):
        report = (
            "# Intel Report\n\n"
            "## Bottom line\n\n"
            "The judgment goes here. Probably true.\n\n"
            "## The question\n\nlater section"
        )
        assert "The judgment goes here." in extract_summary(report)

    def test_executive_summary_section(self):
        report = (
            "# Research\n\n## Executive summary\n\nThe exec text.\n\n## Findings\n\nx"
        )
        assert extract_summary(report) == "The exec text."

    def test_falls_back_to_first_paragraph(self):
        report = "# Title\n\nFirst paragraph of the report body.\n\nSecond paragraph."
        assert extract_summary(report) == "First paragraph of the report body."

    def test_caps_length(self):
        report = "## Bottom line\n\n" + "word " * 500 + "\n\n## Next\n\nx"
        assert len(extract_summary(report)) <= 901  # 900 + ellipsis

    def test_empty_report_returns_empty(self):
        assert extract_summary("") == ""
