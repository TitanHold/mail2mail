#!/usr/bin/env python3
"""
tests/test_bugfixes_and_hardening.py

Regression & hardening tests covering:
  1. mail2mbox emergency fallback preservation (no NameError on ensure_dir)
  2. mail2pst single-PST mode fallback paths (out_dir != None) & oversized attachment persistence
  3. --audit-log + --resume manifest preservation (append mode without truncating or duplicating CSV headers)
  4. mail2pst expunged vs draft MAPI flag separation & mail2eml rec.flags deleted check
  5. mail2jmap custom mailbox name preservation, extended MBOX extensions, and attachment blob downloading
  6. mail2pst HTML escaping of oversized attachment filenames in HTMLBody
  7. Accurate attachment_count in AuditRecord across mail2eml, mail2mbox, and count_message_attachments
  8. mail_filter.parse_size_bytes negative string clamping & MigrationState.flush error retention
  9. Typing Set imports on mail2eml & mail2mbox
 10. file_picker macOS osascript & Linux zenity/kdialog native fallbacks
 11. mail_shutdown POSIX cbreak activation & termios restoration
 12. Header-only pre-filter parsing in mail2mbox (no full body parse during filtering)
"""

import base64
import csv
import email
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import typing
import unittest
from email.message import EmailMessage
from unittest.mock import MagicMock, patch

import file_picker
import mail2eml
import mail2jmap
import mail2mbox
import mail2pst
import mail_audit
import mail_filter
import mail_formats
from mail_shutdown import ShutdownController


def _make_sample_eml(
    subject: str = "Hello",
    mid: str = "<msg1@example.com>",
    attachments: list = None,
    html_body: str = None,
) -> bytes:
    msg = EmailMessage()
    msg["From"] = "alice@example.com"
    msg["To"] = "bob@example.com"
    msg["Subject"] = subject
    msg["Date"] = "Mon, 06 Nov 2026 14:30:00 +0000"
    msg["Message-ID"] = mid
    msg.set_content("Plain text body.")
    if html_body is not None:
        msg.add_alternative(html_body, subtype="html")
    for fname, payload, maintype, subtype in (attachments or []):
        msg.add_attachment(payload, maintype=maintype, subtype=subtype, filename=fname)
    return msg.as_bytes()


class TestMboxEmergencyFallbackAndHeaderParsing(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="m2m_mbox_fix_")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_mbox_emergency_fallback_preserves_message_without_name_error(self):
        src_eml = os.path.join(self.tmpdir, "sample.eml")
        raw = _make_sample_eml("Fallback Test", "<fb1@example.com>")
        with open(src_eml, "wb") as f:
            f.write(raw)

        out_mbox = os.path.join(self.tmpdir, "out.mbox")
        with patch.object(mail2mbox.MboxWriterPool, "write_entry", side_effect=OSError("disk full")):
            written, skipped = mail2mbox.export_to_mbox(
                src_path=src_eml,
                target_path=out_mbox,
                single_file_mode=True,
            )

        self.assertEqual(written, 0)
        self.assertEqual(skipped, 1)
        fb_dir = os.path.join(self.tmpdir, "_unwritten_messages")
        self.assertTrue(os.path.isdir(fb_dir))
        saved = os.listdir(fb_dir)
        self.assertEqual(len(saved), 1)
        with open(os.path.join(fb_dir, saved[0]), "rb") as f:
            self.assertEqual(f.read(), raw)

    def test_mbox_uses_header_parser_not_full_body_parser(self):
        src_eml = os.path.join(self.tmpdir, "sample.eml")
        with open(src_eml, "wb") as f:
            f.write(_make_sample_eml("Header Only", "<hdr1@example.com>"))
        out_mbox = os.path.join(self.tmpdir, "out.mbox")

        with patch.object(mail2mbox, "BytesParser", side_effect=AssertionError("Should not use full BytesParser")):
            written, skipped = mail2mbox.export_to_mbox(
                src_path=src_eml,
                target_path=out_mbox,
                single_file_mode=True,
            )
        self.assertEqual(written, 1)
        self.assertEqual(skipped, 0)


