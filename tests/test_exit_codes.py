#!/usr/bin/env python3
"""
tests/test_exit_codes.py — ROADMAP F5: a conversion with FAILED or DEGRADED messages
exits with code 3 unless --allow-partial is passed; batch and MCP callers treat 3 as a
partial success.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import tests  # noqa: F401
import mail2mcp
import mail_audit
import mail_formats

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOOD_EML = b"From: a@example.com\r\nSubject: good\r\nMessage-ID: <good@x>\r\n\r\nhello\r\n"
CORRUPT_MSG = mail_formats.OLE2_MAGIC + b"\x00" * 24 + b"\xff" * 600


class TestPartialExitCode(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.src = os.path.join(self.tmp, "src")
        os.makedirs(self.src)
        with open(os.path.join(self.src, "good.eml"), "wb") as f:
            f.write(GOOD_EML)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, cmd: str, *extra: str) -> subprocess.CompletedProcess:
        out = os.path.join(self.tmp, f"out_{cmd}_{len(extra)}" + (".mbox" if cmd == "mbox" else ""))
        return subprocess.run(
            [sys.executable, os.path.join(PROJECT_ROOT, "mail2mail.py"), cmd, self.src, out,
             "--no-progress", "--no-eta-history", "--dedup", "none", *extra],
            capture_output=True, text=True, timeout=60,
        )

    def test_clean_run_exits_zero(self):
        for cmd in ("eml", "mbox"):
            self.assertEqual(self._run(cmd).returncode, 0, cmd)

    def test_failed_message_exits_three_unless_allowed(self):
        with open(os.path.join(self.src, "broken.msg"), "wb") as f:
            f.write(CORRUPT_MSG)
        for cmd in ("eml", "mbox"):
            res = self._run(cmd)
            self.assertEqual(res.returncode, mail_audit.EXIT_PARTIAL, msg=f"{cmd}: {res.stderr}")
            self.assertIn("Pass --allow-partial to exit 0", res.stderr)
            self.assertEqual(self._run(cmd, "--allow-partial").returncode, 0, cmd)


class TestCallersTreatPartialAsSuccess(unittest.TestCase):
    def _partial(self):
        return subprocess.CompletedProcess(args=[], returncode=mail_audit.EXIT_PARTIAL,
                                           stdout="summary text", stderr="1 failed")

    def test_mcp_returns_output_with_warning(self):
        child = [
            sys.executable,
            "-c",
            "import sys; sys.stdout.write('summary text'); sys.stderr.write('1 failed'); "
            f"sys.exit({mail_audit.EXIT_PARTIAL})",
        ]
        out = mail2mcp._run_cli_subprocess(child, "convert")
        self.assertIn("summary text", out)
        self.assertIn("[partial] 1 failed", out)

    def test_batch_marks_job_succeeded_and_partial(self):
        import threading
        import mail_batch
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "in.eml")
            with open(src, "wb") as f:
                f.write(GOOD_EML)
            job = {"id": "j1", "name": "j1", "source": src, "target": os.path.join(td, "out"),
                   "target_format": "eml", "options": {}, "depends_on": []}
            # Jobs run through Popen (R3d), so use a real child that exits with EXIT_PARTIAL.
            child = [sys.executable, "-c",
                     "import sys; sys.stdout.write('summary text'); sys.stderr.write('1 failed'); "
                     f"sys.exit({mail_audit.EXIT_PARTIAL})"]
            with mock.patch.object(mail_batch, "build_job_command", return_value=child):
                res = mail_batch._execute_single_job(job, False, threading.Lock())
        self.assertEqual(res["status"], "succeeded")
        self.assertTrue(res["partial"])
        self.assertEqual(res["exit_code"], mail_audit.EXIT_PARTIAL)

if __name__ == "__main__":
    unittest.main()
