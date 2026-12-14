"""Tests for SourceRunWorker + WorkerController (design §2.1; C-06).

The unified worker replaces BatchWorker/PasteWorker/YouTubeWorker: every
source is a PlannedSource (adapter + policy + targets), every action runs
through the same loop. Behavior pins are ported from the v1.1 worker tests.
"""

from pathlib import Path

import pytest

from doccondenser.domain.errors import (
    ExtractionError,
    HermesRunError,
    LlmApiError,
    LlmAuthError,
    OutputWriteError,
)
from doccondenser.hermes.runner import HermesRunResult
from doccondenser.domain.models import (
    BatchItemStatus,
    ExtractionResult,
    LengthTarget,
    ScanResult,
    SourceDocument,
    SummaryResult,
)
from doccondenser.sources.adapters import PasteSource
from doccondenser.sources.policies import DailyPolicy
from doccondenser.text.word_counter import VisibleWordCounter
from doccondenser.web.fetcher import PageResult
from doccondenser.workers.runner import WorkerController
from doccondenser.workers.source_runner import (
    BatchScanJob,
    PlannedSource,
    SourceRunWorker,
)
from doccondenser.youtube.fetcher import TranscriptResult

from tests.unit.test_summarizer import make_config

X5 = LengthTarget.from_ratio(5)
X10 = LengthTarget.from_ratio(10)
X20 = LengthTarget.from_ratio(20)


def make_doc(folder: Path, name: str, target: LengthTarget) -> SourceDocument:
    source = folder / name
    if not source.exists():
        source.write_text("words", encoding="utf-8")
    return SourceDocument(
        source_path=source,
        stem=source.stem,
        extension=source.suffix,
        target_path=folder / f"{source.stem}.{target.tag}.md",
    )


class FakeScanner:
    """Accepts SourceDocument instances or plain filenames; builds at scan()."""

    def __init__(self, pending, skipped=()):
        self.pending, self.skipped = list(pending), list(skipped)

    def scan(self, folder, target):
        def build(item):
            return item if isinstance(item, SourceDocument) else make_doc(folder, item, target)

        return ScanResult(folder, target, [build(d) for d in self.pending],
                          [build(d) for d in self.skipped])

    def scan_all(self, folder):
        def to_path(item):
            return item.source_path if isinstance(item, SourceDocument) else folder / item

        return [to_path(d) for d in self.pending]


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

    def summarize(self, text, source_words, target, config, cancel_event):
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
        from doccondenser.files.writer import OutputWriter

        return OutputWriter().next_paste_path(folder, today=today)

    def next_paste_txt_path(self, folder, today=None):
        from doccondenser.files.writer import OutputWriter

        return OutputWriter().next_paste_txt_path(folder, today=today)


@pytest.fixture()
def config():
    return make_config()


class Recording:
    def __init__(self, worker):
        self.progress = []
        self.outcomes = []
        self.summaries = []
        self.fatal = []
        self.stages = []
        worker.progress.connect(lambda done, total: self.progress.append((done, total)))
        worker.item_logged.connect(self.outcomes.append)
        worker.finished_batch.connect(self.summaries.append)
        worker.fatal_error.connect(self.fatal.append)
        worker.stage.connect(self.stages.append)


def make_batch_worker(tmp_path, config, scanner=None, extractor=None, summarizer=None,
                     writer=None, targets=None):
    return SourceRunWorker(
        folder=tmp_path,
        config=config,
        summarizer=summarizer or FakeSummarizer(),
        writer=writer or FakeWriter(),
        scan_job=BatchScanJob(
            scanner=scanner or FakeScanner(["a.txt"]),
            extractor=extractor or FakeExtractor(),
            targets=targets if targets is not None else [X10],
        ),
    )


