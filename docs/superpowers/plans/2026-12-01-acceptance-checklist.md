# DocCondenser — Acceptance Checklist (AC-01 … AC-08)

Verified 2026-12-01 against tech spec §14. Test evidence: 180 passing tests
(`.venv/bin/python -m pytest -q → 180 passed`) plus live launch checks.

**v2 revision (Dan, 2026-12-01):** ratio selector is now multi-select
checkboxes — a batch run summarizes pending sources at *every* selected
ratio; config schema v2 (`last_ratios` list, v1 configs migrate on read);
all user-entered state (source folder, checked ratios, provider settings,
API keys) persists on change and is restored on startup.

## AC-01 — Executable ✅ (with one manual remainder)

* `dist/DocCondenser`: single ELF 64-bit x86-64, stripped, 86.7 MB, statically
  bundled Python + PySide6 + extraction libs.
* Launch check: `QT_QPA_PLATFORM=offscreen ./dist/DocCondenser` ran the full
  Qt event loop (killed only by external 6 s timeout; app log shows
  `MainWindow shown`, config auto-created).
* **Manual remainder for Dan:** double-click launch from a file manager /
  GNOME-KDE menu on a real X11/Wayland session — not verifiable headlessly.
  Use `pyinstaller/doccondenser.desktop.template` (fill `Exec=`) if wanted.

## AC-02 — Format Coverage ✅

`tests/integration/test_batch_pipeline.py::test_batch_summarizes_all_formats_and_ignores_rest`
— one folder with `.txt .md .html .pdf .docx .odt .rtf .epub .fb2` + `.csv` +
`.json` + `subdir/nested.txt`: all 9 supported formats summarized, structured
data and nested files ignored (FR-02/03).

## AC-03 — Idempotency & Self-Exclusion ✅ (updated for multi-ratio)

`test_batch_idempotent_second_run_skips_everything` — second run: all SKIPPED,
0 processed, first-run outputs untouched. Scanner unit tests pin FR-06
self-exclusion (`*.5x.md|*.10x.md|*.20x.md` case-insensitive,
`YYYY-MM-DD-NNN.md`). **v2:** per-ratio idempotency is pinned end-to-end by
`test_multi_ratio_batch_writes_every_selected_ratio` (run 1: 27 succeeded;
run 2 at the same three ratios: 27 skipped).

## AC-04 — Visible-Word Ratio ✅

`tests/unit/test_word_counter.py` (13 tests): link URLs excluded/text counted,
code-fence + table text counted, Unicode/hyphen/apostrophe tokenization.
`tests/unit/test_summarizer.py`: corrective retry lands in tolerance,
closest-candidate retention on drift, retries-exhausted returns best with
`within_tolerance=False`, target floor of 10 visible words.

## AC-05 — Chunking ✅

`test_oversized_document_chunked` + `test_recursive_reduce_when_partials_oversized`:
documents over the 60 % context budget split on paragraph boundaries
(sentence fallback), proportional partial targets, recursive reduce when
combined partials still exceed budget, final synthesis call.

## AC-06 — Paste Flow ✅

`tests/integration/test_paste_pipeline.py::test_paste_writes_sequential_daily_files`
— `2026-12-01-001.md` → `-002.md` → `-003.md`, no duplicate detection.

## AC-07 — Provider Switching & Secrets ✅

* Settings dialog round-trips provider switch, model id, API keys
  (`tests/unit/test_ui.py::TestSettingsDialog`), masked echo mode asserted.
* ConfigStore tests: round-trip persistence, `0600` file / `0700` dir on every
  write, insecure base-url rejection.
* Live evidence: first launch created `~/.config/doccondenser/config.json`
  (mode `600`) with correct defaults.
* `SecretRedactionFilter` tests + handler-level redaction into the rolling log.
* API keys never rendered into the UI log (only file names, word counts, errors).

## AC-08 — Sequential & Cancel ✅

* Single `QThread` worker; `WorkerController` refuses a second worker while
  one runs (`RuntimeError`) — C-06.
* Per-file `ExtractionError` / `LlmApiError` / `OutputWriteError` → FAILED
  outcome, batch continues (unit + integration).
* `LlmAuthError` (401/403) → `fatal_error`, batch halts immediately.
* Cancel: pre-cancelled → nothing processed; mid-batch → written summaries
  preserved, in-flight file discarded per design §6.2 pseudocode, pending
  never started (`test_cancel_mid_batch_preserves_written_summaries`).
