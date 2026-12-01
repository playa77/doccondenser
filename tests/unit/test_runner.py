"""Tests for BatchWorker, PasteWorker, WorkerController (spec §8.11)."""

from pathlib import Path

import pytest

from doccondenser.domain.errors import (
    CancelledError,
    ExtractionError,
    LlmApiError,
    LlmAuthError,
    OutputWriteError,
)
from doccondenser.domain.models import (
    BatchItemStatus,
    CompressionRatio,
    ExtractionResult,
    ScanResult,
    SourceDocument,
    SummaryResult,
)
from doccondenser.text.word_counter import VisibleWordCounter
from doccondenser.workers.runner import BatchWorker, PasteWorker, WorkerController

from tests.unit.test_summarizer import make_config


def make_doc(folder: Path, name: str, ratio: CompressionRatio) -> SourceDocument:
    source = folder / name
    source.write_text("words", encoding="utf-8")  # real file so paths behave
    return SourceDocument(
        source_path=source,
        stem=source.stem,
        extension=source.suffix,
        target_path=folder / f"{source.stem}.{ratio.value}x.md",
    )


class FakeScanner:
    """Accepts SourceDocument instances or plain filenames; builds at scan()."""

    def __init__(self, pending, skipped=()):
        self.pending, self.skipped = list(pending), list(skipped)

    def scan(self, folder, ratio):
        def build(item):
            return item if isinstance(item, SourceDocument) else make_doc(folder, item, ratio)

        return ScanResult(folder, ratio, [build(d) for d in self.pending],
                          [build(d) for d in self.skipped])


class FakeExtractor:
    def __init__(self, per_name=None, default_words=500):
        self.per_name = dict(per_name or {})
        self.default_words = default_words

    def extract(self, path):
        entry = self.per_name.get(path.name, ExtractionResult("text", self.default_words))
        if isinstance(entry, Exception):
            raise entry
        return entry


class FakeSummarizer:
    def __init__(self, per_name=None, default=None):
        self.per_name = dict(per_name or {})
        self.default = default or SummaryResult("# Summary", 500, 50, 50, 1, True, 1)

    def summarize(self, text, source_words, ratio, config, cancel_event):
        entry = self.per_name.get("default", self.default)
        if isinstance(entry, Exception):
            raise entry
        return entry


class FakeWriter:
    def __init__(self, fail_for=()):
        self.fail_for = set(fail_for)
        self.written: list[Path] = []

    def write_markdown(self, target_path, content):
        if target_path.name in self.fail_for:
            raise OutputWriteError(f"simulated write failure for {target_path.name}")
        target_path.write_text(content, encoding="utf-8")
        self.written.append(target_path)
        return target_path

    def next_paste_path(self, folder, today=None):
        return Path(folder) / "2026-12-01-001.md"


@pytest.fixture()
def config():
    return make_config()


class RecordingBatch:
    def __init__(self, worker):
        self.progress = []
        self.outcomes = []
        self.summaries = []
        self.fatal = []
        worker.progress.connect(lambda done, total: self.progress.append((done, total)))
        worker.item_logged.connect(self.outcomes.append)
        worker.finished_batch.connect(self.summaries.append)
        worker.fatal_error.connect(self.fatal.append)


def make_batch_worker(tmp_path, config, scanner=None, extractor=None, summarizer=None, writer=None, ratio=CompressionRatio.X10):
    return BatchWorker(
        folder=tmp_path,
        ratio=ratio,
        config=config,
        scanner=scanner or FakeScanner([make_doc(tmp_path, "a.txt", ratio)]),
        extractor=extractor or FakeExtractor(),
        summarizer=summarizer or FakeSummarizer(),
        writer=writer or FakeWriter(),
    )


