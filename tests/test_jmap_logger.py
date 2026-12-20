#!/usr/bin/env python3
"""
tests/test_jmap_logger.py — Unit & Integration Tests for Dedicated JMAP Operations Logging.

Verifies:
  1. Structured JSONL log schema, level filtering, secret/Bearer redaction, and latency percentiles.
  2. Live JMAP sync capturing session_discovery, api_call response times, sync_progress,
     folder_sync_complete, and sync_complete + summary JSON file.
  3. Structured reconciliation error logging:
     - EMAIL_QUERY_GET_MISMATCH (missing / notFound IDs)
     - FOLDER_COUNT_MISMATCH (server totalEmails vs queried count)
     - METHOD_ERROR_RESPONSE (RFC 8620 error tuple)
     - ATTACHMENT_BLOB_MISSING (HTTP 404 on downloadUrl)
     - CHECKPOINT_LOAD_ERROR (corrupt checkpoint JSON)
     - Failed session discovery / HTTP 500 logging
  4. CLI flags (--log-file, --log-summary, --log-level) via mail2jmap.main().
"""

from __future__ import annotations

import errno
import http.server
import json
import os
import shutil
import tempfile
import threading
import unittest
from typing import Any

import jmap_logger
import mail2jmap
from jmap_logger import JmapOperationLogger, load_jmap_log, summarize_jmap_log


class _FaultyJmapHandler(http.server.BaseHTTPRequestHandler):
    """Configurable mock JMAP server supporting normal sync and reconciliation faults."""

    mode = "normal"  # "normal" | "reconciliation_faults" | "server_500"

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send_json(self, code: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/jmap/session":
            if self.mode == "server_500":
                self._send_json(500, {"detail": "Simulated JMAP backend failure"})
                return
            self._send_json(
                200,
                {
                    "capabilities": {
                        "urn:ietf:params:jmap:core": {},
                        "urn:ietf:params:jmap:mail": {},
                    },
                    "accounts": {"acc_log_test": {"name": "ops@example.com"}},
                    "primaryAccounts": {"urn:ietf:params:jmap:mail": "acc_log_test"},
                    "apiUrl": f"http://127.0.0.1:{self.server.server_port}/jmap/api",
                    "downloadUrl": f"http://127.0.0.1:{self.server.server_port}/jmap/download/{{accountId}}/{{blobId}}/{{name}}",
                },
            )
            return

        if self.path.startswith("/jmap/download/"):
            if "missing_blob" in self.path:
                self.send_response(404)
                self.end_headers()
                return
            blob = b"Hello attachment payload"
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(blob)))
            self.end_headers()
            self.wfile.write(blob)
            return

        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        if self.path != "/jmap/api":
            self.send_response(404)
            self.end_headers()
            return

        length = int(self.headers.get("Content-Length", 0))
        req = json.loads(self.rfile.read(length).decode("utf-8"))
        responses = []

        for method_name, args, tag in req.get("methodCalls", []):
            if method_name == "Mailbox/get":
                claimed_total = 5 if self.mode == "reconciliation_faults" else 2
                responses.append([
                    "Mailbox/get",
                    {
                        "accountId": "acc_log_test",
                        "state": "s1",
                        "list": [
                            {"id": "mb_inbox", "name": "Inbox", "totalEmails": claimed_total},
                        ],
                    },
                    tag,
                ])
            elif method_name == "Email/query":
                ids = ["m_001", "m_002"]
                responses.append([
                    "Email/query",
                    {"accountId": "acc_log_test", "ids": ids, "total": len(ids)},
                    tag,
                ])
            elif method_name == "Email/get":
                if self.mode == "reconciliation_faults":
                    # Return only m_001 (m_002 missing/notFound), attach a 404 blob, plus an RFC 8620 error tuple
                    responses.append([
                        "Email/get",
                        {
                            "accountId": "acc_log_test",
                            "list": [
                                {
                                    "id": "m_001",
                                    "mailboxIds": {"mb_inbox": True},
                                    "keywords": {"$seen": True},
                                    "receivedAt": "2026-11-07T10:00:00Z",
                                    "messageId": ["<m001@example.com>"],
                                    "subject": "Item With Missing Attachment Blob",
                                    "from": [{"email": "alice@example.com"}],
                                    "to": [{"email": "bob@example.com"}],
                                    "textBody": [{"partId": "t1"}],
                                    "bodyValues": {"t1": {"value": "Body 1"}},
                                    "attachments": [
                                        {
                                            "blobId": "missing_blob_404",
                                            "name": "lost.pdf",
                                            "type": "application/pdf",
                                        }
                                    ],
                                }
                            ],
                            "notFound": ["m_002"],
                        },
                        tag,
                    ])
                    responses.append([
                        "error",
                        {"type": "serverPartialFail", "description": "Simulated partial shard error"},
                        tag,
                    ])
                else:
                    responses.append([
                        "Email/get",
                        {
                            "accountId": "acc_log_test",
                            "list": [
                                {
                                    "id": "m_001",
                                    "mailboxIds": {"mb_inbox": True},
                                    "keywords": {"$seen": True},
                                    "receivedAt": "2026-11-07T10:00:00Z",
                                    "messageId": ["<m001@example.com>"],
                                    "subject": "First Logged JMAP Message",
                                    "from": [{"email": "alice@example.com"}],
                                    "to": [{"email": "bob@example.com"}],
                                    "textBody": [{"partId": "t1"}],
                                    "bodyValues": {"t1": {"value": "Body 1"}},
                                    "attachments": [
                                        {
                                            "blobId": "ok_blob_1",
                                            "name": "note.txt",
                                            "type": "text/plain",
                                        }
                                    ],
                                },
                                {
                                    "id": "m_002",
                                    "mailboxIds": {"mb_inbox": True},
                                    "keywords": {"$flagged": True},
                                    "receivedAt": "2026-11-07T11:00:00Z",
                                    "messageId": ["<m002@example.com>"],
                                    "subject": "Second Logged JMAP Message",
                                    "from": [{"email": "carol@example.com"}],
                                    "to": [{"email": "bob@example.com"}],
                                    "textBody": [{"partId": "t2"}],
                                    "bodyValues": {"t2": {"value": "Body 2"}},
                                    "attachments": [],
                                },
                            ],
                        },
                        tag,
                    ])

        self._send_json(
            200,
            {
                "using": ["urn:ietf:params:jmap:core", "urn:ietf:params:jmap:mail"],
                "methodResponses": responses,
            },
        )


