#!/usr/bin/env python3
"""
tests/test_degraded_status.py — ROADMAP F4: each written message is compared with its
source; lost or changed body parts and attachments are reported as DEGRADED.
"""

from __future__ import annotations

import base64
import contextlib
import csv
import io
import os
import subprocess
import sys
import tempfile
import unittest
from email.message import EmailMessage
from unittest import mock

import tests  # noqa: F401
import mail2eml
import mail2mbox
from mail_audit import compare_message_content, mboxrd_entry_to_message, message_content_profile

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _rich_message() -> bytes:
    inner = EmailMessage()
    inner["From"] = "b@example.com"
    inner["Subject"] = "forwarded"
    inner.set_content("inner body\nFrom the inner message\n")
    inner.add_attachment(b"a,b\n1,2\n", maintype="text", subtype="csv", filename="q3.csv")
    msg = EmailMessage()
    msg["From"] = "a@example.com"
    msg["To"] = "c@example.com"
    msg["Subject"] = "rich"
    msg["Message-ID"] = "<rich@x>"
    msg.set_content("Plain body\nFrom the start of a line\n>From quoted\n")
    msg.add_alternative("<p>HTML body</p>", subtype="html")
    msg.add_attachment(bytes(range(256)) * 40, maintype="application", subtype="octet-stream", filename="blob.bin")
    msg.add_attachment(b"\x89PNG\r\n\x1a\n" + os.urandom(3000), maintype="image", subtype="png", filename="logo.png")
    msg.add_attachment(inner)
    return msg.as_bytes()


class TestContentComparison(unittest.TestCase):
    def test_profile_counts_bodies_and_attachments(self):
        bodies, atts, att_bytes = message_content_profile(_rich_message())
        self.assertEqual(atts, 3)
        self.assertGreaterEqual(bodies, 2)
        self.assertGreater(att_bytes, 10000)

    def test_identical_and_header_only_changes_are_not_degraded(self):
        raw = _rich_message()
        self.assertIsNone(compare_message_content(raw, raw))
        self.assertIsNone(compare_message_content(raw, b"Status: RO\n" + raw))

    def test_lost_attachment_is_reported(self):
        raw = _rich_message()
        msg = __import__("email").message_from_bytes(raw)
        msg.set_payload([p for p in msg.get_payload() if p.get_filename() != "logo.png"])
        reason = compare_message_content(raw, msg.as_bytes())
        self.assertIn("attachments 3 -> 2", reason)
        self.assertIn("attachment bytes", reason)

    def test_mboxrd_round_trip_is_not_degraded(self):
        raw = _rich_message()
        entry = mail2mbox.format_mboxrd_entry(raw)
        self.assertIn(b"\n>From the start", entry)  # escaped on write
        self.assertIsNone(compare_message_content(raw, mboxrd_entry_to_message(entry)))


class TestConvertersReportDegraded(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.src = os.path.join(self.tmp, "src")
        os.makedirs(self.src)
        with open(os.path.join(self.src, "rich.eml"), "wb") as f:
            f.write(_rich_message())
        with open(os.path.join(self.src, "plain.eml"), "wb") as f:
            f.write(b"From: a@x.com\r\nSubject: plain\r\nMessage-ID: <p@x>\r\n\r\nFrom here\r\n")

    def tearDown(self):
        self._tmp.cleanup()

    def _cli(self, cmd: str, out: str):
        return subprocess.run(
            [sys.executable, os.path.join(PROJECT_ROOT, "mail2mail.py"), cmd, self.src, out,
             "--no-progress", "--no-eta-history", "--dedup", "none"],
            capture_output=True, text=True, timeout=60,
        )

    def test_faithful_conversions_are_not_flagged(self):
        for cmd, out in (("eml", os.path.join(self.tmp, "out_eml")), ("mbox", os.path.join(self.tmp, "out.mbox"))):
            res = self._cli(cmd, out)
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertNotIn("Content changed", res.stderr, msg=cmd)
            self.assertNotIn("Degraded", res.stdout, msg=cmd)

    def test_eml_writer_losing_an_attachment_is_reported(self):
        real = mail2eml.normalize_eml_bytes_with_flags

        def lossy(raw, flags=None):
            # Simulated writer bug: everything from the PNG attachment onwards is lost.
            return real(raw, flags).split(b"Content-Type: image/png", 1)[0]

        audit = os.path.join(self.tmp, "audit.csv")
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(mail2eml, "normalize_eml_bytes_with_flags", lossy), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                mail2eml.main([self.src, os.path.join(self.tmp, "out_lossy"), "--no-progress",
                               "--no-eta-history", "--dedup", "none", "--audit-log", audit])
            except SystemExit:
                pass
        self.assertIn("Degraded (content lost or changed): 1", stdout.getvalue())
        self.assertIn("Content changed while converting rich.eml", stderr.getvalue())
        with open(audit, newline="", encoding="utf-8") as f:
            rows = {r["source_file"]: r for r in csv.DictReader(f)}
        self.assertEqual(rows["rich.eml"]["status"], "DEGRADED")
        self.assertIn("attachments", rows["rich.eml"]["notes"])
        self.assertEqual(rows["plain.eml"]["status"], "SUCCESS")


if __name__ == "__main__":
    unittest.main()
