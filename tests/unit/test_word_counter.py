"""Tests for VisibleWordCounter (spec §8.5, DD-01)."""

import pytest

from doccondenser.text.word_counter import VisibleWordCounter


@pytest.fixture()
def counter():
    return VisibleWordCounter()


class TestMarkdownWords:
    def test_headings_bold_italic_add_no_phantom_words(self, counter):
        assert counter.count_markdown_words("# Hi **world**") == 2
        assert counter.count_markdown_words("*hello* and _italic_ text") == 4

    def test_link_url_excluded_text_counted(self, counter):
        assert counter.count_markdown_words("[link](https://example.com)") == 1
        assert counter.count_markdown_words(
            "see [the docs](https://example.com/a/b?x=1) now"
        ) == 4

    def test_fenced_code_block_words_count(self, counter):
        # Rendered code blocks are visible text to a reader.
        assert counter.count_markdown_words("```\nprint hello world\n```") == 3

    def test_table_cell_text_counts(self, counter):
        table = "| a | b |\n| --- | --- |\n| alpha | beta |"
        assert counter.count_markdown_words(table) == 4

    def test_bullet_list(self, counter):
        assert counter.count_markdown_words("- one\n- two\n- three") == 3

    def test_empty_and_syntax_only(self, counter):
        assert counter.count_markdown_words("") == 0
        assert counter.count_markdown_words("---\n") == 0

    def test_unicode_words(self, counter):
        assert counter.count_plain_words("café naïve") == 2
        assert counter.count_markdown_words("**café** naïve") == 2

    def test_hyphenated_and_apostrophes_are_one_word(self, counter):
        assert counter.count_plain_words("state-of-the-art") == 1
        assert counter.count_plain_words("don't worry") == 2


    def test_html_comments_not_counted(self, counter):
        """Comments are invisible in rendered output (#review-7)."""
        md = "<!-- three hidden comment words -->\n\nvisible words here"
        assert counter.count_markdown_words(md) == 3
        assert counter.count_html_words("<p>a</p><!-- b c d -->") == 1


class TestPlainWords:
    def test_simple(self, counter):
        assert counter.count_plain_words("Hello, world!") == 2

    def test_punctuation_and_whitespace(self, counter):
        assert counter.count_plain_words("  one\ttwo\nthree  ") == 3

    def test_empty(self, counter):
        assert counter.count_plain_words("") == 0


class TestHtmlWords:
    def test_script_and_style_excluded(self, counter):
        html = "<p>visible words here</p><script>var hidden = 1;</script><style>.x{}</style>"
        assert counter.count_html_words(html) == 3

    def test_nested_tags_flatten(self, counter):
        assert counter.count_html_words("<div><b>a</b> <i>b</i>c</div>") == 3
