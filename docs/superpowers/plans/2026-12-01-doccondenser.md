# DocCondenser Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build DocCondenser — a single-user Ubuntu PySide6 desktop app that batch-condenses documents (14 formats) and pasted text into visible-word-ratio-enforced Markdown summaries via an OpenAI-compatible LLM API, packaged as a self-contained PyInstaller executable.

**Architecture:** Single-process layered desktop app. Qt UI on the main thread; strict sequential pipeline (scan → extract → summarize → write) on one `QThread` worker. Pure-Python in-memory extraction (no external binaries), `markdown-it-py` + BeautifulSoup visible-word counting, httpx-based OpenAI-compatible client, map-reduce chunking for oversized inputs. Composition root in `app.py` (only module allowed to construct infrastructure).

**Tech Stack:** Python 3.12, PySide6 (>=6.7,<6.9), httpx, markdown-it-py, beautifulsoup4+lxml, pypdf, python-docx, striprtf, PyInstaller. Tests: pytest, pytest-qt, respx.

**Spec:** `docs/Design Document.md` (v1.1.0) + `docs/Technical Specification.md` (v1.0.0). The tech spec §8 pins every signature; §15 pins every seam. This plan argues from both; executors read all three.

## Global Constraints

- Platform: Ubuntu Linux x86_64 only (C-01). Python 3.12 + PySide6 (C-02).
- Sequential folder processing, concurrency = 1 (C-06): one `QThread`, one active worker, files one at a time.
- Config: `~/.config/doccondenser/config.json`, dir `0700`, file `0600` enforced on every write (C-05). Env override `DOCCONDENSER_CONFIG_PATH` (testing only).
- Providers: OpenRouter (`https://openrouter.ai/api/v1`) and OpenCode Go (`https://api.opencode.ai/v1`), OpenAI-compatible `POST /chat/completions` only (C-04). Default model `z-ai/glm-5.3-flash`, temperature 0.2.
- HTTPS enforced on base URLs unless host is `localhost`/`127.0.0.1`.
- Supported extensions (FR-03): `.txt .md .rst .html .htm .tex .org .adoc .pdf .docx .odt .rtf .epub .fb2`. Structured data/config formats ignored.
- Output naming: `<stem>.<ratio>x.md` (FR-04); paste output `YYYY-MM-DD-NNN.md`, `NNN = max_existing_seq + 1`, min 1, `{:03d}` (tech spec §5.2 — max+1 chosen over design-doc "lowest missing", both satisfy the stated integration tests).
- Self-exclusion (FR-06), case-insensitive: `\.(5|10|20)x\.md$` and `^\d{4}-\d{2}-\d{2}-\d{3,}\.md$`.
- Idempotency (FR-05): filename-existence only; no hashing.
- Ratio enforcement: visible words of rendered Markdown; target `max(10, round(source_words / ratio))`; tolerance ±15% (`ratio_tolerance_pct`); up to `max_ratio_retries`=2 corrective retries; keep candidate closest to target (DD-02).
- Token budget: `safe_input_tokens = int(context_window_tokens * 0.60)`; estimate `len(text) / 3.5`; chunk ≤ `safe_input_tokens * 0.85`; chunk partial target `max(40, round(chunk_words / max(2, ratio / 2)))`; recurse on oversized combined partials; final synthesis call targets `target_words`.
- LLM retry policy: 401/403 → `LlmAuthError` immediately (halts batch); 429/5xx → 3 retries, backoff 1s/2s/4s (cancel-aware), then `LlmRateLimitError`/`LlmApiError`; other 4xx/malformed → `LlmApiError` immediately; network/timeout → 2 retries then `LlmApiError`.
- Atomic write (§5.3): temp file `.doccondenser.<uuid>.tmp` in target dir → fsync → `os.replace` → on `OSError` fallback to direct write; failures raise `OutputWriteError`.
- Security: API keys never logged (`SecretRedactionFilter` scrubs `Bearer\s+\S+` + configured keys), password-masked QLineEdit, no subprocess, no path traversal, in-memory ZIP reads.
- Tests run with `QT_QPA_PLATFORM=offscreen`. Test-construction rule (spec §12): pre-existing state is created via the production path, never hand-built fixtures (applies to idempotency tests).

