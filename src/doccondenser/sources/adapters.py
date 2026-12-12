"""Source adapters: turn files and pasted text into SourceMaterial.

One interface (``materialize``) per source kind; every action consumes the
resulting :class:`SourceMaterial` and is written once (design §2.1).
"""

from __future__ import annotations

import threading
from pathlib import Path

from doccondenser.domain.models import SourceKind, SourceMaterial
from doccondenser.files.writer import OutputWriter
from doccondenser.text.word_counter import VisibleWordCounter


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
