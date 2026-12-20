# mail2mail roadmap queue

Work queue for the plan to make mail2mail's fidelity claims provable. Items are
worked one per pull request, by people or by scheduled Claude runs.

## How to pick and do an item

1. Start from the latest `main`.
   - **Repair first.** If an open pull request whose branch starts with `roadmap/`
     cannot merge cleanly into `main` (GitHub reports `mergeable: false`), fix that
     one instead of picking new work: check out its branch, merge `main` into it,
     resolve the conflicts (in `ROADMAP.md`, keep every item and every tick from
     both sides), run the full test suite, push, comment on the pull request with
     what was resolved, and stop.
2. List open pull requests. An item is **taken** if an open PR's branch starts
   with `roadmap/<ID>-`.
3. Pick the first item, top to bottom, that is unticked, not taken, not marked
   **needs corpus** or **owner**, and whose **after** items are all ticked.
4. Branch `roadmap/<ID>-<short-slug>` from `main`. Keep the change to that item
   only, under about 1,000 changed lines.
5. A behaviour change needs a test that fails before it and passes after it. A
   review item produces a report in `docs/reviews/` plus fixes only for clear,
   small, tested defects; anything bigger becomes a new item in this file.
6. Run the full test suite. Tick the item in this file in the same PR, with the
   PR number added once known.
7. Open the PR against `main`. Never push to `main`, never merge, never delete
   branches.
8. If an item cannot be finished, open no PR for partial work; add a one-line
   **blocked:** note under the item in a PR that changes only this file.

## Owner tasks (not for scheduled runs)

- [ ] O1 Turn on branch protection for `main` with CI required.
- [ ] O2 Turn on Settings, General, "Automatically delete head branches".
- [ ] O3 Build the real-world corpus (plan Phase 0) in a private repository.
- [ ] O4 Decide whether MH, MMDF and Babyl stay supported or become best effort.
- [ ] O5 Decide whether the TypeScript dashboard stays in this repository.

## Queue

### Start now

- [x] S1 RTF plain-text bodies keep hyperlink display text. `mail_rtf.py` skips
  the whole `\field` group, losing `\fldrslt` text such as "click here". Keep the
  result text, drop the instruction.
- [x] S2 Flaky Windows CI test for ETA history (clock resolution). PR #9.

### Fail loudly (plan Phase 2)

- [x] F1 Inventory every broad `except Exception` in `mail_formats.py`,
  `mail_rtf.py`, `mail2eml.py`, `mail2mbox.py` and `mail2pst.py` into
  `docs/error-handling.md`, each with a decision: handle, report, or keep with a
  reason. Code changes come in later items.
- [x] F2 `.msg` reader: a message that fails to parse is reported as FAILED in
  the audit with the error, instead of an empty message. After: F1.
- [x] F3 `.olm` reader: an XML file that fails to parse is reported in the audit
  instead of skipped silently. After: F1.
- [x] F4 Audit DEGRADED status: compare body parts, attachment count and total
  attachment bytes between each source message and its output; a mismatch is
  DEGRADED with a reason, counted separately in the summary.
- [x] F5 Exit non-zero when any message is FAILED or DEGRADED, unless
  `--allow-partial` is passed. After: F4.
- [x] F6 Warn when a source yields no messages.
- [x] F7 Damaged archives: an error part-way through a `.gz`, `.bz2`, `.xz`,
  `.zip`, `.olm` or `.tar` source is reported in the audit with how many messages
  were read, and never falls through to other format branches or the raw-bytes
  fallback. Reproduced: a truncated `.mbox.gz` saved 2 of 5 messages and a damaged
  `.zip` 1 of 5, both reported as 100% saved. See `docs/error-handling.md`.
  After: F1.
- [x] F8 Zip and `.olm` archives: a member that fails to read or decompress, or a
  nested mailbox that fails to parse, is reported instead of skipped. After: F1.
- [x] F9 PST writer: failures setting read state, flags, sent date or the target
  folder are reported as DEGRADED. After: F4.
- [x] F10 PST reader: folders, messages and attachments that fail to read are
  reported instead of skipped. After: F1.

### Review the 8 December additions (plan Phase 4)

- [x] R1 Security review of `server.ts`, `serverAuth.ts` and
  `serverJmapSecurity.ts`: what listens where, authentication, file access
  scope, credential storage.
- [x] R1a Dashboard log endpoints require authentication (optional, owner decision): `/api/jmap-logs*` and
  `/api/batch-queues*` currently need no token and return audit data (subjects,
  senders, recipients). Give the dashboard a way to authenticate, then require it.
  See `docs/reviews/R1-server-security.md`.
- [x] R1b JMAP proxy allows only read methods (`*/get`, `*/query`, `*/changes`,
  `*/queryChanges`) unless an explicit option enables writes.
