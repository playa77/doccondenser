"""Tests for OpenAICompatClient (spec §6.1, §8.9).

Provider realities verified live on 2026-12-01:
- OpenRouter: https://openrouter.ai/api/v1, vendor-prefixed model IDs
  (e.g. ``z-ai/glm-5.3-flash``), no session header required.
- OpenCode Go: https://opencode.ai/inference/go/openai/v1, bare model IDs
  (e.g. ``glm-5.3-flash``), REQUIRED stable ``x-opencode-session`` header and
  a self-identifying User-Agent (https://opencode.ai/docs/console/go).
"""

import json
import threading

import httpx
import pytest
import respx

from doccondenser.domain.errors import (
    CancelledError,
    LlmApiError,
    LlmAuthError,
    LlmRateLimitError,
)
from doccondenser.domain.models import ProviderConfig
from doccondenser.llm.client import OpenAICompatClient

PROVIDER = ProviderConfig(
    id="openrouter",
    label="OpenRouter",
    base_url="https://openrouter.ai/api/v1",
    api_key="sk-test-abc",
    model_id="z-ai/glm-5.3-flash",
)

GO_PROVIDER = ProviderConfig(
    id="opencode_go",
    label="OpenCode Go",
    base_url="https://opencode.ai/inference/go/openai/v1",
    api_key="oc-test-abc",
    model_id="glm-5.3-flash",
)

GO_URL = "https://opencode.ai/inference/go/openai/v1/chat/completions"


@pytest.fixture()
def client():
    return OpenAICompatClient()


@pytest.fixture()
def no_backoff(monkeypatch):
    monkeypatch.setattr("doccondenser.llm.client.OpenAICompatClient.BACKOFF_SECONDS", (0, 0, 0))


def ok_response(content="  # Summary\nwords here  "):
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content}}]})


class TestSuccess:
    @respx.mock
    def test_returns_stripped_content(self, client):
        route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            return_value=ok_response("  hello words  ")
        )
        result = client.chat_completion(
            PROVIDER, "m-1", "sys", "user text", 30, threading.Event()
        )
        assert result == "hello words"
        assert route.called

    @respx.mock
    def test_request_body_and_headers(self, client):
        route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            return_value=ok_response()
        )
        client.chat_completion(PROVIDER, "z-ai/glm-5.3-flash", "sys prompt", "usr", 30, threading.Event())
        request = route.calls.last.request
        assert request.headers["Authorization"] == "Bearer sk-test-abc"
        assert request.headers["Content-Type"] == "application/json"
        assert request.headers["User-Agent"] == "doccondenser/1.0"
        body = json.loads(request.content)
        assert body == {
            "model": "z-ai/glm-5.3-flash",
            "messages": [
                {"role": "system", "content": "sys prompt"},
                {"role": "user", "content": "usr"},
            ],
            "temperature": 0.2,
            "reasoning_effort": "low",
        }


class TestReasoningEffortPin:
    """Pin ``reasoning_effort: "low"`` on every request.

    OpenRouter's catalog advertises z-ai/glm-5.3-flash as mandatory-reasoning
    with ``default_effort: "max"``. Left alone, the model spends the whole
    131,072-token completion budget on reasoning and returns ``content: null``
    with ``finish_reason: "length"`` (observed live on an 80 KB transcript).
    OpenCode Go already defaults to low effort. Both gateways accept the
    OpenAI-style ``reasoning_effort`` field; verified live on OpenRouter —
    same request: 300 s with content null at default effort vs ~20 s with a
    full summary at effort low.
    """

    @respx.mock
    def test_openrouter_sends_low_reasoning_effort(self, client):
        route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            return_value=ok_response()
        )
        client.chat_completion(PROVIDER, "z-ai/glm-5.3-flash", "s", "u", 30, threading.Event())
        body = json.loads(route.calls.last.request.content)
        assert body["reasoning_effort"] == "low"

    @respx.mock
    def test_opencode_go_sends_low_reasoning_effort(self, client):
        route = respx.post(GO_URL).mock(return_value=ok_response())
        client.chat_completion(GO_PROVIDER, "glm-5.3-flash", "s", "u", 30, threading.Event())
        body = json.loads(route.calls.last.request.content)
        assert body["reasoning_effort"] == "low"


