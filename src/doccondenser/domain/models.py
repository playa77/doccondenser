"""Core domain entities (tech spec §8.1)."""

from dataclasses import dataclass
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Literal

ProviderId = Literal["openrouter", "opencode_go"]


class CompressionRatio(IntEnum):
    X5 = 5
    X10 = 10
    X20 = 20


@dataclass(frozen=True)
class ProviderConfig:
    id: ProviderId
    label: str
    base_url: str
    api_key: str
    # Model IDs are per-provider: gateways do not share a namespace
    # (OpenRouter: "vendor/model"; OpenCode Go: bare IDs).
    model_id: str = ""


@dataclass(frozen=True)
class AppConfig:
    schema_version: int
    active_provider: ProviderId
    model_id: str
    last_folder: str
    last_ratios: list[int]  # selected ratios across restarts (subset of 5/10/20)
    ratio_tolerance_pct: int
    max_ratio_retries: int
    context_window_tokens: int
    request_timeout_sec: int
    providers: dict[ProviderId, ProviderConfig]
    # Persisted across restarts (v2 persistence): the last YouTube URL used
    # by the transcript source mode. Additive field; older files load with "".
    last_youtube_url: str = ""

    def active_provider_config(self) -> ProviderConfig:
        return self.providers[self.active_provider]


@dataclass(frozen=True)
class SourceDocument:
    source_path: Path
    stem: str
    extension: str
    target_path: Path


@dataclass(frozen=True)
class ScanResult:
    folder: Path
    ratio: CompressionRatio
    pending: list[SourceDocument]
    skipped_existing: list[SourceDocument]


@dataclass(frozen=True)
class ExtractionResult:
    plain_text: str
    source_visible_words: int


@dataclass(frozen=True)
class SummaryResult:
    markdown_content: str
    source_visible_words: int
    target_visible_words: int
    actual_visible_words: int
    attempts_used: int
    within_tolerance: bool
    chunks_used: int


class BatchItemStatus(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    SKIPPED = "SKIPPED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True)
class BatchItemOutcome:
    source_name: str
    target_name: str
    status: BatchItemStatus
    message: str
    actual_visible_words: int | None
    target_visible_words: int | None
    within_tolerance: bool | None
    ratio: int | None = None


@dataclass(frozen=True)
class BatchSummary:
    total_found: int
    succeeded: int
    skipped: int
    failed: int
    cancelled: bool


_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


def is_local_http(url: str) -> bool:
    """True for plain-http URLs that target this machine (HTTPS exempt)."""
    if not url.lower().startswith("http://"):
        return False
    host = url[7:].split("/", 1)[0].rsplit("@", 1)[-1].split(":", 1)[0].lower()
    return host in _LOCAL_HOSTS
