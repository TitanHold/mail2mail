#!/usr/bin/env python3
"""
tests/test_batch_lock.py — Two batch runs on one checkpoint must not run at once (R3a).

See docs/reviews/R3-batch.md finding 7.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import mail_batch


class TestBatchRunLock(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        self.ckpt = os.path.join(self.tmp, "ckpt.json")
        self.src = os.path.join(self.tmp, "src.mbox")
        open(self.src, "w").close()
        self.release = threading.Event()
        self.started = threading.Event()
        patcher = mock.patch.object(mail_batch, "_execute_single_job", side_effect=self._fake_exec)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _fake_exec(self, job, dry_run, pst_lock, env=None, **_kwargs):
        if job["id"] == "slow":
            self.started.set()
            self.release.wait(10)
        return {
            "id": job["id"], "name": job["id"], "source": job["source"], "target": job["target"],
            "target_format": job["target_format"], "status": "succeeded", "exit_code": 0,
            "dry_run": False, "finished_at_utc": "x", "duration_sec": 0.0, "error": None,
            "validation": None, "stdout": "",
        }

    def _manifest(self, *ids):
        return {
            "checkpoint": self.ckpt,
            "jobs": [{"id": i, "source": self.src, "target": os.path.join(self.tmp, i)} for i in ids],
        }

    def _run(self, manifest, **kw):
        return mail_batch.run_batch(
            manifest, manifest_dir=self.tmp, install_signal_handlers=False, use_eta_history=False, **kw
        )

    def test_second_run_on_same_checkpoint_is_refused(self):
        first = {}
        t = threading.Thread(target=lambda: first.update(rep=self._run(self._manifest("slow"))))
        t.start()
        try:
            self.assertTrue(self.started.wait(10))
            with self.assertRaises(mail_batch.BatchLockedError) as ctx:
                self._run(self._manifest("other"))
            self.assertIn(self.ckpt, str(ctx.exception))
        finally:
            self.release.set()
            t.join(10)
        self.assertEqual(first["rep"]["status"], "success")
        # The refused run wrote nothing: only the first run's job is checkpointed.
        with open(self.ckpt, encoding="utf-8") as f:
            self.assertEqual(sorted(json.load(f)["completed_jobs"]), ["slow"])

    def test_lock_is_released_after_run_and_after_error(self):
        self.release.set()
        self._run(self._manifest("a"))
        with mock.patch.object(mail_batch, "BatchEtaPredictor", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self._run(self._manifest("a"))
        self.assertEqual(self._run(self._manifest("a"))["status"], "success")

    def test_leftover_lock_file_from_crashed_run_does_not_block(self):
        with open(self.ckpt + ".lock", "w", encoding="utf-8") as f:
            f.write("pid 999999\n")
        self.release.set()
        self.assertEqual(self._run(self._manifest("a"))["status"], "success")

    def test_dry_run_does_not_take_the_lock(self):
        with mail_batch.BatchRunLock(self.ckpt):
            rep = self._run(self._manifest("a"), dry_run=True)
        self.assertEqual(rep["status"], "success")

    def test_runs_without_checkpoint_are_not_locked(self):
        self.release.set()
        manifest = self._manifest("a")
        del manifest["checkpoint"]
        with mail_batch.BatchRunLock(self.ckpt):
            self.assertEqual(self._run(manifest)["status"], "success")

    def test_cli_exits_2_when_another_process_holds_the_lock(self):
        manifest_path = os.path.join(self.tmp, "manifest.json")
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(self._manifest("a"), f)
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        with mail_batch.BatchRunLock(self.ckpt):
            proc = subprocess.run(
                [sys.executable, os.path.join(repo_root, "mail_batch.py"), manifest_path, "--no-progress",
                 "--no-eta-history"],
                capture_output=True, text=True, cwd=repo_root, timeout=60,
            )
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("already running", proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "a")))


if __name__ == "__main__":
    unittest.main()
