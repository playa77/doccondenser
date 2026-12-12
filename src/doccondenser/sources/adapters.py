"""Source adapters: turn files and pasted text into SourceMaterial.

One interface (``materialize``) per source kind; every action consumes the
resulting :class:`SourceMaterial` and is written once (design §2.1).
"""

from __future__ import annotations

import threading
import urllib.parse
from pathlib import Path
from typing import Callable

from doccondenser.domain.errors import TranscriptFetchError
from doccondenser.domain.models import SourceKind, SourceMaterial
from doccondenser.files.writer import OutputWriter
from doccondenser.text.word_counter import VisibleWordCounter
from doccondenser.youtube.fetcher import filename_for


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="latin-1")


class FileSource:
    """A supported document on disk; extraction happens at materialize time."""

    def __init__(self, extractor, path: Path) -> None:
        self._extractor = extractor
        self._path = Path(path)

    def materialize(self, cancel: threading.Event) -> SourceMaterial:
        result = self._extractor.extract(self._path)
        return SourceMaterial(
            kind=SourceKind.FILE,
            display_name=self._path.stem,
            local_path=self._path,
            plain_text=result.plain_text,
            visible_words=result.source_visible_words,
        )


class PasteSource:
    """Pasted text: in memory by default; saved as a daily ``.txt`` on demand.

    Summarization needs no file (daily ``.md`` outputs are allocated by the
    writer); file-consuming actions (analysis, research) call
    :meth:`save_source_copy` first so the child session has a document to
    read. The saved ``.txt`` becomes a normal batchable source, matching the
    URL/YouTube transcript convention.
    """

    def __init__(self, text: str, word_counter: VisibleWordCounter) -> None:
        self._text = text
        self._words = word_counter

    def materialize(self, cancel: threading.Event) -> SourceMaterial:
        return SourceMaterial(
            kind=SourceKind.PASTE,
            display_name="pasted text",
            local_path=None,
            plain_text=self._text,
            visible_words=self._words.count_plain_words(self._text),
        )

    def save_source_copy(self, folder: Path, writer: OutputWriter) -> Path:
        path = writer.next_paste_txt_path(Path(folder))
        writer.write_markdown(path, self._text)
        return path


class UrlSource:
    """A web page: fetch politely, save ``<title>.txt``, reuse if it exists.

    The fetch itself is one bounded request per run (fetcher etiquette); the
    reuse check needs the page title, so a re-run of the same URL performs
    one request and then keeps the existing ``.txt`` content stable — delete
    the file to force a re-fetch, matching the YouTube transcript convention.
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

        return SourceMaterial(
            kind=SourceKind.URL,
            display_name=stem,
            local_path=txt_path,
            plain_text=text,
            visible_words=self._words.count_plain_words(text),
        )


class YouTubeSource:
    """A YouTube video: transcript via the polite fetcher, then materialize.

    The fetcher performs the reuse check itself (an existing ``<title>.txt``
    skips the caption request entirely), so the adapter only writes the
    transcript when the fetcher reports it was freshly fetched.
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

        return SourceMaterial(
            kind=SourceKind.YOUTUBE,
            display_name=stem,
            local_path=txt_path,
            plain_text=result.text,
            visible_words=self._words.count_plain_words(result.text),
        )

    def _on_throttle(self, wait: float, retry_index: int, total_attempts: int) -> None:
        self._stage(
            f"Throttled — waiting {int(wait)}s (retry {retry_index}/{total_attempts})"
        )