class TestProviderSpecificHeaders:
    """Each gateway's contract is honored, not just the OpenAI common core."""

    @respx.mock
    def test_openrouter_sends_no_session_header(self, client):
        route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            return_value=ok_response()
        )
        client.chat_completion(PROVIDER, "m", "s", "u", 30, threading.Event())
        assert "x-opencode-session" not in route.calls.last.request.headers

    @respx.mock
    def test_opencode_go_session_header_stable_when_given(self, client):
        """A conversation's calls must reuse ONE session id (Go routing/cache)."""
        route = respx.post(GO_URL).mock(return_value=ok_response())
        for _ in range(2):
            client.chat_completion(
                GO_PROVIDER, "glm-5.3-flash", "s", "u", 30, threading.Event(),
                session_id="ses_fixed-conversation",
            )
        sessions = [call.request.headers["x-opencode-session"] for call in route.calls]
        assert sessions == ["ses_fixed-conversation", "ses_fixed-conversation"]

    @respx.mock
    def test_opencode_go_generates_session_when_not_given(self, client):
        route = respx.post(GO_URL).mock(return_value=ok_response())
        client.chat_completion(GO_PROVIDER, "glm-5.3-flash", "s", "u", 30, threading.Event())
        session = route.calls.last.request.headers["x-opencode-session"]
        assert session.startswith("ses_") and len(session) > len("ses_")

    @respx.mock
    def test_opencode_go_identifying_user_agent(self, client):
        """Go rejects generic SDK/HTTP-library user agents; must identify itself."""
        route = respx.post(GO_URL).mock(return_value=ok_response())
        client.chat_completion(GO_PROVIDER, "glm-5.3-flash", "s", "u", 30, threading.Event())
        assert route.calls.last.request.headers["User-Agent"] == "doccondenser/1.0"


class TestAuthFailFast:
    @respx.mock
    def test_401_raises_immediately(self, client, no_backoff):
        route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            return_value=httpx.Response(401, json={"error": "bad key"})
        )
        with pytest.raises(LlmAuthError):
            client.chat_completion(PROVIDER, "m", "s", "u", 30, threading.Event())
        assert route.call_count == 1

    @respx.mock
    def test_403_raises_immediately(self, client, no_backoff):
        respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            return_value=httpx.Response(403, json={})
        )
        with pytest.raises(LlmAuthError):
            client.chat_completion(PROVIDER, "m", "s", "u", 30, threading.Event())


class TestTransientRetries:
    @respx.mock
    def test_429_then_200_succeeds(self, client, no_backoff):
        route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            side_effect=[
                httpx.Response(429, json={}),
                ok_response(),
            ]
        )
        result = client.chat_completion(PROVIDER, "m", "s", "u", 30, threading.Event())
        assert result.startswith("# Summary")
        assert route.call_count == 2

    @respx.mock
    def test_429_exhausted_raises_rate_limit(self, client, no_backoff):
        route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            return_value=httpx.Response(429, json={})
        )
        with pytest.raises(LlmRateLimitError):
            client.chat_completion(PROVIDER, "m", "s", "u", 30, threading.Event())
        assert route.call_count == 4  # 1 + 3 retries

    @respx.mock
    def test_5xx_exhausted_raises_api_error(self, client, no_backoff):
        route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            return_value=httpx.Response(503, json={})
        )
        with pytest.raises(LlmApiError) as excinfo:
            client.chat_completion(PROVIDER, "m", "s", "u", 30, threading.Event())
        assert not isinstance(excinfo.value, LlmRateLimitError)
        assert route.call_count == 4

    @respx.mock
    def test_other_4xx_immediate(self, client, no_backoff):
        route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            return_value=httpx.Response(400, json={})
        )
        with pytest.raises(LlmApiError):
            client.chat_completion(PROVIDER, "m", "s", "u", 30, threading.Event())
        assert route.call_count == 1

    @respx.mock
    def test_malformed_payload_immediate(self, client, no_backoff):
        respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            return_value=httpx.Response(200, json={"choices": []})
        )
        with pytest.raises(LlmApiError, match="Malformed"):
            client.chat_completion(PROVIDER, "m", "s", "u", 30, threading.Event())

    @respx.mock
    def test_network_error_retried_twice_then_api_error(self, client, no_backoff):
        route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            side_effect=httpx.ConnectError("refused")
        )
        with pytest.raises(LlmApiError):
            client.chat_completion(PROVIDER, "m", "s", "u", 30, threading.Event())
        assert route.call_count == 3  # 1 + 2 retries


