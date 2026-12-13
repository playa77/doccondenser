"""Collect and surface Hermes child deliverables (design §2.3)."""

from __future__ import annotations

import re
from pathlib import Path

from doccondenser.files.writer import OutputWriter

_SUMMARY_HEADING_RE = re.compile(
    # The installed skills number their report sections ("## 1. Bottom line").
    r"^#{1,3}\s*(?:\d+[.)]?\s+)?(Bottom line|Executive summary)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_NEXT_HEADING_RE = re.compile(r"^#{1,3}\s", re.MULTILINE)


def copy_report(
    report: Path, folder: Path, dest_name: str, writer: OutputWriter | None = None
) -> Path:
    """Copy the child's report into the chosen folder (atomic write)."""
    content = Path(report).read_text(encoding="utf-8")
    destination = Path(folder)
    destination.mkdir(parents=True, exist_ok=True)
    writer = writer or OutputWriter()
    return writer.write_markdown(destination / dest_name, content)


def extract_summary(report_text: str, max_chars: int = 900) -> str:
    """One log-ready line from the report's bottom line / executive summary."""
    match = _SUMMARY_HEADING_RE.search(report_text)
    if match is None:
        for block in report_text.split("\n\n"):
            stripped = block.strip()
            if stripped and not stripped.startswith("#"):
                return _clip(stripped.replace("\n", " "), max_chars)
        return ""
    remainder = report_text[match.end() :]
    next_heading = _NEXT_HEADING_RE.search(remainder)
    body = remainder[: next_heading.start()] if next_heading else remainder
    return _clip(body.strip().replace("\n", " "), max_chars)


def _clip(text: str, max_chars: int) -> str:
    clipped = re.sub(r"\s+", " ", text).strip()
    if len(clipped) <= max_chars:
        return clipped
    return clipped[:max_chars].rstrip() + "…"
