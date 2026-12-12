"""Sequential QThread workers (tech spec §8.11; FR-10, C-06; v2 multi-ratio)."""

from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, QThread, Signal

from doccondenser.config.store import ConfigStore
from doccondenser.domain.errors import (
    CancelledError,
    DocCondenserError,
    ExtractionError,
    LlmApiError,
    LlmAuthError,
    OutputWriteError,
)
from doccondenser.domain.models import (
    AppConfig,
    BatchItemOutcome,
    BatchItemStatus,
    BatchSummary,
    CompressionRatio,
    ExtractionResult,
    LengthTarget,
    SourceDocument,
    SummaryResult,
)
from doccondenser.files.extractor import DocumentExtractor
from doccondenser.files.scanner import DirectoryScanner
from doccondenser.files.writer import OutputWriter
from doccondenser.text.word_counter import VisibleWordCounter
from doccondenser.youtube.fetcher import fetch_transcript
from doccondenser.youtube.worker import YouTubeWorker


class BatchWorker(QThread):
    """Processes one folder at every selected ratio, strictly sequentially (C-06).

    For each selected ratio (in order), sources whose ``<stem>.<ratio>x.md``
    already exists are skipped (FR-05); every other supported source is
    extracted, summarized at that ratio, and written (FR-04).
    """

    progress = Signal(int, int)
    item_logged = Signal(BatchItemOutcome)
    finished_batch = Signal(BatchSummary)
    fatal_error = Signal(str)

    def __init__(
        self,
        folder: Path,
        ratios: list[CompressionRatio],
        config: AppConfig,
        scanner: DirectoryScanner,
        extractor: DocumentExtractor,
        summarizer,
        writer: OutputWriter,
    ) -> None:
        super().__init__()
        self._folder = Path(folder)
        self._ratios = list(ratios)
        self._config = config
        self._scanner = scanner
        self._extractor = extractor
        self._summarizer = summarizer
        self._writer = writer
        self._cancel = Event()

    def request_cancel(self) -> None:
        self._cancel.set()

    @property
    def cancel_event(self) -> Event:
        return self._cancel

    def run(self) -> None:
        total_found = succeeded = failed = skipped = 0
        try:
            if self._cancel.is_set():
                self.finished_batch.emit(BatchSummary(0, 0, 0, 0, True))
                return

            # Scan every selected ratio up-front: one cheap pass per ratio,
            # so the progress bar spans the whole multi-ratio run.
            plan: list[tuple[SourceDocument, CompressionRatio]] = []
            for ratio in self._ratios:
                self._check_cancel()
                scan = self._scanner.scan(
                    self._folder, LengthTarget.from_ratio(ratio.value)
                )
                total_found += len(scan.pending) + len(scan.skipped_existing)
                for document in scan.skipped_existing:
                    skipped += 1
                    self.item_logged.emit(self._skipped(document, ratio))
                for document in scan.pending:
                    plan.append((document, ratio))

            done = 0
            for document, ratio in plan:
                self._check_cancel()
                if document.target_path.exists():
                    # Another source with the same stem was summarized earlier
                    # in this same run (DD-06: first format wins).
                    skipped += 1
                    self.item_logged.emit(self._skipped(document, ratio))
                    continue
                try:
                    outcome = self._process_document(document, ratio)
                except LlmAuthError as exc:
                    # Fail fast: halt the run to avoid burning guaranteed-bad
                    # requests (design §9).
                    self.fatal_error.emit(str(exc))
                    self.item_logged.emit(self._failed(document, ratio, str(exc)))
                    self.finished_batch.emit(
                        BatchSummary(total_found, succeeded, skipped, failed + 1, False)
                    )
                    return
                self.item_logged.emit(outcome)
                done += 1
                self.progress.emit(done, len(plan))
                if outcome.status == BatchItemStatus.SUCCEEDED:
                    succeeded += 1
                elif outcome.status == BatchItemStatus.FAILED:
                    failed += 1
                elif outcome.status == BatchItemStatus.CANCELLED:
                    self.finished_batch.emit(
                        BatchSummary(total_found, succeeded, skipped, failed, True)
                    )
                    return

            self.finished_batch.emit(
                BatchSummary(
                    total_found=total_found,
                    succeeded=succeeded,
                    skipped=skipped,
                    failed=failed,
                    cancelled=False,
                )
            )
        except CancelledError:
            # Real counts: files completed before the cancel are work done.
            self.finished_batch.emit(
                BatchSummary(total_found, succeeded, skipped, failed, True)
            )
        except Exception as exc:
            # A scan/read crash (e.g. network share vanished) must never wedge
            # the UI: report fatal and re-enable controls.
            self.fatal_error.emit(f"Scan failed: {exc}")
            self.finished_batch.emit(BatchSummary(0, 0, 0, 0, False))

    # -- helpers -------------------------------------------------------------

    @staticmethod
    def _skipped(document, ratio: CompressionRatio) -> BatchItemOutcome:
        return BatchItemOutcome(
            source_name=document.source_path.name,
            target_name=document.target_path.name,
            status=BatchItemStatus.SKIPPED,
            message="summary already exists",
            actual_visible_words=None,
            target_visible_words=None,
            within_tolerance=None,
            ratio=ratio.value,
        )

    @staticmethod
    def _failed(document, ratio: CompressionRatio, message: str) -> BatchItemOutcome:
        return BatchItemOutcome(
            source_name=document.source_path.name,
            target_name=document.target_path.name,
            status=BatchItemStatus.FAILED,
            message=message,
            actual_visible_words=None,
            target_visible_words=None,
            within_tolerance=None,
            ratio=ratio.value,
        )

    def _check_cancel(self) -> None:
        if self._cancel.is_set():
            raise CancelledError("Batch cancelled.")

    def _process_document(
        self, document: SourceDocument, ratio: CompressionRatio
    ) -> BatchItemOutcome:
        try:
            extraction: ExtractionResult = self._extractor.extract(document.source_path)
            result: SummaryResult = self._summarizer.summarize(
                extraction.plain_text,
                extraction.source_visible_words,
                LengthTarget.from_ratio(ratio.value),
                self._config,
                self._cancel,
            )
            self._writer.write_markdown(document.target_path, result.markdown_content)
        except CancelledError:
            return BatchItemOutcome(
                source_name=document.source_path.name,
                target_name=document.target_path.name,
                status=BatchItemStatus.CANCELLED,
                message="cancelled before completion",
                actual_visible_words=None,
                target_visible_words=None,
                within_tolerance=None,
                ratio=ratio.value,
            )
        except LlmAuthError:
            raise  # propagates to run(): emits fatal_error and halts the run
        except (ExtractionError, LlmApiError, OutputWriteError, DocCondenserError) as exc:
            return self._failed(document, ratio, str(exc))
        except Exception as exc:  # defensive: never crash the run
            return self._failed(document, ratio, f"unexpected error: {exc}")

        message = (
            f"{result.actual_visible_words}w / target {result.target_visible_words}w"
        )
        if not result.within_tolerance:
            message += " (warning: ratio off-target)"
        return BatchItemOutcome(
            source_name=document.source_path.name,
            target_name=document.target_path.name,
            status=BatchItemStatus.SUCCEEDED,
            message=message,
            actual_visible_words=result.actual_visible_words,
            target_visible_words=result.target_visible_words,
            within_tolerance=result.within_tolerance,
            ratio=ratio.value,
        )


