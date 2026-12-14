# DocCondenser — Persistent Intermediate Source Format

* **Version:** 1.3.0
* **Date:** 2026-12-14
* **Status:** Approved (design agreed with Dan in conversation, 2026-12-14, during
  debugging of the v1.2 intelligence-analysis run; execution approved same day)

## 1. Goals

1. **Always keep the original source.** Document files are never modified. Raw
   captures (YouTube transcript `.txt`, fetched page `.txt`, pasted text
   `.txt`) are saved and kept — paste saves its capture at materialize time,
   no longer lazily.
2. **One durable intermediate per source.** Every source kind (file / paste /
   URL / YouTube) is normalized at materialize time into a single on-disk
   intermediate file. It is the derivation point for every deliverable.
3. **Deliverables derive from the intermediate only.** Summaries read its
   body; the Hermes analysis/research children receive its path, not the
   original. Crash recovery, later runs and different deliverable targets all
   reuse the same intermediate.

## 2. The three-stage pipeline

```
original source (kept untouched) → <stem>.source.md (intermediate) → deliverables
```

* Stage 1 — original: the document file itself, or the raw `.txt` capture
  (transcript / page text / pasted text).
* Stage 2 — intermediate: written at materialize time by the source adapter.
* Stage 3 — deliverable: `<stem>.<tag>.md`, `<stem>.analysis.md`,
  `<slug>.research.md`, and topic suggestions — all consume the intermediate.

## 3. The intermediate file format

Name: `<raw-stem>.source.md` in the chosen working folder
(`<stem>` is the raw source's stem: document stem, `<title>` for URL/YouTube,
`<date>-NNN` for paste).

Content: a provenance header between two `---` lines, then the full normalized
text verbatim:

```
---
source_kind: file | paste | url | youtube
origin: <original path or source URL>
captured: <ISO 8601 local time>
tool: doccondenser <version>
words: <visible word count>
<extra provenance keys, e.g. format, video_id, language, captions>
---

<full normalized text>
```

* Flat `key: value` lines; values are single-line (newlines collapsed to
  spaces). No YAML dependency.
* Human-readable by design: open it and see exactly what any deliverable was
  derived from, plus where it came from and when.

## 4. Lifecycle

* **Write** at materialize time when missing or stale.
* **Reuse** when the intermediate exists and the raw source is not newer
  (`raw.mtime <= intermediate.mtime`): later runs, new deliverable targets and
  post-crash runs skip re-extraction/re-fetch work and read the intermediate
  from disk.
* **Regenerate** automatically when the raw source's mtime is newer than the
  intermediate's (edited document, re-fetched transcript).
* **Delete to force** — deleting the intermediate regenerates it on the next
  run, matching the existing delete-to-refetch convention for raw captures.
* Writes go through the atomic `OutputWriter` (tmp file + fsync + rename), so
  a crash never leaves a half-written intermediate.
* Stem collisions across formats (DD-06 `book.pdf` + `book.epub`) follow the
  existing first-processed-wins rule: the second format's materialize reuses
  the existing intermediate, and its targets skip as before.

## 5. Naming table (v1.3 additions)

| Artifact | Source | Output |
| --- | --- | --- |
| Raw capture kept | paste | `<date>-NNN.txt`, always written at materialize |
| Intermediate source file | any | `<stem>.source.md` (reuse; regenerate when raw is newer) |

All v1.2 output names are unchanged. `FilePolicy`/`StemPolicy` keep keying on
`display_name`, so deliverable names do not gain a `.source` component.

## 6. Scanner exclusion

`.source.md` files are app-generated: `is_self_generated` excludes them so
they are never re-scanned as sources (batch, targets, or analysis-only
`scan_all`). Regexes stay case-insensitive like the existing suffix rules.

## 7. Hermes prompt changes

* **`analysis_prompt` re-tasked (bug fix):** the source document is the
  *primary evidence and starting point, not a boundary*. The child has full
  collection authority and is expected to use it — web search, first-hand
  platform reads, page fetches, archives — whatever the installed
  `intelligence-analysis` skill's own procedure calls for. Network etiquette
  is named (browser user-agent, spaced requests, bounded backoff). The gap
  register is reserved for what is genuinely inaccessible (login walls,
  deleted content), not for capabilities withheld by tasking. The no-questions
  headless contract, deliverable path and reply contract are unchanged.
* **`research_prompt` unchanged** (verified live in the v1.2 spike): it
  already leaves the skill's full machinery enabled; it now simply receives
  the intermediate path.
* **`KIND_NOTES`** updated: every kind note describes the intermediate file
  (full text + provenance header), since that is what the child now reads.

## 8. Migration

Existing folders (v1.2 transcripts, page texts): on the first post-update
touch of a source, the intermediate is generated from the existing raw
capture — no re-fetch, no re-extraction of remote sources. Deleting an
intermediate is always safe.

## 9. Invariants

1. Originals are never modified or moved.
2. Every deliverable derives from the intermediate file on disk (summaries
   read its body; Hermes children receive its path).
3. An intermediate is at most one mtime-step behind its raw source; runs are
   idempotent (second run reuses everything).
4. The scanner never treats app-generated files as sources.

## 10. Out of scope

No UI changes; no config changes; no new runtime dependencies; no release
candidate in this change (release notes ship with the next RC on request).
