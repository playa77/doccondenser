"""Sequential QThread workers (tech spec §8.11; FR-10, C-06)."""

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
    SummaryResult,
)
from doccondenser.files.extractor import DocumentExtractor
from doccondenser.files.scanner import DirectoryScanner
from doccondenser.files.writer import OutputWriter
from doccondenser.text.word_counter import VisibleWordCounter


class BatchWorker(QThread):
    """Processes one folder at one ratio, strictly sequentially (C-06)."""

    progress = Signal(int, int)
    item_logged = Signal(BatchItemOutcome)
    finished_batch = Signal(BatchSummary)
    fatal_error = Signal(str)

    def __init__(
        self,
        folder: Path,
        ratio: CompressionRatio,
        config: AppConfig,
        scanner: DirectoryScanner,
        extractor: DocumentExtractor,
        summarizer,
        writer: OutputWriter,
    ) -> None:
        super().__init__()
        self._folder = Path(folder)
        self._ratio = ratio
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
        total_found = succeeded = failed = skipped_runtime = 0
        try:
            scan = self._scanner.scan(self._folder, self._ratio)
            total = len(scan.pending)
            total_found = total + len(scan.skipped_existing)
            if self._cancel.is_set():
                self.finished_batch.emit(BatchSummary(total_found, 0, 0, 0, True))
                return

            for document in scan.skipped_existing:
                self._check_cancel()
                self.item_logged.emit(
                    BatchItemOutcome(
                        source_name=document.source_path.name,
                        target_name=document.target_path.name,
                        status=BatchItemStatus.SKIPPED,
                        message="summary already exists",
                        actual_visible_words=None,
                        target_visible_words=None,
                        within_tolerance=None,
                    )
                )

            succeeded = failed = skipped_runtime = 0
            for index, document in enumerate(scan.pending, start=1):
                self._check_cancel()
                if document.target_path.exists():
                    # Another source with the same stem was summarized earlier
                    # in this same batch (DD-06: first format wins).
                    skipped_runtime += 1
                    self.item_logged.emit(
                        BatchItemOutcome(
                            source_name=document.source_path.name,
                            target_name=document.target_path.name,
                            status=BatchItemStatus.SKIPPED,
                            message="summary already exists",
                            actual_visible_words=None,
                            target_visible_words=None,
                            within_tolerance=None,
                        )
                    )
                    continue
                try:
                    outcome = self._process_document(document)
                except LlmAuthError as exc:
                    # Fail fast: halt the batch to avoid burning guaranteed-bad
                    # requests (design §9).
                    self.fatal_error.emit(str(exc))
                    self.item_logged.emit(
                        BatchItemOutcome(
                            source_name=document.source_path.name,
                            target_name=document.target_path.name,
                            status=BatchItemStatus.FAILED,
                            message=str(exc),
                            actual_visible_words=None,
                            target_visible_words=None,
                            within_tolerance=None,
                        )
                    )
                    self.finished_batch.emit(
                        BatchSummary(
                            total_found=total_found,
                            succeeded=succeeded,
                            skipped=len(scan.skipped_existing),
                            failed=failed + 1,
                            cancelled=False,
                        )
                    )
                    return
                self.item_logged.emit(outcome)
                self.progress.emit(index, total)
                if outcome.status == BatchItemStatus.SUCCEEDED:
                    succeeded += 1
                elif outcome.status == BatchItemStatus.FAILED:
                    failed += 1
                elif outcome.status == BatchItemStatus.CANCELLED:
                    self.finished_batch.emit(
                        BatchSummary(
                            total_found,
                            succeeded,
                            len(scan.skipped_existing),
                            failed,
                            True,
                        )
                    )
                    return

            self.finished_batch.emit(
                BatchSummary(
                    total_found=total_found,
                    succeeded=succeeded,
                    skipped=len(scan.skipped_existing) + skipped_runtime,
                    failed=failed,
                    cancelled=False,
                )
            )
        except CancelledError:
            # Real counts: files completed before the cancel are work done.
            self.finished_batch.emit(
                BatchSummary(total_found, succeeded, skipped_runtime, failed, True)
            )
        except Exception as exc:
            # A scan/read crash (e.g. network share vanished) must never wedge
            # the UI: report fatal and re-enable controls.
            self.fatal_error.emit(f"Scan failed: {exc}")
            self.finished_batch.emit(BatchSummary(0, 0, 0, 0, False))

    def _check_cancel(self) -> None:
        if self._cancel.is_set():
            raise CancelledError("Batch cancelled.")

    def _process_document(self, document) -> BatchItemOutcome:
        try:
            extraction: ExtractionResult = self._extractor.extract(document.source_path)
            result: SummaryResult = self._summarizer.summarize(
                extraction.plain_text,
                extraction.source_visible_words,
                self._ratio,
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
            )
        except LlmAuthError:
            raise  # propagates to run(): emits fatal_error and halts the batch
        except (ExtractionError, LlmApiError, OutputWriteError, DocCondenserError) as exc:
            return BatchItemOutcome(
                source_name=document.source_path.name,
                target_name=document.target_path.name,
                status=BatchItemStatus.FAILED,
                message=str(exc),
                actual_visible_words=None,
                target_visible_words=None,
                within_tolerance=None,
            )
        except Exception as exc:  # defensive: never crash the batch
            return BatchItemOutcome(
                source_name=document.source_path.name,
                target_name=document.target_path.name,
                status=BatchItemStatus.FAILED,
                message=f"unexpected error: {exc}",
                actual_visible_words=None,
                target_visible_words=None,
                within_tolerance=None,
            )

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
        )