class TestJmapOperationLogger(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = http.server.HTTPServer(("127.0.0.1", 0), _FaultyJmapHandler)
        cls.port = cls.server.server_port
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        _FaultyJmapHandler.mode = "normal"
        self.temp_dir = tempfile.mkdtemp(prefix="test_jmap_logger_")
        self.session_url = f"http://127.0.0.1:{self.port}/jmap/session"

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_redaction_and_latency_percentiles(self) -> None:
        log_path = os.path.join(self.temp_dir, "unit.jsonl")
        summary_path = os.path.join(self.temp_dir, "summary.json")
        secret_tok = "fmu1-super-secret-token-9999"

        with JmapOperationLogger(log_file=log_path, summary_file=summary_path, secrets=[secret_tok]) as jlog:
            for ms in (10.0, 20.0, 30.0, 40.0, 100.0):
                jlog.log_api_call(
                    http_method="POST",
                    url=f"https://user:pass@api.fastmail.com/jmap/api?token={secret_tok}&foo=bar",
                    duration_ms=ms,
                    ok=True,
                    http_status=200,
                    jmap_methods=["Email/get"],
                    request_bytes=128,
                    response_bytes=512,
                )
            jlog.log_reconciliation_error(
                code="SAMPLE_ERR",
                message=f"Auth header Bearer {secret_tok} leaked in debug trace",
            )
            summary = jlog.log_sync_complete()

        # Verify zero secret leakage on disk
        with open(log_path, "r", encoding="utf-8") as fh:
            raw_text = fh.read()
        self.assertNotIn(secret_tok, raw_text)
        self.assertNotIn("user:pass", raw_text)
        self.assertIn("<REDACTED>", raw_text)

        # Verify latency math
        overall = summary["api_metrics"]["overall"]
        self.assertEqual(overall["count"], 5)
        self.assertEqual(overall["min_ms"], 10.0)
        self.assertEqual(overall["p50_ms"], 30.0)
        self.assertEqual(overall["max_ms"], 100.0)
        self.assertEqual(overall["avg_ms"], 40.0)
        self.assertEqual(summary["reconciliation"]["error_count"], 1)
        self.assertEqual(summary["status"], "completed_with_errors")
        self.assertTrue(os.path.isfile(summary_path))

    def test_log_level_filtering(self) -> None:
        log_path = os.path.join(self.temp_dir, "warn_only.jsonl")
        with JmapOperationLogger(log_file=log_path, min_level="WARN") as jlog:
            jlog.log_api_call("GET", "https://api.fastmail.com/jmap/session", 12.5, ok=True, http_status=200)
            jlog.log_reconciliation_error("WARN_CODE", "Something drifted", severity="WARN")
            jlog.log_reconciliation_error("ERR_CODE", "Hard mismatch", severity="ERROR")

        events = load_jmap_log(log_path)
        self.assertEqual(len(events), 2)
        self.assertEqual([e["level"] for e in events], ["WARN", "ERROR"])

    def test_live_sync_logs_progress_api_timings_and_summary(self) -> None:
        out_mbox = os.path.join(self.temp_dir, "synced.mbox")
        log_path = os.path.join(self.temp_dir, "jmap_sync.jsonl")
        summary_path = os.path.join(self.temp_dir, "jmap_summary.json")
        secret_tok = "fmu1-live-test-token-abcd"

        count = mail2jmap.export_jmap(
            session_url=self.session_url,
            token=secret_tok,
            output=out_mbox,
            log_file=log_path,
            log_summary_file=summary_path,
            log_level="DEBUG",
        )
        self.assertEqual(count, 2)
        self.assertTrue(os.path.isfile(log_path))
        self.assertTrue(os.path.isfile(summary_path))

        # Ensure token never appears in log file
        with open(log_path, "r", encoding="utf-8") as fh:
            self.assertNotIn(secret_tok, fh.read())

        events = load_jmap_log(log_path)
        event_types = [e["event"] for e in events]
        for expected_event in (
            "session_discovery",
            "sync_start",
            "api_call",
            "folder_sync_start",
            "sync_progress",
            "blob_download",
            "folder_sync_complete",
            "sync_complete",
        ):
            self.assertIn(expected_event, event_types, f"Missing {expected_event} in {event_types}")

        # Verify summarized log helper
        parsed_summary = summarize_jmap_log(log_path)
        self.assertGreaterEqual(parsed_summary["api_metrics"]["overall"]["count"], 4)
        self.assertIn("Mailbox/get", parsed_summary["api_metrics"]["by_method"])
        self.assertIn("Email/query", parsed_summary["api_metrics"]["by_method"])
        self.assertIn("Email/get", parsed_summary["api_metrics"]["by_method"])
        self.assertEqual(parsed_summary["reconciliation"]["error_count"], 0)

        with open(summary_path, "r", encoding="utf-8") as fh:
            saved_summary = json.load(fh)
        self.assertEqual(saved_summary["status"], "completed")
        self.assertEqual(saved_summary["sync_progress"]["messages_fetched"], 2)
        self.assertEqual(saved_summary["sync_progress"]["messages_exported"], 2)
        self.assertEqual(saved_summary["sync_progress"]["blobs_downloaded"], 1)
        self.assertTrue(saved_summary["reconciliation"]["passed"])

    def test_reconciliation_errors_logged_for_missing_ids_counts_blobs_and_checkpoint(self) -> None:
        _FaultyJmapHandler.mode = "reconciliation_faults"
        out_eml = os.path.join(self.temp_dir, "faulty_eml")
        log_path = os.path.join(self.temp_dir, "faults.jsonl")
        summary_path = os.path.join(self.temp_dir, "faults_summary.json")
        corrupt_ckpt = os.path.join(self.temp_dir, "corrupt_ckpt.json")
        with open(corrupt_ckpt, "w", encoding="utf-8") as fh:
            fh.write("{not valid json")

        count = mail2jmap.export_jmap(
            session_url=self.session_url,
            token="fmu1-fault-token",
            output=out_eml,
            checkpoint_file=corrupt_ckpt,
            log_file=log_path,
            log_summary_file=summary_path,
        )
        self.assertEqual(count, 1)

        parsed = summarize_jmap_log(log_path)
        codes = set(parsed["reconciliation"]["errors_by_code"].keys())
        self.assertIn("CHECKPOINT_LOAD_ERROR", codes)
        self.assertIn("METHOD_ERROR_RESPONSE", codes)
        self.assertIn("EMAIL_QUERY_GET_MISMATCH", codes)
        self.assertIn("ATTACHMENT_BLOB_MISSING", codes)
        self.assertIn("FOLDER_COUNT_MISMATCH", codes)

        with open(summary_path, "r", encoding="utf-8") as fh:
            summary = json.load(fh)
        self.assertEqual(summary["status"], "completed_with_errors")
        self.assertFalse(summary["reconciliation"]["passed"])
        self.assertEqual(summary["sync_progress"]["blobs_failed"], 1)

    def test_failed_session_discovery_logged_and_cli_flags_work(self) -> None:
        # 1. Server 500 during connect logs api_call error + session_discovery error + failed sync_complete
        _FaultyJmapHandler.mode = "server_500"
        err_log = os.path.join(self.temp_dir, "err.jsonl")
        with self.assertRaises(mail2jmap.JmapError):
            mail2jmap.export_jmap(
                session_url=self.session_url,
                token="fmu1-err-token",
                output=os.path.join(self.temp_dir, "never.mbox"),
                log_file=err_log,
            )
        events = load_jmap_log(err_log)
        api_errs = [e for e in events if e["event"] == "api_call" and not e["ok"]]
        self.assertGreaterEqual(len(api_errs), 1)
        self.assertEqual(api_errs[0]["http_status"], 500)
        completes = [e for e in events if e["event"] == "sync_complete"]
        self.assertEqual(len(completes), 1)
        self.assertEqual(completes[0]["status"], "failed")

        # 2. CLI --log-file and --log-summary flags
        _FaultyJmapHandler.mode = "normal"
        cli_log = os.path.join(self.temp_dir, "cli_jmap.jsonl")
        cli_sum = os.path.join(self.temp_dir, "cli_summary.json")
        cli_out = os.path.join(self.temp_dir, "cli_out.mbox")
        mail2jmap.main([
            "--session-url", self.session_url,
            "--token", "fmu1-cli-token",
            "--out", cli_out,
            "--log-file", cli_log,
            "--log-summary", cli_sum,
            "--log-level", "INFO",
        ])
        self.assertTrue(os.path.isfile(cli_out))
        self.assertTrue(os.path.isfile(cli_log))
        self.assertTrue(os.path.isfile(cli_sum))

    def test_progress_and_eta_tracking(self) -> None:
        from jmap_logger import compute_eta_ms, format_eta

        # Pure ETA math & formatting
        self.assertEqual(compute_eta_ms(50, 200, 5000.0), 15000.0)
        self.assertEqual(compute_eta_ms(200, 200, 5000.0), 0.0)
        self.assertIsNone(compute_eta_ms(0, 200, 5000.0))
        self.assertIsNone(compute_eta_ms(50, None, 5000.0))

        self.assertEqual(format_eta(None), "calculating")
        self.assertEqual(format_eta(0.0), "0s")
        self.assertEqual(format_eta(450.0), "450ms")
        self.assertEqual(format_eta(15200.0), "15.2s")
        self.assertEqual(format_eta(125000.0), "2m 05s")
        self.assertEqual(format_eta(3900000.0), "1h 05m")

        # Structured logger emits processing_rate_msg_per_sec, remaining_messages, eta_ms, and overall_progress_pct
        log_path = os.path.join(self.temp_dir, "eta_sync.jsonl")
        with JmapOperationLogger(log_file=log_path) as jlog:
            jlog.set_total_expected_messages(400)
            jlog.log_folder_start("mb-1", "Inbox", server_total_emails=400)
            rec1 = jlog.log_sync_progress(
                mailbox_id="mb-1",
                mailbox_name="Inbox",
                position=100,
                page_queried=100,
                page_fetched=80,
                page_skipped_checkpoint=20,
                folder_fetched_total=80,
                server_total_emails=400,
                duration_ms=2000.0,
            )
            self.assertEqual(rec1["overall_progress_pct"], 25.0)
            self.assertEqual(rec1["remaining_messages"], 300)
            self.assertEqual(rec1["processing_rate_msg_per_sec"], 50.0)
            self.assertIsNotNone(rec1["eta_ms"])
            self.assertGreaterEqual(rec1["eta_ms"], 0.0)

            summary = jlog.log_sync_complete()
            self.assertEqual(summary["sync_progress"]["total_expected_messages"], 400)
            self.assertEqual(summary["sync_progress"]["overall_progress_pct"], 25.0)
            self.assertEqual(summary["sync_progress"]["eta_ms"], 0.0)



    def test_concurrent_register_secret_with_url_logging(self) -> None:
        log_path = os.path.join(self.temp_dir, "concurrent_secrets.jsonl")
        errors: list[Exception] = []
        with JmapOperationLogger(log_file=log_path) as jlog:
            def registrar() -> None:
                try:
                    for i in range(200):
                        jlog.register_secret(f"secret-token-{i:04d}")
                except Exception as exc:
                    errors.append(exc)

            def logger_worker() -> None:
                try:
                    for i in range(200):
                        jlog.log_api_call(
                            "POST",
                            f"https://api.fastmail.com/jmap/api?token=secret-token-{i:04d}",
                            1.0,
                            ok=True,
                            http_status=200,
                        )
                except Exception as exc:
                    errors.append(exc)

            t1 = threading.Thread(target=registrar)
            t2 = threading.Thread(target=logger_worker)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
        self.assertEqual(errors, [])

    @unittest.skipUnless(
        os.name == "posix" and hasattr(os, "O_NOFOLLOW") and hasattr(os, "symlink"),
        "POSIX O_NOFOLLOW symlink refusal test",
    )
    def test_open_private_text_refuses_symlinks_posix(self) -> None:
        target = os.path.join(self.temp_dir, "target.txt")
        with open(target, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("sentinel\n")
        os.chmod(target, 0o644)

        sym_existing = os.path.join(self.temp_dir, "sym_existing.jsonl")
        os.symlink(target, sym_existing)
        with self.assertRaises(OSError) as ctx:
            JmapOperationLogger(log_file=sym_existing)
        self.assertEqual(ctx.exception.errno, errno.ELOOP)
        with open(target, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "sentinel\n")
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o644)

        dangling_target = os.path.join(self.temp_dir, "never_created.txt")
        sym_dangling = os.path.join(self.temp_dir, "sym_dangling.jsonl")
        os.symlink(dangling_target, sym_dangling)
        with self.assertRaises(OSError) as ctx_dangling:
            jmap_logger._open_private_text(sym_dangling, "a", encoding="utf-8")
        self.assertEqual(ctx_dangling.exception.errno, errno.ELOOP)
        self.assertFalse(os.path.exists(dangling_target))


if __name__ == "__main__":
    unittest.main()
