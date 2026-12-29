# Mailbox Migration & Protocol Architecture Wiki (`mail2mail`)

> [!WARNING]
> **Status: Active Development — Not Ready for Public Use.** This project is under active pre-release development; APIs, CLI flags, schemas, and packaging may change without notice.

Welcome to the **Mailbox Migration & Protocol Architecture Wiki** for [`mail2mail`](https://github.com/TitanHold/mail2mail) (and its pure-Rust companion [`mail2rust`](https://github.com/TitanHold/mail2rust)). This knowledge base provides comprehensive technical documentation on email protocols, server-side throttling behaviors, public provider rate limits, dedicated export endpoints, forensic auditing, and internal binary specifications.

- **Repository:** <https://github.com/TitanHold/mail2mail>
- **Ecosystem Hub:** <https://guap.ca/mail2mail/> (part of the GUAP ecosystem)
- **Version & Runtime:** `mail2mail v2.3.0 | Python 3.10+ | MIT`
- **CI, Security & Releases:** Cross-platform `.github/workflows/ci.yml`, automated CodeQL static analysis (`.github/workflows/codeql.yml` covering Python, JavaScript/TypeScript, and GitHub Actions), and GUAP Policy G10 (`YYYY.MM.DD-<hash4>`) releases (`.github/workflows/release.yml`).

> **Platform Support:** Windows (`x86_64`) and Linux (`x86_64`). macOS is currently not supported for the time being.

<!-- GUAP-ALPHA-START -->
## v1 Alpha Pre-Release

- **Initial v1 Alpha Release (`2026.12.20-46e6`)**: [Mail2Mail v1 Alpha (2026.12.20-46e6)](https://github.com/TitanHold/mail2mail/releases/tag/2026.12.20-46e6) *(Windows `x86_64` and Linux `x86_64`; macOS not currently supported)*.
<!-- GUAP-ALPHA-END -->

---

## 📚 Table of Contents

### 1. Provider Restrictions & Endpoints
* **[IMAP Rate Limits & Provider Quotas](IMAP-Rate-Limits-and-Provider-Quotas)**: Exhaustive reference of concurrent socket caps, bandwidth limits, daily quotas, and error signatures across Google, Microsoft, Yahoo, Apple, Zoho, Fastmail, and Proton.
* **[Yahoo & Rogers Export Endpoints](Yahoo-and-Rogers-Export-Endpoints)**: Deep dive into Yahoo Mail and Rogers Yahoo Mail, the 10,000-message per folder IMAP restriction, and how to use the dedicated `export.imap.mail.yahoo.com` endpoint.
* **[OAuth2 & App-Specific Passwords](OAuth2-and-App-Specific-Passwords)**: Authentication requirements, token exchange, and generation of App Passwords for legacy IMAP access post-Basic Auth deprecation.

### 2. Modern Protocols & Alternative Pathways
* **[Alternative Export Pathways](Alternative-Export-Pathways)**: Bypassing IMAP bottlenecks completely via modern APIs (JMAP, Microsoft Graph, Gmail REST), official bulk archives (Google Takeout, Apple Privacy, Yahoo Privacy), and local client caches (`.ost`, `.emlx`).
* **[JMAP Protocol Specification](JMAP-Protocol-Specification)**: Overview of RFC 8620 (JMAP Core) and RFC 8621 (JMAP Mail) and why JMAP is vastly superior to IMAP for high-volume exports.
* **[Model Context Protocol (MCP)](Model-Context-Protocol-MCP)**: Policy-gated JSON-RPC 2.0 `stdio` MCP tool server (`mail2mcp.py`, `8` total tools: `4` read-only + `4` mutating, default `ReadOnlyOnly` `-32003`, stdlib schema validation, and `guap/rollback` output cleanup) for Claude Desktop, Cursor, and Google Antigravity.

### 3. Internals & Client Tuning
* **[Migration Best Practices & Tuning](Migration-Best-Practices-and-Tuning)**: Algorithmic mitigation strategies, adaptive exponential backoff, concurrency clamping, UID range paging, and non-destructive inspection (`BODY.PEEK[]`).
* **[Cross-Engine Compatibility & Checkpoints](Cross-Engine-Compatibility-and-Checkpoints)**: The decoupled interoperability contract, JSON checkpoints, SQLite WAL state cache, and test harness parity between Python and Rust.

### 4. Binary Specifications & Format Internals
* **[MAPI & CFBF Binary Specifications](MAPI-and-CFBF-Binary-Specifications)**: Microsoft Compound File Binary Format ([MS-CFB]), Outlook `.msg` ([MS-OXMSG]), and MAPI property tag specifications without requiring Windows DLLs.
* **[PST Internals & Capacity Splitting](PST-Internals-and-Capacity-Splitting)**: Unicode vs ANSI PST architecture, overcoming Outlook's 50 GB administrative ceiling, and dynamic volume auto-splitting (`--max-pst-size`).
* **[Mac Mail Formats (EMLX & OLM)](Mac-Mail-Formats-EMLX-and-OLM)**: Structural analysis and extraction of Apple Mail `.emlx` (length prefix + MIME + XML plist trailer) and Outlook for Mac `.olm` ZIP archives.
* **[Mailbox Format Conversion Matrix](Mailbox-Format-Conversion-Matrix)**: Direct conversion matrix, property mappings, and multi-mailbox merging across PST, OST, MBOX, EML, EMLX, MSG, Maildir, and JMAP.
* **[Forensic Auditing & Chain of Custody](Forensic-Auditing-and-Chain-of-Custody)**: Cryptographic SHA-256 verification manifests, tamper-evident audit logs (`--audit-log`), and RFC 5322 normalization.

---

## ⚡ Quick Reference: Provider Limits at a Glance

| Provider | Standard IMAP Host | Concurrency Limit | Daily / Folder Quota | Dedicated Export / Alternative Pathway |
| :--- | :--- | :--- | :--- | :--- |
| **Google Gmail** | `imap.gmail.com:993` | 15 sockets | **2.5 GB / day** download limit | **Google Takeout** (`takeout.google.com`) or **Gmail REST API** |
| **Microsoft 365** | `outlook.office365.com:993` | ~20 sockets / mailbox | Dynamic throttling (~15–20 GB/day) | **Microsoft Graph API** or **Desktop Outlook `.ost` cache** |
| **Yahoo / Rogers** | `imap.mail.yahoo.com:993` | **5 sockets** | **10,000 messages / folder** ceiling | **`export.imap.mail.yahoo.com:993`** (concurrency=1) |
| **Apple iCloud** | `imap.mail.me.com:993` | ~2 sockets safely | Heuristic bandwidth throttle | **Apple Privacy Export** or **macOS `~/Library/Mail/V10/` (`.emlx`)** |
| **Fastmail** | `imap.fastmail.com:993` | Adaptive | 500 logins / 10 minutes | **JMAP API** (`https://api.fastmail.com/jmap/api/`) |
| **Proton Mail** | `127.0.0.1:1143` *(Bridge)* | Unlimited (local) | Local GPG decryption CPU bound | **Proton Mail Export Tool** or Local Bridge with concurrency <= 4 |
