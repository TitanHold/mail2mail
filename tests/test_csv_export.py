#!/usr/bin/env python3
"""
tests/test_csv_export.py — Unit and CLI end-to-end tests for CSV export in mail2jmap and mail2batch.
"""

from __future__ import annotations

import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import mail_csv_export
from mail_csv_export import (
    BATCH_QUEUE_CSV_COLUMNS,
    CsvExportError,
    JMAP_LOG_CSV_COLUMNS,
    classify_batch_task_status,
    export_batch_queue_to_csv,
    export_batch_report_dict_to_csv,
    export_jmap_log_to_csv,
    sanitize_csv_cell,
)

SAMPLE_JMAP_LOG = os.path.join(REPO_ROOT, "samples", "jmap_logs", "fastmail_sync_with_errors.jsonl")
SAMPLE_BATCH_REPORT = os.path.join(REPO_ROOT, "samples", "batch", "sample_batch_queue_report.json")
SAMPLE_BATCH_MANIFEST = os.path.join(REPO_ROOT, "samples", "batch", "sample_batch_manifest.json")


def _read_csv_file(path: str) -> tuple[list[str], list[dict[str, str]]]:
    with open(path, "r", encoding="utf-8", newline="") as fp:
        reader = csv.DictReader(fp)
        return list(reader.fieldnames or []), list(reader)


def _read_csv_text(text: str) -> tuple[list[str], list[dict[str, str]]]:
    reader = csv.DictReader(io.StringIO(text))
    return list(reader.fieldnames or []), list(reader)


class TestCsvSanitization(unittest.TestCase):
    def test_primitive_types(self) -> None:
        self.assertEqual(sanitize_csv_cell(None), "")
        self.assertEqual(sanitize_csv_cell(True), "true")
        self.assertEqual(sanitize_csv_cell(False), "false")
        self.assertEqual(sanitize_csv_cell(42), "42")
        self.assertEqual(sanitize_csv_cell(-17), "-17")
        self.assertEqual(sanitize_csv_cell(3.25), "3.25")
        self.assertEqual(sanitize_csv_cell(float("nan")), "")
        self.assertEqual(sanitize_csv_cell(float("inf")), "")
        self.assertEqual(sanitize_csv_cell({"a": 1}), '{"a":1}')

    def test_formula_injection_neutralization(self) -> None:
        self.assertEqual(sanitize_csv_cell("=SUM(A1:A5)"), "'=SUM(A1:A5)")
        self.assertEqual(sanitize_csv_cell("+cmd|' /C calc'!A0"), "'+cmd|' /C calc'!A0")
        self.assertEqual(sanitize_csv_cell("-1+1"), "'-1+1")
        self.assertEqual(sanitize_csv_cell("@SUM(1,2)"), "'@SUM(1,2)")
        self.assertEqual(sanitize_csv_cell("\t=1+1"), "'\t=1+1")
        self.assertEqual(sanitize_csv_cell(" =HYPERLINK(\"http://evil\")"), "' =HYPERLINK(\"http://evil\")")
        self.assertEqual(sanitize_csv_cell("\n=1+1"), "'\n=1+1")
        self.assertEqual(sanitize_csv_cell("\v+1+1"), "'\v+1+1")
        self.assertEqual(sanitize_csv_cell("\f@SUM(1,2)"), "'\f@SUM(1,2)")
        self.assertEqual(sanitize_csv_cell("\ufeff=CMD()"), "'\ufeff=CMD()")
        self.assertEqual(sanitize_csv_cell("\uff1d1+1"), "'\uff1d1+1")
        self.assertEqual(sanitize_csv_cell("\nhello"), "\nhello")
        # Plain negative numbers remain untouched
        self.assertEqual(sanitize_csv_cell("-42"), "-42")
        self.assertEqual(sanitize_csv_cell("-3.14"), "-3.14")


