import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import mail2mail
import mail2mcp
import mail_batch
import mail_inspect


SAMPLE_MBOX = (
    b"From alice@example.com Tue Dec 08 10:00:00 2026\n"
    b"From: Alice <alice@example.com>\n"
    b"To: Bob <bob@example.com>\n"
    b"Date: Tue, 08 Dec 2026 10:00:00 +0000\n"
    b"Subject: Offline Test Message\n"
    b"Message-ID: <offline-test-1@example.com>\n"
    b"\n"
    b"Hello from a local archive.\n\n"
)


class TestCliUsability(unittest.TestCase):
    def test_version_flags(self):
        for flag in ("--version", "-V", "version"):
            buf = io.StringIO()
            with redirect_stdout(buf):
                mail2mail.main([flag])
            out = buf.getvalue().strip()
            self.assertEqual(out, f"mail2mail {mail_inspect.MAIL2MAIL_VERSION}")

    def test_inspect_mbox_file_json_and_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            mbox_path = os.path.join(tmp, "sample.mbox")
            with open(mbox_path, "wb") as f:
                f.write(SAMPLE_MBOX)

            json_buf = io.StringIO()
            with redirect_stdout(json_buf):
                mail2mail.main(["inspect", mbox_path, "--json"])
            data = json.loads(json_buf.getvalue())
            self.assertEqual(data["format"], "MBOX")
            self.assertFalse(data["is_directory"])
            self.assertGreater(data["size_bytes"], 0)
            self.assertIn("specification", data)
            self.assertIn("to_eml", data["recommended_commands"])
            self.assertIn("validate", data["recommended_commands"])

            # Verify mail2mcp delegates to the same shared classifier
            mcp_data = mail2mcp.classify_mailbox_format(mbox_path)
            self.assertEqual(mcp_data["format"], data["format"])

            text_buf = io.StringIO()
            with redirect_stdout(text_buf):
                mail2mail.main(["inspect", mbox_path])
            text = text_buf.getvalue()
            self.assertIn("MAIL2MAIL MAILBOX INSPECTION", text)
            self.assertIn("MBOX", text)
            self.assertIn("Suggested Commands:", text)

    def test_inspect_maildir_directory_and_missing_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            maildir = os.path.join(tmp, "my_maildir")
            os.makedirs(os.path.join(maildir, "cur"))
            os.makedirs(os.path.join(maildir, "new"))
            os.makedirs(os.path.join(maildir, "tmp"))
            with open(os.path.join(maildir, "cur", "1700000000.1.host;2,S"), "wb") as f:
                f.write(b"Subject: Maildir test\n\nBody\n")

            buf = io.StringIO()
            with redirect_stdout(buf):
                mail2mail.main(["inspect", maildir, "--json"])
            data = json.loads(buf.getvalue())
            self.assertEqual(data["format"], "MAILDIR")
            self.assertTrue(data["is_directory"])
            self.assertEqual(data["file_count"], 1)

            err_buf = io.StringIO()
            with self.assertRaises(SystemExit) as ctx, redirect_stderr(err_buf):
                mail2mail.main(["inspect", os.path.join(tmp, "does_not_exist.mbox")])
            self.assertEqual(ctx.exception.code, 2)

    def test_doctor_json_and_text(self):
        json_buf = io.StringIO()
        with redirect_stdout(json_buf):
            mail2mail.main(["doctor", "--json"])
        report = json.loads(json_buf.getvalue())
        self.assertEqual(report["version"], mail_inspect.MAIL2MAIL_VERSION)
        self.assertTrue(report["python_ok"])
        self.assertIn("native_picker_backend", report)
        self.assertIn("throughput_history_exists", report)
        self.assertGreaterEqual(len(report["checks"]), 4)
        py_check = next(c for c in report["checks"] if c["id"] == "python_runtime")
        self.assertIn(">= 3.10", py_check["label"])

        with mock.patch.object(mail_inspect.sys, "version_info", (3, 9, 18, "final", 0)):
            old_py = mail_inspect.run_doctor()
            self.assertFalse(old_py["python_ok"])
            old_check = next(c for c in old_py["checks"] if c["id"] == "python_runtime")
            self.assertEqual(old_check["status"], "warn")

        text_buf = io.StringIO()
        with redirect_stdout(text_buf):
            mail2mail.main(["doctor"])
        text = text_buf.getvalue()
        self.assertIn("MAIL2MAIL DOCTOR", text)
        self.assertIn("File Picker:", text)

    def test_batch_init_template_and_force_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "starter_batch.json")
            buf = io.StringIO()
            with redirect_stdout(buf):
                mail2mail.main(["batch", "init", out_path, "--to", "mbox", "--json"])
            summary = json.loads(buf.getvalue())
            self.assertEqual(summary["job_count"], 2)
            self.assertTrue(os.path.exists(out_path))

            raw, resolved_dir = mail_batch.load_manifest_data(out_path)
            plan = mail_batch.normalize_and_validate_manifest(
                raw, manifest_dir=resolved_dir, check_sources_exist=False
            )
            self.assertEqual(len(plan["jobs"]), 2)

            # Without --force, existing file must not be overwritten
            err_buf = io.StringIO()
            with self.assertRaises(SystemExit) as ctx, redirect_stderr(err_buf):
                mail2mail.main(["batch", "init", out_path])
            self.assertEqual(ctx.exception.code, 2)
            self.assertIn("--force", err_buf.getvalue())

            # With --force, overwrite succeeds
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                mail2mail.main(["batch", "init", out_path, "--name", "Custom Migration", "--force", "--json"])
            summary2 = json.loads(buf2.getvalue())
            self.assertEqual(summary2["name"], "Custom Migration")

    def test_batch_init_scan_directory_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            scan_dir = os.path.join(tmp, "archives")
            os.makedirs(scan_dir)
            with open(os.path.join(scan_dir, "inbox.mbox"), "wb") as f:
                f.write(SAMPLE_MBOX)
            with open(os.path.join(scan_dir, "notes.txt"), "w", encoding="utf-8") as f:
                f.write("ignore me")
            with open(os.path.join(scan_dir, ".hidden.mbox"), "wb") as f:
                f.write(SAMPLE_MBOX)
            maildir = os.path.join(scan_dir, "sent_maildir")
            os.makedirs(os.path.join(maildir, "cur"))
            os.makedirs(os.path.join(maildir, "new"))

            out_path = os.path.join(tmp, "scanned_manifest.json")
            buf = io.StringIO()
            with redirect_stdout(buf):
                mail2mail.main([
                    "batch", "init", out_path,
                    "--scan", scan_dir,
                    "--to", "eml",
                    "--concurrency", "3",
                    "--json",
                ])
            summary = json.loads(buf.getvalue())
            self.assertEqual(summary["job_count"], 2)

            raw, resolved_dir = mail_batch.load_manifest_data(out_path)
            plan = mail_batch.normalize_and_validate_manifest(
                raw, manifest_dir=resolved_dir, check_sources_exist=True
            )
            self.assertEqual(plan["concurrency"], 3)
            self.assertEqual(len(plan["jobs"]), 2)
            job_ids = {j["id"] for j in plan["jobs"]}
            self.assertEqual(job_ids, {"inbox", "sent_maildir"})

    def test_pick_inspect_option(self):
        with tempfile.TemporaryDirectory() as tmp:
            mbox_path = os.path.join(tmp, "pick_sample.mbox")
            with open(mbox_path, "wb") as f:
                f.write(SAMPLE_MBOX)

            buf = io.StringIO()
            with (
                mock.patch("file_picker.pick_source", return_value=mbox_path),
                mock.patch("builtins.input", return_value="4"),
                redirect_stdout(buf),
            ):
                mail2mail.main(["pick"])
            out = buf.getvalue()
            self.assertIn("MAIL2MAIL MAILBOX INSPECTION", out)
            self.assertIn("MBOX", out)


if __name__ == "__main__":
    unittest.main()
