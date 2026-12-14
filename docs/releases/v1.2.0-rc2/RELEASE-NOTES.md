# DocCondenser v1.2.0-rc2 — Release Notes

Date: 2026-12-14 · Source: commit `65ab866` (branch `main`)
Artifact: `dist/DocCondenser` (self-contained one-file ELF, x86-64, 88.7 MB)
SHA-256: `42853f282f91e89678a8e509aee06cf0b655a8a68d7573b18007aca26885bbce`
Build: PyInstaller 6.22.3, spec `pyinstaller/doccondenser.spec`, Python 3.12.14, PySide6 6.8.3

## What this RC is

v1.2.0-rc1 plus two carried fixes. The v1.3.0 line is withdrawn: the
intermediate-source-file layer is out of project scope, and its release, tag
and code are gone from GitHub (main carries an explicit revert — the history
keeps both the v1.3 work and its undo). Package version stays 1.2.0; no
config schema change; no new dependencies.

## What changed vs 1.2.0-rc1

### 1. Intelligence analysis: full collection authority

The v1.2 analysis prompt declared the document the **entire evidence base**,
which silently disabled the web/collection machinery (a live run performed
no web search per tasking). The Hermes child now gets the source as
**primary evidence and starting point, not its boundary**, and is expected to
use its full collection authority: web search, first-hand platform reads,
page fetches and extraction, archive pulls — under network etiquette (real
browser user-agent, spaced requests, bounded backoff on 429/5xx, never a
retry loop). The gap register is reserved for what is genuinely inaccessible
(login walls, deleted content). The headless no-questions contract, the
`~/RESEARCH/<slug>/08_report/report.md` deliverable path and the copy-beside
the source as `<stem>.analysis.md` are unchanged. Prompt tests pin the new
wording.

### 2. Frozen builds record their version

`pyinstaller/doccondenser.spec` now bundles the package's own metadata
(`copy_metadata("doccondenser")`), so `importlib.metadata.version()` works
inside the frozen binary instead of degrading to "unknown". The provenance
rule is pinned in the build-verification recipe and checked on every build.

### 3. Withdrawn: the v1.3 intermediate-source-file layer

Main carries an explicit revert of PR #3. No `<stem>.source.md` intermediates
are written, reused or scanned anymore; sources are used as-is (original
document / raw `<title>.txt` / `<date>-NNN.txt` captures / paste), exactly as
in v1.2. **Heads-up:** any `.source.md` files created while v1.3 ran are
ordinary files again — the batch scanner and analysis-only scan treat them as
sources. Delete them from your working folders if you don't want them picked
up.

## Verification

- 429 tests pass; `ruff check src tests` and `mypy src` clean (44 files).
- Build provenance: `doccondenser-1.2.0.dist-info/METADATA` confirmed inside
  the ELF (`pyi-archive_viewer` listing) — the frozen app reports 1.2.0.
- Smoke: offscreen launch under an 8-second timeout — exit 124 with the
  event loop alive, zero tracebacks; fresh `DocCondenser starting` and
  `MainWindow shown` log lines; default config created on a scratch
  `DOCCONDENSER_CONFIG_PATH`, the real config untouched.

## Install

Same as v1.2.0-rc1: `dist/DocCondenser` → `~/.local/bin/DocCondenser` (the
`Exec=` path of the existing launcher — no launcher change needed). Restart
the app to load the new version.

```bash
# manual install elsewhere:
cp dist/DocCondenser <anywhere on PATH>
```
