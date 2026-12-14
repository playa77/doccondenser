# DocCondenser

Single-user Ubuntu desktop app (Python 3.12 + PySide6) that condenses documents and
pasted text into Markdown summaries via an OpenAI-compatible LLM API.

Supported providers: **OpenRouter** and **OpenCode Go** — both speak
`POST /chat/completions`, but they do **not** share a namespace or the same
requirements, so each provider carries its own model ID, base URL, and request
headers (session header + identifying User-Agent for Go).

## Features

- **Summarize Folder** — scans top-level files (`.txt .md .rst .html .htm .tex
  .org .adoc .pdf .docx .odt .rtf .epub .fb2`), skips anything already summarized
  at the chosen target, processes sequentially with per-file log lines.
- **Length targets** — `5x` / `10x` / `20x` checkboxes **plus** an explicit
  target-word-count option, any combination; outputs land next to the source
  as `<stem>.<tag>.md` (`5x`, `10x`, `20x`, or `<N>w`).
- **Visible-word fidelity** — targets count *rendered* words (Markdown syntax
  stripped), enforced best-effort to ±15% with up to 2 corrective retries.
- **Large documents** — map-reduce chunking when input exceeds the configured
  context budget.
- **Intermediate source files (v1.3)** — every source is normalized at
  fetch/selection time into `<stem>.source.md` in the chosen folder: a
  provenance header (source kind, origin path/URL, capture date, tool, word
  count, plus video id / caption language / track kind for YouTube) followed
  by the full text. The original is never modified; every deliverable —
  summaries, intelligence analysis, deep research — derives from this file.
  Later runs, new deliverable targets and post-crash runs reuse it; it
  regenerates automatically when the raw source is newer, and deleting it
  forces regeneration. The scanner never treats `.source.md` as a source.
- **Paste mode** — summarize pasted text into `YYYY-MM-DD-NNN.md` files. The
  pasted text is kept verbatim as `YYYY-MM-DD-NNN.txt` and normalized into
  `YYYY-MM-DD-NNN.source.md`, so paste runs are reproducible too.
- **Translate & proofread** — buttons on the paste area: translate German ⇄
  English (auto-detected direction, mixed goes to English) and fix spelling /
  grammar in the text's own language. The result replaces the pasted text
  in place; nothing is written to disk.
- **URL mode** — paste any web page URL; the app fetches it politely (browser
  identity, one request per run, bounded 10s/30s backoff — never a retry
  loop), saves `<title>.txt` in the chosen folder (reused if it already
  exists), and summarizes it at every selected target. With an **Exa** API
  key configured, page text comes from Exa's contents endpoint (clean text,
  handles JavaScript-rendered pages and PDFs) with direct fetch as fallback.
- **YouTube mode** — paste a video URL, the app fetches the transcript
  (netizen etiquette shared with the `yttget` CLI: browser User-Agent, two
  lightweight requests per run, ≥2s politeness gap via a shared
  `~/.cache/yttget/last-request` stamp, bounded 10s/30s backoff — never a
  retry loop), saves `<title>.txt` in the chosen folder (reusing an existing
  one instead of re-fetching), and summarizes it at every selected target.
  Existing summaries are skipped, not overwritten.
- **Intelligence analysis** — check "Intelligence analysis" and any summarize
  run additionally puts each source through your installed
  `intelligence-analysis` skill via a background Hermes session
  (`hermes chat -q … --quiet --yolo --max-turns 200`). The child reads the
  source's intermediate file and has **full collection authority** — web
  search, first-hand platform reads, archives — with only genuinely
  inaccessible items (login walls, deleted content) going to the gap
  register. Reports land at `~/RESEARCH/<slug>/08_report/report.md` and are
  copied beside the source as `<stem>.analysis.md`; the bottom line is
  printed to the log. Analysis-only runs (no length targets) work without an
  app API key.
- **Deep research** — pick a source (document / pasted text / web URL /
  YouTube URL), click **Suggest topics** (an in-app LLM call lists 3–5
  research questions), then write your instructions and click **Run Deep
  Research**: your installed `deep-research` skill runs in a background
  Hermes session; the full audit tree stays under `~/RESEARCH/<slug>/` and
  the report is copied into the chosen folder as `<slug>.research.md`.
  **Nothing research-related runs until you say go.**
- **Cancel** — cooperative cancel between files, inside HTTP backoff, and by
  terminating a Hermes child's process group.
- **Secrets** — API keys live in `~/.config/doccondenser/config.json` with
  `0600` permissions (dir `0700`), redacted from logs.

### Hermes-backed actions (analysis, deep research)

These two features delegate to the **Hermes CLI** on this machine (config
`hermes_command`, default `hermes`) — a deliberate exception to the
otherwise self-contained packaging. Each run is one headless
`chat -q` session with approval bypass scoped to that invocation; output
quality follows your installed skills. The child sessions appear in
`hermes sessions browse` like any other run.

### Configuration additions (v1.2, schema stays 2)

| Field | Meaning | Default |
| --- | --- | --- |
| `last_words_target` | persisted target-word-count selection (0 = off) | `0` |
| `last_web_url` | last URL used by the web page mode | `""` |
| `exa_api_key` | Exa contents retrieval key (Settings, masked) | `""` |
| `hermes_command` | Hermes CLI for analysis/research | `"hermes"` |

**Brave Search is intentionally not wired**: all searching happens inside
Hermes with its own web tools, so an app-side key would be dead config.

## Configuration

`~/.config/doccondenser/config.json` (created with defaults on first run, editable
in Settings). Per-provider entries hold `base_url`, `api_key`, and `model_id`.
Defaults verified against the live catalogs:

| Provider | Base URL | Default model |
| --- | --- | --- |
| OpenRouter | `https://openrouter.ai/api/v1` | `z-ai/glm-5.3-flash` |
| OpenCode Go | `https://opencode.ai/inference/go/openai/v1` | `glm-5.3-flash` |

Legacy configs (single shared `model_id`, stale OpenCode URLs) migrate on load.
Diagnostic log: `~/.local/state/doccondenser/app.log`.

## Development

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m doccondenser.main   # run from source
```

```bash
.venv/bin/pytest                        # tests
.venv/bin/ruff check src tests          # lint
.venv/bin/mypy src                      # types
```

## Building the executable

```bash
.venv/bin/pyinstaller pyinstaller/doccondenser.spec --clean --noconfirm
```

Produces the self-contained one-file ELF `dist/DocCondenser` — install it
anywhere (e.g. `~/.local/bin/`) and point a `.desktop` launcher at it.

## Source layout

```
src/doccondenser/
├── main.py / app.py        # entry point, composition root
├── domain/                 # dataclasses, typed error hierarchy
├── config/store.py         # ConfigStore: JSON, validation, migration, 0600
├── files/                  # scanner, extractors, atomic writer
├── text/                   # word counter, shared chunker
├── sources/                # SourceMaterial adapters + output policies
├── web/                    # polite page fetcher (direct + Exa)
├── llm/client.py           # per-provider chat-completions client
├── engine/                 # summarizer, transformer, suggest
├── hermes/                 # prompts, runner (child sessions), collect
├── workers/                # unified source runner + transform/suggest/research
├── youtube/                # transcript fetcher (port of yttget.py)
└── ui/                     # MainWindow, SettingsDialog, ResearchPanel
```

Design and technical specs live in `docs/`.
