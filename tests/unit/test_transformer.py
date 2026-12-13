"""TransformEngine: DE<->EN translation and same-language proofreading."""

import threading

import pytest

from doccondenser.domain.errors import CancelledError, EmptyDocumentError
from doccondenser.engine.transformer import TransformEngine
from doccondenser.text.word_counter import VisibleWordCounter

from tests.unit.test_summarizer import FakeLLM, make_config


@pytest.fixture()
def counter():
    return VisibleWordCounter()


def engine_with(counter, responses):
    fake = FakeLLM(responses)
    return TransformEngine(fake, counter), fake


class TestTranslate:
    def test_german_to_english_marker_parsed(self, counter):
        engine, fake = engine_with(
            counter, ["[direction: de->en]\n\nTranslated English text."]
        )
        result = engine.translate(
            "Eins zwei drei deutscher Satz.", make_config(), threading.Event()
        )
        assert result.text == "Translated English text."
        assert result.note == "German → English"

    def test_english_to_german(self, counter):
        engine, _ = engine_with(counter, ["[direction: en->de]\n\nÜbersetzter Text."])
        result = engine.translate(
            "One two three English sentence.", make_config(), threading.Event()
        )
        assert result.note == "English → German"
        assert result.text == "Übersetzter Text."

    def test_mixed_goes_to_english(self, counter):
        engine, _ = engine_with(counter, ["[direction: mixed->en]\n\nAll English now."])
        result = engine.translate("Gemischter text here.", make_config(), threading.Event())
        assert result.note == "mixed → English"

    def test_missing_marker_uses_whole_output(self, counter):
        engine, _ = engine_with(counter, ["Just the translation, no marker."])
        result = engine.translate("Eins zwei.", make_config(), threading.Event())
        assert result.text == "Just the translation, no marker."
        assert result.note == "translation"

    def test_prompt_carries_source_text(self, counter):
        engine, fake = engine_with(counter, ["[direction: de->en]\n\nOut."])
        engine.translate("Der Originale Text hier.", make_config(), threading.Event())
        assert "Der Originale Text hier." in fake.calls[0]["user"]
        assert "German" in fake.calls[0]["user"]
        assert "marker line" in fake.calls[0]["system"]


class TestPolish:
    def test_proofread_marker_and_note(self, counter):
        engine, _ = engine_with(counter, ["[direction: proofread]\n\nKorekt text."])
        result = engine.polish("Som text with errorz.", make_config(), threading.Event())
        assert result.text == "Korekt text."
        assert result.note == "proofread (language kept)"

    def test_proofread_missing_marker(self, counter):
        engine, _ = engine_with(counter, ["Just the fixed text."])
        result = engine.polish("Som text.", make_config(), threading.Event())
        assert result.note == "proofread"
        assert result.text == "Just the fixed text."

    def test_polish_prompt_keeps_language(self, counter):
        engine, fake = engine_with(counter, ["[direction: proofread]\n\nFixed."])
        engine.polish("Any text at all.", make_config(), threading.Event())
        assert "SAME language" in fake.calls[0]["user"]


class TestWordCounts:
    def test_counts_in_and_out(self, counter):
        engine, _ = engine_with(counter, ["[direction: de->en]\n\nFour words out now."])
        result = engine.translate("eins zwei drei", make_config(), threading.Event())
        assert result.words_in == 3
        assert result.words_out == 4


class TestChunkedTransforms:
    def test_long_text_chunked(self, counter):
        config = make_config(context_window_tokens=4096)
        paragraph = " ".join(["sentence"] * 200)  # ~1800 chars
        text = "\n\n".join([paragraph] * 30)  # forces chunking at 4096 budget
        engine, fake = engine_with(counter, ["[direction: de->en]\n\nChunk out."] * 20)
        result = engine.translate(text, config, threading.Event())

        assert len(fake.calls) > 1
        assert "(in" in result.note and "chunks)" in result.note
        assert result.text.count("Chunk out.") == len(fake.calls)
        assert fake.calls[0]["session_id"] == fake.calls[1]["session_id"]

    def test_cancel_between_chunks_raises(self, counter):
        config = make_config(context_window_tokens=4096)
        paragraph = " ".join(["sentence"] * 200)
        text = "\n\n".join([paragraph] * 30)
        engine, fake = engine_with(counter, ["[direction: de->en]\n\nOut."] * 20)
        cancel = threading.Event()

        original = engine._call

        def cancel_after_first(*args, **kwargs):
            out = original(*args, **kwargs)
            cancel.set()
            return out

        engine._call = cancel_after_first
        with pytest.raises(CancelledError):
            engine.translate(text, config, cancel)


class TestErrors:
    def test_empty_text_raises(self, counter):
        engine, _ = engine_with(counter, [])
        with pytest.raises(EmptyDocumentError):
            engine.translate("   ", make_config(), threading.Event())
