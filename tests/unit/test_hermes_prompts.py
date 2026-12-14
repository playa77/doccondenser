"""Hermes child prompt builders and deliverable paths (design §2.3)."""

from pathlib import Path

from doccondenser.hermes.prompts import (
    KIND_NOTES,
    analysis_prompt,
    report_path_for,
    research_prompt,
    slugify,
)


class TestSlugify:
    def test_kebab_case(self):
        assert slugify("The Quick  Brown—Fox!") == "the-quick-brown-fox"

    def test_limits_words(self):
        slug = slugify("one two three four five six seven")
        assert slug == "one-two-three-four-five-six"

    def test_unpronounceable_falls_back(self):
        assert slugify("!!! ???") == "source"

    def test_truncates_to_64_chars(self):
        long = slugify(" ".join(f"wordnumber{i}" for i in range(20)))
        assert len(long) <= 64
        assert not long.startswith("-") and not long.endswith("-")


class TestReportPath:
    def test_report_path_for_slug(self):
        path = report_path_for("my-topic")
        assert path == Path.home() / "RESEARCH" / "my-topic" / "08_report" / "report.md"


class TestAnalysisPrompt:
    def test_contains_skill_source_paths_and_conventions(self, tmp_path):
        source = tmp_path / "book.txt"
        prompt = analysis_prompt(source, "plain text", "book-analysis")
        assert "intelligence-analysis skill" in prompt
        assert str(source) in prompt
        assert "plain text" in prompt
        assert "08_report" in prompt and "report.md" in prompt
        assert "Do not ask questions" in prompt
        assert "label them as assumptions" in prompt
        assert "bottom line" in prompt

    def test_grants_full_collection_authority(self, tmp_path):
        prompt = analysis_prompt(tmp_path / "book.txt", "note", "book-analysis")
        assert "primary evidence" in prompt
        assert "full collection authority" in prompt
        assert "web search" in prompt
        assert "gap register" in prompt
        assert "entire evidence base" not in prompt

    def test_kind_notes_describe_intermediate_files(self):
        for note in KIND_NOTES.values():
            assert "intermediate" in note


class TestResearchPrompt:
    def test_contains_instructions_slug_and_conventions(self, tmp_path):
        source = tmp_path / "page.txt"
        prompt = research_prompt(
            source,
            "a web page",
            "Research AI in healthcare; focus on Europe",
            "ai-in-healthcare-focus-europe",
        )
        assert "deep-research skill" in prompt
        assert "Research AI in healthcare; focus on Europe" in prompt
        assert str(source) in prompt
        assert "08_report" in prompt and "report.md" in prompt
        assert "do not ask questions" in prompt.lower()
        assert "assumptions" in prompt
        assert "executive summary" in prompt

    def test_works_without_source_file(self):
        prompt = research_prompt(None, "", "Just research this topic", "topic")
        assert "Starting context" not in prompt
        assert "Just research this topic" in prompt
