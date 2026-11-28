# Model Context Protocol (MCP) Guide for `mail2mail`

The **Model Context Protocol (MCP)** enables AI agents (Claude Desktop, Cursor, Google Antigravity, Windsurf, AutoGPT) to use `mail2mail` as a native local tool server over standard JSON-RPC 2.0 `stdio` (**5 total tools: `3` read-only + `2` mutating**).

---

## 1. Policy Modes & `-32003` Safety Gating

- **`ReadOnlyOnly` (Default):** All **3 read-only tools** execute freely. Disk-writing tools (`mail2mail_convert`, `mail2mail_split`) and `mail2mail_audit` when `output_csv` is specified fail closed with **JSON-RPC error `-32003` (`SAFETY REFUSAL`)**.
- **`--dry-run-only` (`DryRunOnly`):** Permits `dry_run: true` previews of disk-writing tools while denying all live disk writes (`-32003`). Takes fail-safer precedence over `--allow-mutating`.
- **`--allow-mutating` (`AllowMutating`):** Permits disk-writing operations only when the caller explicitly passes `confirm_destructive: true` (otherwise returns `-32003`).

---

## 2. Exposed Tools (5 Total: 3 Read-Only + 2 Mutating)

| Tool Name | Mode | Description | Key Inputs | Notes |
| :--- | :---: | :--- | :--- | :--- |
| **`mail2mail_info`** | Read-Only | Inspects Python version, OS platform, Outlook COM availability, and supported formats. | *(None)* | Returns whether local Outlook MAPI PST creation is supported. |
| **`mail2mail_sniff`** | Read-Only | Classifies mailbox formats and magic bytes across 15+ formats. | `path` | Fast in-process detection of files and directory hierarchies. |
| **`mail2mail_audit`** | Read-Only *(CSV flag gated)* | Calculates SHA-256 Merkle root, applies Bates numbering, and optionally exports a CSV manifest. | `path`, `output_csv`, `case_number`, `examiner`, `bates_prefix`, `dry_run`, `confirm_destructive` | Tamper-evident forensic chain of custody; writing `output_csv` requires `--allow-mutating` + `confirm_destructive: true`. |
| **`mail2mail_convert`** | **`[MUT]`** | Converts between EML, MBOX, and PST with optional deduplication, date filtering, and audit log generation. | `source`, `destination`, `target_format`, `dedup`, `since`, `until`, `audit_log`, `dry_run`, `confirm_destructive` | Blocked (`-32003`) under `ReadOnlyOnly`; requires `--allow-mutating` + `confirm_destructive: true`. |
| **`mail2mail_split`** | **`[MUT]`** | Splits large mailboxes into volumes by size or year. | `source`, `destination_dir`, `max_volume_mb`, `split_by`, `target_format`, `dry_run`, `confirm_destructive` | Blocked (`-32003`) under `ReadOnlyOnly`; requires `--allow-mutating` + `confirm_destructive: true`. |

---

## 3. Server Execution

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

## 3. Configuration for Agents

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

## 4. Platform Note: PST Generation
* In `mail2mail`, PST generation requires Windows Microsoft Outlook (`pywin32` COM).
* For headless Linux/macOS servers or environments without Microsoft Outlook, use our companion pure-Rust tool [**`mail2rust`**](https://github.com/adpaolucci/mail2rust), which parses and builds 64-bit Unicode MS-PST binary containers natively across all operating systems.
