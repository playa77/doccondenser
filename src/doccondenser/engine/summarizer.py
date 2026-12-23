"""Summarization engine: single-pass, map-reduce chunking, ratio loop
(tech spec §8.10; design §6.2, DD-02, DD-03)."""

import threading

from doccondenser.domain.errors import (
    CancelledError,
    EmptyDocumentError,
)
from doccondenser.domain.models import (
    AppConfig,
    LengthTarget,
    SummaryResult,
)
from doccondenser.llm.client import OpenAICompatClient, new_session_id
from doccondenser.text.chunking import (
    CHARS_PER_TOKEN,
    estimate_tokens,
    split_paragraph_chunks,
)
from doccondenser.text.word_counter import VisibleWordCounter

_INPUT_BUDGET_SHARE = 0.60
_CHUNK_BUDGET_SHARE = 0.85
_MAX_RECURSION_DEPTH = 5

_SYSTEM_PROMPT = (
    "You are a precise document-condensation engine. You output ONLY Markdown "
    "prose (headings, lists, paragraphs). Never add commentary, apologies, or "
    "notes about the instruction. Honor the requested visible-word count as "
    "closely as possible; Markdown syntax is not counted as visible words."
)


class SummarizationEngine:
    def __init__(
        self, llm_client: OpenAICompatClient, word_counter: VisibleWordCounter
    ) -> None:
        self._llm = llm_client
        self._words = word_counter

    def summarize(
        self,
        text: str,
        source_visible_words: int,
        target: LengthTarget,
        config: AppConfig,
        cancel_event: threading.Event,
    ) -> SummaryResult:
        if not text.strip() or source_visible_words <= 0:
            raise EmptyDocumentError("No source text to summarize.")

        # One stable gateway session per summarization run (OpenCode Go
        # requires a stable per-conversation x-opencode-session).
        session_id = new_session_id()
        target_words = target.target_words(source_visible_words)
        # Chunk targets compress harder than the final target so the
        # synthesis still has material to work with. For ratio targets this
        # is exactly the previous max(2, ratio/2) behavior.
        effective_ratio = max(1.0, source_visible_words / target_words)
        sub_ratio = max(2.0, effective_ratio / 2)
        best_md, chunks_used = self._condense(
            text, target_words, sub_ratio, config, cancel_event,
            depth=0, session_id=session_id,
        )

        best_delta = abs(self._words.count_markdown_words(best_md) - target_words)
        attempts = 1
        for _ in range(config.max_ratio_retries):
            self._check_cancel(cancel_event)
            actual = self._words.count_markdown_words(best_md)
            if self._within_tolerance(actual, target_words, config.ratio_tolerance_pct):
                break
            revised = self._call_llm(
                config,
                cancel_event,
                _adjust_prompt(actual, target_words),
                best_md,
                session_id=session_id,
            )
            attempts += 1
            revised_words = self._words.count_markdown_words(revised)
            delta = abs(revised_words - target_words)
            if delta < best_delta:
                best_md, best_delta = revised, delta

        actual_words = self._words.count_markdown_words(best_md)
        return SummaryResult(
            markdown_content=best_md,
            source_visible_words=source_visible_words,
            target_visible_words=target_words,
            actual_visible_words=actual_words,
            attempts_used=attempts,
            within_tolerance=self._within_tolerance(
                actual_words, target_words, config.ratio_tolerance_pct
            ),
            chunks_used=chunks_used,
        )

    # -- condensation (single-pass or map-reduce) ---------------------------

    def _condense(
        self,
        text: str,
        target_words: int,
        sub_ratio: float,
        config: AppConfig,
        cancel_event: threading.Event,
        depth: int,
        session_id: str,
    ) -> tuple[str, int]:
        safe_input_tokens = int(config.context_window_tokens * _INPUT_BUDGET_SHARE)
        if estimate_tokens(text) <= safe_input_tokens:
            return (
                self._call_llm(
                    config, cancel_event, _condense_prompt(target_words), text, session_id
                ),
                1,
            )

        chunk_char_budget = int(safe_input_tokens * _CHUNK_BUDGET_SHARE * CHARS_PER_TOKEN)
        chunks = split_paragraph_chunks(text, chunk_char_budget)
        partials: list[str] = []
        for chunk in chunks:
            self._check_cancel(cancel_event)
            chunk_words = self._words.count_plain_words(chunk)
            chunk_target = max(40, round(chunk_words / sub_ratio))
            partials.append(
                self._call_llm(
                    config, cancel_event, _chunk_prompt(chunk_target), chunk, session_id
                )
            )
        combined = "\n\n".join(partials)
        if estimate_tokens(combined) > safe_input_tokens:
            if depth < _MAX_RECURSION_DEPTH:
                combined, _ = self._condense(
                    combined, target_words, sub_ratio, config, cancel_event,
                    depth + 1, session_id,
                )
            else:  # pragma: no cover - converges far earlier in practice
                combined = combined[: int(safe_input_tokens * CHARS_PER_TOKEN)]
        return (
            self._call_llm(
                config, cancel_event, _synthesis_prompt(target_words), combined, session_id
            ),
            len(chunks),
        )

    # -- helpers -------------------------------------------------------------

    def _call_llm(
        self,
        config: AppConfig,
        cancel_event: threading.Event,
        instruction: str,
        document: str = "",
        session_id: str | None = None,
    ) -> str:
        provider = config.active_provider_config()
        user_prompt = f"{instruction}\n\n{document}" if document else instruction
        return self._llm.chat_completion(
            provider,
            # Model IDs are per-provider (the gateways do not share a
            # namespace); the mirror is only a fallback for hand-built configs.
            provider.model_id or config.model_id,
            _SYSTEM_PROMPT,
            user_prompt,
            config.request_timeout_sec,
            cancel_event,
            session_id=session_id,
        )

    @staticmethod
    def _within_tolerance(actual: int, target: int, tolerance_pct: int) -> bool:
        return abs(actual - target) / target * 100 <= tolerance_pct

    @staticmethod
    def _check_cancel(cancel_event: threading.Event) -> None:
        if cancel_event.is_set():
            raise CancelledError("Cancelled during summarization.")


def _condense_prompt(target_words: int) -> str:
    return (
        f"Condense the following document into a Markdown summary of "
        f"approximately {target_words} visible words. Preserve the key points, "
        f"structure, and any names or figures. Output only the Markdown summary.\n\n"
        f"DOCUMENT:"
    )


def _chunk_prompt(chunk_target: int) -> str:
    return (
        f"This is one section of a larger document. Summarize this section into "
        f"Markdown of approximately {chunk_target} visible words, preserving its "
        f"key points. Output only the Markdown section summary.\n\n"
        f"SECTION:"
    )


def _synthesis_prompt(target_words: int) -> str:
    return (
        f"The following are section summaries of one document. Synthesize them "
        f"into a single coherent Markdown summary of approximately {target_words} "
        f"visible words. Remove redundancy. Output only the Markdown summary.\n\n"
        f"SECTION SUMMARIES:"
    )


def _adjust_prompt(actual_words: int, target_words: int) -> str:
    direction = (
        "expand" if actual_words < target_words else "condense"
    )
    return (
        f"The following Markdown summary currently has {actual_words} visible words. "
        f"{direction.capitalize()} it to approximately {target_words} visible words "
        f"while keeping its meaning, structure, and key facts. "
        f"Output only the revised Markdown summary.\n\n"
        f"SUMMARY:"
    )