def make_paste_worker(tmp_path, config, text="some pasted words", summarizer=None,
                      writer=None, targets=None):
    plan = [
        PlannedSource(
            PasteSource(text, VisibleWordCounter(), tmp_path, writer or FakeWriter()),
            DailyPolicy(),
            targets if targets is not None else [X10],
            source_name="pasted text",
        )
    ]
    return SourceRunWorker(
        folder=tmp_path,
        config=config,
        summarizer=summarizer or FakeSummarizer(),
        writer=writer or FakeWriter(),
        plan=plan,
    )


class TestBatchRuns:
    def test_happy_batch(self, tmp_path, config):
        docs = ["a.txt", "b.txt"]
        skipped = ["done.txt"]
        writer = FakeWriter()
        worker = make_batch_worker(
            tmp_path, config,
            scanner=FakeScanner(docs, skipped),
            writer=writer,
        )
        rec = Recording(worker)
        worker.run()

        assert rec.fatal == []
        assert [p.name for p in writer.written] == [
            "a.source.md", "a.10x.md", "b.source.md", "b.10x.md",
        ]
        summary = rec.summaries[0]
        assert (summary.total_found, summary.succeeded, summary.skipped, summary.failed, summary.cancelled) == (3, 2, 1, 0, False)
        assert rec.outcomes[0].status == BatchItemStatus.SKIPPED
        assert [o.status for o in rec.outcomes[1:]] == [
            BatchItemStatus.SUCCEEDED,
            BatchItemStatus.SUCCEEDED,
        ]
        assert rec.outcomes[1].tag == "10x"
        assert rec.outcomes[1].source_name == "a.txt"
        assert rec.progress[-1] == (2, 2)

    def test_multi_target_summarizes_each_selected_target(self, tmp_path, config):
        worker = make_batch_worker(
            tmp_path, config,
            scanner=FakeScanner(["a.txt"]),
            targets=[X5, X10],
        )
        rec = Recording(worker)
        worker.run()

        statuses = [(o.source_name, o.tag, o.status) for o in rec.outcomes]
        assert statuses == [
            ("a.txt", "5x", BatchItemStatus.SUCCEEDED),
            ("a.txt", "10x", BatchItemStatus.SUCCEEDED),
        ]
        assert (tmp_path / "a.5x.md").exists()
        assert (tmp_path / "a.10x.md").exists()
        summary = rec.summaries[0]
        assert (summary.total_found, summary.succeeded, summary.skipped, summary.cancelled) == (2, 2, 0, False)
        assert rec.progress[-1] == (2, 2)

    def test_words_target_writes_w_tag_file(self, tmp_path, config):
        worker = make_batch_worker(
            tmp_path, config,
            scanner=FakeScanner(["a.txt"]),
            targets=[LengthTarget.from_words(300)],
        )
        rec = Recording(worker)
        worker.run()

        assert (tmp_path / "a.300w.md").exists()
        assert rec.outcomes[0].tag == "300w"
        assert rec.summaries[0].succeeded == 1

    def test_multi_target_skips_existing_per_target(self, tmp_path, config):
        (tmp_path / "a.5x.md").write_text("existing", encoding="utf-8")
        worker = make_batch_worker(
            tmp_path, config,
            scanner=FakeScanner(["a.txt"]),
            targets=[X5, X10],
        )
        rec = Recording(worker)
        worker.run()

        statuses = [(o.source_name, o.tag, o.status) for o in rec.outcomes]
        assert statuses == [
            ("a.txt", "5x", BatchItemStatus.SKIPPED),
            ("a.txt", "10x", BatchItemStatus.SUCCEEDED),
        ]
        assert (tmp_path / "a.10x.md").exists()

    def test_extraction_failure_continues(self, tmp_path, config):
        extractor = FakeExtractor(per_name={"bad.epub": ExtractionError("DRM")})
        worker = make_batch_worker(
            tmp_path, config,
            scanner=FakeScanner(["bad.epub", "good.txt"]),
            extractor=extractor,
        )
        rec = Recording(worker)
        worker.run()

        statuses = [o.status for o in rec.outcomes]
        assert statuses == [BatchItemStatus.FAILED, BatchItemStatus.SUCCEEDED]
        assert rec.summaries[0].failed == 1
        assert rec.summaries[0].succeeded == 1

    def test_auth_error_halts_run(self, tmp_path, config):
        summarizer = FakeSummarizer(per_name={"default": LlmAuthError("auth failed: 401")})
        worker = make_batch_worker(
            tmp_path, config,
            scanner=FakeScanner(["a.txt", "b.txt"]),
            summarizer=summarizer,
        )
        rec = Recording(worker)
        worker.run()

        assert rec.fatal and "auth" in rec.fatal[0].lower()
        assert rec.summaries[0].cancelled is False
        # halted: second file never reached the summarizer
        assert len(rec.outcomes) == 1
        assert rec.outcomes[0].status == BatchItemStatus.FAILED

    def test_llm_error_marks_failed_and_continues(self, tmp_path, config):
        summarizer = FakeSummarizer(per_name={"default": LlmApiError("500 after retries")})
        worker = make_batch_worker(
            tmp_path, config, scanner=FakeScanner(["a.txt", "b.txt"]), summarizer=summarizer
        )
        rec = Recording(worker)
        worker.run()
        assert [o.status for o in rec.outcomes] == [BatchItemStatus.FAILED, BatchItemStatus.FAILED]

    def test_write_error_marks_failed_and_continues(self, tmp_path, config):
        writer = FakeWriter(fail_for={"a.10x.md"})
        worker = make_batch_worker(
            tmp_path, config, scanner=FakeScanner(["a.txt", "b.txt"]), writer=writer
        )
        rec = Recording(worker)
        worker.run()
        assert [o.status for o in rec.outcomes] == [BatchItemStatus.FAILED, BatchItemStatus.SUCCEEDED]

    def test_same_stem_second_format_skipped_mid_run(self, tmp_path, config):
        """DD-06: book.pdf + book.epub → first processed wins, second skipped."""
        txt_doc = make_doc(tmp_path, "a.txt", X10)  # target a.10x.md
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
        rec = Recording(worker)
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

    def test_precancelled_run_processes_nothing(self, tmp_path, config):
        worker = make_batch_worker(tmp_path, config, scanner=FakeScanner(["a.txt"]))
        rec = Recording(worker)
        worker.request_cancel()
        worker.run()
        assert rec.outcomes == []
        assert rec.summaries[0].cancelled is True
        assert rec.summaries[0].succeeded == 0

    def test_cancel_between_files_reports_real_counts(self, tmp_path, config):
        docs = ["a.txt", "b.txt", "c.txt"]
        summarizer = FakeSummarizer()
        original = summarizer.summarize
        calls = 0

        def cancel_after_first(text, source_words, target, config_, cancel_event):
            nonlocal calls
            calls += 1
            result = original(text, source_words, target, config_, cancel_event)
            if calls == 1:
                cancel_event.set()
            return result

        summarizer.summarize = cancel_after_first
        worker = make_batch_worker(
            tmp_path, config, scanner=FakeScanner(docs), summarizer=summarizer
        )
        rec = Recording(worker)
        worker.run()

        summary = rec.summaries[0]
        assert (summary.total_found, summary.succeeded, summary.skipped, summary.failed, summary.cancelled) == (3, 1, 0, 0, True)

    def test_cancel_between_files_no_extra_outcomes(self, tmp_path, config):
        """Cancel while file 2 is pending: one SUCCEEDED, run stops, no bogus outcome."""

        class CancelAfterFirst(FakeSummarizer):
            def __init__(self):
                super().__init__()
                self.calls = 0

            def summarize(self, text, source_words, target, config_, cancel_event):
                self.calls += 1
                result = super().summarize(text, source_words, target, config_, cancel_event)
                if self.calls == 1:
                    cancel_event.set()
                return result

        worker = make_batch_worker(
            tmp_path, config,
            scanner=FakeScanner(["a.txt", "b.txt"]),
            summarizer=CancelAfterFirst(),
        )
        rec = Recording(worker)
        worker.run()

        assert [o.status for o in rec.outcomes] == [BatchItemStatus.SUCCEEDED]
        assert rec.summaries[0].cancelled is True

    def test_scanner_failure_emits_fatal_and_finishes(self, tmp_path, config):
        class ExplodingScanner:
            def scan(self, folder, target):
                raise RuntimeError("network share vanished")

        worker = make_batch_worker(tmp_path, config, scanner=ExplodingScanner())
        rec = Recording(worker)
        worker.run()

        assert rec.fatal and "share vanished" in rec.fatal[0]
        assert len(rec.summaries) == 1  # UI re-enable path must run