class TestResumeAuditLogPreservation(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="m2m_resume_fix_")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_audit_logger_append_preserves_existing_csv_without_duplicate_header(self):
        csv_path = os.path.join(self.tmpdir, "audit.csv")
        rec1 = mail_audit.AuditRecord(
            timestamp="2026-11-06T14:30:00+00:00",
            status="SUCCESS",
            source_file="m1.eml",
            source_folder="Inbox",
            target_location="out/m1.eml",
            message_id="<m1@example.com>",
            subject="First",
            date="Mon, 06 Nov 2026 14:30:00 +0000",
            sender="a@example.com",
            recipients="b@example.com",
            size_bytes=100,
            attachment_count=1,
            sha256="aaa",
        )
        rec2 = mail_audit.AuditRecord(
            timestamp="2026-11-06T14:35:00+00:00",
            status="SUCCESS",
            source_file="m2.eml",
            source_folder="Inbox",
            target_location="out/m2.eml",
            message_id="<m2@example.com>",
            subject="Second",
            date="Mon, 06 Nov 2026 14:35:00 +0000",
            sender="a@example.com",
            recipients="b@example.com",
            size_bytes=120,
            attachment_count=0,
            sha256="bbb",
        )

        logger1 = mail_audit.AuditLogger(audit_log_path=csv_path, quiet=True)
        logger1.record_message(rec1)
        logger1.close()

        logger2 = mail_audit.AuditLogger(audit_log_path=csv_path, quiet=True, append=True)
        logger2.record_message(rec2)
        logger2.close()

        with open(csv_path, "r", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["message_id"] for r in rows], ["<m1@example.com>", "<m2@example.com>"])

    def test_mail2eml_cli_resume_same_audit_log_skips_prior_messages(self):
        src_dir = os.path.join(self.tmpdir, "src")
        out_dir = os.path.join(self.tmpdir, "out")
        os.makedirs(src_dir)
        with open(os.path.join(src_dir, "m1.eml"), "wb") as f:
            f.write(_make_sample_eml("Msg 1", "<resume1@example.com>"))
        audit_csv = os.path.join(self.tmpdir, "audit.csv")

        mail2eml.main([src_dir, out_dir, "--audit-log", audit_csv, "-q"])

        # Add a second message and resume using the exact same --audit-log file
        with open(os.path.join(src_dir, "m2.eml"), "wb") as f:
            f.write(_make_sample_eml("Msg 2", "<resume2@example.com>"))

        mail2eml.main([src_dir, out_dir, "--audit-log", audit_csv, "--resume", "-q"])

        with open(audit_csv, "r", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        statuses = [(r["message_id"], r["status"]) for r in rows]
        self.assertIn(("<resume1@example.com>", "SUCCESS"), statuses)
        self.assertIn(("<resume1@example.com>", "SKIPPED_DUPLICATE"), statuses)
        self.assertIn(("<resume2@example.com>", "SUCCESS"), statuses)
        # Msg 1 was only written once as SUCCESS
        self.assertEqual(sum(1 for mid, st in statuses if mid == "<resume1@example.com>" and st == "SUCCESS"), 1)

    def test_mail2mbox_cli_resume_same_audit_log_skips_prior_messages(self):
        src_dir = os.path.join(self.tmpdir, "src")
        os.makedirs(src_dir)
        with open(os.path.join(src_dir, "m1.eml"), "wb") as f:
            f.write(_make_sample_eml("Msg 1", "<mbox_r1@example.com>"))
        out_mbox = os.path.join(self.tmpdir, "out.mbox")
        audit_csv = os.path.join(self.tmpdir, "mbox_audit.csv")

        mail2mbox.main([src_dir, out_mbox, "--audit-log", audit_csv, "-q"])

        with open(os.path.join(src_dir, "m2.eml"), "wb") as f:
            f.write(_make_sample_eml("Msg 2", "<mbox_r2@example.com>"))

        mail2mbox.main([src_dir, out_mbox, "--append", "--audit-log", audit_csv, "--resume", "-q"])

        with open(audit_csv, "r", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        statuses = [(r["message_id"], r["status"]) for r in rows]
        self.assertIn(("<mbox_r1@example.com>", "SUCCESS"), statuses)
        self.assertIn(("<mbox_r1@example.com>", "SKIPPED_DUPLICATE"), statuses)
        self.assertIn(("<mbox_r2@example.com>", "SUCCESS"), statuses)


class TestPstFlagsHtmlEscapingAndSinglePstFallback(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="m2m_pst_fix_")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _make_mock_mail_item(self, fail_attachment: bool = False):
        props = {}

        class FakePA:
            def SetProperty(self, tag, val):
                props[tag] = val

            def GetProperty(self, tag):
                return props.get(tag, 0)

        item = MagicMock()
        item.PropertyAccessor = FakePA()
        if fail_attachment:
            item.Attachments.Add.side_effect = RuntimeError(
                "The file you're attaching is bigger than the server allows (4096)."
            )
        else:
            att = MagicMock()
            att.PropertyAccessor = FakePA()
            item.Attachments.Add.return_value = att
        return item, props

    def test_expunged_message_is_not_marked_as_unsent_draft(self):
        raw = _make_sample_eml("Deleted Mail", "<del1@example.com>")
        parsed = email.message_from_bytes(raw, policy=email.policy.default)
        item, props = self._make_mock_mail_item()

        # 5th tuple element from extract_message_flags is is_expunged=True (NOT is_draft!)
        mail2pst.populate_mailitem(
            item,
            parsed,
            raw,
            self.tmpdir,
            flags=(True, False, False, False, True),
        )
        msg_flags = props[mail2pst.PR_MESSAGE_FLAGS]
        self.assertEqual(msg_flags & mail2pst.MSGFLAG_UNSENT, 0)

    def test_explicit_draft_sets_unsent_flag(self):
        raw = _make_sample_eml("Draft Mail", "<drf1@example.com>")
        parsed = email.message_from_bytes(raw, policy=email.policy.default)
        item, props = self._make_mock_mail_item()

        mail2pst.populate_mailitem(
            item,
            parsed,
            raw,
            self.tmpdir,
            flags=(True, False, False, False, False),
            is_draft=True,
        )
        msg_flags = props[mail2pst.PR_MESSAGE_FLAGS]
        self.assertNotEqual(msg_flags & mail2pst.MSGFLAG_UNSENT, 0)

    def test_oversized_attachment_filename_is_html_escaped_and_saved_to_out_dir(self):
        evil_name = "Q4 & 'FY26' <script>alert(1)</script>.pdf"
        raw = _make_sample_eml(
            "Big Attachment",
            "<big1@example.com>",
            html_body="<p>See attached</p>",
            attachments=[(evil_name, b"%PDF-1.4 payload", "application", "pdf")],
        )
        parsed = email.message_from_bytes(raw, policy=email.policy.default)
        item, _ = self._make_mock_mail_item(fail_attachment=True)
        out_dir = os.path.join(self.tmpdir, "pst_out")
        os.makedirs(out_dir)

        att_count = mail2pst.populate_mailitem(item, parsed, raw, self.tmpdir, out_dir=out_dir)
        self.assertEqual(att_count, 0)
        self.assertNotIn("<script>", item.HTMLBody)
        self.assertIn("Q4 &amp; &#x27;FY26&#x27;", item.HTMLBody)
        # Unattached file persisted in out_dir/_unattached_files (survives tmpdir deletion)
        saved_dir = os.path.join(out_dir, "_unattached_files")
        self.assertTrue(os.path.isdir(saved_dir))
        self.assertEqual(len(os.listdir(saved_dir)), 1)

        # Also verify direct HTML escaping if add_attachments reports a raw <tag> filename
        item2, _ = self._make_mock_mail_item()
        def _fake_add_att(mail, msg, tmpdir, body_parts=None, skipped_oversized=None, out_dir=None):
            if skipped_oversized is not None:
                skipped_oversized.append(("</pre><script>x()</script>.pdf", 1024))
            return 0, False

        with patch.object(mail2pst, "add_attachments", side_effect=_fake_add_att):
            mail2pst.populate_mailitem(item2, parsed, raw, self.tmpdir, out_dir=out_dir)
        self.assertNotIn("<script>x()</script>", item2.HTMLBody)
        self.assertIn("&lt;/pre&gt;&lt;script&gt;x()&lt;/script&gt;.pdf", item2.HTMLBody)

    def test_single_pst_mode_fallback_uses_resolved_out_dir_not_none(self):
        src_eml = os.path.join(self.tmpdir, "fail.eml")
        raw = _make_sample_eml("COM Failure", "<comfail@example.com>")
        with open(src_eml, "wb") as f:
            f.write(raw)

        pst_target = os.path.join(self.tmpdir, "single_out", "archive.pst")

        fake_dest = MagicMock()
        fake_dest.Items.Add.side_effect = RuntimeError("Outlook COM catastrophic error")
        fake_router = MagicMock()
        fake_router.route.return_value = (MagicMock(), MagicMock(), pst_target)

        with patch.object(mail2pst, "HAS_PYWIN32", True), \
             patch.object(mail2pst, "check_or_lift_outlook_attachment_limit"), \
             patch.object(mail2pst, "ensure_outlook_with_logon", return_value=(MagicMock(), MagicMock())), \
             patch.object(mail2pst, "PstRouter", return_value=fake_router), \
             patch.object(mail2pst, "get_or_create_folder_path", return_value=fake_dest):
            # The message could not be imported, so the run ends with the partial exit code (F5).
            with self.assertRaises(SystemExit) as cm:
                mail2pst.main([src_eml, pst_target, "-q"])
            self.assertEqual(cm.exception.code, 3)

        unimported_dir = os.path.join(os.path.dirname(pst_target), "_unimported_messages")
        self.assertTrue(os.path.isdir(unimported_dir))
        files = os.listdir(unimported_dir)
        self.assertEqual(len(files), 1)
        with open(os.path.join(unimported_dir, files[0]), "rb") as f:
            self.assertEqual(f.read(), raw)


class TestAttachmentCountsAndDeletedFlags(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="m2m_att_fix_")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_count_message_attachments_accuracy(self):
        plain_raw = _make_sample_eml("No Att", "<noatt@example.com>")
        html_raw = _make_sample_eml("HTML Only", "<htmlonly@example.com>", html_body="<b>Hi</b>")
        two_att_raw = _make_sample_eml(
            "Two Atts",
            "<twoatt@example.com>",
            html_body="<p>Hi</p>",
            attachments=[
                ("invoice.pdf", b"%PDF-1.4", "application", "pdf"),
                ("notes.txt", b"hello world", "text", "plain"),
            ],
        )
        self.assertEqual(mail_formats.count_message_attachments(plain_raw), 0)
        self.assertEqual(mail_formats.count_message_attachments(html_raw), 0)
        self.assertEqual(mail_formats.count_message_attachments(two_att_raw), 2)

    def test_eml_and_mbox_audit_logs_record_actual_attachment_count(self):
        src_eml = os.path.join(self.tmpdir, "with_att.eml")
        with open(src_eml, "wb") as f:
            f.write(
                _make_sample_eml(
                    "Audit Att",
                    "<auditatt@example.com>",
                    attachments=[("report.pdf", b"%PDF-1.4", "application", "pdf")],
                )
            )

        eml_audit = os.path.join(self.tmpdir, "eml_audit.csv")
        mail2eml.main([src_eml, os.path.join(self.tmpdir, "out_eml"), "--audit-log", eml_audit, "-q"])
        with open(eml_audit, "r", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 1)
        self.assertEqual(int(rows[0]["attachment_count"]), 1)

        mbox_audit = os.path.join(self.tmpdir, "mbox_audit.csv")
        mail2mbox.main([src_eml, os.path.join(self.tmpdir, "out.mbox"), "--audit-log", mbox_audit, "-q"])
        with open(mbox_audit, "r", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 1)
        self.assertEqual(int(rows[0]["attachment_count"]), 1)

    def test_mail2eml_respects_rec_flags_is_deleted(self):
        raw = _make_sample_eml("Deleted In Flags", "<del_flag@example.com>")
        rec = mail_formats.MailRecord(
            raw_bytes=raw,
            folder_parts=["Inbox"],
            source_name="del.eml",
            is_deleted=False,
            flags={"is_deleted": True, "is_read": True},
        )
        out_dir = os.path.join(self.tmpdir, "eml_del")
        with patch.object(mail2eml, "iter_mail_records", return_value=iter([rec])):
            exported, skipped, _, _ = mail2eml.export_to_eml(
                src_path=self.tmpdir,
                out_root=out_dir,
                include_deleted=False,
            )
        self.assertEqual(exported, 0)
        self.assertEqual(skipped, 1)


class TestJmapCustomFoldersAndAttachments(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="m2m_jmap_fix_")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_iter_jmap_records_preserves_custom_mailbox_names_and_attachments(self):
        att_payload = b"Contract PDF bytes"
        jmap_doc = {
            "using": ["urn:ietf:params:jmap:core", "urn:ietf:params:jmap:mail"],
            "methodResponses": [
                [
                    "Mailbox/get",
                    {"accountId": "u1", "list": [{"id": "mb_999", "name": "LegalArchive"}]},
                    "m0",
                ],
                [
                    "Email/get",
                    {
                        "accountId": "u1",
                        "list": [
                            {
                                "id": "E100",
                                "mailboxIds": {"mb_999": True},
                                "subject": "Executed Contract",
                                "from": [{"name": "Counsel", "email": "legal@example.com"}],
                                "to": [{"name": "Ops", "email": "ops@example.com"}],
                                "sentAt": "2026-11-06T12:00:00Z",
                                "textBody": [{"partId": "p1"}],
                                "bodyValues": {"p1": {"value": "Please see attached."}},
                                "attachments": [
                                    {
                                        "blobId": "B1",
                                        "name": "contract.pdf",
                                        "type": "application/pdf",
                                        "content": base64.b64encode(att_payload).decode("ascii"),
                                    }
                                ],
                            }
                        ],
                    },
                    "e0",
                ],
            ],
        }
        records = list(mail2jmap.iter_jmap_records(jmap_doc))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].folder_parts, ["LegalArchive"])
        self.assertEqual(mail_formats.count_message_attachments(records[0].raw_bytes), 1)
        parsed = email.message_from_bytes(records[0].raw_bytes, policy=email.policy.default)
        atts = list(parsed.iter_attachments())
        self.assertEqual(len(atts), 1)
        self.assertEqual(atts[0].get_filename(), "contract.pdf")
        self.assertEqual(atts[0].get_payload(decode=True), att_payload)

    def test_export_jmap_preserves_custom_folders_downloads_blobs_and_detects_mbox_bz2(self):
        item = {
            "id": "E200",
            "mailboxIds": {"mb_custom_42": True},
            "subject": "Quarterly Filing",
            "from": [{"name": "CFO", "email": "cfo@example.com"}],
            "sentAt": "2026-11-06T12:00:00Z",
            "textBody": [{"partId": "1"}],
            "bodyValues": {"1": {"value": "Attached."}},
            "attachments": [{"blobId": "blob_42", "name": "q4.pdf", "type": "application/pdf"}],
        }
        mb_map = {"mb_custom_42": "TaxFilings"}

        out_dir = os.path.join(self.tmpdir, "jmap_eml")
        with patch.object(mail2jmap.JmapClient, "connect", return_value=None), \
             patch.object(mail2jmap.JmapClient, "account_id", new="acc1", create=True), \
             patch.object(mail2jmap.JmapClient, "iter_all_items", return_value=iter([(item, mb_map)])), \
             patch.object(mail2jmap.JmapClient, "download_blob", return_value=b"%PDF-Q4"):
            def _fake_connect(self_client):
                self_client.session.primary_account_id = "acc1"
                self_client.session.download_url = "https://api.fastmail.com/jmap/download/{accountId}/{blobId}/{name}?type={type}"

            with patch.object(mail2jmap.JmapClient, "connect", _fake_connect):
                count = mail2jmap.export_jmap(
                    session_url="https://api.fastmail.com/jmap/session",
                    token="tok",
                    output=out_dir,
                )

        self.assertEqual(count, 1)
        tax_dir = os.path.join(out_dir, "TaxFilings")
        self.assertTrue(os.path.isdir(tax_dir))
        eml_files = [f for f in os.listdir(tax_dir) if f.endswith(".eml")]
        self.assertEqual(len(eml_files), 1)
        with open(os.path.join(tax_dir, eml_files[0]), "rb") as f:
            self.assertEqual(mail_formats.count_message_attachments(f.read()), 1)

        # Verify .mbox.bz2 is inferred as mbox format
        out_bz2 = os.path.join(self.tmpdir, "archive.mbox.bz2")
        with patch.object(mail2jmap.JmapClient, "connect", return_value=None), \
             patch.object(mail2jmap.JmapClient, "iter_all_items", return_value=iter([(item, mb_map)])), \
             patch.object(mail2mbox, "main") as mock_mbox_main:
            mail2jmap.export_jmap(
                session_url="https://api.fastmail.com/jmap/session",
                token="tok",
                output=out_bz2,
            )
            mock_mbox_main.assert_called_once()


