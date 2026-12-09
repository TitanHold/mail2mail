#!/usr/bin/env python3
"""
tests/test_zip_member_failures.py — Unreadable members of .zip / .olm archives are
reported instead of skipped (ROADMAP F8).
"""

from __future__ import annotations

import io
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile

import tests  # noqa: F401
from mail_formats import iter_mail_records

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOOD_EML = b"From: a@example.com\r\nSubject: good\r\nMessage-ID: <good@x>\r\n\r\nhello\r\n"


def _mbox(n: int) -> bytes:
    return b"".join(
        b"From MAILER-DAEMON Mon Jan  1 10:00:00 2024\nFrom: a@x.com\nSubject: m%d\nMessage-ID: <m%d@x>\n\n%s\n\n"
        % (i, i, b"body line %d\n" % i * 2000)
        for i in range(n)
    )


def _zip_with_corrupt_member(members: dict, corrupt: str) -> bytes:
    """Build a deflated zip and flip one byte in the middle of `corrupt`'s compressed data."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    raw = bytearray(buf.getvalue())
    info = zipfile.ZipFile(io.BytesIO(bytes(raw))).getinfo(corrupt)
    name_len, extra_len = struct.unpack_from("<HH", raw, info.header_offset + 26)
    data_start = info.header_offset + 30 + name_len + extra_len
    raw[data_start + info.compress_size // 2] ^= 0xFF
    return bytes(raw)


class TestZipMemberFailures(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _src(self, data: bytes) -> str:
        src = os.path.join(self.tmp, "src")
        os.makedirs(src)
        with open(os.path.join(src, "bundle.zip"), "wb") as f:
            f.write(data)
        return src

    def test_corrupt_message_member_is_reported_and_others_kept(self):
        data = _zip_with_corrupt_member(
            {"a/good.eml": GOOD_EML, "a/bad.eml": GOOD_EML.replace(b"good", b"bad") + os.urandom(5000)},
            corrupt="a/bad.eml",
        )
        recs = list(iter_mail_records(self._src(data), include_errors=True))
        errors = [r for r in recs if r.error]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].source_name, "a/bad.eml")
        self.assertIn("Unreadable archive member", errors[0].error)
        self.assertTrue(any(r.raw_bytes.startswith(b"From: a@example.com") for r in recs if not r.error))

    def test_corrupt_mailbox_member_reports_messages_read(self):
        data = _zip_with_corrupt_member({"box.mbox": _mbox(5)}, corrupt="box.mbox")
        recs = list(iter_mail_records(self._src(data), include_errors=True))
        errors = [r for r in recs if r.error]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].source_name, "box.mbox")
        self.assertRegex(errors[0].error, r"Unreadable mailbox in archive; \d+ message\(s\) read before the error")

    def test_converter_counts_corrupt_member_as_failed(self):
        data = _zip_with_corrupt_member({"box.mbox": _mbox(5)}, corrupt="box.mbox")
        res = subprocess.run(
            [sys.executable, os.path.join(PROJECT_ROOT, "mail2mail.py"), "eml", self._src(data),
             os.path.join(self.tmp, "out"), "--no-progress", "--no-eta-history", "--dedup", "none"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertIn("Failed / Errors:     1", res.stdout)
        self.assertIn("box.mbox", res.stderr)


if __name__ == "__main__":
    unittest.main()
