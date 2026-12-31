# Cross-Engine Compatibility & Checkpoint State Architecture

A core architectural strength of the project is the decoupled, interoperable relationship between **`mail2mail`** (Python) and **`mail2rust`** (Rust). 

Without sharing a single line of compile-time code, both engines adhere to a unified CLI contract, shared SQLite WAL / JSON checkpoint formats, and deterministic message hashing. This allows either engine to pause, resume, hand off, or audit migrations initiated by the other.

---

## 1. Shared CLI Specification

Both engines implement standardized flags and exit behaviors:

### Standardized Exit Codes
* **`0`**: Migration completed successfully with zero unhandled errors.
* **`1`**: Fatal error (invalid input path, unrecoverable I/O failure, permission denied).
* **`130`**: Gracefully halted by user interrupt (`SIGINT` / Ctrl+C, `SIGTERM`, or interactive `q` keypress), saving current progress to the checkpoint file before terminating.

### Shared Filter & Execution Flags
| Flag | Semantic Expected Behavior |
| :--- | :--- |
| `--since <date>` / `--after <date>` | Inclusive lower timestamp bound. Parses ISO 8601 (`YYYY-MM-DD`, `YYYY-MM-DDTHH:MM:SS`), RFC 2822, or 4-digit year. Evaluated against UTC. |
| `--until <date>` / `--before <date>` | Inclusive upper timestamp bound. Date-only strings evaluate to `23:59:59.999999` UTC of that day. |
| `--include-folder <glob>` | Case-insensitive glob applied to folder hierarchy (repeatable). |
| `--exclude-folder <glob>` | Case-insensitive glob applied to folder hierarchy (repeatable). |
| `--max-pst-size <size>` | Dynamic capacity boundary (e.g. `20GB`, `500MB`, `15G`, `4g`, `1024K`, raw bytes). |
| `--state-file <path>` | Path to shared SQLite (`.sqlite`, `.db`) or JSON / JSON Lines (`.json`, `.jsonl`) checkpoint cache. |
| `--resume <path>` | Explicit checkpoint file to resume an interrupted transfer from. |
| `--dedup <mode>` | Deduplication mode: `none`, `message-id`, `sha256`, `content` (`mail2rust`) or `--dedup` (`mail2mail`). |

---

## 2. Checkpoint Serialization Contracts

### 2.1 JSON Checkpoint Format (`.json`)
Used for lightweight, human-readable state hand-off between Python and Rust:

```json
{
  "id": "chk_1712345678901",
  "timestamp": "2026-11-07T16:00:00Z",
  "source_id": "source_mailbox.mbox",
  "target_id": "destination_archive.pst",
  "migrated_message_ids": [
    "<msg001@example.org>",
    "<msg002@example.org>",
    "sha256_8f4a1b2c3d4e5f6a..."
  ],
  "folder_high_watermarks": {
    "Inbox": 14205,
    "Sent Items": 4810
  },
  "total_bytes_migrated": 1048576000,
  "total_messages_migrated": 19015,
  "status": "in_progress"
}
```

#### Cross-Engine Handoff Workflows:
* **Python → Rust:**
  1. `mail2mail` starts an export: `python mail2mail.py pst mailbox.mbox out.pst --state-file checkpoint.json`.
  2. The process is interrupted at 50,000 messages.
  3. `mail2rust` resumes the job: `mail2rust convert mailbox.mbox out.pst --resume checkpoint.json`.
  4. Rust skips the 50,000 processed IDs and streams the remaining messages without duplicates.
* **Rust → Python:**
  1. `mail2rust` runs with `--state-file checkpoint.json`.
  2. `mail2mail` resumes using `python mail2mail.py pst mailbox.mbox out.pst --resume checkpoint.json` seamlessly.

---

### 2.2 SQLite WAL High-Concurrency State Cache (`.sqlite`)
For multi-million-item migrations, in-memory arrays and JSON files can exhaust system memory. In these scenarios, both tools support SQLite with Write-Ahead Logging:

```sql
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS completed_records (
    key TEXT PRIMARY KEY,
    message_id TEXT,
    sha256 TEXT,
    source_file TEXT,
    folder TEXT,
    timestamp TEXT
);

CREATE INDEX IF NOT EXISTS idx_mid ON completed_records(message_id);
CREATE INDEX IF NOT EXISTS idx_sha ON completed_records(sha256);
```

#### Deduplication Resolution Logic:
$$\text{LookupKey} = \begin{cases} 
\text{NormalizedMessageID} & \text{if Header present and valid} \\
\text{"sha256:"} + \text{SHA256}(\text{RawMimeBytes}) & \text{if Message-ID is missing or malformed}
\end{cases}$$

---

## 3. Black-Box Test Harness Parity

To prevent regressions, the repositories share identical synthetic datasets covering edge cases:
* **Unicode & Modified UTF-7 Folders:** `&J5Yw-` (Japanese), `&AOQ-` (ä), nested sub-folders (`Inbox/Work/Projects/2026`).
* **Corrupted Boundaries:** Missing `From ` separators, malformed dates (`Date: -0000`), folded headers with mixed tabs and spaces.
* **Multipart Edge Cases:** Mixed alternative HTML/Plain, inline CID attachments, nested `.eml` attachments (`message/rfc822`), non-ASCII attachment filenames (RFC 2231 / RFC 2047).

---

## Language & CI Quality Standards

`mail2mail` follows the organization multi-language baseline in [`TitanHold/.github/docs/LANGUAGE_STANDARDS.md`](https://github.com/TitanHold/.github/blob/main/docs/LANGUAGE_STANDARDS.md) across its Python conversion engine and TypeScript web interface:

- **Python Conversion Engine (`pyproject.toml`, Python 3.10–3.13):**
  - *Enforced CI Baseline:* Runs across an `ubuntu-latest` + `windows-latest` × Python `3.10`–`3.13` matrix executing `python -m py_compile` on all modules, editable `--no-deps` installation, `python -m pytest -v` (with automatic COM/MAPI stubs when `pywin32` is unavailable), and CLI entry-point checks (`mail2mail --help`).
  - *Wave 1–3 Hardening:* Standardize `[tool.ruff]` (`ruff check` + `ruff format --check`) and `[tool.mypy]` (`strict = true`), add a deterministic `uv.lock` + **`pip-audit`** gate for Python dependencies, and expand **`hypothesis`** property-based tests for MIME, MBOX, Modified UTF-7, and checkpoint parsers.
- **TypeScript Web UI & Server (React 19, Vite 8, Express 5):**
  - *Enforced CI Baseline:* `tsconfig.json` enforces `strict: true`, `noUnusedLocals: true`, `noUnusedParameters: true`, and `noFallthroughCasesInSwitch: true`; CI runs `bun install --frozen-lockfile --ignore-scripts`, `bun audit --audit-level=high`, `tsc --noEmit` (`bun run lint`), `bun run test:ui-logic` (including Host-header and auth checks), and `vite build`.
  - *Wave 2 Hardening:* Enable `noUncheckedIndexedAccess: true` and `verbatimModuleSyntax: true` in `tsconfig.json`, and adopt **Biome** (or Oxlint + **ESLint** flat config with `typescript-eslint` `recommendedTypeChecked`) to catch floating promises, unsafe `any` flows, and React hook defects.
- **Workflow Security:**
  - Maintain full 40-character SHA-pinned GitHub Actions, minimal `permissions: contents: read`, and CodeQL (`python`, `javascript-typescript`, `actions`), and roll out **`zizmor`** (`zizmorcore/zizmor-action`) in `.github/workflows/`.
