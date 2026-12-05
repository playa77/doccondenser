# YouTube Transcript Source Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (native, chosen per Dan's standing rule: autonomous inline execution, delegation scaled to complexity) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a third source mode to DocCondenser — paste a YouTube URL into a new GUI element, the app fetches the transcript with yttget.py's logic and etiquette, and summarizes it at every selected ratio like any other source.

**Architecture:** New `src/doccondenser/youtube/` package (`fetcher.py` pure fetch/caption logic ported from yttget.py; `worker.py` a `YouTubeWorker` QThread) wired through `WorkerController` into `MainWindow` exactly like `PasteWorker`. Transcript lands as `<title>.txt` in the chosen folder; summaries land as `<title>.<ratio>x.md` beside it.

**Tech Stack:** Python 3.12, PySide6, `youtube-transcript-api>=1.2,<2` (1.2.4 in the CLI venv), `requests` (transitive), pytest/pytest-qt, ruff, mypy, PyInstaller.

**Spec:** `docs/superpowers/specs/2026-12-05-youtube-transcript-source-design.md`

## Global Constraints

- Python `>=3.12,<3.14`; do not relax pyproject pins.
- Politeness constants ported verbatim from yttget.py: `MIN_GAP_SECONDS=2.0`, `TITLE_GAP_SECONDS=1.0`, `RETRY_WAITS=(10, 30)`, `PARAGRAPH_WORDS=100`, `PARAGRAPH_SLACK=40`, `TITLE_MAX=64`, Chrome `USER_AGENT` string identical to yttget.py.
- Shared politeness stamp `$XDG_CACHE_HOME/yttget/last-request` (default `~/.cache/yttget/last-request`) — same file the CLI uses.
- Bounded backoff only (max 3 attempts); never a retry loop; never concurrent fetches (WorkerController single-worker rule C-06 already enforces).
- Cancel honored in all sleeps (≤0.25s slices → `CancelledError`) and between stages.
- Config schema stays v2; `last_youtube_url` additive, default `""`.
- `.venv` bring-up: `uv venv --python 3.12 .venv && .venv/bin/pip install -e ".[dev]"` (system python is 3.14, outside the pin).
- Gates per task: `.venv/bin/pytest`, then repo-wide `.venv/bin/ruff check src tests` and `.venv/bin/mypy src` before the final commit.

## Review Focus

1. **Throttle storm** — if YouTube bot-checks (IpBlocked/RequestBlocked), the app must stop after 3 attempts with a wait message, not loop. Pinned by `test_backoff_bounded_three_attempts` (Task 2).
2. **Cancel mid-wait** — cancel during the 2s politeness gap or a 30s backoff must exit within ≤0.25s and emit cancelled, not block the UI flow. Pinned by `test_cancel_during_backoff_wait` (Task 2) and `test_worker_cancel_during_fetch` (Task 3).
3. **Same-title collision** — reuse of an existing `<title>.txt` could pick up a different video's transcript; acceptable per spec, but the log line must say "reusing existing transcript" so the user can delete the file to force a re-fetch. Pinned by `test_worker_reuses_existing_transcript` (Task 3).
4. **oEmbed failure** — title lookup returning "" must not crash: stem falls back to the video id and the flow still fetches. Pinned by `test_title_failure_falls_back_to_video_id` (Task 3).
5. **Legacy config files** — configs written before this feature must load unchanged. Pinned by `test_load_ignores_missing_last_youtube_url` (Task 1).

---

### Task 1: Domain error + config persistence

**Files:**
- Modify: `src/doccondenser/domain/errors.py` (append)
- Modify: `src/doccondenser/domain/models.py` (AppConfig tail)
- Modify: `src/doccondenser/config/store.py` (`default_config`, `_to_json`, `_parse`)
- Test: `tests/unit/test_config_store.py`

**Interfaces:**
- Produces: `TranscriptFetchError(DocCondenserError)` in `domain/errors.py`; `AppConfig.last_youtube_url: str` (default `""`); `ConfigStore` persists/loads it as optional key `"last_youtube_url"`.