class TestPasteRuns:
    def test_multi_target_paste_writes_one_file_per_target(self, tmp_path, config):
        from datetime import date

        writer = FakeWriter()
        worker = make_paste_worker(
            tmp_path, config, targets=[X5, X10], writer=writer
        )
        rec = Recording(worker)
        worker.run()
        today = date.today().isoformat()  # paste paths use the real current date
        assert [p.name for p in writer.written] == [
            f"{today}-001.txt", f"{today}-001.source.md",
            f"{today}-001.md", f"{today}-002.md",
        ]
        assert rec.summaries[0].succeeded == 2
        assert [o.tag for o in rec.outcomes] == ["5x", "10x"]

    def test_failure_emits_failed_outcome_and_continues(self, tmp_path, config):
        worker = make_paste_worker(
            tmp_path, config,
            summarizer=FakeSummarizer(per_name={"default": LlmApiError("boom")}),
            targets=[X5, X10],
        )
        rec = Recording(worker)
        worker.run()
        assert [o.status for o in rec.outcomes] == [BatchItemStatus.FAILED, BatchItemStatus.FAILED]
        assert "boom" in rec.outcomes[0].message
        assert rec.fatal == []

    def test_precancelled(self, tmp_path, config):
        worker = make_paste_worker(tmp_path, config)
        rec = Recording(worker)
        worker.request_cancel()
        worker.run()
        assert rec.summaries[0].cancelled is True
        assert rec.outcomes == []


