"""Top-level directory scanning (tech spec §8.6; FR-02, FR-03, FR-05, FR-06)."""

import re
from pathlib import Path

from doccondenser.domain.models import (
    LengthTarget,
    ScanResult,
    SourceDocument,
)
from doccondenser.files.intermediate import is_intermediate_name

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
_WORDS_SUFFIX_RE = re.compile(r"\.\d+w\.md$", re.IGNORECASE)
_ACTION_SUFFIX_RE = re.compile(r"\.(analysis|research)\.md$", re.IGNORECASE)
_PASTE_OUTPUT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{3,}\.md$", re.IGNORECASE)


def is_self_generated(filename: str) -> bool:
    """True for files DocCondenser itself emits (FR-06 + v1.2/v1.3 outputs)."""
    return bool(
        _SUMMARY_SUFFIX_RE.search(filename)
        or _WORDS_SUFFIX_RE.search(filename)
        or _ACTION_SUFFIX_RE.search(filename)
        or _PASTE_OUTPUT_RE.match(filename)
        or is_intermediate_name(filename)
    )


class DirectoryScanner:
    def scan(self, folder: Path, target: LengthTarget) -> ScanResult:
        pending: list[SourceDocument] = []
        skipped_existing: list[SourceDocument] = []

        for entry in self._candidate_files(folder):
            document = SourceDocument(
                source_path=entry,
                stem=entry.stem,
                extension=entry.suffix.lower(),
                target_path=folder / f"{entry.stem}.{target.tag}.md",
            )
            if document.target_path.exists():
                skipped_existing.append(document)
            else:
                pending.append(document)

        return ScanResult(
            folder=folder,
            target=target,
            pending=pending,
            skipped_existing=skipped_existing,
        )

    def scan_all(self, folder: Path) -> list[Path]:
        """Every summarizable top-level source, ignoring output state.

        Used by analysis-only folder runs: no target, no skip logic.
        """
        return self._candidate_files(folder)

    @staticmethod
    def _candidate_files(folder: Path) -> list[Path]:
        entries = [e for e in folder.iterdir() if e.is_file()]
        entries.sort(key=lambda e: e.name.lower())
        return [
            entry
            for entry in entries
            if entry.suffix.lower() in SUPPORTED_EXTENSIONS
            and not is_self_generated(entry.name)
        ]
