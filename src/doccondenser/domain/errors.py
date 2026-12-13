"""Typed exception hierarchy (tech spec §8.2)."""


class DocCondenserError(Exception):
    """Base error for all DocCondenser failures."""


class ConfigError(DocCondenserError):
    """Invalid or unreadable configuration."""


class ExtractionError(DocCondenserError):
    """Corrupt file, DRM-protected ebook, or unreadable bytes."""


class EmptyDocumentError(ExtractionError):
    """Extracted text has 0 visible words (e.g., scanned image-only PDF)."""


class UnsupportedFormatError(ExtractionError):
    """Unsupported extension passed to the extractor."""


class LlmApiError(DocCondenserError):
    """Non-auth HTTP/network/payload failure."""


class LlmAuthError(LlmApiError):
    """HTTP 401/403 (halts the batch, never retried)."""


class LlmRateLimitError(LlmApiError):
    """HTTP 429 after retries exhausted."""


class CancelledError(DocCondenserError):
    """Cooperative cancellation triggered."""


class OutputWriteError(DocCondenserError):
    """Failed to write the summary ``.md`` file."""


class TranscriptFetchError(DocCondenserError):
    """Failed to fetch a YouTube transcript (disabled captions, throttle, …)."""


class WebFetchError(DocCondenserError):
    """Failed to fetch a web page (bad URL, throttle, unsupported content)."""


class HermesRunError(DocCondenserError):
    """Failed to launch or complete a Hermes child session (CLI missing, exit, no report)."""
