# Design: YouTube transcript as a source (v3)

Date: 2026-12-05 · Status: approved by Dan ("proceed")

## Intent and why

DocCondenser gains a third source mode next to "Summarize Folder" and
"Summarize Paste": the user enters a YouTube video URL in a new GUI element,
the app fetches that video's transcript, and the transcript flows through the
existing multi-ratio summarization workflow exactly like any other source.
The fetching logic mirrors Dan's `~/.local/share/yttget/yttget.py` and keeps
its netizen etiquette: we are a guest on YouTube's caption endpoints.

## Goals

- New GUI row: URL field + "Fetch & Summarize" button, same running/cancel
  discipline as the other modes.
- Transcript fetching ported from yttget.py: browser-like User-Agent,
  real Accept headers, two lightweight requests per run, ≥2s politeness gap
  (shared stamp file with the CLI), bounded 10s/30s backoff on throttling —
  never a retry loop, never hammering.
- Transcript saved as `<title>.txt` (yttget's filename rules: NFKC, illegal
  chars → space, 64-char cap, unique-name fallback to video id) next to the
  summaries, so folder batches later see it as a plain `.txt` source.
- Per-ratio outputs `<title>.<ratio>x.md` beside the `.txt`, matching the
  folder-batch convention (skip-if-exists works naturally afterwards).
- Last URL persisted in config (`last_youtube_url`), consistent with the v2
  persistence feature.

## Non-goals / anti-goals

- No playlist/channel support, no video/audio download, no cookies or
  age-restriction bypass, no language picker UI (English default, like
  yttget; the fetch layer accepts a language parameter for later).
- No changes to folder-batch or paste semantics.
- Anti-goal: hammering YouTube (retry loops, tight loops, parallel fetches).

## Constraints

- Python ≥3.12,<3.14, PySide6 6.7–6.8, new dependency
  `youtube-transcript-api>=1.2,<2` (same major/minor line the CLI venv uses:
  1.2.4). `requests` arrives transitively; dev adds `types-requests`.
- Politeness mechanics ported verbatim: `MIN_GAP_SECONDS=2.0`,
  `TITLE_GAP_SECONDS=1.0`, `RETRY_WAITS=(10, 30)`, shared stamp at
  `$XDG_CACHE_HOME/yttget/last-request` (defaults to `~/.cache/yttget/…`).
- Config schema stays v2; `last_youtube_url` is additive with default `""`
  (older files load unchanged).
- Cancel must be honored while waiting (politeness gap, backoff waits) —
  cooperative cancel in ≤0.25s slices, raising `CancelledError`.

## Approaches considered

1. **Subprocess out to `yttget.py --stdout`** — rejected: the shipped
   artifact is a self-contained PyInstaller ELF; it must not depend on
   `~/.local/share/yttget` existing at runtime.
2. **Port the logic into the app** — chosen: one new `youtube/` module with
   yttget's mechanics, a `YouTubeWorker` QThread, controller + GUI wiring.
   Keeps the PyInstaller bundle self-contained.
3. **Fetch-then-paste (discard transcript)** — rejected: "as a source" means
   the transcript stays on disk as a first-class source document.

## Ordering deviation from yttget (deliberate)

yttget fetches captions first, title second. The app looks up the title
(oEmbed) *first*, then checks whether `<title>.txt` already exists in the
target folder: on a hit it reuses the existing transcript and skips the
caption request entirely. Still ≤2 requests per run — strictly more polite
than re-fetching what we already have. On oEmbed failure the stem falls back
to the video id and the flow proceeds to fetch.

## Error handling

yttapi exceptions map to friendly `TranscriptFetchError` messages (yttget's
hints dict: disabled captions, no track, unavailable/private, age-restricted,
bot-check page, IP rate-limit, PoToken). Throttle retries notify the UI via a
callback (stage line: "Throttled — waiting 30s (retry 2/3)") instead of
printing to stdout.

## Left to the builder

Exact signal names, log line wording, and test fixture shapes — pinned in the
implementation plan (`docs/superpowers/plans/2026-12-05-youtube-transcript-source.md`).
