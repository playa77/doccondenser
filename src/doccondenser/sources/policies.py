"""Output policies: per-kind naming and skip rules (design §3 naming table)."""

from __future__ import annotations

from pathlib import Path

from doccondenser.domain.models import LengthTarget, SourceMaterial


class FilePolicy:
    """Folder documents: ``<stem>.<tag>.md``, skipped when already present."""

    skip_if_exists = True

    def output_path(
        self,
        folder: Path,
        material: SourceMaterial,
        target: LengthTarget,
        writer=None,
    ) -> Path:
        return Path(folder) / f"{material.display_name}.{target.tag}.md"


class StemPolicy(FilePolicy):
    """URL/YouTube sources: same rule, keyed by the fetched title stem."""


class DailyPolicy:
    """Pasted text: one daily-numbered file per target, never skipped."""

    skip_if_exists = False

    def output_path(
        self,
        folder: Path,
        material: SourceMaterial,
        target: LengthTarget,
        writer,
    ) -> Path:
        return writer.next_paste_path(Path(folder))
