"""Source adapters: turn files and pasted text into SourceMaterial.

One interface (``materialize``) per source kind; every action consumes the
resulting :class:`SourceMaterial` and is written once (design §2.1). v1.3
pipeline (spec 2026-12-14): materialize also persists the durable
intermediate ``<stem>.source.md`` derived from the raw source — the original
stays untouched, and every deliverable derives from the intermediate.
"""

from __future__ import annotations

import threading
import urllib.parse
from pathlib import Path
from typing import Callable

from doccondenser.domain.errors import TranscriptFetchError
from doccondenser.domain.models import SourceKind, SourceMaterial
from doccondenser.files.intermediate import (
    INTERMEDIATE_SUFFIX,
    ensure_intermediate,
    read_body,
    read_header,
)
from doccondenser.files.writer import OutputWriter
from doccondenser.text.word_counter import VisibleWordCounter
from doccondenser.youtube.fetcher import filename_for


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="latin-1")


class FileSource:
    """A supported document on disk; extraction happens at materialize time.

    The original document is never modified: the extraction is persisted as
    the intermediate ``<stem>.source.md`` in the working folder, and a fresh
    intermediate skips extraction entirely on later runs.
    """

    def __init__(
        self, extractor, path: Path, folder: Path, writer: OutputWriter
    ) -> None:
        self._extractor = extractor
        self._path = Path(path)
        self._folder = Path(folder)
        self._writer = writer

    def materialize(self, cancel: threading.Event) -> SourceMaterial:
        reused = self._reuse_fresh_intermediate()
        if reused is not None:
            return reused
        result = self._extractor.extract(self._path)
        material = SourceMaterial(
            kind=SourceKind.FILE,
            display_name=self._path.stem,
            local_path=self._path,
            plain_text=result.plain_text,
            visible_words=result.source_visible_words,
        )
        return ensure_intermediate(
            material,
            self._folder,
            self._writer,
            origin=str(self._path),
            provenance={"format": self._path.suffix.lower().lstrip(".")},
        )

    def _reuse_fresh_intermediate(self) -> SourceMaterial | None:
        """The fresh intermediate as material, or ``None`` to extract anew.

        Checked before extraction so later runs skip the expensive step
        entirely; the word count comes from the provenance header. A file
        without a well-formed header is treated as absent and regenerated.
        """
        dest = self._folder / f"{self._path.stem}{INTERMEDIATE_SUFFIX}"
        if not dest.is_file():
            return None
        try:
            if dest.stat().st_mtime < self._path.stat().st_mtime:
                return None
            header = read_header(dest)
            if "words" not in header:
                return None
            body = read_body(dest)
            visible_words = int(header["words"])
        except (OSError, ValueError):
            return None  # unreadable or corrupt intermediate: regenerate
        return SourceMaterial(
            kind=SourceKind.FILE,
            display_name=self._path.stem,
            local_path=dest,
            plain_text=body,
            visible_words=visible_words,
        )


class PasteSource:
    """Pasted text: the raw ``.txt`` capture is kept, then normalized.

    Stage 1 saves the pasted text verbatim as a daily ``.txt`` — the kept
    original, written at materialize time (no longer lazily). Stage 2 writes
    ``<date>-NNN.source.md`` beside it; every later run reuses both.
    """

    def __init__(
        self,
        text: str,
        word_counter: VisibleWordCounter,
        folder: Path,
        writer: OutputWriter,
    ) -> None:
        self._text = text
        self._words = word_counter
        self._folder = Path(folder)
        self._writer = writer

    def materialize(self, cancel: threading.Event) -> SourceMaterial:
        raw = self._writer.next_paste_txt_path(self._folder)
        self._writer.write_markdown(raw, self._text)
        material = SourceMaterial(
            kind=SourceKind.PASTE,
            display_name="pasted text",
            local_path=raw,
            plain_text=self._text,
            visible_words=self._words.count_plain_words(self._text),
        )
        return ensure_intermediate(
            material, self._folder, self._writer, origin=str(raw)
        )


