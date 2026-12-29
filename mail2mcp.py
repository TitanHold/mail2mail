#!/usr/bin/env python3
"""
mail2mcp.py — Model Context Protocol (MCP) Server for mail2mail

Exposes mail2mail's universal email migration, forensic auditing, format sniffing,
and volume splitting capabilities to AI agents (Claude Desktop, Cursor, Antigravity,
AutoGPT) over standard JSON-RPC 2.0 stdio transport.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import itertools
import json
import math
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import mail_audit
import mail_batch
import mail_csv_export
import mail_formats
import mail_inspect
import mail_validate

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "mail2mail-mcp"
SERVER_VERSION = mail_inspect.MAIL2MAIL_VERSION

SUBPROCESS_TIMEOUT_SEC = 300
MAX_SUBPROCESS_OUTPUT_BYTES = 256 * 1024  # 256 KiB cap on captured CLI output

POLICY_READ_ONLY_ONLY = "ReadOnlyOnly"
POLICY_DRY_RUN_ONLY = "DryRunOnly"
POLICY_ALLOW_MUTATING = "AllowMutating"


def resolve_policy_mode(allow_mutating: bool = False, dry_run_only: bool = False) -> str:
    """Resolve MCP policy mode from CLI flags (dry_run_only takes fail-safer precedence)."""
    if dry_run_only:
        return POLICY_DRY_RUN_ONLY
    if allow_mutating:
        return POLICY_ALLOW_MUTATING
    return POLICY_READ_ONLY_ONLY


def _bound_output(text: Optional[str], max_chars: int = MAX_SUBPROCESS_OUTPUT_BYTES) -> str:
    if not text:
        return ""
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n...[truncated]"


def _read_bounded_stream(stream, max_bytes: int, out_box: List[bytes], truncated_box: List[bool]) -> None:
    """Drain a subprocess pipe in chunks while capping retained memory to max_bytes."""
    buf = bytearray()
    truncated = False
    try:
        while True:
            chunk = stream.read(8192)
            if not chunk:
                break
            if len(buf) < max_bytes:
                remaining = max_bytes - len(buf)
                if len(chunk) > remaining:
                    buf.extend(chunk[:remaining])
                    truncated = True
                else:
                    buf.extend(chunk)
            else:
                truncated = True
    finally:
        try:
            stream.close()
        except OSError:
            pass
    out_box.append(bytes(buf))
    truncated_box.append(truncated)


def _run_cli_subprocess(cmd: List[str], op_name: str) -> str:
    """Run a child mail2mail CLI command with a timeout and streaming bounded stdout/stderr capture."""
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out_box: List[bytes] = []
    out_trunc: List[bool] = []
    err_box: List[bytes] = []
    err_trunc: List[bool] = []
    t_out = threading.Thread(
        target=_read_bounded_stream,
        args=(proc.stdout, MAX_SUBPROCESS_OUTPUT_BYTES, out_box, out_trunc),
        daemon=True,
    )
    t_err = threading.Thread(
        target=_read_bounded_stream,
        args=(proc.stderr, MAX_SUBPROCESS_OUTPUT_BYTES, err_box, err_trunc),
        daemon=True,
    )
    t_out.start()
    t_err.start()
    try:
        proc.wait(timeout=SUBPROCESS_TIMEOUT_SEC)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.wait()
        t_out.join(timeout=5)
        t_err.join(timeout=5)
        raise RuntimeError(f"{op_name} timed out after {SUBPROCESS_TIMEOUT_SEC}s") from exc

    t_out.join(timeout=5)
    t_err.join(timeout=5)
    stdout = (out_box[0] if out_box else b"").decode("utf-8", errors="replace")
    if out_trunc and out_trunc[0]:
        stdout += "\n...[truncated]"
    stderr = (err_box[0] if err_box else b"").decode("utf-8", errors="replace")
    if err_trunc and err_trunc[0]:
        stderr += "\n...[truncated]"

    if proc.returncode == mail_audit.EXIT_PARTIAL:
        # Finished, but some messages failed or were degraded: return the output with the warning.
        return (stdout.strip() + "\n\n[partial] " + (stderr.strip() or "Some messages failed or were degraded.")).strip()
    if proc.returncode != 0:
        raise RuntimeError(f"{op_name} failed (code {proc.returncode}):\n{stderr or stdout}")
    return stdout.strip()


def get_system_info() -> Dict[str, Any]:
    """Inspect local operating environment and toolchain availability."""
    return mail_inspect.get_system_info(server_name=SERVER_NAME, version=SERVER_VERSION)


def classify_mailbox_format(path: str) -> Dict[str, Any]:
    """Classify mailbox format from file header magic bytes or directory layout."""
    return mail_inspect.classify_mailbox_format(path)


_ALLOWED_ROOTS: List[str] = []
_PROTECTED_ROOTS: List[str] = []
_FORENSIC_LOCK: bool = False


def _is_link_or_junction(path: str) -> bool:
    if os.path.islink(path):
        return True
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None and isjunction(path):
        return True
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    reparse_attr = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    if os.name == "nt" and (getattr(st, "st_file_attributes", 0) & reparse_attr) != 0:
        return True
    return False


def _reject_symlink_target(path: str, label: str = "path") -> None:
    if _is_link_or_junction(path):
        raise ValueError(f"Refusing to access symlink or junction {label}: {path}")


def _atomic_write_text_no_symlink(path: str, content: str, *, newline: str = "\n", prefix: str = ".m2m_mcp_") -> None:
    _reject_symlink_target(path, "target")
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=parent or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as f:
            f.write(content)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        _reject_symlink_target(path, "target")
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def _safe_remove_no_symlink(path: str) -> None:
    if _is_link_or_junction(path):
        raise ValueError(f"Refusing to delete symlink or junction during rollback: {path}")
    if os.path.isdir(path):
        shutil.rmtree(path)
    elif os.path.exists(path):
        os.remove(path)


def _path_is_within(child: str, root: str) -> bool:
    try:
        return os.path.commonpath([os.path.realpath(child), os.path.realpath(root)]) == os.path.realpath(root)
    except ValueError:
        return False


def _safe_cli_path(raw: str, label: str) -> str:
    """Resolve a path to an absolute normalized path so leading '-' cannot inject CLI flags."""
    if not isinstance(raw, str) or not raw.strip() or any(ord(ch) < 32 for ch in raw):
        raise ValueError(f"Invalid {label} path")
    resolved = os.path.abspath(os.path.normpath(raw))
    if resolved.startswith("-"):
        raise ValueError(f"Unsafe {label} path cannot start with '-'")
    if _ALLOWED_ROOTS and not any(_path_is_within(resolved, r) for r in _ALLOWED_ROOTS):
        raise ValueError(f"Path for {label} is outside configured --allowed-root boundaries")
    if _PROTECTED_ROOTS and any(_path_is_within(resolved, r) for r in _PROTECTED_ROOTS):
        raise ValueError(f"Path for {label} is inside a configured --protected-root boundary")
    return resolved


def _safe_cli_value(raw: Optional[str], label: str) -> Optional[str]:
    """Validate optional scalar CLI flag values against option injection and control characters."""
    if raw is None:
        return None
    val = str(raw).strip()
    if not val:
        return None
    if val.startswith("-") or any(ord(ch) < 32 for ch in val):
        raise ValueError(f"Invalid {label} value: {raw!r}")
    return val


def run_convert(
    source: str,
    destination: str,
    target_format: Optional[str] = None,
    dedup: bool = False,
    since: Optional[str] = None,
    until: Optional[str] = None,
    audit_log: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute mailbox conversion across formats."""
    norm_src = _safe_cli_path(source, "source")
    norm_dest = _safe_cli_path(destination, "destination")
    if not os.path.exists(norm_src):
        raise FileNotFoundError(f"Source path not found: {source}")

    if target_format is not None and not isinstance(target_format, str):
        raise ValueError(f"Unsupported target_format: {target_format}")
    target = target_format.lower() if target_format else None
    if not target:
        dest_lower = norm_dest.lower()
        if dest_lower.endswith(".pst"):
            target = "pst"
        elif dest_lower.endswith((".mbox", ".mbox.gz", ".mbox.bz2", ".mbox.xz")):
            target = "mbox"
        else:
            target = "eml"
    if target not in ("eml", "mbox", "pst"):
        raise ValueError(f"Unsupported target_format: {target_format}")

    if target == "pst":
        info = get_system_info()
        if not info["pst_export_supported_locally"]:
            return {
                "status": "error",
                "error_type": "PST_REQUIRES_OUTLOOK",
                "message": (
                    "PST conversion in mail2mail requires Microsoft Outlook on Windows via pywin32 COM. "
                    "On non-Windows platforms (Linux/macOS) or systems without Outlook, please export to 'eml' or 'mbox', "
                    "or use the companion pure-Rust tool 'mail2rust' (https://github.com/TitanHold/mail2rust) "
                    "which generates 64-bit Unicode MS-PST binary containers natively with zero Outlook dependency."
                ),
                "source": norm_src,
                "destination": norm_dest,
            }

    script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mail2mail.py")
    cmd = [sys.executable, script_path, target, norm_src, norm_dest]

    if dedup:
        cmd.append("--dedup")
    safe_since = _safe_cli_value(since, "since")
    if safe_since:
        cmd.extend(["--since", safe_since])
    safe_until = _safe_cli_value(until, "until")
    if safe_until:
        cmd.extend(["--until", safe_until])
    if audit_log is not None:
        if not isinstance(audit_log, str):
            raise ValueError("Invalid audit_log path")
        if audit_log.strip():
            cmd.extend(["--audit-log", _safe_cli_path(audit_log, "audit_log")])

    cli_output = _run_cli_subprocess(cmd, "Conversion")

    return {
        "status": "success",
        "source": norm_src,
        "destination": norm_dest,
        "target_format": target,
        "cli_output": cli_output,
    }


