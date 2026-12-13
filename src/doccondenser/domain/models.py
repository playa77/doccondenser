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


class LengthKind(StrEnum):
    RATIO = "ratio"
    WORDS = "words"


_ALLOWED_RATIOS = frozenset({5, 10, 20})
_WORDS_MIN = 20
_WORDS_MAX = 10_000


@dataclass(frozen=True)
class LengthTarget:
    """One output length: a compression ratio or an absolute visible-word count.

    Ratios are the classic 5x/10x/20x selectors; word targets summarize to a
    fixed size regardless of source length. The ``tag`` is the filename and
    log suffix (``5x`` / ``300w``).
    """

    kind: LengthKind
    value: int

    @classmethod
    def from_ratio(cls, ratio: int) -> "LengthTarget":
        if ratio not in _ALLOWED_RATIOS:
            raise ValueError(f"ratio must be one of 5, 10, 20 (got {ratio!r}).")
        return cls(LengthKind.RATIO, ratio)

    @classmethod
    def from_words(cls, words: int) -> "LengthTarget":
        if not _WORDS_MIN <= words <= _WORDS_MAX:
            raise ValueError(
                f"word target must be between {_WORDS_MIN} and {_WORDS_MAX} "
                f"(got {words!r})."
            )
        return cls(LengthKind.WORDS, words)

    def target_words(self, source_words: int) -> int:
        """Visible words the summary must aim for, with the 10-word floor."""
        if self.kind is LengthKind.RATIO:
            return max(10, round(source_words / self.value))
        return max(10, self.value)

    @property
    def tag(self) -> str:
        return f"{self.value}x" if self.kind is LengthKind.RATIO else f"{self.value}w"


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
    # v1.2 additive fields: files written before v1.2 load with these defaults.
    last_words_target: int = 0  # 0 = word-target unchecked; else the chosen count
    last_web_url: str = ""
    exa_api_key: str = ""
    hermes_command: str = "hermes"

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
    target: LengthTarget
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


class SourceKind(StrEnum):
    FILE = "file"
    PASTE = "paste"
    URL = "url"
    YOUTUBE = "youtube"


@dataclass(frozen=True)
class SourceMaterial:
    """One source turned into uniform input for every action (design §2.1).

    ``local_path`` is the materialized file on disk — the original document
    for files, a saved ``.txt`` for URL/YouTube, and ``None`` for pasted text
    until an action that needs a file calls the paste adapter's save step.
    """

    kind: SourceKind
    display_name: str
    local_path: Path | None
    plain_text: str
    visible_words: int


@dataclass(frozen=True)
class BatchItemOutcome:
    source_name: str
    target_name: str
    status: BatchItemStatus
    message: str
    actual_visible_words: int | None
    target_visible_words: int | None
    within_tolerance: bool | None
    tag: str | None = None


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
