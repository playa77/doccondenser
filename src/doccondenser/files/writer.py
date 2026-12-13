"""Output writer: atomic writes + paste-path allocation (tech spec §5.3, §8.8)."""

import os
import re
import uuid
from datetime import date
from pathlib import Path

from doccondenser.domain.errors import OutputWriteError

_PASTE_SEQ_RE_TPL = r"^{date}-(\d{{3,}})\.md$"
_PASTE_TXT_SEQ_RE_TPL = r"^{date}-(\d{{3,}})\.txt$"


class OutputWriter:
    def write_markdown(self, target_path: Path, content: str) -> Path:
        target_path = Path(target_path)
        try:
            self._atomic_write(target_path, content)
        except OutputWriteError:
            raise
        except OSError:
            # Restrictive SMB/FUSE mounts may refuse rename-based writes.
            self._direct_write(target_path, content)
        return target_path

    def next_paste_path(self, folder: Path, today: date | None = None) -> Path:
        return self._next_daily_path(folder, today, _PASTE_SEQ_RE_TPL, ".md")

    def next_paste_txt_path(self, folder: Path, today: date | None = None) -> Path:
        """Daily-numbered ``.txt`` for materialized pasted sources (v1.2).

        Independent sequence from the ``.md`` outputs — a folder may hold both
        ``<date>-001.md`` (a summary) and ``<date>-001.txt`` (a source copy).
        """
        return self._next_daily_path(folder, today, _PASTE_TXT_SEQ_RE_TPL, ".txt")

    @staticmethod
    def _next_daily_path(
        folder: Path, today: date | None, pattern_tpl: str, suffix: str
    ) -> Path:
        today = today or date.today()
        pattern = re.compile(pattern_tpl.format(date=today.isoformat()))
        max_seq = 0
        for entry in Path(folder).iterdir():
            if not entry.is_file():
                continue
            match = pattern.match(entry.name)
            if match:
                max_seq = max(max_seq, int(match.group(1)))
        return Path(folder) / f"{today.isoformat()}-{max_seq + 1:03d}{suffix}"

    # -- internals ---------------------------------------------------------

    @staticmethod
    def _atomic_write(target_path: Path, content: str) -> None:
        tmp_path = target_path.with_name(f".doccondenser.{uuid.uuid4()}.tmp")
        try:
            # 0600 from creation: summaries can be private documents on
            # shared mounts; never expose the tmp window group/other-readable.
            fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    @staticmethod
    def _direct_write(target_path: Path, content: str) -> None:
        try:
            with open(target_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            raise OutputWriteError(
                f"Could not write {target_path.name}: {exc}"
            ) from exc
