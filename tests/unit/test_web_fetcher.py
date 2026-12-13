"""Web page fetching — polite, bounded, one request per run (design §2.4)."""

import threading

import httpx
import pytest
import respx

from doccondenser.domain.errors import CancelledError, WebFetchError
from doccondenser.web.fetcher import PageResult, fetch_page

from tests.fixtures import build_pdf_bytes

URL = "https://example.com/article"

HTML = """
<html><head><title>Example Article — great read</title></head>
<body><script>var x = "ignore me";</script>
<p>First paragraph of the page.</p><p>Second paragraph here.</p>
<style>.body { color: red; }</style></body></html>
"""


def fast_sleep(monkeypatch):
    monkeypatch.setattr(
        "doccondenser.web.fetcher._cancellable_sleep", lambda *a, **k: None
    )


class TestDirectFetch:
    @respx.mock
    def test_html_page_extracted_with_title(self):
        respx.get(URL).respond(
            200, text=HTML, headers={"content-type": "text/html; charset=utf-8"}
        )
        result = fetch_page(URL, cancel_event=threading.Event())
        assert "First paragraph of the page." in result.text
        assert "ignore me" not in result.text
        assert ".body" not in result.text
        assert result.title == "Example Article — great read"

    @respx.mock
    def test_plain_text_passthrough(self):
        respx.get(URL).respond(
            200, text="just plain text words\n", headers={"content-type": "text/plain"}
        )
        result = fetch_page(URL, cancel_event=threading.Event())
        assert result.text.strip() == "just plain text words"

    @respx.mock
    def test_pdf_content_extracted(self):
        respx.get(URL).respond(
            200,
            content=build_pdf_bytes(["Pdf page words here."]),
            headers={"content-type": "application/pdf"},
        )
        result = fetch_page(URL, cancel_event=threading.Event())
        assert "Pdf page words here." in result.text

    @respx.mock
    def test_missing_title_falls_back_to_domain(self):
        respx.get(URL).respond(
            200,
            text="<html><body><p>words</p></body></html>",
            headers={"content-type": "text/html"},
        )
        assert fetch_page(URL, cancel_event=threading.Event()).title == "example.com"

    @respx.mock
    def test_unsupported_content_type_rejected(self):
        respx.get(URL).respond(
            200, content=b"\x00\x01", headers={"content-type": "application/octet-stream"}
        )
        with pytest.raises(WebFetchError):
            fetch_page(URL, cancel_event=threading.Event())

    @respx.mock
    def test_empty_page_rejected(self):
        respx.get(URL).respond(
            200, text="<html><body></body></html>", headers={"content-type": "text/html"}
        )
        with pytest.raises(WebFetchError):
            fetch_page(URL, cancel_event=threading.Event())


class TestEtiquette:
    @respx.mock
    def test_429_retried_bounded_then_fails(self, monkeypatch):
        fast_sleep(monkeypatch)
        route = respx.get(URL).respond(429)
        with pytest.raises(WebFetchError) as exc:
            fetch_page(URL, cancel_event=threading.Event())
        assert route.call_count == 3  # 1 + two bounded retries
        assert "429" in str(exc.value)

    @respx.mock
    def test_500_retried_bounded_then_fails(self, monkeypatch):
        fast_sleep(monkeypatch)
        route = respx.get(URL).respond(500)
        with pytest.raises(WebFetchError):
            fetch_page(URL, cancel_event=threading.Event())
        assert route.call_count == 3

    @respx.mock
    def test_success_after_one_throttle(self, monkeypatch):
        fast_sleep(monkeypatch)
        route = respx.get(URL)
        route.side_effect = [
            httpx.Response(429),
            httpx.Response(200, text=HTML, headers={"content-type": "text/html"}),
        ]
        result = fetch_page(URL, cancel_event=threading.Event())
        assert route.call_count == 2
        assert "First paragraph" in result.text

    def test_invalid_url_rejected_without_request(self):
        with pytest.raises(WebFetchError):
            fetch_page("not a url", cancel_event=threading.Event())
        with pytest.raises(WebFetchError):
            fetch_page("ftp://example.com/x", cancel_event=threading.Event())

    @respx.mock
    def test_cancel_during_backoff_raises(self):
        cancel = threading.Event()
        cancel.set()
        respx.get(URL).respond(429)
        with pytest.raises(CancelledError):
            fetch_page(URL, cancel_event=cancel)