## Review Focus

Failure modes the spec implies but unit tests could miss — each pinned by a named test:

1. **Visible-word fidelity of rendered Markdown** — link URLs must not count, link text must; code-fence/table text must. Pinned by `test_word_counter.py::test_markdown_links_and_code` (Task 4).
2. **Stem collision across formats** — `book.pdf` + `book.epub` in one folder: first processed wins, second must be skipped, batch continues. Pinned by `test_batch_pipeline.py::test_stem_collision_skips_second_format` (Task 12).
3. **API key leakage** — key set via config must never appear in log records. Pinned by `test_logging_setup.py::test_api_key_redacted` (Task 2).
4. **Atomic-write fallback on hostile mounts** — `os.replace` raising `OSError` must fall back to direct write, same content. Pinned by `test_writer.py::test_fallback_write_on_replace_failure` (Task 6).
5. **Mid-batch cancel preserves completed summaries** — cancel between files: already-written `.md` stay, remaining pending never start. Pinned by `test_batch_pipeline.py::test_cancel_preserves_written_summaries` (Task 12).
6. **DRM-protected EPUB rejected, batch continues** — `encryption.xml` with real payload encryption → `ExtractionError`. Pinned by `test_extractor.py::test_epub_drm_raises` (Task 5).

---

### Task 1: Project scaffold & tooling

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `src/doccondenser/__init__.py`, `src/doccondenser/domain/__init__.py`, `src/doccondenser/config/__init__.py`, `src/doccondenser/observability/__init__.py`, `src/doccondenser/text/__init__.py`, `src/doccondenser/files/__init__.py`, `src/doccondenser/llm/__init__.py`, `src/doccondenser/engine/__init__.py`, `src/doccondenser/workers/__init__.py`, `src/doccondenser/ui/__init__.py`, `tests/conftest.py`
- Create: `.venv` via uv (Python 3.12.14, local uv-managed interpreter)

**Interfaces:**
- Produces: importable package `doccondenser`, pytest configured with `qt_api=pyside6` and `QT_QPA_PLATFORM=offscreen` (in `pyproject.toml` `[tool.pytest.ini_options]` env or conftest).

- [ ] **Step 1:** Write `pyproject.toml` per spec §2–3: `[project]` name `doccondenser`, `requires-python = ">=3.12,<3.14"`, dependencies exactly as spec §3 table (PySide6 `>=6.7,<6.9`, httpx `>=0.27,<0.29`, markdown-it-py `>=3.0,<4.0`, beautifulsoup4 `>=4.12,<5.0`, lxml `>=5.2,<6.0`, pypdf `>=5.0,<6.0`, python-docx `>=1.1,<2.0`, striprtf `>=0.0.26,<0.1`); `[project.optional-dependencies.dev]` = pytest, pytest-qt, respx `>=0.21,<0.23`, pyinstaller `>=6.10,<7.0`, ruff, mypy. `[build-system]` setuptools, `package-dir`/`packages` for `src/` layout. `[tool.pytest.ini_options]` with `testpaths=["tests"]` and env `QT_QPA_PLATFORM=offscreen`.
- [ ] **Step 2:** `git init`, commit docs + scaffold. Create venv: `uv venv --python 3.12 .venv && uv pip install -e ".[dev]"` (in project dir, using the uv interpreter cache). Verify: `uv run pytest --collect-only` exits 0 (no tests yet) and `uv run python -c "import PySide6, httpx, markdown_it, bs4, pypdf, docx, striprtf"` exits 0.

### Task 2: Domain models, errors, config store, logging

**Files:**
- Create: `src/doccondenser/domain/models.py` (spec §8.1 — all dataclasses/enums verbatim), `src/doccondenser/domain/errors.py` (spec §8.2), `src/doccondenser/config/store.py` (spec §8.3), `src/doccondenser/observability/logging_setup.py` (spec §8.4)
- Test: `tests/unit/test_config_store.py`, `tests/unit/test_logging_setup.py`

