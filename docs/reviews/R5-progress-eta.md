# R5: Review of `mail_progress.py`

Scope: `mail_progress.py` (1,687 lines), focused on `ThroughputHistoryStore` (lines 296-535)
and `estimate_workload()` (lines 147-231). Roadmap questions: ETA history file growth and
concurrent writers (plus atomic write hygiene and NTFS safety).

## Summary

| ID | Finding | Severity | Status |
| --- | --- | --- | --- |
| 1 | `record_run()` has no cross-process file lock; concurrent CLI processes can lose each other's updates | Medium | Fixed (R5a) |
| 2 | No cap on distinct `operation_key` entries or key length; exceeding `MAX_HISTORY_FILE_BYTES` (2 MiB) leaves stale/empty state that overwrites the file on next save | Medium | Fixed (R5b) |
| 3 | `_save_locked()` calls `f.flush()` without `os.fsync(f.fileno())` | Low | Fixed (R5b) |
| 4 | `_save_locked()` wraps `parent` with `win_long_path()` for `os.makedirs()`, but passes raw paths to `tempfile.mkstemp()` and `os.replace()`; transient Windows `PermissionError` is silently dropped | Low | Fixed (R5b: `win_long_path`; best-effort swallow kept) |
| 5 | `_load_locked()` accepts arbitrarily long `recent_samples` lists and silently ignores parse/IO errors | Low | Fixed (R5b: trims samples; refuses overwrite on error) |
| 6 | `_save_locked()` opens temp files without `newline="\n"`, writing CRLF on Windows | Low | Fixed (R5b) |

## What works well

- **Per-operation sample cap:** `recent_samples` is trimmed to `MAX_HISTORY_SAMPLES_PER_OP = 30`
  on every `record_run()` (lines 52, 528-529). For the fixed built-in set of operation keys
  (`eml`, `mbox`, `pst`, `jmap`, `batch:*`), total file size stabilizes at a few KiB.
- **Single-process thread safety:** `self._lock` (`threading.Lock`) serializes threads safely,
  and `record_run()` reloads from disk before merging (lines 463-466).
- **Atomic file replacement & permissions:** `_save_locked()` writes to a temp file created by
  `tempfile.mkstemp(prefix=".m2m_eta_", suffix=".tmp", dir=...)` (`0o600` on POSIX) and swaps
  it in via `os.replace()`, cleaning up the temp file on failure. Tears/partial JSON cannot
  occur on normal crash.
- **NTFS safety:** The store path (`~/.mail2mail/throughput_history.json`) and temp file names
  (`.m2m_eta_*.tmp`) contain no Windows-forbidden characters or reserved device names.
  Compound keys such as `"batch:eml"` are stored strictly as JSON dictionary keys and never
  used as filenames.
- **Workload estimation bounds:** `estimate_workload()` stops walking directories after
  `_MAX_ESTIMATE_WALK_FILES = 250_000` files and inspects `.olm`/ZIP central directories via
  `zf.namelist()` without decompressing member payloads.
- **Clock resolution:** Uses `time.perf_counter` (addressing S2 on Windows pre-3.13).

## 1. Concurrent writers across processes (Medium, R5a)

Within one process, `self._lock` prevents lost updates (tested by
`test_thread_safe_concurrent_recording`). Across separate processes—for example, parallel
workers spawned by `mail_batch.py` or two simultaneous CLI conversions—`record_run()` does an
unlocked read (`_load_locked()`), merges in memory, and replaces the file (`_save_locked()`).
If process B loads before process A calls `os.replace()`, process B's subsequent replace
silently discards process A's update. `os.replace()` guarantees valid JSON, not merge
atomicity.

## 2. Unbounded profile count and 2 MiB cutoff behavior (Medium, R5b)

`MAX_HISTORY_SAMPLES_PER_OP` bounds samples per key, and `MAX_HISTORY_FILE_BYTES` (2 MiB)
guards reads (lines 351-352), but `self._profiles` has no maximum number of keys, no key
length limit, and no serialized size check in `_save_locked()`. If dynamic keys push the file
past 2 MiB:

1. `_load_locked()` returns immediately without loading or resetting `self._profiles`
   (leaving `{}` in a fresh process, or stale entries in a long-lived process).
2. The next `record_run()` silently overwrites the >2 MiB file with only that in-memory
   state, discarding prior history.

## 3. Minor atomic-write and Windows hygiene notes (Low)

- Adding `os.fsync(f.fileno())` before `os.replace()` would match
  `mail_io_utils.atomic_write_json()`.
- Wrapping `parent`, `tmp_path`, and `self.path` with `win_long_path()` in `_save_locked()`
  and specifying `newline="\n"` keeps long Windows paths and line endings consistent.
- `_load_locked()` should also slice `recent_samples[-MAX_HISTORY_SAMPLES_PER_OP:]` when
  reading hand-edited files.
