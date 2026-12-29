# Model Context Protocol (MCP) Guide for `mail2mail`

The **Model Context Protocol (MCP)** enables AI agents (Claude Desktop, Cursor, Google Antigravity, Windsurf, AutoGPT) to use `mail2mail` as a native local tool server over standard JSON-RPC 2.0 `stdio` (**8 total tools: `4` read-only + `4` mutating**), advertising `capabilities.experimental.guapRollback = true` in `initialize`.

---

## 1. Policy Modes, Stdlib Schema Validation & Error Precedence

- **`ReadOnlyOnly` (Default):** All **4 read-only tools** (`mail2mail_info`, `mail2mail_sniff`, `mail2mail_audit` without `output_csv`, `mail2mail_validate`) execute freely. Disk-writing tools (`mail2mail_convert`, `mail2mail_split`, `mail2mail_batch`, `mail2mail_export_csv`, and `mail2mail_audit` when `output_csv` is specified) fail closed with **JSON-RPC error `-32003` (`SAFETY REFUSAL`)**.
- **`--dry-run-only` (`DryRunOnly`):** Permits `dry_run: true` previews of disk-writing tools while denying all live disk writes (`-32003`). Takes fail-safer precedence over `--allow-mutating`.
- **`--allow-mutating` (`AllowMutating`):** Permits disk-writing operations only when the caller explicitly passes `confirm_destructive: true` (otherwise returns `-32003`).
- **Policy-First Stdlib Schema Validation (`-32003` before `-32602`):** `mail2mcp.py` implements a zero-dependency Python stdlib JSON Schema validator (`_validate_against_schema`) supporting `type` (including type unions, rejecting `bool` as `int`/`number` and non-finite floats), `enum`, `minimum`/`maximum`, `minLength`/`maxLength`, `minItems`/`maxItems`, `items`, `required`, `properties`, and `additionalProperties`. `_enforce_policy` (`-32003`) runs **before** `_validate_against_schema` (`-32602`), and `mail2mail_split` aligns its schema with `"minimum": 1` on `max_volume_mb`.

---

## 2. Exposed Tools (8 Total: 4 Read-Only + 4 Mutating)

| Tool Name | Mode | Description | Key Inputs | Notes |
| :--- | :---: | :--- | :--- | :--- |
| **`mail2mail_info`** | Read-Only | Inspects Python version, OS platform, Outlook COM availability, and supported formats. | *(None)* | Returns whether local Outlook MAPI PST creation is supported. |
| **`mail2mail_sniff`** | Read-Only | Classifies mailbox formats and magic bytes across 15+ formats. | `path` | Fast in-process detection of files and directory hierarchies. |
| **`mail2mail_validate`** | Read-Only | Structural validation of PST/MBOX/EML/EMLX/MSG/Maildir containers without writing to disk. | `path` | Non-destructive integrity verification. |
| **`mail2mail_audit`** | Read-Only *(CSV flag gated)* | Calculates SHA-256 Merkle root, applies Bates numbering, and optionally exports a CSV manifest. | `path`, `output_csv`, `case_number`, `examiner`, `bates_prefix`, `dry_run`, `confirm_destructive` | Tamper-evident forensic chain of custody; writing `output_csv` requires `--allow-mutating` + `confirm_destructive: true` and emits `rollback_snapshot`. |
| **`mail2mail_convert`** | **`[MUT]`** | Converts between EML, MBOX, and PST with optional deduplication, date filtering, and audit log generation. | `source`, `destination`, `target_format`, `dedup`, `since`, `until`, `audit_log`, `dry_run`, `confirm_destructive` | Blocked (`-32003`) under `ReadOnlyOnly`; requires `--allow-mutating` + `confirm_destructive: true`; emits `rollback_snapshot`. |
| **`mail2mail_split`** | **`[MUT]`** | Splits large mailboxes into volumes by size or year. | `source`, `destination_dir`, `max_volume_mb` (`>= 1`), `split_by`, `target_format`, `dry_run`, `confirm_destructive` | Blocked (`-32003`) under `ReadOnlyOnly`; requires `--allow-mutating` + `confirm_destructive: true`; emits `rollback_snapshot`. |
| **`mail2mail_batch`** | **`[MUT]`** | Executes multi-source batch mailbox conversions with consolidated manifest reporting. | `jobs`, `destination_dir`, `dry_run`, `confirm_destructive` | Blocked (`-32003`) under `ReadOnlyOnly`; requires `--allow-mutating` + `confirm_destructive: true`. |
| **`mail2mail_export_csv`** | **`[MUT]`** | Exports structured message metadata / custody inventories to RFC-4180 CSV. | `source`, `output_csv`, `dry_run`, `confirm_destructive` | Blocked (`-32003`) under `ReadOnlyOnly`; requires `--allow-mutating` + `confirm_destructive: true`. |