class TestUrlRuns:
    def test_url_run_fetches_and_summarizes_per_target(self, tmp_path, config):
        def fake_fetch(url, *, cancel_event=None, exa_key="", on_stage=None):
            if on_stage:
                on_stage("Fetched the page")
            return PageResult(title="An Article", text="page words here\n")

        plan = [
            PlannedSource(
                _make_url_adapter(fake_fetch, tmp_path),
                _stem_policy(),
                [X5, X10],
                source_name="https://example.com/a",
            )
        ]
        worker = SourceRunWorker(
            folder=tmp_path, config=config,
            summarizer=FakeSummarizer(), writer=FakeWriter(), plan=plan,
        )
        rec = Recording(worker)
        worker.run()

        assert any("Fetched the page" in s for s in rec.stages)
        assert (tmp_path / "An Article.txt").exists()
        assert (tmp_path / "An Article.5x.md").exists()
        assert (tmp_path / "An Article.10x.md").exists()
        assert rec.summaries[0].succeeded == 2

    def test_fetch_failure_emits_failed_outcome(self, tmp_path, config):
        from doccondenser.domain.errors import WebFetchError

        def fake_fetch(url, *, cancel_event=None, exa_key="", on_stage=None):
            raise WebFetchError("page fetch failed (HTTP 403)")

        plan = [
            PlannedSource(
                _make_url_adapter(fake_fetch, tmp_path),
                _stem_policy(),
                [X10],
                source_name="https://example.com/a",
            )
        ]
        worker = SourceRunWorker(
            folder=tmp_path, config=config,
            summarizer=FakeSummarizer(), writer=FakeWriter(), plan=plan,
        )
        rec = Recording(worker)
        worker.run()

        assert [o.status for o in rec.outcomes] == [BatchItemStatus.FAILED]
        assert "403" in rec.outcomes[0].message
        assert rec.summaries[0].failed == 1