- [ ] **Step 1: Write failing tests** in `tests/unit/test_config_store.py`:
  - `test_load_ignores_missing_last_youtube_url`: write a v2 JSON dict *without* `last_youtube_url` (copy an existing round-trip fixture's shape), `store.load()` succeeds and `config.last_youtube_url == ""`.
  - `test_roundtrip_persists_last_youtube_url`: save a config with `last_youtube_url="https://youtu.be/dQw4w9WgXcQ"` via `dataclasses.replace`, reload, assert equality of the field.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/unit/test_config_store.py -q` → the two new tests FAIL.
- [ ] **Step 3: Implement**: append `TranscriptFetchError(DocCondenserError)` ("Failed to fetch a YouTube transcript."); add `last_youtube_url: str = ""` as the last field of `AppConfig`; in `store.py` `default_config()` sets `last_youtube_url=""`, `_to_json` writes `"last_youtube_url": config.last_youtube_url`, `_parse` reads `last_youtube_url = raw.get("last_youtube_url", "")` and validates `isinstance(..., str)`.
- [ ] **Step 4: Run** `.venv/bin/pytest tests/unit/test_config_store.py -q` → PASS; then `.venv/bin/pytest -q` (whole suite, `make_config`'s `replace` pattern must be unaffected).
- [ ] **Step 5: Commit** `git add -A && git commit -m "feat: TranscriptFetchError + last_youtube_url config field"`

### Task 2: `youtube/fetcher.py` — port of yttget.py logic

**Files:**
- Create: `src/doccondenser/youtube/__init__.py` (empty)
- Create: `src/doccondenser/youtube/fetcher.py`
- Test: `tests/unit/test_youtube_fetcher.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) TranscriptResult: video_id: str, title: str, text: str, language_code: str, generated: bool, reused: bool = False`
  - `video_id_from(value: str) -> str` — raises `TranscriptFetchError` on no match (accepts raw 11-char id, `watch?v=`, `youtu.be/<id>`, `/shorts|embed|live|v|e/<id>`).
  - `filename_for(title: str, video_id: str) -> str`
  - `fetch_transcript(url_or_id: str, *, language: str = "en", cancel_event: threading.Event | None = None, folder: Path | None = None, on_throttle: Callable[[float, int, int], None] | None = None) -> TranscriptResult`
  - Raises `TranscriptFetchError` (friendly hint + `[ExcName: first-line]` tail, yttget's hints dict) and `CancelledError`.
  - Module constants mirror yttget.py exactly (`USER_AGENT`, gaps, `RETRY_WAITS`, `PARAGRAPH_WORDS`, `PARAGRAPH_SLACK`, `TITLE_MAX`).

Implementation notes (not determined by tests, pinned here):
- `polite_pause()` ported verbatim from yttget.py:117-130 (shared stamp, `XDG_CACHE_HOME` honored).
- `http_session()` ported from yttget.py:102-114 (`requests.Session`, browser-like headers).
- Caption fetch ported from yttget.py:152-166: lazy `from youtube_transcript_api import YouTubeTranscriptApi`; `api.fetch(video_id, languages=[language])`; on `NoTranscriptFound` → `api.list()`, prefer non-generated track, else first.
- `join_captions` + `snippet_words` ported verbatim from yttget.py:169-212 (drop identical consecutive auto-caption lines, cut rolling tail/head overlap ≤20 words, paragraph at ≥100 words on sentence end or ≥140 hard).
- Flow differs from yttget per spec: `polite_pause()` → `video_id_from` → oEmbed `fetch_title` (yttget.py:67-80, unchanged) → if `folder` given and `folder/<stem>.txt` exists → return `TranscriptResult(..., text=<file content>, reused=True)`; else cancellable sleep `TITLE_GAP_SECONDS` → `fetch_with_backoff` (yttget.py:133-149, `time.sleep` → `_cancellable_sleep`, retries call `on_throttle(wait, attempt, attempts)`).
- `_cancellable_sleep(seconds, cancel_event)`: plain sleep when event is None; otherwise ≤0.25s slices raising `CancelledError`.
- All sleeps go through `_cancellable_sleep`; `polite_pause`'s gap too.

- [ ] **Step 1: Write failing tests** `tests/unit/test_youtube_fetcher.py` (monkeypatch, no network, real filesystem for stamp in tmp):
  - `test_video_id_from_variants`: `dQw4w9WgXcQ`, `https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=1s`, `https://youtu.be/dQw4w9WgXcQ`, `https://www.youtube.com/shorts/dQw4w9WgXcQ`, `youtube.com/embed/dQw4w9WgXcQ` → all `"dQw4w9WgXcQ"`; `"not a url"` → raises `TranscriptFetchError`.
  - `test_filename_for_sanitizes`: `filename_for('My: Video/Title?"*', "abc123XYZ_-")` → `"My Video Title"` (64-cap, collapse spaces); empty title → video id.
  - `test_join_captions_generated_dedupes`: fake segments (objects with `.text`) where auto-captions repeat and roll over → repeated line dropped, overlap cut, paragraph breaks at the pinned word counts.
  - `test_join_captions_manual_intact`: manual track passes lines through without dedupe.
  - `test_backoff_bounded_three_attempts`: fake `YouTubeTranscriptApi.fetch` raises `RequestBlocked` always, `on_throttle` records (wait, attempt, attempts) pairs == [(10,1,3), (30,2,3)], then raises `TranscriptFetchError` mentioning "bot-check"; `time.sleep` monkeypatched to no-op, `polite_pause` stamp in `tmp_path`.
  - `test_cancel_during_backoff_wait`: same but `cancel_event` pre-set → `CancelledError` raised (no `TranscriptFetchError`).
  - `test_fetch_success_returns_result`: fake fetch returns two segments; oEmbed `urllib.request.urlopen` patched to return `{"title": "Test Video"}`; folder empty → result has `title=="Test Video"`, `text` joined, `reused is False`, and exactly the caption request + title request were counted (order: title first).
  - `test_reuses_existing_transcript_txt`: folder already contains `Test Video.txt` (written by the test) → no caption fetch call count increase, `reused is True`, `text` equals file content.
  - `test_polite_pause_writes_stamp`: stamp file exists under `tmp_path` XDG_CACHE_HOME after a call.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/unit/test_youtube_fetcher.py -q` → FAIL (module missing).
- [ ] **Step 3: Implement** `fetcher.py` per the notes above.
- [ ] **Step 4: Run** `.venv/bin/pytest tests/unit/test_youtube_fetcher.py -q` → PASS.
- [ ] **Step 5: Commit** `git commit -m "feat: youtube fetcher — yttget logic ported (polite, bounded backoff, reuse)"`

### Task 3: `youtube/worker.py` + controller integration

**Files:**
- Create: `src/doccondenser/youtube/worker.py`
- Modify: `src/doccondenser/workers/runner.py` (WorkerController only)
- Test: `tests/unit/test_youtube_worker.py`

**Interfaces:**
- Consumes: Task 2 `fetch_transcript`/`TranscriptResult`/`filename_for`; Task 1 `TranscriptFetchError`; existing `VisibleWordCounter`, summarizer protocol `summarize(text, source_words, ratio, config, cancel_event) -> SummaryResult`, `OutputWriter.write_markdown`.
- Produces:
  - `class YouTubeWorker(QThread)` — `__init__(self, folder: Path, url: str, ratios: list[CompressionRatio], config: AppConfig, word_counter: VisibleWordCounter, summarizer, writer: OutputWriter, fetcher: Callable[..., TranscriptResult] = fetch_transcript)`; signals `stage(str)`, `transcript_saved(str)`, `succeeded(str, SummaryResult)`, `failed(str)`, `cancelled()`; `request_cancel()`.
  - `WorkerController.__init__` gains keyword `youtube_fetcher: Callable[..., TranscriptResult] | None = None` (None → real `fetch_transcript`); new methods `start_youtube(folder, url, ratios, config) -> YouTubeWorker` (folder amended per ledger ruling — the worker writes into the chosen folder); `is_running()` and `cancel_active()` include `YouTubeWorker`; re-broadcast signals `youtube_stage`, `youtube_transcript_saved`, `youtube_succeeded`, `youtube_failed`, `youtube_cancelled`.
  - Run sequence: `stage("Fetching transcript for <url>…")` → fetch (cancel → `cancelled()`, return; `TranscriptFetchError`/other → `failed(msg)`, return; empty text → `failed("transcript came back empty")`, return) → `stem = filename_for(title, video_id)` → if not `reused`: write `folder/<stem>.txt`, `transcript_saved(path)`, `stage("<stem>.txt saved (N words, <lang>/<auto|manual>)")`; else `stage("Reusing existing transcript <stem>.txt")` → `source_words = word_counter.count_plain_words(text)` → per ratio: cancel check → `stage("Summarizing at <n>x…")` → summarize → write `folder/<stem>.<n>x.md` → `succeeded(str(target), result)`; per-ratio `DocCondenserError` → `failed(msg)` and continue (paste semantics); top-level unexpected exception → `failed("unexpected error: …")`.
- [ ] **Step 1: Write failing tests** `tests/unit/test_youtube_worker.py` (reuse `FakeSummarizer`, `FakeWriter` from `tests/unit/test_runner.py`; fake fetcher returns `TranscriptResult` or raises; `qtbot`/qapp-free — QThread started synchronously via `worker.run()` like `test_runner.py` does):
  - `test_worker_happy_path_two_ratios`: fake fetcher returns text; two ratios → two `succeeded` emissions, `.txt` + two `.md` written, `transcript_saved` once, stage lines mention "Summarizing at 5x".
  - `test_worker_reuses_existing_transcript`: `reused=True` → no `.txt` write, stage line contains "Reusing existing transcript".
  - `test_fetch_error_emits_failed_and_no_files`: fetcher raises `TranscriptFetchError("no caption track available")` → exactly one `failed`, zero writes.
  - `test_title_failure_falls_back_to_video_id`: `TranscriptResult(title="", ...)` → files named `<video_id>.txt` / `<video_id>.5x.md`.
  - `test_worker_cancel_during_fetch`: fetcher raises `CancelledError` → `cancelled()` emitted, zero writes.
  - `test_per_ratio_failure_keeps_going`: summarizer raises for 5x only → one `failed` + one `succeeded`.
  - `test_controller_start_youtube_and_signals`: controller with fake fetcher starts worker, signals re-broadcast with `youtube_` names, `is_running()` False after finish.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/unit/test_youtube_worker.py -q` → FAIL.
