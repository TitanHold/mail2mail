#!/usr/bin/env python3
"""
tests/test_batch_interrupt.py — A signal to the batch reaches its running jobs (R3d).

See docs/reviews/R3-batch.md finding 9. Before R3d, a SIGTERM sent to the batch process
(a service manager, `kill`) did not reach child jobs; the drain then waited for each
job up to its `timeout_sec`.
"""

import os
import signal
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest import mock

import mail_batch

POSIX = os.name == "posix"

# A child that records the signal it received, then exits like a converter would.
GRACEFUL_CHILD = textwrap.dedent(
    """
    import signal, sys, time
    marker = sys.argv[1]
    def handler(sig, frame):
        with open(marker, "w") as f:
            f.write(str(sig))
        sys.exit(130)
    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)
    open(marker + ".started", "w").close()
    time.sleep(60)
    """
)

# A child that ignores graceful stop signals.
STUBBORN_CHILD = textwrap.dedent(
    """
    import signal, sys, time
    marker = sys.argv[1]
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    open(marker + ".started", "w").close()
    time.sleep(60)
    """
)


@unittest.skipUnless(POSIX, "sends POSIX signals to the test process")
class TestBatchInterruptForwarding(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        self.src = os.path.join(self.tmp, "src.mbox")
        open(self.src, "w").close()
        self.marker = os.path.join(self.tmp, "child-signal")

    def _run_with_child(self, script, timeout_sec=20):
        cmd = [sys.executable, "-c", script, self.marker]
        manifest = {
            "jobs": [
                {
                    "id": "slow",
                    "source": self.src,
                    "target": os.path.join(self.tmp, "out.mbox"),
                    "options": {"timeout_sec": timeout_sec},
                }
            ],
        }

        def send_sigterm_when_child_started():
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and not os.path.exists(self.marker + ".started"):
                time.sleep(0.05)
            os.kill(os.getpid(), signal.SIGTERM)

        killer = threading.Thread(target=send_sigterm_when_child_started, daemon=True)
        with mock.patch.object(mail_batch, "build_job_command", return_value=cmd):
            killer.start()
            t0 = time.monotonic()
            report = mail_batch.run_batch(
                manifest,
                manifest_dir=self.tmp,
                install_signal_handlers=True,
                use_eta_history=False,
                show_progress=False,
            )
            elapsed = time.monotonic() - t0
        killer.join(5)
        return report, elapsed

    def test_sigterm_is_forwarded_to_running_job(self):
        report, elapsed = self._run_with_child(GRACEFUL_CHILD)
        self.assertLess(elapsed, 10, "drain waited for the job instead of stopping it")
        self.assertTrue(os.path.exists(self.marker), "child job never received a signal")
        self.assertEqual(report["status"], "interrupted")
        job = report["jobs"][0]
        self.assertEqual(job["status"], "interrupted")
        self.assertEqual(job["exit_code"], 130)
        self.assertEqual(report["summary"]["aborted"], 1)
        self.assertEqual(report["summary"]["failed"], 0)

    def test_job_ignoring_the_signal_is_killed_after_grace_period(self):
        with mock.patch.object(mail_batch, "INTERRUPT_GRACE_SEC", 1.0):
            report, elapsed = self._run_with_child(STUBBORN_CHILD)
        self.assertLess(elapsed, 10, "drain was not bounded by the grace period")
        job = report["jobs"][0]
        self.assertEqual(job["status"], "interrupted")
        self.assertIn("grace", job["error"])


class TestJobProcessRegistry(unittest.TestCase):
    def test_force_kill_terminates_registered_children(self):
        reg = mail_batch._JobProcessRegistry()
        import subprocess

        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            **mail_batch._child_popen_kwargs(),
        )
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        reg.add(proc)
        reg.kill_all()
        self.assertIsNotNone(proc.wait(10))

    def test_process_started_after_interrupt_is_stopped_immediately(self):
        reg = mail_batch._JobProcessRegistry()
        reg.interrupt(grace_sec=5)
        import subprocess

        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            **mail_batch._child_popen_kwargs(),
        )
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        reg.add(proc)
        self.assertIsNotNone(proc.wait(10))
        reg.cancel_timer()


if __name__ == "__main__":
    unittest.main()