**Interfaces:**
- Produces: `CompressionRatio`, `ProviderId`, `ProviderConfig`, `AppConfig`, `SourceDocument`, `ScanResult`, `ExtractionResult`, `SummaryResult`, `BatchItemStatus`, `BatchItemOutcome`, `BatchSummary` (fields exactly per spec §8.1); error hierarchy per §8.2; `ConfigStore(config_path: Path | None).load() -> AppConfig`, `.save(config: AppConfig) -> None`, `.default_config() -> AppConfig`; `configure_logging(secrets_provider: Callable[[], list[str]]) -> logging.Logger`, `SecretRedactionFilter(secrets: Callable[[], list[str]])`.

- [ ] **Step 1 (RED):** Write `tests/unit/test_config_store.py`: default creation writes file with `0600` perms in dir `0700` (use `DOCCONDENSER_CONFIG_PATH`-free `ConfigStore(tmp_path/"config.json")`); missing file → `load()` returns defaults and writes file; round-trip save/load preserves all fields incl. `last_ratio=CompressionRatio.X10`; malformed JSON → `ConfigError`; `active_provider` not in providers → `ConfigError`; `last_ratio=7` → `ConfigError`; `base_url` not https and not localhost → `ConfigError`; unknown `schema_version` → `ConfigError`. Run `uv run pytest tests/unit/test_config_store.py` → FAIL (module missing).
- [ ] **Step 2 (RED):** Write `tests/unit/test_logging_setup.py`: a record containing `Bearer sk-secret123` and the configured key renders `[REDACTED]` in a handler-captured string; clean records pass through. Run → FAIL.
- [ ] **Step 3 (GREEN):** Implement `domain/errors.py`, `domain/models.py`, `config/store.py` (validation table per spec §4.2), `observability/logging_setup.py` (RotatingFileHandler 2MB×3 at `~/.local/state/doccondenser/app.log`, path overridable via env `DOCCONDENSER_LOG_PATH` for tests — my call, keeps tests hermetic). Run both test files → PASS.
- [ ] **Step 4:** `uv run pytest` (whole suite) → PASS. Commit: `feat: domain models, config store, secret-redacting logging`.

### Task 3: Visible-word counter

**Files:**
- Create: `src/doccondenser/text/word_counter.py`
- Test: `tests/unit/test_word_counter.py`

**Interfaces:**
- Consumes: nothing (leaf).
- Produces: `VisibleWordCounter()` with `count_markdown_words(markdown_text: str) -> int`, `count_plain_words(plain_text: str) -> int`, `count_html_words(html_text: str) -> int`. Tokenizer: `\b\w+(?:['’-]\w+)*\b`, Unicode-aware.

- [ ] **Step 1 (RED):** `tests/unit/test_word_counter.py`: headings/bold/italic don't add phantom words (`# Hi **world**` → 2); `[link](https://example.com)` → 1 (URL excluded, text counted); fenced code block words count (rendered text is visible); table cell text counts; `café naïve` Unicode → 2; hyphenated `state-of-the-art` → 1; `count_plain_words("Hello, world!")` → 2; `count_html_words` skips `<script>`/`<style>` content. Run → FAIL.
- [ ] **Step 2 (GREEN):** Implement per spec §8.5: `MarkdownIt("commonmark").enable("table")` → `render` → `BeautifulSoup(html, "lxml").get_text(separator=" ")` → regex findall → len. Run → PASS. Commit: `feat: visible-word counter (markdown-it + bs4)`.

### Task 4: Directory scanner

**Files:**
- Create: `src/doccondenser/files/scanner.py`
- Test: `tests/unit/test_scanner.py`

**Interfaces:**
- Consumes: `CompressionRatio`, `SourceDocument`, `ScanResult` (Task 2).
- Produces: `DirectoryScanner().scan(folder: Path, ratio: CompressionRatio) -> ScanResult` — non-recursive, sorted case-insensitively by filename, skips dirs/dir-symlinks, FR-03 whitelist, FR-06 self-exclusion, partitions `pending` vs `skipped_existing` by `target_path.exists()`.

