"""WorkerController: owns at most one SourceRunWorker (C-06; design §2.1).

The controller is a thin facade: each start_* method builds a
:class:`PlannedSource` (or a batch scan job) and hands it to the unified
worker; signals are re-broadcast once for every mode.
"""

import threading
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from doccondenser.config.store import ConfigStore
from doccondenser.domain.models import (
    AppConfig,
    BatchItemOutcome,
    BatchSummary,
    LengthTarget,
)
from doccondenser.engine.transformer import TransformEngine
from doccondenser.engine.suggest import SuggestEngine
from doccondenser.sources.adapters import PasteSource, UrlSource, YouTubeSource
from doccondenser.sources.policies import DailyPolicy, StemPolicy
from doccondenser.web.fetcher import fetch_page
from doccondenser.workers.source_runner import (
    BatchScanJob,
    PlannedSource,
    SourceRunWorker,
)
from doccondenser.workers.research_worker import ResearchRequest, ResearchWorker
from doccondenser.workers.suggest_worker import SuggestWorker, TextProvider
from doccondenser.workers.transform_worker import TextTransformWorker
from doccondenser.youtube.fetcher import fetch_transcript


class WorkerController(QObject):
    """Owns at most one active worker (C-06) and re-broadcasts its signals."""

    stage = Signal(str)
    item_logged = Signal(BatchItemOutcome)
    progress = Signal(int, int)
    finished_batch = Signal(BatchSummary)
    fatal_error = Signal(str)
    transform_succeeded = Signal(object)  # TransformResult
    transform_failed = Signal(str)
    transform_cancelled = Signal()
    suggest_succeeded = Signal(list)
    suggest_failed = Signal(str)
    suggest_cancelled = Signal()
    research_stage = Signal(str)
    research_succeeded = Signal(str, str)  # report_path, copy_path
    research_failed = Signal(str)
    research_cancelled = Signal()

    def __init__(
        self,
        scanner,
        extractor,
        word_counter,
        summarizer,
        writer,
        config_store: ConfigStore | None = None,
        youtube_fetcher=None,
        web_fetcher=None,
        transformer: TransformEngine | None = None,
        suggester: SuggestEngine | None = None,
        hermes_runner_factory=None,
    ) -> None:
        super().__init__()
        self._scanner = scanner
        self._extractor = extractor
        self._word_counter = word_counter
        self._summarizer = summarizer
        self._writer = writer
        self._config_store = config_store
        self._youtube_fetcher = youtube_fetcher or fetch_transcript
        self._web_fetcher = web_fetcher or fetch_page
        self._transformer = transformer
        self._suggester = suggester
        self._hermes_runner_factory = hermes_runner_factory
        self._worker: QThread | None = None

    def is_running(self) -> bool:
        worker = self._worker
        return (
            worker is not None
            and isinstance(worker, QThread)
            and worker.isRunning()
        )

    def _ensure_idle(self) -> None:
        if self.is_running():
            raise RuntimeError("A worker is already active; cancel it first.")

    def start_batch(
        self,
        folder: Path,
        targets: list[LengthTarget],
        config: AppConfig,
        analysis: bool = False,
    ) -> SourceRunWorker:
        self._ensure_idle()
        worker = SourceRunWorker(
            folder=folder,
            config=config,
            summarizer=self._summarizer,
            writer=self._writer,
            scan_job=BatchScanJob(
                scanner=self._scanner,
                extractor=self._extractor,
                targets=list(targets),
            ),
            run_analysis=analysis,
        )
        return self._track(worker)

    def start_paste(
        self,
        folder: Path,
        text: str,
        targets: list[LengthTarget],
        config: AppConfig,
        analysis: bool = False,
    ) -> SourceRunWorker:
        plan = [
            PlannedSource(
                PasteSource(text, self._word_counter, folder, self._writer),
                DailyPolicy(),
                list(targets),
                source_name="pasted text",
            )
        ]
        return self._start_plan(folder, plan, config, analysis=analysis)

    def start_youtube(
        self,
        folder: Path,
        url: str,
        targets: list[LengthTarget],
        config: AppConfig,
        analysis: bool = False,
    ) -> SourceRunWorker:
        plan = [
            PlannedSource(
                YouTubeSource(
                    self._youtube_fetcher,
                    self._writer,
                    self._word_counter,
                    folder,
                    url,
                ),
                StemPolicy(),
                list(targets),
                source_name=url,
            )
        ]
        return self._start_plan(folder, plan, config, analysis=analysis)

    def start_url(
        self,
        folder: Path,
        url: str,
        targets: list[LengthTarget],
        config: AppConfig,
        analysis: bool = False,
    ) -> SourceRunWorker:
        plan = [
            PlannedSource(
                UrlSource(
                    self._web_fetcher,
                    self._writer,
                    self._word_counter,
                    folder,
                    url,
                    exa_key=config.exa_api_key,
                ),
                StemPolicy(),
                list(targets),
                source_name=url,
            )
        ]
        return self._start_plan(folder, plan, config, analysis=analysis)

    def _start_plan(
        self,
        folder: Path,
        plan: list[PlannedSource],
        config: AppConfig,
        analysis: bool = False,
    ) -> SourceRunWorker:
        self._ensure_idle()
        worker = SourceRunWorker(
            folder=folder,
            config=config,
            summarizer=self._summarizer,
            writer=self._writer,
            plan=plan,
            run_analysis=analysis,
        )
        return self._track(worker)

    def start_transform(self, kind: str, text: str, config: AppConfig) -> TextTransformWorker:
        """Run a paste-area transform (``translate`` or ``polish``)."""
        self._ensure_idle()
        if self._transformer is None:
            raise RuntimeError("No transform engine configured.")
        worker = TextTransformWorker(kind, text, config, self._transformer)
        self._worker = worker
        worker.succeeded.connect(self.transform_succeeded)
        worker.failed.connect(self.transform_failed)
        worker.cancelled.connect(self.transform_cancelled)
        worker.finished.connect(self._clear)
        worker.start()
        return worker

    def start_suggest(self, text: TextProvider, config: AppConfig) -> SuggestWorker:
        """Propose research topics (cheap, in-app). Accepts text or a provider."""
        self._ensure_idle()
        if self._suggester is None:
            raise RuntimeError("No suggestion engine configured.")
        worker = SuggestWorker(text, config, self._suggester)
        self._worker = worker
        worker.succeeded.connect(self.suggest_succeeded)
        worker.failed.connect(self.suggest_failed)
        worker.cancelled.connect(self.suggest_cancelled)
        worker.finished.connect(self._clear)
        worker.start()
        return worker

    def start_suggest_for(
        self, kind: str, value: str, config: AppConfig
    ) -> SuggestWorker:
        """Suggest topics for a SOURCE (file/paste/URL/YouTube).

        Materialization (extraction, fetch) happens inside the worker
        thread via a text provider, so the UI never blocks.
        """
        return self.start_suggest(self._suggest_provider(kind, value), config)

    def _suggest_provider(self, kind: str, value: str):
        if kind == "file":
            path = Path(value)

            def read_file() -> str:
                return self._extractor.extract(path).plain_text

            return read_file
        if kind == "paste":
            return lambda: value
        if kind == "url":
            def fetch_page_text() -> str:
                return self._web_fetcher(
                    value, cancel_event=threading.Event()
                ).text

            return fetch_page_text
        if kind == "youtube":
            def fetch_transcript_text() -> str:
                return self._youtube_fetcher(
                    value, language="en", cancel_event=threading.Event()
                ).text

            return fetch_transcript_text
        raise RuntimeError(f"unknown source kind: {kind!r}")

    def start_research(
        self,
        kind: str,
        value: str,
        instructions: str,
        folder: Path,
        config: AppConfig,
    ) -> ResearchWorker:
        """Run the deep-research skill on one source via a Hermes session."""
        self._ensure_idle()
        worker = ResearchWorker(
            ResearchRequest(
                kind=kind, value=value, instructions=instructions, folder=Path(folder)
            ),
            config,
            word_counter=self._word_counter,
            writer=self._writer,
            extractor=self._extractor,
            web_fetcher=self._web_fetcher,
            youtube_fetcher=self._youtube_fetcher,
            hermes_runner_factory=self._hermes_runner_factory,
        )
        self._worker = worker
        worker.stage.connect(self.research_stage)
        worker.succeeded.connect(self.research_succeeded)
        worker.failed.connect(self.research_failed)
        worker.cancelled.connect(self.research_cancelled)
        worker.finished.connect(self._clear)
        worker.start()
        return worker

    def cancel_active(self) -> None:
        worker = self._worker
        if isinstance(worker, QThread):
            request_cancel = getattr(worker, "request_cancel", None)
            if callable(request_cancel):
                request_cancel()

    def _track(self, worker: SourceRunWorker) -> SourceRunWorker:
        self._worker = worker
        worker.stage.connect(self.stage)
        worker.item_logged.connect(self.item_logged)
        worker.progress.connect(self.progress)
        worker.finished_batch.connect(self.finished_batch)
        worker.fatal_error.connect(self.fatal_error)
        worker.finished.connect(self._clear)
        worker.start()
        return worker

    def _clear(self) -> None:
        self._worker = None
