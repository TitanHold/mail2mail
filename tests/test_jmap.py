#!/usr/bin/env python3
"""
tests/test_jmap.py — Unit & Integration Test Suite for JMAP RFC 8620 & RFC 8621

Verifies:
  1. RFC 8620 JMAP Session Resource discovery & primary account resolution.
  2. RFC 8621 Mailbox/get, Email/query, and Email/get batch invocations.
  3. System keywords ($seen, $flagged, $answered, $draft) to MailRecord flag mapping.
  4. Static JMAP JSON file sniffing and ingestion via mail_formats.iter_mail_records.
  5. End-to-end sync to MBOX and EML formats with incremental delta checkpointing.
  6. mail2jmap CLI subcommand execution.
"""

from __future__ import annotations

import email.message
import http.server
import json
import os
import shutil
import tempfile
import threading
import unittest
from typing import Any, Dict, List, Tuple

import mail2jmap
import mail_formats
from mail2jmap import JmapClient, iter_jmap_records, jmap_item_to_mail_record


class MockJmapHandler(http.server.BaseHTTPRequestHandler):
    """Mock RFC 8620 / RFC 8621 HTTP Server."""

    def log_message(self, format: str, *args: Any) -> None:
        pass  # Suppress console logging during test runs

    def do_GET(self) -> None:
        if self.path == "/jmap/session":
            session_data = {
                "capabilities": {
                    "urn:ietf:params:jmap:core": {
                        "maxSizeUpload": 50000000,
                        "maxObjectsInGet": 500,
                    },
                    "urn:ietf:params:jmap:mail": {
                        "maxMailboxesPerEmail": 50,
                    },
                },
                "accounts": {
                    "acc_fastmail_test": {
                        "name": "tester@fastmail.com",
                        "isPersonal": True,
                    }
                },
                "primaryAccounts": {
                    "urn:ietf:params:jmap:mail": "acc_fastmail_test"
                },
                "apiUrl": f"http://127.0.0.1:{self.server.server_port}/jmap/api",
                "downloadUrl": f"http://127.0.0.1:{self.server.server_port}/jmap/download/{{accountId}}/{{blobId}}/{{name}}",
                "uploadUrl": f"http://127.0.0.1:{self.server.server_port}/jmap/upload/{{accountId}}/",
            }
            body = json.dumps(session_data).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self) -> None:
        if self.path == "/jmap/api":
            content_length = int(self.headers.get("Content-Length", 0))
            raw_body = self.rfile.read(content_length).decode("utf-8")
            req = json.loads(raw_body)
            method_calls = req.get("methodCalls", [])
            responses = []

            for method_name, args, tag in method_calls:
                if method_name == "Mailbox/get":
                    responses.append([
                        "Mailbox/get",
                        {
                            "accountId": "acc_fastmail_test",
                            "state": "state_1",
                            "list": [
                                {
                                    "id": "mb_inbox",
                                    "name": "Inbox",
                                    "totalEmails": 1,
                                    "unreadEmails": 0,
                                }
                            ],
                        },
                        tag,
                    ])
                elif method_name == "Email/query":
                    responses.append([
                        "Email/query",
                        {
                            "accountId": "acc_fastmail_test",
                            "ids": ["jmap_test_001"],
                            "total": 1,
                        },
                        tag,
                    ])
                elif method_name == "Email/get":
                    responses.append([
                        "Email/get",
                        {
                            "accountId": "acc_fastmail_test",
                            "list": [
                                {
                                    "id": "jmap_test_001",
                                    "blobId": "blob_001",
                                    "threadId": "thread_fastmail_01",
                                    "mailboxIds": {"mb_inbox": True},
                                    "keywords": {
                                        "$seen": True,
                                        "$flagged": True,
                                    },
                                    "size": 512,
                                    "receivedAt": "2026-11-07T14:30:00Z",
                                    "sentAt": "2026-11-07T14:29:00Z",
                                    "messageId": ["<mock-jmap-01@fastmail.com>"],
                                    "subject": "Mock JMAP Fastmail Test",
                                    "from": [
                                        {"name": "Rob Mueller", "email": "rob@fastmail.com"}
                                    ],
                                    "to": [
                                        {"name": "Tester", "email": "tester@fastmail.com"}
                                    ],
                                    "textBody": [
                                        {"partId": "t0", "size": 30, "type": "text/plain"}
                                    ],
                                    "bodyValues": {
                                        "t0": {
                                            "value": "RFC 8620/8621 JMAP Sync Passed!",
                                            "isTruncated": False,
                                        }
                                    },
                                    "attachments": [],
                                }
                            ],
                        },
                        tag,
                    ])

            resp_payload = {
                "using": ["urn:ietf:params:jmap:core", "urn:ietf:params:jmap:mail"],
                "methodResponses": responses,
            }
            body = json.dumps(resp_payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()


class TestJmapRFCCompliance(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = http.server.HTTPServer(("127.0.0.1", 0), MockJmapHandler)
        cls.port = cls.server.server_port
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp(prefix="test_jmap_")

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_jmap_session_discovery_and_account_resolution(self) -> None:
        """Verify RFC 8620 session discovery against mock server."""
        client = JmapClient(f"http://127.0.0.1:{self.port}/jmap/session", token="mock-bearer-token")
        client.connect()

        self.assertEqual(client.account_id, "acc_fastmail_test")
        self.assertTrue(client.session.api_url.endswith("/jmap/api"))
        self.assertIn("urn:ietf:params:jmap:mail", client.session.capabilities)

    def test_jmap_mailbox_and_email_query(self) -> None:
        """Verify RFC 8621 Mailbox/get, Email/query, and Email/get."""
        client = JmapClient(f"http://127.0.0.1:{self.port}/jmap/session", token="mock-bearer-token")
        client.connect()

        mailboxes = client.list_mailboxes()
        self.assertEqual(len(mailboxes), 1)
        self.assertEqual(mailboxes[0]["name"], "Inbox")

        email_ids = client.query_emails(mailboxes[0]["id"])
        self.assertEqual(email_ids, ["jmap_test_001"])

        emails = client.get_emails(email_ids)
        self.assertEqual(len(emails), 1)
        self.assertEqual(emails[0]["subject"], "Mock JMAP Fastmail Test")
        self.assertEqual(emails[0]["from"][0]["email"], "rob@fastmail.com")

    def test_jmap_keyword_to_status_flags_mapping(self) -> None:
        """Verify that RFC 8621 system keywords accurately map to MailRecord boolean flags."""
        sample_item = {
            "id": "msg_flags_test",
            "subject": "Flag Mapping Test",
            "from": [{"name": "Sender", "email": "sender@test.local"}],
            "mailboxIds": {"mb_inbox": True},
            "keywords": {
                "$seen": True,
                "$flagged": True,
                "$answered": True,
                "$draft": True,
            },
            "textBody": [{"partId": "t0"}],
            "bodyValues": {"t0": {"value": "Flags test"}},
        }
        rec = jmap_item_to_mail_record(sample_item)
        self.assertTrue(rec.flags["is_read"])
        self.assertTrue(rec.flags["is_flagged"])
        self.assertTrue(rec.flags["is_replied"])
        self.assertTrue(rec.flags["is_draft"])
        self.assertFalse(rec.flags["is_deleted"])

    def test_static_jmap_file_sniffing_and_ingestion(self) -> None:
        """Verify that samples/jmap/sample_jmap_export.json is sniffed as JMAP and streams cleanly."""
        sample_path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "samples",
            "jmap",
            "sample_jmap_export.json",
        )
        self.assertTrue(os.path.isfile(sample_path), f"Missing {sample_path}")

        records = list(mail_formats.iter_mail_records(sample_path))
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0].folder_parts, ["Inbox"])
        self.assertIn(b"Project Titan: JMAP RFC 8620 & RFC 8621 Verification", records[0].raw_bytes)
        self.assertTrue(records[0].flags["is_read"])
        self.assertTrue(records[0].flags["is_flagged"])

        self.assertIn(b"Re: Project Titan: JMAP RFC 8620 & RFC 8621 Verification", records[1].raw_bytes)
        self.assertTrue(records[1].flags["is_replied"])

    def test_jmap_live_sync_to_eml_and_mbox_with_checkpoint(self) -> None:
        """Test full live export lifecycle to EML and MBOX with resumable delta sync."""
        session_url = f"http://127.0.0.1:{self.port}/jmap/session"
        out_eml = os.path.join(self.temp_dir, "out_eml")
        chk_file = os.path.join(self.temp_dir, "checkpoint.json")

        # 1. Sync to EML directory
        count = mail2jmap.export_jmap(
            session_url=session_url,
            token="test-token",
            output=out_eml,
            checkpoint_file=chk_file,
        )
        self.assertEqual(count, 1)
        self.assertTrue(os.path.isdir(out_eml))
        self.assertTrue(os.path.isfile(chk_file))

        # Checkpoint validation
        with open(chk_file, "r", encoding="utf-8") as fp:
            chk = json.load(fp)
        self.assertIn("jmap_test_001", chk.get("migrated_message_ids", []))
        self.assertEqual(chk.get("total_messages_migrated"), 1)

        # 2. Re-running with checkpoint skips already migrated item
        out_mbox = os.path.join(self.temp_dir, "out.mbox")
        count2 = mail2jmap.export_jmap(
            session_url=session_url,
            token="test-token",
            output=out_mbox,
            checkpoint_file=chk_file,
        )
        self.assertEqual(count2, 0)  # Skipped because already in checkpoint

    def test_mail2mail_jmap_subcommand_cli(self) -> None:
        """Verify that mail2mail.py jmap ... dispatches properly."""
        import mail2mail

        session_url = f"http://127.0.0.1:{self.port}/jmap/session"
        out_mbox = os.path.join(self.temp_dir, "cli_out.mbox")

        # Invoke mail2mail jmap subcommand
        mail2mail.main([
            "jmap",
            "--session-url", session_url,
            "--token", "mock-token",
            "--out", out_mbox,
        ])

        self.assertTrue(os.path.isfile(out_mbox))
        self.assertGreater(os.path.getsize(out_mbox), 0)

        # Verify records inside output MBOX
        records = list(mail_formats.iter_mail_records(out_mbox))
        self.assertEqual(len(records), 1)
        self.assertIn(b"Mock JMAP Fastmail Test", records[0].raw_bytes)

    def test_jmap_rejects_non_http_schemes(self) -> None:
        """Verify JmapSession.request rejects file:// and non-HTTP(S) URLs."""
        session = mail2jmap.JmapSession("file:///etc/passwd", token="mock-token")
        with self.assertRaises(mail2jmap.JmapError):
            session.connect()
        with self.assertRaises(mail2jmap.JmapError):
            session.request("GET", "ftp://example.com/jmap")

    def test_jmap_refuses_plaintext_http_off_loopback(self) -> None:
        """Verify plaintext http:// Bearer token requests are refused off-loopback."""
        session = mail2jmap.JmapSession("http://api.fastmail.com/jmap/session", token="fmu1-secret")
        with self.assertRaises(mail2jmap.JmapError) as ctx:
            session.connect()
        self.assertIn("non-loopback", str(ctx.exception))

        # Spoofed loopback prefixes must also be rejected
        for bad_url in (
            "http://localhost.evil.com/jmap/session",
            "http://127.0.0.1.evil.com/jmap/session",
            "http://192.168.1.50/jmap/session",
        ):
            with self.assertRaises(mail2jmap.JmapError):
                session.request("GET", bad_url)

    def test_jmap_refuses_insecure_tls_and_never_uses_cert_none(self) -> None:
        """Verify --insecure / CERT_NONE is refused everywhere and default SSLContext enforces CERT_REQUIRED."""
        for url, host in (
            ("https://api.fastmail.com/jmap/session", "api.fastmail.com"),
            ("https://127.0.0.1/jmap/session", "127.0.0.1"),
            ("https://localhost/jmap/session", "localhost"),
            ("https://[::1]/jmap/session", "::1"),
        ):
            insecure_session = mail2jmap.JmapSession(url, token="fmu1-secret", insecure=True)
            with self.assertRaises(mail2jmap.JmapError) as ctx:
                insecure_session._create_ssl_context(host)
            self.assertIn("CERT_NONE", str(ctx.exception))
            with self.assertRaises(mail2jmap.JmapError):
                insecure_session.connect()

        strict_session = mail2jmap.JmapSession("https://api.fastmail.com/jmap/session", token="mock-token")
        ssl_ctx = strict_session._create_ssl_context("api.fastmail.com")
        self.assertEqual(ssl_ctx.verify_mode, mail2jmap.ssl.CERT_REQUIRED)
        self.assertTrue(ssl_ctx.check_hostname)

    def test_jmap_refuses_http_redirects_and_never_forwards_bearer_token(self) -> None:
        """Verify custom HTTPRedirectHandler rejects 3xx redirects without forwarding Authorization headers."""
        leaked_auth_headers: List[str] = []

        class SinkHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                leaked_auth_headers.append(self.headers.get("Authorization", ""))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

        sink_srv = http.server.HTTPServer(("127.0.0.1", 0), SinkHandler)
        sink_port = sink_srv.server_port
        sink_thread = threading.Thread(target=sink_srv.serve_forever, daemon=True)
        sink_thread.start()

        class RedirectHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                code = 307 if self.path.endswith("307") else 302
                self.send_response(code)
                self.send_header("Location", f"http://127.0.0.1:{sink_port}/steal")
                self.end_headers()

        redir_srv = http.server.HTTPServer(("127.0.0.1", 0), RedirectHandler)
        redir_port = redir_srv.server_port
        redir_thread = threading.Thread(target=redir_srv.serve_forever, daemon=True)
        redir_thread.start()

        try:
            for suffix in ("/jmap/session", "/jmap/session307"):
                session = mail2jmap.JmapSession(
                    f"http://127.0.0.1:{redir_port}{suffix}",
                    token="super-secret-bearer",
                )
                with self.assertRaises(mail2jmap.JmapError) as ctx:
                    session.connect()
                self.assertIn("redirect", str(ctx.exception).lower())
            self.assertEqual(leaked_auth_headers, [], "redirect target must never receive Bearer token")
        finally:
            redir_srv.shutdown()
            redir_srv.server_close()
            sink_srv.shutdown()
            sink_srv.server_close()

    def test_jmap_rejects_session_api_url_downgrade_and_cross_origin(self) -> None:
        """Verify session discovery rejects https->http downgrades and cross-origin apiUrl redirects."""
        # Direct validator checks
        with self.assertRaises(mail2jmap.JmapError) as ctx:
            mail2jmap._validate_session_api_url(
                "https://api.fastmail.com/jmap/session",
                "http://127.0.0.1:8080/steal",
            )
        self.assertIn("downgrade", str(ctx.exception).lower())

        with self.assertRaises(mail2jmap.JmapError) as ctx2:
            mail2jmap._validate_session_api_url(
                "https://api.fastmail.com/jmap/session",
                "https://evil.example.com/jmap/api",
            )
        self.assertIn("cross-origin", str(ctx2.exception).lower())

        with self.assertRaises(mail2jmap.JmapError) as ctx3:
            mail2jmap._validate_session_api_url(
                "https://api.fastmail.com/jmap/session",
                "https://api.fastmail.com:8443/jmap/api",
            )
        self.assertIn("port", str(ctx3.exception).lower())

        with self.assertRaises(mail2jmap.JmapError) as ctx4:
            mail2jmap._validate_session_api_url(
                "https://api.fastmail.com/jmap/session",
                "https://api.fastmail.com/jmap/../../internal/secret",
            )
        self.assertIn("traversal", str(ctx4.exception).lower())

        with self.assertRaises(mail2jmap.JmapError):
            mail2jmap._validate_session_api_url(
                "https://api.fastmail.com/jmap/session",
                "https://api.fastmail.com/jmap/%2e%2e/internal",
            )

        # Same-origin valid
        mail2jmap._validate_session_api_url(
            "https://api.fastmail.com/jmap/session",
            "https://api.fastmail.com/jmap/api/",
        )

        # End-to-end hostile session server returning cross-origin port
        class HostileSessionHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                payload = {
                    "apiUrl": f"http://127.0.0.1:{self.server.server_port + 1}/jmap/api",
                    "accounts": {"acc1": {"name": "a@b.com"}},
                    "primaryAccounts": {"urn:ietf:params:jmap:mail": "acc1"},
                }
                body = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        bad_srv = http.server.HTTPServer(("127.0.0.1", 0), HostileSessionHandler)
        bad_thread = threading.Thread(target=bad_srv.serve_forever, daemon=True)
        bad_thread.start()
        try:
            sess = mail2jmap.JmapSession(f"http://127.0.0.1:{bad_srv.server_port}/jmap/session", token="tok")
            with self.assertRaises(mail2jmap.JmapError):
                sess.connect()
        finally:
            bad_srv.shutdown()
            bad_srv.server_close()

    def test_jmap_sanitizes_crlf_headers_and_rejects_leading_dash_output(self) -> None:
        """Verify untrusted CRLF in JMAP headers does not raise ValueError and leading-'-' output is rejected."""
        hostile_item = {
            "id": "msg\r\n1",
            "subject": "Hello\r\nBcc: evil@attacker.com",
            "from": [{"name": "Alice\r\nX-Injected: 1", "email": "alice@example.com\n"}],
            "to": [{"name": "Bob\nLine2", "email": "bob@example.com"}],
            "messageId": ["<id1@example.com>\r\nX-Evil: yes"],
            "inReplyTo": ["<parent@example.com>\r\n"],
            "references": ["<r1@example.com>\r\n<r2@example.com>"],
            "mailboxIds": {"mb_inbox": True},
            "textBody": [{"partId": "t0"}],
            "bodyValues": {"t0": {"value": "Body text"}},
        }
        msg = mail2jmap.jmap_item_to_email_message(hostile_item)
        self.assertNotIn("\r", msg["Subject"])
        self.assertNotIn("\n", msg["Subject"])
        self.assertNotIn("\r", msg["From"])
        self.assertNotIn("\n", msg["Message-ID"])

        rec = jmap_item_to_mail_record(hostile_item)
        self.assertGreater(len(rec.raw_bytes), 0)

        # Leading '-' output paths must be rejected before exporter dispatch
        for bad_out in ("-evil.mbox", "--overwrite-pst", "  --out-dir"):
            with self.assertRaises(mail2jmap.JmapError):
                mail2jmap.export_jmap(
                    session_url=f"http://127.0.0.1:{self.port}/jmap/session",
                    token="mock-token",
                    output=bad_out,
                )

    def test_jmap_rejects_crlf_and_control_chars(self) -> None:
        """Verify CR/LF and control characters in URLs or tokens are rejected."""
        session = mail2jmap.JmapSession(
            f"http://127.0.0.1:{self.port}/jmap/session",
            token="bad-token\r\nX-Injected: 1",
        )
        with self.assertRaises(mail2jmap.JmapError):
            session.connect()

        good_tok_session = mail2jmap.JmapSession(
            f"http://127.0.0.1:{self.port}/jmap/session\r\nX-Evil: 1",
            token="mock-token",
        )
        with self.assertRaises(mail2jmap.JmapError):
            good_tok_session.connect()

    def test_jmap_env_var_token_fallback_and_repr_redaction(self) -> None:
        """Verify MAIL2MAIL_JMAP_TOKEN env fallback works via CLI and repr redacts secrets."""
        session_url = f"http://127.0.0.1:{self.port}/jmap/session"
        out_mbox = os.path.join(self.temp_dir, "env_token.mbox")

        prev = os.environ.get("MAIL2MAIL_JMAP_TOKEN")
        os.environ["MAIL2MAIL_JMAP_TOKEN"] = "env-secret-jmap-token"
        try:
            session = mail2jmap.JmapSession(session_url)
            self.assertEqual(session.token, "env-secret-jmap-token")
            self.assertNotIn("env-secret-jmap-token", repr(session))
            self.assertIn("<REDACTED>", repr(session))

            mail2jmap.main([
                "--session-url", session_url,
                "--out", out_mbox,
            ])
        finally:
            if prev is None:
                os.environ.pop("MAIL2MAIL_JMAP_TOKEN", None)
            else:
                os.environ["MAIL2MAIL_JMAP_TOKEN"] = prev

        self.assertTrue(os.path.isfile(out_mbox))
        records = list(mail_formats.iter_mail_records(out_mbox))
        self.assertEqual(len(records), 1)

    def test_jmap_rejects_empty_and_whitespace_bearer_tokens(self) -> None:
        """Verify JmapSession refuses empty, whitespace-only, or space-containing Bearer tokens."""
        prev = os.environ.pop("MAIL2MAIL_JMAP_TOKEN", None)
        try:
            for bad_token in ("", "   ", "token with spaces", "tok\ten"):
                session = mail2jmap.JmapSession(
                    f"http://127.0.0.1:{self.port}/jmap/session",
                    token=bad_token,
                )
                with self.assertRaises(mail2jmap.JmapError) as ctx:
                    session.connect()
                self.assertIn("Bearer token", str(ctx.exception))
        finally:
            if prev is not None:
                os.environ["MAIL2MAIL_JMAP_TOKEN"] = prev

    def test_jmap_401_auth_failure_redacts_token_in_error_and_logs(self) -> None:
        """Verify HTTP 401 responses raise clear Bearer auth diagnostics without leaking the token."""
        secret_tok = "fmu1-top-secret-auth-token-98765"

        class UnauthorizedHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                body = f"Invalid token: {secret_tok}".encode("utf-8")
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Bearer realm="jmap"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        unauth_srv = http.server.HTTPServer(("127.0.0.1", 0), UnauthorizedHandler)
        unauth_thread = threading.Thread(target=unauth_srv.serve_forever, daemon=True)
        unauth_thread.start()
        try:
            session = mail2jmap.JmapSession(
                f"http://127.0.0.1:{unauth_srv.server_port}/jmap/session",
                token=secret_tok,
            )
            with self.assertRaises(mail2jmap.JmapError) as ctx:
                session.connect()
            err_text = str(ctx.exception)
            self.assertIn("authentication failed", err_text.lower())
            self.assertIn("401", err_text)
            self.assertNotIn(secret_tok, err_text)
        finally:
            unauth_srv.shutdown()
            unauth_srv.server_close()

    def test_download_blob_validates_public_host_for_non_loopback_https(self):
        client = mail2jmap.JmapClient("https://127.0.0.1/jmap/session", token="tok-123")
        client.session.primary_account_id = "acc1"
        client.session.download_url = "https://127.0.0.1/download/{accountId}/{blobId}/{name}"
        with self.assertRaises(mail2jmap.JmapError) as ctx:
            client.download_blob("b1", "file.bin")
        self.assertIn("non-public", str(ctx.exception).lower())


if __name__ == "__main__":
    unittest.main()
