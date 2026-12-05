# DocCondenser v1.1.0-rc1 — Release Notes

Date: 2026-12-05 · Source: commit `ba4252b5cfdc477d055de244f84d8ad66e7c4296`
Artifact: `dist/DocCondenser` (self-contained one-file ELF, x86-64)
SHA-256: `838f674f0657955e763b540cdd9101bd6d285d4fa2ee34eaacd0bd55233cde2b`
Build: PyInstaller 6.22.3, spec `pyinstaller/doccondenser.spec`, Python 3.12.14, PySide6 6.8.3

## New: YouTube transcript source mode

The main window gains a third source mode next to **Summarize Folder** and
**Summarize Paste** — the **Summarize a YouTube video** group:

1. Paste any YouTube video URL (or an 11-character video id).
2. Choose compression ratios (5x / 10x / 20x, any combination) as usual.
3. **Fetch & Summarize** fetches the transcript and summarizes it at every
   selected ratio.

Behavior:

- The transcript is saved as `<title>.txt` in the chosen folder (title from
  oEmbed, yttget's filename rules, falls back to the video id). Summaries
  land beside it as `<title>.<n>x.md`, matching the folder-batch convention —
  later folder batches see the transcript as a normal `.txt` source and skip
  existing summaries.
- If `<title>.txt` already exists in the folder, it is **reused** and the
  caption request is skipped entirely (log line: "Reusing existing
  transcript"). Delete the file to force a re-fetch.
- The last URL persists across restarts (`last_youtube_url` in the existing
  config; schema stays v2 — older config files load unchanged).
- Progress appears in the log panel: fetching, throttle waits, transcript
  saved (word count + language/track kind), per-ratio summaries.
- Cancel stops the run inside politeness/backoff waits (≤0.25s latency),
  between stages, and between ratios; the transcript is only written after a
  complete, non-empty fetch.

### Netizen etiquette (shared with the `yttget` CLI)

- Browser-like Chrome User-Agent and Accept headers (never python-requests' UA).
- At most two lightweight requests per run; the politeness gap is kept in the
  same stamp file the `yttget` CLI uses (`~/.cache/yttget/last-request`), so
  the app and the CLI never hammer the endpoints when used back-to-back.
- Throttling (bot-check page / 429) is retried at most twice with 10s/30s
  waits, then stops with a clear error — never a retry loop, never parallel.
- Auto-caption rollover repeats and rolling overlaps are removed; if the
  requested language is missing, a manual track is preferred over generated.
- Friendly errors for disabled captions, private/unavailable videos,
  age-restricted videos, PoToken-required videos.

## Packaging

- New runtime dependency: `youtube-transcript-api>=1.2,<2` (bundles
  `requests` transitively); dev adds `types-requests`.
- PyInstaller spec now collects all `youtube_transcript_api` submodules
  (its lazily-imported client modules are inside the bundle).
- Version bumped 1.0.0 → 1.1.0 (semver-minor: new backward-compatible feature).

## Verification

- 249 tests pass; `ruff check src tests` and `mypy src` clean.
- Independent code review of the whole feature range: no Critical/Important
  findings; yttget port verified line-identical in constants and algorithms.
- Live verification during development: one real transcript fetch
  (487 words, manual English track) and one full fetch→summarize run through
  the configured provider.
- This bundle: PyInstaller warn-file analyzed — the only "missing" modules
  are yttapi's own test subpackage (excluded by the spec) and
  Windows/optional branches of `requests`; the ELF boots offscreen and
  creates its 0600 default config on first run (verified with
  `DOCCONDENSER_CONFIG_PATH` on a scratch dir — the real config was not
  touched).

## Known notes

- No determinate progress bar for YouTube runs (log lines carry progress,
  same as paste mode); the fetch duration is network-bound.
- Cancel during an in-flight HTTP request takes effect once that request
  returns (requests are bounded by timeouts; retries are suppressed).
- If the same video title exists as a different video in the folder, the
  cached transcript is reused — the log line makes this visible.

## Install

```bash
cp dist/DocCondenser ~/.local/bin/    # or anywhere on PATH
```

Point a `.desktop` launcher at the installed file (unchanged from v1.0.0).
