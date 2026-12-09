# R2: Review of `mail_validate.py`

Scope: `mail_validate.py` (1,729 lines) as of `main` at `6645a76` (8 December 2026). The
question from the plan: does `validate` check output against the format specifications,
or only against mail2mail's own assumptions? Method: read the code, then ran `validate`
on conversions with known problems.

## Summary

| ID | Finding | Severity | Status |
| --- | --- | --- | --- |
| 1 | Source reconciliation ignored source items the readers could not read | High | Fixed here |
| 2 | Messages sharing a Message-ID (or sender, subject and date) could be lost without notice | Medium | Fixed here (warning) |
| 3 | Reconciliation and mbox framing use mail2mail's own readers, so a reader bug cancels out | Medium | R2a |

Not reviewed in depth: the per-format structural checks (`_validate_pst_file`,
`_validate_msg_file`, `_validate_olm_file` and the others) and the RFC 5322 header rules
in `validate_rfc5322_message`. They read as reasonable spot checks; whether each matches its
specification was not verified line by line.

## 1. Unreadable source items were invisible (High, fixed)

`_reconcile_with_source` read the source with `iter_mail_records()` without
`include_errors`, so an item the readers could not read (F2, F3, F7, F8, F10) never
entered the comparison.

Observed: a source folder with one good `.eml` and one corrupt `.msg`. The converter
reported `Scanned 2, Saved 1, Failed 1`; `validate out --source src` reported
`source=1, target=1, missing=0` and passed.

Fix: the source is read with `include_errors=True`; unreadable items raise
`RECONCILE_SOURCE_UNREADABLE` (an error) and fail the reconciliation check. Same case now:
`INVALID`, exit code 1, naming `broken.msg` and the reason.

## 2. Lost copies of a shared identity (Medium, fixed as a warning)

Messages are matched by Message-ID, else by a hash of sender, subject and date, and only the
first message per key was compared. Two different messages with the same key (a corrected
re-send, automated alerts) collapse into one, and the totals were never compared.

Observed: an mbox with two invoices sharing `<same@x>` (amounts 100 and 150), converted
with `--dedup message-id`. `validate` reported `source=2, target=1, missing=0` and passed.

Fix: when fewer messages share a key in the target than in the source,
`RECONCILE_FEWER_COPIES` is raised as a **warning**, since deduplication removes such copies
on purpose. The counts are added to the summary line and the JSON report. A content
comparison would make this an error only for real loss, but output that Outlook rebuilds
(PST) never matches byte for byte, so it is left for R2a.

## 3. The validator shares the converter's readers (Medium, R2a)

- Source reconciliation reads both source and target with `mail_formats.iter_mail_records`.
  A reader that drops something drops it on both sides. The `.olm` attachment bug fixed in
  #6 would have passed reconciliation: zero attachments in, zero out.
- mbox framing in `_validate_mbox_file` uses `mail_formats.is_mbox_from_line`, the same
  separator check as the reader. Before #4, a body line such as "From 2019 through 2024"
  would have been treated as a message boundary by both.

Recommendation (R2a): reconcile with an independent reader where one exists: Python's
standard `mailbox` and `email` packages for mbox, Maildir and EML. For formats without one
(`.msg`, `.olm`, PST), rely on the real-world corpus (Phase 0).

## Test results

- New `tests/test_validate_reconciliation.py` (3 tests): the unreadable-source and
  fewer-copies cases fail on `main`; the clean conversion passes on both.
- Full suite: 285 passed, 7 skipped.