class UrlSource:
    """A web page: fetch politely, save ``<title>.txt``, reuse if it exists.

    The fetch itself is one bounded request per run (fetcher etiquette); the
    reuse check needs the page title, so a re-run of the same URL performs
    one request and then keeps the existing ``.txt`` content stable — delete
    the file to force a re-fetch, matching the YouTube transcript convention.
    The intermediate ``<title>.source.md`` is written from the raw capture
    (a fresh intermediate is reused as-is) and is what every deliverable
    consumes.
    """

    def __init__(
        self,
        fetcher,
        writer: OutputWriter,
        word_counter: VisibleWordCounter,
        folder: Path,
        url: str,
        exa_key: str = "",
        on_stage: Callable[[str], None] | None = None,
    ) -> None:
        self._fetcher = fetcher
        self._writer = writer
        self._words = word_counter
        self._folder = Path(folder)
        self._url = url
        self._exa_key = exa_key
        self._stage = on_stage or (lambda line: None)

    def set_stage(self, on_stage) -> None:
        """Worker wiring: stage lines flow to the UI log during the run."""
        self._stage = on_stage or (lambda line: None)

    def materialize(self, cancel: threading.Event) -> SourceMaterial:
        self._stage(f"Fetching page {self._url}…")
        result = self._fetcher(
            self._url,
            cancel_event=cancel,
            exa_key=self._exa_key,
            on_stage=self._stage,
        )
        if not result.text.strip():
            raise TranscriptFetchError("page came back empty")

        domain = urllib.parse.urlparse(self._url).netloc or "page"
        stem = filename_for(result.title, domain)
        txt_path = self._folder / f"{stem}.txt"
        if txt_path.is_file():
            text = _read_text(txt_path)
            self._stage(f"Reusing existing page text {stem}.txt")
        else:
            text = result.text
            self._writer.write_markdown(txt_path, text)
            self._stage(f"{stem}.txt saved ({len(text.split()):,} words)")

        material = SourceMaterial(
            kind=SourceKind.URL,
            display_name=stem,
            local_path=txt_path,
            plain_text=text,
            visible_words=self._words.count_plain_words(text),
        )
        return ensure_intermediate(
            material,
            self._folder,
            self._writer,
            origin=self._url,
            on_stage=self._stage,
        )


class YouTubeSource:
    """A YouTube video: transcript via the polite fetcher, then materialize.

    The fetcher performs the reuse check itself (an existing ``<title>.txt``
    skips the caption request entirely), so the adapter only writes the
    transcript when the fetcher reports it was freshly fetched. The
    intermediate ``<title>.source.md`` records the video id, caption
    language and track kind in its provenance header; a reused capture
    records the caption kind as unknown rather than guessing.
    """

    def __init__(
        self,
        fetcher,
        writer: OutputWriter,
        word_counter: VisibleWordCounter,
        folder: Path,
        url: str,
        on_stage: Callable[[str], None] | None = None,
    ) -> None:
        self._fetcher = fetcher
        self._writer = writer
        self._words = word_counter
        self._folder = Path(folder)
        self._url = url
        self._stage = on_stage or (lambda line: None)

    def set_stage(self, on_stage) -> None:
        """Worker wiring: stage lines flow to the UI log during the run."""
        self._stage = on_stage or (lambda line: None)

    def materialize(self, cancel: threading.Event) -> SourceMaterial:
        self._stage(f"Fetching transcript for {self._url}…")
        result = self._fetcher(
            self._url,
            language="en",
            cancel_event=cancel,
            folder=self._folder,
            on_throttle=self._on_throttle,
        )
        if not result.text.strip():
            raise TranscriptFetchError("transcript came back empty")

        stem = filename_for(result.title, result.video_id)
        txt_path = self._folder / f"{stem}.txt"
        if result.reused:
            self._stage(f"Reusing existing transcript {stem}.txt")
        else:
            self._writer.write_markdown(txt_path, result.text)
            kind = "auto" if result.generated else "manual"
            self._stage(
                f"{stem}.txt saved "
                f"({len(result.text.split()):,} words, {result.language_code}/{kind})"
            )

        if result.reused:
            provenance = {
                "video_id": result.video_id,
                "captions": "unknown (reused capture)",
            }
        else:
            provenance = {
                "video_id": result.video_id,
                "language": result.language_code,
                "captions": "auto" if result.generated else "manual",
            }
        material = SourceMaterial(
            kind=SourceKind.YOUTUBE,
            display_name=stem,
            local_path=txt_path,
            plain_text=result.text,
            visible_words=self._words.count_plain_words(result.text),
        )
        return ensure_intermediate(
            material,
            self._folder,
            self._writer,
            origin=self._url,
            provenance=provenance,
            on_stage=self._stage,
        )

    def _on_throttle(self, wait: float, retry_index: int, total_attempts: int) -> None:
        self._stage(
            f"Throttled — waiting {int(wait)}s (retry {retry_index}/{total_attempts})"
        )
