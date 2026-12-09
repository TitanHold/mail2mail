#!/usr/bin/env python3
"""
tests/test_olm_parse_failures.py — .olm message files that cannot be parsed, or are
refused for safety, are reported instead of skipped (ROADMAP F3).
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
import zipfile

import tests  # noqa: F401
from mail_formats import iter_mail_records

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = "Accounts/a/com.microsoft.__Messages/Inbox/"
GOOD = (
    "<?xml version='1.0' encoding='UTF-8'?><emails><email>"
    "<OPFMessageCopySubject>Fine</OPFMessageCopySubject>"
    "<OPFMessageCopyBody>ok</OPFMessageCopyBody></email></emails>"
)


class TestOlmParseFailures(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.src = os.path.join(self.tmp, "src")
        os.makedirs(self.src)
        with zipfile.ZipFile(os.path.join(self.src, "export.olm"), "w") as zf:
            zf.writestr(BASE + "message_00000.xml", GOOD)
            zf.writestr(BASE + "message_00001.xml", "<emails><email><OPFMessageCopySubject>cut off")
            zf.writestr(
                BASE + "message_00002.xml",
                '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e "v">]><emails><email>'
                "<OPFMessageCopySubject>&e;</OPFMessageCopySubject></email></emails>",
            )

    def tearDown(self):
        self._tmp.cleanup()

    def test_unparseable_and_refused_files_are_reported(self):
        recs = list(iter_mail_records(self.src, include_errors=True))
        errors = {r.source_name: r.error for r in recs if r.error}
        self.assertEqual(len([r for r in recs if not r.error]), 1)
        self.assertIn("Unreadable .olm message file", errors[BASE + "message_00001.xml"])
        self.assertIn("DOCTYPE or ENTITY", errors[BASE + "message_00002.xml"])

    def test_default_iteration_is_unchanged(self):
        self.assertEqual(len(list(iter_mail_records(self.src))), 1)

    def test_converter_counts_them_as_failed(self):
        res = subprocess.run(
            [sys.executable, os.path.join(PROJECT_ROOT, "mail2mail.py"), "eml", self.src,
             os.path.join(self.tmp, "out"), "--no-progress", "--no-eta-history", "--dedup", "none"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertIn("Successfully Saved:  1", res.stdout)
        self.assertIn("Failed / Errors:     2", res.stdout)


if __name__ == "__main__":
    unittest.main()
