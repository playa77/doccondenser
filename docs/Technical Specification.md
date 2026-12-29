# DocCondenser — Technical Specification

* **Version:** 1.0.0
* **Date:** 2026-12-01
* **Status:** Draft
* **Design Reference:** DocCondenser System Design Document (Doc 1 v1.1.0)

## Revision History

| Version | Date | Author | Summary of Changes |
| --- | --- | --- | --- |
| 1.0.0 | 2026-12-01 | Principal Systems Architect | Initial technical specification derived from Doc 1 v1.1.0. |
| 1.0.1 | 2026-12-01 | Agent (Hermes) | Provider revision after live verification: per-provider `model_id` (`ProviderConfig.model_id`), corrected OpenCode Go base URL (`https://opencode.ai/inference/go/openai/v1`), required `x-opencode-session` + self-identifying User-Agent for Go, and one bounded retry for reasoning-only (`content: null/""`) 200 responses. |
| 1.0.2 | 2026-12-29 | Agent (Hermes) | Outbound request pins `"reasoning_effort": "low"`. OpenRouter's catalog lists `z-ai/glm-5.3-flash` as mandatory-reasoning with `default_effort: "max"`; left at default, the model spent the entire 131,072-token completion budget on reasoning and returned `content: null` (`finish_reason: "length"`), which surfaced as the empty-content failure. Both gateways accept the OpenAI-style field (verified live); Go already defaulted to low effort. |
| 1.0.3 | 2026-12-29 | Agent (Hermes) | Default `request_timeout_sec` raised from 120 to 300: large summaries on a loaded OpenCode Go gateway took 105–161 s per call (one timed out at 120 s). |

---

## 1. Implementation Scope

This specification defines the complete implementation of **DocCondenser** for Ubuntu Linux (x86_64) as a Python 3.12 + PySide6 desktop application packaged into a single clickable PyInstaller executable (Doc 1 v1.1.0 §§2.1–2.2).

### In Scope

1. Local JSON configuration management (`~/.config/doccondenser/config.json`, `0600` permissions) with OpenRouter and OpenCode Go provider presets and configurable model ID (`z-ai/glm-5.3-flash` default).
2. Top-level directory scanning with strict FR-03 extension whitelist, FR-06 self-exclusion (`*.5x.md`, `*.10x.md`, `*.20x.md`, `YYYY-MM-DD-NNN.md`), and FR-05 filename-existence idempotency.
3. Pure-Python, in-memory text extraction for `.txt`, `.md`, `.rst`, `.html`, `.htm`, `.tex`, `.org`, `.adoc`, `.pdf`, `.docx`, `.odt`, `.rtf`, `.epub`, and `.fb2`.
4. Spec-compliant Markdown-to-visible-word counting (`markdown-it-py` + HTML text extraction).
5. OpenAI-compatible `/chat/completions` HTTP client with TLS enforcement, transient retry (429/5xx), and fail-fast auth error handling (401/403).
6. Summarization engine supporting single-pass and hierarchical map-reduce chunking, plus best-effort strict visible-word ratio enforcement (±15% default, up to 2 corrective retries).
7. Sequential `QThread` background workers for folder batch summarization and paste-to-summarize (`YYYY-MM-DD-NNN.md`) with cooperative cancellation.
8. PySide6 `MainWindow` and `SettingsDialog` UI.
9. PyInstaller `--onefile` Ubuntu x86_64 build pipeline and `.desktop` launcher template.

### Out of Scope

All items listed in Doc 1 v1.1.0 §2.3 (Markdown viewer/editor, cloud sync, multi-user auth, OS keyring, cost caps, recursive scanning, content-hash change detection, paste deduplication, PDF OCR, ebook DRM removal, Windows/macOS).

---

## 2. Project Structure

```text
doccondenser/
├── pyproject.toml
├── pyinstaller/
│   ├── doccondenser.spec
│   └── doccondenser.desktop.template
├── src/
│   └── doccondenser/
│       ├── __init__.py
│       ├── main.py                       # CLI/GUI process entry point
│       ├── app.py                        # Composition root (sole DI wiring)
│       ├── domain/
│       │   ├── __init__.py
│       │   ├── models.py                 # All dataclasses, enums, type aliases
│       │   └── errors.py                 # Typed exception hierarchy
│       ├── config/
│       │   ├── __init__.py
│       │   └── store.py                  # ConfigStore (JSON load/save/chmod)
│       ├── observability/
│       │   ├── __init__.py
│       │   └── logging_setup.py          # Rolling log + API key redaction
│       ├── text/
│       │   ├── __init__.py
│       │   └── word_counter.py           # VisibleWordCounter
│       ├── files/
│       │   ├── __init__.py
│       │   ├── scanner.py                # DirectoryScanner
│       │   ├── extractor.py              # DocumentExtractor (all FR-03 formats)
│       │   └── writer.py                 # OutputWriter (atomic write + daily seq)
│       ├── llm/
│       │   ├── __init__.py
│       │   └── client.py                 # OpenAICompatClient
│       ├── engine/
│       │   ├── __init__.py
│       │   └── summarizer.py             # SummarizationEngine (chunking + ratio)
│       ├── workers/
│       │   ├── __init__.py
│       │   └── runner.py                 # WorkerController, BatchWorker, PasteWorker
│       └── ui/
│           ├── __init__.py
│           ├── main_window.py            # MainWindow
│           └── settings_dialog.py        # SettingsDialog
└── tests/
    ├── conftest.py
    ├── unit/
    │   ├── test_config_store.py
    │   ├── test_word_counter.py
    │   ├── test_scanner.py
    │   ├── test_extractor.py
    │   ├── test_writer.py
    │   ├── test_llm_client.py
    │   └── test_summarizer.py
    └── integration/
        ├── test_batch_pipeline.py
        └── test_paste_pipeline.py

```

