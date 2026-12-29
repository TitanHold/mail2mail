#!/usr/bin/env python3
"""
mail_csv_export.py — Zero-dependency CSV exporter for JMAP telemetry logs and batch queues.

Provides pure Python 3.10+ standard-library routines used by both `mail2jmap export`
and `mail2batch export` (as well as live `--export-csv` / `--export-log-csv` flags)
to dump raw structured JMAP JSONL telemetry logs and batch conversion queues into
clean, RFC 4180 CSV files with spreadsheet formula-injection neutralization and
atomic file writes.
"""

from __future__ import annotations

import csv
import json
import math
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from mail_io_utils import csv_formula_safe_str

VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARN", "ERROR")
VALID_BATCH_STATUS_FILTERS = ("all", "running", "completed", "partial", "failed")
VALID_BATCH_FORMATS = ("all", "eml", "mbox", "pst")

JMAP_LOG_CSV_COLUMNS: Tuple[str, ...] = (
    "line_number",
    "timestamp_utc",
    "run_id",
    "level",
    "event",
    "mailbox_id",
    "mailbox_name",
    "jmap_methods",
    "http_method",
    "http_status",
    "ok",
    "duration_ms",
    "request_bytes",
    "response_bytes",
    "size_bytes",
    "page_position",
    "page_queried",
    "page_fetched",
    "page_skipped_checkpoint",
    "folder_fetched_total",
    "cumulative_fetched",
    "cumulative_skipped_checkpoint",
    "server_total_emails",
    "progress_pct",
    "eta_ms",
    "code",
    "email_id",
    "blob_id",
    "filename",
    "expected",
    "actual",
    "message",
    "error",
    "details_json",
)

BATCH_QUEUE_CSV_COLUMNS: Tuple[str, ...] = (
    "index",
    "queue_name",
    "queue_status",
    "concurrency",
    "job_id",
    "job_name",
    "target_format",
    "source",
    "target",
    "status",
    "raw_status",
    "enabled",
    "depends_on",
    "messages_processed",
    "messages_total",
    "progress_pct",
    "duration_sec",
    "eta_sec",
    "exit_code",
    "dry_run",
    "started_at_utc",
    "finished_at_utc",
    "validation_valid",
    "validation_status",
    "validation_errors",
    "validation_warnings",
    "reason",
    "error",
)

_BATCH_KNOWN_JOB_KEYS = {
    "id",
    "name",
    "source",
    "target",
    "target_format",
    "status",
    "enabled",
    "depends_on",
    "messages_processed",
    "messages_total",
    "progress_pct",
    "duration_sec",
    "eta_sec",
    "exit_code",
    "dry_run",
    "started_at_utc",
    "finished_at_utc",
    "validation",
    "reason",
    "error",
    "stdout",
    "stderr",
    "command",
}


class CsvExportError(ValueError):
    """Raised when an input file, filter parameter, or output path is invalid for CSV export."""