def _make_url_adapter(fetcher, folder):
    from doccondenser.sources.adapters import UrlSource

    return UrlSource(fetcher, FakeWriter(), VisibleWordCounter(), folder, "https://example.com/a")


def _stem_policy():
    from doccondenser.sources.policies import StemPolicy

    return StemPolicy()


class TestYouTubeAlignment:
    def test_youtube_summary_skip_if_exists(self, tmp_path, config):
        """v1.2 alignment: an existing `<title>.10x.md` is skipped, not overwritten."""
        (tmp_path / "Test Video.txt").write_text("hello world\n", encoding="utf-8")
        (tmp_path / "Test Video.10x.md").write_text("old summary", encoding="utf-8")

        def fake_fetch(url, *, language="en", cancel_event=None, folder=None, on_throttle=None):
            return TranscriptResult(
                video_id="dQw4W9WgXcQ", title="Test Video",
                text="hello world\n", language_code="en", generated=False, reused=True,
            )

        from doccondenser.sources.adapters import YouTubeSource

        plan = [
            PlannedSource(
                YouTubeSource(fake_fetch, FakeWriter(), VisibleWordCounter(), tmp_path,
                              "https://youtu.be/dQw4W9WgXcQ"),
                _stem_policy(),
                [X10],
                source_name="https://youtu.be/dQw4W9WgXcQ",
            )
        ]
        worker = SourceRunWorker(
            folder=tmp_path, config=config,
            summarizer=FakeSummarizer(), writer=FakeWriter(), plan=plan,
        )
        rec = Recording(worker)
        worker.run()

        assert [o.status for o in rec.outcomes] == [BatchItemStatus.SKIPPED]
        assert (tmp_path / "Test Video.10x.md").read_text(encoding="utf-8") == "old summary"


class TestWorkerController:
    def _controller(self, **overrides):
        kwargs = dict(
            scanner=FakeScanner(["a.txt"]),
            extractor=FakeExtractor(),
            word_counter=VisibleWordCounter(),
            summarizer=FakeSummarizer(),
            writer=FakeWriter(),
        )
        kwargs.update(overrides)
        return WorkerController(**kwargs)

    def test_single_active_worker_lifecycle(self, tmp_path, config, qtbot):
        controller = self._controller()
        assert not controller.is_running()
        worker = controller.start_batch(tmp_path, [X10], config)
        assert controller.is_running()
        with pytest.raises(RuntimeError):
            controller.start_batch(tmp_path, [X10], config)
        qtbot.wait_until(lambda: not controller.is_running(), timeout=5000)
        assert worker.isFinished()

    def test_cancel_active(self, tmp_path, config, qtbot):
        class SlowSummarizer(FakeSummarizer):
            def summarize(self, *args, **kwargs):
                import time

                time.sleep(0.4)
                return FakeSummarizer.summarize(self, *args, **kwargs)

        controller = self._controller(summarizer=SlowSummarizer())
        controller.start_batch(tmp_path, [X10], config)
        controller.cancel_active()
        qtbot.wait_until(lambda: not controller.is_running(), timeout=5000)

    def test_start_youtube_runs_and_finishes(self, tmp_path, config, qtbot):
        def fake_fetch(url, *, language="en", cancel_event=None, folder=None, on_throttle=None):
            return TranscriptResult(
                video_id="dQw4W9WgXcQ", title="Test Video",
                text="hello world\n", language_code="en", generated=False,
            )

        controller = self._controller(youtube_fetcher=fake_fetch)
        stages = []
        outcomes = []
        summaries = []
        controller.stage.connect(stages.append)
        controller.item_logged.connect(outcomes.append)
        controller.finished_batch.connect(summaries.append)

        controller.start_youtube(
            tmp_path, "https://youtu.be/dQw4W9WgXcQ", [X10], config
        )
        qtbot.wait_until(lambda: not controller.is_running(), timeout=10000)

        assert any("Fetching transcript" in s for s in stages)
        assert [o.status for o in outcomes] == [BatchItemStatus.SUCCEEDED]
        assert summaries[0].succeeded == 1
        assert (tmp_path / "Test Video.10x.md").exists()

    def test_start_url_uses_web_fetcher_and_config_exa_key(self, tmp_path, config, qtbot):
        seen = {}

        def fake_web(url, *, cancel_event=None, exa_key="", on_stage=None):
            seen["url"] = url
            seen["exa_key"] = exa_key
            return PageResult(title="A Page", text="words on the page\n")

        controller = self._controller(web_fetcher=fake_web)
        keyed = make_config()
        keyed = config.__class__(**{**config.__dict__, "exa_api_key": "exa-k"})
        controller.start_url(tmp_path, "https://example.com/a", [X10], keyed)
        qtbot.wait_until(lambda: not controller.is_running(), timeout=10000)

        assert seen == {"url": "https://example.com/a", "exa_key": "exa-k"}
        assert (tmp_path / "A Page.txt").exists()
        assert (tmp_path / "A Page.10x.md").exists()


