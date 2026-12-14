"""The persistent intermediate source file (spec 2026-12-14, §2–§4).

Every source kind is normalized at materialize time into one durable
``<stem>.source.md``: a provenance header between two ``---`` lines, then the
full text verbatim. All deliverables derive from this file — summaries read
its body, Hermes children receive its path — so later runs, new deliverable
targets and crash recovery all reuse one extraction.
"""

from __future__ import annotations

import importlib.metadata
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from doccondenser.domain.models import SourceMaterial
from doccondenser.files.writer import OutputWriter

INTERMEDIATE_SUFFIX = ".source.md"
_STEM_TAIL = ".source"

try:
    _APP_VERSION = importlib.metadata.version("doccondenser")
except importlib.metadata.PackageNotFoundError:  # pragma: no cover - dev checkouts
    _APP_VERSION = "unknown"


def base_stem(path: Path | str) -> str:
    """The raw source's stem: ``<title>.source.md`` → ``<title>``."""
    stem = Path(path).stem
    if stem.endswith(_STEM_TAIL):
        stem = stem[: -len(_STEM_TAIL)]
    return stem


def is_intermediate_name(filename: str) -> bool:
    """True for app-generated intermediate files (case-insensitive)."""
    return filename.lower().endswith(INTERMEDIATE_SUFFIX)


def read_header(path: Path) -> dict[str, str]:
    """The provenance header's keys, or ``{}`` when there is no valid block.

    A valid block opens with a ``---`` line and is closed by a second one;
    an unclosed block means the file is not a well-formed intermediate.
    """
    content = Path(path).read_text(encoding="utf-8")
    lines = content.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}
    header: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return header
        key, sep, value = line.partition(":")
        if sep:
            header[key.strip()] = value.strip()
    return {}  # no closing fence: not a well-formed header


def read_body(path: Path) -> str:
    """The full text below the header; a headerless file yields its content."""
    content = Path(path).read_text(encoding="utf-8")
    if content.startswith("---\n") and "\n---\n" in content:
        return content.split("\n---\n", 1)[1]
    return content


def ensure_intermediate(
    material: SourceMaterial,
    folder: Path,
    writer: OutputWriter,
    origin: str = "",
    provenance: dict[str, str] | None = None,
    now: datetime | None = None,
    on_stage=None,
) -> SourceMaterial:
    """Write or reuse the intermediate file for ``material``'s raw source.

    The raw source (an untouched original document or a saved ``.txt``
    capture) stays exactly as it is. Returns the material re-keyed onto the
    intermediate: ``local_path`` becomes ``<stem>.source.md`` and, on reuse,
    ``plain_text`` is read back from disk. The intermediate is reused while
    it is at least as new as the raw source; a newer raw source regenerates
    it, matching the delete-to-refetch convention of the raw captures.
    """
    raw = material.local_path
    if raw is None:  # pragma: no cover - every adapter saves a raw source first
        raise ValueError("ensure_intermediate requires a materialized raw source")
    dest = Path(folder) / f"{raw.stem}{INTERMEDIATE_SUFFIX}"
    if _is_fresh(raw, dest):
        if on_stage is not None:
            on_stage(f"Reusing intermediate {dest.name}")
        return replace(material, local_path=dest, plain_text=read_body(dest))

    timestamp = (now or datetime.now().astimezone()).isoformat(timespec="seconds")
    lines = [
        "---",
        f"source_kind: {material.kind.value}",
        f"origin: {_single_line(origin)}",
        f"captured: {timestamp}",
        f"tool: doccondenser {_APP_VERSION}",
        f"words: {material.visible_words}",
    ]
    lines += [
        f"{key}: {_single_line(value)}" for key, value in (provenance or {}).items()
    ]
    writer.write_markdown(dest, "\n".join(lines) + "\n---\n" + material.plain_text)
    if on_stage is not None:
        on_stage(f"{dest.name} written")
    return replace(material, local_path=dest)


def _is_fresh(raw: Path | None, dest: Path) -> bool:
    """True while the intermediate is at least as new as the raw source.

    Freshness also demands a well-formed header: a file without one is not
    an intermediate at all (corrupt or hand-made) and gets regenerated.
    """
    if not dest.is_file() or raw is None:
        return False
    try:
        if Path(raw).stat().st_mtime > dest.stat().st_mtime:
            return False
        return "words" in read_header(dest)
    except OSError:  # pragma: no cover - raw source vanished mid-run
        return False


def _single_line(value: str) -> str:
    """Header values are single lines: whitespace runs collapse to spaces."""
    return " ".join(str(value).split())