---

## 3. Dependencies

Runtime target: **Python 3.12+** on Ubuntu 24.04 / 26.04 LTS x86_64.

### Production Dependencies (`pyproject.toml` `[project.dependencies]`)

| Package | Version Pin | Purpose |
| --- | --- | --- |
| `PySide6` | `>=6.7,<6.9` | Qt 6 desktop GUI framework (Doc 1 v1.1.0 C-02). |
| `httpx` | `>=0.27,<0.29` | Synchronous HTTPS client for `/chat/completions` with timeout and connection control. |
| `markdown-it-py` | `>=3.0,<4.0` | CommonMark-compliant Markdown parser for visible-word counting (Doc 1 v1.1.0 DD-01). |
| `beautifulsoup4` | `>=4.12,<5.0` | HTML/XHTML/XML text extraction for `.html`, `.epub` chapters, `.fb2` bodies, and rendered Markdown HTML. |
| `lxml` | `>=5.2,<6.0` | Fast XML/HTML parser backend for `beautifulsoup4`, `.odt`, and `.fb2`. |
| `pypdf` | `>=5.0,<6.0` | Pure-Python PDF text-layer extraction. |
| `python-docx` | `>=1.1,<2.0` | Pure-Python `.docx` paragraph and table text extraction. |
| `striprtf` | `>=0.0.26,<0.1` | Pure-Python `.rtf` control-word stripping and plain-text extraction. |

*Note: `.odt` (ZIP + `content.xml`), `.epub` (ZIP + `META-INF/container.xml` + OPF spine + XHTML), and `.fb2` (XML) are parsed in-memory using Python stdlib `zipfile` + `lxml`/`beautifulsoup4`, avoiding unmaintained third-party ebook wrappers and preserving Doc 1 v1.1.0 DD-04.*

### Development & Build Dependencies (`[project.optional-dependencies.dev]`)

| Package | Version Pin | Purpose |
| --- | --- | --- |
| `pytest` | `>=8.2,<9.0` | Test runner. |
| `pytest-qt` | `>=4.4,<5.0` | Qt signal/slot and widget testing. |
| `respx` | `>=0.21,<0.23` | Deterministic HTTP mocking for `httpx` in tests. |
| `pyinstaller` | `>=6.10,<7.0` | Single-file Ubuntu ELF executable bundling (Doc 1 v1.1.0 C-03). |
| `ruff` | `>=0.6,<0.9` | Linting and formatting. |
| `mypy` | `>=1.11,<2.0` | Static type checking. |

---

## 4. Configuration

### 4.1 File Location & Permissions

* **Config directory:** `~/.config/doccondenser/` (mode `0700`, created on first run).
* **Config file:** `~/.config/doccondenser/config.json` (mode `0600`, enforced on every write; honors Doc 1 v1.1.0 C-05).
* **Environment override (for testing only):** `DOCCONDENSER_CONFIG_PATH` — if set, `ConfigStore` reads/writes that path instead of `~/.config/doccondenser/config.json`.

### 4.2 Schema & Validation Rules

| Field | Type | Default | Constraints |
| --- | --- | --- | --- |
| `schema_version` | `int` | `1` | Must equal `1`. |
| `active_provider` | `ProviderId` (`"openrouter" | "opencode_go"`) | `"openrouter"` | Must exist as key in `providers`. |
| `model_id` | `str` | active provider's model | Non-empty trimmed string; **mirror** of the active provider's `providers.<pid>.model_id`. |
| `last_folder` | `str` | `""` | Any string; ignored if path no longer exists on startup. |
| `last_ratio` | `int` | `10` | Must be in `{5, 10, 20}`. |
| `ratio_tolerance_pct` | `int` | `15` | Integer in `[5, 50]`. |
| `max_ratio_retries` | `int` | `2` | Integer in `[0, 5]`. |
| `context_window_tokens` | `int` | `32000` | Integer in `[4096, 1000000]`. |
| `request_timeout_sec` | `int` | `300` | Integer in `[10, 600]`. |
| `providers` | `dict[ProviderId, ProviderConfig]` | See Doc 1 v1.1.0 §5.1 | Both `"openrouter"` and `"opencode_go"` must be present. Each `base_url` must start with `https://` (or `http://localhost` / `[http://127.0.0.1](http://127.0.0.1)`). Each `model_id` must be non-empty and fit the provider's namespace: OpenRouter IDs are `vendor/model` slugs; OpenCode Go IDs are bare (no `/`). Legacy single-`model_id` files migrate on load: the top-level value applies to the *active* provider when its namespace fits; the other provider gets its verified default (`z-ai/glm-5.3-flash` / `glm-5.3-flash`). Known-stale `opencode_go` URLs (`https://api.opencode.ai/v1`, `https://opencode.ai/zen/go/v1`) are migrated to the current endpoint on load; custom URLs are preserved. |

If `config.json` is missing on startup, `ConfigStore.load()` writes defaults and returns them. If `config.json` is malformed JSON or fails validation, `ConfigStore.load()` raises `ConfigError` with a clear recovery message.

---

## 5. Data Layer

DocCondenser uses the local/mounted filesystem as its sole document store (no database).