- [ ] **Step 3: Implement** `worker.py` + controller additions.
- [ ] **Step 4: Run** `.venv/bin/pytest tests/unit/test_youtube_worker.py tests/unit/test_runner.py -q` → PASS (runner regression too).
- [ ] **Step 5: Commit** `git commit -m "feat: YouTubeWorker + controller youtube_* signals"`

### Task 4: GUI wiring + app composition

**Files:**
- Modify: `src/doccondenser/ui/main_window.py`
- Modify: `src/doccondenser/app.py` (pass `youtube_fetcher` explicitly)
- Test: `tests/unit/test_ui.py`

**Interfaces:**
- Consumes: Task 3 controller API.
- Produces: MainWindow group "Summarize a YouTube video" with `QLineEdit` objectName `youtube_url` (placeholder `"https://youtube.com/watch?v=… or youtu.be/…"`), `QPushButton` objectName `btn_youtube` labeled "Fetch & Summarize"; `_set_running(False/True)` disables both; controller signals → log lines (`stage` → plain line, `transcript_saved` → "<name>: transcript saved", `succeeded` → paste-style "OK — Nw / target Nw", `failed` → "ERROR — …", `cancelled` → "CANCELLED — YouTube fetch aborted"); `_on_start_youtube` validates: URL parses (`fetcher.video_id_from` → else log `ERROR — could not find a video id in: <url>`), API key present, ≥1 ratio; on start saves `last_youtube_url`; URL field restored from `config.last_youtube_url` at init; `editingFinished` persists it.
- [ ] **Step 1: Write failing tests** in `tests/unit/test_ui.py`:
  - extend `test_required_widgets_exist` list with `"youtube_url"`, `"btn_youtube"`.
  - `test_youtube_button_disabled_while_running`: reuse the existing running-state pattern used for `btn_paste`.
  - `test_youtube_invalid_url_logs_error`: empty key config, type garbage URL, click → log contains "could not find a video id".
  - `test_youtube_start_persists_url_and_calls_controller`: window with keyed config + controller fake (`make_controller`'s controller monkeypatched `start_youtube` to record) → click with valid URL → recorded call `(folder, url, ratios, config)` and config JSON contains the URL.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/unit/test_ui.py -q` → FAIL.
- [ ] **Step 3: Implement** main_window + app.py changes (app.py passes `youtube_fetcher=fetch_transcript`).
- [ ] **Step 4: Run** `.venv/bin/pytest -q` → PASS (whole suite).
- [ ] **Step 5: Commit** `git commit -m "feat: YouTube URL source mode in MainWindow"`

### Task 5: Dependency, packaging, README, full gates, live verification

**Files:**
- Modify: `pyproject.toml` (deps: `"youtube-transcript-api>=1.2,<2"`; dev: `"types-requests>=2.32,<3"`)
- Modify: `pyinstaller/doccondenser.spec` (hiddenimports += `collect_submodules("youtube_transcript_api")`)
- Modify: `README.md` (Features: YouTube mode; Source layout: `youtube/`)

- [ ] **Step 1**: apply the three edits; `.venv/bin/pip install -e ".[dev]"` picks up the new deps.
- [ ] **Step 2**: `.venv/bin/pytest -q` → PASS; `.venv/bin/ruff check src tests` → clean; `.venv/bin/mypy src` → clean (add targeted `# type: ignore[import-untyped]` only if yttapi/requests stubs prove absent, and note it in the commit body).
- [ ] **Step 3: Live netizen check** (one run, not automated): offscreen script driving `fetch_transcript("https://www.youtube.com/watch?v=dQw4w9WgXcQ", folder=tmp)` through the real network — assert title, non-empty text, word count; respect the shared stamp (single call).
- [ ] **Step 4 (if a real API key is configured)**: drive `YouTubeWorker` end-to-end at 5x into a temp folder offscreen; assert `<title>.txt` + `<title>.5x.md` exist and the summary word count is on target.
- [ ] **Step 5: Commit** `git commit -m "feat: youtube-transcript-api dep + packaging + README"`

---

## Self-review notes

- Spec coverage: GUI element (Task 4), yttget logic + etiquette (Task 2), integration into workflow (Tasks 3–4), persistence (Tasks 1, 4), packaging for the PyInstaller bundle (Task 5), error mapping (Task 2), cancel discipline (Tasks 2–3), live verification (Task 5).
- Proportionality: 5 tasks, each independently testable; bodies only where the signature+tests don't determine them (port references yttget.py by line, not transcription).