def run_audit(
    path: str,
    output_csv: Optional[str] = None,
    case_number: Optional[str] = "CASE-2026-M2M",
    examiner: Optional[str] = "Autonomous Agent",
    bates_prefix: Optional[str] = None,
) -> Dict[str, Any]:
    """Perform cryptographic forensic audit and Bates numbering."""
    norm_path = _safe_cli_path(path, "path")
    if not os.path.exists(norm_path):
        raise FileNotFoundError(f"Path does not exist: {path}")

    if output_csv is not None:
        if not isinstance(output_csv, str):
            raise ValueError("output_csv must be a string path")
        output_csv = output_csv.strip() or None
    csv_path = _safe_cli_path(output_csv, "output_csv") if output_csv else None

    total_items = 0
    failed_count = 0
    total_bytes = 0
    sha256_list: List[str] = []
    errors: List[Dict[str, Any]] = []
    current_bates = 1000

    rows = []
    for rec in mail_formats.iter_mail_records(norm_path, include_errors=True):
        folder_str = "/".join(rec.folder_parts) if rec.folder_parts else "Inbox"
        if rec.error is not None:
            failed_count += 1
            err_msg = str(rec.error)
            err_digest = hashlib.sha256(
                f"ERROR|{folder_str}|{rec.source_name}|{err_msg}".encode("utf-8", errors="replace")
            ).hexdigest()
            sha256_list.append(err_digest)
            errors.append({
                "folder": folder_str,
                "source_name": rec.source_name,
                "error": err_msg,
            })
            rows.append({
                "item_index": total_items + failed_count,
                "bates_number": "FAILED",
                "folder": mail_audit.csv_safe_cell(folder_str),
                "source_name": mail_audit.csv_safe_cell(rec.source_name),
                "size_bytes": 0,
                "sha256": err_digest,
                "status": "FAILED",
                "error": mail_audit.csv_safe_cell(err_msg),
            })
            continue

        total_items += 1
        raw = rec.raw_bytes
        size = len(raw)
        total_bytes += size
        digest = hashlib.sha256(raw).hexdigest()
        sha256_list.append(digest)

        bates_num = f"{bates_prefix}-{current_bates:07d}" if bates_prefix else "N/A"
        current_bates += 1

        rows.append({
            "item_index": total_items + failed_count,
            "bates_number": mail_audit.csv_safe_cell(bates_num),
            "folder": mail_audit.csv_safe_cell(folder_str),
            "source_name": mail_audit.csv_safe_cell(rec.source_name),
            "size_bytes": size,
            "sha256": digest,
            "status": "OK",
            "error": "",
        })

    combined_hash = hashlib.sha256("".join(sha256_list).encode("ascii")).hexdigest() if sha256_list else ""
    valid_rows = [r for r in rows if r["status"] == "OK"]
    bates_start = valid_rows[0]["bates_number"] if valid_rows and bates_prefix else "N/A"
    bates_end = valid_rows[-1]["bates_number"] if valid_rows and bates_prefix else "N/A"

    if csv_path:
        import io
        buf = io.StringIO()
        writer = csv.DictWriter(
            buf,
            fieldnames=["item_index", "bates_number", "folder", "source_name", "size_bytes", "sha256", "status", "error"],
        )
        writer.writeheader()
        writer.writerows(rows)
        _atomic_write_text_no_symlink(csv_path, buf.getvalue(), newline="", prefix=".m2m_audit_")

    return {
        "status": "partial" if failed_count > 0 else "success",
        "case_number": case_number,
        "examiner": examiner,
        "path": norm_path,
        "total_items": total_items,
        "failed_count": failed_count,
        "errors": errors,
        "total_size_bytes": total_bytes,
        "total_size_human": f"{total_bytes / (1024 * 1024):.2f} MB",
        "root_sha256": combined_hash,
        "bates_start": bates_start,
        "bates_end": bates_end,
        "output_csv": output_csv,
    }


def run_split(
    source: str,
    destination_dir: str,
    max_volume_mb: Optional[int] = 20000,
    split_by: Optional[str] = "size",
    target_format: Optional[str] = "eml",
) -> Dict[str, Any]:
    """Split oversized mailbox into volumes by size or year."""
    norm_src = _safe_cli_path(source, "source")
    norm_dest = _safe_cli_path(destination_dir, "destination_dir")
    if not os.path.exists(norm_src):
        raise FileNotFoundError(f"Source path not found: {source}")

    if target_format is not None and not isinstance(target_format, str):
        raise ValueError(f"Unsupported target_format: {target_format}")
    target = (target_format or "eml").lower()
    if target not in ("eml", "mbox", "pst"):
        raise ValueError(f"Unsupported target_format: {target_format}")
    if split_by not in (None, "size", "year"):
        raise ValueError(f"Unsupported split_by mode: {split_by}")

    if target == "pst":
        info = get_system_info()
        if not info["pst_export_supported_locally"]:
            return {
                "status": "error",
                "error_type": "PST_REQUIRES_OUTLOOK",
                "message": (
                    "PST conversion in mail2mail requires Microsoft Outlook on Windows via pywin32 COM. "
                    "On non-Windows platforms (Linux/macOS) or systems without Outlook, please export to 'eml' or 'mbox', "
                    "or use the companion pure-Rust tool 'mail2rust' (https://github.com/TitanHold/mail2rust) "
                    "which generates 64-bit Unicode MS-PST binary containers natively with zero Outlook dependency."
                ),
                "source": norm_src,
                "destination_dir": norm_dest,
            }

    os.makedirs(norm_dest, exist_ok=True)
    script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mail2mail.py")
    vol_mb = max(1, int(max_volume_mb or 20000))

    if target == "pst":
        cmd = [sys.executable, script_path, "pst", "--src", norm_src, "--out-dir", norm_dest]
        if split_by == "year":
            cmd.extend(["--split-by", "year"])
        else:
            cmd.extend(["--max-pst-size", f"{vol_mb}MB"])
    else:
        cmd = [sys.executable, script_path, target, norm_src, norm_dest]
        if split_by == "year":
            cmd.extend(["--layout", "year"])
        elif target == "mbox":
            cmd.extend(["--max-mbox-size", f"{vol_mb}MB"])
        else:
            cmd.extend(["--max-dir-size", f"{vol_mb}MB"])

    cli_output = _run_cli_subprocess(cmd, "Split")

    return {
        "status": "success",
        "source": norm_src,
        "destination_dir": norm_dest,
        "split_by": split_by,
        "target_format": target,
        "cli_output": cli_output,
    }


def run_validate(
    path: str,
    expected_format: Optional[str] = None,
    source_path: Optional[str] = None,
    strict: bool = False,
    include_deleted: bool = False,
    max_issues: int = 200,
) -> Dict[str, Any]:
    """Validate generated mailbox files against original format specifications."""
    norm_path = _safe_cli_path(path, "path")
    norm_source = (
        _safe_cli_path(source_path, "source_path")
        if isinstance(source_path, str) and source_path.strip()
        else None
    )
    if not os.path.exists(norm_path):
        raise FileNotFoundError(f"Path not found: {path}")
    if norm_source is not None and not os.path.exists(norm_source):
        raise FileNotFoundError(f"Source path not found: {source_path}")

    return mail_validate.validate_mailbox(
        path=norm_path,
        expected_format=expected_format,
        source_path=norm_source,
        strict=bool(strict),
        max_issues=max(1, int(max_issues or 200)),
        include_deleted=bool(include_deleted),
    )


def run_batch(
    manifest_path: str,
    dry_run: bool = False,
    on_error: Optional[str] = None,
    concurrency: Optional[int] = None,
    only_jobs: Optional[List[str]] = None,
    skip_jobs: Optional[List[str]] = None,
    checkpoint: Optional[str] = None,
    resume: bool = False,
    report: Optional[str] = None,
    validate_after: Optional[bool] = None,
) -> Dict[str, Any]:
    """Execute a configuration-based JSON batch manifest of queued mailbox conversions."""
    norm_manifest = _safe_cli_path(manifest_path, "manifest_path")
    norm_checkpoint = (
        _safe_cli_path(checkpoint, "checkpoint")
        if isinstance(checkpoint, str) and checkpoint.strip()
        else None
    )
    norm_report = (
        _safe_cli_path(report, "report")
        if isinstance(report, str) and report.strip()
        else None
    )
    if not os.path.isfile(norm_manifest):
        raise FileNotFoundError(f"Batch manifest not found: {manifest_path}")

    return mail_batch.run_batch(
        manifest_or_path=norm_manifest,
        dry_run=bool(dry_run),
        on_error_override=on_error,
        concurrency_override=concurrency,
        only_jobs=only_jobs,
        skip_jobs=skip_jobs,
        checkpoint_path=norm_checkpoint,
        resume=bool(resume),
        report_path=norm_report,
        validate_after_override=validate_after,
        install_signal_handlers=False,
    )


