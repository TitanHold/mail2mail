#!/usr/bin/env python3
"""
tests/test_idempotent_reruns.py — ROADMAP R3c: running a conversion again into the same
EML directory, or appending to the same mbox, must not write the messages a second time.
See docs/reviews/R3-batch.md finding 6.
"""

from __future__ import annotations

import csv
import gzip
import mailbox
import os
import shutil
import tempfile
import unittest
from email.message import EmailMessage

import tests  # noqa: F401
import mail2eml
import mail2mbox
from mail_audit import AuditLogger

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE_MBOX = os.path.join(PROJECT_ROOT, "samples", "mbox", "sample_mailbox.mbox")


def _message(n: int, mid: bool = True) -> bytes:
    msg = EmailMessage()
    msg["From"] = f"sender{n}@example.com"
    msg["To"] = "rcpt@example.com"
    msg["Subject"] = f"message {n}"
    msg["Date"] = f"Mon, 0{n % 9 + 1} Jun 2026 10:00:00 +0000"
    if mid:
        msg["Message-ID"] = f"<m{n}@example.com>"
    msg.set_content(f"Body of message {n}\nFrom a line that needs escaping\n")
    return msg.as_bytes()


def _write_mbox(path: str, raws) -> None:
    box = mailbox.mbox(path, create=True)
    try:
        for raw in raws:
            box.add(raw)
        box.flush()
    finally:
        box.close()


def _eml_files(root: str):
    found = []
    for dirpath, _dirs, files in os.walk(root):
        found.extend(os.path.join(dirpath, f) for f in files if f.endswith(".eml"))
    return sorted(found)


def _mbox_count(path: str) -> int:
    if path.endswith(".gz"):
        plain = path[:-3]
        with gzip.open(path, "rb") as src, open(plain, "wb") as dst:
            shutil.copyfileobj(src, dst)
        path = plain
    box = mailbox.mbox(path, create=False)
    try:
        return len(box)
    finally:
        box.close()


class EmlRerunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = os.path.join(self.tmp, "eml")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, src, **kw):
        return mail2eml.export_to_eml(src, self.out, show_progress=False, use_eta_history=False, **kw)

    def test_subject_naming_rerun_writes_nothing_new(self):
        exported1, _, _, _ = self._run(SAMPLE_MBOX)
        first = _eml_files(self.out)
        self.assertGreater(exported1, 0)
        exported2, skipped2, _, _ = self._run(SAMPLE_MBOX)
        self.assertEqual(_eml_files(self.out), first)
        self.assertEqual(exported2, 0)
        self.assertEqual(skipped2, exported1)

    def test_index_naming_rerun_writes_nothing_new(self):
        self._run(SAMPLE_MBOX, naming="index")
        first = _eml_files(self.out)
        self._run(SAMPLE_MBOX, naming="index")
        self.assertEqual(_eml_files(self.out), first)

    def test_identical_messages_in_source_are_all_kept_and_restored(self):
        src = os.path.join(self.tmp, "dups.mbox")
        _write_mbox(src, [_message(1), _message(1), _message(2)])
        exported1, _, _, _ = self._run(src, layout="flat")
        self.assertEqual(exported1, 3)
        # Simulate a run that crashed after writing only some messages.
        files = _eml_files(self.out)
        dup_files = [f for f in files if os.path.basename(f).startswith("message 1__")]
        self.assertEqual(len(dup_files), 2)
        os.remove(dup_files[1])
        exported2, _, _, _ = self._run(src, layout="flat")
        self.assertEqual(exported2, 1, "the one missing copy must be written again")
        self.assertEqual(len(_eml_files(self.out)), 3)

    def test_new_messages_are_still_written(self):
        src = os.path.join(self.tmp, "grow.mbox")
        _write_mbox(src, [_message(1), _message(2)])
        self._run(src, layout="flat")
        _write_mbox(src, [_message(3)])  # mailbox.mbox appends
        exported2, _, _, _ = self._run(src, layout="flat")
        self.assertEqual(exported2, 1)
        self.assertEqual(len(_eml_files(self.out)), 3)

    def test_rerun_is_audited_as_already_present(self):
        src = os.path.join(self.tmp, "one.mbox")
        _write_mbox(src, [_message(1)])
        self._run(src, layout="flat")
        audit = os.path.join(self.tmp, "audit.csv")
        logger = AuditLogger(audit_log_path=audit, quiet=True)
        try:
            self._run(src, layout="flat", logger=logger)
        finally:
            logger.close()
        with open(audit, newline="", encoding="utf-8") as f:
            rows = [r for r in csv.DictReader(f) if r.get("status", "").startswith("SKIPPED")]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "SKIPPED_DUPLICATE")
        self.assertIn("already present", rows[0]["notes"])
        self.assertTrue(rows[0]["target_location"].endswith(".eml"))


class MboxAppendRerunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, src, target, **kw):
        return mail2mbox.export_to_mbox(
            src, target, single_file_mode=True, overwrite=False,
            show_progress=False, use_eta_history=False, **kw,
        )

    def test_append_rerun_writes_nothing_new(self):
        target = os.path.join(self.tmp, "out.mbox")
        written1, _ = self._run(SAMPLE_MBOX, target)
        count1 = _mbox_count(target)
        self.assertEqual(count1, written1)
        written2, skipped2 = self._run(SAMPLE_MBOX, target)
        self.assertEqual(_mbox_count(target), count1)
        self.assertEqual(written2, 0)
        self.assertEqual(skipped2, written1)

    def test_append_rerun_compressed_target(self):
        target = os.path.join(self.tmp, "out.mbox.gz")
        written1, _ = self._run(SAMPLE_MBOX, target)
        written2, _ = self._run(SAMPLE_MBOX, target)
        self.assertEqual(written2, 0)
        self.assertEqual(_mbox_count(target), written1)

    def test_append_adds_only_new_messages_and_keeps_source_duplicates(self):
        src = os.path.join(self.tmp, "src.mbox")
        _write_mbox(src, [_message(1), _message(1), _message(2, mid=False)])
        target = os.path.join(self.tmp, "out.mbox")
        written1, _ = self._run(src, target)
        self.assertEqual(written1, 3)
        _write_mbox(src, [_message(3)])
        written2, _ = self._run(src, target)
        self.assertEqual(written2, 1)
        self.assertEqual(_mbox_count(target), 4)

    def test_append_to_unrelated_mbox_keeps_its_messages(self):
        target = os.path.join(self.tmp, "out.mbox")
        _write_mbox(target, [_message(7)])
        src = os.path.join(self.tmp, "src.mbox")
        _write_mbox(src, [_message(1)])
        written, _ = self._run(src, target)
        self.assertEqual(written, 1)
        self.assertEqual(_mbox_count(target), 2)

    def test_overwrite_mode_unchanged(self):
        target = os.path.join(self.tmp, "out.mbox")
        mail2mbox.export_to_mbox(SAMPLE_MBOX, target, single_file_mode=True,
                                 show_progress=False, use_eta_history=False)
        n = _mbox_count(target)
        written2, _ = mail2mbox.export_to_mbox(SAMPLE_MBOX, target, single_file_mode=True,
                                               show_progress=False, use_eta_history=False)
        self.assertEqual(written2, n)
        self.assertEqual(_mbox_count(target), n)


if __name__ == "__main__":
    unittest.main()