class TestJmapLogCsvExport(unittest.TestCase):
    def test_export_full_sample_jmap_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_csv = os.path.join(tmpdir, "jmap_full.csv")
            summary = export_jmap_log_to_csv(SAMPLE_JMAP_LOG, out_csv)

            self.assertEqual(summary["kind"], "jmap_telemetry_log")
            self.assertEqual(summary["malformed_lines"], 0)
            self.assertGreater(summary["rows_exported"], 50)
            self.assertEqual(summary["rows_exported"], summary["total_records"])

            headers, rows = _read_csv_file(out_csv)
            self.assertEqual(tuple(headers), JMAP_LOG_CSV_COLUMNS)
            self.assertEqual(len(rows), summary["rows_exported"])
            self.assertEqual(rows[0]["event"], "session_discovery")
            self.assertEqual(rows[0]["http_status"], "200")
            self.assertEqual(rows[0]["ok"], "true")

    def test_jmap_log_filters_and_include_raw(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            # Filter ERROR events in Inbox
            out_err = os.path.join(tmpdir, "jmap_err.csv")
            summary = export_jmap_log_to_csv(
                SAMPLE_JMAP_LOG,
                out_err,
                level="ERROR",
                folder="Inbox",
                include_raw_json=True,
            )
            headers, rows = _read_csv_file(out_err)
            self.assertIn("raw_json", headers)
            self.assertGreater(len(rows), 0)
            self.assertEqual(len(rows), summary["rows_exported"])
            for row in rows:
                self.assertEqual(row["level"], "ERROR")
                self.assertIn("inbox", row["mailbox_name"].lower())
                raw_obj = json.loads(row["raw_json"])
                self.assertEqual(raw_obj["event"], row["event"])

            # Filter by JMAP method + search + timestamp window
            out_method = os.path.join(tmpdir, "jmap_method.csv")
            export_jmap_log_to_csv(
                SAMPLE_JMAP_LOG,
                out_method,
                event_type="api_call",
                method="Email/get",
                search="429",
                since="2026-12-08T16:15:00Z",
                until="2026-12-08T16:15:10Z",
            )
            _, method_rows = _read_csv_file(out_method)
            self.assertEqual(len(method_rows), 1)
            self.assertEqual(method_rows[0]["http_status"], "429")
            self.assertEqual(method_rows[0]["jmap_methods"], "Email/get")

    def test_malformed_lines_and_formula_neutralization(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = os.path.join(tmpdir, "mixed.jsonl")
            out_csv = os.path.join(tmpdir, "mixed.csv")
            with open(log_path, "w", encoding="utf-8") as fp:
                fp.write(
                    json.dumps(
                        {
                            "timestamp_utc": "2026-12-08T12:00:00Z",
                            "level": "WARNING",
                            "event": "reconciliation_error",
                            "mailbox_name": "=Inbox",
                            "message": "+SUM(A1:A2)",
                            "error": "@cmd",
                        }
                    )
                    + "\n"
                )
                fp.write("{this is not valid json\n")
                fp.write("   \n")
                fp.write('["not", "a", "dict"]\n')

            summary = export_jmap_log_to_csv(log_path, out_csv)
            self.assertEqual(summary["rows_exported"], 1)
            self.assertEqual(summary["total_records"], 1)
            self.assertEqual(summary["malformed_lines"], 2)

            _, rows = _read_csv_file(out_csv)
            self.assertEqual(rows[0]["level"], "WARN")
            self.assertEqual(rows[0]["mailbox_name"], "'=Inbox")
            self.assertEqual(rows[0]["message"], "'+SUM(A1:A2)")
            self.assertEqual(rows[0]["error"], "'@cmd")

    def test_invalid_inputs_raise_clean_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_csv = os.path.join(tmpdir, "out.csv")
            with self.assertRaises(FileNotFoundError):
                export_jmap_log_to_csv(os.path.join(tmpdir, "missing.jsonl"), out_csv)
            with self.assertRaises(CsvExportError):
                export_jmap_log_to_csv(SAMPLE_JMAP_LOG, out_csv, level="CRITICAL")
            with self.assertRaises(CsvExportError):
                export_jmap_log_to_csv(
                    SAMPLE_JMAP_LOG,
                    out_csv,
                    since="2026-12-09T00:00:00Z",
                    until="2026-12-08T00:00:00Z",
                )
            with self.assertRaises(CsvExportError):
                export_jmap_log_to_csv("bad\x00path.jsonl", out_csv)


class TestBatchQueueCsvExport(unittest.TestCase):
    def test_status_classification(self) -> None:
        self.assertEqual(classify_batch_task_status("running"), "running")
        self.assertEqual(classify_batch_task_status("queued"), "running")
        self.assertEqual(classify_batch_task_status("succeeded"), "completed")
        self.assertEqual(classify_batch_task_status("skipped_completed"), "completed")
        self.assertEqual(classify_batch_task_status("partial"), "partial")
        self.assertEqual(classify_batch_task_status(" PARTIAL "), "partial")
        self.assertEqual(classify_batch_task_status("failed"), "failed")
        self.assertEqual(classify_batch_task_status("aborted"), "failed")
        self.assertEqual(classify_batch_task_status("interrupted"), "failed")

    def test_export_full_sample_batch_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_csv = os.path.join(tmpdir, "batch_full.csv")
            summary = export_batch_queue_to_csv(SAMPLE_BATCH_REPORT, out_csv)

            self.assertEqual(summary["kind"], "batch_queue")
            self.assertEqual(summary["total_jobs"], 8)
            self.assertEqual(summary["rows_exported"], 8)
            self.assertEqual(summary["queue_name"], "Q4 Multi-Mailbox Enterprise Migration")

            headers, rows = _read_csv_file(out_csv)
            self.assertEqual(tuple(headers), BATCH_QUEUE_CSV_COLUMNS)
            self.assertEqual(len(rows), 8)

            by_id = {r["job_id"]: r for r in rows}
            self.assertEqual(by_id["exec-mbox-to-eml"]["status"], "completed")
            self.assertEqual(by_id["exec-mbox-to-eml"]["progress_pct"], "100.0")
            self.assertEqual(by_id["exec-mbox-to-eml"]["validation_valid"], "true")
            self.assertEqual(by_id["exec-mbox-to-eml"]["validation_status"], "PASS")
            self.assertEqual(by_id["legal-hold-pst"]["status"], "running")
            self.assertEqual(by_id["legal-hold-pst"]["eta_sec"], "23.4")
            self.assertEqual(by_id["legal-hold-pst"]["progress_pct"], "65.31")

    def test_batch_filters_status_and_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            for status_key, expected_count in [("running", 2), ("completed", 4), ("failed", 2)]:
                out_csv = os.path.join(tmpdir, f"batch_{status_key}.csv")
                summary = export_batch_queue_to_csv(SAMPLE_BATCH_REPORT, out_csv, status=status_key)
                self.assertEqual(summary["rows_exported"], expected_count)
                _, rows = _read_csv_file(out_csv)
                self.assertEqual(len(rows), expected_count)
                self.assertTrue(all(r["status"] == status_key for r in rows))

            out_fmt = os.path.join(tmpdir, "batch_eml_completed.csv")
            summary = export_batch_queue_to_csv(
                SAMPLE_BATCH_REPORT, out_fmt, status="completed", target_format="eml"
            )
            _, rows = _read_csv_file(out_fmt)
            self.assertEqual(len(rows), summary["rows_exported"])
            self.assertGreater(len(rows), 0)
            self.assertTrue(all(r["target_format"] == "eml" and r["status"] == "completed" for r in rows))

    def test_export_manifest_with_options_and_formula_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_csv = os.path.join(tmpdir, "manifest.csv")
            summary = export_batch_queue_to_csv(
                SAMPLE_BATCH_MANIFEST, out_csv, include_options=True
            )
            self.assertEqual(summary["rows_exported"], 3)
            self.assertEqual(summary["queue_status"], "manifest")
            headers, rows = _read_csv_file(out_csv)
            self.assertIn("options_json", headers)
            opts = json.loads(rows[0]["options_json"])
            self.assertEqual(opts["layout"], "month")
            self.assertEqual(opts["naming"], "subject")

            # Direct in-memory list payload with formula injection values
            out_mem = os.path.join(tmpdir, "mem.csv")
            export_batch_report_dict_to_csv(
                [
                    {
                        "id": "evil-job",
                        "name": "=CMD()",
                        "source": "+source.mbox",
                        "target": "out/dest.mbox",
                        "status": "failed",
                        "error": "@BAD_ERROR",
                    }
                ],
                out_mem,
            )
            _, mem_rows = _read_csv_file(out_mem)
            self.assertEqual(mem_rows[0]["job_name"], "'=CMD()")
            self.assertEqual(mem_rows[0]["source"], "'+source.mbox")
            self.assertEqual(mem_rows[0]["error"], "'@BAD_ERROR")
            self.assertEqual(mem_rows[0]["target_format"], "mbox")

    def test_partial_status_filter(self) -> None:
        jobs = [
            {"id": "j-run", "source": "a.mbox", "target": "a", "status": "running"},
            {"id": "j-part", "source": "b.mbox", "target": "b", "status": "partial"},
            {"id": "j-ok", "source": "c.mbox", "target": "c", "status": "succeeded"},
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            for filt, expected_ids in (
                ("partial", ["j-part"]),
                ("running", ["j-run"]),
                ("completed", ["j-ok"]),
            ):
                out_csv = os.path.join(tmpdir, f"filter_{filt}.csv")
                summary = export_batch_report_dict_to_csv(jobs, out_csv, status=filt)
                self.assertEqual(summary["rows_exported"], 1)
                _, rows = _read_csv_file(out_csv)
                self.assertEqual([r["job_id"] for r in rows], expected_ids)
                self.assertEqual(rows[0]["status"], filt)


class TestCliExportCommands(unittest.TestCase):
    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, *args],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_mail2jmap_export_cli_file_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_csv = os.path.join(tmpdir, "cli_jmap.csv")
            proc = self._run(
                "mail2jmap.py",
                "export",
                SAMPLE_JMAP_LOG,
                out_csv,
                "--level",
                "ERROR",
                "--json",
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            summary = json.loads(proc.stdout)
            self.assertEqual(summary["kind"], "jmap_telemetry_log")
            self.assertGreater(summary["rows_exported"], 0)
            _, rows = _read_csv_file(out_csv)
            self.assertEqual(len(rows), summary["rows_exported"])
            self.assertTrue(all(r["level"] == "ERROR" for r in rows))

    def test_mail2mail_jmap_export_stdout_is_pure_csv(self) -> None:
        proc = self._run(
            "mail2mail.py",
            "jmap",
            "export",
            SAMPLE_JMAP_LOG,
            "-",
            "--folder",
            "Inbox",
            "--event",
            "sync_progress",
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        headers, rows = _read_csv_text(proc.stdout)
        self.assertEqual(tuple(headers), JMAP_LOG_CSV_COLUMNS)
        self.assertGreater(len(rows), 0)
        self.assertTrue(all(r["event"] == "sync_progress" and r["mailbox_name"] == "Inbox" for r in rows))

    def test_mail2batch_export_cli_file_and_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_csv = os.path.join(tmpdir, "cli_batch.csv")
            proc = self._run(
                "mail_batch.py",
                "export",
                SAMPLE_BATCH_REPORT,
                "-o",
                out_csv,
                "--status",
                "failed",
                "--json",
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            summary = json.loads(proc.stdout)
            self.assertEqual(summary["kind"], "batch_queue")
            self.assertEqual(summary["rows_exported"], 2)
            _, rows = _read_csv_file(out_csv)
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(r["status"] == "failed" for r in rows))

        # Via unified dispatcher streaming manifest to stdout
        proc_stdout = self._run(
            "mail2mail.py",
            "batch",
            "export",
            SAMPLE_BATCH_MANIFEST,
            "-",
            "--include-options",
        )
        self.assertEqual(proc_stdout.returncode, 0, msg=proc_stdout.stderr)
        headers, rows = _read_csv_text(proc_stdout.stdout)
        self.assertIn("options_json", headers)
        self.assertEqual(len(rows), 3)

    def test_mail2batch_live_dry_run_export_csv_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_csv = os.path.join(tmpdir, "live_batch_queue.csv")
            proc = self._run(
                "mail2mail.py",
                "batch",
                SAMPLE_BATCH_MANIFEST,
                "--dry-run",
                "--export-csv",
                out_csv,
                "--quiet",
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertTrue(os.path.isfile(out_csv))
            headers, rows = _read_csv_file(out_csv)
            self.assertEqual(tuple(headers), BATCH_QUEUE_CSV_COLUMNS)
            self.assertEqual(len(rows), 3)
            self.assertTrue(all(r["dry_run"] == "true" for r in rows))

    def test_cli_error_exit_codes(self) -> None:
        proc_batch = self._run("mail_batch.py", "export", "does_not_exist_12345.json", "-")
        self.assertEqual(proc_batch.returncode, 2)
        self.assertIn("not found", proc_batch.stderr.lower())

        proc_jmap = self._run("mail2jmap.py", "export", "does_not_exist_12345.jsonl", "-")
        self.assertEqual(proc_jmap.returncode, 2)
        self.assertIn("not found", proc_jmap.stderr.lower())

        # --export-log-csv without --log-file fails fast
        proc_jmap_flag = self._run(
            "mail2jmap.py",
            "--token",
            "dummy-token",
            "--out",
            "out.mbox",
            "--export-log-csv",
            "out.csv",
        )
        self.assertEqual(proc_jmap_flag.returncode, 2)
        self.assertIn("--log-file", proc_jmap_flag.stderr)


if __name__ == "__main__":
    unittest.main()