- [x] R1c Run `npm run test:ui-logic` (server and `src/utils` tests) in CI.
- [x] R2 Review `mail_validate.py`: does it check against the format
  specifications or only against mail2mail's own output?
- [x] R2a `validate --source`: reconcile mbox, Maildir and EML with an independent reader
  (Python's `mailbox` / `email` packages) instead of mail2mail's own, so reader bugs do not
  cancel out. See `docs/reviews/R2-validate.md`.
- [x] R3 Review `mail_batch.py`: resume after a crash, running twice, concurrent
  runs, partial failure. See `docs/reviews/R3-batch.md`. PR #30.
- [x] R3a Batch: refuse a second `mail2mail batch` run on the same checkpoint while one
  is running (lock file), so concurrent runs cannot overwrite each other's checkpoint
  entries or targets. See `docs/reviews/R3-batch.md` finding 7. PR #31.
- [x] R3b Batch manifest validation: jobs that share a target must be ordered by
  `depends_on`, so they never write the same file at once. Finding 8. PR #32.
- [x] R3c Re-running a conversion into an existing EML directory, or an mbox with
  `--append`, writes every message again. Make re-runs and resumed jobs idempotent
  (for example skip messages already present, or refuse a non-empty target without an
  explicit option). Finding 6. PR #33.
- [x] R3d Batch interruption: forward SIGINT/SIGTERM to running child jobs and bound
  the drain wait, instead of waiting up to `timeout_sec` per job. Finding 9. PR #34.
- [x] R3e Batch partial jobs: count `partial` jobs in the summary and decide whether the
  batch exit code and `--resume` should treat them like F5 does. Finding 10. PR #35.
- [x] R4 Review `mail_csv_export.py` and `jmap_logger.py`: formula injection,
  personal data in logs, file permissions. See `docs/reviews/R4-csv-and-jmap-logging.md`.
- [x] R4a `jmap_logger._open_private_text()`: pass `os.O_NOFOLLOW` on POSIX so a
  pre-created symlink at `log_file` cannot be followed and chmod'd. See
  `docs/reviews/R4-csv-and-jmap-logging.md` finding 2.
- [x] R4b Decide how `mail_csv_export.classify_batch_task_status()` should classify
  `"partial"` batch jobs (now mapped to `"partial"` to match R3e, with `"partial"`
  added to `VALID_BATCH_STATUS_FILTERS` and the MCP `status` enum). See
  `docs/reviews/R4-csv-and-jmap-logging.md` finding 4.
- [x] R5 Review `mail_progress.py`: ETA history file growth and concurrent
  writers. See `docs/reviews/R5-progress-eta.md`.
- [x] R5a `ThroughputHistoryStore.record_run()`: add a cross-process file lock so
  concurrent CLI processes do not lose each other's updates. See
  `docs/reviews/R5-progress-eta.md` finding 1.
- [x] R5b `ThroughputHistoryStore`: cap distinct `operation_key` entries / key
  length and avoid silently overwriting history when the file exceeds
  `MAX_HISTORY_FILE_BYTES`. See `docs/reviews/R5-progress-eta.md` finding 2.
- [ ] R6 Report on the TypeScript dashboard (`src/`) to inform O5. Report only.

### Guardrails and claims (plan Phases 5 and 6)

- [ ] Z1 Weekly scheduled fuzz workflow (Hypothesis) for the mbox, `.msg`,
  `.olm` and RTF parsers; a crash or hang fails the job.
- [ ] Z2 Measure line coverage for the converter modules in CI and publish it in
  the job summary.
- [ ] C1 Set the classifier to `Development Status :: 4 - Beta`, replace
  "100% RFC compliance" and "zero data loss" in the README with what the tests
  show, and add a Known limitations section.

### Converter fixes that do not need the corpus

- [x] M1 `.msg` reader: decode 8-bit (`001E`) string properties with the
  message's code page (`PR_INTERNET_CPID`, `PR_MESSAGE_CODEPAGE`) instead of
  guessing UTF-8 then cp1252.
- [ ] M2 mbox reader: honour `Content-Length` headers in mboxcl2 files.

### Needs corpus (plan Phases 1 and 3)

- [ ] K1 Corpus runner in CI: structural comparison against manifests, round
  trips, DKIM checks, pypff read-back. **needs corpus**
- [ ] K2 `.olm` reader: settle HTML unescaping, body whitespace trimming and
  replied/forwarded flags against real exports. **needs corpus**
- [ ] K3 `.msg` reader: confirm recipient property order, S/MIME and meeting
  invites against real exports. **needs corpus**
- [ ] K4 Gmail Takeout label routing against a real export. **needs corpus**
- [ ] K5 Apple Mail `.partial.emlx` reassembly against real files. **needs corpus**
