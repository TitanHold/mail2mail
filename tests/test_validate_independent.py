#!/usr/bin/env python3
"""
tests/test_validate_independent.py — ROADMAP R2a: `validate --source` reconciles mbox,
Maildir and EML sources with Python's standard library rather than mail2mail's readers,
so a reader bug cannot hide the same loss on both sides.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from email.message import EmailMessage
from unittest import mock

import tests  # noqa: F401
import mail_formats
import mail_validate
from mail_validate import validate_mailbox

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _with_attachment(mid: str = "<att@x>") -> bytes:
    m = EmailMessage()
    m["From"] = "a@example.com"
    m["Subject"] = "report"
    m["Message-ID"] = mid
    m["Date"] = "Mon, 01 Jan 2024 10:00:00 +0000"
    m.set_content("see attached")
    m.add_attachment(b"%PDF-1.4\n", maintype="application", subtype="pdf", filename="r.pdf")
    return m.as_bytes()


def _write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def _convert(cmd: str, src: str, out: str) -> None:
    subprocess.run([sys.executable, os.path.join(PROJECT_ROOT, "mail2mail.py"), cmd, src, out,
                    "--no-progress", "--no-eta-history", "--allow-partial"],
                   capture_output=True, text=True, timeout=60, check=True)


class TestIndependentReconciliation(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_reader_bug_no_longer_cancels_out(self):
        src = os.path.join(self.tmp, "src")
        _write(os.path.join(src, "a.eml"), _with_attachment())
        # A lossy conversion: the attachment is gone in the target.
        lossy = _with_attachment().split(b'Content-Type: application/pdf', 1)[0]
        tgt = os.path.join(self.tmp, "tgt")
        _write(os.path.join(tgt, "Inbox", "a.eml"), lossy)
        # Simulated mail2mail reader bug: it never sees attachments, on either side.
        with mock.patch.object(mail_validate, "count_message_attachments", return_value=0):
            report = validate_mailbox(path=tgt, source_path=src)
        self.assertEqual(report["reconciliation"]["reader"], mail_validate._INDEPENDENT_READER)
        self.assertEqual(report["reconciliation"]["attachment_mismatches"], 1)
        self.assertFalse(report["valid"])

    def test_reader_choice_is_reported(self):
        mbox = os.path.join(self.tmp, "box.mbox")
        _write(mbox, b"From MAILER-DAEMON Mon Jan  1 10:00:00 2024\n" + _with_attachment().replace(b"\r\n", b"\n") + b"\n")
        out = os.path.join(self.tmp, "out_eml")
        _convert("eml", mbox, out)
        report = validate_mailbox(path=out, source_path=mbox)
        self.assertEqual(report["reconciliation"]["reader"], mail_validate._INDEPENDENT_READER)
        self.assertTrue(report["reconciliation"]["passed"], report["issues"])

        msg_src = os.path.join(self.tmp, "msgsrc")
        os.makedirs(msg_src)
        _write(os.path.join(msg_src, "x.msg"), mail_formats.OLE2_MAGIC + b"\x00" * 600)
        report = validate_mailbox(path=out, source_path=msg_src)
        self.assertEqual(report["reconciliation"]["reader"], mail_validate._MAIL2MAIL_READER)

    def test_trashed_maildir_messages_are_not_reported_missing(self):
        md = os.path.join(self.tmp, "md")
        for d in ("cur", "new", "tmp"):
            os.makedirs(os.path.join(md, d))
        # ":" is not a legal filename character on Windows (NTFS treats it as an
        # alternate data stream), so Windows Maildirs use ";" as the info separator.
        sep = ";" if os.name == "nt" else ":"
        _write(os.path.join(md, "cur", f"1.host{sep}2,S"), _with_attachment("<keep@x>"))
        _write(os.path.join(md, "cur", f"2.host{sep}2,ST"), _with_attachment("<trashed@x>"))
        out = os.path.join(self.tmp, "out_md")
        _convert("eml", md, out)
        report = validate_mailbox(path=out, source_path=md)
        self.assertEqual(report["reconciliation"]["reader"], mail_validate._INDEPENDENT_READER)
        self.assertEqual(report["reconciliation"]["source_message_count"], 1)
        self.assertEqual(report["reconciliation"]["missing_count"], 0)

    def test_mbox_with_from_lines_round_trips_cleanly(self):
        mbox = os.path.join(self.tmp, "froms.mbox")
        _write(mbox, b"".join(
            b"From MAILER-DAEMON Mon Jan  1 10:00:00 2024\nFrom: a@x.com\nSubject: m%d\nMessage-ID: <m%d@x>\n"
            b"Date: Mon, 01 Jan 2024 10:00:00 +0000\n\nhello\n>From quoted\n\n" % (i, i) for i in range(3)))
        out = os.path.join(self.tmp, "out.mbox")
        _convert("mbox", mbox, out)
        report = validate_mailbox(path=out, source_path=mbox)
        self.assertEqual(report["reconciliation"]["reader"], mail_validate._INDEPENDENT_READER)
        self.assertEqual(report["reconciliation"]["source_message_count"], 3)
        self.assertEqual(report["reconciliation"]["target_message_count"], 3)
        self.assertTrue(report["reconciliation"]["passed"], report["issues"])


if __name__ == "__main__":
    unittest.main()
