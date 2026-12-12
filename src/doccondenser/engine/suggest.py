"""In-app research topic suggestions (design goal 5, stage 1).

One cheap LLM call on the app's own provider: propose 3-5 deep-research
questions the source raises, then STOP and wait for the user's instructions
— the expensive Hermes run only happens when the user says go.
"""

from __future__ import annotations

import re
import threading

from doccondenser.domain.errors import (
    CancelledError,
    EmptyDocumentError,
    LlmApiError,
)
from doccondenser.domain.models import AppConfig
from doccondenser.llm.client import OpenAICompatClient, new_session_id

_MAX_SOURCE_CHARS = 20_000

_SYSTEM_PROMPT = (
    "You propose research topics. Reply with ONLY a numbered list of 3 to 5 "
    "concrete, researchable questions, no commentary."
)
_SUGGEST_PROMPT = (
    "The source below is the starting point for a deep research run. "
    "Propose 3 to 5 deep-research questions it raises or that it leaves "
    "open.\n\nSOURCE (truncated):\n\n{text}"
)
_NUMBERED_RE = re.compile(r"^\s*(\d+)[.)]?\s+(.+?)\s*$")


class SuggestEngine:
    def __init__(self, llm_client: OpenAICompatClient) -> None:
        self._llm = llm_client

    def suggest(
        self, text: str, config: AppConfig, cancel_event: threading.Event
    ) -> list[str]:
        """3-5 research questions raised by ``text``; raises if unparsable."""
        if not text.strip():
            raise EmptyDocumentError("Nothing to suggest topics from.")
        if cancel_event.is_set():
            raise CancelledError("Cancelled before suggestion call.")

        provider = config.active_provider_config()
        output = self._llm.chat_completion(
            provider,
            provider.model_id or config.model_id,
            _SYSTEM_PROMPT,
            _SUGGEST_PROMPT.format(text=text[:_MAX_SOURCE_CHARS]),
            config.request_timeout_sec,
            cancel_event,
            session_id=new_session_id(),
        )

        questions: list[str] = []
        for line in output.splitlines():
            match = _NUMBERED_RE.match(line)
            if match:
                questions.append(match.group(2))
        if len(questions) < 3:
            raise LlmApiError(
                "suggestions unparsable — the model replied:\n" + output[:300]
            )
        return questions[:5]
