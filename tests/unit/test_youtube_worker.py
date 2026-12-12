"""Tests for YouTubeWorker + WorkerController youtube_* wiring (design 2026-12-05)."""

from pathlib import Path

import pytest

from doccondenser.domain.errors import CancelledError, LlmApiError, TranscriptFetchError
from doccondenser.domain.models import LengthTarget, SummaryResult
from doccondenser.text.word_counter import VisibleWordCounter
from doccondenser.workers.runner import WorkerController
from doccondenser.youtube.fetcher import TranscriptResult
from doccondenser.youtube.worker import YouTubeWorker

from tests.unit.test_runner import (
    FakeExtractor,
    FakeScanner,
    FakeSummarizer,
    FakeWriter,
)
from tests.unit.test_summarizer import make_config

VID = "dQw4w9WgXcQ"


def make_result(title="Test Video", reused=False, text="hello world. more words\n"):
    return TranscriptResult(
        video_id=VID,
        title=title,
        text=text,
        language_code="en",
        generated=False,
        reused=reused,
    )


class RecordingWorker:
    def __init__(self, worker) -> None:
        self.stages = []
        self.saved = []
        self.succeeded = []
        self.failed = []
        self.cancelled = []
        worker.stage.connect(self.stages.append)
        worker.transcript_saved.connect(self.saved.append)
        worker.succeeded.connect(lambda path, result: self.succeeded.append(path))
        worker.failed.connect(self.failed.append)
        worker.cancelled.connect(lambda: self.cancelled.append(True))


class RatioAwareSummarizer:
    """Fails only at selected targets; the rest succeed."""

    def __init__(self, fail_tags=()):
        self.fail_tags = set(fail_tags)

    def summarize(self, text, source_words, target, config, cancel_event):
        if target.tag in self.fail_tags:
            raise LlmApiError(f"boom at {target.tag}")
        return SummaryResult(
            "# Summary", source_words, source_words // 10, source_words // 10, 1, True, 1
        )


def make_worker(
    tmp_path, config, fetcher, summarizer=None, writer=None, targets=None
):
    return YouTubeWorker(
        folder=tmp_path,
        url=f"https://youtu.be/{VID}",
        targets=targets if targets is not None else [LengthTarget.from_ratio(5)],
        config=config,
        word_counter=VisibleWordCounter(),
        summarizer=summarizer or FakeSummarizer(),
        writer=writer or FakeWriter(),
        fetcher=fetcher,
    )


@pytest.fixture()
def config():
    return make_config()


class TestYouTubeWorker:
    def test_happy_path_two_ratios(self, tmp_path, config):
        written_names = []

        class TrackingWriter(FakeWriter):
            def write_markdown(self, target_path, content):
                written_names.append(Path(target_path).name)
                return super().write_markdown(target_path, content)

        writer = TrackingWriter()
        worker = make_worker(
            tmp_path,
            config,
            lambda *a, **k: make_result(),
            writer=writer,
            targets=[LengthTarget.from_ratio(5), LengthTarget.from_ratio(10)],
        )
        rec = RecordingWorker(worker)
        worker.run()

        assert written_names == [
            "Test Video.txt",
            "Test Video.5x.md",
            "Test Video.10x.md",
        ]
        assert rec.saved == [str(tmp_path / "Test Video.txt")]
        assert rec.succeeded == [
            str(tmp_path / "Test Video.5x.md"),
            str(tmp_path / "Test Video.10x.md"),
        ]
        assert rec.failed == [] and rec.cancelled == []
        assert any("Summarizing at 5x" in s for s in rec.stages)
        assert any("Test Video.txt saved" in s for s in rec.stages)

    def test_reuses_existing_transcript(self, tmp_path, config):
        writer = FakeWriter()
        worker = make_worker(
            tmp_path, config, lambda *a, **k: make_result(reused=True), writer=writer
        )
        rec = RecordingWorker(worker)
        worker.run()

        written = {Path(p).name for p in writer.written}
        assert written == {"Test Video.5x.md"}  # no .txt write on reuse
        assert rec.saved == []
        assert any("Reusing existing transcript" in s for s in rec.stages)
        assert len(rec.succeeded) == 1

    def test_fetch_error_emits_failed_and_no_files(self, tmp_path, config):
        def broken(*args, **kwargs):
            raise TranscriptFetchError("no caption track available")

        writer = FakeWriter()
        worker = make_worker(tmp_path, config, broken, writer=writer)
        rec = RecordingWorker(worker)
        worker.run()

        assert rec.failed == ["no caption track available"]
        assert writer.written == []
        assert rec.succeeded == [] and rec.cancelled == []

    def test_title_failure_falls_back_to_video_id(self, tmp_path, config):
        writer = FakeWriter()
        worker = make_worker(
            tmp_path, config, lambda *a, **k: make_result(title=""), writer=writer
        )
        worker.run()

        names = {Path(p).name for p in writer.written}
        assert names == {f"{VID}.txt", f"{VID}.5x.md"}

    def test_cancel_during_fetch(self, tmp_path, config):
        def cancelling(*args, **kwargs):
            raise CancelledError("Cancelled during wait.")

        writer = FakeWriter()
        worker = make_worker(tmp_path, config, cancelling, writer=writer)
        rec = RecordingWorker(worker)
        worker.run()

        assert rec.cancelled == [True]
        assert writer.written == []
        assert rec.failed == [] and rec.succeeded == []

    def test_per_ratio_failure_keeps_going(self, tmp_path, config):
        writer = FakeWriter()
        worker = make_worker(
            tmp_path,
            config,
            lambda *a, **k: make_result(),
            summarizer=RatioAwareSummarizer(fail_tags={"5x"}),
            writer=writer,
            targets=[LengthTarget.from_ratio(5), LengthTarget.from_ratio(10)],
        )
        rec = RecordingWorker(worker)
        worker.run()

        assert len(rec.failed) == 1 and "boom at 5x" in rec.failed[0]
        assert rec.succeeded == [str(tmp_path / "Test Video.10x.md")]

    def test_empty_fetch_result_rejected(self, tmp_path, config):
        worker = make_worker(
            tmp_path, config, lambda *a, **k: make_result(text="   \n")
        )
        rec = RecordingWorker(worker)
        worker.run()
        assert rec.failed == ["transcript came back empty"]