- [ ] **Step 1 (RED):** `tests/unit/test_scanner.py`: top-level only (nested `.txt` ignored, subdir ignored); accepts all 14 whitelisted extensions; ignores `.csv`, `.json`, `.yaml`, `.ini`, `.log`; `book.10x.md` + `Book.5x.md` + `2026-12-01-001.md` excluded (case-insensitive suffix match); `target_path` = `folder / f"{stem}.{ratio}x.md"`; existing target → `skipped_existing`, else `pending`; uppercase `.PDF` accepted; sort order case-insensitive. Run → FAIL.
- [ ] **Step 2 (GREEN):** Implement per spec §8.6. Run → PASS. Commit: `feat: top-level directory scanner with FR-05/FR-06 rules`.

### Task 5: Document extractor (all 14 formats)

**Files:**
- Create: `src/doccondenser/files/extractor.py`
- Test: `tests/unit/test_extractor.py`

**Interfaces:**
- Consumes: `VisibleWordCounter` (Task 3), `ExtractionResult`, errors (Task 2).
- Produces: `DocumentExtractor(word_counter: VisibleWordCounter).extract(path: Path) -> ExtractionResult` per spec §8.7 dispatch.

- [ ] **Step 1 (RED):** `tests/unit/test_extractor.py` with programmatically generated fixtures (a `fixtures.py` helper module under `tests/` builds each format in tmp_path): `.txt`/`.rst`/`.tex`/`.org`/`.adoc` plain read (utf-8 + latin-1 fallback bytes test); `.md` counts visible words not syntax; `.html` drops `<script>`; `.pdf` (pypdf blank-page writer with embedded font metrics via `reportlab`-free approach — use pypdf `PdfWriter` + drawn text is not possible without reportlab, so build a minimal PDF by hand-written PDF bytes containing a `Tj` text operator); `.docx` (python-docx `add_paragraph` + table); `.odt` (hand-built zip with `content.xml` containing `<text:h>`/`<text:p>`); `.rtf` (raw rtf string); `.epub` (hand-built zip: container.xml → OPF spine → 2 XHTML chapters, words summed in spine order); `.fb2` (body XML). Error cases: encrypted PDF → `ExtractionError`; DRM epub (`encryption.xml` with AES payload) → `ExtractionError`; 0-word PDF → `EmptyDocumentError`; `.xlsx` → `UnsupportedFormatError`; missing file → `ExtractionError` (or OSError wrapped). Run → FAIL.
- [ ] **Step 2 (GREEN):** Implement per spec §8.7 + §5.1. EPUB DRM check: parse `META-INF/encryption.xml`; `EncryptedData` whose `EncryptionMethod/@Algorithm` is NOT the IDPF font-obfuscation URI (`http://www.idpf.org/2008/embedding`) ⇒ DRM. Run → PASS. Commit: `feat: pure-python in-memory extractor for all FR-03 formats`.

### Task 6: Output writer

**Files:**
- Create: `src/doccondenser/files/writer.py`
- Test: `tests/unit/test_writer.py`

**Interfaces:**
- Consumes: errors (Task 2).
- Produces: `OutputWriter().write_markdown(target_path: Path, content: str) -> Path` (atomic protocol §5.3); `OutputWriter().next_paste_path(folder: Path, today: date | None = None) -> Path`.

- [ ] **Step 1 (RED):** `tests/unit/test_writer.py`: write creates UTF-8 file with `\n` endings, content intact; no temp files left behind; `os.replace` monkeypatched to raise `OSError` → fallback direct write still yields correct content; total write failure (dir removed/readonly) → `OutputWriteError`; `next_paste_path` on empty folder → `...-001.md`; after creating `...-001.md` via `write_markdown` (production path) → `...-002.md`; existing `-005.md` (created via production write) → `-006.md`; `today` injectable for determinism. Run → FAIL.
- [ ] **Step 2 (GREEN):** Implement per spec §8.8 + §5.3. Run → PASS. Commit: `feat: atomic markdown writer + sequential paste naming`.

### Task 7: LLM client

