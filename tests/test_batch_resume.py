#!/usr/bin/env python3
"""
tests/test_batch_resume.py — Checkpoint and --resume correctness for mail_batch (R3).

Jobs are faked by replacing ``mail_batch._execute_single_job`` so the tests exercise only
the scheduler's checkpoint bookkeeping. See docs/reviews/R3-batch.md.
"""

import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from unittest import mock

import mail_batch
from mail_shutdown import ShutdownController


class TestBatchResume(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.ckpt = os.path.join(self.tmp, "ckpt.json")
        self.src = os.path.join(self.tmp, "src.mbox")
        open(self.src, "w").close()
        self.outcomes = {}
        self.interrupt_during = set()
        self.controllers = []

        test = self

        class RecordingController(ShutdownController):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                test.controllers.append(self)

        patches = [
            mock.patch.object(mail_batch, "_execute_single_job", side_effect=self._fake_exec),
            mock.patch.object(mail_batch, "ShutdownController", RecordingController),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self._tmp.cleanup)

    def _fake_exec(self, job, dry_run, pst_lock, env=None, **_kwargs):
        jid = job["id"]
        if jid in self.interrupt_during:
            # Simulate Ctrl+C arriving while this job is still running.
            self.controllers[-1].request_stop("test interrupt")
            time.sleep(0.6)
        ok = self.outcomes.get(jid, "ok") == "ok"
        return {
            "id": jid,
            "name": jid,
            "source": job["source"],
            "target": job["target"],
            "target_format": job["target_format"],
            "status": "succeeded" if ok else "failed",
            "exit_code": 0 if ok else 1,
            "dry_run": False,
            "finished_at_utc": "2026-01-01T00:00:00Z",
            "duration_sec": 0.0,
            "error": None if ok else "boom",
            "validation": None,
            "stdout": "",
        }

    def _job(self, jid, target=None):
        return {"id": jid, "source": self.src, "target": os.path.join(self.tmp, target or jid)}

    def _run(self, jobs, **kw):
        manifest = {"checkpoint": self.ckpt, "concurrency": 1, "jobs": jobs}
        rep = mail_batch.run_batch(
            manifest, manifest_dir=self.tmp, install_signal_handlers=False, use_eta_history=False, **kw
        )
        return {j["id"]: j["status"] for j in rep["jobs"]}

    def _ckpt_ids(self):
        with open(self.ckpt, encoding="utf-8") as f:
            return sorted(json.load(f)["completed_jobs"])

    def test_job_finishing_during_interrupt_is_checkpointed(self):
        self.interrupt_during.add("a")
        first = self._run([self._job("a"), self._job("b")])
        self.assertEqual(first, {"a": "succeeded", "b": "interrupted"})
        self.assertEqual(self._ckpt_ids(), ["a"])

        self.interrupt_during.clear()
        second = self._run([self._job("a"), self._job("b")], resume=True)
        self.assertEqual(second, {"a": "skipped_completed", "b": "succeeded"})

    def test_failed_rerun_without_resume_clears_stale_success(self):
        self._run([self._job("a")])
        self.outcomes["a"] = "fail"
        self.assertEqual(self._run([self._job("a")]), {"a": "failed"})
        self.assertEqual(self._ckpt_ids(), [])

        self.outcomes.clear()
        self.assertEqual(self._run([self._job("a")], resume=True), {"a": "succeeded"})

    def test_only_run_keeps_other_jobs_in_checkpoint(self):
        jobs = [self._job("a"), self._job("b")]
        self._run(jobs)
        self._run(jobs, only_jobs=["b"])
        self.assertEqual(self._ckpt_ids(), ["a", "b"])
        self.assertEqual(self._run(jobs, resume=True), {"a": "skipped_completed", "b": "skipped_completed"})

    def test_resume_reruns_job_whose_target_changed(self):
        self._run([self._job("a", "out1")])
        self.assertEqual(self._run([self._job("a", "out2")], resume=True), {"a": "succeeded"})

    def test_resume_reruns_job_whose_source_changed(self):
        self._run([self._job("a")])
        other = os.path.join(self.tmp, "other.mbox")
        open(other, "w").close()
        job = self._job("a")
        job["source"] = other
        self.assertEqual(self._run([job], resume=True), {"a": "succeeded"})

    def test_resume_accepts_checkpoint_without_source_field(self):
        job = self._job("a")
        with open(self.ckpt, "w", encoding="utf-8") as f:
            json.dump({"completed_jobs": {"a": {"status": "succeeded", "target": job["target"]}}}, f)
        self.assertEqual(self._run([job], resume=True), {"a": "skipped_completed"})

    def test_unreadable_checkpoint_warns(self):
        with open(self.ckpt, "w", encoding="utf-8") as f:
            f.write("{truncated")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self._run([self._job("a")], resume=True), {"a": "succeeded"})
        self.assertIn("ignoring unreadable batch checkpoint", err.getvalue())


if __name__ == "__main__":
    unittest.main()
