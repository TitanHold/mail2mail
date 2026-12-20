#!/usr/bin/env python3
"""
tests/test_progress.py — Unit and end-to-end CLI tests for unified progress,
elapsed time, throughput, and ETA tracking across the entire mail2mail CLI.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from email.message import EmailMessage
from unittest import mock

# Ensure project root is on sys.path
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import mail2jmap
import mail_progress
import mail_validate
from mail_progress import (
    BatchEtaPredictor,
    CliProgressTracker,
    EtaPrediction,
    ThroughputHistoryStore,
    ThroughputProfile,
    WorkloadEstimate,
    compute_eta_seconds,
    compute_predictive_eta,
    estimate_workload,
    format_bytes,
    format_duration,
    format_eta,
)


def _make_sample_eml(idx: int, subject: str = "Test Message") -> bytes:
    msg = EmailMessage()
    msg["From"] = f"sender{idx}@example.com"
    msg["To"] = "recipient@example.com"
    msg["Date"] = "Mon, 10 Jun 2024 12:00:00 +0000"
    msg["Message-ID"] = f"<msg-{idx}@example.com>"
    msg["Subject"] = f"{subject} #{idx}"
    msg.set_content(f"Hello world body for message {idx}.\n")
    return msg.as_bytes()


def _make_sample_mbox(count: int) -> bytes:
    parts = []
    for i in range(1, count + 1):
        parts.append(b"From sender@example.com Mon Jun 10 12:00:00 2024\n")
        parts.append(_make_sample_eml(i))
        parts.append(b"\n")
    return b"".join(parts)


class TestProgressFormattingAndEta(unittest.TestCase):
    def test_format_duration_ranges(self):
        self.assertEqual(format_duration(None), "0.0s")
        self.assertEqual(format_duration(-1), "0.0s")
        self.assertEqual(format_duration(0.0), "0.0s")
        self.assertEqual(format_duration(0.45), "0.5s")
        self.assertEqual(format_duration(12), "12.0s")
        self.assertEqual(format_duration(65), "1m 05s")
        self.assertEqual(format_duration(3661), "1h 01m 01s")

    def test_format_eta(self):
        self.assertEqual(format_eta(None), "--")
        self.assertEqual(format_eta(0.0), "0s")
        self.assertEqual(format_eta(0.4), "<1s")
        self.assertEqual(format_eta(125.0), "2m 05s")
        self.assertEqual(format_eta(3660.0), "1h 01m")

    def test_format_bytes(self):
        self.assertEqual(format_bytes(512), "512 B")
        self.assertEqual(format_bytes(2048), "2.0 KB")
        self.assertEqual(format_bytes(5 * 1024 * 1024), "5.0 MB")
        self.assertEqual(format_bytes(2 * 1024**3), "2.0 GB")

    def test_compute_eta_seconds_blended_and_edge_cases(self):
        # Indeterminate total -> None
        self.assertIsNone(compute_eta_seconds(completed=10, total=None, elapsed_sec=5.0))
        # Already done -> 0.0
        self.assertEqual(compute_eta_seconds(completed=100, total=100, elapsed_sec=10.0), 0.0)
        # Zero elapsed -> None
        self.assertIsNone(compute_eta_seconds(completed=10, total=100, elapsed_sec=0.0))
        # Pure overall rate: 20 done in 10s = 2/s -> 80 remaining = 40s
        eta = compute_eta_seconds(completed=20, total=100, elapsed_sec=10.0)
        self.assertAlmostEqual(eta, 40.0, places=3)
        # Blended rate: overall 2/s (weight 0.6) + recent 4/s (weight 0.4) = 2.8/s -> 80/2.8
        eta_blend = compute_eta_seconds(
            completed=20,
            total=100,
            elapsed_sec=10.0,
            recent_rate=4.0,
        )
        self.assertAlmostEqual(eta_blend, 80.0 / 2.8, places=3)


class TestEstimateWorkload(unittest.TestCase):
    def test_estimate_eml_directory_tree(self):
        with tempfile.TemporaryDirectory() as td:
            inbox = os.path.join(td, "Inbox")
            os.makedirs(inbox)
            for i in range(1, 6):
                with open(os.path.join(inbox, f"m{i}.eml"), "wb") as f:
                    f.write(_make_sample_eml(i))
            est = estimate_workload(td)
            self.assertEqual(est.total_items, 5)
            self.assertGreater(est.total_bytes, 0)
            self.assertFalse(est.is_compressed)

    def test_estimate_maildir(self):
        with tempfile.TemporaryDirectory() as td:
            for sub in ("cur", "new", "tmp"):
                os.makedirs(os.path.join(td, sub))
            with open(os.path.join(td, "cur", "1001;2,S"), "wb") as f:
                f.write(_make_sample_eml(1))
            with open(os.path.join(td, "new", "1002"), "wb") as f:
                f.write(_make_sample_eml(2))
            est = estimate_workload(td)
            self.assertEqual(est.total_items, 2)
            self.assertGreater(est.total_bytes, 0)

    def test_estimate_single_mbox_and_gzipped_mbox(self):
        with tempfile.TemporaryDirectory() as td:
            mbox_path = os.path.join(td, "sample.mbox")
            raw = _make_sample_mbox(3)
            with open(mbox_path, "wb") as f:
                f.write(raw)
            est = estimate_workload(mbox_path)
            self.assertIsNone(est.total_items)
            self.assertEqual(est.total_bytes, len(raw))
            self.assertFalse(est.is_compressed)

            gz_path = os.path.join(td, "sample.mbox.gz")
            with gzip.open(gz_path, "wb") as f:
                f.write(raw)
            est_gz = estimate_workload(gz_path)
            self.assertIsNone(est_gz.total_items)
            self.assertTrue(est_gz.is_compressed)


class TestCliProgressTracker(unittest.TestCase):
    def test_tty_bar_and_eta_rendering(self):
        now = [100.0]
        buf = io.StringIO()
        tracker = CliProgressTracker(
            label="mail2eml",
            unit="msg",
            total=10,
            stream=buf,
            is_tty=True,
            min_interval_sec=0.0,
            clock=lambda: now[0],
        )
        now[0] = 102.0
        tracker.update(delta=5, bytes_delta=5000, detail="exported: 5")
        snap = tracker.snapshot()
        self.assertEqual(snap.completed, 5)
        self.assertEqual(snap.total, 10)
        self.assertAlmostEqual(snap.percent, 50.0, places=2)
        self.assertAlmostEqual(snap.eta_sec, 2.0, places=2)
        snap_dict = snap.to_dict()
        self.assertEqual(snap_dict["label"], "mail2eml")
        self.assertAlmostEqual(snap_dict["percent"], 50.0, places=2)
        out = buf.getvalue()
        self.assertIn("[mail2eml]", out)
        self.assertIn("[##########----------]", out)
        self.assertIn("50.0%", out)
        self.assertIn("ETA ", out)
        self.assertIn("exported: 5", out)

        tracker.log_line("standalone warning")
        self.assertIn("standalone warning\n", buf.getvalue())

        now[0] = 104.0
        tracker.update(delta=5, bytes_delta=5000, detail="exported: 10")
        tracker.finish(status="Done", detail="exported: 10")
        final_out = buf.getvalue()
        self.assertIn("Done", final_out)
        self.assertTrue(final_out.endswith("\n"))

    def test_non_tty_milestone_lines_and_finish(self):
        now = [0.0]
        buf = io.StringIO()
        tracker = CliProgressTracker(
            label="mail2mbox",
            unit="msg",
            total=4,
            stream=buf,
            is_tty=False,
            update_every=2,
            non_tty_interval_sec=100.0,
            clock=lambda: now[0],
        )
        now[0] = 1.0
        tracker.update(delta=1)
        self.assertEqual(buf.getvalue(), "")
        now[0] = 2.0
        tracker.update(delta=1)
        lines = buf.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("[mail2mbox]", lines[0])
        self.assertIn("2/4 msgs", lines[0])
        self.assertIn("50.0%", lines[0])
        self.assertIn("ETA ", lines[0])

        now[0] = 4.0
        tracker.update(delta=2)
        tracker.finish(status="Done")
        all_lines = buf.getvalue().strip().splitlines()
        self.assertTrue(any("Done" in ln for ln in all_lines))

    def test_disabled_tracker_writes_nothing(self):
        buf = io.StringIO()
        tracker = CliProgressTracker(label="test", total=5, stream=buf, is_tty=True, enabled=False)
        tracker.update(delta=3)
        tracker.clear_line()
        tracker.finish()
        self.assertEqual(buf.getvalue(), "")

    def test_thread_safety_concurrent_updates(self):
        buf = io.StringIO()
        tracker = CliProgressTracker(
            label="batch",
            unit="job",
            total=100,
            stream=buf,
            is_tty=False,
            update_every=25,
        )

        def worker():
            for _ in range(25):
                tracker.update(delta=1, bytes_delta=100)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        snap = tracker.snapshot()
        self.assertEqual(snap.completed, 100)
        self.assertEqual(snap.bytes_done, 10000)
        tracker.finish()
        self.assertIn("100/100 jobs", buf.getvalue())


class TestCliEndToEndProgress(unittest.TestCase):
    def _run_cli(self, *args: str, env_extra: dict | None = None) -> subprocess.CompletedProcess:
        script = os.path.join(PROJECT_ROOT, "mail2mail.py")
        env = os.environ.copy()
        env.setdefault("MAIL2MAIL_THROUGHPUT_HISTORY", "off")
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, script, *args],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )

    def test_eml_and_mbox_progress_and_no_progress(self):
        with tempfile.TemporaryDirectory() as td:
            src_mbox = os.path.join(td, "src.mbox")
            with open(src_mbox, "wb") as f:
                f.write(_make_sample_mbox(4))

            out_eml = os.path.join(td, "out_eml")
            res = self._run_cli("eml", src_mbox, out_eml, "--progress-every", "2")
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertIn("[mail2eml]", res.stdout)
            self.assertIn("Elapsed ", res.stdout)
            self.assertIn("Done", res.stdout)

            out_eml_quiet = os.path.join(td, "out_eml_quiet")
            res_np = self._run_cli("eml", src_mbox, out_eml_quiet, "--no-progress")
            self.assertEqual(res_np.returncode, 0, msg=res_np.stderr)
            self.assertNotIn("[mail2eml]", res_np.stdout)

            out_mbox = os.path.join(td, "out.mbox")
            res_mb = self._run_cli("mbox", out_eml, out_mbox, "--progress-every", "2")
            self.assertEqual(res_mb.returncode, 0, msg=res_mb.stderr)
            self.assertIn("[mail2mbox]", res_mb.stdout)
            self.assertIn("4/4 msgs", res_mb.stdout)

            out_mbox_np = os.path.join(td, "out_np.mbox")
            res_mb_np = self._run_cli("mbox", out_eml, out_mbox_np, "--no-progress")
            self.assertEqual(res_mb_np.returncode, 0, msg=res_mb_np.stderr)
            self.assertNotIn("[mail2mbox]", res_mb_np.stdout)

    def test_dry_run_progress_and_scan_duration(self):
        with tempfile.TemporaryDirectory() as td:
            src_dir = os.path.join(td, "src_eml")
            os.makedirs(src_dir)
            for i in range(1, 4):
                with open(os.path.join(src_dir, f"m{i}.eml"), "wb") as f:
                    f.write(_make_sample_eml(i))

            res = self._run_cli("eml", src_dir, "--dry-run")
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertIn("[dry-run]", res.stdout)
            self.assertIn("Scan Duration:", res.stdout)

            res_np = self._run_cli("eml", src_dir, "--dry-run", "--no-progress")
            self.assertEqual(res_np.returncode, 0, msg=res_np.stderr)
            self.assertNotIn("[dry-run]", res_np.stdout)

    def test_validate_cli_progress_on_stderr_and_json_clean(self):
        with tempfile.TemporaryDirectory() as td:
            src_mbox = os.path.join(td, "valid.mbox")
            with open(src_mbox, "wb") as f:
                f.write(_make_sample_mbox(3))

            res = self._run_cli("validate", src_mbox)
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertIn("[validate]", res.stderr)
            self.assertIn("Duration:", res.stdout)

            # --no-progress suppresses stderr progress
            res_np = self._run_cli("validate", src_mbox, "--no-progress")
            self.assertEqual(res_np.returncode, 0, msg=res_np.stderr)
            self.assertNotIn("[validate]", res_np.stderr)

            # --json keeps stdout pure JSON and suppresses stderr progress
            res_json = self._run_cli("validate", src_mbox, "--json")
            self.assertEqual(res_json.returncode, 0, msg=res_json.stderr)
            self.assertNotIn("[validate]", res_json.stderr)
            parsed = json.loads(res_json.stdout)
            self.assertTrue(parsed["valid"])
            self.assertIn("duration_sec", parsed["summary"])
            self.assertIn("messages_per_sec", parsed["summary"])

    def test_batch_cli_progress_on_stderr_and_json_clean(self):
        with tempfile.TemporaryDirectory() as td:
            src_mbox = os.path.join(td, "src.mbox")
            with open(src_mbox, "wb") as f:
                f.write(_make_sample_mbox(2))

            manifest = {
                "name": "Progress Test Batch",
                "jobs": [
                    {
                        "id": "job-eml",
                        "source": src_mbox,
                        "target": os.path.join(td, "out_eml"),
                    },
                    {
                        "id": "job-mbox",
                        "source": os.path.join(td, "out_eml"),
                        "target": os.path.join(td, "roundtrip.mbox"),
                        "depends_on": ["job-eml"],
                    },
                ],
            }
            manifest_path = os.path.join(td, "manifest.json")
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(manifest, f)

            res = self._run_cli("batch", manifest_path)
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertIn("[mail2batch]", res.stderr)
            self.assertIn("2/2 jobs", res.stderr)
            self.assertIn("MAIL2MAIL BATCH EXECUTION REPORT", res.stdout)

            res_np = self._run_cli("batch", manifest_path, "--no-progress")
            self.assertEqual(res_np.returncode, 0, msg=res_np.stderr)
            self.assertNotIn("[mail2batch]", res_np.stderr)

            res_json = self._run_cli("batch", manifest_path, "--json")
            self.assertEqual(res_json.returncode, 0, msg=res_json.stderr)
            self.assertNotIn("[mail2batch]", res_json.stderr)
            parsed = json.loads(res_json.stdout)
            self.assertEqual(parsed["status"], "success")
            self.assertEqual(parsed["summary"]["succeeded"], 2)

    def test_jmap_progress_without_log_file_and_no_progress(self):
        client = mail2jmap.JmapClient(
            session_url="https://jmap.example.com/session",
            token="test-token",
        )
        fake_mailboxes = [{"id": "mb1", "name": "Inbox", "totalEmails": 2}]
        fake_emails = [
            {
                "id": "e1",
                "mailboxIds": {"mb1": True},
                "subject": "Hi 1",
                "from": [{"email": "a@example.com"}],
                "receivedAt": "2024-06-10T10:00:00Z",
                "bodyValues": {"p1": {"value": "Body 1"}},
                "textBody": [{"partId": "p1"}],
            },
            {
                "id": "e2",
                "mailboxIds": {"mb1": True},
                "subject": "Hi 2",
                "from": [{"email": "b@example.com"}],
                "receivedAt": "2024-06-10T10:05:00Z",
                "bodyValues": {"p1": {"value": "Body 2"}},
                "textBody": [{"partId": "p1"}],
            },
        ]

        with (
            mock.patch.object(client, "list_mailboxes", return_value=fake_mailboxes),
            mock.patch.object(client, "query_emails", side_effect=[["e1", "e2"], []]),
            mock.patch.object(client, "get_emails", return_value=fake_emails),
        ):
            buf = io.StringIO()
            with mock.patch.object(sys, "stdout", buf):
                items = list(client.iter_all_items(show_progress=True))
            self.assertEqual(len(items), 2)
            out = buf.getvalue()
            self.assertIn("[mail2jmap]", out)
            self.assertIn("2/2 msgs", out)
            self.assertIn("Inbox", out)

        with (
            mock.patch.object(client, "list_mailboxes", return_value=fake_mailboxes),
            mock.patch.object(client, "query_emails", side_effect=[["e1", "e2"], []]),
            mock.patch.object(client, "get_emails", return_value=fake_emails),
        ):
            buf_quiet = io.StringIO()
            with mock.patch.object(sys, "stdout", buf_quiet):
                items = list(client.iter_all_items(show_progress=False))
            self.assertEqual(len(items), 2)
            self.assertEqual(buf_quiet.getvalue(), "")


class TestThroughputHistoryStore(unittest.TestCase):
    def test_persistence_reload_and_compound_key_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            hist_path = os.path.join(td, "history.json")
            store = ThroughputHistoryStore(path=hist_path, enabled=True)
            self.assertIsNone(store.get_profile("eml"))

            # Record a base eml run: 200 items, 200,000 bytes in 2.0s => 100 msg/s, 100 KB/s
            store.record_run("eml", items=200, bytes_done=200_000, duration_sec=2.0)

            # Reload from disk in a brand new instance
            reloaded = ThroughputHistoryStore(path=hist_path, enabled=True)
            prof_eml = reloaded.get_profile("eml")
            self.assertIsNotNone(prof_eml)
            self.assertEqual(prof_eml.runs, 1)
            self.assertAlmostEqual(prof_eml.ewma_item_rate, 100.0, places=2)
            self.assertAlmostEqual(prof_eml.ewma_byte_rate, 100_000.0, places=1)

            # Compound key "batch:eml" falls back to "eml" when not yet recorded directly
            fallback = reloaded.get_profile("batch:eml")
            self.assertIsNotNone(fallback)
            self.assertAlmostEqual(fallback.ewma_item_rate, 100.0, places=2)

            # Once "batch:eml" is recorded directly, it takes precedence over fallback
            reloaded.record_run("batch:eml", items=50, bytes_done=50_000, duration_sec=1.0)
            direct = reloaded.get_profile("batch:eml")
            self.assertIsNotNone(direct)
            self.assertAlmostEqual(direct.ewma_item_rate, 50.0, places=2)

    def test_outlier_winsorization_and_env_disable(self):
        with tempfile.TemporaryDirectory() as td:
            hist_path = os.path.join(td, "history.json")
            store = ThroughputHistoryStore(path=hist_path, enabled=True)
            # Establish stable baseline around 100 msg/s
            for _ in range(4):
                store.record_run("mbox", items=200, bytes_done=100_000, duration_sec=2.0)

            baseline = store.get_profile("mbox").ewma_item_rate
            self.assertAlmostEqual(baseline, 100.0, places=1)

            # Inject a massive 100x glitch outlier (10,000 msg/s)
            store.record_run("mbox", items=10_000, bytes_done=5_000_000, duration_sec=1.0)
            after_glitch = store.get_profile("mbox").ewma_item_rate
            # Winsorization caps outlier at 4x baseline => EWMA must stay well below 300 msg/s
            self.assertLess(after_glitch, 300.0)
            self.assertGreater(after_glitch, baseline)

            # Env var disabling
            with mock.patch.dict(os.environ, {"MAIL2MAIL_THROUGHPUT_HISTORY": "off"}):
                disabled = ThroughputHistoryStore.default()
                self.assertFalse(disabled.enabled)
                disabled.record_run("mbox", items=100, bytes_done=10_000, duration_sec=1.0)
                self.assertIsNone(disabled.get_profile("mbox"))

    def test_thread_safe_concurrent_recording(self):
        with tempfile.TemporaryDirectory() as td:
            hist_path = os.path.join(td, "concurrent_history.json")
            store = ThroughputHistoryStore(path=hist_path, enabled=True)

            def worker():
                for _ in range(5):
                    store.record_run("eml", items=50, bytes_done=25_000, duration_sec=0.5)

            threads = [threading.Thread(target=worker) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            reloaded = ThroughputHistoryStore(path=hist_path, enabled=True)
            prof = reloaded.get_profile("eml")
            self.assertIsNotNone(prof)
            self.assertEqual(prof.runs, 20)
            self.assertAlmostEqual(prof.ewma_item_rate, 100.0, places=1)

    def test_cross_process_concurrent_recording(self):
        with tempfile.TemporaryDirectory() as td:
            hist_path = os.path.join(td, "multiprocess_history.json")
            ready_dir = os.path.join(td, "ready")
            go_file = os.path.join(td, "go")
            os.makedirs(ready_dir)
            worker_code = "\n".join([
                "import os, sys, time",
                f"sys.path.insert(0, {PROJECT_ROOT!r})",
                "from mail_progress import ThroughputHistoryStore",
                "wid, hist_path, ready_dir, go_file, count = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5])",
                "open(os.path.join(ready_dir, wid), 'w', encoding='utf-8').close()",
                "deadline = time.monotonic() + 10.0",
                "while not os.path.exists(go_file) and time.monotonic() < deadline:",
                "    time.sleep(0.005)",
                "store = ThroughputHistoryStore(path=hist_path, enabled=True)",
                "for _ in range(count):",
                "    prof = store.record_run('eml', items=100, bytes_done=10000, duration_sec=1.0)",
                "    assert prof is not None",
            ])
            runs_each = 15
            procs = [
                subprocess.Popen(
                    [sys.executable, "-c", worker_code, f"w{i}", hist_path, ready_dir, go_file, str(runs_each)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for i in range(2)
            ]
            wait_deadline = time.monotonic() + 10.0
            while len(os.listdir(ready_dir)) < 2 and time.monotonic() < wait_deadline:
                time.sleep(0.01)
            with open(go_file, "w", encoding="utf-8") as fh:
                fh.write("go\n")

            for p in procs:
                out, err = p.communicate(timeout=30)
                self.assertEqual(p.returncode, 0, msg=err or out)

            reloaded = ThroughputHistoryStore(path=hist_path, enabled=True)
            prof = reloaded.get_profile("eml")
            self.assertIsNotNone(prof)
            self.assertEqual(prof.runs, runs_each * 2)
            self.assertTrue(os.path.isfile(hist_path + ".lock"))

    def test_history_lock_timeout_and_unavailable_graceful(self):
        from contextlib import contextmanager

        with tempfile.TemporaryDirectory() as td:
            hist_path = os.path.join(td, "locked_history.json")
            store = ThroughputHistoryStore(path=hist_path, enabled=True)
            store.record_run("eml", items=100, bytes_done=1000, duration_sec=1.0)
            before = open(hist_path, "rb").read()

            @contextmanager
            def fake_timeout(_path, _timeout=5.0):
                yield "timeout"

            with mock.patch.object(mail_progress, "_history_file_lock", fake_timeout):
                self.assertIsNone(store.record_run("eml", items=50, bytes_done=500, duration_sec=1.0))
            self.assertEqual(open(hist_path, "rb").read(), before)

            @contextmanager
            def fake_unavailable(_path, _timeout=5.0):
                yield "unavailable"

            with mock.patch.object(mail_progress, "_history_file_lock", fake_unavailable):
                prof = store.record_run("eml", items=100, bytes_done=1000, duration_sec=1.0)
            self.assertIsNotNone(prof)
            self.assertEqual(prof.runs, 2)

            if os.name == "posix":
                import fcntl

                lock_path = hist_path + ".lock"
                with open(lock_path, "a+", encoding="utf-8") as lock_fh:
                    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    try:
                        with mail_progress._history_file_lock(hist_path, timeout_sec=0.05) as state:
                            self.assertEqual(state, "timeout")
                    finally:
                        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

    def test_profile_count_cap_evicts_oldest_and_lru(self):
        with tempfile.TemporaryDirectory() as td:
            hist_path = os.path.join(td, "capped_profiles.json")
            profiles = {}
            for i in range(mail_progress.MAX_HISTORY_PROFILES):
                ts = "2020-01-01T00:00:00Z" if i == 5 else f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}Z"
                profiles[f"op-{i:03d}"] = {
                    "runs": 1,
                    "ewma_item_rate": 10.0,
                    "ewma_byte_rate": 100.0,
                    "avg_bytes_per_item": 10.0,
                    "avg_duration_sec": 1.0,
                    "updated_at_utc": ts,
                    "recent_samples": [{"recorded_at_utc": ts, "item_rate": 10.0}],
                }
            with open(hist_path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump({"version": "1.0", "profiles": profiles}, fh)

            store = ThroughputHistoryStore(path=hist_path, enabled=True)
            # Adding one new key must evict op-005 (oldest updated_at_utc)
            store.record_run("op-new", items=10, bytes_done=100, duration_sec=1.0)
            with open(hist_path, "r", encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertEqual(len(saved["profiles"]), mail_progress.MAX_HISTORY_PROFILES)
            self.assertNotIn("op-005", saved["profiles"])
            self.assertIn("op-new", saved["profiles"])
            # Refresh op-000 then add another new key; op-001 (not refreshed op-000) should be evicted
            store.record_run("op-000", items=10, bytes_done=100, duration_sec=1.0)
            store.record_run("op-new-2", items=10, bytes_done=100, duration_sec=1.0)
            with open(hist_path, "r", encoding="utf-8") as fh:
                saved2 = json.load(fh)
            self.assertEqual(len(saved2["profiles"]), mail_progress.MAX_HISTORY_PROFILES)
            self.assertIn("op-000", saved2["profiles"])
            self.assertNotIn("op-001", saved2["profiles"])
            self.assertIn("op-new-2", saved2["profiles"])

    def test_operation_key_length_cap(self):
        with tempfile.TemporaryDirectory() as td:
            hist_path = os.path.join(td, "keylen.json")
            ok_key = "k" * mail_progress.MAX_OPERATION_KEY_LEN
            too_long = "k" * (mail_progress.MAX_OPERATION_KEY_LEN + 1)
            with open(hist_path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(
                    {
                        "version": "1.0",
                        "profiles": {
                            too_long: {"runs": 3, "recent_samples": []},
                            ok_key: {"runs": 2, "ewma_item_rate": 5.0, "recent_samples": []},
                        },
                    },
                    fh,
                )

            store = ThroughputHistoryStore(path=hist_path, enabled=True)
            self.assertIsNone(store.get_profile(too_long))
            self.assertIsNotNone(store.get_profile(ok_key))
            self.assertIsNone(store.record_run(too_long, items=10, bytes_done=100, duration_sec=1.0))
            updated = store.record_run(ok_key, items=10, bytes_done=100, duration_sec=1.0)
            self.assertIsNotNone(updated)
            self.assertEqual(updated.runs, 3)

    def test_oversized_and_corrupt_files_not_silently_overwritten(self):
        with tempfile.TemporaryDirectory() as td:
            # 1. Oversized file (> MAX_HISTORY_FILE_BYTES) is left untouched and clears in-memory state
            big_path = os.path.join(td, "oversized.json")
            store = ThroughputHistoryStore(path=big_path, enabled=True)
            store.record_run("eml", items=10, bytes_done=100, duration_sec=1.0)
            self.assertIsNotNone(store.get_profile("eml"))

            big_payload = b"x" * (mail_progress.MAX_HISTORY_FILE_BYTES + 128)
            with open(big_path, "wb") as fh:
                fh.write(big_payload)
            self.assertIsNone(store.record_run("eml", items=10, bytes_done=100, duration_sec=1.0))
            self.assertIsNone(store.get_profile("eml"))
            self.assertEqual(os.path.getsize(big_path), len(big_payload))

            # 2. Corrupt JSON file is left untouched
            bad_path = os.path.join(td, "corrupt.json")
            raw_bad = b"{corrupt json!"
            with open(bad_path, "wb") as fh:
                fh.write(raw_bad)
            bad_store = ThroughputHistoryStore(path=bad_path, enabled=True)
            self.assertIsNone(bad_store.record_run("mbox", items=10, bytes_done=100, duration_sec=1.0))
            with open(bad_path, "rb") as fh:
                self.assertEqual(fh.read(), raw_bad)

            # 3. Hand-edited recent_samples list is trimmed on load
            trim_path = os.path.join(td, "trim.json")
            many_samples = [
                {"item_rate": float(i + 1), "recorded_at_utc": "2026-01-01T00:00:00Z"}
                for i in range(mail_progress.MAX_HISTORY_SAMPLES_PER_OP + 20)
            ]
            with open(trim_path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump({"version": "1.0", "profiles": {"eml": {"runs": 50, "recent_samples": many_samples}}}, fh)
            trim_store = ThroughputHistoryStore(path=trim_path, enabled=True)
            self.assertEqual(
                len(trim_store._profiles["eml"]["recent_samples"]),
                mail_progress.MAX_HISTORY_SAMPLES_PER_OP,
            )

    def test_save_enforces_serialized_size_fsync_win_long_path_and_lf(self):
        with tempfile.TemporaryDirectory() as td:
            hist_path = os.path.join(td, "save_hygiene.json")
            store = ThroughputHistoryStore(path=hist_path, enabled=True)
            with (
                mock.patch.object(mail_progress.os, "fsync", wraps=os.fsync) as mock_fsync,
                mock.patch.object(mail_progress, "win_long_path", wraps=mail_progress.win_long_path) as mock_wlp,
            ):
                store.record_run("eml", items=10, bytes_done=100, duration_sec=1.0)
            self.assertTrue(mock_fsync.called)
            self.assertGreaterEqual(mock_wlp.call_count, 3)
            with open(hist_path, "rb") as fh:
                raw = fh.read()
            self.assertNotIn(b"\r\n", raw)
            self.assertIn(b"\n", raw)

            # Serialized size cap evicts oldest profiles instead of exceeding MAX_HISTORY_FILE_BYTES
            with mock.patch.object(mail_progress, "MAX_HISTORY_FILE_BYTES", 1024):
                store._persist_blocked = False
                store._profiles = {
                    f"op-{i}": {
                        "runs": 1,
                        "updated_at_utc": f"2026-01-01T00:00:{i:02d}Z",
                        "recent_samples": [{"item_rate": 10.0, "note": "x" * 200}],
                    }
                    for i in range(6)
                }
                store._save_locked()
            self.assertLessEqual(os.path.getsize(hist_path), 1024)
            with open(hist_path, "r", encoding="utf-8") as fh:
                shrunk = json.load(fh)
            self.assertIn("op-5", shrunk["profiles"])
            self.assertNotIn("op-0", shrunk["profiles"])

            # Single profile exceeding MAX_HISTORY_FILE_BYTES is refused without overwriting file
            before = open(hist_path, "rb").read()
            with mock.patch.object(mail_progress, "MAX_HISTORY_FILE_BYTES", 128):
                store._profiles = {
                    "only": {
                        "runs": 1,
                        "updated_at_utc": "2026-01-01T00:00:00Z",
                        "recent_samples": [{"note": "x" * 500}],
                    }
                }
                store._save_locked()
            self.assertEqual(open(hist_path, "rb").read(), before)


class TestPredictiveEtaAlgorithm(unittest.TestCase):
    def test_cold_start_historical_only_prediction(self):
        prof = ThroughputProfile(
            operation_key="eml",
            runs=4,
            ewma_item_rate=100.0,
            ewma_byte_rate=100_000.0,
            avg_bytes_per_item=1000.0,
            avg_duration_sec=10.0,
            rate_cv=0.15,
        )
        pred = compute_predictive_eta(
            completed_items=0,
            total_items=500,
            bytes_done=0,
            total_bytes=500_000,
            elapsed_sec=0.0,
            historical_profile=prof,
        )
        self.assertIsNotNone(pred.eta_sec)
        self.assertAlmostEqual(pred.eta_sec, 5.0, places=2)
        self.assertEqual(pred.remaining_items, 500)
        self.assertEqual(pred.remaining_bytes, 500_000)
        self.assertEqual(pred.confidence, "historical")
        self.assertEqual(pred.basis, "items+bytes")
        self.assertAlmostEqual(pred.prior_weight, 1.0, places=3)
        self.assertLessEqual(pred.eta_low_sec, pred.eta_sec)
        self.assertGreaterEqual(pred.eta_high_sec, pred.eta_sec)

    def test_empirical_bayes_shrinkage_decays_prior_as_live_evidence_grows(self):
        # Historical prior: 100 msg/s; live run is actually 200 msg/s
        prof = ThroughputProfile(
            operation_key="eml",
            runs=5,
            ewma_item_rate=100.0,
            ewma_byte_rate=None,
            avg_bytes_per_item=None,
            avg_duration_sec=10.0,
        )
        early = compute_predictive_eta(
            completed_items=20,
            total_items=1000,
            elapsed_sec=0.1,  # 200 msg/s live, very little evidence
            ewma_item_rate=200.0,
            historical_profile=prof,
        )
        late = compute_predictive_eta(
            completed_items=600,
            total_items=1000,
            elapsed_sec=3.0,  # 200 msg/s live, strong evidence
            ewma_item_rate=200.0,
            historical_profile=prof,
        )
        self.assertGreater(early.prior_weight, late.prior_weight)
        # Early effective rate is pulled toward 100; late is much closer to 200
        self.assertLess(early.effective_item_rate, late.effective_item_rate)
        self.assertGreater(late.effective_item_rate, 175.0)
        self.assertEqual(late.confidence, "high")

    def test_dual_item_and_byte_blending_and_completion(self):
        # 50 items left at 10 items/s => 5s; 100 KB left at 10 KB/s => 10s
        # Blended = 5 * 0.55 + 10 * 0.45 = 7.25s
        pred = compute_predictive_eta(
            completed_items=50,
            total_items=100,
            bytes_done=50_000,
            total_bytes=150_000,
            elapsed_sec=5.0,
        )
        self.assertEqual(pred.basis, "items+bytes")
        self.assertAlmostEqual(pred.eta_sec, 7.25, places=2)

        done_pred = compute_predictive_eta(
            completed_items=100,
            total_items=100,
            elapsed_sec=10.0,
        )
        self.assertEqual(done_pred.eta_sec, 0.0)
        self.assertEqual(done_pred.eta_low_sec, 0.0)
        self.assertEqual(done_pred.eta_high_sec, 0.0)
        self.assertEqual(done_pred.confidence, "high")


class TestCliProgressTrackerPredictive(unittest.TestCase):
    def test_cold_start_initial_estimate_and_history_recording(self):
        with tempfile.TemporaryDirectory() as td:
            hist_path = os.path.join(td, "eta_hist.json")
            store = ThroughputHistoryStore(path=hist_path, enabled=True)
            store.record_run("eml", items=200, bytes_done=200_000, duration_sec=2.0)  # 100 msg/s

            now = [10.0]
            buf = io.StringIO()
            tracker = CliProgressTracker(
                label="mail2eml",
                unit="msg",
                total=500,
                total_bytes=500_000,
                stream=buf,
                is_tty=False,
                update_every=100,
                non_tty_interval_sec=100.0,
                clock=lambda: now[0],
                operation_key="eml",
                history_store=store,
            )
            tracker.render_initial_estimate(detail="starting...")
            init_out = buf.getvalue()
            self.assertIn("ETA ~5s", init_out)
            self.assertIn("(500 rem)", init_out)
            self.assertIn("starting...", init_out)

            # Advance and update
            now[0] = 12.0
            tracker.update(delta=200, bytes_delta=200_000, detail="exported: 200")
            snap = tracker.snapshot()
            self.assertEqual(snap.remaining_items, 300)
            self.assertIsNotNone(snap.eta_sec)
            self.assertIsNotNone(snap.eta_low_sec)
            self.assertIsNotNone(snap.eta_high_sec)
            self.assertIn("eta_confidence", snap.to_dict())

            # Finish successfully -> records run #2 in history store
            now[0] = 15.0
            tracker.update(delta=300, bytes_delta=300_000)
            tracker.finish(status="Done")
            self.assertEqual(store.get_profile("eml").runs, 2)

            # Failed run must NOT pollute throughput history
            failed_tracker = CliProgressTracker(
                label="mail2eml",
                unit="msg",
                total=100,
                stream=io.StringIO(),
                is_tty=False,
                clock=lambda: now[0],
                operation_key="eml",
                history_store=store,
            )
            now[0] = 16.0
            failed_tracker.update(delta=10)
            failed_tracker.finish(status="Failed")
            self.assertEqual(store.get_profile("eml").runs, 2)

    def test_batch_dag_override_formats_remaining_msgs(self):
        buf = io.StringIO()
        tracker = CliProgressTracker(
            label="mail2batch",
            unit="job",
            total=3,
            stream=buf,
            is_tty=False,
            update_every=1,
            use_history=False,
            record_history=False,
        )
        override = EtaPrediction(
            eta_sec=42.0,
            eta_low_sec=35.0,
            eta_high_sec=50.0,
            remaining_items=1250,
            prior_weight=1.0,
            confidence="historical",
            basis="batch_dag",
        )
        tracker.set_override_prediction(override)
        tracker.render_initial_estimate(detail="queued: 3 jobs")
        out = buf.getvalue()
        self.assertIn("ETA ~42s", out)
        self.assertIn("(1,250 msgs rem)", out)


class TestBatchEtaPredictor(unittest.TestCase):
    def _make_store(self, td: str) -> ThroughputHistoryStore:
        store = ThroughputHistoryStore(path=os.path.join(td, "batch_hist.json"), enabled=True)
        # 100 msg/s for eml, 50 msg/s for pst
        store.record_run("batch:eml", items=1000, bytes_done=0, duration_sec=10.0)
        store.record_run("batch:pst", items=500, bytes_done=0, duration_sec=10.0)
        return store

    def test_heterogeneous_workloads_and_live_calibration(self):
        with tempfile.TemporaryDirectory() as td:
            store = self._make_store(td)
            now = [0.0]
            jobs = [
                {"id": "small", "target_format": "eml", "source": "", "depends_on": []},
                {"id": "large", "target_format": "eml", "source": "", "depends_on": []},
            ]
            workloads = {
                "small": WorkloadEstimate(total_items=100),   # hist pred = 1.0s
                "large": WorkloadEstimate(total_items=1000),  # hist pred = 10.0s
            }
            pred = BatchEtaPredictor(
                jobs=jobs,
                concurrency=1,
                history_store=store,
                workloads=workloads,
                clock=lambda: now[0],
            )
            init = pred.predict()
            self.assertTrue(init.used_historical_throughput)
            self.assertEqual(init.remaining_items, 1100)
            self.assertAlmostEqual(init.eta_sec, 11.0, places=1)

            # Run small job; suppose it actually took 2.0s (2x slower than historical 1.0s)
            pred.mark_started("small")
            now[0] = 2.0
            pred.mark_completed("small", duration_sec=2.0, succeeded=True, record_history=False)

            mid = pred.predict()
            self.assertEqual(mid.remaining_items, 1000)
            self.assertGreater(mid.calibration_factor, 1.3)
            # Calibrated ETA for large job must be scaled up above uncalibrated 10.0s
            self.assertGreater(mid.eta_sec, 13.0)

    def test_concurrency_dag_and_pst_serialization(self):
        with tempfile.TemporaryDirectory() as td:
            store = self._make_store(td)
            workloads = {
                "j1": WorkloadEstimate(total_items=1000),  # eml: 10s, pst: 20s
                "j2": WorkloadEstimate(total_items=1000),  # eml: 10s, pst: 20s
            }
            # 1. Independent EML jobs with concurrency=2 overlap -> makespan ~10s (vs 20s at concurrency=1)
            eml_jobs = [
                {"id": "j1", "target_format": "eml", "source": "", "depends_on": []},
                {"id": "j2", "target_format": "eml", "source": "", "depends_on": []},
            ]
            p_seq = BatchEtaPredictor(eml_jobs, concurrency=1, history_store=store, workloads=workloads)
            p_par = BatchEtaPredictor(eml_jobs, concurrency=2, history_store=store, workloads=workloads)
            self.assertAlmostEqual(p_seq.predict().eta_sec, 20.0, places=1)
            self.assertAlmostEqual(p_par.predict().eta_sec, 10.0, places=1)

            # 2. Dependent DAG jobs cannot overlap even with concurrency=4 -> makespan ~20s
            dag_jobs = [
                {"id": "j1", "target_format": "eml", "source": "", "depends_on": []},
                {"id": "j2", "target_format": "eml", "source": "", "depends_on": ["j1"]},
            ]
            p_dag = BatchEtaPredictor(dag_jobs, concurrency=4, history_store=store, workloads=workloads)
            self.assertAlmostEqual(p_dag.predict().eta_sec, 20.0, places=1)

            # 3. PST jobs serialize on single Outlook COM lane even with concurrency=4 -> 20s + 20s = 40s
            pst_jobs = [
                {"id": "j1", "target_format": "pst", "source": "", "depends_on": []},
                {"id": "j2", "target_format": "pst", "source": "", "depends_on": []},
            ]
            p_pst = BatchEtaPredictor(pst_jobs, concurrency=4, history_store=store, workloads=workloads)
            self.assertAlmostEqual(p_pst.predict().eta_sec, 40.0, places=1)


class TestCliEndToEndPredictiveEta(unittest.TestCase):
    def _run_cli(self, *args: str) -> subprocess.CompletedProcess:
        script = os.path.join(PROJECT_ROOT, "mail2mail.py")
        return subprocess.run(
            [sys.executable, script, *args],
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_conversion_cli_eta_history_and_no_eta_history(self):
        with tempfile.TemporaryDirectory() as td:
            src_dir = os.path.join(td, "src_eml")
            os.makedirs(src_dir)
            for i in range(1, 7):
                with open(os.path.join(src_dir, f"m{i}.eml"), "wb") as f:
                    f.write(_make_sample_eml(i))

            hist_path = os.path.join(td, "cli_eta_history.json")
            # Run 1: records throughput into hist_path
            out_mbox_1 = os.path.join(td, "out1.mbox")
            res1 = self._run_cli("mbox", src_dir, out_mbox_1, "--progress-every", "3", "--eta-history", hist_path)
            self.assertEqual(res1.returncode, 0, msg=res1.stderr)
            self.assertTrue(os.path.isfile(hist_path))

            store = ThroughputHistoryStore(path=hist_path, enabled=True)
            prof = store.get_profile("mbox")
            self.assertIsNotNone(prof)
            self.assertGreaterEqual(prof.runs, 1)

            # Run 2: uses historical throughput for immediate cold-start ETA before first message finishes
            out_mbox_2 = os.path.join(td, "out2.mbox")
            res2 = self._run_cli("mbox", src_dir, out_mbox_2, "--progress-every", "3", "--eta-history", hist_path)
            self.assertEqual(res2.returncode, 0, msg=res2.stderr)
            self.assertIn("starting...", res2.stdout)
            self.assertIn("ETA ~", res2.stdout)
            self.assertIn("(6 rem)", res2.stdout)

            # Run with --no-eta-history must not create a history file
            unused_hist = os.path.join(td, "should_not_exist.json")
            out_mbox_3 = os.path.join(td, "out3.mbox")
            res3 = self._run_cli("mbox", src_dir, out_mbox_3, "--eta-history", unused_hist, "--no-eta-history")
            self.assertEqual(res3.returncode, 0, msg=res3.stderr)
            self.assertFalse(os.path.exists(unused_hist))

    def test_batch_cli_predictive_eta_history_and_json_report(self):
        with tempfile.TemporaryDirectory() as td:
            src_dir = os.path.join(td, "src_eml")
            os.makedirs(src_dir)
            for i in range(1, 5):
                with open(os.path.join(src_dir, f"m{i}.eml"), "wb") as f:
                    f.write(_make_sample_eml(i))

            hist_path = os.path.join(td, "batch_eta_history.json")
            # Seed historical batch throughput so cold-start prediction triggers immediately
            store = ThroughputHistoryStore(path=hist_path, enabled=True)
            store.record_run("batch:mbox", items=100, bytes_done=50_000, duration_sec=10.0)
            store.record_run("batch:eml", items=100, bytes_done=50_000, duration_sec=10.0)

            manifest = {
                "name": "Predictive ETA Batch",
                "jobs": [
                    {
                        "id": "to-mbox",
                        "source": src_dir,
                        "target": os.path.join(td, "archive.mbox"),
                    },
                    {
                        "id": "to-eml",
                        "source": src_dir,
                        "target": os.path.join(td, "copy_eml"),
                    },
                ],
            }
            manifest_path = os.path.join(td, "manifest.json")
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(manifest, f)

            # Human-readable run emits cold-start predictive ETA on stderr and Predictive line in report
            res = self._run_cli("batch", manifest_path, "--eta-history", hist_path)
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertIn("[mail2batch]", res.stderr)
            self.assertIn("ETA ~", res.stderr)
            self.assertIn("msgs rem", res.stderr)
            self.assertIn("Predictive:", res.stdout)

            # JSON report includes structured predictive_eta summary
            res_json = self._run_cli("batch", manifest_path, "--eta-history", hist_path, "--json")
            self.assertEqual(res_json.returncode, 0, msg=res_json.stderr)
            parsed = json.loads(res_json.stdout)
            self.assertEqual(parsed["status"], "success")
            self.assertIn("predictive_eta", parsed)
            pe = parsed["predictive_eta"]
            self.assertTrue(pe["used_historical_throughput"])
            self.assertIsNotNone(pe["initial_eta_sec"])
            self.assertEqual(pe["total_estimated_items"], 8)
            self.assertGreaterEqual(pe["completed_items"], 8)

            # --no-eta-history disables both lookup and persistence
            unused_hist = os.path.join(td, "batch_no_hist.json")
            res_no_hist = self._run_cli("batch", manifest_path, "--eta-history", unused_hist, "--no-eta-history", "--json")
            self.assertEqual(res_no_hist.returncode, 0, msg=res_no_hist.stderr)
            parsed_nh = json.loads(res_no_hist.stdout)
            self.assertFalse(parsed_nh["predictive_eta"]["used_historical_throughput"])
            self.assertFalse(os.path.exists(unused_hist))


class TestDefaultClockResolution(unittest.TestCase):
    """Fast runs must measure a non-zero duration on every platform.

    time.monotonic() on Windows before Python 3.13 advances in ~15.6 ms steps, so a
    sub-tick conversion measured 0 s and its ETA history was silently skipped (the
    intermittent Windows failure of test_conversion_cli_eta_history_and_no_eta_history).
    """

    def test_default_clocks_are_high_resolution(self):
        tracker = CliProgressTracker(total=1, label="t", operation_key="eml", enabled=False)
        predictor = BatchEtaPredictor([], concurrency=1)
        self.assertIs(tracker._clock, time.perf_counter)
        self.assertIs(predictor._clock, time.perf_counter)
        self.assertLessEqual(time.get_clock_info("perf_counter").resolution, 1e-3)


if __name__ == "__main__":
    unittest.main()
