#!/usr/bin/env python3
"""
tests/test_read_failures.py — Source items that cannot be read are reported, not dropped
(ROADMAP F2): a corrupt Outlook .msg file is counted as failed and written to the
failure log with its reason, by both the EML and mbox converters.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

import tests  # noqa: F401
import mail_formats
from mail_formats import iter_mail_records

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOOD_EML = b"From: a@example.com\r\nSubject: good\r\nMessage-ID: <good@x>\r\n\r\nhello\r\n"
# Valid OLE2 signature with a garbage header: the .msg reader raises on it.
CORRUPT_MSG = mail_formats.OLE2_MAGIC + b"\x00" * 24 + b"\xff" * 600


class TestMsgReadFailures(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.src = os.path.join(self.tmp, "src")
        os.makedirs(self.src)
        with open(os.path.join(self.src, "good.eml"), "wb") as f:
            f.write(GOOD_EML)
        with open(os.path.join(self.src, "broken.msg"), "wb") as f:
            f.write(CORRUPT_MSG)

    def tearDown(self):
        self._tmp.cleanup()

    def test_iterator_hides_errors_by_default(self):
        recs = list(iter_mail_records(self.src))
        self.assertEqual([r.source_name for r in recs], ["good.eml"])

    def test_iterator_reports_errors_on_request(self):
        recs = list(iter_mail_records(self.src, include_errors=True))
        broken = [r for r in recs if r.source_name == "broken.msg"]
        self.assertEqual(len(broken), 1)
        self.assertEqual(broken[0].raw_bytes, b"")
        self.assertIn("Unreadable Outlook .msg file", broken[0].error)

    def _run(self, cmd: str, out: str):
        err_log = os.path.join(self.tmp, f"{cmd}_errors.jsonl")
        res = subprocess.run(
            [sys.executable, os.path.join(PROJECT_ROOT, "mail2mail.py"), cmd, self.src, out,
             "--error-log", err_log, "--no-progress", "--no-eta-history", "--dedup", "none"],
            capture_output=True, text=True, timeout=60,
        )
        with open(err_log, encoding="utf-8") as f:
            errors = [json.loads(line) for line in f if line.strip()]
        return res, errors

    def _assert_reported(self, res, errors):
        self.assertIn("Total Scanned:       2", res.stdout)
        self.assertIn("Successfully Saved:  1", res.stdout)
        self.assertIn("Failed / Errors:     1", res.stdout)
        self.assertIn("broken.msg", res.stderr)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["source_file"], "broken.msg")
        self.assertEqual(errors[0]["error_type"], "SourceReadError")

    def test_eml_converter_reports_corrupt_msg(self):
        res, errors = self._run("eml", os.path.join(self.tmp, "out_eml"))
        self._assert_reported(res, errors)

    def test_mbox_converter_reports_corrupt_msg(self):
        res, errors = self._run("mbox", os.path.join(self.tmp, "out.mbox"))
        self._assert_reported(res, errors)


if __name__ == "__main__":
    unittest.main()
