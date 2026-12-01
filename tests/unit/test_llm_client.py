"""Tests for OpenAICompatClient (spec §6.1, §8.9)."""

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
    id="openrouter", label="OpenRouter", base_url="https://openrouter.ai/api/v1", api_key="sk-test-abc"
)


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
        body = __import__("json").loads(request.content)
        assert body == {
            "model": "z-ai/glm-5.3-flash",
            "messages": [
                {"role": "system", "content": "sys prompt"},
                {"role": "user", "content": "usr"},
            ],
            "temperature": 0.2,
        }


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
