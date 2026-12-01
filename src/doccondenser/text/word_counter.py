"""Visible-word counting (tech spec §8.5; design DD-01).

Visible words are what a reader sees in the rendered Markdown: parsed via
markdown-it-py to HTML, text extracted via BeautifulSoup, counted with a
Unicode-aware tokenizer.
"""

import re

from bs4 import BeautifulSoup
from markdown_it import MarkdownIt

_WORD_RE = re.compile(r"\b\w+(?:['’-]\w+)*\b", re.UNICODE)


class VisibleWordCounter:
    def __init__(self) -> None:
        self._md = MarkdownIt("commonmark").enable("table")

    def count_markdown_words(self, markdown_text: str) -> int:
        html = self._md.render(markdown_text)
        return self._count_html_text(html)

    def count_plain_words(self, plain_text: str) -> int:
        return len(_WORD_RE.findall(plain_text))

    def count_html_words(self, html_text: str) -> int:
        return self._count_html_text(html_text)

    def _count_html_text(self, html: str) -> int:
        soup = BeautifulSoup(html, "lxml")
        for element in soup.find_all(["script", "style"]):
            element.decompose()
        text = soup.get_text(separator=" ")
        return len(_WORD_RE.findall(text))