### 5.1 Supported Input Extensions (FR-03)

Case-insensitive suffix set `SUPPORTED_EXTENSIONS`:

* Plain-text / markup: `{".txt", ".md", ".rst", ".html", ".htm", ".tex", ".org", ".adoc"}`
* Office / rich: `{".pdf", ".docx", ".odt", ".rtf"}`
* Ebook (DRM-free): `{".epub", ".fb2"}`

### 5.2 Self-Exclusion & Naming Rules (FR-04, FR-05, FR-06, FR-09)

* **Self-exclusion regexes** (matched against `filename` case-insensitively):
* `SUMMARY_SUFFIX_RE = r"\.(5|10|20)x\.md$"`
* `PASTE_OUTPUT_RE = r"^\d{4}-\d{2}-\d{2}-\d{3,}\.md$"`


* **Folder output path:** `folder / f"{source_path.stem}.{ratio.value}x.md"`
* **Paste output path:** Scan `folder` for existing `YYYY-MM-DD-NNN.md` matching today's local date (`datetime.date.today().isoformat()`); pick `max_seq + 1` (starting at `1`), formatted as `f"{today}-{seq:03d}.md"`.

### 5.3 Atomic File Write Protocol

1. Create temporary file in the **same target directory** (`.doccondenser.<uuid>.tmp`) with UTF-8 encoding and `\n` line endings.
2. Write content, `flush()`, and `os.fsync()`.
3. Atomically replace target via `os.replace(tmp_path, target_path)`.
4. **Network-share fallback:** If `os.replace` raises `OSError` (e.g., `EPERM`/`EXDEV` on restrictive SMB/FUSE mounts), remove the temp file if present and perform a direct UTF-8 write to `target_path`. Any failure raises `OutputWriteError`.

---

## 6. API Specification

### 6.1 Outbound LLM HTTP Contract (Honors Doc 1 v1.1.0 C-04)

* **Method & URL:** `POST {base_url.rstrip('/')}/chat/completions`
* **Headers:**
* `Authorization: Bearer ***
* `Content-Type: application/json`
* `Accept: application/json`
* `User-Agent: doccondenser/1.0`
* `x-opencode-session: ses_<uuid>` — **OpenCode Go only** (required by the gateway; one stable ID per summarization run). OpenRouter requests carry no session header.


* **Request JSON:**

```json
{
  "model": "z-ai/glm-5.3-flash",
  "messages": [
    { "role": "system", "content": "..." },
    { "role": "user", "content": "..." }
  ],
  "temperature": 0.2,
  "reasoning_effort": "low"
}

```

* **Response JSON (Expected):**

```json
{
  "choices": [
    {
      "message": {
        "role": "assistant",
        "content": "# Summary\n..."
      }
    }
  ]
}

```

* **Error Mapping:**
* `401` or `403` → raise `LlmAuthError` (no retry; halts batch).
* `429` or `500..599` → retry up to 3 times with exponential backoff (`1s`, `2s`, `4s`, respecting `cancel_event`); if exhausted, raise `LlmRateLimitError` (for 429) or `LlmApiError` (for 5xx).
* Other `4xx` or malformed JSON / missing `choices[0].message.content` → raise `LlmApiError` immediately.
* `200` with `content` `null`/`""` (reasoning-only response; observed live on OpenRouter's `z-ai/glm-5.3-flash`) → retry **once** (same backoff/cancel handling); if still empty, raise `LlmApiError`.
* Network/timeout (`httpx.TimeoutException`, `httpx.RequestError`) → retry up to 2 times (respecting `cancel_event`), then raise `LlmApiError`.



---

## 7. AuthN/AuthZ

* **Local Desktop App:** Single-user process running under the invoking Ubuntu user's UID/GID. No user login or RBAC (Doc 1 v1.1.0 §2.3).
* **Provider Authentication:** Static Bearer API key read from `AppConfig.providers[active_provider].api_key` and sent exclusively in the `Authorization` header over HTTPS.
* **Secret Protection:**
* `config.json` is `chmod 0600`.
* `logging_setup.py` attaches a `SecretRedactionFilter` to all log handlers that scrubs any string matching `Bearer\s+\S+` or the active/configured API keys before emission.
* `SettingsDialog` masks API key inputs with `QLineEdit.EchoMode.Password` by default.



---

## 8. Module Specifications

Every type named in any signature below is defined in §8.1 (`domain/models.py`) or §8.2 (`domain/errors.py`). Every module and public method has an explicit caller in §15.

### 8.1 `domain/models.py`

```python
class CompressionRatio(IntEnum):
    X5 = 5
    X10 = 10
    X20 = 20

ProviderId = Literal["openrouter", "opencode_go"]

@dataclass(frozen=True)
class ProviderConfig:
    id: ProviderId
    label: str
    base_url: str
    api_key: str
    model_id: str  # per provider; the gateways do not share a namespace

@dataclass(frozen=True)
class AppConfig:
    schema_version: int
    active_provider: ProviderId
    model_id: str
    last_folder: str
    last_ratio: CompressionRatio
    ratio_tolerance_pct: int
    max_ratio_retries: int
    context_window_tokens: int
    request_timeout_sec: int
    providers: dict[ProviderId, ProviderConfig]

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

@dataclass(frozen=True)
class BatchSummary:
    total_found: int
    succeeded: int
    skipped: int
    failed: int
    cancelled: bool

