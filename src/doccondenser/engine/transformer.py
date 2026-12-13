"""TransformEngine: paste-area translation and proofreading (design goal 3).

Translation auto-detects direction (German → English, English → German,
genuinely mixed → English); proofreading corrects spelling, grammar and
punctuation in the text's own language. Both outputs replace the paste-area
content in place. Oversized pastes are chunked with the shared splitter.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass

from doccondenser.domain.errors import CancelledError, EmptyDocumentError
from doccondenser.domain.models import AppConfig
from doccondenser.llm.client import OpenAICompatClient, new_session_id
from doccondenser.text.chunking import (
    CHARS_PER_TOKEN,
    estimate_tokens,
    split_paragraph_chunks,
)
from doccondenser.text.word_counter import VisibleWordCounter

_SYSTEM_PROMPT = (
    "You are a precise text-transformation engine. You output ONLY the "
    "requested result, prefixed by one marker line, and nothing else."
)

_TRANSLATE_PROMPT = (
    "The text below is written in German or English (possibly mixed). If it "
    "is mainly German, translate it fully into natural English and begin "
    "your reply with the marker line [direction: de->en]. If it is mainly "
    "English, translate it fully into natural German and begin with the "
    "marker line [direction: en->de]. If it is genuinely mixed, translate "
    "everything into English and begin with the marker line [direction: "
    "mixed->en]. Preserve meaning, tone, and any Markdown structure.\n\n"
    "TEXT:\n\n{text}"
)

_POLISH_PROMPT = (
    "Correct the spelling, grammar and punctuation of the text below, "
    "keeping it in the SAME language(s) it is written in (if it mixes German "
    "and English, correct each part in its own language). Preserve meaning, "
    "tone, and Markdown structure; do not rephrase beyond corrections. Begin "
    "your reply with the marker line [direction: proofread]. Output only "
    "the corrected text.\n\n"
    "TEXT:\n\n{text}"
)

_MARKER_RE = re.compile(r"^\s*\[direction:\s*([a-z>\-]+)\]\s*")
_DIRECTION_NOTES = {
    "de->en": "German → English",
    "en->de": "English → German",
    "mixed->en": "mixed → English",
    "proofread": "proofread (language kept)",
}

_INPUT_BUDGET_SHARE = 0.60
_CHUNK_BUDGET_SHARE = 0.85


@dataclass(frozen=True)
class TransformResult:
    """Transformed text plus a human-readable note for the log line."""

    text: str
    note: str
    words_in: int
    words_out: int


class TransformEngine:
    def __init__(
        self, llm_client: OpenAICompatClient, word_counter: VisibleWordCounter
    ) -> None:
        self._llm = llm_client
        self._words = word_counter

    def translate(
        self, text: str, config: AppConfig, cancel_event: threading.Event
    ) -> TransformResult:
        return self._transform(
            text, config, cancel_event, _TRANSLATE_PROMPT, "translation"
        )

    def polish(
        self, text: str, config: AppConfig, cancel_event: threading.Event
    ) -> TransformResult:
        return self._transform(
            text, config, cancel_event, _POLISH_PROMPT, "proofread"
        )

    # -- internals -----------------------------------------------------------

    def _transform(
        self,
        text: str,
        config: AppConfig,
        cancel_event: threading.Event,
        prompt_template: str,
        fallback_note: str,
    ) -> TransformResult:
        if not text.strip():
            raise EmptyDocumentError("Nothing to transform.")
        words_in = self._words.count_plain_words(text)
        # One stable gateway session for the whole transform (OpenCode Go
        # routing/prompt-cache, same convention as the summarizer).
        session_id = new_session_id()

        safe_input_tokens = int(config.context_window_tokens * _INPUT_BUDGET_SHARE)
        if estimate_tokens(text) <= safe_input_tokens:
            outputs = [
                self._call(
                    config, cancel_event, prompt_template.format(text=text), session_id
                )
            ]
            chunk_count = 1
        else:
            chunk_char_budget = int(
                safe_input_tokens * _CHUNK_BUDGET_SHARE * CHARS_PER_TOKEN
            )
            chunks = split_paragraph_chunks(text, chunk_char_budget)
            outputs = []
            for chunk in chunks:
                self._check_cancel(cancel_event)
                outputs.append(
                    self._call(
                        config, cancel_event, prompt_template.format(text=chunk),
                        session_id,
                    )
                )
            chunk_count = len(chunks)

        transformed, direction = self._join_and_strip(outputs)
        note = _DIRECTION_NOTES.get(direction, fallback_note)
        if chunk_count > 1:
            note += f" (in {chunk_count} chunks)"
        return TransformResult(
            text=transformed,
            note=note,
            words_in=words_in,
            words_out=self._words.count_plain_words(transformed),
        )

    def _call(
        self,
        config: AppConfig,
        cancel_event: threading.Event,
        user_prompt: str,
        session_id: str,
    ) -> str:
        provider = config.active_provider_config()
        return self._llm.chat_completion(
            provider,
            provider.model_id or config.model_id,
            _SYSTEM_PROMPT,
            user_prompt,
            config.request_timeout_sec,
            cancel_event,
            session_id=session_id,
        )

    @staticmethod
    def _join_and_strip(outputs: list[str]) -> tuple[str, str]:
        directions: list[str] = []
        cleaned: list[str] = []
        for output in outputs:
            match = _MARKER_RE.match(output)
            if match:
                directions.append(match.group(1))
                output = _MARKER_RE.sub("", output, count=1)
            cleaned.append(output.strip())
        text = "\n\n".join(cleaned).strip()
        direction = directions[0] if directions else ""
        return text, direction

    @staticmethod
    def _check_cancel(cancel_event: threading.Event) -> None:
        if cancel_event.is_set():
            raise CancelledError("Cancelled during transform.")