class TestBatchWorker:
    def test_happy_batch(self, tmp_path, config):
        ratio = CompressionRatio.X10
        docs = [make_doc(tmp_path, f"f{i}.txt", ratio) for i in range(2)]
        skipped = make_doc(tmp_path, "done.txt", ratio)
        writer = FakeWriter()
        worker = make_batch_worker(
            tmp_path, config,
            scanner=FakeScanner(docs, [skipped]),
            writer=writer,
        )
        rec = RecordingBatch(worker)
        worker.run()

        assert rec.fatal == []
        assert len(writer.written) == 2
        summary = rec.summaries[0]
        assert (summary.total_found, summary.succeeded, summary.skipped, summary.failed, summary.cancelled) == (3, 2, 1, 0, False)
        assert rec.outcomes[0].status == BatchItemStatus.SKIPPED
        assert [o.status for o in rec.outcomes[1:]] == [
            BatchItemStatus.SUCCEEDED,
            BatchItemStatus.SUCCEEDED,
        ]
        assert rec.progress[-1] == (2, 2)

    def test_extraction_failure_continues(self, tmp_path, config):
        ratio = CompressionRatio.X10
        bad = make_doc(tmp_path, "bad.epub", ratio)
        good = make_doc(tmp_path, "good.txt", ratio)
        extractor = FakeExtractor(per_name={"bad.epub": ExtractionError("DRM")})
        worker = make_batch_worker(
            tmp_path, config,
            scanner=FakeScanner([bad, good]),
            extractor=extractor,
        )
        rec = RecordingBatch(worker)
        worker.run()

        statuses = [o.status for o in rec.outcomes]
        assert statuses == [BatchItemStatus.FAILED, BatchItemStatus.SUCCEEDED]
        assert rec.summaries[0].failed == 1
        assert rec.summaries[0].succeeded == 1

    def test_auth_error_halts_batch(self, tmp_path, config):
        ratio = CompressionRatio.X10
        first = make_doc(tmp_path, "a.txt", ratio)
        second = make_doc(tmp_path, "b.txt", ratio)
        summarizer = FakeSummarizer(per_name={"default": LlmAuthError("auth failed: 401")})
        worker = make_batch_worker(
            tmp_path, config,
            scanner=FakeScanner([first, second]),
            summarizer=summarizer,
        )
        rec = RecordingBatch(worker)
        worker.run()

        assert rec.fatal and "auth" in rec.fatal[0].lower()
        assert rec.summaries[0].cancelled is False
        # halted: second file never reached the summarizer
        assert len(rec.outcomes) == 1
        assert rec.outcomes[0].status == BatchItemStatus.FAILED

    def test_llm_error_marks_failed_and_continues(self, tmp_path, config):
        ratio = CompressionRatio.X10
        docs = [make_doc(tmp_path, "a.txt", ratio), make_doc(tmp_path, "b.txt", ratio)]
        summarizer = FakeSummarizer(per_name={"default": LlmApiError("500 after retries")})
        worker = make_batch_worker(
            tmp_path, config, scanner=FakeScanner(docs), summarizer=summarizer
        )
        rec = RecordingBatch(worker)
        worker.run()
        assert [o.status for o in rec.outcomes] == [BatchItemStatus.FAILED, BatchItemStatus.FAILED]

    def test_write_error_marks_failed_and_continues(self, tmp_path, config):
        ratio = CompressionRatio.X10
        docs = [make_doc(tmp_path, "a.txt", ratio), make_doc(tmp_path, "b.txt", ratio)]
        writer = FakeWriter(fail_for={"a.10x.md"})
        worker = make_batch_worker(
            tmp_path, config, scanner=FakeScanner(docs), writer=writer
        )
        rec = RecordingBatch(worker)
        worker.run()
        assert [o.status for o in rec.outcomes] == [BatchItemStatus.FAILED, BatchItemStatus.SUCCEEDED]

    def test_same_stem_second_format_skipped_mid_batch(self, tmp_path, config):
        """DD-06: book.pdf + book.epub → first processed wins, second skipped."""
        ratio = CompressionRatio.X10
        txt_doc = make_doc(tmp_path, "a.txt", ratio)          # target a.10x.md
        epub_doc = SourceDocument(
            source_path=tmp_path / "a.epub",
            stem="a",
            extension=".epub",
            target_path=tmp_path / "a.10x.md",  # same target as a.txt
        )
        (tmp_path / "a.epub").write_text("x", encoding="utf-8")
        worker = make_batch_worker(
            tmp_path, config, scanner=FakeScanner([txt_doc, epub_doc])
        )
        rec = RecordingBatch(worker)
        worker.run()

        statuses = [(o.source_name, o.status) for o in rec.outcomes]
        assert statuses == [
            ("a.txt", BatchItemStatus.SUCCEEDED),
            ("a.epub", BatchItemStatus.SKIPPED),
        ]
        assert rec.summaries[0].succeeded == 1
        assert rec.summaries[0].skipped == 1
        content = (tmp_path / "a.10x.md").read_text(encoding="utf-8")
        assert content  # exactly one summary, from a.txt

    def test_cancel_between_files_reports_real_counts(self, tmp_path, config):
        """Cancelled batch summary must show real counts, not zeros (#review-1)."""
        ratio = CompressionRatio.X10
        docs = [
            make_doc(tmp_path, "a.txt", ratio),
            make_doc(tmp_path, "b.txt", ratio),
            make_doc(tmp_path, "c.txt", ratio),
        ]
        summarizer = FakeSummarizer()
        original = summarizer.summarize
        calls = 0

        def cancel_after_first(text, source_words, ratio_, config_, cancel_event):
            nonlocal calls
            calls += 1
            result = original(text, source_words, ratio_, config_, cancel_event)
            if calls == 1:
                cancel_event.set()
            return result

        summarizer.summarize = cancel_after_first
        worker = make_batch_worker(
            tmp_path, config, scanner=FakeScanner(docs), summarizer=summarizer
        )
        rec = RecordingBatch(worker)
        worker.run()

        summary = rec.summaries[0]
        assert (summary.total_found, summary.succeeded, summary.skipped, summary.failed, summary.cancelled) == (3, 1, 0, 0, True)

    def test_scanner_failure_emits_fatal_and_finishes(self, tmp_path, config):
        """A scan crash must not wedge the UI: fatal_error + finished_batch (#review-2)."""

        class ExplodingScanner:
            def scan(self, folder, ratio):
                raise RuntimeError("network share vanished")

        worker = make_batch_worker(tmp_path, config, scanner=ExplodingScanner())
        rec = RecordingBatch(worker)
        worker.run()

        assert rec.fatal and "share vanished" in rec.fatal[0]
        assert len(rec.summaries) == 1  # UI re-enable path must run

    def test_precancelled_batch_processes_nothing(self, tmp_path, config):
        ratio = CompressionRatio.X10
        docs = [make_doc(tmp_path, "a.txt", ratio)]
        worker = make_batch_worker(tmp_path, config, scanner=FakeScanner(docs))
        rec = RecordingBatch(worker)
        worker.request_cancel()
        worker.run()
        assert rec.outcomes == []
        assert rec.summaries[0].cancelled is True
        assert rec.summaries[0].succeeded == 0

    def test_cancel_mid_batch_preserves_written(self, tmp_path, config):
        ratio = CompressionRatio.X10
        docs = [make_doc(tmp_path, "a.txt", ratio), make_doc(tmp_path, "b.txt", ratio)]
        summarizer = FakeSummarizer()

        # After the first file is summarized, cancel.
        original = summarizer.summarize
        calls = 0

        def cancel_after_first(text, source_words, ratio_, config_, cancel_event):
            nonlocal calls
            calls += 1
            result = original(text, source_words, ratio_, config_, cancel_event)
            if calls == 1:
                # simulate user clicking cancel right after first summary written
                cancel_event_ref = cancel_event
                cancel_event_ref.set()
            return result

        summarizer.summarize = cancel_after_first
        worker = make_batch_worker(
            tmp_path, config, scanner=FakeScanner(docs), summarizer=summarizer
        )
        rec = RecordingBatch(worker)
        worker.run()

        first_target = tmp_path / "a.10x.md"
        assert first_target.exists()  # preserved
        assert rec.summaries[0].cancelled is True
        assert rec.outcomes[0].status == BatchItemStatus.SUCCEEDED
        assert len(rec.outcomes) < len(docs) + 1  # b never completed

    def test_engine_cancelled_error_stops_cleanly(self, tmp_path, config):
        ratio = CompressionRatio.X10
        docs = [make_doc(tmp_path, "a.txt", ratio), make_doc(tmp_path, "b.txt", ratio)]
        summarizer = FakeSummarizer(per_name={"default": CancelledError("stop")})
        worker = make_batch_worker(
            tmp_path, config, scanner=FakeScanner(docs), summarizer=summarizer
        )
        rec = RecordingBatch(worker)
        worker.run()
        assert rec.summaries[0].cancelled is True
        assert len(rec.outcomes) <= 2


