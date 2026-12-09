#!/usr/bin/env python3
"""
tests/test_batch_partial.py — Partial jobs in batch summaries, exit codes and --resume (R3e).

A converter that exits with EXIT_PARTIAL (3) marks the batch job ``succeeded`` with
``partial: true``. These tests check that the batch keeps that F5 signal: the summary
counts partial jobs, ``mail2mail batch`` exits 3 unless ``--allow-partial`` is passed,
and a resumed run still reports a job that was partial when it ran.
See docs/reviews/R3-batch.md finding 10.
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import mail_audit
import mail_batch


class TestBatchPartial(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        self.ckpt = os.path.join(self.tmp, "ckpt.json")
        self.src = os.path.join(self.tmp, "src.mbox")
        open(self.src, "w").close()
        self.outcomes = {}
        self.calls = []
        p = mock.patch.object(mail_batch, "_execute_single_job", side_effect=self._fake_exec)
        p.start()
        self.addCleanup(p.stop)

    def _fake_exec(self, job, dry_run, pst_lock, env=None, **_kwargs):
        jid = job["id"]
        self.calls.append(jid)
        outcome = self.outcomes.get(jid, "ok")
        ok = outcome in ("ok", "partial")
        partial = outcome == "partial"
        return {
            "id": jid,
            "name": jid,
            "source": job["source"],
            "target": job["target"],
            "target_format": job["target_format"],
            "status": "succeeded" if ok else "failed",
            "partial": partial,
            "exit_code": mail_audit.EXIT_PARTIAL if partial else (0 if ok else 1),
            "dry_run": False,
            "finished_at_utc": "2026-01-01T00:00:00Z",
            "duration_sec": 0.0,
            "error": None if ok else "boom",
            "validation": None,
            "stdout": "",
        }

    def _manifest(self, ids):
        jobs = [{"id": j, "source": self.src, "target": os.path.join(self.tmp, j)} for j in ids]
        path = os.path.join(self.tmp, "manifest.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"checkpoint": self.ckpt, "concurrency": 1, "jobs": jobs}, f)
        return path

    def _run(self, ids, **kw):
        return mail_batch.run_batch(
            self._manifest(ids), install_signal_handlers=False, use_eta_history=False, **kw
        )

    def _main(self, ids, *extra):
        path = self._manifest(ids)
        out = io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            try:
                mail_batch.main([path, "--no-eta-history", "--no-progress", *extra])
            except SystemExit as exc:
                code = exc.code if exc.code is not None else 0
        return code, out.getvalue()

    # --- summary -----------------------------------------------------------

    def test_summary_counts_partial_jobs(self):
        self.outcomes = {"b": "partial"}
        rep = self._run(["a", "b", "c"])
        self.assertEqual(rep["status"], "success")
        self.assertEqual(rep["summary"]["succeeded"], 3)
        self.assertEqual(rep["summary"]["partial"], 1)

    def test_text_report_shows_partial(self):
        self.outcomes = {"b": "partial"}
        rep = self._run(["a", "b"])
        text = mail_batch.format_batch_report(rep)
        self.assertIn("Partial=1", text)
        self.assertIn("SUCCEEDED-PARTIAL", text)

    # --- exit code ---------------------------------------------------------

    def test_cli_exits_partial_code_when_a_job_is_partial(self):
        self.outcomes = {"b": "partial"}
        code, _ = self._main(["a", "b"])
        self.assertEqual(code, mail_audit.EXIT_PARTIAL)

    def test_cli_allow_partial_exits_zero(self):
        self.outcomes = {"b": "partial"}
        code, _ = self._main(["a", "b"], "--allow-partial")
        self.assertEqual(code, 0)

    def test_cli_failure_takes_precedence_over_partial(self):
        self.outcomes = {"a": "fail", "b": "partial"}
        code, _ = self._main(["a", "b"])
        self.assertEqual(code, 1)

    def test_cli_clean_run_exits_zero(self):
        code, _ = self._main(["a", "b"])
        self.assertEqual(code, 0)

    # --- resume ------------------------------------------------------------

    def test_checkpoint_records_partial(self):
        self.outcomes = {"b": "partial"}
        self._run(["a", "b"])
        with open(self.ckpt, encoding="utf-8") as f:
            ck = json.load(f)
        self.assertTrue(ck["completed_jobs"]["b"]["partial"])
        self.assertFalse(ck["completed_jobs"]["a"].get("partial", False))

    def test_resume_keeps_partial_signal_without_rerunning(self):
        self.outcomes = {"b": "partial"}
        self._run(["a", "b"])
        self.calls.clear()
        rep = self._run(["a", "b"], resume=True)
        # Not re-run: a re-run is not idempotent yet (R3c) and would repeat the same failures.
        self.assertEqual(self.calls, [])
        by_id = {j["id"]: j for j in rep["jobs"]}
        self.assertEqual(by_id["b"]["status"], "skipped_completed")
        self.assertTrue(by_id["b"]["partial"])
        self.assertEqual(by_id["b"]["exit_code"], mail_audit.EXIT_PARTIAL)
        self.assertFalse(by_id["a"].get("partial", False))
        self.assertEqual(rep["summary"]["partial"], 1)

    def test_resume_cli_still_exits_partial(self):
        self.outcomes = {"b": "partial"}
        self._run(["a", "b"])
        code, _ = self._main(["a", "b"], "--checkpoint", self.ckpt, "--resume")
        self.assertEqual(code, mail_audit.EXIT_PARTIAL)


if __name__ == "__main__":
    unittest.main()