class TestFilterTypingShutdownAndPickerFallbacks(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="m2m_misc_fix_")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_parse_size_bytes_negative_strings_clamped_to_zero(self):
        self.assertEqual(mail_filter.parse_size_bytes("-5"), 0)
        self.assertEqual(mail_filter.parse_size_bytes("-12.5"), 0)
        self.assertEqual(mail_filter.parse_size_bytes(-5), 0)

    def test_migration_state_flush_retains_pending_records_on_db_error(self):
        db_path = os.path.join(self.tmpdir, "state.db")
        state = mail_filter.MigrationState(db_path)
        state.record_success(mid="<s1@example.com>", sha256="abc", source_file="s1.eml", folder="Inbox")
        self.assertEqual(len(state._pending_records), 1)

        fake_db = MagicMock()
        fake_db.executemany.side_effect = sqlite3.OperationalError("database is locked")
        orig_db = state._db
        state._db = fake_db
        stderr_buf = io.StringIO()
        try:
            with patch.object(sys, "stderr", stderr_buf):
                state.flush()
        finally:
            state._db = orig_db
            state.close()

        self.assertEqual(len(state._pending_records), 0)  # flushed cleanly during orig_db close
        self.assertIn("retaining 1 pending records", stderr_buf.getvalue())

    def test_typing_set_imports_resolved_on_mail2eml_and_mail2mbox(self):
        self.assertIs(mail2eml.Set, typing.Set)
        self.assertIs(mail2mbox.Set, typing.Set)

    @unittest.skipIf(os.name == "nt", "POSIX-only termios/tty test")
    def test_shutdown_controller_enables_and_restores_posix_cbreak(self):
        fake_stdin = MagicMock()
        fake_stdin.isatty.return_value = True
        fake_stdin.fileno.return_value = 99
        fake_orig_attrs = [1, 2, 3]

        with patch.object(sys, "stdin", fake_stdin), \
             patch("termios.tcgetattr", return_value=fake_orig_attrs) as mock_get, \
             patch("tty.setcbreak") as mock_cbreak, \
             patch("termios.tcsetattr") as mock_set:
            sc = ShutdownController(tool_name="test_cbreak")
            sc.install()
            mock_get.assert_called_once_with(99)
            mock_cbreak.assert_called_once_with(99)
            sc.restore()
            mock_set.assert_called_once()
            args, _ = mock_set.call_args
            self.assertEqual(args[0], 99)
            self.assertEqual(args[2], fake_orig_attrs)

    def test_file_picker_macos_and_linux_fallbacks(self):
        fake_proc = MagicMock(returncode=0, stdout="/tmp/sample.mbox\n")
        with patch("file_picker._tkinter_available", return_value=False), \
             patch("file_picker._is_headless", return_value=False), \
             patch("sys.platform", "darwin"), \
             patch("shutil.which", return_value="/usr/bin/osascript"), \
             patch("subprocess.run", return_value=fake_proc) as mock_run:
            res = file_picker.pick_open_file(title="Select Mail")
            self.assertEqual(res, os.path.normpath("/tmp/sample.mbox"))
            self.assertEqual(mock_run.call_args[0][0][0], "osascript")

        with patch("file_picker._tkinter_available", return_value=False), \
             patch("file_picker._is_headless", return_value=False), \
             patch("sys.platform", "linux"), \
             patch("shutil.which", side_effect=lambda name: "/usr/bin/zenity" if name == "zenity" else None), \
             patch("subprocess.run", return_value=fake_proc) as mock_run:
            res = file_picker.pick_folder(title="Select Folder")
            self.assertEqual(res, os.path.normpath("/tmp/sample.mbox"))
            self.assertIn("--directory", mock_run.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