def run_export_csv(
    kind: str,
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
    status: Optional[str] = None,
    target_format: Optional[str] = None,
    include_options: bool = False,
) -> Dict[str, Any]:
    """Export a JMAP telemetry JSONL log or batch queue JSON file to spreadsheet-safe CSV."""
    norm_in = _safe_cli_path(input_path, "input_path")
    norm_out = _safe_cli_path(output_path, "output_path")
    _reject_symlink_target(norm_out, "output_path")
    if not os.path.isfile(norm_in):
        raise FileNotFoundError(f"Input file not found: {input_path}")

    norm_kind = str(kind or "").strip().lower()
    if norm_kind == "jmap_log":
        summary = mail_csv_export.export_jmap_log_to_csv(
            norm_in,
            norm_out,
            level=level,
            event_type=event_type,
            folder=folder,
            method=method,
            search=search,
            since=since,
            until=until,
            include_raw_json=bool(include_raw_json),
        )
    elif norm_kind == "batch_queue":
        summary = mail_csv_export.export_batch_queue_to_csv(
            norm_in,
            norm_out,
            status=status,
            target_format=target_format,
            include_options=bool(include_options),
        )
    else:
        raise ValueError(f"Unsupported export kind {kind!r}; expected 'jmap_log' or 'batch_queue'.")

    return {"status": "success", **summary}


def get_tools_manifest() -> List[Dict[str, Any]]:
    """Return JSON schema definitions for all exposed tools."""
    return [
        {
            "name": "mail2mail_info",
            "description": "Inspect system environment, Python version, platform, Outlook COM availability, and supported formats.",
            "annotations": {"readOnlyHint": True, "destructiveHint": False},
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "mail2mail_sniff",
            "description": "Inspect magic bytes and classify mailbox format (PST, MSG, MBOX, EML, EMLX, OLM, Maildir, Thunderbird, etc.).",
            "annotations": {"readOnlyHint": True, "destructiveHint": False},
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to mailbox file or directory"}
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
        {
            "name": "mail2mail_convert",
            "description": "Convert mailbox between formats (EML, MBOX, PST) with optional deduplication and date filtering.",
            "annotations": {"readOnlyHint": False, "destructiveHint": False},
            "inputSchema": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "Source mailbox file or directory"},
                    "destination": {"type": "string", "description": "Target destination file or directory"},
                    "target_format": {"type": "string", "enum": ["eml", "mbox", "pst"], "description": "Target format"},
                    "dedup": {"type": "boolean", "description": "Deduplicate identical messages (default: false)"},
                    "since": {"type": "string", "description": "Optional ISO/YYYY-MM-DD date filter"},
                    "until": {"type": "string", "description": "Optional ISO/YYYY-MM-DD date filter"},
                    "audit_log": {"type": "string", "description": "Optional audit log path"},
                    "dry_run": {"type": "boolean", "description": "Preview conversion plan without writing files"},
                    "confirm_destructive": {"type": "boolean", "description": "Must be true under --allow-mutating policy"},
                },
                "required": ["source", "destination"],
                "additionalProperties": False,
            },
        },
        {
            "name": "mail2mail_audit",
            "description": "Forensic audit: computes cryptographic SHA-256 item hashes, Bates numbering, and CSV manifest.",
            "annotations": {"readOnlyHint": True, "destructiveHint": False},
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Mailbox file or directory to audit"},
                    "output_csv": {"type": "string", "description": "Optional CSV manifest export path (requires --allow-mutating + confirm_destructive=true)"},
                    "case_number": {"type": "string", "description": "Case reference (default: CASE-2026-M2M)"},
                    "examiner": {"type": "string", "description": "Examiner name or agent handle"},
                    "bates_prefix": {"type": "string", "description": "Bates stamp prefix"},
                    "dry_run": {"type": "boolean", "description": "Preview audit CSV export without writing files"},
                    "confirm_destructive": {"type": "boolean", "description": "Must be true when output_csv is set under --allow-mutating"},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
        {
            "name": "mail2mail_split",
            "description": "Split large mailbox into volume chunks by size or year while preserving folder hierarchies.",
            "annotations": {"readOnlyHint": False, "destructiveHint": False},
            "inputSchema": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "Source mailbox file or folder"},
                    "destination_dir": {"type": "string", "description": "Directory where split archives are created"},
                    "max_volume_mb": {"type": "integer", "minimum": 1, "description": "Maximum size per volume in MB"},
                    "split_by": {"type": "string", "enum": ["size", "year"], "description": "Split mode"},
                    "target_format": {"type": "string", "enum": ["eml", "mbox", "pst"], "description": "Target format"},
                    "dry_run": {"type": "boolean", "description": "Preview split plan without writing files"},
                    "confirm_destructive": {"type": "boolean", "description": "Must be true under --allow-mutating policy"},
                },
                "required": ["source", "destination_dir"],
                "additionalProperties": False,
            },
        },
        {
            "name": "mail2mail_validate",
            "description": "Validate generated mailbox files against original format specifications (RFC 4155 MBOX, RFC 5322/MIME EML, MS-PST, MS-CFB/OXMSG, OLM, Maildir, EMLX, JMAP, MMDF, Babyl, MH) and optionally reconcile against the original source mailbox.",
            "annotations": {"readOnlyHint": True, "destructiveHint": False},
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Path to generated mailbox file or directory to validate",
                    },
                    "expected_format": {
                        "type": "string",
                        "enum": [
                            "mbox",
                            "eml",
                            "eml_tree",
                            "pst",
                            "msg",
                            "olm",
                            "maildir",
                            "emlx",
                            "jmap",
                            "mmdf",
                            "babyl",
                            "mh",
                            "zip",
                            "tar",
                        ],
                        "description": "Optional expected format specification to verify against",
                    },
                    "source_path": {
                        "type": "string",
                        "description": "Optional original source mailbox path for post-conversion message count, header, and attachment reconciliation",
                    },
                    "strict": {
                        "type": "boolean",
                        "description": "Enable strict RFC/binary specification compliance checks (default: false)",
                    },
                    "include_deleted": {
                        "type": "boolean",
                        "description": "Include deleted/expunged messages during source reconciliation (default: false)",
                    },
                    "max_issues": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Maximum number of individual issues to include in the report (default: 200)",
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
        {
            "name": "mail2mail_batch",
            "description": "Execute a JSON batch manifest containing multiple queued mailbox conversion jobs with dependency ordering, concurrency, checkpointing, and optional post-conversion validation.",
            "annotations": {"readOnlyHint": False, "destructiveHint": False},
            "inputSchema": {
                "type": "object",
                "properties": {
                    "manifest_path": {
                        "type": "string",
                        "description": "Path to JSON batch manifest file containing queued conversion jobs",
                    },
                    "on_error": {
                        "type": "string",
                        "enum": ["continue", "stop"],
                        "description": "Error handling policy override: 'continue' (default) or 'stop' (fail-fast)",
                    },
                    "concurrency": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 64,
                        "description": "Optional worker concurrency override for independent jobs (1..64)",
                    },
                    "only_jobs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of job IDs to execute",
                    },
                    "skip_jobs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of job IDs to skip",
                    },
                    "checkpoint": {
                        "type": "string",
                        "description": "Optional JSON checkpoint file path for saving/resuming batch progress",
                    },
                    "resume": {
                        "type": "boolean",
                        "description": "Skip jobs previously marked succeeded in checkpoint (default: false)",
                    },
                    "report": {
                        "type": "string",
                        "description": "Optional path to write full JSON batch execution report",
                    },
                    "validate_after": {
                        "type": "boolean",
                        "description": "Run mail2mail_validate with source reconciliation after each job",
                    },
                    "dry_run": {
                        "type": "boolean",
                        "description": "Preview queued batch execution plan without writing files",
                    },
                    "confirm_destructive": {
                        "type": "boolean",
                        "description": "Must be true under --allow-mutating policy",
                    },
                },
                "required": ["manifest_path"],
                "additionalProperties": False,
            },
        },
        {
            "name": "mail2mail_export_csv",
            "description": "Export structured JMAP telemetry JSONL logs or batch conversion queue JSON reports directly to formatted, spreadsheet-safe CSV files.",
            "annotations": {"readOnlyHint": False, "destructiveHint": False},
            "inputSchema": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": ["jmap_log", "batch_queue"],
                        "description": "Dataset kind to export: 'jmap_log' (.jsonl telemetry) or 'batch_queue' (.json manifest/report)",
                    },
                    "input_path": {
                        "type": "string",
                        "description": "Path to source .jsonl JMAP telemetry log or .json batch queue file",
                    },
                    "output_path": {
                        "type": "string",
                        "description": "Destination .csv file path to write atomically",
                    },
                    "level": {
                        "type": "string",
                        "enum": ["DEBUG", "INFO", "WARN", "ERROR"],
                        "description": "Optional log level filter (jmap_log only)",
                    },
                    "event_type": {
                        "type": "string",
                        "description": "Optional comma-separated event type filter (jmap_log only)",
                    },
                    "folder": {
                        "type": "string",
                        "description": "Optional mailbox name or ID substring filter (jmap_log only)",
                    },
                    "method": {
                        "type": "string",
                        "description": "Optional JMAP/HTTP method substring filter (jmap_log only)",
                    },
                    "search": {
                        "type": "string",
                        "description": "Optional free-text search query (jmap_log only)",
                    },
                    "since": {
                        "type": "string",
                        "description": "Optional ISO-8601 UTC start timestamp filter (jmap_log only)",
                    },
                    "until": {
                        "type": "string",
                        "description": "Optional ISO-8601 UTC end timestamp filter (jmap_log only)",
                    },
                    "include_raw_json": {
                        "type": "boolean",
                        "description": "Include raw JSON record column (jmap_log only)",
                    },
                    "status": {
                        "type": "string",
                        "enum": ["all", "running", "completed", "partial", "failed"],
                        "description": "Optional task status filter (batch_queue only)",
                    },
                    "target_format": {
                        "type": "string",
                        "enum": ["all", "eml", "mbox", "pst"],
                        "description": "Optional target format filter (batch_queue only)",
                    },
                    "include_options": {
                        "type": "boolean",
                        "description": "Include serialized extra job options column (batch_queue only)",
                    },
                    "dry_run": {
                        "type": "boolean",
                        "description": "Preview CSV export plan without writing files",
                    },
                    "confirm_destructive": {
                        "type": "boolean",
                        "description": "Must be true under --allow-mutating policy",
                    },
                },
                "required": ["kind", "input_path", "output_path"],
                "additionalProperties": False,
            },
        },
    ]


