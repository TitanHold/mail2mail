#!/usr/bin/env python3
"""
tests/test_pst_writer_degraded.py — ROADMAP F9: properties the PST writer cannot set
(read state, flags, dates, message flags, folder placement, conversion fallback) are
reported, and the message is recorded as DEGRADED. Outlook is mocked.
"""

from __future__ import annotations

import csv
import email
from email import policy
import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import tests  # noqa: F401
import mail2pst

RAW = (
    b"From: a@example.com\r\nTo: b@example.com\r\nSubject: Hello\r\nMessage-ID: <h@x>\r\n"
    b"Date: Mon, 01 Jan 2024 10:00:00 +0000\r\n\r\nbody\r\n"
)


def _mail_item(failing_tags=(), unread_fails=False):
    props = {}

    class FakePA:
        def SetProperty(self, tag, val):
            if tag in failing_tags:
                raise RuntimeError("MAPI_E_NO_ACCESS")
            props[tag] = val

        def GetProperty(self, tag):
            return props.get(tag, 0)

        def LocalTimeToUTC(self, dt):
            return dt

    class Item(MagicMock):
        pass

    item = Item()
    item.PropertyAccessor = FakePA()
    if unread_fails:
        type(item).UnRead = property(lambda self: True, lambda self, v: (_ for _ in ()).throw(RuntimeError("read-only")))
    return item


class TestPopulateMailitemIssues(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="m2m_f9_")
        self.parsed = email.message_from_bytes(RAW, policy=policy.default)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_clean_item_has_no_issues(self):
        issues = []
        mail2pst.populate_mailitem(_mail_item(), self.parsed, RAW, self.tmpdir, issues=issues)
        self.assertEqual(issues, [])

    def test_failed_properties_are_listed(self):
        issues = []
        item = _mail_item(
            failing_tags=(mail2pst.PR_MESSAGE_DELIVERY_TIME, mail2pst.PR_MESSAGE_FLAGS),
            unread_fails=True,
        )
        mail2pst.populate_mailitem(item, self.parsed, RAW, self.tmpdir, issues=issues)
        joined = "; ".join(issues)
        self.assertIn("read state not set", joined)
        self.assertIn("received date not set", joined)
        self.assertIn("message flags not set", joined)
        self.assertNotIn("sent date", joined)  # PR_CLIENT_SUBMIT_TIME succeeded

    def test_issues_argument_is_optional(self):
        item = _mail_item(failing_tags=(mail2pst.PR_MESSAGE_FLAGS,))
        mail2pst.populate_mailitem(item, self.parsed, RAW, self.tmpdir)  # must not raise


class TestPstMainRecordsDegraded(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="m2m_f9_main_")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_issue_marks_message_degraded_and_exits_three(self):
        src = os.path.join(self.tmpdir, "in.eml")
        with open(src, "wb") as f:
            f.write(RAW)
        pst_target = os.path.join(self.tmpdir, "out", "archive.pst")
        audit = os.path.join(self.tmpdir, "audit.csv")

        def populate_with_issue(item, parsed, raw, tmp, flags=None, out_dir=None, is_draft=False, issues=None):
            issues.append("read state not set (RuntimeError)")
            return 0

        fake_router = MagicMock()
        fake_router.route.return_value = (MagicMock(), MagicMock(), pst_target)
        with patch.object(mail2pst, "HAS_PYWIN32", True), \
                patch.object(mail2pst, "check_or_lift_outlook_attachment_limit"), \
                patch.object(mail2pst, "ensure_outlook_with_logon", return_value=(MagicMock(), MagicMock())), \
                patch.object(mail2pst, "PstRouter", return_value=fake_router), \
                patch.object(mail2pst, "get_or_create_folder_path", return_value=MagicMock()), \
                patch.object(mail2pst, "populate_mailitem", side_effect=populate_with_issue):
            with self.assertRaises(SystemExit) as cm:
                mail2pst.main([src, pst_target, "-q", "--audit-log", audit])
        self.assertEqual(cm.exception.code, 3)
        with open(audit, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "DEGRADED")
        self.assertIn("read state not set", rows[0]["notes"])


if __name__ == "__main__":
    unittest.main()