class PasteWorker(QThread):
    """Summarizes pasted text into the next daily numbered file (FR-09)."""

    succeeded = Signal(str, SummaryResult)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(
        self,
        folder: Path,
        pasted_text: str,
        ratio: CompressionRatio,
        config: AppConfig,
        word_counter: VisibleWordCounter,
        summarizer,
        writer: OutputWriter,
    ) -> None:
        super().__init__()
        self._folder = Path(folder)
        self._text = pasted_text
        self._ratio = ratio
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
            result = self._summarizer.summarize(
                self._text, source_words, self._ratio, self._config, self._cancel
            )
            if self._cancel.is_set():
                raise CancelledError("Cancelled before write.")
            target_path = self._writer.next_paste_path(self._folder)
            self._writer.write_markdown(target_path, result.markdown_content)
        except CancelledError:
            self.cancelled.emit()
        except DocCondenserError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # defensive
            self.failed.emit(f"unexpected error: {exc}")
        else:
            self.succeeded.emit(str(target_path), result)


class WorkerController(QObject):
    """Owns at most one active worker (C-06) and re-broadcasts its signals."""

    progress = Signal(int, int)
    item_logged = Signal(BatchItemOutcome)
    finished_batch = Signal(BatchSummary)
    fatal_error = Signal(str)
    paste_succeeded = Signal(str, SummaryResult)
    paste_failed = Signal(str)
    paste_cancelled = Signal()

    def __init__(
        self,
        scanner: DirectoryScanner,
        extractor: DocumentExtractor,
        word_counter: VisibleWordCounter,
        summarizer,
        writer: OutputWriter,
        config_store: ConfigStore | None = None,
    ) -> None:
        super().__init__()
        self._scanner = scanner
        self._extractor = extractor
        self._word_counter = word_counter
        self._summarizer = summarizer
        self._writer = writer
        self._config_store = config_store
        self._worker: QThread | None = None

    def is_running(self) -> bool:
        worker = self._worker
        return worker is not None and isinstance(worker, (BatchWorker, PasteWorker)) and worker.isRunning()

    def start_batch(
        self, folder: Path, ratio: CompressionRatio, config: AppConfig
    ) -> BatchWorker:
        if self.is_running():
            raise RuntimeError("A worker is already active; cancel it first.")
        worker = BatchWorker(
            folder=folder,
            ratio=ratio,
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
        self, folder: Path, text: str, ratio: CompressionRatio, config: AppConfig
    ) -> PasteWorker:
        if self.is_running():
            raise RuntimeError("A worker is already active; cancel it first.")
        worker = PasteWorker(
            folder=folder,
            pasted_text=text,
            ratio=ratio,
            config=config,
            word_counter=self._word_counter,
            summarizer=self._summarizer,
            writer=self._writer,
        )
        self._track(worker)
        worker.start()
        return worker

    def cancel_active(self) -> None:
        worker = self._worker
        if isinstance(worker, (BatchWorker, PasteWorker)):
            worker.request_cancel()

    def _track(self, worker: BatchWorker | PasteWorker) -> None:
        self._worker = worker
        if isinstance(worker, BatchWorker):
            worker.progress.connect(self.progress)
            worker.item_logged.connect(self.item_logged)
            worker.finished_batch.connect(self.finished_batch)
            worker.fatal_error.connect(self.fatal_error)
            worker.finished.connect(self._clear)
        else:
            worker.succeeded.connect(self.paste_succeeded)
            worker.failed.connect(self.paste_failed)
            worker.cancelled.connect(self.paste_cancelled)
            worker.finished.connect(self._clear)

    def _clear(self) -> None:
        self._worker = None