class TestControllerWiring:
    def make_controller(self, summarizer=None, writer=None, youtube_fetcher=None):
        return WorkerController(
            scanner=FakeScanner(["a.txt"]),
            extractor=FakeExtractor(),
            word_counter=VisibleWordCounter(),
            summarizer=summarizer or FakeSummarizer(),
            writer=writer or FakeWriter(),
            youtube_fetcher=youtube_fetcher or (lambda *a, **k: make_result()),
        )

    def test_start_youtube_rebroadcasts_signals(self, tmp_path, config, qtbot):
        controller = self.make_controller()
        seen = {"stage": [], "saved": [], "ok": [], "failed": [], "cancelled": []}
        controller.youtube_stage.connect(seen["stage"].append)
        controller.youtube_transcript_saved.connect(seen["saved"].append)
        controller.youtube_succeeded.connect(lambda p, r: seen["ok"].append(p))
        controller.youtube_failed.connect(seen["failed"].append)
        controller.youtube_cancelled.connect(lambda: seen["cancelled"].append(True))

        assert not controller.is_running()
        worker = controller.start_youtube(
            tmp_path, f"https://youtu.be/{VID}", [LengthTarget.from_ratio(5)], config
        )
        assert controller.is_running()
        qtbot.wait_until(lambda: not controller.is_running(), timeout=10000)

        assert worker.isFinished()
        assert seen["ok"] == [str(tmp_path / "Test Video.5x.md")]
        assert seen["saved"] == [str(tmp_path / "Test Video.txt")]
        assert any("Fetching transcript" in s for s in seen["stage"])
        assert seen["failed"] == [] and seen["cancelled"] == []

    def test_start_youtube_rejected_while_batch_active(self, tmp_path, config, qtbot):
        controller = self.make_controller(youtube_fetcher=None)  # must not be reached
        controller.start_batch(tmp_path, [LengthTarget.from_ratio(10)], config)
        assert controller.is_running()
        with pytest.raises(RuntimeError, match="already active"):
            controller.start_youtube(
                tmp_path, f"https://youtu.be/{VID}", [LengthTarget.from_ratio(5)], config
            )
        qtbot.wait_until(lambda: not controller.is_running(), timeout=10000)

    def test_cancel_active_cancels_youtube_worker(self, tmp_path, config, qtbot):
        import time

        def slow_fetcher(*args, **kwargs):
            time.sleep(0.4)  # the fetch (and its politeness waits) take a moment
            return make_result()

        controller = self.make_controller(youtube_fetcher=slow_fetcher)
        cancelled = []
        controller.youtube_cancelled.connect(lambda: cancelled.append(True))
        controller.start_youtube(
            tmp_path, f"https://youtu.be/{VID}", [LengthTarget.from_ratio(5)], config
        )
        controller.cancel_active()
        qtbot.wait_until(lambda: not controller.is_running(), timeout=10000)
        assert cancelled == [True]