**Files:**
- Create: `src/doccondenser/llm/client.py`
- Test: `tests/unit/test_llm_client.py`

**Interfaces:**
- Consumes: `ProviderConfig`, errors (Task 2).
- Produces: `OpenAICompatClient().chat_completion(provider: ProviderConfig, model_id: str, system_prompt: str, user_prompt: str, timeout_sec: int, cancel_event: threading.Event) -> str` per spec §8.9 + §6.1.

- [ ] **Step 1 (RED):** `tests/unit/test_llm_client.py` (respx): 200 OK returns stripped `choices[0].message.content`; request body/headers correct (Bearer key, model, temperature 0.2, URL `{base}/chat/completions`); 401 → `LlmAuthError` after exactly 1 attempt; 429 ×4 → `LlmRateLimitError` after 4 attempts; 429 then 200 → success (1 retry, backoff monkeypatched to 0); 500 ×4 → `LlmApiError`; 400 → `LlmApiError` immediately; malformed JSON / missing choices → `LlmApiError`; `httpx.ConnectError` ×3 → `LlmApiError` after 3 attempts; `http://localhost:1234/v1` allowed, `http://evil.example.com` rejected before any request; pre-set `cancel_event` → `CancelledError` with 0 requests; cancel during backoff sleep aborts (event set inside respx handler). Run → FAIL.
- [ ] **Step 2 (GREEN):** Implement per spec §8.9. Backoff via `cancel_event.wait(seconds)` so cancel interrupts sleeps. Run → PASS. Commit: `feat: OpenAI-compatible client with tiered retry + TLS enforcement`.

### Task 8: Summarization engine

**Files:**
- Create: `src/doccondenser/engine/summarizer.py`
- Test: `tests/unit/test_summarizer.py`

**Interfaces:**
- Consumes: `OpenAICompatClient` (Task 7, use a fake/stub class here), `VisibleWordCounter` (Task 3), models/config (Task 2).
- Produces: `SummarizationEngine(llm_client, word_counter).summarize(text: str, source_visible_words: int, ratio: CompressionRatio, config: AppConfig, cancel_event: threading.Event) -> SummaryResult` per spec §8.10 + design §6.2.

- [ ] **Step 1 (RED):** `tests/unit/test_summarizer.py` with a scripted FakeLLM (queues canned markdown responses, records calls): single-pass in-tolerance → 1 LLM call, `within_tolerance=True`, `chunks_used=1`; out-of-tolerance then corrective call lands in tolerance → `attempts_used=2`; corrective calls drift → engine keeps candidate closest to target; `max_ratio_retries` exhausted still out of tolerance → returns best candidate, `within_tolerance=False`; tiny doc (30 words @20x) → target floored to 10; oversized doc (`context_window_tokens` tiny in config so estimate exceeds 60% budget) → chunked: N chunk calls with proportional targets + final synthesis, `chunks_used>1`; combined partials still over budget → recursive reduce happens (fake asserts nested chunk calls); empty text → `EmptyDocumentError`; `cancel_event` set mid-chunks → `CancelledError`. Run → FAIL.
- [ ] **Step 2 (GREEN):** Implement per spec §8.10: `_condense(text, target, ratio, config, cancel, depth)` with paragraph-split chunking (fallback sentence), partial target `max(40, round(chunk_words / max(2, ratio/2)))`, recursion depth cap 5; ratio loop keeps closest candidate. Run → PASS. Commit: `feat: summarization engine (single-pass, map-reduce, ratio loop)`.

### Task 9: Workers (BatchWorker, PasteWorker, WorkerController)

**Files:**
- Create: `src/doccondenser/workers/runner.py`
- Test: `tests/unit/test_runner.py`