class FakeHermesRunner:
    """Test double for HermesRunner: scripts report creation or failure."""

    def __init__(self, command):
        self.command = command
        self.runs = []

    def resolve(self):
        if self.command == "missing":
            raise HermesRunError("Hermes CLI 'missing' not found on PATH")
        return "/fake/hermes"

    def run(self, spec, cancel_event, on_line):
        self.runs.append(spec)
        if self.command == "fail":
            return HermesRunResult(ok=False, error="Hermes exited with code 1")
        if self.command == "cancel":
            return HermesRunResult(ok=False, error="Cancelled", cancelled=True)
        on_line("working in the child session")
        spec.report_path.parent.mkdir(parents=True, exist_ok=True)
        spec.report_path.write_text(
            "# Report\n\n## Bottom line\n\nThe judgment text here.\n", encoding="utf-8"
        )
        return HermesRunResult(ok=True)


def make_analysis_worker(tmp_path, config, runner, plan=None, targets=None,
                         run_analysis=True, scanner=None):
    return SourceRunWorker(
        folder=tmp_path,
        config=config,
        summarizer=FakeSummarizer(),
        writer=FakeWriter(),
        plan=plan,
        scan_job=BatchScanJob(
            scanner=scanner or FakeScanner(["a.txt"]),
            extractor=FakeExtractor(),
            targets=targets if targets is not None else [],
        ) if plan is None else None,
        run_analysis=run_analysis,
        hermes_runner_factory=lambda command: runner,
    )


