"""TextTransformWorker + controller wiring (design goal 3)."""

import pytest

from doccondenser.domain.errors import LlmApiError
from doccondenser.engine.transformer import TransformResult
from doccondenser.text.word_counter import VisibleWordCounter
from doccondenser.workers.transform_worker import TextTransformWorker

from tests.unit.test_summarizer import make_config


class FakeEngine:
    def __init__(self, result=None, error=None):
        self.result = result or TransformResult(
            text="out", note="German → English", words_in=10, words_out=9
        )
        self.error = error
        self.calls = []

    def translate(self, text, config, cancel_event):
        self.calls.append(("translate", text))
        return self._run()

    def polish(self, text, config, cancel_event):
        self.calls.append(("polish", text))
        return self._run()

    def _run(self):
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture()
def config():
    return make_config()


class TestTextTransformWorker:
    def test_translate_success(self, config):
        engine = FakeEngine()
        worker = TextTransformWorker("translate", "eins zwei", config, engine)
        results, failures = [], []
        worker.succeeded.connect(results.append)
        worker.failed.connect(failures.append)
        worker.run()
        assert engine.calls == [("translate", "eins zwei")]
        assert results and results[0].note == "German → English"
        assert failures == []

    def test_polish_success(self, config):
        engine = FakeEngine()
        worker = TextTransformWorker("polish", "som text", config, engine)
        results = []
        worker.succeeded.connect(results.append)
        worker.run()
        assert engine.calls == [("polish", "som text")]

    def test_failure_emits_failed(self, config):
        engine = FakeEngine(error=LlmApiError("boom"))
        worker = TextTransformWorker("translate", "text", config, engine)
        failures, results = [], []
        worker.failed.connect(failures.append)
        worker.succeeded.connect(results.append)
        worker.run()
        assert "boom" in failures[0]
        assert results == []

    def test_precancelled(self, config):
        engine = FakeEngine()
        worker = TextTransformWorker("translate", "text", config, engine)
        cancelled = []
        worker.cancelled.connect(lambda: cancelled.append(True))
        worker.request_cancel()
        worker.run()
        assert cancelled == [True]
        assert engine.calls == []

    def test_cancel_during_engine_raises_cancelled(self, config):
        from doccondenser.domain.errors import CancelledError

        engine = FakeEngine(error=CancelledError("stopped"))
        worker = TextTransformWorker("translate", "text", config, engine)
        cancelled, failures = [], []
        worker.cancelled.connect(lambda: cancelled.append(True))
        worker.failed.connect(failures.append)
        worker.run()
        assert cancelled == [True]
        assert failures == []


class TestControllerTransform:
    def _controller(self, transformer):
        from tests.unit.test_runner import FakeExtractor, FakeScanner, FakeSummarizer, FakeWriter
        from doccondenser.workers.runner import WorkerController

        return WorkerController(
            scanner=FakeScanner(["a.txt"]),
            extractor=FakeExtractor(),
            word_counter=VisibleWordCounter(),
            summarizer=FakeSummarizer(),
            writer=FakeWriter(),
            transformer=transformer,
        )

    def test_start_transform_runs_to_completion(self, tmp_path, config, qtbot):
        controller = self._controller(FakeEngine())
        results = []
        controller.transform_succeeded.connect(results.append)
        controller.start_transform("translate", "eins zwei", config)
        assert controller.is_running()
        qtbot.wait_until(lambda: not controller.is_running(), timeout=5000)
        assert results and results[0].text == "out"

    def test_transform_blocks_batch(self, tmp_path, config, qtbot):
        import time

        class SlowEngine(FakeEngine):
            def _run(self):
                time.sleep(0.3)
                return super()._run()

        controller = self._controller(SlowEngine())
        controller.start_transform("polish", "text", config)
        with pytest.raises(RuntimeError):
            from doccondenser.domain.models import LengthTarget

            controller.start_batch(
                tmp_path, [LengthTarget.from_ratio(10)], config
            )
        controller.cancel_active()
        qtbot.wait_until(lambda: not controller.is_running(), timeout=5000)

    def test_cancel_active_cancels_transform(self, config, qtbot):
        import time

        class SlowEngine(FakeEngine):
            def _run(self):
                time.sleep(0.4)
                return super()._run()

        controller = self._controller(SlowEngine())
        cancelled = []
        controller.transform_cancelled.connect(lambda: cancelled.append(True))
        controller.start_transform("translate", "text", config)
        controller.cancel_active()
        qtbot.wait_until(lambda: not controller.is_running(), timeout=5000)
        assert cancelled == [True]

    def test_missing_engine_rejected(self, config):
        controller = self._controller(None)
        with pytest.raises(RuntimeError):
            controller.start_transform("translate", "text", config)