class TestEmptyContent:
    """Reasoning models can return content=null with only reasoning text.

    Observed live on OpenRouter's z-ai/glm-5.3-flash: an otherwise valid
    response with content=None and reasoning text. One bounded retry — a
    repeat call normally produces content — must happen before failing.
    """

    @respx.mock
    def test_null_content_retried_once_then_content(self, client, no_backoff):
        route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            side_effect=[
                httpx.Response(200, json={
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "reasoning": "thought hard, said nothing",
                        },
                    }],
                }),
                ok_response(),
            ]
        )
        result = client.chat_completion(PROVIDER, "m", "s", "u", 30, threading.Event())
        assert result == "# Summary\nwords here"
        assert route.call_count == 2

    @respx.mock
    def test_null_content_exhausted_raises_clear_error(self, client, no_backoff):
        route = respx.post(GO_URL).mock(
            return_value=httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": None}}],
            })
        )
        with pytest.raises(LlmApiError, match="no content"):
            client.chat_completion(GO_PROVIDER, "glm-5.3-flash", "s", "u", 30, threading.Event())
        # 1 + EMPTY_CONTENT_RETRIES(1), independent of the 429/5xx budget.
        assert route.call_count == 2

    @respx.mock
    def test_empty_string_content_retried_too(self, client, no_backoff):
        """content=\"\" is as useless as null for a summarizer."""
        route = respx.post(GO_URL).mock(
            side_effect=[
                httpx.Response(200, json={
                    "choices": [{"message": {"role": "assistant", "content": ""}}],
                }),
                ok_response("recovered"),
            ]
        )
        assert client.chat_completion(GO_PROVIDER, "glm-5.3-flash", "s", "u", 30, threading.Event()) == "recovered"
        assert route.call_count == 2

    @respx.mock
    def test_cancel_during_empty_content_backoff_aborts(self, client, no_backoff, monkeypatch):
        respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            return_value=httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": None}}],
            })
        )
        event = threading.Event()

        def set_cancel(seconds, timeout=None):
            event.set()
            return True

        monkeypatch.setattr(event, "wait", set_cancel)
        with pytest.raises(CancelledError):
            client.chat_completion(PROVIDER, "m", "s", "u", 30, event)


class TestTransportSecurity:
    @respx.mock
    def test_localhost_http_allowed(self, client):
        local = ProviderConfig(id="openrouter", label="L", base_url="http://localhost:1234/v1", api_key="k")
        route = respx.post("http://localhost:1234/v1/chat/completions").mock(return_value=ok_response())
        assert client.chat_completion(local, "m", "s", "u", 30, threading.Event()) is not None
        assert route.called

    @respx.mock
    def test_insecure_remote_rejected_before_request(self, client):
        respx.post("http://evil.example.com/v1/chat/completions").mock(return_value=ok_response())
        insecure = ProviderConfig(id="openrouter", label="L", base_url="http://evil.example.com/v1", api_key="k")
        with pytest.raises(LlmApiError, match="https"):
            client.chat_completion(insecure, "m", "s", "u", 30, threading.Event())

    def test_localhost_lookalike_rejected_before_request(self, client):
        """http://localhost.evil.example.com must NOT pass as local (#review-5)."""
        respx.post("http://localhost.evil.example.com/v1/chat/completions").mock(
            return_value=ok_response()
        )
        evil = ProviderConfig(
            id="openrouter", label="E",
            base_url="http://localhost.evil.example.com/v1", api_key="k",
        )
        with pytest.raises(LlmApiError, match="https"):
            client.chat_completion(evil, "m", "s", "u", 30, threading.Event())


class TestCancellation:
    @respx.mock
    def test_precancelled_event_never_requests(self, client):
        route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(return_value=ok_response())
        event = threading.Event()
        event.set()
        with pytest.raises(CancelledError):
            client.chat_completion(PROVIDER, "m", "s", "u", 30, event)
        assert not route.called

    @respx.mock
    def test_cancel_during_backoff_aborts(self, client, monkeypatch):
        route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            return_value=httpx.Response(429, json={})
        )
        event = threading.Event()

        def set_cancel(seconds, timeout=None):
            event.set()
            return True

        monkeypatch.setattr(event, "wait", set_cancel)
        with pytest.raises(CancelledError):
            client.chat_completion(PROVIDER, "m", "s", "u", 30, event)
        assert route.call_count == 1
