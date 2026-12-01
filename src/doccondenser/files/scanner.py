"""Top-level directory scanning (tech spec §8.6; FR-02, FR-03, FR-05, FR-06)."""

import re
from pathlib import Path

from doccondenser.domain.models import (
    CompressionRatio,
    ScanResult,
    SourceDocument,
)

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset(
    {
        # Plain-text / markup
        ".txt", ".md", ".rst", ".html", ".htm", ".tex", ".org", ".adoc",
        # Office / rich
        ".pdf", ".docx", ".odt", ".rtf",
        # Ebook (DRM-free)
        ".epub", ".fb2",
    }
)

_SUMMARY_SUFFIX_RE = re.compile(r"\.(5|10|20)x\.md$", re.IGNORECASE)
_PASTE_OUTPUT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{3,}\.md$", re.IGNORECASE)


def is_self_generated(filename: str) -> bool:
    """True for files DocCondenser itself emits (FR-06)."""
    return bool(_SUMMARY_SUFFIX_RE.search(filename) or _PASTE_OUTPUT_RE.match(filename))


class DirectoryScanner:
    def scan(self, folder: Path, ratio: CompressionRatio) -> ScanResult:
        pending: list[SourceDocument] = []
        skipped_existing: list[SourceDocument] = []

        entries = [e for e in folder.iterdir() if e.is_file()]
        entries.sort(key=lambda e: e.name.lower())

        for entry in entries:
            if entry.suffix.lower() not in SUPPORTED_EXTENSIONS:
                continue
            if is_self_generated(entry.name):
                continue
            document = SourceDocument(
                source_path=entry,
                stem=entry.stem,
                extension=entry.suffix.lower(),
                target_path=folder / f"{entry.stem}.{ratio.value}x.md",
            )
            if document.target_path.exists():
                skipped_existing.append(document)
            else:
                pending.append(document)

        return ScanResult(
            folder=folder,
            ratio=ratio,
            pending=pending,
            skipped_existing=skipped_existing,
        )
