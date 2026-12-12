"""Polite web page fetching (design §2.4).

Same netizen etiquette as the YouTube transcript fetcher: a real browser
User-Agent, one request per run (bounded 10s/30s backoff on 429/5xx — never a
retry loop), cooperative cancellation inside every wait. Exa contents
retrieval is wired on top of this in a later task; an empty ``exa_key`` means
direct fetch only.
"""

from __future__ import annotations

import io
import threading
import urllib.parse
from dataclasses import dataclass
from typing import Callable

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader

from doccondenser.domain.errors import CancelledError, WebFetchError
from doccondenser.youtube.fetcher import USER_AGENT, _cancellable_sleep

RETRY_WAITS = (10, 30)  # bounded backoff before attempt 2 and 3; never a loop
REQUEST_TIMEOUT = 30

_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

_HTML_TYPES = ("text/html", "application/xhtml+xml")


@dataclass(frozen=True)
class PageResult:
    """A fetched page: display title (may be ``""``) and extracted text."""

    title: str
    text: str


def fetch_page(
    url: str,
    *,
    cancel_event: threading.Event | None = None,
    exa_key: str = "",
    on_stage: Callable[[str], None] | None = None,
) -> PageResult:
    """Fetch one web page politely and extract its visible text.

    Exa contents retrieval is used when ``exa_key`` is set (wired in a later
    task); the direct HTTP path below is the default and the fallback.
    """
    url = url.strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise WebFetchError(f"not a valid http(s) URL: {url!r}")

    _check_cancel(cancel_event)
    attempts = len(RETRY_WAITS) + 1
    for attempt in range(attempts):
        try:
            with httpx.Client(
                timeout=REQUEST_TIMEOUT, follow_redirects=True
            ) as client:
                response = client.get(url, headers=_HEADERS)
        except (httpx.TimeoutException, httpx.RequestError) as exc:
            raise WebFetchError(f"could not reach {url} ({exc})") from exc
        status = response.status_code
        if status == 429 or 500 <= status <= 599:
            if attempt == attempts - 1:
                raise WebFetchError(
                    f"page fetch failed (HTTP {status}) — the site is "
                    "rate-limiting or blocking automated access; do not retry "
                    "in a loop"
                )
            _cancellable_sleep(RETRY_WAITS[attempt], cancel_event)
            continue
        if not 200 <= status < 300:
            raise WebFetchError(f"page fetch failed (HTTP {status}) for {url}")
        return _extract(response, parsed, url)
    raise WebFetchError(f"page fetch failed for {url}")  # pragma: no cover


def _extract(
    response: httpx.Response, parsed: urllib.parse.ParseResult, url: str
) -> PageResult:
    content_type = response.headers.get("content-type", "")
    content_type = content_type.split(";", 1)[0].strip().lower()

    if content_type in _HTML_TYPES:
        soup = BeautifulSoup(response.text, "lxml")
        for element in soup.find_all(["script", "style"]):
            element.decompose()
        text = soup.get_text(separator=" ")
        title = soup.title.get_text().strip() if soup.title else ""
    elif content_type == "text/plain":
        text = response.text
        title = ""
    elif content_type == "application/pdf":
        try:
            reader = PdfReader(io.BytesIO(response.content))
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
        except Exception as exc:  # pypdf raises a variety on corrupt input
            raise WebFetchError(f"could not extract the PDF at {url} ({exc})") from exc
        title = ""
    else:
        raise WebFetchError(
            f"unsupported content type {content_type!r} at {url}"
        )

    if not text.strip():
        raise WebFetchError(f"the page at {url} came back with no extractable text")
    return PageResult(title=title or (parsed.netloc or "page"), text=text.strip() + "\n")


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError("Cancelled before page fetch.")