class TestBrowserHeaders:
    @respx.mock
    def test_request_carries_browser_identity(self):
        route = respx.get(URL).respond(
            200, text=HTML, headers={"content-type": "text/html"}
        )
        fetch_page(URL, cancel_event=threading.Event())
        request = route.calls[0].request
        assert "Mozilla/5.0" in request.headers["user-agent"]
        assert "text/html" in request.headers["accept"]


class TestPageResult:
    def test_shape(self):
        result = PageResult(title="t", text="body")
        assert (result.title, result.text) == ("t", "body")


EXA_URL = "https://api.exa.ai/contents"


class TestExaRetrieval:
    """Exa contents is used when a key is configured; direct is the fallback."""

    @respx.mock
    def test_exa_used_when_key_configured(self):
        exa = respx.post(EXA_URL).respond(
            200, json={"results": [{"title": "Exa Title", "text": "clean page text"}]}
        )
        direct = respx.get(URL)
        result = fetch_page(URL, cancel_event=threading.Event(), exa_key="exa-k")
        assert exa.call_count == 1
        assert direct.call_count == 0
        assert result.text == "clean page text\n"
        assert result.title == "Exa Title"
        assert exa.calls[0].request.headers["x-api-key"] == "exa-k"

    @respx.mock
    def test_exa_failure_falls_back_to_direct(self):
        respx.post(EXA_URL).respond(500)
        direct = respx.get(URL).respond(
            200, text=HTML, headers={"content-type": "text/html"}
        )
        stages = []
        result = fetch_page(
            URL, cancel_event=threading.Event(), exa_key="exa-k", on_stage=stages.append
        )
        assert direct.call_count == 1
        assert "First paragraph" in result.text
        assert any("Exa retrieval failed" in s for s in stages)

    @respx.mock
    def test_exa_empty_results_fall_back(self):
        respx.post(EXA_URL).respond(200, json={"results": []})
        direct = respx.get(URL).respond(
            200, text=HTML, headers={"content-type": "text/html"}
        )
        result = fetch_page(URL, cancel_event=threading.Event(), exa_key="exa-k")
        assert direct.call_count == 1
        assert "First paragraph" in result.text

    @respx.mock
    def test_exa_throttle_retried_once_then_falls_back(self, monkeypatch):
        fast_sleep(monkeypatch)
        exa = respx.post(EXA_URL)
        exa.side_effect = [httpx.Response(429), httpx.Response(429)]
        respx.get(URL).respond(200, text=HTML, headers={"content-type": "text/html"})
        result = fetch_page(URL, cancel_event=threading.Event(), exa_key="exa-k")
        assert exa.call_count == 2  # one bounded retry, then fallback
        assert "First paragraph" in result.text

    @respx.mock
    def test_no_key_means_direct_only(self):
        exa = respx.post(EXA_URL)
        direct = respx.get(URL).respond(
            200, text=HTML, headers={"content-type": "text/html"}
        )
        fetch_page(URL, cancel_event=threading.Event())
        assert exa.call_count == 0
        assert direct.call_count == 1

    @respx.mock
    def test_cancel_during_exa_backoff_raises(self):
        cancel = threading.Event()
        cancel.set()
        respx.post(EXA_URL).respond(429)
        with pytest.raises(CancelledError):
            fetch_page(URL, cancel_event=cancel, exa_key="exa-k")
