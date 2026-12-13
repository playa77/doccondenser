"""Shared text chunking (design §2.1; the map-reduce splitter).

Paragraphs are the split units; oversized paragraphs fall back to
sentences, and pathological run-on text is hard-split. Shared by the
summarizer's map-reduce pass and the transform engine's chunked mode.
"""

from __future__ import annotations

import re

CHARS_PER_TOKEN = 3.5  # conservative heuristic (design §11.6)


def estimate_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN)


def split_paragraph_chunks(text: str, chunk_char_budget: int) -> list[str]:
    """Split ``text`` into chunks of at most ~``chunk_char_budget`` characters."""
    paragraphs = [p for p in re.split(r"\n\s*\n", text) if p.strip()]
    units: list[str] = []
    for paragraph in paragraphs:
        if len(paragraph) <= chunk_char_budget:
            units.append(paragraph)
            continue
        sentences = [s for s in re.split(r"(?<=[.!?])\s+", paragraph) if s.strip()]
        for sentence in sentences:
            if len(sentence) <= chunk_char_budget:
                units.append(sentence)
            else:  # pathological run-on text: hard split
                for i in range(0, len(sentence), chunk_char_budget):
                    units.append(sentence[i : i + chunk_char_budget])

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for unit in units:
        unit_len = len(unit)
        if current and current_len + unit_len + 2 > chunk_char_budget:
            chunks.append("\n\n".join(current))
            current, current_len = [], 0
        current.append(unit)
        current_len += unit_len + 2
    if current:
        chunks.append("\n\n".join(current))
    return chunks
