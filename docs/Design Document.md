# DocCondenser — System Design Document

* **Version:** 1.1.0
* **Date:** 2026-12-01
* **Status:** Draft

## Revision History

| Version | Date | Author | Summary of Changes |
| --- | --- | --- | --- |
| 1.0.0 | 2026-12-01 | Principal Systems Architect | Initial system design document based on confirmed interview requirements. |
| 1.1.0 | 2026-12-01 | Principal Systems Architect | Revised FR-03 and Document Extractor: removed structured data/config formats (`.csv`, `.json`, `.xml`, `.yaml`, `.yml`, `.ini`, `.cfg`, `.log`); added LibreOffice/OpenOffice (`.odt`), Rich Text (`.rtf`), and DRM-free ebook formats (`.epub`, `.fb2`). |
| 1.1.1 | 2026-12-01 | Agent (Hermes) | Provider revision: model IDs and per-gateway requirements split per provider after live verification (OpenRouter `GET /api/v1/models`, OpenCode Go `GET /inference/go/v1/models`, https://opencode.ai/docs/console/harnesses). Corrected the OpenCode Go base URL; added required `x-opencode-session` header and self-identifying User-Agent for Go; reasoning-only (`content: null`) responses retried once. |
| 1.1.2 | 2026-12-29 | Agent (Hermes) | Request body pins `"reasoning_effort": "low"`: OpenRouter's `z-ai/glm-5.3-flash` is mandatory-reasoning with `default_effort: "max"`, so the unpinned request spent the 131,072-token completion budget on reasoning and returned `content: null`. Both gateways accept the field (verified live). |
| 1.1.3 | 2026-12-29 | Agent (Hermes) | Default `request_timeout_sec` raised from 120 to 300; large summaries on a loaded OpenCode Go gateway can exceed 120 s per call. |

---

## 1. Overview & Goals

**DocCondenser** (`[PROPOSED DESIGN DECISION]` for application name) is a single-user Ubuntu Linux desktop application that condenses local or network-mounted text documents—and ad-hoc pasted text—into Markdown summaries using an OpenAI-compatible LLM API.

### Primary Goals

1. **Batch Folder Condensation:** Allow the user to pick any local or OS-mounted network directory, select a compression ratio (`5x`, `10x`, or `20x`), and sequentially summarize all eligible top-level documents that have not yet been summarized at that ratio.
2. **Visible-Word Ratio Fidelity:** Enforce compression ratios against **visible rendered words** in the Markdown output (stripping Markdown syntax), using prompt guidance plus bounded post-generation verification and retry.
3. **Large-Document Resilience:** Automatically chunk and summarize documents in stages (map-reduce) when input exceeds the configured model's context budget (essential for full-length books and long reports).
4. **Ad-Hoc Paste Summarization:** Provide an inline text paste area that summarizes pasted text at the selected ratio into a sequentially numbered daily Markdown file (`YYYY-MM-DD-00X.md`) in the selected folder.
5. **Zero-Friction Deployment:** Ship as a self-contained, clickable Ubuntu x86_64 executable with a built-in Settings UI for switching between OpenRouter and OpenCode Go and changing the active model ID.

---

## 2. Requirements Summary

Every constraint recorded in this section governs all subsequent sections of this document and all downstream technical specifications.

### 2.1 Functional Requirements

* **FR-01 (Directory Selection):** Native Qt directory picker supporting local paths and OS-mounted network shares (e.g., SMB/CIFS, NFS, FUSE/rclone mounts).
* **FR-02 (Top-Level Scan Only):** Scan only immediate children of the selected directory; subdirectories are ignored.
* **FR-03 (Supported Inputs):** Extract prose text strictly from human-readable document formats:
* **Plain-Text & Markup Documents:** `.txt`, `.md`, `.rst`, `.html`, `.htm`, `.tex`, `.org`, `.adoc`
* **Office & Rich Documents:** `.pdf` (text layer), `.docx` (Microsoft Word), `.odt` (LibreOffice / OpenOffice Writer), `.rtf` (Rich Text Format)
* **Ebook Formats (DRM-free):** `.epub`, `.fb2` (FictionBook)
* *Excluded:* Structured data and config files (`.csv`, `.json`, `.xml`, `.yaml`, `.yml`, `.ini`, `.cfg`, `.log`, etc.) are ignored.


* **FR-04 (Output Format & Naming):** Always emit UTF-8 Markdown (`.md`) in the same folder as `<source_stem>.<ratio>x.md` (e.g., `book.10x.md`).
* **FR-05 (Idempotency):** Skip a source document if `<source_stem>.<ratio>x.md` already exists in the target folder. Existence check only; no content hashing or timestamp comparison.
* **FR-06 (Self-Exclusion):** Exclude generated summary files (`*.5x.md`, `*.10x.md`, `*.20x.md`) and pasted-summary files (`YYYY-MM-DD-NNN.md`) from folder summarization scans.
* **FR-07 (Compression Ratios):** Support `5x`, `10x`, and `20x` ratios measured on visible words of the rendered Markdown output (excluding Markdown markup). Best-effort strict enforcement via post-check and bounded corrective retries.
* **FR-08 (Oversized Document Chunking):** Documents exceeding the model's safe context window are split into chunks and summarized in stages before producing the final ratio-checked Markdown output.
* **FR-09 (Paste-to-Summarize):** Provide a text paste field in the main window that summarizes pasted content at the currently selected ratio into `YYYY-MM-DD-00X.md` (zero-padded daily counter starting at `001`) inside the selected folder. No duplicate detection.
* **FR-10 (Sequential Execution & Graceful Failure):** Process folder files sequentially (one at a time). On per-file failure (unreadable file, DRM-protected ebook, empty text, API error, timeout), log the error, skip the file, and continue. Provide a Cancel action that stops processing cleanly while preserving already-written summaries.
* **FR-11 (Provider & Model Configuration):** Settings UI allowing selection between **OpenRouter** and **OpenCode Go**, editing per-provider base URLs and API keys, and setting the active provider's model ID (each provider has its own model ID; defaults verified live: OpenRouter `z-ai/glm-5.3-flash`, OpenCode Go `glm-5.3-flash`).

### 2.2 Hard Constraints

* **C-01 (Platform):** Ubuntu Linux (x86_64) desktop only.
* **C-02 (Stack):** Python + PySide6 (Qt 6).
* **C-03 (Packaging):** Self-contained, clickable executable (no manual virtualenv activation required by end user).
* **C-04 (Provider Protocol):** Both OpenRouter and OpenCode Go are accessed exclusively via OpenAI-compatible `POST /chat/completions` HTTP endpoints.
* **C-05 (Secret Storage):** API keys and configuration are stored in a plain local JSON config file (no OS keyring, no cloud secret store).
* **C-06 (Execution Model):** Strictly sequential folder processing (concurrency = 1).

### 2.3 Explicit Non-Goals

* Built-in Markdown viewer, preview pane, or editor.
* Cloud sync or direct remote storage APIs (network shares are accessed purely as mounted filesystem paths).
* Multi-user authentication or role-based access control.
* Cost-cap hard stops or token billing enforcement.
* Recursive folder scanning.
* Re-summarization triggered by source file modification or content hash changes.
* Duplicate detection for pasted text.
* OCR for scanned/image-only PDFs (`[ASSUMPTION]`).
* DRM removal/decryption for copy-protected ebooks (`[ASSUMPTION]`).
* Windows or macOS support.

---

## 3. System Architecture

DocCondenser uses a **single-process, layered desktop architecture** with a strict separation between the Qt presentation layer (main thread) and the summarization pipeline (single background worker thread).

```text
+-------------------------------------------------------------------+
|                   PySide6 UI Layer (Main Thread)                  |
|  [MainWindow: Folder Picker | Ratio Selector | Paste Area | Log]  |
|  [SettingsDialog: Provider | Base URL | API Key | Model ID]       |
+-------------------------------+-----------------------------------+
                                | Qt Signals / Slots (Thread-Safe)
                                v
+-------------------------------------------------------------------+
|               Application Controller / Worker Thread              |
|  [BatchRunner (Sequential)]       [PasteRunner (Single-Item)]     |
+--------+----------------+-------------------+---------------------+
         |                |                   |
         v                v                   v
+----------------+ +-----------------+ +----------------------------+
| File & Extract | | Summarization   | | Config Store               |
| Layer          | | Engine          | | (~/.config/doccondenser/   |
| - Scanner      | | - Chunker       | |  config.json, chmod 0600)  |
| - Text/PDF/    | | - Ratio Enforcer| +----------------------------+
|   DOCX/ODT/RTF | | - Visible Word  |
|   EPUB/FB2     | |   Counter       |
| - Atomic Writer| +--------+--------+
+----------------+          | HTTPS (JSON)
                            v
                   +-----------------+
                   | LLM HTTP Client |
                   | (OpenAI-compat  |
                   | /chat/completions)
                   +--------+--------+
                            |
                            v
              [OpenRouter / OpenCode Go API]

```

### Architectural Rationale

* **Single-Process Desktop App:** Minimizes moving parts—no local HTTP server, no database daemon, no IPC serialization overhead.
* **Dedicated Worker Thread (`QThread`):** `[COMPLEXITY JUSTIFICATION]` Network share I/O (e.g., SMB/rclone FUSE latency) and multi-second LLM HTTP calls would freeze the Qt event loop if executed on the main thread. A single worker thread keeps the UI responsive and enables cooperative cancellation without introducing concurrent file processing (honoring C-06).

---

## 4. Component Responsibilities

| Component | Responsibility |
| --- | --- |
| **UI Layer (`MainWindow`, `SettingsDialog`)** | Renders folder selection, ratio selector (`5x`/`10x`/`20x`), paste input, progress bar, scrollable status/error log, Start/Cancel controls, and provider settings. Emits user intents; never performs file extraction or HTTP calls on the main thread. |
| **Config Store** | Loads, validates, and persists `config.json` in `~/.config/doccondenser/` with `0600` permissions. Supplies default provider presets (OpenRouter, OpenCode Go) and default model (`z-ai/glm-5.3-flash`). |
| **Directory Scanner** | Lists top-level entries in the chosen folder, filters strictly to FR-03 extensions, excludes self-generated files (`*.5x.md`, `*.10x.md`, `*.20x.md`, `YYYY-MM-DD-NNN.md`), and skips files whose target `<stem>.<ratio>x.md` already exists. |
| **Document Extractor** | Extracts normalized plain text from plain-text/markup files (`.txt`, `.md`, `.rst`, `.html`, `.htm`, `.tex`, `.org`, `.adoc`), office/rich formats (`.pdf` text layer, `.docx`, `.odt`, `.rtf`), and DRM-free ebooks (`.epub` reading spine order, `.fb2` body text). Strips markup when computing source visible-word counts for `.md`/`.html` inputs (`[PROPOSED DESIGN DECISION]`). |
| **Visible-Word Counter** | Converts Markdown text into rendered plain text (parsing Markdown to AST/HTML and stripping tags/syntax) and counts visible words using deterministic tokenization. |
| **Summarization Engine** | Orchestrates single-pass or staged map-reduce chunking based on input token estimate. Computes target visible-word count (`source_words / ratio`), invokes the LLM client, validates visible-word count against tolerance (±15%), and runs up to 2 corrective retries if out of bounds. |
| **LLM HTTP Client** | Sends OpenAI-compatible `POST /chat/completions` requests with bearer token auth, configurable base URL, timeouts, and transient retry handling (HTTP 429 / 5xx). |
| **Output Writer** | Generates target paths (`<stem>.<ratio>x.md` or next available `YYYY-MM-DD-NNN.md`) and writes UTF-8 Markdown safely (atomic temp-file + rename in the target directory, with safe fallback for restrictive network mounts). |
| **Batch & Paste Runners** | Execute sequential folder batches or single paste jobs on the worker thread, emit progress/log events to the UI, catch per-file exceptions without crashing the batch, and honor cancellation flags between operations. |

---

## 5. Data Model

DocCondenser is stateless across runs except for its local configuration file and the Markdown files written to the user's target folder. No relational or embedded database is required.

### 5.1 Local Configuration Schema (`~/.config/doccondenser/config.json`)

```json
{
  "schema_version": 2,
  "active_provider": "openrouter",
  "model_id": "z-ai/glm-5.3-flash",
  "last_folder": "",
  "last_ratios": [10],
  "ratio_tolerance_pct": 15,
  "max_ratio_retries": 2,
  "context_window_tokens": 32000,
  "request_timeout_sec": 300,
  "providers": {
    "openrouter": {
      "label": "OpenRouter",
      "base_url": "https://openrouter.ai/api/v1",
      "api_key": "",
      "model_id": "z-ai/glm-5.3-flash"
    },
    "opencode_go": {
      "label": "OpenCode Go",
      "base_url": "https://opencode.ai/inference/go/openai/v1",
      "api_key": "",
      "model_id": "glm-5.3-flash"
    }
  }
}

```

*Note: model IDs are **per provider** (`providers.<pid>.model_id`) — the gateways do not share a namespace. OpenRouter slugs are `vendor/model`; OpenCode Go IDs are bare. The top-level `model_id` is a mirror of the active provider's model. `opencode_go.base_url` is editable in Settings; the default is the verified Go chat-completions endpoint (https://opencode.ai/docs/console/harnesses). Configs saved by earlier versions (wrong `api.opencode.ai/v1` default, single model_id) are migrated on load.*

### 5.2 Core Domain Entities (In-Memory)

* **CompressionRatio:** Enum `{5, 10, 20}`.
* **ProviderConfig:** `id`, `label`, `base_url`, `api_key`, `model_id`.
* **SourceDocument:** `source_path`, `stem`, `extension`, `target_path`.
* **ExtractionResult:** `plain_text`, `source_visible_words`.
* **SummaryResult:** `markdown_content`, `source_visible_words`, `target_visible_words`, `actual_visible_words`, `attempts_used`, `within_tolerance`, `chunks_used`.
* **BatchItemOutcome:** `source_name`, `target_name`, `status` (`SUCCEEDED | SKIPPED | FAILED | CANCELLED`), `message`, `actual_ratio`.

### 5.3 Filesystem Naming Conventions

* **Folder Summaries:** `<stem>.<ratio>x.md` (e.g., `novel.epub` at `10x` → `novel.10x.md`).
* **Paste Summaries:** `YYYY-MM-DD-NNN.md` where `YYYY-MM-DD` is local system date and `NNN` is the lowest 3-digit zero-padded integer (`001`, `002`, …, expanding naturally to `1000` if >999/day) not already present in the target folder.
* **Self-Exclusion Patterns:**
* Any file ending with `.5x.md`, `.10x.md`, or `.20x.md` (case-insensitive).
* Any file matching `^\d{4}-\d{2}-\d{2}-\d{3,}\.md$`.



---

## 6. API & Interface Design

### 6.1 External LLM API Contract (OpenAI-Compatible)

* **Endpoint:** `POST {provider.base_url}/chat/completions`
* **Headers:**
* `Authorization: Bearer {provider.api_key}`
* `Content-Type: application/json`
* `Accept: application/json`
* `User-Agent: doccondenser/1.0` (OpenCode Go requires a self-identifying agent User-Agent, not a generic HTTP-library default)
* `x-opencode-session: ses_...` (**OpenCode Go only** — required; one stable ID per summarization run so Go can route consistently and reuse its prompt cache)


* **Request Body:**

```json
{
  "model": "z-ai/glm-5.3-flash",
  "messages": [
    { "role": "system", "content": "<condensation system prompt>" },
    { "role": "user", "content": "<document text + target visible-word budget>" }
  ],
  "temperature": 0.2,
  "reasoning_effort": "low"
}

```

* **Response Parsing:** Extract `choices[0].message.content`. Non-2xx status codes or malformed payloads raise structured client errors. A 200 with null/empty `content` (reasoning models sometimes spend the response on reasoning only; observed live on OpenRouter's `z-ai/glm-5.3-flash`) is retried once before failing the call.

### 6.2 Internal Summarization & Ratio Algorithm (Pseudocode)

```text
function summarize_text(text, ratio, config, cancel_check):
    source_words = count_visible_words(text)
    if source_words == 0: raise EmptyDocumentError
    target_words = max(10, round(source_words / ratio))

    if estimate_tokens(text) <= safe_input_budget(config.context_window_tokens):
        draft_md = call_llm_single(text, target_words)
    else:
        chunks = split_into_chunks(text, chunk_token_budget)
        partials = [call_llm_chunk(c, chunk_target) for c in chunks]  # checks cancel_check each step
        combined = join(partials)
        # Recurse if combined partials still exceed safe_input_budget
        draft_md = reduce_to_target(combined, target_words)

    best_md = draft_md
    best_delta = abs(count_visible_words(draft_md) - target_words)

    for attempt in 1..config.max_ratio_retries:
        if cancel_check(): raise CancelledError
        actual = count_visible_words(best_md)
        if within_tolerance(actual, target_words, config.ratio_tolerance_pct):
            break
        revised_md = call_llm_adjust_length(best_md, actual, target_words)
        delta = abs(count_visible_words(revised_md) - target_words)
        if delta < best_delta:
            best_md, best_delta = revised_md, delta

    return SummaryResult(best_md, source_words, target_words, ...)

```

---

## 7. Security Architecture

* **Credential Storage (Honors C-05):** API keys are stored in `~/.config/doccondenser/config.json`. On creation and every save, the application explicitly enforces POSIX permissions `0600` (`rw-------`) on the file and `0700` on `~/.config/doccondenser/`.
* **UI Secret Handling:** API key inputs in `SettingsDialog` use password-masked fields (`QLineEdit.Password`) with an optional toggle to reveal. API keys are never written to application logs or UI status output.
* **Transport Security:** All LLM API calls enforce HTTPS TLS certificate verification by default. Non-HTTPS URLs are rejected unless explicitly targeting `localhost` / `127.0.0.1` (`[PROPOSED DESIGN DECISION]`).
* **Filesystem Safety:** No shell interpolation (`subprocess` is never called for file reading or writing). Target filenames are constructed strictly inside the user-selected directory without path traversal. Archive-based document parsers (`.docx`, `.odt`, `.epub`) read member streams in memory without extracting files to disk (preventing Zip Slip).
* **Data Privacy:** Document contents are transmitted only to the user-selected LLM provider endpoint; no telemetry, analytics, or third-party logging services are included.

---

## 8. Infrastructure & Deployment

* **Target OS (Honors C-01):** Ubuntu Linux x86_64 (tested against Ubuntu 24.04 / 26.04 LTS desktop environments, X11/XCB and Wayland).
* **Packaging (Honors C-02, C-03):** Built via **PyInstaller** in `--onefile` mode (with `--windowed`) producing a single standalone ELF executable (`DocCondenser`) bundling Python, PySide6, Qt6 platform plugins, and all document-extraction libraries.
* **Desktop Integration (`[PROPOSED DESIGN DECISION]`):** Build process also emits an optional `.desktop` launcher template so the user can double-click the binary directly from a file manager or pin it to their application menu.
* **Runtime Storage:**
* Config: `~/.config/doccondenser/config.json`
* Diagnostic log (optional rolling file): `~/.local/state/doccondenser/app.log` (`[PROPOSED DESIGN DECISION]`).


* **Zero External Runtime Dependencies:** No system Python packages, no LibreOffice headless binary, no Calibre CLI, no Docker, and no background daemons required at runtime.

---

## 9. Operational Model

* **Startup:** Application loads `config.json` (creating defaults if absent) and opens `MainWindow`. If the active provider's API key is empty, the UI shows a non-blocking banner prompting the user to open Settings.
* **Folder Run Workflow:**
1. User clicks **Browse** to choose a folder (local or mounted network share) and selects `5x`, `10x`, or `20x`.
2. User clicks **Summarize Folder**. UI disables run controls, enables **Cancel**, and spawns the sequential worker.
3. Worker scans top-level files, reports total eligible vs. already-summarized (skipped) counts, and processes eligible files one by one.
4. Each file logs: `SKIPPED (exists)`, `OK (<actual_words>w / target <target_words>w)`, `OK (warning: ratio off-target)`, or `ERROR (<reason>)`.
5. Clicking **Cancel** sets a cooperative cancel flag; the worker aborts any in-flight HTTP request (via client close/timeout check) or exits immediately after the current step, leaving all already-written summaries intact.


* **Paste Workflow:**
1. User pastes text into the paste area (requires a folder to be selected) and clicks **Summarize Paste**.
2. Worker summarizes the text at the selected ratio and writes `YYYY-MM-DD-00X.md` into the selected folder, logging the created filename and achieved visible-word count.


* **Failure Modes & Recovery:**
* **Corrupt / Password-Protected / Image-Only PDF or DRM-Protected Ebook:** Logged as `ERROR` and skipped; batch continues.
* **Network Share Transient Error:** Atomic write retries once or falls back to direct write if rename is unsupported by the mount; persistent I/O errors are logged per file and skipped.
* **API 429 / 5xx:** Exponential backoff (up to 3 transport retries) before marking the file `FAILED` and continuing.
* **Invalid API Key (401/403):** Fails fast and halts the remaining batch to avoid burning requests on guaranteed auth errors (`[PROPOSED DESIGN DECISION]`).



---

## 10. Key Design Decisions

| ID | Decision | Rationale |
| --- | --- | --- |
| **DD-01** | **Visible-word counting via Markdown-to-HTML parsing + tag stripping** (`[PROPOSED DESIGN DECISION]`) | Regex stripping of Markdown fails on nested links, code fences, tables, and emphasis. Parsing Markdown with a spec-compliant library (e.g., `markdown-it-py`) and extracting text nodes guarantees accurate visible-word counts matching what a reader sees. |
| **DD-02** | **Best-effort strict tolerance = ±15%, max 2 corrective retries** (`[PROPOSED DESIGN DECISION]`) | Balances strict ratio adherence with latency and token cost on fast models (`glm-5.3-flash`). Always keeps the candidate closest to target visible words rather than discarding work on retry drift. |
| **DD-03** | **Hierarchical map-reduce chunking** | Honors FR-08 for arbitrarily large documents (including full-length `.epub`/`.pdf` books) while bounding prompt size to a configurable context budget (default 32k tokens, with 60% reserved for input chunk + overhead). |
| **DD-04** | **Pure-Python in-memory extraction for `.odt`, `.epub`, `.fb2`, `.rtf`, `.docx**` (`[PROPOSED DESIGN DECISION]`) | Avoids shelling out to external system binaries (`soffice`, `ebook-convert`, `pandoc`), preserving C-03 (fully self-contained clickable executable) and preventing Zip Slip vulnerabilities. |
| **DD-05** | **Single `QThread` sequential worker** (`[COMPLEXITY JUSTIFICATION]`) | Keeps Qt UI responsive during slow network-share I/O and LLM calls while strictly enforcing C-06 (sequential execution). |
| **DD-06** | **Stem-based output naming `<stem>.<ratio>x.md` with existence-only idempotency** | Directly implements FR-04 and FR-05. Trade-off: if `book.pdf` and `book.epub` coexist in the same folder, the first one processed creates `book.10x.md` and the second is skipped (logged clearly as already exists). |
| **DD-07** | **Plain JSON config with `0600` permissions** | Directly honors C-05 while protecting API keys from other local users on Ubuntu. |

---

## 11. Open Questions & Assumptions

### Confirmed Assumptions

1. **`[ASSUMPTION]` PDF Text Layer Only:** Scanned image-only PDFs without embedded text layers are not OCR'd; they are logged as empty/unextractable and skipped.
2. **`[ASSUMPTION]` DRM-Free Ebooks Only:** `.epub` and `.fb2` files must be DRM-free; encrypted/DRM-protected ebooks are logged as `ERROR` and skipped.
3. **`[ASSUMPTION]` Minimum Summary Floor:** Very short documents (e.g., 30 words at 20x → 1.5 words) use a minimum target floor of **10 visible words** so the LLM can still produce a coherent Markdown summary.
4. **`[ASSUMPTION]` Stem Collision Behavior:** Because output naming is `<stem>.<ratio>x.md` and idempotency is filename-existence-only, if two distinct source formats share a stem (e.g., `novel.epub` and `novel.pdf`), the first file in sorted order is summarized and the second is skipped as already summarized.
5. **`[RESOLVED 2026-12-01]` OpenCode Go Base URL:** The original assumption (`https://api.opencode.ai/v1`) was wrong. The verified Go chat-completions endpoint is `https://opencode.ai/inference/go/openai/v1` (base `https://opencode.ai/inference/go` + the OpenAI Chat Completions path; see https://opencode.ai/docs/console/harnesses). Go additionally requires a stable `x-opencode-session` header and a self-identifying User-Agent on every request. The default remains editable in Settings.
6. **`[ASSUMPTION]` Token Estimation:** Input chunking uses a conservative character-to-token heuristic (~3.5 chars/token) so no heavy tokenizer binaries need to be bundled into the PyInstaller executable.

### Constraint Verification (Cross-Check Against §2)

* **C-01 (Ubuntu only):** Honored in §§3, 7, 8 (POSIX `0600` permissions, XDG `~/.config`, Ubuntu x86_64 ELF).
* **C-02 (Python + PySide6):** Honored in §§3, 4, 8.
* **C-03 (Self-contained clickable executable):** Honored in §§8, 10 DD-04 (PyInstaller `--onefile`, pure-Python extractors, no external binaries or daemons).
* **C-04 (OpenAI-compatible `/chat/completions`):** Honored in §§4, 6.1.
* **C-05 (Local config file for secrets):** Honored in §§4, 5.1, 7 (no OS keyring).
* **C-06 (Sequential folder processing):** Honored in §§3, 4, 9 (single worker thread, 1 file at a time).
