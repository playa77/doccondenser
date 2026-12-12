"""YouTubeWorker: fetch transcript politely, then summarize at every ratio.

One QThread like PasteWorker (C-06 single-active-worker is enforced by
WorkerController); cancel is cooperative — honored inside the fetcher's
politeness/backoff waits, between stages, and between ratios.
"""

from __future__ import annotations

from pathlib import Path
from threading import Event
from typing import Callable

from PySide6.QtCore import QThread, Signal

from doccondenser.domain.errors import CancelledError, DocCondenserError
from doccondenser.domain.models import (
    AppConfig,
    CompressionRatio,
    LengthTarget,
    SummaryResult,
)
from doccondenser.text.word_counter import VisibleWordCounter
from doccondenser.youtube.fetcher import (
    TranscriptResult,
    fetch_transcript,
    filename_for,
)


class YouTubeWorker(QThread):
    stage = Signal(str)
    transcript_saved = Signal(str)
    succeeded = Signal(str, SummaryResult)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(
        self,
        folder: Path,
        url: str,
        ratios: list[CompressionRatio],
        config: AppConfig,
        word_counter: VisibleWordCounter,
        summarizer,
        writer,
        fetcher: Callable[..., TranscriptResult] = fetch_transcript,
    ) -> None:
        super().__init__()
        self._folder = Path(folder)
        self._url = url
        self._ratios = list(ratios)
        self._config = config
        self._word_counter = word_counter
        self._summarizer = summarizer
        self._writer = writer
        self._fetcher = fetcher
        self._cancel = Event()

    def request_cancel(self) -> None:
        self._cancel.set()

    # -- internals ------------------------------------------------------------

    def _on_throttle(self, wait: float, retry_index: int, total_attempts: int) -> None:
        self.stage.emit(
            f"Throttled — waiting {int(wait)}s (retry {retry_index}/{total_attempts})"
        )

    def run(self) -> None:
        if self._cancel.is_set():
            self.cancelled.emit()
            return
        try:
            self._run_flow()
        except CancelledError:
            self.cancelled.emit()
        except Exception as exc:  # defensive: never crash the UI
            self.failed.emit(f"unexpected error: {exc}")

    def _run_flow(self) -> None:
        self.stage.emit(f"Fetching transcript for {self._url}…")
        try:
            result = self._fetcher(
                self._url,
                language="en",
                cancel_event=self._cancel,
                folder=self._folder,
                on_throttle=self._on_throttle,
            )
        except CancelledError:
            raise
        except Exception as exc:  # TranscriptFetchError carries the friendly hint
            self.failed.emit(str(exc))
            return

        if not result.text.strip():
            self.failed.emit("transcript came back empty")
            return

        stem = filename_for(result.title, result.video_id)
        if result.reused:
            self.stage.emit(f"Reusing existing transcript {stem}.txt")
        else:
            txt_path = self._folder / f"{stem}.txt"
            self._writer.write_markdown(txt_path, result.text)
            self.transcript_saved.emit(str(txt_path))
            kind = "auto" if result.generated else "manual"
            words = len(result.text.split())
            self.stage.emit(
                f"{stem}.txt saved ({words:,} words, {result.language_code}/{kind})"
            )

        source_words = self._word_counter.count_plain_words(result.text)
        for ratio in self._ratios:
            if self._cancel.is_set():
                raise CancelledError("Cancelled before write.")
            self.stage.emit(f"Summarizing at {ratio.value}x…")
            try:
                summary = self._summarizer.summarize(
                    result.text,
                    source_words,
                    LengthTarget.from_ratio(ratio.value),
                    self._config,
                    self._cancel,
                )
                if self._cancel.is_set():
                    raise CancelledError("Cancelled before write.")
                target_path = self._folder / f"{stem}.{ratio.value}x.md"
                self._writer.write_markdown(target_path, summary.markdown_content)
            except CancelledError:
                raise
            except DocCondenserError as exc:
                self.failed.emit(str(exc))  # per-ratio failure; keep going
            except Exception as exc:  # defensive
                self.failed.emit(f"unexpected error: {exc}")
            else:
                self.succeeded.emit(str(target_path), summary)
