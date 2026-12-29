"""OpenAI-compatible chat/completions client (tech spec §6.1, §8.9).

The two supported gateways present the same wire format but do not share
every requirement (verified 2026-12-01 against the live services):

* OpenRouter (https://openrouter.ai/api/v1) — plain bearer auth; model IDs
  are vendor-prefixed slugs (``vendor/model``); no session header.
* OpenCode Go (https://opencode.ai/inference/go/openai/v1) — bearer auth
  plus a REQUIRED stable ``x-opencode-session`` header per conversation and
  a self-identifying User-Agent (generic SDK/HTTP-library names violate its
  client policy). Model IDs are bare (``glm-5.3-flash``).
"""

import threading
import uuid

import httpx

from doccondenser.domain.errors import (
    CancelledError,
    LlmApiError,
    LlmAuthError,
    LlmRateLimitError,
)
from doccondenser.domain.models import ProviderConfig, is_local_http

USER_AGENT = "doccondenser/1.0"
_SESSION_PREFIX = "ses_"
_SESSION_HEADER = "x-opencode-session"


def new_session_id() -> str:
    """One stable conversation ID for OpenCode Go routing/prompt-cache."""
    return _SESSION_PREFIX + uuid.uuid4().hex


class OpenAICompatClient:
    """Synchronous OpenAI-compatible ``POST /chat/completions`` client.

    Retry policy (spec §6.1):
      * 401/403 → :class:`LlmAuthError` immediately (never retried).
      * 429 / 5xx → up to ``TRANSIENT_RETRIES`` retries with exponential
        backoff (cancel-aware); then ``LlmRateLimitError`` / ``LlmApiError``.
      * other 4xx, malformed payloads → :class:`LlmApiError` immediately.
      * connection/timeout errors → up to ``NETWORK_RETRIES`` retries.
      * HTTP 200 with null/empty content (reasoning models sometimes spend
        the response on reasoning only) → up to ``EMPTY_CONTENT_RETRIES``
        retries; a repeat call normally produces content.
    """

    BACKOFF_SECONDS: tuple[float, ...] = (1, 2, 4)
    TRANSIENT_RETRIES = 3
    NETWORK_RETRIES = 2
    EMPTY_CONTENT_RETRIES = 1

    def chat_completion(
        self,
        provider: ProviderConfig,
        model_id: str,
        system_prompt: str,
        user_prompt: str,
        timeout_sec: int,
        cancel_event: threading.Event,
        session_id: str | None = None,
    ) -> str:
        url = provider.base_url.rstrip("/") + "/chat/completions"
        self._enforce_https(provider)
        payload = {
            "model": model_id,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.2,
            # Pin low reasoning effort: OpenRouter routes z-ai/glm-5.3-flash
            # as mandatory-reasoning with default_effort "max", so leaving it
            # unset lets the model spend the full 131,072-token completion
            # budget on reasoning and return content=null (finish_reason
            # "length"). Both gateways accept the OpenAI-style field; Go
            # already defaults to low effort. Verified live 2026-12-29:
            # default -> 300 s, content null; effort low -> ~20 s, full text.
            "reasoning_effort": "low",
        }
        headers = {
            "Authorization": f"Bearer {provider.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if provider.id == "opencode_go":
            # Required by the Go gateway on every request; stable per
            # conversation so callers may pass the run's session ID.
            headers[_SESSION_HEADER] = (
                session_id if session_id and session_id.strip() else new_session_id()
            )

        self._check_cancel(cancel_event)
        attempt = 0
        network_attempts = 0
        empty_attempts = 0
        while True:
            try:
                with httpx.Client(timeout=timeout_sec) as client:
                    response = client.post(url, json=payload, headers=headers)
                return self._handle_response(response)
            except _Transient as transient:
                attempt += 1
                if attempt > self.TRANSIENT_RETRIES:
                    transient.raise_final()
                self._wait(cancel_event, self._backoff(attempt - 1))
            except _EmptyContent:
                empty_attempts += 1
                if empty_attempts > self.EMPTY_CONTENT_RETRIES:
                    raise LlmApiError(
                        "LLM returned no content after retry "
                        "(reasoning-only response)."
                    ) from None
                self._wait(cancel_event, self._backoff(empty_attempts - 1))
            except (httpx.TimeoutException, httpx.RequestError) as exc:
                network_attempts += 1
                if network_attempts > self.NETWORK_RETRIES:
                    raise LlmApiError(
                        f"LLM endpoint unreachable after {network_attempts} attempts: {url} ({exc})"
                    ) from None
                self._wait(cancel_event, self._backoff(network_attempts - 1))

    # -- internals ---------------------------------------------------------

    def _backoff(self, index: int) -> float:
        if index < len(self.BACKOFF_SECONDS):
            return float(self.BACKOFF_SECONDS[index])
        return float(self.BACKOFF_SECONDS[-1])

    @staticmethod
    def _check_cancel(cancel_event: threading.Event) -> None:
        if cancel_event.is_set():
            raise CancelledError("Cancelled before LLM request.")

    @staticmethod
    def _wait(cancel_event: threading.Event, seconds: float) -> None:
        if cancel_event.wait(seconds):
            raise CancelledError("Cancelled during LLM backoff.")

    @staticmethod
    def _enforce_https(provider: ProviderConfig) -> None:
        base_url = provider.base_url
        if base_url.startswith("https://") or is_local_http(base_url):
            return
        raise LlmApiError(
            f"Insecure provider URL {base_url!r}: URL must start with https:// "
            "(http is allowed only for localhost / 127.0.0.1)."
        )

    def _handle_response(self, response: httpx.Response) -> str:
        status = response.status_code
        if status in (401, 403):
            raise LlmAuthError(f"LLM auth failed (HTTP {status}). Check the API key.")
        if status == 429 or 500 <= status <= 599:
            raise _Transient(status)
        if status < 200 or status >= 300:
            raise LlmApiError(f"LLM API error (HTTP {status}): {response.text[:200]}")
        try:
            body = response.json()
            message = body["choices"][0]["message"]
            content = message["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LlmApiError(f"Malformed LLM response payload: {exc}") from exc
        if not isinstance(content, str) or not content.strip():
            # Reasoning models may exhaust the request on reasoning and
            # return content=null/"" (OpenRouter: message.reasoning; Go:
            # message.reasoning_content). Retryable (see EMPTY_CONTENT_RETRIES).
            reasoning = None
            if isinstance(message, dict):
                reasoning = message.get("reasoning") or message.get("reasoning_content")
            hint = " (only reasoning tokens were produced)" if reasoning else ""
            raise _EmptyContent(f"LLM returned no content{hint}.")
        return content.strip()


class _EmptyContent(Exception):
    """Internal marker: HTTP 200 with null/empty content — retryable once.

    Reasoning models (observed live on OpenRouter's ``z-ai/glm-5.3-flash``)
    sometimes spend the entire response on reasoning tokens and return
    ``content: null``; a repeat call normally produces content.
    """


class _Transient(Exception):
    """Internal marker: transient HTTP failure eligible for retry."""

    def __init__(self, status: int) -> None:
        super().__init__(f"transient llm failure (HTTP {status})")
        self.status = status

    def raise_final(self) -> None:
        if self.status == 429:
            raise LlmRateLimitError(
                "LLM rate limit exceeded (HTTP 429 after retries)."
            ) from None
        raise LlmApiError(
            f"LLM API server error (HTTP {self.status}) after retries."
        ) from None
