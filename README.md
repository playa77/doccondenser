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
  at the chosen ratio, processes sequentially with per-file log lines.
- **Compression ratios** — `5x` / `10x` / `20x` checkboxes, any combination;
  outputs land next to the source as `<stem>.<ratio>x.md`.
- **Visible-word fidelity** — targets count *rendered* words (Markdown syntax
  stripped), enforced best-effort to ±15% with up to 2 corrective retries.
- **Large documents** — map-reduce chunking when input exceeds the configured
  context budget.
- **Paste mode** — summarize pasted text into `YYYY-MM-DD-NNN.md` files.
- **YouTube mode** — paste a video URL, the app fetches the transcript
  (netizen etiquette shared with the `yttget` CLI: browser User-Agent, two
  lightweight requests per run, ≥2s politeness gap via a shared
  `~/.cache/yttget/last-request` stamp, bounded 10s/30s backoff — never a
  retry loop), saves `<title>.txt` in the chosen folder (reusing an existing
  one instead of re-fetching), and summarizes it at every selected ratio.
- **Cancel** — cooperative cancel between files and inside HTTP backoff.
- **Secrets** — API keys live in `~/.config/doccondenser/config.json` with
  `0600` permissions (dir `0700`), redacted from logs.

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
├── text/word_counter.py    # rendered-word counter (markdown-it + bs4)
├── llm/client.py           # per-provider chat-completions client
├── engine/summarizer.py    # chunking + ratio loop
├── workers/runner.py       # sequential QThread workers
├── youtube/                # transcript fetcher (port of yttget.py) + worker
└── ui/                     # MainWindow, SettingsDialog
```

Design and technical specs live in `docs/`.
