"""ResearchWorker: materialize a source, run the deep-research Hermes session.

Stage 2 of goal 5 — the user has already seen suggested topics and typed
instructions. The worker materializes the source kind into a local file
(the document itself, a daily ``.txt`` for pasted text, or the fetched
page/transcript), briefs the installed deep-research skill with the user's
instructions, and copies the final report into the chosen folder as
``<slug>.research.md`` while the full audit tree stays under
``~/RESEARCH/<slug>/``.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from doccondenser.domain.errors import CancelledError, DocCondenserError
from doccondenser.domain.models import AppConfig, SourceMaterial
from doccondenser.files.extractor import DocumentExtractor
from doccondenser.files.writer import OutputWriter
from doccondenser.hermes.collect import copy_report, extract_summary
from doccondenser.hermes.prompts import KIND_NOTES, report_path_for, research_prompt, slugify
from doccondenser.hermes.runner import HermesRunner, HermesRunSpec
from doccondenser.sources.adapters import FileSource, PasteSource, UrlSource, YouTubeSource
from doccondenser.text.word_counter import VisibleWordCounter


@dataclass(frozen=True)
class ResearchRequest:
    kind: str  # "file" | "paste" | "url" | "youtube"
    value: str
    instructions: str
    folder: Path


class ResearchWorker(QThread):
    stage = Signal(str)
    succeeded = Signal(str, str)  # report_path, copy_path
    failed = Signal(str)
    cancelled = Signal()

    def __init__(
        self,
        request: ResearchRequest,
        config: AppConfig,
        word_counter: VisibleWordCounter,
        writer: OutputWriter,
        extractor: DocumentExtractor,
        web_fetcher=None,
        youtube_fetcher=None,
        hermes_runner_factory=None,
    ) -> None:
        super().__init__()
        self._request = request
        self._config = config
        self._words = word_counter
        self._writer = writer
        self._extractor = extractor
        self._web_fetcher = web_fetcher
        self._youtube_fetcher = youtube_fetcher
        self._hermes_runner_factory = hermes_runner_factory or HermesRunner
        self._cancel = threading.Event()

    def request_cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        if self._cancel.is_set():
            self.cancelled.emit()
            return
        try:
            self._run_flow()
        except CancelledError:
            self.cancelled.emit()
        except DocCondenserError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # defensive: never crash the UI
            self.failed.emit(f"unexpected error: {exc}")

    def _run_flow(self) -> None:
        source_path, kind_note = self._materialize()
        slug = slugify(self._request.instructions)
        spec = HermesRunSpec(
            prompt=research_prompt(
                source_path, kind_note, self._request.instructions, slug
            ),
            slug=slug,
            label=f"research: {slug}",
            report_path=report_path_for(slug),
        )
        runner = self._hermes_runner_factory(self._config.hermes_command)
        runner.resolve()  # raises HermesRunError (a DocCondenserError) if missing
        self.stage.emit(
            "research: running a Hermes session — this can take many "
            "minutes; Cancel stops it"
        )
        result = runner.run(
            spec, self._cancel, lambda line: self.stage.emit(f"research: {line}")
        )
        if result.cancelled:
            self.cancelled.emit()
            return
        if not result.ok:
            self.failed.emit(result.error)
            return
        copy_path = copy_report(
            spec.report_path, self._request.folder, f"{slug}.research.md", self._writer
        )
        summary = extract_summary(spec.report_path.read_text(encoding="utf-8"))
        self.stage.emit(
            f"research: {summary}" if summary else "research: report complete"
        )
        self.succeeded.emit(str(spec.report_path), str(copy_path))

    def _materialize(self) -> tuple[Path, str]:
        """Turn the request's source kind into a local file for the child."""
        request = self._request
        if request.kind == "file":
            path = Path(request.value)
            if not path.is_file():
                raise DocCondenserError(f"file not found: {request.value}")
            material = FileSource(
                self._extractor, path, request.folder, self._writer
            ).materialize(self._cancel)
            return self._with_path(material, KIND_NOTES["file"])
        if request.kind == "paste":
            if not request.value.strip():
                raise DocCondenserError("pasted text is empty")
            material = PasteSource(
                request.value, self._words, request.folder, self._writer
            ).materialize(self._cancel)
            return self._with_path(material, KIND_NOTES["paste"])
        if request.kind == "url":
            url_adapter = UrlSource(
                self._web_fetcher, self._writer, self._words,
                request.folder, request.value,
                exa_key=self._config.exa_api_key, on_stage=self.stage.emit,
            )
            material = url_adapter.materialize(self._cancel)
            return self._with_path(material, KIND_NOTES["url"])
        if request.kind == "youtube":
            youtube_adapter = YouTubeSource(
                self._youtube_fetcher, self._writer, self._words,
                request.folder, request.value, on_stage=self.stage.emit,
            )
            material = youtube_adapter.materialize(self._cancel)
            return self._with_path(material, KIND_NOTES["youtube"])
        raise DocCondenserError(f"unknown source kind: {request.kind!r}")

    @staticmethod
    def _with_path(material: SourceMaterial, note: str) -> tuple[Path, str]:
        """Narrow the material onto its intermediate path (never ``None``)."""
        if material.local_path is None:  # defensive: every adapter provides one
            raise DocCondenserError("the source could not be materialized")
        return material.local_path, note