class PasteWorker(QThread):
    """Summarizes pasted text at every selected ratio, one daily-numbered
    file per ratio (FR-09); paste filenames carry no ratio, so the daily
    counter sequences the per-ratio files."""

    succeeded = Signal(str, SummaryResult)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(
        self,
        folder: Path,
        pasted_text: str,
        ratios: list[CompressionRatio],
        config: AppConfig,
        word_counter: VisibleWordCounter,
        summarizer,
        writer: OutputWriter,
    ) -> None:
        super().__init__()
        self._folder = Path(folder)
        self._text = pasted_text
        self._ratios = list(ratios)
        self._config = config
        self._word_counter = word_counter
        self._summarizer = summarizer
        self._writer = writer
        self._cancel = Event()

    def request_cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        if self._cancel.is_set():
            self.cancelled.emit()
            return
        try:
            source_words = self._word_counter.count_plain_words(self._text)
            for ratio in self._ratios:
                if self._cancel.is_set():
                    raise CancelledError("Cancelled before write.")
                try:
                    result = self._summarizer.summarize(
                        self._text, source_words,
                        LengthTarget.from_ratio(ratio.value),
                        self._config, self._cancel,
                    )
                    if self._cancel.is_set():
                        raise CancelledError("Cancelled before write.")
                    target_path = self._writer.next_paste_path(self._folder)
                    self._writer.write_markdown(target_path, result.markdown_content)
                except CancelledError:
                    raise
                except DocCondenserError as exc:
                    self.failed.emit(str(exc))  # per-ratio failure; keep going
                except Exception as exc:  # defensive
                    self.failed.emit(f"unexpected error: {exc}")
                else:
                    self.succeeded.emit(str(target_path), result)
        except CancelledError:
            self.cancelled.emit()
        except Exception as exc:  # defensive: errors outside the per-ratio loop
            self.failed.emit(f"unexpected error: {exc}")