_SNAPSHOT_SEQ = itertools.count(1)
_SNAPSHOT_LOCK = threading.Lock()
_MAX_ISSUED_SNAPSHOTS = 1024
_ISSUED_SNAPSHOTS: OrderedDict[str, Tuple[Dict[str, Any], bool]] = OrderedDict()
_MAX_INLINE_BACKUP_BYTES = 4 * 1024 * 1024
_MAX_ROLLBACK_RECEIPT_BYTES = 10 * 1024 * 1024
_SNAPSHOT_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_ROLLBACK_ACTIONS = (
    "mail2mail_convert",
    "mail2mail_audit",
    "mail2mail_split",
    "mail2mail_batch",
    "mail2mail_export_csv",
)


def _is_valid_snapshot_id(snapshot_id: Any) -> bool:
    if not isinstance(snapshot_id, str) or not snapshot_id:
        return False
    if snapshot_id in (".", "..") or ".." in snapshot_id or "/" in snapshot_id or "\\" in snapshot_id:
        return False
    return _SNAPSHOT_ID_RE.fullmatch(snapshot_id) is not None


def _validate_rollback_dir(rollback_dir: str, *, create: bool) -> str:
    """Validate rollback persistence directory and reject symlinks or non-directories."""
    if not isinstance(rollback_dir, str) or not rollback_dir.strip() or any(ord(ch) < 32 for ch in rollback_dir):
        raise ValueError("Invalid rollback_dir path")
    norm = os.path.normpath(os.path.abspath(rollback_dir))
    if os.path.islink(norm):
        raise ValueError(f"rollback_dir cannot be a symlink: {rollback_dir}")
    if os.path.exists(norm):
        st = os.lstat(norm)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"rollback_dir must be a regular directory: {rollback_dir}")
        if os.name == "posix":
            try:
                os.chmod(norm, 0o700)
            except OSError:
                pass
    elif create:
        os.makedirs(norm, mode=0o700, exist_ok=True)
        st = os.lstat(norm)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"rollback_dir must be a regular directory: {rollback_dir}")
        if os.name == "posix":
            try:
                os.chmod(norm, 0o700)
            except OSError:
                pass
    return norm


