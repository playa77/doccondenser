# DocCondenser v1.2.0-rc1 — Release Notes

Date: 2026-12-12 · Source: commit `eeebea8` (branch `feat/v1.2-source-layer-actions`, PR #2)
Artifact: `dist/DocCondenser` (self-contained one-file ELF, x86-64, 88.7 MB)
SHA-256: `12a5b152d190067fbb60ba0e2f93f4a89b27e7cbd1b4782b91bd8736e9348ef1`
Build: PyInstaller 6.22.3, spec `pyinstaller/doccondenser.spec`, Python 3.12.14, PySide6 6.8.3

## The big one: a source layer

Every mode now produces the same `SourceMaterial` through four adapters —
document file, pasted text, web URL, YouTube transcript — and every action
(summarize, intelligence analysis, deep research, topic suggestions) is
written once against that material. The three separate per-mode workers of
v1.1 are replaced by one sequential `SourceRunWorker` (cancel works between
files, inside HTTP backoff waits, and by terminating a Hermes child's
process group).

## New features

### 1. Target word counts

The length-target row now has `5x` / `10x` / `20x` **plus** a word-count
checkbox with a spin box (20–10000). Any combination runs in one pass;
outputs land beside the source as `<stem>.<tag>.md` with tag `5x`, `10x`,
`20x`, or `<N>w` (e.g. `report.300w.md`). Fidelity for word-count targets
follows the same ±15% rendered-word enforcement with 2 corrective retries
as ratios. Folder batches skip a source only at the targets already
present, so adding a new target re-summarizes just that one.

### 2. Summarize a web page (URL mode)

A new **Summarize a web page** group: paste any `http(s)` URL, click
**Fetch & Summarize**. The page is fetched politely (browser identity, one
bounded request per run, 10s/30s bounded backoff on 429/5xx — never a
retry loop), saved in the chosen folder as `<title>.txt` (domain-stemmed
naming), and summarized at every selected target. An existing
`<title>.txt` is **reused** rather than re-fetched — delete it to force a
re-fetch (same convention as transcripts).

With an **Exa API key** in Settings (masked, log-redacted, never written
to any output), page text comes from Exa's `/contents` endpoint — clean
text, handles JavaScript-rendered pages and PDFs — with the direct fetch as
automatic fallback. The key is optional; the feature works without it.

### 3. Translate & proofread the paste area

Two buttons next to **Summarize Paste**:

- **Translate DE ⇄ EN** — detects the dominant language; German → English
  or English → German, mixed text goes to English.
- **Fix Spelling & Grammar** — rewrites in the text's own language.

The result replaces the pasted text **in place** so you can immediately
re-run it or summarize it; nothing is written to disk. The log shows the
direction and word counts.

### 4. Intelligence analysis (via Hermes)

Check **Intelligence analysis** and any summarize run additionally puts
each source through your installed `intelligence-analysis` skill in a
background headless Hermes session (`hermes chat -q … --quiet --yolo
--max-turns 200`). Reports land at `~/RESEARCH/<slug>/08_report/report.md`
and are copied beside the source as `<stem>.analysis.md`; the bottom line
prints to the log. Analysis-only runs (no length targets) work without an
app API key. The Hermes command is configurable (`hermes_command`,
default `hermes`); a missing/broken CLI is detected before the run starts.

### 5. Deep research (via Hermes)

The **Deep research** group at the bottom: pick a source (document file /
pasted text / web URL / YouTube URL), click **Suggest topics** — one cheap
in-app LLM call lists 3–5 concrete research questions — then write your
instructions and click **Run Deep Research**. Your installed
`deep-research` skill runs the question in a background Hermes session;
the full audit tree stays under `~/RESEARCH/<slug>/` and the report is
copied into the chosen folder as `<slug>.research.md`, with both paths
logged. **Nothing research-related runs until you click Run.**

## Behavior changes (deliberate)

- YouTube summaries now **skip-if-exists** (all modes do) — a re-run no
  longer overwrites an existing summary; delete the `.md` to redo it.
- Batch log lines name the target with an `@` suffix (`done — a.txt @10x`),
  and paste/URL/YouTube runs log in the same format.
- Fixed: opening Settings and saving no longer wipes the stored YouTube
  URL (the dialog now merges its fields into the loaded config instead of
  rewriting it).

## Configuration

Additive only — v1.1 config files load unchanged (schema stays 2):
`last_words_target` (0 = off), `last_web_url`, `exa_api_key`,
`hermes_command` (default `"hermes"`).

**Brave Search is intentionally not wired**: all searching happens inside
Hermes with its own web tools, so an app-side search key would be dead
config.

## Packaging

- **No new runtime dependencies** — URL fetching reuses `httpx`, Exa is a
  direct `httpx` call; the spec file is unchanged from v1.1.
- **Hermes CLI dependency (deliberate exception):** features 4 and 5 need
  a working `hermes` on PATH (or a custom `hermes_command`). Everything
  else in the binary remains fully self-contained; the two features
  fail-fast with a clear log error if the CLI is missing.
- Version bumped 1.1.0 → 1.2.0.

## Verification

- 428 tests pass (249 in v1.1); `ruff check src tests` and `mypy src`
  clean (44 files).
- **Two live spikes** against the real Hermes CLI through the app's own
  runner (verdicts in `docs/superpowers/plans/2026-12-12-v1.2-features.md`):
  - Analysis: full 12-section report — ACH matrix, assumption register,
    calibrated bands, honest "No estimate" where evidence cannot
    discriminate. PASS.
  - Research: citation-audited three-source report, zero `[unverified]`
    markers, exact report-path-plus-summary reply contract. PASS.
- The analysis spike caught one real bug — the skills number their report
  sections (`## 1. Bottom line`) and the log-line extractor missed it —
  fixed test-first and verified against both live reports.
- This bundle: ELF boots offscreen (6-second timeout smoke, event loop
  alive, zero tracebacks) and creates its `0700`/`0600` default config on
  a scratch `DOCCONDENSER_CONFIG_PATH` — the real config was untouched.
  Warn-file profile matches v1.1's: optional/conditional platform branches
  plus the known striprtf fallback-branch symbol; nothing on a runtime
  import path is missing. The new v1.2 modules all import in the frozen
  binary (the smoke launch exercises the full import chain).
- Installed-path smoke: the same binary verified at
  `~/.local/bin/DocCondenser` after shipping (see Install).

## Known notes

- The old v1.1 binary that was mid-run during shipping is preserved as
  `~/.local/bin/DocCondenser.v1.1.bak`; the running instance was not
  disturbed — restart the app to pick up v1.2.
- Analysis/research runs are only as good as the installed skills; a
  research run takes minutes and spends Hermes-provider tokens.
- No determinate progress bar for analysis/research; stage log lines
  carry progress (same as paste/URL/YouTube modes).
- Spike artifacts from verification live under `~/RESEARCH/spike-doccondenser-*`
  and `~/.hermes/cache/scratch/doccondenser-spike/` — labeled, safe to delete.

## Install

Already shipped: `dist/DocCondenser` → `~/.local/bin/DocCondenser` (the
`Exec=` path of the existing menulibre launcher — no launcher change
needed). Restart the app to load the new version.

```bash
# manual install elsewhere:
cp dist/DocCondenser <anywhere on PATH>
```

The `.desktop` launcher template is unchanged from v1.1.