class WorkerController(QObject):
    """Owns at most one active worker (C-06) and re-broadcasts its signals."""

    progress = Signal(int, int)
    item_logged = Signal(BatchItemOutcome)
    finished_batch = Signal(BatchSummary)
    fatal_error = Signal(str)
    paste_succeeded = Signal(str, SummaryResult)
    paste_failed = Signal(str)
    paste_cancelled = Signal()
    youtube_stage = Signal(str)
    youtube_transcript_saved = Signal(str)
    youtube_succeeded = Signal(str, SummaryResult)
    youtube_failed = Signal(str)
    youtube_cancelled = Signal()
    youtube_finished = Signal()  # re-broadcast of the worker thread finishing

    def __init__(
        self,
        scanner: DirectoryScanner,
        extractor: DocumentExtractor,
        word_counter: VisibleWordCounter,
        summarizer,
        writer: OutputWriter,
        config_store: ConfigStore | None = None,
        youtube_fetcher=None,
    ) -> None:
        super().__init__()
        self._scanner = scanner
        self._extractor = extractor
        self._word_counter = word_counter
        self._summarizer = summarizer
        self._writer = writer
        self._config_store = config_store
        self._youtube_fetcher = youtube_fetcher or fetch_transcript
        self._worker: QThread | None = None

    def is_running(self) -> bool:
        worker = self._worker
        return (
            worker is not None
            and isinstance(worker, (BatchWorker, PasteWorker, YouTubeWorker))
            and worker.isRunning()
        )

    def start_batch(
        self, folder: Path, ratios: list[CompressionRatio], config: AppConfig
    ) -> BatchWorker:
        if self.is_running():
            raise RuntimeError("A worker is already active; cancel it first.")
        worker = BatchWorker(
            folder=folder,
            ratios=list(ratios),
            config=config,
            scanner=self._scanner,
            extractor=self._extractor,
            summarizer=self._summarizer,
            writer=self._writer,
        )
        self._track(worker)
        worker.start()
        return worker

    def start_paste(
        self, folder: Path, text: str, ratios: list[CompressionRatio], config: AppConfig
    ) -> PasteWorker:
        if self.is_running():
            raise RuntimeError("A worker is already active; cancel it first.")
        worker = PasteWorker(
            folder=folder,
            pasted_text=text,
            ratios=list(ratios),
            config=config,
            word_counter=self._word_counter,
            summarizer=self._summarizer,
            writer=self._writer,
        )
        self._track(worker)
        worker.start()
        return worker

    def start_youtube(
        self, folder: Path, url: str, ratios: list[CompressionRatio], config: AppConfig
    ) -> YouTubeWorker:
        if self.is_running():
            raise RuntimeError("A worker is already active; cancel it first.")
        worker = YouTubeWorker(
            folder=folder,
            url=url,
            ratios=list(ratios),
            config=config,
            word_counter=self._word_counter,
            summarizer=self._summarizer,
            writer=self._writer,
            fetcher=self._youtube_fetcher,
        )
        self._track(worker)
        worker.start()
        return worker

    def cancel_active(self) -> None:
        worker = self._worker
        if isinstance(worker, (BatchWorker, PasteWorker, YouTubeWorker)):
            worker.request_cancel()

    def _track(self, worker: BatchWorker | PasteWorker | YouTubeWorker) -> None:
        self._worker = worker
        if isinstance(worker, BatchWorker):
            worker.progress.connect(self.progress)
            worker.item_logged.connect(self.item_logged)
            worker.finished_batch.connect(self.finished_batch)
            worker.fatal_error.connect(self.fatal_error)
            worker.finished.connect(self._clear)
        elif isinstance(worker, PasteWorker):
            worker.succeeded.connect(self.paste_succeeded)
            worker.failed.connect(self.paste_failed)
            worker.cancelled.connect(self.paste_cancelled)
            worker.finished.connect(self._clear)
        else:
            worker.stage.connect(self.youtube_stage)
            worker.transcript_saved.connect(self.youtube_transcript_saved)
            worker.succeeded.connect(self.youtube_succeeded)
            worker.failed.connect(self.youtube_failed)
            worker.cancelled.connect(self.youtube_cancelled)
            worker.finished.connect(self.youtube_finished)
            worker.finished.connect(self._clear)

    def _clear(self) -> None:
        self._worker = None
