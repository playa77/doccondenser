"""Prompt builders for Hermes child sessions (design §2.3).

Both prompts share one contract: name the skill, name the source file, give
the app-chosen slug so the expected deliverable path is known in advance,
forbid questions (headless runs cannot answer them), and demand the report
on disk per the skill's own conventions.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

_SLUG_ILLEGAL = re.compile(r"[^a-z0-9\s-]")
MAX_SLUG_CHARS = 64


def slugify(text: str, max_words: int = 6) -> str:
    """Kebab-case slug from free text; ``source`` when nothing survives."""
    normalized = unicodedata.normalize("NFKC", text).lower()
    words = _SLUG_ILLEGAL.sub(" ", normalized).split()
    slug = "-".join(words[:max_words])[:MAX_SLUG_CHARS].strip("-")
    return slug or "source"


def report_path_for(slug: str) -> Path:
    """The skill's mandatory deliverable path for a given slug."""
    return Path.home() / "RESEARCH" / slug / "08_report" / "report.md"


KIND_NOTES: dict[str, str] = {
    "file": "the intermediate source file: the original document's full "
    "extracted text with a provenance header naming the original",
    "paste": "the intermediate source file: the pasted text in full with a "
    "provenance header",
    "url": "the intermediate source file: the fetched page's full text with "
    "a provenance header",
    "youtube": "the intermediate source file: the video's full transcript "
    "with a provenance header",
}


def analysis_prompt(source_path: Path, kind_note: str, slug: str) -> str:
    """Brief the intelligence-analysis skill on one source document."""
    report = report_path_for(slug)
    return (
        "Run the intelligence-analysis skill on the subject below.\n\n"
        f"Subject and primary evidence: the file {source_path} "
        f"({kind_note}). Its contents are the analysis's starting point, "
        "not its boundary.\n\n"
        "You have full collection authority and are expected to use it: "
        "web search, first-hand platform reads, page fetches and "
        "extraction, archive pulls — whatever the skill's own procedure "
        "calls for to corroborate, extend and discriminate. Apply the "
        "skill's evidence discipline to everything you collect, and "
        "observe network etiquette: a real browser user-agent, spaced "
        "requests, bounded backoff on 429/5xx, never a retry loop. Where "
        "something is genuinely inaccessible (a login wall, deleted "
        "content), record it in the gap register with its state instead "
        "of pretending.\n\n"
        "Do not ask questions and do not use clarify: infer sensible "
        "defaults and label them as assumptions in the report.\n\n"
        f"Write the deliverable report to {report} (slug: {slug}), "
        "following the skill's 12-section deliverable structure. When "
        "finished, reply with only the report's absolute path and its "
        "bottom line."
    )


def research_prompt(
    source_path: Path | None,
    kind_note: str,
    instructions: str,
    slug: str,
) -> str:
    """Brief the deep-research skill with user instructions and context."""
    report = report_path_for(slug)
    context = ""
    if source_path is not None:
        context = (
            f"\nStarting context (optional first reading): the file "
            f"{source_path} ({kind_note}).\n"
        )
    return (
        "Run the deep-research skill.\n\n"
        f"Topic and user instructions: {instructions}\n"
        f"{context}\n"
        "Classify the question per the skill, then infer scope, audience "
        "and citation level from the context and label them as assumptions "
        "— do not ask questions (the skill's batch-or-infer convention).\n\n"
        f"Write the full deliverable tree under {report.parent.parent} with "
        f"the primary report at {report}. When finished, reply with only "
        "the report's absolute path and a two-sentence executive summary."
    )
