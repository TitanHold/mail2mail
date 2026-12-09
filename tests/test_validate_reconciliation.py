#!/usr/bin/env python3
"""
tests/test_validate_reconciliation.py — ROADMAP R2: `validate --source` must not report a
complete conversion when source items could not be read, and must warn when fewer copies
of a message identity reached the target.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest

import tests  # noqa: F401
import mail_formats
from mail_validate import validate_mailbox

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOOD_EML = b"From: a@example.com\r\nSubject: good\r\nMessage-ID: <good@x>\r\nDate: Mon, 01 Jan 2024 10:00:00 +0000\r\n\r\nhello\r\n"


def _convert(src: str, out: str, *extra: str) -> None:
    subprocess.run(
        [sys.executable, os.path.join(PROJECT_ROOT, "mail2mail.py"), "eml", src, out,
         "--no-progress", "--no-eta-history", "--allow-partial", *extra],
        capture_output=True, text=True, timeout=60, check=True,
    )


def _codes(report, severity):
    return [i["code"] for i in report["issues"] if i["severity"] == severity]


class TestReconciliation(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_unreadable_source_item_fails_reconciliation(self):
        src = os.path.join(self.tmp, "src")
        os.makedirs(src)
        with open(os.path.join(src, "good.eml"), "wb") as f:
            f.write(GOOD_EML)
        with open(os.path.join(src, "broken.msg"), "wb") as f:
            f.write(mail_formats.OLE2_MAGIC + b"\x00" * 24 + b"\xff" * 600)
        out = os.path.join(self.tmp, "out")
        _convert(src, out)
        report = validate_mailbox(path=out, source_path=src)
        self.assertFalse(report["valid"])
        self.assertIn("RECONCILE_SOURCE_UNREADABLE", _codes(report, "error"))
        self.assertEqual(report["reconciliation"]["unreadable_source_count"], 1)
        self.assertFalse(report["reconciliation"]["passed"])

    def test_fewer_copies_of_an_identity_is_a_warning(self):
        src = os.path.join(self.tmp, "src.mbox")
        with open(src, "wb") as f:
            f.write(
                b"From MAILER-DAEMON Mon Jan  1 10:00:00 2024\nFrom: a@x.com\nSubject: invoice\n"
                b"Message-ID: <same@x>\nDate: Mon, 01 Jan 2024 10:00:00 +0000\n\nAmount: 100\n\n"
                b"From MAILER-DAEMON Mon Jan  1 11:00:00 2024\nFrom: a@x.com\nSubject: invoice (corrected)\n"
                b"Message-ID: <same@x>\nDate: Mon, 01 Jan 2024 11:00:00 +0000\n\nAmount: 150\n\n"
            )
        out = os.path.join(self.tmp, "out")
        _convert(src, out, "--dedup", "message-id")
        report = validate_mailbox(path=out, source_path=src)
        self.assertIn("RECONCILE_FEWER_COPIES", _codes(report, "warning"))
        self.assertEqual(report["reconciliation"]["fewer_copies_count"], 1)
        self.assertTrue(report["reconciliation"]["passed"])

    def test_complete_conversion_has_no_new_issues(self):
        src = os.path.join(self.tmp, "src")
        os.makedirs(src)
        with open(os.path.join(src, "good.eml"), "wb") as f:
            f.write(GOOD_EML)
        out = os.path.join(self.tmp, "out")
        _convert(src, out)
        report = validate_mailbox(path=out, source_path=src)
        codes = _codes(report, "error") + _codes(report, "warning")
        self.assertNotIn("RECONCILE_SOURCE_UNREADABLE", codes)
        self.assertNotIn("RECONCILE_FEWER_COPIES", codes)
        self.assertTrue(report["reconciliation"]["passed"])


if __name__ == "__main__":
    unittest.main()
