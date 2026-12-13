"""Shared chunking — the map-reduce splitter extracted from the summarizer."""

from doccondenser.text.chunking import estimate_tokens, split_paragraph_chunks


class TestEstimateTokens:
    def test_chars_per_token_heuristic(self):
        assert estimate_tokens("x" * 350) == 100

    def test_empty_is_zero(self):
        assert estimate_tokens("") == 0


class TestSplitParagraphChunks:
    def test_short_text_is_one_chunk(self):
        assert split_paragraph_chunks("hello world", 1000) == ["hello world"]

    def test_paragraphs_packed_to_budget(self):
        text = "\n\n".join("word " * 10 for _ in range(3))  # 3 paragraphs, 50 chars each
        chunks = split_paragraph_chunks(text, 100)
        # 50 + 50 + 2 exceeds 100, so each paragraph stays its own chunk.
        assert len(chunks) == 3
        assert all("word" in chunk for chunk in chunks)

    def test_long_paragraph_split_by_sentences(self):
        text = ". ".join(["Sentence with several words here"] * 50) + "."
        chunks = split_paragraph_chunks(text, 300)
        assert len(chunks) > 1
        assert all(len(chunk) <= 300 + 40 for chunk in chunks)

    def test_runon_text_hard_split(self):
        chunks = split_paragraph_chunks("w" * 1000, 300)
        assert [len(chunk) for chunk in chunks] == [300, 300, 300, 100]
