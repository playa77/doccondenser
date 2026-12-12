"""SuggestWorker: topic suggestions off the UI thread (design goal 5)."""

from __future__ import annotations

import threading
from typing import Callable, Union

from PySide6.QtCore import QThread, Signal

from doccondenser.domain.errors import CancelledError, DocCondenserError
from doccondenser.domain.models import AppConfig

TextProvider = Union[str, Callable[[], str]]


class SuggestWorker(QThread):
    succeeded = Signal(list)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, text: TextProvider, config: AppConfig, engine) -> None:
        super().__init__()
        self._text = text
        self._config = config
        self._engine = engine
        self._cancel = threading.Event()

    def request_cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        if self._cancel.is_set():
            self.cancelled.emit()
            return
        try:
            text = self._text() if callable(self._text) else self._text
            questions = self._engine.suggest(text, self._config, self._cancel)
        except CancelledError:
            self.cancelled.emit()
        except DocCondenserError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # defensive: never crash the UI
            self.failed.emit(f"unexpected error: {exc}")
        else:
            self.succeeded.emit(questions)