```

### 8.2 `domain/errors.py`

* `DocCondenserError(Exception)` — base error.
* `ConfigError(DocCondenserError)` — invalid/unreadable config.
* `ExtractionError(DocCondenserError)` — corrupt file, DRM-protected ebook, unreadable bytes.
* `EmptyDocumentError(ExtractionError)` — extracted text has 0 visible words (e.g., scanned image-only PDF).
* `UnsupportedFormatError(ExtractionError)` — unsupported extension passed to extractor.
* `LlmApiError(DocCondenserError)` — non-auth HTTP/network/payload failure.
* `LlmAuthError(LlmApiError)` — HTTP 401/403 (triggers batch halt).
* `LlmRateLimitError(LlmApiError)` — HTTP 429 after retries exhausted.
* `CancelledError(DocCondenserError)` — cooperative cancellation triggered.
* `OutputWriteError(DocCondenserError)` — failed to write summary `.md` file.

### 8.3 `config/store.py`

* `class ConfigStore`:
* `__init__(self, config_path: Path | None = None) -> None`
* `load(self) -> AppConfig` — creates default config if missing, validates schema, returns `AppConfig`.
* `save(self, config: AppConfig) -> None` — validates, writes JSON atomically, enforces `0700` dir and `0600` file permissions.
* `default_config(self) -> AppConfig` — returns default `AppConfig`.



### 8.4 `observability/logging_setup.py`

* `class SecretRedactionFilter(logging.Filter)`:
* `__init__(self, secrets: Callable[[], list[str]]) -> None`
* `filter(self, record: logging.LogRecord) -> bool` — replaces any non-empty secret value or `Bearer ...` token in `record.msg` and `record.args` with `[REDACTED]`.


* `configure_logging(secrets_provider: Callable[[], list[str]]) -> logging.Logger` — configures rotating file handler (`~/.local/state/doccondenser/app.log`, 2 MB × 3 backups) + stderr handler with `SecretRedactionFilter`.

### 8.5 `text/word_counter.py`

* `class VisibleWordCounter`:
* `__init__(self) -> None` — initializes `MarkdownIt("commonmark").enable("table")`.
* `count_markdown_words(self, markdown_text: str) -> int` — renders Markdown to HTML via `markdown-it-py`, extracts visible text via `BeautifulSoup(html, "lxml").get_text(separator=" ")`, and counts tokens matching `\b\w+(?:['’-]\w+)*\b` (Unicode-aware).
* `count_plain_words(self, plain_text: str) -> int` — applies the same Unicode word tokenizer directly to plain text.
* `count_html_words(self, html_text: str) -> int` — strips `<script>`/`<style>` tags, extracts visible text via `BeautifulSoup`, and counts words.



### 8.6 `files/scanner.py`

* `class DirectoryScanner`:
* `scan(self, folder: Path, ratio: CompressionRatio) -> ScanResult`
* Behavior: iterates `folder.iterdir()` (non-recursive, sorted case-insensitively by filename), ignores directories/symlinks-to-dirs, ignores extensions not in `SUPPORTED_EXTENSIONS`, ignores self-excluded filenames (`SUMMARY_SUFFIX_RE`, `PASTE_OUTPUT_RE`), computes `target_path = folder / f"{p.stem}.{ratio.value}x.md"`, partitions into `skipped_existing` (if `target_path.exists()`) and `pending`.



### 8.7 `files/extractor.py`

* `class DocumentExtractor`:
* `__init__(self, word_counter: VisibleWordCounter) -> None`
* `extract(self, path: Path) -> ExtractionResult`
* Dispatch by `path.suffix.lower()`:
* `.txt`, `.rst`, `.tex`, `.org`, `.adoc`: read UTF-8 with `latin-1` fallback; `source_visible_words = word_counter.count_plain_words(text)`.
* `.md`: read UTF-8 with `latin-1` fallback; `source_visible_words = word_counter.count_markdown_words(text)`.
* `.html`, `.htm`: strip `<script>`/`<style>`, extract visible text via `BeautifulSoup`; `source_visible_words = word_counter.count_plain_words(text)`.
* `.pdf`: extract text per page via `pypdf.PdfReader`; if encrypted and cannot decrypt with empty password, raise `ExtractionError("Password-protected PDF")`.
* `.docx`: extract paragraphs and table cell text via `python-docx`.
* `.odt`: open as `zipfile.ZipFile` in memory, parse `content.xml` with `lxml`, extract text from `<text:p>` and `<text:h>` elements.
* `.rtf`: read bytes, decode, strip RTF via `striprtf.rtf_to_text`.
* `.epub`: open as `zipfile.ZipFile` in memory; if `META-INF/encryption.xml` indicates DRM, raise `ExtractionError("DRM-protected EPUB")`; parse `META-INF/container.xml` → OPF `<spine>` order → extract visible text from each XHTML item via `BeautifulSoup`.
* `.fb2`: parse XML via `lxml`/`BeautifulSoup`, extract text from `<body>` elements.


* If `source_visible_words == 0`, raise `EmptyDocumentError`.



### 8.8 `files/writer.py`

* `class OutputWriter`:
* `write_markdown(self, target_path: Path, content: str) -> Path` — writes UTF-8 Markdown using §5.3 atomic protocol.
* `next_paste_path(self, folder: Path, today: date | None = None) -> Path` — computes next unused `YYYY-MM-DD-NNN.md` in `folder`.



### 8.9 `llm/client.py`

* `class OpenAICompatClient`:
* `chat_completion(self, provider: ProviderConfig, model_id: str, system_prompt: str, user_prompt: str, timeout_sec: int, cancel_event: threading.Event) -> str`
* Enforces HTTPS (unless `localhost`/`127.0.0.1`), executes `POST /chat/completions` via `httpx.Client`, applies retry/backoff rules (§6.1), checks `cancel_event.is_set()` before and between retries, returns stripped `choices[0].message.content`.



### 8.10 `engine/summarizer.py`

* `class SummarizationEngine`:
* `__init__(self, llm_client: OpenAICompatClient, word_counter: VisibleWordCounter) -> None`
* `summarize(self, text: str, source_visible_words: int, ratio: CompressionRatio, config: AppConfig, cancel_event: threading.Event) -> SummaryResult`
* **Token budget:** `safe_input_tokens = int(config.context_window_tokens * 0.60)`, estimated at `len(text) / 3.5`.
* **Target words:** `target_words = max(10, round(source_visible_words / ratio.value))`.
* **Single-pass vs. Map-Reduce:**
* If `estimate_tokens(text) <= safe_input_tokens`: single LLM call requesting Markdown output of `~target_words` visible words.
* Else: split text on paragraph boundaries (falling back to sentence boundaries) into chunks ≤ `safe_input_tokens * 0.85`; summarize each chunk proportionally (`max(40, round(chunk_words / max(2, ratio / 2)))`); concatenate partials; if combined partials still exceed `safe_input_tokens`, recursively reduce; finally run a synthesis call targeting `target_words`.


* **Best-effort strict ratio loop:**
* Count `actual = word_counter.count_markdown_words(best_md)`.
* Tolerance check: `abs(actual - target_words) / target_words * 100 <= config.ratio_tolerance_pct`.
* If outside tolerance, run up to `config.max_ratio_retries` adjustment calls instructing the model to expand or condense `best_md` from `actual` to `target_words` visible words. Always retain the candidate with the smallest `abs(actual - target_words)`.





### 8.11 `workers/runner.py`

* `class BatchWorker(QThread)`:
* Signals: `progress(int, int)`, `item_logged(BatchItemOutcome)`, `finished_batch(BatchSummary)`, `fatal_error(str)`.
* `__init__(self, folder: Path, ratio: CompressionRatio, config: AppConfig, scanner: DirectoryScanner, extractor: DocumentExtractor, summarizer: SummarizationEngine, writer: OutputWriter) -> None`
* `request_cancel() -> None` — sets internal `threading.Event`.
* `run() -> None` — scans folder, emits skipped items, iterates `pending` sequentially (1 at a time), extracts → summarizes → writes → emits `item_logged`. On `LlmAuthError`, emits `fatal_error` and stops batch. On per-file `DocCondenserError`, emits `FAILED` outcome and continues. On `CancelledError`, stops cleanly and emits `finished_batch(cancelled=True)`.


* `class PasteWorker(QThread)`:
* Signals: `succeeded(Path, SummaryResult)`, `failed(str)`, `cancelled()`.
* `__init__(self, folder: Path, pasted_text: str, ratio: CompressionRatio, config: AppConfig, word_counter: VisibleWordCounter, summarizer: SummarizationEngine, writer: OutputWriter) -> None`
* `request_cancel() -> None`
* `run() -> None` — counts visible words of pasted text, summarizes via `SummarizationEngine`, allocates `next_paste_path(folder)`, writes Markdown, emits `succeeded`.


* `class WorkerController(QObject)`:
* Holds references to injected services (`scanner`, `extractor`, `word_counter`, `summarizer`, `writer`) and manages at most one active worker (`BatchWorker` or `PasteWorker`) at a time, enforcing C-06.
* Methods: `start_batch(folder, ratio, config) -> BatchWorker`, `start_paste(folder, text, ratio, config) -> PasteWorker`, `cancel_active() -> None`, `is_running() -> bool`.



### 8.12 `ui/main_window.py` & `ui/settings_dialog.py`

* `class MainWindow(QMainWindow)`:
* `__init__(self, config_store: ConfigStore, controller: WorkerController, initial_config: AppConfig) -> None`
* Controls: Folder path display + **Browse...** (`QFileDialog.getExistingDirectory`), Ratio radio group (`5x`, `10x`, `20x`), **Summarize Folder** button, **Cancel** button, **Settings** button, `QPlainTextEdit` paste area + **Summarize Paste** button, `QProgressBar`, read-only scrollable log `QPlainTextEdit`, and missing-API-key warning banner.
* Persists `last_folder` and `last_ratio` via `ConfigStore.save()` when changed.


* `class SettingsDialog(QDialog)`:
* `__init__(self, config: AppConfig, parent: QWidget | None = None) -> None`
* `get_updated_config() -> AppConfig`
* Edits active provider (`OpenRouter` / `OpenCode Go`), per-provider `base_url` and masked `api_key` (with Show/Hide checkbox), the active provider's `model_id` (the field repopulates from the selected provider's own ID on provider switch), `context_window_tokens`, `ratio_tolerance_pct`, `max_ratio_retries`, and `request_timeout_sec`.



### 8.13 `app.py` (Composition Root) & `main.py`

* `app.py`: `run_application(argv: list[str]) -> int` — constructs `QApplication`, `ConfigStore`, loads `AppConfig`, calls `configure_logging`, constructs `VisibleWordCounter`, `DocumentExtractor`, `DirectoryScanner`, `OutputWriter`, `OpenAICompatClient`, `SummarizationEngine`, `WorkerController`, and `MainWindow`, shows `MainWindow`, and returns `qapp.exec()`.
* `main.py`: `main() -> None` — invokes `sys.exit(run_application(sys.argv))`.

---

## 9. Background Jobs

DocCondenser has no cron jobs, queues, or external background daemons. All asynchronous work executes in-process via `WorkerController` spawning a single `QThread` (`BatchWorker` or `PasteWorker`) on demand. Only one worker may be active at any time (honoring Doc 1 v1.1.0 C-06).

---

## 10. Observability

* **UI Activity Log:** Real-time per-file status lines in `MainWindow` showing timestamp, filename, status (`SKIPPED`, `OK`, `WARN`, `ERROR`, `CANCELLED`), visible word counts (`actual / target`), and concise error reason.
* **Rolling File Log:** `~/.local/state/doccondenser/app.log` (INFO level default, DEBUG via `DOCCONDENSER_DEBUG=1`), rotated at 2 MB with 3 backups, filtered by `SecretRedactionFilter`.
* **No Telemetry:** Zero outbound network calls other than the user's configured LLM endpoint.

---

## 11. Error Handling

| Failure Class | Raised Exception | Handling Behavior |
| --- | --- | --- |
| Corrupt/DRM/empty file | `ExtractionError` / `EmptyDocumentError` | Log error in UI + file log, mark item `FAILED`, continue sequential batch. |
| Unsupported extension | `UnsupportedFormatError` | Prevented by `DirectoryScanner`; if encountered, mark `FAILED` and continue. |
| Invalid API key (401/403) | `LlmAuthError` | Log clear auth failure, halt remaining batch immediately, re-enable UI controls. |
| Rate limit / 5xx / timeout | `LlmRateLimitError` / `LlmApiError` | Retry per §6.1; if exhausted, mark item `FAILED` and continue batch. |
| Disk full / mount write error | `OutputWriteError` | Log I/O error, mark item `FAILED`, continue batch. |
| User clicks Cancel | `CancelledError` | Stop cleanly after aborting/finishing current step; preserve all already-written `.md` files. |
| Corrupt `config.json` | `ConfigError` | Show modal `QMessageBox.critical` on startup with file path and option to reset to defaults. |

---

## 12. Testing Strategy

### Test-Construction Rule (Mandatory)

> **A test may not hand-build the state the code under test is supposed to produce. Pre-existing state is established by calling the production path, never by direct fixture writes.** For example, tests verifying idempotency ("skip already-summarized file") must first run the production summarization/write pipeline to produce `<stem>.<ratio>x.md`, then invoke the batch pipeline a second time to assert skipping—never pre-create dummy `.10x.md` files by hand to test batch idempotency.

### Test Layers

1. **Unit Tests (`tests/unit/`):**
* `test_config_store.py`: Default creation, round-trip save/load, `0600` permission verification, invalid URL rejection.
* `test_word_counter.py`: Markdown headings, bold/italic, links (URL excluded, link text counted), fenced code blocks, tables, Unicode words.
* `test_scanner.py`: Top-level only (ignores subdirs), FR-03 whitelist (accepts `.pdf`, `.docx`, `.odt`, `.rtf`, `.epub`, `.fb2`, `.txt`, `.md`; ignores `.csv`, `.json`, `.yaml`, `.ini`), FR-06 self-exclusion.
* `test_extractor.py`: Real minimal valid fixtures generated programmatically (`.txt`, `.md`, `.html`, `.pdf`, `.docx`, `.odt`, `.rtf`, `.epub`, `.fb2`) plus empty/corrupt/DRM error cases.
* `test_writer.py`: Atomic write, fallback write on simulated `OSError`, `YYYY-MM-DD-001.md` → `002.md` sequential allocation.
* `test_llm_client.py`: `respx` mocks for 200 OK, 401 fail-fast, 429/500 backoff retries, HTTPS enforcement, cancel event abort.
* `test_summarizer.py`: Single-pass, ratio retry loop keeping closest candidate, map-reduce chunking when exceeding `context_window_tokens`.


2. **Integration Tests (`tests/integration/`):**
* `test_batch_pipeline.py`: End-to-end `BatchWorker` against a temp directory with real `.txt`, `.docx`, `.odt`, `.epub`, and `.csv` (ignored) files + `respx` LLM mock; verifies outputs, then re-runs `BatchWorker` on the same folder to verify idempotent skipping, then tests mid-batch cancellation.
* `test_paste_pipeline.py`: End-to-end `PasteWorker` producing `YYYY-MM-DD-001.md` and `YYYY-MM-DD-002.md` on consecutive runs.



---

## 13. Build / Run / Deploy

### Local Development

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest
python -m doccondenser.main

```

### Self-Contained Ubuntu Executable Build (Honors Doc 1 v1.1.0 C-01, C-03)

```bash
pyinstaller pyinstaller/doccondenser.spec --clean --noconfirm
# Output: dist/DocCondenser (single clickable x86_64 ELF binary)
chmod +x dist/DocCondenser

```

* `doccondenser.spec` bundles `PySide6` Qt6 `platforms` (`libqxcb.so`, `libqwayland-generic.so`), `lxml`, `markdown_it`, `pypdf`, `docx`, `striprtf`, and `httpx` CA bundle (`certifi`).
* `doccondenser.desktop.template` provides a standard FreeDesktop `.desktop` entry pointing `Exec=` to the binary path.

---

## 14. Acceptance Criteria

1. **AC-01 (Executable):** `dist/DocCondenser` launches on Ubuntu x86_64 by double-clicking or direct invocation with no activated virtualenv or system Python packages.
2. **AC-02 (Format Coverage):** Given a folder containing `.txt`, `.md`, `.html`, `.pdf`, `.docx`, `.odt`, `.rtf`, `.epub`, `.fb2`, plus `.csv` and `.json`, the app summarizes all 9 supported document formats and ignores `.csv` and `.json` as well as subdirectories.
3. **AC-03 (Idempotency & Self-Exclusion):** Running `10x` a second time on the same folder skips all previously generated `<stem>.10x.md` files and never attempts to summarize `*.10x.md` or `YYYY-MM-DD-NNN.md`.
4. **AC-04 (Visible-Word Ratio):** Output Markdown visible-word counts are measured after stripping Markdown syntax; out-of-tolerance drafts trigger up to `max_ratio_retries` corrective LLM calls, retaining the closest result.
5. **AC-05 (Chunking):** A document exceeding `context_window_tokens` is automatically chunked and reduced in stages without raising a context-length failure.
6. **AC-06 (Paste Flow):** Pasting text and clicking **Summarize Paste** writes `YYYY-MM-DD-001.md` (then `002.md` on a second paste) in the selected folder with no duplicate check.
7. **AC-07 (Provider Switching & Secrets):** Switching between OpenRouter and OpenCode Go and changing `model_id` persists to `~/.config/doccondenser/config.json` with `0600` permissions; API keys never appear in `app.log` or the UI log.
8. **AC-08 (Sequential & Cancel):** Files process strictly one at a time; per-file errors skip and continue; clicking **Cancel** halts cleanly while preserving completed summaries.

---

## 15. Seam Register & Call Traces

### 15.1 Composition Root

* **Module:** `src/doccondenser/app.py` (`run_application`)
* **Rule:** `app.py` is the **only** module that instantiates infrastructure (`ConfigStore`, `VisibleWordCounter`, `DocumentExtractor`, `DirectoryScanner`, `OutputWriter`, `OpenAICompatClient`, `SummarizationEngine`, `WorkerController`, `MainWindow`). No other module constructs these dependencies.

### 15.2 Seam Register

Every cross-module handoff derived from the call traces below:

| Seam ID | Caller Module / Method | Callee Module / Method | Data / Contract |
| --- | --- | --- | --- |
| **S-01** | `main.py::main` | `app.py::run_application` | `argv: list[str] -> int` |
| **S-02** | `app.py::run_application` | `config/store.py::ConfigStore.load` | `() -> AppConfig` |
| **S-03** | `app.py::run_application` | `observability/logging_setup.py::configure_logging` | `secrets_provider -> Logger` |
| **S-04** | `app.py::run_application` | `ui/main_window.py::MainWindow.__init__` | `(ConfigStore, WorkerController, AppConfig)` |
| **S-05** | `ui/main_window.py::MainWindow._on_open_settings` | `ui/settings_dialog.py::SettingsDialog` | `(AppConfig) -> AppConfig` |
| **S-06** | `ui/main_window.py::MainWindow._save_config` | `config/store.py::ConfigStore.save` | `(AppConfig) -> None` |
| **S-07** | `ui/main_window.py::MainWindow._on_start_folder` | `workers/runner.py::WorkerController.start_batch` | `(Path, CompressionRatio, AppConfig) -> BatchWorker` |
| **S-08** | `workers/runner.py::BatchWorker.run` | `files/scanner.py::DirectoryScanner.scan` | `(Path, CompressionRatio) -> ScanResult` |
| **S-09** | `workers/runner.py::BatchWorker.run` | `files/extractor.py::DocumentExtractor.extract` | `(Path) -> ExtractionResult` |
| **S-10** | `files/extractor.py::DocumentExtractor.extract` | `text/word_counter.py::VisibleWordCounter.count_*` | `(str) -> int` |
| **S-11** | `workers/runner.py::BatchWorker.run` | `engine/summarizer.py::SummarizationEngine.summarize` | `(str, int, CompressionRatio, AppConfig, Event) -> SummaryResult` |
| **S-12** | `engine/summarizer.py::SummarizationEngine.summarize` | `llm/client.py::OpenAICompatClient.chat_completion` | `(ProviderConfig, str, str, str, int, Event) -> str` |
| **S-13** | `engine/summarizer.py::SummarizationEngine.summarize` | `text/word_counter.py::VisibleWordCounter.count_markdown_words` | `(str) -> int` |
| **S-14** | `workers/runner.py::BatchWorker.run` | `files/writer.py::OutputWriter.write_markdown` | `(Path, str) -> Path` |
| **S-15** | `ui/main_window.py::MainWindow._on_start_paste` | `workers/runner.py::WorkerController.start_paste` | `(Path, str, CompressionRatio, AppConfig) -> PasteWorker` |
| **S-16** | `workers/runner.py::PasteWorker.run` | `text/word_counter.py::VisibleWordCounter.count_plain_words` | `(str) -> int` |
| **S-17** | `workers/runner.py::PasteWorker.run` | `engine/summarizer.py::SummarizationEngine.summarize` | `(str, int, CompressionRatio, AppConfig, Event) -> SummaryResult` |
| **S-18** | `workers/runner.py::PasteWorker.run` | `files/writer.py::OutputWriter.next_paste_path` | `(Path) -> Path` |
| **S-19** | `workers/runner.py::PasteWorker.run` | `files/writer.py::OutputWriter.write_markdown` | `(Path, str) -> Path` |
| **S-20** | `ui/main_window.py::MainWindow._on_cancel` | `workers/runner.py::WorkerController.cancel_active` | `() -> None` |

### 15.3 Primary Runtime Call Traces

#### Trace 1: Startup & Settings Update

1. **Entry:** OS launches `DocCondenser` → `main.py::main()` → `app.py::run_application()` (S-01).
2. `ConfigStore.load()` reads `~/.config/doccondenser/config.json` (or writes defaults with `0600`) → returns `AppConfig` (S-02). **[State residence: disk `~/.config/doccondenser/config.json` → process memory]**
3. `configure_logging()` attaches `SecretRedactionFilter` and rolling file handler at `~/.local/state/doccondenser/app.log` (S-03).
4. `app.py` instantiates services and `MainWindow` (S-04), shows window.
5. User clicks **Settings** → `MainWindow` opens `SettingsDialog(config)` (S-05) → user saves → `MainWindow` calls `ConfigStore.save(updated_config)` (S-06). **[Committed state: `~/.config/doccondenser/config.json` on disk, `chmod 0600`]**

#### Trace 2: Sequential Folder Summarization

1. **Entry:** User clicks **Summarize Folder** → `MainWindow._on_start_folder()` validates folder + API key, calls `WorkerController.start_batch(folder, ratio, config)` (S-07), connects Qt signals, starts `BatchWorker(QThread)`. **[Boundary: Main UI thread → Worker thread; immutable `AppConfig` snapshot passed by value]**
2. `BatchWorker.run()` calls `DirectoryScanner.scan(folder, ratio)` (S-08) → returns `ScanResult(pending, skipped_existing)`.
3. For each doc in `skipped_existing`, `BatchWorker` emits `item_logged(SKIPPED)`.
4. For each doc in `pending` (sequentially):
* `DocumentExtractor.extract(doc.source_path)` (S-09) → calls `VisibleWordCounter` (S-10) → returns `ExtractionResult`.
* `SummarizationEngine.summarize(...)` (S-11) → calls `OpenAICompatClient.chat_completion(...)` (S-12) over HTTPS to OpenRouter/OpenCode Go → counts visible words via `VisibleWordCounter.count_markdown_words()` (S-13) → runs bounded ratio retries if needed → returns `SummaryResult`.
* `OutputWriter.write_markdown(doc.target_path, result.markdown_content)` (S-14). **[Committed state: `<folder>/<stem>.<ratio>x.md` persisted on local/mounted filesystem]**
* `BatchWorker` emits `item_logged(SUCCEEDED)` and `progress(i, total)` → queued Qt signal updates `MainWindow` on main thread.


5. Loop completes → `BatchWorker` emits `finished_batch(BatchSummary)` → `MainWindow` re-enables controls.

#### Trace 3: Paste-to-Summarize

1. **Entry:** User pastes text and clicks **Summarize Paste** → `MainWindow._on_start_paste()` calls `WorkerController.start_paste(folder, text, ratio, config)` (S-15). **[Boundary: Main UI thread → Worker thread]**
2. `PasteWorker.run()` calls `VisibleWordCounter.count_plain_words(text)` (S-16).
3. `PasteWorker.run()` calls `SummarizationEngine.summarize(...)` (S-17 → S-12, S-13) → returns `SummaryResult`.
4. `PasteWorker.run()` calls `OutputWriter.next_paste_path(folder)` (S-18) → returns `<folder>/YYYY-MM-DD-NNN.md`.
5. `PasteWorker.run()` calls `OutputWriter.write_markdown(target_path, result.markdown_content)` (S-19). **[Committed state: `<folder>/YYYY-MM-DD-NNN.md` persisted on filesystem]**
6. `PasteWorker` emits `succeeded(target_path, result)` → `MainWindow` logs filename and visible-word stats.

#### Trace 4: Cooperative Cancellation

1. **Entry:** User clicks **Cancel** → `MainWindow._on_cancel()` calls `WorkerController.cancel_active()` (S-20) → sets `threading.Event` on active worker.
2. Active worker checks `cancel_event.is_set()` before/after chunking, HTTP retries, and ratio retries → raises `CancelledError` → exits cleanly without deleting already-written `.md` files.

---

## 16. Final Consistency Checklist

* [x] **Constraint C-01 (Ubuntu only):** Honored in §§3, 4, 13 (Ubuntu x86_64, POSIX `0600`, XDG paths).
* [x] **Constraint C-02 (Python + PySide6):** Honored in §§2, 3, 8.11–8.13.
* [x] **Constraint C-03 (Self-contained clickable executable):** Honored in §§3, 13 (PyInstaller `--onefile`, pure-Python extractors, no external binaries).
* [x] **Constraint C-04 (OpenAI-compatible `/chat/completions`):** Honored in §§6.1, 8.9.
* [x] **Constraint C-05 (Local config file for secrets):** Honored in §§4, 7, 8.3 (no OS keyring).
* [x] **Constraint C-06 (Sequential folder processing):** Honored in §§8.11, 9 (single active `QThread`, 1 file at a time).
* [x] **FR-03 Formats:** All 14 prose/office/ebook formats specified in §§5.1, 8.7; structured data/config formats excluded.
* [x] **Type Closure:** Every type in §§8.3–8.13 is defined in §§8.1–8.2 or Python stdlib/PySide6.
* [x] **Caller Existence:** Every module in §2 appears in §15.2 Seam Register and §15.3 Call Traces.
* [x] **Test-Construction Rule:** Explicitly mandated in §12.