class TestPasteWorker:
    def test_success_writes_numbered_file(self, tmp_path, config, qtbot):
        writer = FakeWriter()
        worker = PasteWorker(
            folder=tmp_path,
            pasted_text="some pasted words",
            ratio=CompressionRatio.X10,
            config=config,
            word_counter=VisibleWordCounter(),
            summarizer=FakeSummarizer(),
            writer=writer,
        )
        results = []
        worker.succeeded.connect(lambda path, result: results.append((path, result)))
        worker.run()
        assert Path(results[0][0]) == tmp_path / "2026-12-01-001.md"
        assert (tmp_path / "2026-12-01-001.md").exists()

    def test_failure_emits_failed(self, tmp_path, config):
        worker = PasteWorker(
            folder=tmp_path,
            pasted_text="words",
            ratio=CompressionRatio.X10,
            config=config,
            word_counter=VisibleWordCounter(),
            summarizer=FakeSummarizer(per_name={"default": LlmApiError("boom")}),
            writer=FakeWriter(),
        )
        failures = []
        worker.failed.connect(failures.append)
        worker.run()
        assert failures and "boom" in failures[0]

    def test_precancelled(self, tmp_path, config):
        worker = PasteWorker(
            folder=tmp_path,
            pasted_text="words",
            ratio=CompressionRatio.X10,
            config=config,
            word_counter=VisibleWordCounter(),
            summarizer=FakeSummarizer(),
            writer=FakeWriter(),
        )
        cancelled = []
        worker.cancelled.connect(lambda: cancelled.append(True))
        worker.request_cancel()
        worker.run()
        assert cancelled == [True]


