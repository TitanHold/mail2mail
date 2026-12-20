# R4: Review of `mail_csv_export.py` and `jmap_logger.py`

Scope: `mail_csv_export.py` (748 lines) and `jmap_logger.py` (776 lines), plus the shared
helpers in `mail_io_utils.py` (`csv_formula_safe_str`, `atomic_write_json`) and the JMAP
call sites in `mail2jmap.py`. Roadmap questions: formula injection, personal data in logs,
and file permissions (plus encoding and error handling).

Note: commit `00856aa` already hardened `jmap_logger.py` to open telemetry `.jsonl` files
with owner-only `0o600` permissions on POSIX via `_open_private_text()` (`os.open(..., 0o600)`
followed by `os.fchmod(fd, 0o600)`).

## Summary

| ID | Finding | Severity | Status |
| --- | --- | --- | --- |
| 1 | `log_session_discovery`, `log_api_call`, and `log_sync_start` read `self._secrets` outside `self._lock` when calling `sanitize_url()` | Medium | Fixed here |
| 2 | `_open_private_text()` in `jmap_logger.py` does not pass `os.O_NOFOLLOW` on POSIX | Low | Fixed (R4a) |
| 3 | Redaction covers `Bearer` tokens, URL userinfo, sensitive query keys, and registered secrets, not `Basic`/`Cookie` headers in raw error strings or URL-encoded secrets under non-sensitive query keys | Low | Open (note) |
| 4 | `mail_csv_export.classify_batch_task_status()` buckets `"partial"` (from R3e) into `"running"` | Low | Fixed (R4b) |
| 5 | `mail_csv_export.py` reads entire logs with `fp.readlines()` and `errors="replace"`, whereas `jmap_logger.load_jmap_log()` uses strict UTF-8; `export_batch_queue_to_csv()` does not wrap `UnicodeDecodeError`; `--since`/`--until` silently drop malformed timestamps | Low | Open (note) |
| 6 | `jmap_logger.py` retains all latency samples and `_reconciliation_errors` in memory without a bound | Low | Open (note) |
| 7 | `mail_io_utils._PLAIN_NUMBER_RE` ends with `$` rather than `\Z`, matching `"-1\n"` as a plain number | Low | Open (note) |
| 8 | `json.dumps` calls in `mail_csv_export.py` leave `allow_nan=True` (default) for nested structures | Low | Open (note) |

## Formula injection (`mail_csv_export.py`)

`sanitize_csv_cell()` delegates to `mail_io_utils.csv_formula_safe_str(text, allow_plain_numbers=True)`.
It prefixes cells with `'` when they begin with `=`, `+`, `-`, `@`, `\t`, or `\r`, or when
ASCII or fullwidth formula triggers (`\uff1d`, `\uff0b`, `\uff0d`, `\uff20`) appear after
leading whitespace (`" \t\r\n\v\f\ufeff"`). Plain negative numbers (`-42`, `-3.14`) are
intentionally left unquoted.

Every exported cell—including serialized `details_json`, `raw_json`, and `options_json`—is
passed through `sanitize_csv_cell()` inside `_write_csv_rows()` (lines 175 and 192). Column
headers are hardcoded tuples/names.

## Personal data and secrets in logs (`jmap_logger.py`, `mail2jmap.py`)

- **Redacted before write:** URL userinfo (`user:pass@`), sensitive query keys (`token`,
  `access_token`, `auth`, `authorization`, `key`, `api_key`, `apikey`, `secret`, `password`,
  `passwd`), `Bearer <token>` (case-insensitive), and registered secret strings of length
  `>= 4` across strings, lists, tuples, and dicts (`_redact_obj`).
- **Not logged by `mail2jmap.py`:** message bodies, subjects, and `From`/`To`/`Cc` headers.
- **Potentially sensitive metadata logged:** `account_id` (opaque on Fastmail, email-like on
  some servers), `mailbox_name` (folder/label names), `filename` (attachment filenames),
  `email_id`/`blob_id`, sanitized `session_url`/`url`, local `output`/`checkpoint_file` paths
  (which may contain usernames), and raw server error strings.

## File permissions and atomic writes

- `jmap_logger.py` log files (`self.log_file`): opened with `_open_private_text()` (`0o600` on
  POSIX via `os.open` + `os.fchmod`, tightened even when appending to an existing file).
- `jmap_logger.py` summary files (`self.summary_file`): written via
  `mail_io_utils.atomic_write_json()` (`tempfile.mkstemp` `0o600` on POSIX + `flush` + `fsync`
  + `os.replace`).
- `mail_csv_export.py` CSV files: written via `tempfile.mkstemp` (`0o600` on POSIX) + `flush`
  + `fsync` + `os.replace`, which atomically replaces a symlink rather than following it.

## 1. Unlocked `self._secrets` read in `sanitize_url()` calls (Medium, fixed)

`log_session_discovery()` (line 333), `log_api_call()` (line 372), and `log_sync_start()`
(line 439) passed `self._secrets` directly to `sanitize_url()` without holding `self._lock`.
If another thread calls `register_secret()` concurrently while iterating `secrets` in
`redact_text()`, Python raises `RuntimeError: Set changed size during iteration`.

Fix: added `JmapOperationLogger._secrets_snapshot()` (copies `self._secrets` under
`self._lock`) and called it at all three `sanitize_url()` call sites. Covered by a
concurrent thread test in `tests/test_jmap_logger.py`.

## Follow-up items

- **R4a (Fixed):** `jmap_logger._open_private_text()` now passes `os.O_NOFOLLOW` (when
  available on POSIX) so a pre-created symlink cannot be followed or chmod'd. Covered by a
  POSIX symlink-refusal test in `tests/test_jmap_logger.py`.
- **R4b (Fixed):** `mail_csv_export.classify_batch_task_status()` now maps `"partial"` to
  `"partial"` (matching R3e), and `"partial"` is included in `VALID_BATCH_STATUS_FILTERS`
  and the `mail2mail_export_csv` schema enum. Covered in `tests/test_csv_export.py`.