**Interfaces:**
- Consumes: scanner/extractor/writer/engine (Tasks 4–8), models (Task 2).
- Produces (spec §8.11): `BatchWorker(QThread)` with signals `progress(int,int)`, `item_logged(BatchItemOutcome)`, `finished_batch(BatchSummary)`, `fatal_error(str)`, `__init__(folder, ratio, config, scanner, extractor, summarizer, writer)`, `request_cancel()`; `PasteWorker(QThread)` with `succeeded(Path,SummaryResult)`, `failed(str)`, `cancelled()`, `__init__(folder, pasted_text, ratio, config, word_counter, summarizer, writer)`, `request_cancel()`; `WorkerController(QObject)` with `start_batch(folder, ratio, config) -> BatchWorker`, `start_paste(folder, text, ratio, config) -> PasteWorker`, `cancel_active()`, `is_running() -> bool`, plus re-broadcast signals matching active worker.

- [ ] **Step 1 (RED):** `tests/unit/test_runner.py` (pytest-qt, offscreen; fakes for scanner/extractor/summarizer/writer as plain classes — QThread.run executed synchronously via `worker.run()` call, no `.start()`): happy batch emits progress + SUCCEEDED per file + finished_batch(succeeded=N); extractor raising `ExtractionError` → FAILED outcome, batch continues; summarizer raising `LlmAuthError` → `fatal_error` emitted, no further files; `request_cancel()` before loop → no files processed, `finished_batch(cancelled=True)`; engine raising `CancelledError` mid-batch → stop cleanly, written files intact; PasteWorker success → `succeeded(path, result)` with `next_paste_path` filename; PasteWorker LLM failure → `failed(str)`; WorkerController enforces single active worker (`is_running()` transitions, `start_batch` while running returns the same active batch worker or raises — my call: raise `RuntimeError` documented in docstring). Run → FAIL.
- [ ] **Step 2 (GREEN):** Implement per spec §8.11. Run → PASS. Commit: `feat: sequential QThread workers with cooperative cancel`.

### Task 10: UI (MainWindow + SettingsDialog) and composition root

**Files:**
- Create: `src/doccondenser/ui/main_window.py`, `src/doccondenser/ui/settings_dialog.py`, `src/doccondenser/app.py`, `src/doccondenser/main.py`
- Test: `tests/unit/test_ui.py`

**Interfaces:**
- Consumes: everything above (seams S-01..S-20).
- Produces: `run_application(argv: list[str]) -> int` (app.py, sole composition root); `main()` entry (`python -m doccondenser.main`); `MainWindow(config_store, controller, initial_config)`; `SettingsDialog(config, parent=None).get_updated_config() -> AppConfig`.

- [ ] **Step 1 (RED):** `tests/unit/test_ui.py` (pytest-qt, offscreen, `DOCCONDENSER_CONFIG_PATH` to tmp config): MainWindow widgets exist (folder display, Browse, 3 ratio radios defaulting to persisted `last_ratio`, Summarize Folder, Cancel disabled while idle, Settings, paste area, progress bar, read-only log, API-key banner visible iff active provider key empty); selecting folder + clicking Summarize Folder with fake controller starts batch with selected ratio and disables run controls; `finished_batch` re-enables controls; worker `item_logged` lines land in log with status word; changing ratio persists `last_ratio` via store; SettingsDialog round-trips provider switch (`opencode_go`), masked api_key echo mode, edited `model_id`, and `get_updated_config()` reflects changes + validation rejected values keep dialog open (my call: non-modal validation on accept — invalid input blocks accept with warning label). `run_application` smoke test is covered by build-time launch check (Task 13) since QApplication singleton complicates repeated tests. Run → FAIL.
- [ ] **Step 2 (GREEN):** Implement per spec §8.12–8.13 + design §9 (startup banner, ConfigError → QMessageBox.critical with reset option — implement reset-to-defaults on a dedicated button). Run → PASS. Commit: `feat: PySide6 UI + composition root`.

### Task 11: Integration tests (batch + paste pipelines)

**Files:**
- Test: `tests/integration/test_batch_pipeline.py`, `tests/integration/test_paste_pipeline.py`

**Interfaces:**
- Consumes: real scanner/extractor/word_counter/writer/engine + FakeLLM (no network), real BatchWorker/PasteWorker with signals, `respx` only at the httpx boundary where the real client is used.