class TestAnalysisIntegration:
    def test_analysis_success_copies_report_and_logs_bottom_line(self, tmp_path, config):
        runner = FakeHermesRunner("ok")
        worker = make_analysis_worker(tmp_path, config, runner)
        rec = Recording(worker)
        worker.run()

        assert (tmp_path / "a.analysis.md").exists()
        assert any("The judgment text here." in s for s in rec.stages)
        assert [o.status for o in rec.outcomes] == [BatchItemStatus.SUCCEEDED]
        assert "analysis report" in rec.outcomes[0].message
        assert len(runner.runs) == 1
        assert "intelligence-analysis skill" in runner.runs[0].prompt
        assert runner.runs[0].slug == "a-analysis"

    def test_analysis_skips_existing_copy(self, tmp_path, config):
        (tmp_path / "a.txt").write_text("words", encoding="utf-8")
        (tmp_path / "a.analysis.md").write_text("old analysis", encoding="utf-8")
        runner = FakeHermesRunner("ok")
        worker = make_analysis_worker(tmp_path, config, runner)
        rec = Recording(worker)
        worker.run()

        assert runner.runs == []
        assert [o.status for o in rec.outcomes] == [BatchItemStatus.SKIPPED]
        assert (tmp_path / "a.analysis.md").read_text(encoding="utf-8") == "old analysis"

    def test_analysis_dedupes_across_targets(self, tmp_path, config):
        runner = FakeHermesRunner("ok")
        worker = make_analysis_worker(
            tmp_path, config, runner, targets=[X5, X10]
        )
        rec = Recording(worker)
        worker.run()

        assert len(runner.runs) == 1  # one Hermes session, not one per target
        statuses = [o.status for o in rec.outcomes]
        assert statuses.count(BatchItemStatus.SUCCEEDED) == 3  # 1 analysis + 2 summaries
        assert (tmp_path / "a.5x.md").exists()
        assert (tmp_path / "a.10x.md").exists()

    def test_missing_cli_fails_source_and_run_continues(self, tmp_path, config):
        runner = FakeHermesRunner("missing")
        worker = make_analysis_worker(
            tmp_path, config, runner, targets=[X10], scanner=FakeScanner(["a.txt", "b.txt"])
        )
        rec = Recording(worker)
        worker.run()

        statuses = [o.status for o in rec.outcomes]
        assert statuses.count(BatchItemStatus.FAILED) >= 1  # analysis failures
        assert statuses.count(BatchItemStatus.SUCCEEDED) == 2  # summaries still ran
        assert rec.fatal == []

    def test_analysis_failure_fails_source_not_run(self, tmp_path, config):
        runner = FakeHermesRunner("fail")
        worker = make_analysis_worker(tmp_path, config, runner, targets=[X10])
        rec = Recording(worker)
        worker.run()

        statuses = [o.status for o in rec.outcomes]
        assert BatchItemStatus.FAILED in statuses
        assert BatchItemStatus.SUCCEEDED in statuses  # the summary still succeeded
        assert not (tmp_path / "a.analysis.md").exists()

    def test_cancel_during_analysis_stops_run(self, tmp_path, config):
        runner = FakeHermesRunner("cancel")
        worker = make_analysis_worker(tmp_path, config, runner, targets=[X10])
        rec = Recording(worker)
        worker.run()

        assert rec.summaries[0].cancelled is True
        assert not (tmp_path / "a.10x.md").exists()  # never reached summaries

    def test_paste_analysis_saves_source_txt_first(self, tmp_path, config):
        from datetime import date

        runner = FakeHermesRunner("ok")
        plan = [
            PlannedSource(
                PasteSource(
                    "pasted words to analyze", VisibleWordCounter(), tmp_path, FakeWriter()
                ),
                DailyPolicy(),
                [],
                source_name="pasted text",
            )
        ]
        worker = make_analysis_worker(tmp_path, config, runner, plan=plan)
        worker.run()

        today = date.today().isoformat()
        assert (tmp_path / f"{today}-001.txt").exists()
        assert (tmp_path / f"{today}-001.source.md").exists()
        assert (tmp_path / f"{today}-001.analysis.md").exists()

    def test_analysis_only_folder_run_uses_scan_all(self, tmp_path, config):
        (tmp_path / "one.txt").write_text("words", encoding="utf-8")
        (tmp_path / "two.txt").write_text("more", encoding="utf-8")

        class ScanAllScanner(FakeScanner):
            def scan(self, folder, target):
                raise AssertionError("scan() must not be called for analysis-only")

            def scan_all(self, folder):
                from doccondenser.files.scanner import is_self_generated

                return sorted(
                    p for p in Path(folder).iterdir()
                    if p.is_file() and p.suffix == ".txt"
                    and not is_self_generated(p.name)
                )

        runner = FakeHermesRunner("ok")
        worker = make_analysis_worker(
            tmp_path, config, runner, targets=[], scanner=ScanAllScanner([])
        )
        rec = Recording(worker)
        worker.run()

        assert len(runner.runs) == 2
        assert (tmp_path / "one.analysis.md").exists()
        assert (tmp_path / "two.analysis.md").exists()
        assert rec.summaries[0].succeeded == 2
