"""Unified sequential source runner (design §2.1; FR-10, C-06).

One worker for every source kind: a :class:`PlannedSource` pairs an adapter
(``materialize() -> SourceMaterial``) with an output policy and the selected
length targets. Batch mode scans in-thread (network-share latency must never
freeze the UI, DD-05) and builds one planned source per (document, target),
preserving the v1.1 ratio-first ordering; paste/URL/YouTube modes pass an
explicit single-source plan. Deliberate v1.2 alignment: every policy with
``skip_if_exists`` skips existing outputs — YouTube summaries no longer
overwrite.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QThread, Signal

from doccondenser.domain.errors import (
    CancelledError,
    DocCondenserError,
    LlmAuthError,
)
from doccondenser.domain.models import (
    AppConfig,
    BatchItemOutcome,
    BatchItemStatus,
    BatchSummary,
    LengthTarget,
    SourceMaterial,
)
from doccondenser.files.extractor import DocumentExtractor
from doccondenser.files.scanner import DirectoryScanner
from doccondenser.sources.adapters import FileSource
from doccondenser.sources.policies import FilePolicy


class SourceAdapter(Protocol):
    """What every source adapter provides: uniform material for actions."""

    def materialize(self, cancel: threading.Event) -> SourceMaterial: ...


class OutputPolicyProtocol(Protocol):
    """Per-kind naming and skip rules for summary outputs."""

    skip_if_exists: bool

    def output_path(
        self, folder: Path, material: SourceMaterial, target: LengthTarget, writer
    ) -> Path: ...


@dataclass
class PlannedSource:
    """One unit of work: a source adapter, its output policy, and targets."""

    adapter: SourceAdapter
    policy: OutputPolicyProtocol
    targets: list[LengthTarget]
    source_name: str = ""
    run_analysis: bool = False


@dataclass
class BatchScanJob:
    """Batch-mode inputs: the scanner runs inside the worker thread."""

    scanner: DirectoryScanner
    extractor: DocumentExtractor
    targets: list[LengthTarget]


class SourceRunWorker(QThread):
    """Runs a plan of planned sources strictly sequentially (C-06)."""

    stage = Signal(str)
    item_logged = Signal(BatchItemOutcome)
    progress = Signal(int, int)
    finished_batch = Signal(BatchSummary)
    fatal_error = Signal(str)

    def __init__(
        self,
        folder: Path,
        config: AppConfig,
        summarizer,
        writer,
        plan: list[PlannedSource] | None = None,
        scan_job: BatchScanJob | None = None,
    ) -> None:
        super().__init__()
        self._folder = Path(folder)
        self._config = config
        self._summarizer = summarizer
        self._writer = writer
        self._plan = list(plan or [])
        self._scan_job = scan_job
        self._cancel = threading.Event()

    def request_cancel(self) -> None:
        self._cancel.set()

    @property
    def cancel_event(self) -> threading.Event:
        return self._cancel

    def run(self) -> None:
        succeeded = failed = skipped = 0
        total_found = 0
        try:
            if self._cancel.is_set():
                self.finished_batch.emit(BatchSummary(0, 0, 0, 0, True))
                return

            plan = list(self._plan)
            if self._scan_job is not None:
                for target in self._scan_job.targets:
                    self._check_cancel()
                    scan = self._scan_job.scanner.scan(self._folder, target)
                    total_found += len(scan.pending) + len(scan.skipped_existing)
                    for document in scan.skipped_existing:
                        skipped += 1
                        self.item_logged.emit(
                            self._outcome(
                                document.source_path.name,
                                document.target_path.name,
                                BatchItemStatus.SKIPPED,
                                "summary already exists",
                                target,
                            )
                        )
                    for document in scan.pending:
                        plan.append(
                            PlannedSource(
                                FileSource(
                                    self._scan_job.extractor, document.source_path
                                ),
                                FilePolicy(),
                                [target],
                                source_name=document.source_path.name,
                            )
                        )
            else:
                total_found = len(plan)

            total_steps = sum(len(planned.targets) for planned in plan)
            done = 0
            for planned in plan:
                self._check_cancel()
                set_stage = getattr(planned.adapter, "set_stage", None)
                if set_stage is not None:
                    # Stage lines (fetch progress, throttle waits) flow to the UI.
                    set_stage(self.stage.emit)
                try:
                    material = planned.adapter.materialize(self._cancel)
                except CancelledError:
                    raise
                except DocCondenserError as exc:
                    failed += 1
                    self.item_logged.emit(self._pre(planned, str(exc)))
                    done += len(planned.targets)
                    self.progress.emit(done, total_steps)
                    continue
                except Exception as exc:  # defensive: never crash the run
                    failed += 1
                    self.item_logged.emit(
                        self._pre(planned, f"unexpected error: {exc}")
                    )
                    done += len(planned.targets)
                    self.progress.emit(done, total_steps)
                    continue

                for target in planned.targets:
                    self._check_cancel()
                    out_path = planned.policy.output_path(
                        self._folder, material, target, self._writer
                    )
                    if planned.policy.skip_if_exists and out_path.exists():
                        skipped += 1
                        self.item_logged.emit(
                            self._outcome(
                                planned.source_name,
                                out_path.name,
                                BatchItemStatus.SKIPPED,
                                "summary already exists",
                                target,
                            )
                        )
                        done += 1
                        self.progress.emit(done, total_steps)
                        continue
                    try:
                        result = self._summarizer.summarize(
                            material.plain_text,
                            material.visible_words,
                            target,
                            self._config,
                            self._cancel,
                        )
                        # v1.1 batch semantics: a cancel that arrives during the
                        # LLM call does not discard the completed result — the
                        # write happens, and the NEXT step honors the cancel.
                        self._writer.write_markdown(
                            out_path, result.markdown_content
                        )
                    except CancelledError:
                        self.item_logged.emit(
                            self._outcome(
                                planned.source_name,
                                out_path.name,
                                BatchItemStatus.CANCELLED,
                                "cancelled before completion",
                                target,
                            )
                        )
                        self.finished_batch.emit(
                            BatchSummary(
                                total_found, succeeded, skipped, failed, True
                            )
                        )
                        return
                    except LlmAuthError as exc:
                        # Fail fast: halt the run to avoid burning
                        # guaranteed-bad requests (design §9).
                        self.fatal_error.emit(str(exc))
                        self.item_logged.emit(
                            self._outcome(
                                planned.source_name,
                                out_path.name,
                                BatchItemStatus.FAILED,
                                str(exc),
                                target,
                            )
                        )
                        self.finished_batch.emit(
                            BatchSummary(
                                total_found, succeeded, skipped, failed + 1, False
                            )
                        )
                        return
                    except DocCondenserError as exc:
                        failed += 1
                        self.item_logged.emit(
                            self._outcome(
                                planned.source_name,
                                out_path.name,
                                BatchItemStatus.FAILED,
                                str(exc),
                                target,
                            )
                        )
                    except Exception as exc:  # defensive: never crash the run
                        failed += 1
                        self.item_logged.emit(
                            self._outcome(
                                planned.source_name,
                                out_path.name,
                                BatchItemStatus.FAILED,
                                f"unexpected error: {exc}",
                                target,
                            )
                        )
                    else:
                        succeeded += 1
                        message = (
                            f"{result.actual_visible_words}w "
                            f"/ target {result.target_visible_words}w"
                        )
                        if not result.within_tolerance:
                            message += " (warning: ratio off-target)"
                        self.item_logged.emit(
                            BatchItemOutcome(
                                source_name=planned.source_name,
                                target_name=out_path.name,
                                status=BatchItemStatus.SUCCEEDED,
                                message=message,
                                actual_visible_words=result.actual_visible_words,
                                target_visible_words=result.target_visible_words,
                                within_tolerance=result.within_tolerance,
                                tag=target.tag,
                            )
                        )
                    done += 1
                    self.progress.emit(done, total_steps)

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
            # Real counts: work completed before the cancel is work done.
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
    def _outcome(
        source_name: str,
        target_name: str,
        status: BatchItemStatus,
        message: str,
        target: LengthTarget,
    ) -> BatchItemOutcome:
        return BatchItemOutcome(
            source_name=source_name,
            target_name=target_name,
            status=status,
            message=message,
            actual_visible_words=None,
            target_visible_words=None,
            within_tolerance=None,
            tag=target.tag,
        )

    @staticmethod
    def _pre(planned: PlannedSource, message: str) -> BatchItemOutcome:
        """Outcome for a failure before materialization (no target file yet)."""
        return BatchItemOutcome(
            source_name=planned.source_name,
            target_name="",
            status=BatchItemStatus.FAILED,
            message=message,
            actual_visible_words=None,
            target_visible_words=None,
            within_tolerance=None,
            tag=planned.targets[0].tag if planned.targets else None,
        )

    def _check_cancel(self) -> None:
        if self._cancel.is_set():
            raise CancelledError("Run cancelled.")