---

## 3. Compensating Rollback (`guap/rollback` & `rollback_snapshot`)

`mail2mcp.py` advertises `capabilities.experimental.guapRollback = true` and exposes the JSON-RPC `guap/rollback` method (`params: { "snapshot": ..., "dry_run"?: bool, "confirm_destructive"?: bool }`), enforcing the same `ReadOnlyOnly` / `DryRunOnly` / `AllowMutating` policy matrix:

| Tool | `rollback_snapshot` Behavior | Compensating Restore (`guap/rollback`) |
| :--- | :--- | :--- |
| **`mail2mail_convert`** | Captures `destination` pre-existence and optional `audit_log` up to `4 MiB` (`_MAX_INLINE_BACKUP_BYTES`); restorable when `destination` did not exist prior | Removes newly converted output file/dir, restores or removes `audit_log`, and prunes empty newly created parent dir |
| **`mail2mail_split`** | Captures `preexisting_entries` and `created_entries` inside `destination_dir` | Removes newly created split files/subdirs (`created_entries`) and removes empty newly created `destination_dir` |
| **`mail2mail_audit`** (`output_csv`) | Captures `csv_existed` and prior CSV text up to `4 MiB` | Restores prior CSV contents or removes created CSV and empty newly created parent dir |
| **`mail2mail_batch`** | Captures enabled job target pre-existence from `manifest_path` and records newly created job outputs in `created_targets` (`restorable` when non-empty; metadata-only on `dry_run` previews) | Removes newly created `created_targets` via `_safe_remove_no_symlink` (does not restore overwritten targets or remove checkpoint/report files) |
| **`mail2mail_export_csv`** | Captures `csv_existed` and prior CSV text up to `4 MiB` on live runs (metadata-only on `dry_run` previews) | Restores prior CSV contents or removes created CSV and empty newly created parent dir |

---

## 4. Server Execution

```bash
# Launch stdio JSON-RPC server (default: ReadOnlyOnly; -32003 on disk writes)
mail2mail mcp
python -m mail2mcp

# Preview-only mode (allows dry_run=true previews; blocks live disk writes with -32003)
python mail2mcp.py --dry-run-only

# Enable disk-writing tools (requires confirm_destructive=true per mutating call)
python mail2mcp.py --allow-mutating

# Print JSON schemas
mail2mail mcp --tools
```

---

## 5. Configuration for Agents

### Claude Desktop (`claude_desktop_config.json`)
```json
{
  "mcpServers": {
    "mail2mail": {
      "command": "python",
      "args": ["-m", "mail2mcp"]
    }
  }
}
```

### Cursor (`.cursor/mcp.json`)
```json
{
  "mcpServers": {
    "mail2mail": {
      "command": "mail2mcp"
    }
  }
}
```

---

## 6. Platform Note: PST Generation
* In `mail2mail`, PST generation requires Windows Microsoft Outlook (`pywin32` COM).
* For headless Linux servers or environments without Microsoft Outlook, use our companion pure-Rust tool [**`mail2rust`**](https://github.com/TitanHold/mail2rust), which parses and builds 64-bit Unicode MS-PST binary containers natively across all operating systems.
