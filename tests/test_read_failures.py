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


def _mbox_bytes(n: int, lines: int = 2000) -> bytes:
    return b"".join(
        b"From MAILER-DAEMON Mon Jan  1 10:00:00 2024\nFrom: a@x.com\nSubject: m%d\nMessage-ID: <m%d@x>\n\n%s\n\n"
        % (i, i, b"body line %d\n" % i * lines)
        for i in range(n)
    )


class TestDamagedArchives(unittest.TestCase):
    """ROADMAP F7: an archive that fails part-way is reported, never silently cut short."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, name: str, data: bytes) -> str:
        src = os.path.join(self.tmp, "src_" + name)
        os.makedirs(src)
        with open(os.path.join(src, name), "wb") as f:
            f.write(data)
        return src

    def test_truncated_mbox_gz_is_reported_by_converter(self):
        import gzip
        gz = gzip.compress(_mbox_bytes(5))
        src = self._write("trunc.mbox.gz", gz[: len(gz) * 2 // 3])
        res = subprocess.run(
            [sys.executable, os.path.join(PROJECT_ROOT, "mail2mail.py"), "eml", src,
             os.path.join(self.tmp, "out"), "--no-progress", "--no-eta-history", "--dedup", "none"],
            capture_output=True, text=True, timeout=60,
        )
        self.assertIn("Failed / Errors:     1", res.stdout)
        self.assertIn("Damaged or unreadable compressed archive", res.stderr)
        self.assertRegex(res.stderr, r"\d+ message\(s\) read before the error")

    def test_truncated_tar_gz_reports_error_and_no_garbage_record(self):
        import io, tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for i in range(4):
                body = GOOD_EML.replace(b"good", b"msg%d" % i) + os.urandom(20000)
                info = tarfile.TarInfo(f"m{i}.eml")
                info.size = len(body)
                tf.addfile(info, io.BytesIO(body))
        data = buf.getvalue()
        src = self._write("mail.tar.gz", data[: len(data) * 3 // 4])
        recs = list(iter_mail_records(src, include_errors=True))
        errors = [r for r in recs if r.error]
        self.assertEqual(len(errors), 1)
        self.assertIn("archive", errors[0].error)
        for r in recs:
            self.assertFalse(r.raw_bytes.startswith(b"\x1f\x8b"), "raw archive bytes yielded as a message")

    def test_truncated_gz_inside_zip_is_reported(self):
        import gzip, io, zipfile
        gz = gzip.compress(_mbox_bytes(4))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("inner.mbox.gz", gz[: len(gz) // 2])
            zf.writestr("ok.eml", GOOD_EML)
        src = self._write("bundle.zip", buf.getvalue())
        recs = list(iter_mail_records(src, include_errors=True))
        self.assertTrue(any(r.error and "archive" in r.error for r in recs), [r.error for r in recs])
        self.assertTrue(any(r.raw_bytes.startswith(b"From: a@example.com") for r in recs))
        for r in recs:
            self.assertFalse(r.raw_bytes.startswith(b"\x1f\x8b"), "raw archive bytes yielded as a message")


if __name__ == "__main__":
    unittest.main()
