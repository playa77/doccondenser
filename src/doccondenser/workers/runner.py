"""WorkerController: owns at most one SourceRunWorker (C-06; design §2.1).

The controller is a thin facade: each start_* method builds a
:class:`PlannedSource` (or a batch scan job) and hands it to the unified
worker; signals are re-broadcast once for every mode.
"""

from pathlib import Path

from PySide6.QtCore import QObject, Signal

from doccondenser.config.store import ConfigStore
from doccondenser.domain.models import (
    AppConfig,
    BatchItemOutcome,
    BatchSummary,
    LengthTarget,
)
from doccondenser.sources.adapters import PasteSource, UrlSource, YouTubeSource
from doccondenser.sources.policies import DailyPolicy, StemPolicy
from doccondenser.web.fetcher import fetch_page
from doccondenser.workers.source_runner import (
    BatchScanJob,
    PlannedSource,
    SourceRunWorker,
)
from doccondenser.youtube.fetcher import fetch_transcript


class WorkerController(QObject):
    """Owns at most one active worker (C-06) and re-broadcasts its signals."""

    stage = Signal(str)
    item_logged = Signal(BatchItemOutcome)
    progress = Signal(int, int)
    finished_batch = Signal(BatchSummary)
    fatal_error = Signal(str)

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
        self._worker: SourceRunWorker | None = None

    def is_running(self) -> bool:
        worker = self._worker
        return (
            worker is not None
            and isinstance(worker, SourceRunWorker)
            and worker.isRunning()
        )

    def start_batch(
        self, folder: Path, targets: list[LengthTarget], config: AppConfig
    ) -> SourceRunWorker:
        if self.is_running():
            raise RuntimeError("A worker is already active; cancel it first.")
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
        )
        return self._track(worker)

    def start_paste(
        self, folder: Path, text: str, targets: list[LengthTarget], config: AppConfig
    ) -> SourceRunWorker:
        plan = [
            PlannedSource(
                PasteSource(text, self._word_counter),
                DailyPolicy(),
                list(targets),
                source_name="pasted text",
            )
        ]
        return self._start_plan(folder, plan, config)

    def start_youtube(
        self, folder: Path, url: str, targets: list[LengthTarget], config: AppConfig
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
        return self._start_plan(folder, plan, config)

    def start_url(
        self, folder: Path, url: str, targets: list[LengthTarget], config: AppConfig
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
        return self._start_plan(folder, plan, config)

    def _start_plan(
        self, folder: Path, plan: list[PlannedSource], config: AppConfig
    ) -> SourceRunWorker:
        if self.is_running():
            raise RuntimeError("A worker is already active; cancel it first.")
        worker = SourceRunWorker(
            folder=folder,
            config=config,
            summarizer=self._summarizer,
            writer=self._writer,
            plan=plan,
        )
        return self._track(worker)

    def cancel_active(self) -> None:
        worker = self._worker
        if isinstance(worker, SourceRunWorker):
            worker.request_cancel()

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