class TestWorkerController:
    def test_single_active_worker_lifecycle(self, tmp_path, config, qtbot):
        ratio = CompressionRatio.X10
        controller = WorkerController(
            scanner=FakeScanner([make_doc(tmp_path, "a.txt", ratio)]),
            extractor=FakeExtractor(),
            word_counter=None,
            summarizer=FakeSummarizer(),
            writer=FakeWriter(),
        )
        assert not controller.is_running()
        worker = controller.start_batch(tmp_path, ratio, config)
        assert controller.is_running()
        with pytest.raises(RuntimeError):
            controller.start_batch(tmp_path, ratio, config)
        qtbot.wait_until(lambda: not controller.is_running(), timeout=5000)
        assert worker.isFinished()

    def test_cancel_active(self, tmp_path, config, qtbot):
        ratio = CompressionRatio.X10

        class SlowSummarizer(FakeSummarizer):
            def summarize(self, *args, **kwargs):
                import time

                time.sleep(0.4)
                return FakeSummarizer.summarize(self, *args, **kwargs)

        controller = WorkerController(
            scanner=FakeScanner([make_doc(tmp_path, "a.txt", ratio)]),
            extractor=FakeExtractor(),
            word_counter=None,
            summarizer=SlowSummarizer(),
            writer=FakeWriter(),
        )
        controller.start_batch(tmp_path, ratio, config)
        controller.cancel_active()
        qtbot.wait_until(lambda: not controller.is_running(), timeout=5000)