def _canonical_snapshot_json(snapshot: Dict[str, Any]) -> Optional[str]:
    try:
        return json.dumps(snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        return None


def _persist_rollback_snapshot(rollback_dir: str, snapshot: Dict[str, Any]) -> str:
    """Atomically persist a live restorable rollback snapshot with owner-only permissions."""
    snapshot_id = snapshot.get("snapshot_id")
    if not _is_valid_snapshot_id(snapshot_id):
        raise ValueError(f"Invalid rollback snapshot_id: {snapshot_id!r}")
    norm_dir = _validate_rollback_dir(rollback_dir, create=True)
    snap_path = os.path.join(norm_dir, f"{snapshot_id}.rollback.json")
    if os.path.islink(snap_path):
        raise ValueError(f"Refusing to overwrite symlinked rollback snapshot: {snapshot_id}")
    canon = _canonical_snapshot_json(snapshot)
    if canon is None:
        raise ValueError("Rollback snapshot is not valid canonical JSON")
    payload = (canon + "\n").encode("utf-8")
    fd, tmp_path = tempfile.mkstemp(prefix=".rb_", suffix=".tmp", dir=norm_dir)
    try:
        with os.fdopen(fd, "wb") as fh:
            if os.name == "posix":
                try:
                    os.fchmod(fh.fileno(), 0o600)
                except OSError:
                    pass
            fh.write(payload)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, snap_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise
    return snap_path


def _read_and_verify_persisted_snapshot(
    rollback_dir: str,
    snapshot_id: Any,
    submitted_canon: Optional[str],
    *,
    consume: bool,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Verify a persisted rollback snapshot file and optionally unlink it atomically."""
    if not _is_valid_snapshot_id(snapshot_id):
        return None, "SAFETY REFUSAL: invalid rollback snapshot_id"
    try:
        norm_dir = _validate_rollback_dir(rollback_dir, create=False)
    except (ValueError, OSError) as exc:
        return None, f"SAFETY REFUSAL: invalid rollback_dir: {exc}"

    snap_path = os.path.join(norm_dir, f"{snapshot_id}.rollback.json")
    try:
        st = os.lstat(snap_path)
    except FileNotFoundError:
        return None, "SAFETY REFUSAL: unknown, forged, or already consumed rollback snapshot"
    except OSError:
        return None, "SAFETY REFUSAL: unable to inspect persisted rollback snapshot"

    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None, "SAFETY REFUSAL: persisted rollback snapshot must be a regular non-symlink file"
    if st.st_size > _MAX_ROLLBACK_RECEIPT_BYTES:
        return None, "SAFETY REFUSAL: persisted rollback snapshot exceeds size limit"

    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(snap_path, open_flags)
    except FileNotFoundError:
        return None, "SAFETY REFUSAL: unknown, forged, or already consumed rollback snapshot"
    except OSError:
        return None, "SAFETY REFUSAL: unable to open persisted rollback snapshot safely"

    try:
        with os.fdopen(fd, "rb") as fh:
            fst = os.fstat(fh.fileno())
            if not stat.S_ISREG(fst.st_mode):
                return None, "SAFETY REFUSAL: persisted rollback snapshot must be a regular non-symlink file"
            if fst.st_size > _MAX_ROLLBACK_RECEIPT_BYTES:
                return None, "SAFETY REFUSAL: persisted rollback snapshot exceeds size limit"
            raw = fh.read(_MAX_ROLLBACK_RECEIPT_BYTES + 1)
    except OSError:
        return None, "SAFETY REFUSAL: unable to read persisted rollback snapshot"

    if len(raw) > _MAX_ROLLBACK_RECEIPT_BYTES:
        return None, "SAFETY REFUSAL: persisted rollback snapshot exceeds size limit"

    try:
        loaded = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        return None, "SAFETY REFUSAL: persisted rollback snapshot is corrupt"

    if (
        not isinstance(loaded, dict)
        or loaded.get("snapshot_id") != snapshot_id
        or loaded.get("restorable") is not True
    ):
        return None, "SAFETY REFUSAL: rollback snapshot does not match server-issued state"

    stored_canon = _canonical_snapshot_json(loaded)
    if submitted_canon is None or stored_canon is None or submitted_canon != stored_canon:
        return None, "SAFETY REFUSAL: rollback snapshot does not match server-issued state"

    if consume:
        try:
            os.unlink(snap_path)
        except FileNotFoundError:
            return None, "SAFETY REFUSAL: unknown, forged, or already consumed rollback snapshot"
        except OSError:
            return None, "SAFETY REFUSAL: unable to consume persisted rollback snapshot"

    return copy.deepcopy(loaded), None


def _build_rollback_snapshot(
    action: str,
    target: str,
    before_state: Dict[str, Any],
    restore_hint: str,
    restorable: bool = True,
    is_live_issued: bool = False,
    rollback_dir: Optional[str] = None,
) -> Dict[str, Any]:
    unix_ms = int(time.time() * 1000)
    captured_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with _SNAPSHOT_LOCK:
        seq = next(_SNAPSHOT_SEQ)
        snapshot_id = f"rb-{unix_ms}-{os.getpid()}-{seq:04d}"
        snapshot = {
            "snapshot_id": snapshot_id,
            "action": action,
            "target": target,
            "captured_at_utc": captured_at,
            "before_state": copy.deepcopy(before_state),
            "restore_hint": restore_hint,
            "restorable": bool(restorable),
        }
        if is_live_issued and restorable and rollback_dir is not None:
            _persist_rollback_snapshot(rollback_dir, snapshot)
        _ISSUED_SNAPSHOTS[snapshot_id] = (copy.deepcopy(snapshot), bool(is_live_issued))
        while len(_ISSUED_SNAPSHOTS) > _MAX_ISSUED_SNAPSHOTS:
            _ISSUED_SNAPSHOTS.popitem(last=False)
    return snapshot


def _json_type_name(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "boolean"
    if isinstance(val, int):
        return "integer"
    if isinstance(val, float):
        return "number"
    if isinstance(val, str):
        return "string"
    if isinstance(val, list):
        return "array"
    if isinstance(val, dict):
        return "object"
    return type(val).__name__


def _matches_json_type(expected: str, val: Any) -> bool:
    if expected == "string":
        return isinstance(val, str)
    if expected == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    if expected == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool) and (
            isinstance(val, int) or math.isfinite(val)
        )
    if expected == "boolean":
        return isinstance(val, bool)
    if expected == "array":
        return isinstance(val, list)
    if expected == "object":
        return isinstance(val, dict)
    if expected == "null":
        return val is None
    return False


def _json_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a is b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    return a == b


def _child_path(parent: str, key: str) -> str:
    return f"$.{key}" if parent == "$" else f"{parent}.{key}"


def _validate_against_schema(schema: Any, instance: Any, path: str = "$") -> Optional[str]:
    if schema is True:
        return None
    if schema is False:
        return f"value at '{path}' is disallowed by schema"
    if not isinstance(schema, dict):
        return None

    if "type" in schema:
        t = schema["type"]
        if isinstance(t, str):
            if not _matches_json_type(t, instance):
                return f"expected type '{t}' at '{path}', got {_json_type_name(instance)}"
        elif isinstance(t, list):
            for entry in t:
                if not isinstance(entry, str):
                    return f"invalid schema 'type' array entry at '{path}'"
            if not any(_matches_json_type(entry, instance) for entry in t):
                return f"expected one of [{', '.join(t)}] at '{path}', got {_json_type_name(instance)}"
        else:
            return f"invalid schema 'type' constraint at '{path}'"

    if "enum" in schema and isinstance(schema["enum"], list):
        if not any(_json_equal(instance, allowed) for allowed in schema["enum"]):
            return f"value at '{path}' must be one of the allowed enum values"

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and isinstance(schema["minimum"], (int, float)) and not isinstance(schema["minimum"], bool):
            if instance < schema["minimum"]:
                return f"value {instance} at '{path}' is less than minimum {schema['minimum']}"
        if "maximum" in schema and isinstance(schema["maximum"], (int, float)) and not isinstance(schema["maximum"], bool):
            if instance > schema["maximum"]:
                return f"value {instance} at '{path}' exceeds maximum {schema['maximum']}"
    elif isinstance(instance, str):
        if "minLength" in schema and isinstance(schema["minLength"], int) and not isinstance(schema["minLength"], bool):
            if len(instance) < schema["minLength"]:
                return f"string at '{path}' length {len(instance)} is less than minLength {schema['minLength']}"
        if "maxLength" in schema and isinstance(schema["maxLength"], int) and not isinstance(schema["maxLength"], bool):
            if len(instance) > schema["maxLength"]:
                return f"string at '{path}' length {len(instance)} exceeds maxLength {schema['maxLength']}"
    elif isinstance(instance, list):
        if "minItems" in schema and isinstance(schema["minItems"], int) and not isinstance(schema["minItems"], bool):
            if len(instance) < schema["minItems"]:
                return f"array at '{path}' has {len(instance)} items, fewer than minItems {schema['minItems']}"
        if "maxItems" in schema and isinstance(schema["maxItems"], int) and not isinstance(schema["maxItems"], bool):
            if len(instance) > schema["maxItems"]:
                return f"array at '{path}' has {len(instance)} items, exceeding maxItems {schema['maxItems']}"
        if "items" in schema and (isinstance(schema["items"], dict) or isinstance(schema["items"], bool)):
            for idx, item in enumerate(instance):
                err = _validate_against_schema(schema["items"], item, f"{path}[{idx}]")
                if err is not None:
                    return err
    elif isinstance(instance, dict):
        required_keys = set()
        req_list = schema.get("required")
        if isinstance(req_list, list):
            for req in req_list:
                if isinstance(req, str):
                    required_keys.add(req)
                    if req not in instance or instance[req] is None:
                        return f"missing or null required property '{_child_path(path, req)}'"
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        addl = schema.get("additionalProperties")
        for key, val in instance.items():
            cpath = _child_path(path, key)
            if key in props:
                if val is None and key not in required_keys:
                    continue
                err = _validate_against_schema(props[key], val, cpath)
                if err is not None:
                    return err
            else:
                if addl is False:
                    return f"unexpected additional property '{cpath}'"
                if isinstance(addl, dict):
                    err = _validate_against_schema(addl, val, cpath)
                    if err is not None:
                        return err

    return None


def _capture_convert_prestate(args: Dict[str, Any], include_file_contents: bool = True) -> Dict[str, Any]:
    norm_dest = _safe_cli_path(args["destination"], "destination")
    dest_existed = os.path.exists(norm_dest)
    parent_dir = os.path.dirname(norm_dest)
    parent_existed = os.path.exists(parent_dir) if parent_dir else True
    audit_log_raw = args.get("audit_log")
    norm_audit: Optional[str] = None
    audit_existed = False
    previous_audit_text: Optional[str] = None
    if isinstance(audit_log_raw, str) and audit_log_raw.strip():
        norm_audit = _safe_cli_path(audit_log_raw, "audit_log")
        audit_existed = os.path.exists(norm_audit)
        if (
            include_file_contents
            and audit_existed
            and not _is_link_or_junction(norm_audit)
            and os.path.isfile(norm_audit)
            and os.path.getsize(norm_audit) <= _MAX_INLINE_BACKUP_BYTES
        ):
            try:
                with open(norm_audit, "r", encoding="utf-8") as f:
                    previous_audit_text = f.read()
            except OSError:
                previous_audit_text = None
    return {
        "destination": norm_dest,
        "dest_existed": dest_existed,
        "parent_existed": parent_existed,
        "target_format": args.get("target_format"),
        "audit_log": norm_audit,
        "audit_existed": audit_existed,
        "previous_audit_text": previous_audit_text,
    }


def _capture_audit_prestate(args: Dict[str, Any], include_file_contents: bool = True) -> Dict[str, Any]:
    csv_path = _safe_cli_path(args["output_csv"].strip(), "output_csv")
    csv_existed = os.path.exists(csv_path)
    parent_dir = os.path.dirname(csv_path)
    parent_existed = os.path.exists(parent_dir) if parent_dir else True
    previous_csv_text: Optional[str] = None
    if (
        include_file_contents
        and csv_existed
        and not _is_link_or_junction(csv_path)
        and os.path.isfile(csv_path)
        and os.path.getsize(csv_path) <= _MAX_INLINE_BACKUP_BYTES
    ):
        try:
            with open(csv_path, "r", encoding="utf-8") as f:
                previous_csv_text = f.read()
        except OSError:
            previous_csv_text = None
    return {
        "output_csv": csv_path,
        "csv_existed": csv_existed,
        "parent_existed": parent_existed,
        "previous_csv_text": previous_csv_text,
    }


def _capture_split_prestate(args: Dict[str, Any]) -> Dict[str, Any]:
    norm_dest = _safe_cli_path(args["destination_dir"], "destination_dir")
    dir_existed = os.path.exists(norm_dest)
    preexisting_entries = sorted(os.listdir(norm_dest)) if os.path.isdir(norm_dest) else []
    return {
        "destination_dir": norm_dest,
        "dir_existed": dir_existed,
        "preexisting_entries": preexisting_entries,
        "created_entries": [],
    }


def _capture_batch_prestate(args: Dict[str, Any]) -> Dict[str, Any]:
    norm_manifest = _safe_cli_path(args["manifest_path"], "manifest_path")
    target_states: List[Dict[str, Any]] = []
    if os.path.isfile(norm_manifest):
        try:
            raw_data, resolved_dir = mail_batch.load_manifest_data(norm_manifest)
            plan = mail_batch.normalize_and_validate_manifest(raw_data, manifest_dir=resolved_dir)
            for j in plan["jobs"]:
                if j["enabled"]:
                    target_states.append(
                        {
                            "id": j["id"],
                            "target": j["target"],
                            "existed": os.path.exists(j["target"]),
                        }
                    )
        except Exception:
            pass
    return {
        "manifest_path": norm_manifest,
        "targets": target_states,
        "created_targets": [],
    }


def _capture_export_csv_prestate(args: Dict[str, Any], include_file_contents: bool = True) -> Dict[str, Any]:
    csv_path = _safe_cli_path(args["output_path"], "output_path")
    csv_existed = os.path.exists(csv_path)
    parent_dir = os.path.dirname(csv_path)
    parent_existed = os.path.exists(parent_dir) if parent_dir else True
    previous_csv_text: Optional[str] = None
    if (
        include_file_contents
        and csv_existed
        and not _is_link_or_junction(csv_path)
        and os.path.isfile(csv_path)
        and os.path.getsize(csv_path) <= _MAX_INLINE_BACKUP_BYTES
    ):
        try:
            with open(csv_path, "r", encoding="utf-8") as f:
                previous_csv_text = f.read()
        except OSError:
            previous_csv_text = None
    return {
        "output_path": csv_path,
        "csv_existed": csv_existed,
        "parent_existed": parent_existed,
        "previous_csv_text": previous_csv_text,
    }


def _execute_rollback(snapshot: Dict[str, Any], dry_run: bool) -> Dict[str, Any]:
    action = snapshot["action"]
    before_state = snapshot.get("before_state")
    if not isinstance(before_state, dict):
        raise ValueError("rollback snapshot 'before_state' must be an object")

    if action == "mail2mail_convert":
        raw_dest = before_state.get("destination") or snapshot.get("target")
        norm_dest = _safe_cli_path(raw_dest, "destination")
        dest_existed = bool(before_state.get("dest_existed", False))
        parent_existed = bool(before_state.get("parent_existed", True))
        audit_log = before_state.get("audit_log")
        norm_audit = _safe_cli_path(audit_log, "audit_log") if isinstance(audit_log, str) and audit_log.strip() else None
        audit_existed = bool(before_state.get("audit_existed", False))
        previous_audit_text = before_state.get("previous_audit_text")
        if dest_existed:
            raise ValueError("cannot auto-rollback conversion over pre-existing destination")
        if audit_existed and previous_audit_text is None:
            raise ValueError("missing 'previous_audit_text' for pre-existing audit_log")

        if not dry_run:
            if os.path.exists(norm_dest) or _is_link_or_junction(norm_dest):
                _safe_remove_no_symlink(norm_dest)
            parent_dir = os.path.dirname(norm_dest)
            if (
                not parent_existed
                and parent_dir
                and not _is_link_or_junction(parent_dir)
                and os.path.isdir(parent_dir)
                and not os.listdir(parent_dir)
            ):
                os.rmdir(parent_dir)
            if norm_audit:
                if audit_existed:
                    _atomic_write_text_no_symlink(norm_audit, previous_audit_text, prefix=".m2m_rb_audit_")
                elif os.path.exists(norm_audit) or _is_link_or_junction(norm_audit):
                    _safe_remove_no_symlink(norm_audit)

        return {
            "status": "dry_run" if dry_run else "rolled_back",
            "action": action,
            "snapshot_id": snapshot.get("snapshot_id"),
            "destination": norm_dest,
            "dry_run": dry_run,
        }

    if action == "mail2mail_audit":
        raw_csv = before_state.get("output_csv") or snapshot.get("target")
        norm_csv = _safe_cli_path(raw_csv, "output_csv")
        csv_existed = bool(before_state.get("csv_existed", False))
        parent_existed = bool(before_state.get("parent_existed", True))
        previous_csv_text = before_state.get("previous_csv_text")
        if csv_existed and not isinstance(previous_csv_text, str):
            raise ValueError("missing 'previous_csv_text' for pre-existing output_csv")

        if not dry_run:
            if csv_existed:
                _atomic_write_text_no_symlink(norm_csv, previous_csv_text, prefix=".m2m_rb_csv_")
            else:
                if os.path.exists(norm_csv) or _is_link_or_junction(norm_csv):
                    _safe_remove_no_symlink(norm_csv)
                parent_dir = os.path.dirname(norm_csv)
                if (
                    not parent_existed
                    and parent_dir
                    and not _is_link_or_junction(parent_dir)
                    and os.path.isdir(parent_dir)
                    and not os.listdir(parent_dir)
                ):
                    os.rmdir(parent_dir)

        return {
            "status": "dry_run" if dry_run else "rolled_back",
            "action": action,
            "snapshot_id": snapshot.get("snapshot_id"),
            "output_csv": norm_csv,
            "dry_run": dry_run,
        }

    if action == "mail2mail_split":
        raw_dir = before_state.get("destination_dir") or snapshot.get("target")
        norm_dir = _safe_cli_path(raw_dir, "destination_dir")
        dir_existed = bool(before_state.get("dir_existed", True))
        created_entries = before_state.get("created_entries") or []
        if not isinstance(created_entries, list):
            raise ValueError("'created_entries' must be a list")
        safe_entries: List[str] = []
        for entry in created_entries:
            if not isinstance(entry, str) or not entry or entry in (".", "..") or os.path.basename(entry) != entry:
                raise ValueError(f"unsafe created_entries item: {entry!r}")
            safe_entries.append(entry)

        if not dry_run:
            for entry in safe_entries:
                target_entry = os.path.join(norm_dir, entry)
                _safe_remove_no_symlink(target_entry)
            if not dir_existed and not _is_link_or_junction(norm_dir) and os.path.isdir(norm_dir) and not os.listdir(norm_dir):
                os.rmdir(norm_dir)

        return {
            "status": "dry_run" if dry_run else "rolled_back",
            "action": action,
            "snapshot_id": snapshot.get("snapshot_id"),
            "destination_dir": norm_dir,
            "removed_entries": len(safe_entries),
            "dry_run": dry_run,
        }

    if action == "mail2mail_batch":
        created_targets = before_state.get("created_targets") or []
        if not isinstance(created_targets, list):
            raise ValueError("'created_targets' must be a list")
        safe_targets = [_safe_cli_path(t, "created_targets[]") for t in created_targets]
        if not dry_run:
            for target_path in safe_targets:
                _safe_remove_no_symlink(target_path)
        return {
            "status": "dry_run" if dry_run else "rolled_back",
            "action": action,
            "snapshot_id": snapshot.get("snapshot_id"),
            "manifest_path": before_state.get("manifest_path") or snapshot.get("target"),
            "removed_targets": len(safe_targets),
            "dry_run": dry_run,
        }

    if action == "mail2mail_export_csv":
        raw_csv = before_state.get("output_path") or snapshot.get("target")
        norm_csv = _safe_cli_path(raw_csv, "output_path")
        csv_existed = bool(before_state.get("csv_existed", False))
        parent_existed = bool(before_state.get("parent_existed", True))
        previous_csv_text = before_state.get("previous_csv_text")
        if csv_existed and not isinstance(previous_csv_text, str):
            raise ValueError("missing 'previous_csv_text' for pre-existing output_path")

        if not dry_run:
            if csv_existed:
                _atomic_write_text_no_symlink(norm_csv, previous_csv_text, prefix=".m2m_rb_csv_")
            else:
                if os.path.exists(norm_csv) or _is_link_or_junction(norm_csv):
                    _safe_remove_no_symlink(norm_csv)
                parent_dir = os.path.dirname(norm_csv)
                if (
                    not parent_existed
                    and parent_dir
                    and not _is_link_or_junction(parent_dir)
                    and os.path.isdir(parent_dir)
                    and not os.listdir(parent_dir)
                ):
                    os.rmdir(parent_dir)

        return {
            "status": "dry_run" if dry_run else "rolled_back",
            "action": action,
            "snapshot_id": snapshot.get("snapshot_id"),
            "output_path": norm_csv,
            "dry_run": dry_run,
        }

    raise ValueError(f"unsupported rollback action: {action}")


def _is_mutating_call(name: str, args: Dict[str, Any]) -> bool:
    if name in ("mail2mail_convert", "mail2mail_split", "mail2mail_batch", "mail2mail_export_csv"):
        return True
    if name == "mail2mail_audit":
        out_csv = args.get("output_csv")
        return isinstance(out_csv, str) and bool(out_csv.strip())
    return False


def _enforce_policy(
    name: str,
    args: Dict[str, Any],
    allow_mutating: bool = False,
    dry_run_only: bool = False,
) -> Optional[Dict[str, Any]]:
    if not _is_mutating_call(name, args):
        return None
    mode = resolve_policy_mode(allow_mutating=allow_mutating, dry_run_only=dry_run_only)
    if mode == POLICY_READ_ONLY_ONLY:
        return {
            "code": -32003,
            "message": f"SAFETY REFUSAL: tool '{name}' writes files to disk and is blocked under ReadOnlyOnly policy (start with --allow-mutating or --dry-run-only)",
        }
    if mode == POLICY_DRY_RUN_ONLY:
        if args.get("dry_run") is True:
            return None
        return {
            "code": -32003,
            "message": f"SAFETY REFUSAL: tool '{name}' requires dry_run=true under DryRunOnly policy",
        }
    if args.get("dry_run") is True:
        return None
    if args.get("confirm_destructive") is not True:
        return {
            "code": -32003,
            "message": f"SAFETY REFUSAL: tool '{name}' requires confirm_destructive=true under AllowMutating policy",
        }
    return None


def _enforce_rollback_policy(
    params: Dict[str, Any],
    allow_mutating: bool = False,
    dry_run_only: bool = False,
) -> Optional[Dict[str, Any]]:
    mode = resolve_policy_mode(allow_mutating=allow_mutating, dry_run_only=dry_run_only)
    if mode == POLICY_READ_ONLY_ONLY:
        return {
            "code": -32003,
            "message": "SAFETY REFUSAL: guap/rollback is blocked under ReadOnlyOnly policy",
        }
    snapshot = params.get("snapshot")
    action = snapshot.get("action") if isinstance(snapshot, dict) else None
    action_label = f" for '{action.strip()}'" if isinstance(action, str) and action.strip() else ""
    if mode == POLICY_DRY_RUN_ONLY:
        if params.get("dry_run") is True:
            return None
        return {
            "code": -32003,
            "message": f"SAFETY REFUSAL: guap/rollback{action_label} requires dry_run=true under DryRunOnly policy",
        }
    if params.get("dry_run") is True or params.get("confirm_destructive") is True:
        return None
    return {
        "code": -32003,
        "message": f"SAFETY REFUSAL: guap/rollback{action_label} requires confirm_destructive=true under AllowMutating policy",
    }


def handle_jsonrpc(
    req: Any,
    allow_mutating: bool = False,
    dry_run_only: bool = False,
    rollback_dir: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Process a single JSON-RPC 2.0 request."""
    if not isinstance(req, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request: expected JSON object"},
        }

    req_id = req.get("id")
    method = req.get("method")
    if not isinstance(method, str) or not method:
        return {
            "jsonrpc": "2.0",
            "id": req_id if isinstance(req_id, (str, int)) else None,
            "error": {"code": -32600, "message": "Invalid Request: missing or non-string method"},
        }

    raw_params = req.get("params")
    if raw_params is not None and not isinstance(raw_params, dict):
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32602, "message": "Invalid params: params must be a JSON object"},
        }

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}, "experimental": {"guapRollback": True}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }

    if method.startswith("notifications/"):
        return None

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": get_tools_manifest()}}

    if method == "tools/call":
        params = raw_params or {}
        name = params.get("name")
        if not isinstance(name, str) or not name.strip():
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: missing tool 'name'"},
            }
        raw_args = params.get("arguments")
        if raw_args is not None and not isinstance(raw_args, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: arguments must be a JSON object"},
            }
        args = raw_args or {}

        policy_err = _enforce_policy(
            name,
            args,
            allow_mutating=allow_mutating,
            dry_run_only=dry_run_only,
        )
        if policy_err is not None:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": policy_err,
            }

        tool_def = next((t for t in get_tools_manifest() if t.get("name") == name), None)
        if tool_def is not None:
            try:
                schema_err = _validate_against_schema(tool_def["inputSchema"], args)
            except RecursionError:
                schema_err = "arguments exceed maximum JSON nesting depth"
            if schema_err is not None:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Invalid params: {schema_err}"},
                }

        if rollback_dir is not None and _is_mutating_call(name, args) and args.get("dry_run") is not True:
            try:
                _validate_rollback_dir(rollback_dir, create=True)
            except (ValueError, OSError) as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32003,
                        "message": f"SAFETY REFUSAL: invalid rollback_dir: {exc}",
                    },
                }

        try:
            if _is_mutating_call(name, args) and args.get("dry_run") is True:
                res: Dict[str, Any] = {
                    "dry_run": True,
                    "tool": name,
                    "applied": False,
                    "arguments": {k: v for k, v in args.items() if k != "confirm_destructive"},
                }
                if name == "mail2mail_convert":
                    # Never read arbitrary pre-existing file contents into a dry-run preview snapshot.
                    pre = _capture_convert_prestate(args, include_file_contents=False)
                    restorable = not pre["dest_existed"] and (
                        not pre["audit_existed"] or pre["previous_audit_text"] is not None
                    )
                    res["rollback_snapshot"] = _build_rollback_snapshot(
                        "mail2mail_convert",
                        pre["destination"],
                        pre,
                        f"Remove converted output '{pre['destination']}'",
                        restorable=restorable,
                        is_live_issued=False,
                    )
                elif name == "mail2mail_audit":
                    pre = _capture_audit_prestate(args, include_file_contents=False)
                    restorable = not pre["csv_existed"] or pre["previous_csv_text"] is not None
                    res["rollback_snapshot"] = _build_rollback_snapshot(
                        "mail2mail_audit",
                        pre["output_csv"],
                        pre,
                        f"Restore or remove audit CSV '{pre['output_csv']}'",
                        restorable=restorable,
                        is_live_issued=False,
                    )
                elif name == "mail2mail_split":
                    pre = _capture_split_prestate(args)
                    res["rollback_snapshot"] = _build_rollback_snapshot(
                        "mail2mail_split",
                        pre["destination_dir"],
                        pre,
                        f"Remove split volumes created in '{pre['destination_dir']}'",
                        restorable=True,
                        is_live_issued=False,
                    )
                elif name == "mail2mail_batch":
                    pre = _capture_batch_prestate(args)
                    res["rollback_snapshot"] = _build_rollback_snapshot(
                        "mail2mail_batch",
                        pre["manifest_path"],
                        pre,
                        f"Remove newly created batch targets from '{pre['manifest_path']}'",
                        restorable=True,
                        is_live_issued=False,
                    )
                elif name == "mail2mail_export_csv":
                    pre = _capture_export_csv_prestate(args, include_file_contents=False)
                    restorable = not pre["csv_existed"] or pre["previous_csv_text"] is not None
                    res["rollback_snapshot"] = _build_rollback_snapshot(
                        "mail2mail_export_csv",
                        pre["output_path"],
                        pre,
                        f"Restore or remove exported CSV '{pre['output_path']}'",
                        restorable=restorable,
                        is_live_issued=False,
                    )
            elif name == "mail2mail_info":
                res = get_system_info()
            elif name == "mail2mail_sniff":
                res = classify_mailbox_format(args["path"])
            elif name == "mail2mail_convert":
                pre = _capture_convert_prestate(args)
                res = run_convert(
                    source=args["source"],
                    destination=args["destination"],
                    target_format=args.get("target_format"),
                    dedup=args.get("dedup", False),
                    since=args.get("since"),
                    until=args.get("until"),
                    audit_log=args.get("audit_log"),
                )
                succeeded = res.get("status") == "success"
                restorable = succeeded and not pre["dest_existed"] and (
                    not pre["audit_existed"] or pre["previous_audit_text"] is not None
                )
                hint = (
                    f"Remove converted output '{pre['destination']}'"
                    if restorable
                    else f"No automatic rollback available for '{pre['destination']}'"
                )
                res["rollback_snapshot"] = _build_rollback_snapshot(
                    "mail2mail_convert",
                    pre["destination"],
                    pre,
                    hint,
                    restorable=restorable,
                    is_live_issued=True,
                    rollback_dir=rollback_dir,
                )
            elif name == "mail2mail_audit":
                is_mut = _is_mutating_call(name, args)
                pre = _capture_audit_prestate(args) if is_mut else None
                res = run_audit(
                    path=args["path"],
                    output_csv=args.get("output_csv"),
                    case_number=args.get("case_number", "CASE-2026-M2M"),
                    examiner=args.get("examiner", "Autonomous Agent"),
                    bates_prefix=args.get("bates_prefix"),
                )
                if pre is not None:
                    succeeded = res.get("status") == "success"
                    restorable = succeeded and (not pre["csv_existed"] or pre["previous_csv_text"] is not None)
                    res["rollback_snapshot"] = _build_rollback_snapshot(
                        "mail2mail_audit",
                        pre["output_csv"],
                        pre,
                        f"Restore or remove audit CSV '{pre['output_csv']}'",
                        restorable=restorable,
                        is_live_issued=True,
                        rollback_dir=rollback_dir,
                    )
            elif name == "mail2mail_split":
                pre = _capture_split_prestate(args)
                res = run_split(
                    source=args["source"],
                    destination_dir=args["destination_dir"],
                    max_volume_mb=args.get("max_volume_mb", 20000),
                    split_by=args.get("split_by", "size"),
                    target_format=args.get("target_format", "eml"),
                )
                succeeded = res.get("status") == "success"
                if succeeded and os.path.isdir(pre["destination_dir"]):
                    pre_set = set(pre["preexisting_entries"])
                    pre["created_entries"] = [
                        e for e in sorted(os.listdir(pre["destination_dir"])) if e not in pre_set
                    ]
                restorable = succeeded
                hint = (
                    f"Remove {len(pre['created_entries'])} split entry/entries in '{pre['destination_dir']}'"
                    if restorable
                    else f"No automatic rollback available for '{pre['destination_dir']}'"
                )
                res["rollback_snapshot"] = _build_rollback_snapshot(
                    "mail2mail_split",
                    pre["destination_dir"],
                    pre,
                    hint,
                    restorable=restorable,
                    is_live_issued=True,
                    rollback_dir=rollback_dir,
                )
            elif name == "mail2mail_validate":
                res = run_validate(
                    path=args["path"],
                    expected_format=args.get("expected_format"),
                    source_path=args.get("source_path"),
                    strict=args.get("strict", False),
                    include_deleted=args.get("include_deleted", False),
                    max_issues=args.get("max_issues", 200),
                )
            elif name == "mail2mail_batch":
                pre = _capture_batch_prestate(args)
                res = run_batch(
                    manifest_path=args["manifest_path"],
                    dry_run=False,
                    on_error=args.get("on_error"),
                    concurrency=args.get("concurrency"),
                    only_jobs=args.get("only_jobs"),
                    skip_jobs=args.get("skip_jobs"),
                    checkpoint=args.get("checkpoint"),
                    resume=args.get("resume", False),
                    report=args.get("report"),
                    validate_after=args.get("validate_after"),
                )
                pre["created_targets"] = [
                    t["target"]
                    for t in pre["targets"]
                    if not t["existed"] and os.path.exists(t["target"])
                ]
                restorable = len(pre["created_targets"]) > 0
                res["rollback_snapshot"] = _build_rollback_snapshot(
                    "mail2mail_batch",
                    pre["manifest_path"],
                    pre,
                    f"Remove {len(pre['created_targets'])} newly created batch target(s)",
                    restorable=restorable,
                    is_live_issued=True,
                    rollback_dir=rollback_dir,
                )
            elif name == "mail2mail_export_csv":
                pre = _capture_export_csv_prestate(args)
                res = run_export_csv(
                    kind=args["kind"],
                    input_path=args["input_path"],
                    output_path=args["output_path"],
                    level=args.get("level"),
                    event_type=args.get("event_type"),
                    folder=args.get("folder"),
                    method=args.get("method"),
                    search=args.get("search"),
                    since=args.get("since"),
                    until=args.get("until"),
                    include_raw_json=args.get("include_raw_json", False),
                    status=args.get("status"),
                    target_format=args.get("target_format"),
                    include_options=args.get("include_options", False),
                )
                succeeded = res.get("status") == "success"
                restorable = succeeded and (not pre["csv_existed"] or pre["previous_csv_text"] is not None)
                res["rollback_snapshot"] = _build_rollback_snapshot(
                    "mail2mail_export_csv",
                    pre["output_path"],
                    pre,
                    f"Restore or remove exported CSV '{pre['output_path']}'",
                    restorable=restorable,
                    is_live_issued=True,
                    rollback_dir=rollback_dir,
                )
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {name}"},
                }

            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {e}"}],
                    "isError": True,
                },
            }

    if method == "guap/rollback":
        if req_id is None:
            return None
        params = raw_params or {}
        policy_err = _enforce_rollback_policy(
            params,
            allow_mutating=allow_mutating,
            dry_run_only=dry_run_only,
        )
        if policy_err is not None:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": policy_err,
            }
        if not isinstance(raw_params, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: guap/rollback requires a 'params' object"},
            }
        snapshot = raw_params.get("snapshot")
        if not isinstance(snapshot, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: guap/rollback requires 'params.snapshot' object"},
            }
        action = snapshot.get("action")
        if not isinstance(action, str) or not action.strip():
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: rollback snapshot 'action' must be a non-empty string"},
            }
        if snapshot.get("restorable") is not True:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32602,
                    "message": f"Invalid params: rollback snapshot '{snapshot.get('snapshot_id', '')}' is marked non-restorable",
                },
            }
        raw_dry_run = raw_params.get("dry_run")
        if raw_dry_run is None:
            dry_run = False
        elif isinstance(raw_dry_run, bool):
            dry_run = raw_dry_run
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: 'dry_run' must be a boolean"},
            }
        raw_confirm = raw_params.get("confirm_destructive")
        if raw_confirm is None:
            confirm_destructive = False
        elif isinstance(raw_confirm, bool):
            confirm_destructive = raw_confirm
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: 'confirm_destructive' must be a boolean"},
            }

        if action not in _ROLLBACK_ACTIONS:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: unknown rollback action '{action}'"},
            }

        snapshot_id = snapshot.get("snapshot_id")
        submitted_canon = _canonical_snapshot_json(snapshot)
        stored_snapshot: Optional[Dict[str, Any]] = None
        if rollback_dir is not None:
            with _SNAPSHOT_LOCK:
                mem_entry = (
                    _ISSUED_SNAPSHOTS.get(snapshot_id)
                    if isinstance(snapshot_id, str) and snapshot_id.strip()
                    else None
                )
                if not dry_run and mem_entry is not None and not mem_entry[1]:
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {
                            "code": -32003,
                            "message": "SAFETY REFUSAL: dry-run rollback snapshot cannot be executed as a live rollback",
                        },
                    }
                if dry_run and mem_entry is not None and not mem_entry[1]:
                    stored_canon = _canonical_snapshot_json(mem_entry[0])
                    if submitted_canon is None or stored_canon is None or submitted_canon != stored_canon:
                        return {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {
                                "code": -32003,
                                "message": "SAFETY REFUSAL: rollback snapshot does not match server-issued state",
                            },
                        }
                    stored_snapshot = copy.deepcopy(mem_entry[0])
            if stored_snapshot is None:
                stored_snapshot, err_msg = _read_and_verify_persisted_snapshot(
                    rollback_dir,
                    snapshot_id,
                    submitted_canon,
                    consume=not dry_run,
                )
                if stored_snapshot is None:
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {
                            "code": -32003,
                            "message": err_msg or "SAFETY REFUSAL: unknown, forged, or already consumed rollback snapshot",
                        },
                    }
                if not dry_run:
                    with _SNAPSHOT_LOCK:
                        _ISSUED_SNAPSHOTS.pop(snapshot_id, None)
        else:
            with _SNAPSHOT_LOCK:
                entry = (
                    _ISSUED_SNAPSHOTS.get(snapshot_id)
                    if isinstance(snapshot_id, str) and snapshot_id.strip()
                    else None
                )
                if entry is None:
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {
                            "code": -32003,
                            "message": "SAFETY REFUSAL: unknown, forged, or already consumed rollback snapshot",
                        },
                    }
                raw_stored_snapshot, is_live_issued = entry
                if not dry_run and not is_live_issued:
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {
                            "code": -32003,
                            "message": "SAFETY REFUSAL: dry-run rollback snapshot cannot be executed as a live rollback",
                        },
                    }
                stored_canon = _canonical_snapshot_json(raw_stored_snapshot)
                if submitted_canon is None or stored_canon is None or submitted_canon != stored_canon:
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {
                            "code": -32003,
                            "message": "SAFETY REFUSAL: rollback snapshot does not match server-issued state",
                        },
                    }
                stored_snapshot = copy.deepcopy(raw_stored_snapshot)
                if not dry_run:
                    _ISSUED_SNAPSHOTS.pop(snapshot_id, None)

        try:
            rb_res = _execute_rollback(stored_snapshot, dry_run=dry_run)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(rb_res, indent=2)}],
                    "structuredContent": rb_res,
                    "isError": False,
                },
            }
        except ValueError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Invalid params: {exc}"},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": f"Rollback failed: {exc}"},
            }

    if req_id is None:
        return None

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