def sanitize_csv_cell(value: Any) -> str:
    """Convert a value to a CSV-safe string with spreadsheet formula-injection neutralization."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return ""
        return str(value)
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    else:
        text = str(value)

    return csv_formula_safe_str(text, allow_plain_numbers=True)


def _validate_io_path(path: str, label: str, *, allow_stdout: bool = False) -> str:
    if not isinstance(path, str) or not path.strip():
        raise CsvExportError(f"{label} path cannot be empty.")
    if "\x00" in path:
        raise CsvExportError(f"Invalid null byte in {label} path.")
    cleaned = path.strip()
    if allow_stdout and cleaned == "-":
        return "-"
    return os.path.abspath(cleaned)


def _write_csv_rows(
    output_path: str,
    fieldnames: Sequence[str],
    rows: Sequence[Dict[str, Any]],
) -> None:
    """Write rows as UTF-8 RFC 4180 CSV either atomically to disk or directly to stdout ('-')."""
    if output_path == "-":
        writer = csv.DictWriter(
            sys.stdout,
            fieldnames=list(fieldnames),
            extrasaction="ignore",
            lineterminator="\n",
        )
        writer.writeheader()
        for row in rows:
            writer.writerow({col: sanitize_csv_cell(row.get(col)) for col in fieldnames})
        sys.stdout.flush()
        return

    parent_dir = os.path.dirname(output_path) or "."
    os.makedirs(parent_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".mail2mail_csv_", suffix=".tmp", dir=parent_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fp:
            writer = csv.DictWriter(
                fp,
                fieldnames=list(fieldnames),
                extrasaction="ignore",
                lineterminator="\n",
            )
            writer.writeheader()
            for row in rows:
                writer.writerow({col: sanitize_csv_cell(row.get(col)) for col in fieldnames})
            fp.flush()
            try:
                os.fsync(fp.fileno())
            except OSError:
                pass
        os.replace(tmp_path, output_path)
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


def _parse_iso_utc(raw: Optional[str], *, param_name: str = "timestamp") -> Optional[datetime]:
    if raw is None or not str(raw).strip():
        return None
    text = str(raw).strip()
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise CsvExportError(f"Invalid ISO-8601 {param_name} '{raw}': {exc}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt


def _normalize_log_level(level: Optional[str]) -> Optional[str]:
    if level is None or not str(level).strip():
        return None
    norm = str(level).strip().upper()
    if norm == "WARNING":
        norm = "WARN"
    if norm not in VALID_LOG_LEVELS:
        raise CsvExportError(
            f"Unsupported log level '{level}'. Expected one of: {', '.join(VALID_LOG_LEVELS)}."
        )
    return norm


def _record_level(rec: Dict[str, Any]) -> str:
    raw = str(rec.get("level") or "INFO").strip().upper()
    return "WARN" if raw == "WARNING" else raw


def _extract_jmap_methods(rec: Dict[str, Any]) -> List[str]:
    methods = rec.get("jmap_methods")
    if isinstance(methods, list):
        return [str(m) for m in methods if m is not None and str(m).strip()]
    if isinstance(methods, str) and methods.strip():
        return [m.strip() for m in methods.split(",") if m.strip()]
    return []


def _load_jmap_log_records(input_path: str) -> Tuple[List[Tuple[int, Dict[str, Any]]], int]:
    """Load structured JMAP telemetry records from a .jsonl file (or JSON array/object)."""
    if not os.path.isfile(input_path):
        raise FileNotFoundError(f"JMAP telemetry log file not found: {input_path}")

    records: List[Tuple[int, Dict[str, Any]]] = []
    malformed_lines = 0

    with open(input_path, "r", encoding="utf-8", errors="replace") as fp:
        raw_lines = fp.readlines()

    # Check if the file is a single JSON array or wrapper object instead of JSONL
    non_empty = [ln.strip() for ln in raw_lines if ln.strip()]
    if non_empty and non_empty[0].startswith("["):
        try:
            parsed = json.loads("".join(raw_lines))
            if isinstance(parsed, list):
                for idx, item in enumerate(parsed, start=1):
                    if isinstance(item, dict):
                        records.append((idx, item))
                    else:
                        malformed_lines += 1
                return records, malformed_lines
        except json.JSONDecodeError:
            pass

    for line_no, raw_line in enumerate(raw_lines, start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            malformed_lines += 1
            continue
        if isinstance(obj, dict):
            records.append((line_no, obj))
        else:
            malformed_lines += 1

    return records, malformed_lines


def _build_jmap_log_row(
    line_no: int,
    rec: Dict[str, Any],
    *,
    include_raw_json: bool = False,
) -> Dict[str, Any]:
    methods = _extract_jmap_methods(rec)
    details = rec.get("details")
    details_json = (
        json.dumps(details, ensure_ascii=False, separators=(",", ":"))
        if details is not None
        else ""
    )
    row: Dict[str, Any] = {
        "line_number": line_no,
        "timestamp_utc": rec.get("timestamp_utc") or rec.get("timestamp") or "",
        "run_id": rec.get("run_id") or "",
        "level": _record_level(rec),
        "event": rec.get("event") or "",
        "mailbox_id": rec.get("mailbox_id") or "",
        "mailbox_name": rec.get("mailbox_name") or "",
        "jmap_methods": "; ".join(methods),
        "http_method": rec.get("http_method") or "",
        "http_status": rec.get("http_status"),
        "ok": rec.get("ok"),
        "duration_ms": rec.get("duration_ms"),
        "request_bytes": rec.get("request_bytes"),
        "response_bytes": rec.get("response_bytes"),
        "size_bytes": rec.get("size_bytes"),
        "page_position": rec.get("page_position"),
        "page_queried": rec.get("page_queried"),
        "page_fetched": rec.get("page_fetched"),
        "page_skipped_checkpoint": rec.get("page_skipped_checkpoint"),
        "folder_fetched_total": rec.get("folder_fetched_total"),
        "cumulative_fetched": rec.get("cumulative_fetched"),
        "cumulative_skipped_checkpoint": rec.get("cumulative_skipped_checkpoint"),
        "server_total_emails": rec.get("server_total_emails"),
        "progress_pct": rec.get("progress_pct"),
        "eta_ms": rec.get("eta_ms"),
        "code": rec.get("code") or "",
        "email_id": rec.get("email_id") or "",
        "blob_id": rec.get("blob_id") or "",
        "filename": rec.get("filename") or "",
        "expected": rec.get("expected"),
        "actual": rec.get("actual"),
        "message": rec.get("message") or "",
        "error": rec.get("error") or "",
        "details_json": details_json,
    }
    if include_raw_json:
        row["raw_json"] = json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
    return row


def export_jmap_log_to_csv(
    input_path: str,
    output_path: str,
    *,
    level: Optional[str] = None,
    event_type: Optional[str] = None,
    folder: Optional[str] = None,
    method: Optional[str] = None,
    search: Optional[str] = None,
    since: Optional[str] = None,
    until: Optional[str] = None,
    include_raw_json: bool = False,
) -> Dict[str, Any]:
    """Export a structured JMAP telemetry JSONL log file into a formatted CSV file."""
    src_path = _validate_io_path(input_path, "Input JMAP log")
    dst_path = _validate_io_path(output_path, "Output CSV", allow_stdout=True)

    norm_level = _normalize_log_level(level)
    event_filters = (
        {e.strip().lower() for e in str(event_type).split(",") if e.strip()}
        if event_type
        else None
    )
    folder_q = folder.strip().lower() if folder and folder.strip() else None
    method_q = method.strip().lower() if method and method.strip() else None
    search_q = search.strip().lower() if search and search.strip() else None
    since_dt = _parse_iso_utc(since, param_name="since")
    until_dt = _parse_iso_utc(until, param_name="until")
    if since_dt and until_dt and since_dt > until_dt:
        raise CsvExportError("--since timestamp cannot be later than --until timestamp.")

    records, malformed_lines = _load_jmap_log_records(src_path)

    filtered_rows: List[Dict[str, Any]] = []
    for line_no, rec in records:
        rec_lvl = _record_level(rec)
        if norm_level and rec_lvl != norm_level:
            continue

        rec_event = str(rec.get("event") or "").strip().lower()
        if event_filters and rec_event not in event_filters:
            continue

        if folder_q:
            mb_name = str(rec.get("mailbox_name") or "").lower()
            mb_id = str(rec.get("mailbox_id") or "").lower()
            if folder_q not in mb_name and folder_q not in mb_id:
                continue

        if method_q:
            methods_lower = [m.lower() for m in _extract_jmap_methods(rec)]
            http_method = str(rec.get("http_method") or "").lower()
            if not any(method_q in m for m in methods_lower) and method_q not in http_method:
                continue

        if since_dt or until_dt:
            ts_raw = rec.get("timestamp_utc") or rec.get("timestamp")
            try:
                rec_dt = _parse_iso_utc(ts_raw, param_name="record timestamp")
            except CsvExportError:
                rec_dt = None
            if rec_dt is None:
                continue
            if since_dt and rec_dt < since_dt:
                continue
            if until_dt and rec_dt > until_dt:
                continue

        if search_q:
            haystack_parts = [
                str(rec.get("event") or ""),
                str(rec.get("message") or ""),
                str(rec.get("error") or ""),
                str(rec.get("code") or ""),
                str(rec.get("mailbox_name") or ""),
                str(rec.get("mailbox_id") or ""),
                str(rec.get("http_method") or ""),
                " ".join(_extract_jmap_methods(rec)),
                str(rec.get("filename") or ""),
                str(rec.get("email_id") or ""),
                str(rec.get("url") or ""),
            ]
            if search_q not in " ".join(haystack_parts).lower():
                continue

        filtered_rows.append(_build_jmap_log_row(line_no, rec, include_raw_json=include_raw_json))

    columns = list(JMAP_LOG_CSV_COLUMNS)
    if include_raw_json:
        columns.append("raw_json")

    _write_csv_rows(dst_path, columns, filtered_rows)

    return {
        "kind": "jmap_telemetry_log",
        "source": src_path,
        "output": dst_path,
        "rows_exported": len(filtered_rows),
        "total_records": len(records),
        "malformed_lines": malformed_lines,
        "columns": columns,
        "filters": {
            "level": norm_level,
            "event": sorted(event_filters) if event_filters else None,
            "folder": folder.strip() if folder and folder.strip() else None,
            "method": method.strip() if method and method.strip() else None,
            "search": search.strip() if search and search.strip() else None,
            "since": since,
            "until": until,
            "include_raw_json": bool(include_raw_json),
        },
    }


def classify_batch_task_status(raw_status: Any) -> str:
    """Classify a raw batch job status into 'running', 'completed', 'partial', or 'failed'."""
    norm = str(raw_status or "").strip().lower()
    if norm in ("failed", "fail", "error", "aborted", "interrupted", "cancelled", "canceled", "timeout"):
        return "failed"
    if norm == "partial":
        return "partial"
    if norm in ("succeeded", "success", "completed", "complete", "done", "passed", "skipped", "skipped_completed"):
        return "completed"
    return "running"


def _infer_target_format(job: Dict[str, Any]) -> str:
    raw = str(job.get("target_format") or "").strip().lower()
    if raw in ("eml", "mbox", "pst"):
        return raw
    target = str(job.get("target") or "").strip().lower()
    if target.endswith(".pst"):
        return "pst"
    if target.endswith((".mbox", ".mbox.gz", ".mbox.bz2", ".mbox.xz")):
        return "mbox"
    return "eml"


def _to_optional_number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(num) or math.isinf(num):
        return None
    return num


def _build_batch_job_row(
    idx: int,
    job: Dict[str, Any],
    *,
    queue_name: str,
    queue_status: str,
    concurrency: Any,
    queue_dry_run: Any,
    include_options: bool = False,
) -> Dict[str, Any]:
    raw_status = str(job.get("status") or "queued").strip().lower()
    status_bucket = classify_batch_task_status(raw_status)
    target_format = _infer_target_format(job)

    depends_raw = job.get("depends_on")
    if isinstance(depends_raw, list):
        depends_str = "; ".join(str(d) for d in depends_raw if d is not None and str(d).strip())
    elif isinstance(depends_raw, str):
        depends_str = depends_raw.strip()
    else:
        depends_str = ""

    msg_proc = _to_optional_number(job.get("messages_processed"))
    msg_total = _to_optional_number(job.get("messages_total"))
    explicit_pct = _to_optional_number(job.get("progress_pct"))
    if explicit_pct is not None:
        progress_pct: Any = round(min(100.0, max(0.0, explicit_pct)), 2)
    elif msg_proc is not None and msg_total is not None and msg_total > 0:
        progress_pct = round(min(100.0, max(0.0, (msg_proc / msg_total) * 100.0)), 2)
    elif status_bucket == "completed":
        progress_pct = 100.0
    else:
        progress_pct = ""

    validation = job.get("validation") if isinstance(job.get("validation"), dict) else None
    val_valid: Any = ""
    val_status = ""
    val_errors: Any = ""
    val_warnings: Any = ""
    if validation is not None:
        val_valid = validation.get("valid")
        val_status = str(validation.get("status") or ("PASS" if validation.get("valid") else "FAIL"))
        if validation.get("error_count") is not None:
            val_errors = validation.get("error_count")
        elif isinstance(validation.get("errors"), list):
            val_errors = len(validation["errors"])
        if validation.get("warning_count") is not None:
            val_warnings = validation.get("warning_count")
        elif isinstance(validation.get("warnings"), list):
            val_warnings = len(validation["warnings"])

    enabled = job.get("enabled")
    if enabled is None:
        enabled = True

    dry_run = job.get("dry_run")
    if dry_run is None:
        dry_run = queue_dry_run

    row: Dict[str, Any] = {
        "index": idx,
        "queue_name": queue_name,
        "queue_status": queue_status,
        "concurrency": concurrency,
        "job_id": job.get("id") or f"job-{idx}",
        "job_name": job.get("name") or job.get("id") or f"Job {idx}",
        "target_format": target_format,
        "source": job.get("source") or "",
        "target": job.get("target") or "",
        "status": status_bucket,
        "raw_status": raw_status,
        "enabled": bool(enabled),
        "depends_on": depends_str,
        "messages_processed": int(msg_proc) if msg_proc is not None and msg_proc.is_integer() else msg_proc,
        "messages_total": int(msg_total) if msg_total is not None and msg_total.is_integer() else msg_total,
        "progress_pct": progress_pct,
        "duration_sec": job.get("duration_sec"),
        "eta_sec": job.get("eta_sec"),
        "exit_code": job.get("exit_code"),
        "dry_run": bool(dry_run) if dry_run is not None else "",
        "started_at_utc": job.get("started_at_utc") or "",
        "finished_at_utc": job.get("finished_at_utc") or "",
        "validation_valid": val_valid,
        "validation_status": val_status,
        "validation_errors": val_errors,
        "validation_warnings": val_warnings,
        "reason": job.get("reason") or "",
        "error": job.get("error") or "",
    }

    if include_options:
        extra_opts: Dict[str, Any] = {}
        if isinstance(job.get("options"), dict):
            extra_opts.update(job["options"])
        for key, val in job.items():
            if key not in _BATCH_KNOWN_JOB_KEYS and key != "options":
                extra_opts[key] = val
        row["options_json"] = (
            json.dumps(extra_opts, ensure_ascii=False, separators=(",", ":"))
            if extra_opts
            else ""
        )

    return row


def export_batch_report_dict_to_csv(
    data: Any,
    output_path: str,
    *,
    source_label: str = "(in-memory)",
    status: Optional[str] = None,
    target_format: Optional[str] = None,
    include_options: bool = False,
) -> Dict[str, Any]:
    """Export an in-memory batch report/manifest payload into a formatted CSV file."""
    dst_path = _validate_io_path(output_path, "Output CSV", allow_stdout=True)

    status_filter = str(status or "all").strip().lower()
    if not status_filter:
        status_filter = "all"
    if status_filter not in VALID_BATCH_STATUS_FILTERS:
        raise CsvExportError(
            f"Unsupported batch status filter '{status}'. "
            f"Expected one of: {', '.join(VALID_BATCH_STATUS_FILTERS)}."
        )

    fmt_filter = str(target_format or "all").strip().lower()
    if not fmt_filter:
        fmt_filter = "all"
    if fmt_filter not in VALID_BATCH_FORMATS:
        raise CsvExportError(
            f"Unsupported batch format filter '{target_format}'. "
            f"Expected one of: {', '.join(VALID_BATCH_FORMATS)}."
        )

    if isinstance(data, list):
        jobs_raw = data
        queue_name = "Batch Queue"
        queue_status = "manifest"
        concurrency: Any = 1
        queue_dry_run: Any = ""
    elif isinstance(data, dict) and isinstance(data.get("jobs"), list):
        jobs_raw = data["jobs"]
        queue_name = str(data.get("name") or "Batch Queue")
        queue_status = str(data.get("status") or "manifest")
        concurrency = data.get("concurrency") if data.get("concurrency") is not None else 1
        queue_dry_run = data.get("dry_run")
    else:
        raise CsvExportError(
            "Batch queue JSON must be either an object containing a 'jobs' list or a JSON list of job objects."
        )

    rows: List[Dict[str, Any]] = []
    total_jobs = 0
    for idx, job in enumerate(jobs_raw, start=1):
        if not isinstance(job, dict):
            continue
        total_jobs += 1
        row = _build_batch_job_row(
            idx,
            job,
            queue_name=queue_name,
            queue_status=queue_status,
            concurrency=concurrency,
            queue_dry_run=queue_dry_run,
            include_options=include_options,
        )
        if status_filter != "all" and row["status"] != status_filter:
            continue
        if fmt_filter != "all" and row["target_format"] != fmt_filter:
            continue
        rows.append(row)

    columns = list(BATCH_QUEUE_CSV_COLUMNS)
    if include_options:
        columns.append("options_json")

    _write_csv_rows(dst_path, columns, rows)

    return {
        "kind": "batch_queue",
        "source": source_label,
        "output": dst_path,
        "queue_name": queue_name,
        "queue_status": queue_status,
        "rows_exported": len(rows),
        "total_jobs": total_jobs,
        "columns": columns,
        "filters": {
            "status": status_filter,
            "target_format": fmt_filter,
            "include_options": bool(include_options),
        },
    }


def export_batch_queue_to_csv(
    input_path: str,
    output_path: str,
    *,
    status: Optional[str] = None,
    target_format: Optional[str] = None,
    include_options: bool = False,
) -> Dict[str, Any]:
    """Export a batch execution report JSON or batch manifest JSON file into a formatted CSV file."""
    src_path = _validate_io_path(input_path, "Input batch queue JSON")
    if not os.path.isfile(src_path):
        raise FileNotFoundError(f"Batch queue JSON file not found: {src_path}")

    try:
        with open(src_path, "r", encoding="utf-8") as fp:
            data = json.load(fp)
    except json.JSONDecodeError as exc:
        raise CsvExportError(f"Invalid JSON in '{src_path}': {exc}") from exc

    return export_batch_report_dict_to_csv(
        data,
        output_path,
        source_label=src_path,
        status=status,
        target_format=target_format,
        include_options=include_options,
    )


def default_csv_output_path(input_path: str) -> str:
    """Derive a default sibling .csv path from an input .jsonl or .json path."""
    base, _ext = os.path.splitext(input_path)
    return f"{base}.csv" if base else f"{input_path}.csv"


def format_csv_export_summary(summary: Dict[str, Any]) -> str:
    """Format a human-readable CLI confirmation message for a completed CSV export."""
    kind = summary.get("kind")
    out = summary.get("output")
    rows = summary.get("rows_exported", 0)
    cols = len(summary.get("columns") or [])
    dest_label = "stdout" if out == "-" else str(out)
    if kind == "jmap_telemetry_log":
        total = summary.get("total_records", rows)
        malformed = summary.get("malformed_lines", 0)
        extra = f" ({malformed} malformed line(s) skipped)" if malformed else ""
        return (
            f"[+] Exported {rows}/{total} JMAP telemetry record(s) ({cols} columns) "
            f"to CSV: {dest_label}{extra}"
        )
    total = summary.get("total_jobs", rows)
    qname = summary.get("queue_name") or "Batch Queue"
    return (
        f"[+] Exported {rows}/{total} batch queue task(s) from '{qname}' ({cols} columns) "
        f"to CSV: {dest_label}"
    )
