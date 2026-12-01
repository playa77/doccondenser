"""OpenAI-compatible chat/completions client (tech spec §6.1, §8.9)."""

import threading
from typing import Callable

import httpx

from doccondenser.domain.errors import (
    CancelledError,
    LlmApiError,
    LlmAuthError,
    LlmRateLimitError,
)
from doccondenser.domain.models import ProviderConfig

_INSECURE_LOCAL_PREFIXES = ("http://localhost", "http://127.0.0.1")


class OpenAICompatClient:
    """Synchronous OpenAI-compatible ``POST /chat/completions`` client.

    Retry policy (spec §6.1):
      * 401/403 → :class:`LlmAuthError` immediately (never retried).
      * 429 / 5xx → up to ``TRANSIENT_RETRIES`` retries with exponential
        backoff (cancel-aware); then ``LlmRateLimitError`` / ``LlmApiError``.
      * other 4xx, malformed payloads → :class:`LlmApiError` immediately.
      * connection/timeout errors → up to ``NETWORK_RETRIES`` retries.
    """

    BACKOFF_SECONDS: tuple[float, ...] = (1, 2, 4)
    TRANSIENT_RETRIES = 3
    NETWORK_RETRIES = 2

    def chat_completion(
        self,
        provider: ProviderConfig,
        model_id: str,
        system_prompt: str,
        user_prompt: str,
        timeout_sec: int,
        cancel_event: threading.Event,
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
        }
        headers = {
            "Authorization": f"Bearer {provider.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        self._check_cancel(cancel_event)
        attempt = 0
        network_attempts = 0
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
        if base_url.startswith("https://"):
            return
        if base_url.startswith(_INSECURE_LOCAL_PREFIXES):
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
            content = body["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LlmApiError(f"Malformed LLM response payload: {exc}") from exc
        if not isinstance(content, str):
            raise LlmApiError("Malformed LLM response: content is not a string.")
        return content.strip()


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