- [ ] **Step 1 (RED):** `test_batch_pipeline.py`: temp folder with programmatically built `.txt`, `.docx`, `.odt`, `.epub`, `.pdf` + `.csv` + `.json` + a nested `.txt` + real `OpenAICompatClient` behind `respx` mock; run batch to completion (qtbot until `finished_batch`); assert all supported files have `<stem>.10x.md` outputs with visible words within tolerance of fake targets, `.csv`/`.json`/nested untouched; **re-run batch → everything SKIPPED (production-path idempotency per spec §12 rule)**; stem-collision test: add `book.epub` when `book.pdf` already summarized → epub skipped; cancel test: fake engine blocks on an event, cancel mid-batch → `finished_batch(cancelled=True)`, completed outputs intact, remaining pending untouched. `test_paste_pipeline.py`: two consecutive pastes → `YYYY-MM-DD-001.md`, `-002.md` with correct content. Run → FAIL.
- [ ] **Step 2 (GREEN):** Fix whatever the integration level exposes (worker signal wiring, scan ordering, extractor glue). Run → PASS. Commit: `test: end-to-end batch + paste pipelines`.

### Task 12: Quality gates

- [ ] **Step 1:** `uv run ruff check src tests` and `uv run mypy src` — fix new issues (config: `mypy` lenient for PySide6 untyped stubs via `ignore_missing_imports`; no `check_untyped_defs` beyond default). Full `uv run pytest` → PASS, output pristine.
- [ ] **Step 2:** Commit: `chore: lint + type gates`.

### Task 13: PyInstaller build & launch verification

**Files:**
- Create: `pyinstaller/doccondenser.spec`, `pyinstaller/doccondenser.desktop.template`

**Interfaces:**
- Produces: `dist/DocCondenser` single ELF binary; `.desktop` template with `Exec=` placeholder path.

- [ ] **Step 1:** Write spec file per design §8/spec §13: `onefile`, console=False, name `DocCondenser`, hiddenimports for `striprtf`, `docx`, `pypdf`, `markdown_it`, include `certifi` CA bundle data, PySide6 Qt plugins auto-collected.
- [ ] **Step 2:** `uv run pyinstaller pyinstaller/doccondenser.spec --clean --noconfirm`. Verify: `file dist/DocCondenser` → ELF x86-64; `QT_QPA_PLATFORM=offscreen ./dist/DocCondenser` launches (run with a 5s timeout guard and confirm the process starts the Qt event loop without import errors — check stderr for tracebacks, then kill). Also run `python -m doccondenser.main` offscreen as a second launch check.
- [ ] **Step 3:** Commit: `build: pyinstaller onefile bundle + desktop template`.

### Task 14: Acceptance sweep & docs

- [ ] **Step 1:** Verify each AC-01..AC-08 that is verifiable headlessly; record results in `docs/superpowers/plans/2026-12-01-acceptance-checklist.md` (AC-01 double-click GUI behavior noted as verified via offscreen launch; full desktop double-click left to Dan).
- [ ] **Step 2:** Final commit; report to Dan with binary path, test count, and any deviations from spec.


---

## Addendum — v2 revision (2026-12-01, post-review, per Dan's rejection)

1. **Multi-select ratios (was Task 10's radio group):** `5x`/`10x`/`20x` are
   now checkboxes; `Summarize Folder` requires ≥1 checked and runs the
   sequential pipeline once per selected ratio in order (scan → skip
   existing per FR-05 → extract → summarize → write per ratio). Progress
   spans the combined pending count; `BatchSummary` aggregates all ratios.
   `BatchItemOutcome` gained `ratio: int | None`.
2. **Paste flow with multiple ratios:** one `YYYY-MM-DD-NNN.md` file per
   selected ratio (filenames carry no ratio, so the daily counter sequences
   the per-ratio files); a failed ratio logs and continues.
3. **Persistence across restarts:** config schema v2 — `last_ratio:int` →
   `last_ratios:list[int]`; v1 configs migrate on read and upgrade to v2 on
   the next save (Dan's existing config survives). Source folder was already
   persisted; ratio checkboxes, folder display, provider settings and API
   keys all restore on startup. Pinned by
   `test_folder_and_ratios_restored_after_restart`.
