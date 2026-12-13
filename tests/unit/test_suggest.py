"""In-app research topic suggestions (design goal 5, stage 1)."""

import threading

import pytest

from doccondenser.domain.errors import CancelledError, EmptyDocumentError, LlmApiError
from doccondenser.engine.suggest import SuggestEngine
from doccondenser.workers.suggest_worker import SuggestWorker

from tests.unit.test_summarizer import FakeLLM, make_config


@pytest.fixture()
def config():
    return make_config()


class TestSuggestEngine:
    def test_parses_numbered_list(self, config):
        engine = SuggestEngine(FakeLLM(["1. First question?\n2) Second question?\n3. Third question?"]))
        result = engine.suggest("source text words", config, threading.Event())
        assert result == [
            "First question?",
            "Second question?",
            "Third question?",
        ]

    def test_caps_at_five_questions(self, config):
        reply = "\n".join(f"{i}. Question number {i}?" for i in range(1, 8))
        engine = SuggestEngine(FakeLLM([reply]))
        result = engine.suggest("words", config, threading.Event())
        assert len(result) == 5

    def test_garbage_reply_raises(self, config):
        engine = SuggestEngine(FakeLLM(["I cannot help with that."]))
        with pytest.raises(LlmApiError, match="unparsable"):
            engine.suggest("words", config, threading.Event())

    def test_prompt_carries_source_and_instruction(self, config):
        fake = FakeLLM(["1. Q one?\n2. Q two?\n3. Q three?"])
        engine = SuggestEngine(fake)
        engine.suggest("UNIQUE SOURCE MARKER words", config, threading.Event())
        assert "UNIQUE SOURCE MARKER" in fake.calls[0]["user"]
        assert "deep-research questions" in fake.calls[0]["user"]
        assert "numbered list" in fake.calls[0]["system"]

    def test_long_source_truncated(self, config):
        fake = FakeLLM(["1. Q one?\n2. Q two?\n3. Q three?"])
        engine = SuggestEngine(fake)
        long_text = "MARKER" + "word " * 20_000
        engine.suggest(long_text, config, threading.Event())
        assert len(fake.calls[0]["user"]) < 30_000  # 20k source + prompt overhead
        assert "MARKER" in fake.calls[0]["user"]

    def test_precancelled_raises(self, config):
        engine = SuggestEngine(FakeLLM([]))
        cancel = threading.Event()
        cancel.set()
        with pytest.raises(CancelledError):
            engine.suggest("words", config, cancel)

    def test_empty_text_raises(self, config):
        engine = SuggestEngine(FakeLLM([]))
        with pytest.raises(EmptyDocumentError):
            engine.suggest("   ", config, threading.Event())


class FakeSuggestEngine:
    def __init__(self, questions=None, error=None):
        self.questions = questions or ["Q1?", "Q2?", "Q3?"]
        self.error = error

    def suggest(self, text, config, cancel_event):
        if self.error is not None:
            raise self.error
        return self.questions


class TestSuggestWorker:
    def test_success_emits_list(self, config):
        worker = SuggestWorker("words", config, FakeSuggestEngine())
        results = []
        worker.succeeded.connect(results.append)
        worker.run()
        assert results == [["Q1?", "Q2?", "Q3?"]]

    def test_failure_emits_failed(self, config):
        worker = SuggestWorker("words", config, FakeSuggestEngine(error=LlmApiError("boom")))
        failures = []
        worker.failed.connect(failures.append)
        worker.run()
        assert "boom" in failures[0]

    def test_precancelled(self, config):
        worker = SuggestWorker("words", config, FakeSuggestEngine())
        cancelled = []
        worker.cancelled.connect(lambda: cancelled.append(True))
        worker.request_cancel()
        worker.run()
        assert cancelled == [True]


class TestControllerSuggest:
    def _controller(self, suggester):
        from doccondenser.text.word_counter import VisibleWordCounter
        from doccondenser.workers.runner import WorkerController
        from tests.unit.test_runner import FakeExtractor, FakeScanner, FakeSummarizer, FakeWriter

        return WorkerController(
            scanner=FakeScanner(["a.txt"]),
            extractor=FakeExtractor(),
            word_counter=VisibleWordCounter(),
            summarizer=FakeSummarizer(),
            writer=FakeWriter(),
            suggester=suggester,
        )

    def test_start_suggest_runs_to_completion(self, config, qtbot):
        controller = self._controller(FakeSuggestEngine())
        results = []
        controller.suggest_succeeded.connect(results.append)
        controller.start_suggest("source words", config)
        qtbot.wait_until(lambda: not controller.is_running(), timeout=5000)
        assert results == [["Q1?", "Q2?", "Q3?"]]

    def test_missing_engine_rejected(self, config):
        controller = self._controller(None)
        with pytest.raises(RuntimeError):
            controller.start_suggest("source words", config)