_MAX_RPC_LINE_BYTES = 16 * 1024 * 1024


def _read_bounded_line(stream: Any, max_bytes: int = _MAX_RPC_LINE_BYTES) -> Tuple[Optional[str], bool]:
    """Read one newline-delimited JSON-RPC line bounded by UTF-8 byte length.

    Returns ``(None, False)`` on EOF, ``(line, False)`` within budget, or
    ``(None, True)`` after draining the remainder of an oversized line to ``\\n``.
    """
    chunks: List[str] = []
    byte_count = 0
    while True:
        remaining = max_bytes + 1 - byte_count
        chunk = stream.readline(min(65_536, remaining))
        if not chunk:
            if not chunks:
                return None, False
            return "".join(chunks), False
        byte_count += len(chunk.encode("utf-8"))
        if byte_count > max_bytes:
            if not chunk.endswith("\n"):
                while True:
                    discard = stream.readline(65_536)
                    if not discard or discard.endswith("\n"):
                        break
            return None, True
        chunks.append(chunk)
        if chunk.endswith("\n"):
            return "".join(chunks), False


def run_stdio_server(
    allow_mutating: bool = False,
    dry_run_only: bool = False,
    rollback_dir: Optional[str] = None,
) -> None:
    """Run standard I/O newline-delimited JSON-RPC loop."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")

    while True:
        line, oversized = _read_bounded_line(sys.stdin, _MAX_RPC_LINE_BYTES)
        if oversized:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32600,
                    "message": f"Invalid Request: line exceeds {_MAX_RPC_LINE_BYTES} byte limit",
                },
            }
            sys.stdout.write(json.dumps(err_resp) + "\n")
            sys.stdout.flush()
            continue
        if line is None:
            break
        trimmed = line.strip()
        if not trimmed:
            continue
        try:
            req = json.loads(trimmed)
        except (json.JSONDecodeError, RecursionError, ValueError) as err:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {err}"},
            }
            sys.stdout.write(json.dumps(err_resp) + "\n")
            sys.stdout.flush()
            continue

        try:
            resp = handle_jsonrpc(
                req,
                allow_mutating=allow_mutating,
                dry_run_only=dry_run_only,
                rollback_dir=rollback_dir,
            )
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
        except Exception as err:
            err_id = req.get("id") if isinstance(req, dict) else None
            err_resp = {
                "jsonrpc": "2.0",
                "id": err_id,
                "error": {"code": -32603, "message": f"Internal error: {err}"},
            }
            sys.stdout.write(json.dumps(err_resp) + "\n")
            sys.stdout.flush()


def _parse_cli_args(args: List[str]) -> Tuple[bool, bool, Optional[str]]:
    """Parse CLI policy, root-containment, and rollback persistence flags."""
    global _ALLOWED_ROOTS, _PROTECTED_ROOTS, _FORENSIC_LOCK
    allow_mutating = False
    dry_run_only = False
    rollback_dir: Optional[str] = None
    allowed_roots: List[str] = []
    protected_roots: List[str] = []
    forensic_lock = False
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == "--allow-mutating":
            allow_mutating = True
        elif arg == "--dry-run-only":
            dry_run_only = True
        elif arg == "--forensic-lock":
            forensic_lock = True
        elif arg == "--rollback-dir":
            if idx + 1 >= len(args) or not args[idx + 1].strip():
                raise ValueError("--rollback-dir requires a non-empty directory path")
            rollback_dir = args[idx + 1]
            idx += 1
        elif arg.startswith("--rollback-dir="):
            val = arg.split("=", 1)[1]
            if not val.strip():
                raise ValueError("--rollback-dir requires a non-empty directory path")
            rollback_dir = val
        elif arg == "--allowed-root":
            if idx + 1 >= len(args) or not args[idx + 1].strip():
                raise ValueError("--allowed-root requires a non-empty directory path")
            allowed_roots.append(os.path.abspath(args[idx + 1]))
            idx += 1
        elif arg.startswith("--allowed-root="):
            val = arg.split("=", 1)[1]
            if not val.strip():
                raise ValueError("--allowed-root requires a non-empty directory path")
            allowed_roots.append(os.path.abspath(val))
        elif arg == "--protected-root":
            if idx + 1 >= len(args) or not args[idx + 1].strip():
                raise ValueError("--protected-root requires a non-empty directory path")
            protected_roots.append(os.path.abspath(args[idx + 1]))
            idx += 1
        elif arg.startswith("--protected-root="):
            val = arg.split("=", 1)[1]
            if not val.strip():
                raise ValueError("--protected-root requires a non-empty directory path")
            protected_roots.append(os.path.abspath(val))
        idx += 1
    _ALLOWED_ROOTS = allowed_roots
    _PROTECTED_ROOTS = protected_roots
    _FORENSIC_LOCK = forensic_lock
    if forensic_lock:
        dry_run_only = True
    return allow_mutating, dry_run_only, rollback_dir


def main(argv: Optional[List[str]] = None) -> None:
    args = argv if argv is not None else sys.argv[1:]
    if "--tools" in args:
        print(json.dumps(get_tools_manifest(), indent=2))
        return

    if "--help" in args or "-h" in args:
        print(
            "mail2mail MCP Server (Model Context Protocol)\n\n"
            "Usage:\n"
            "  python mail2mcp.py                        Run stdio JSON-RPC server (ReadOnlyOnly default)\n"
            "  python mail2mcp.py --dry-run-only         Allow read-only tools and dry_run=true previews only\n"
            "  python mail2mcp.py --allow-mutating       Permit disk-writing tools with confirm_destructive=true\n"
            "  python mail2mcp.py --allowed-root <PATH>  Restrict all tool paths to configured workspace root(s)\n"
            "  python mail2mcp.py --protected-root <PATH> Block access inside protected root(s)\n"
            "  python mail2mcp.py --forensic-lock        Force fail-closed dry-run-only read-only lock\n"
            "  python mail2mcp.py --rollback-dir <PATH>  Persist live rollback snapshots for cross-process consumption\n"
            "  python mail2mcp.py --tools                Print tool schemas in JSON format\n"
        )
        return

    try:
        allow_mutating, dry_run_only, rollback_dir = _parse_cli_args(args)
        if rollback_dir is not None:
            rollback_dir = _validate_rollback_dir(rollback_dir, create=True)
    except (ValueError, OSError) as exc:
        sys.stderr.write(f"Error: {exc}\n")
        sys.exit(2)

    run_stdio_server(
        allow_mutating=allow_mutating,
        dry_run_only=dry_run_only,
        rollback_dir=rollback_dir,
    )


if __name__ == "__main__":
    main()
