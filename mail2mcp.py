#!/usr/bin/env python3
"""
mail2mcp.py — Model Context Protocol (MCP) Server for mail2mail

Exposes mail2mail's universal email migration, forensic auditing, format sniffing,
and volume splitting capabilities to AI agents (Claude Desktop, Cursor, Antigravity,
AutoGPT) over standard JSON-RPC 2.0 stdio transport.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import platform
import subprocess
import sys
from typing import Any, Dict, List, Optional

import mail_audit
import mail_formats

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "mail2mail-mcp"
SERVER_VERSION = "2.3.0"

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


def _run_cli_subprocess(cmd: List[str], op_name: str) -> str:
    """Run a child mail2mail CLI command with a timeout and bounded stdout/stderr capture."""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=SUBPROCESS_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{op_name} timed out after {SUBPROCESS_TIMEOUT_SEC}s") from exc

    stdout = _bound_output(proc.stdout)
    stderr = _bound_output(proc.stderr)
    if proc.returncode != 0:
        raise RuntimeError(f"{op_name} failed (code {proc.returncode}):\n{stderr or stdout}")
    return stdout.strip()


def get_system_info() -> Dict[str, Any]:
    """Inspect local operating environment and toolchain availability."""
    is_windows = sys.platform == "win32"
    has_win32com = False
    outlook_available = False

    if is_windows:
        try:
            import win32com.client  # type: ignore

            has_win32com = True
        except ImportError:
            pass

        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "Outlook.Application"):
                outlook_available = True
        except (OSError, ImportError):
            pass

    return {
        "server": SERVER_NAME,
        "version": SERVER_VERSION,
        "python_version": platform.python_version(),
        "platform": sys.platform,
        "os_name": platform.system(),
        "windows_com_available": has_win32com,
        "microsoft_outlook_installed": outlook_available,
        "pst_export_supported_locally": outlook_available,
        "pst_note": (
            "Local PST export is available via Outlook COM."
            if outlook_available
            else (
                "PST creation in mail2mail requires Microsoft Outlook on Windows. "
                "For native cross-platform MS-PST binary generation on Linux/macOS without Outlook, "
                "use the companion pure-Rust tool 'mail2rust' (https://github.com/adpaolucci/mail2rust)."
            )
        ),
        "supported_formats": [
            "MBOX (mboxo, mboxrd)",
            "Thunderbird (ImapMail/Mail, .sbd, .msf)",
            "Maildir / Maildir++ (cur, new, tmp, :2,FRS flags)",
            "Apple Mail (.emlx, .mbox, .imapmbox)",
            "Outlook .msg (MS-CFB Compound File Binary)",
            "Outlook for Mac .olm (ZIP + XML reconstruction)",
            "Outlook .pst (via Outlook MAPI on Windows)",
            "MH / Sylpheed / Claws Mail (.mh_sequences)",
            "MMDF (\x01\x01\x01\x01) & Emacs Babyl",
            "JMAP RFC 8620 / RFC 8621 (Fastmail)",
            "RFC 5322 .eml Directory Trees",
            "Compressed Archives (.gz, .bz2, .xz, .zip, .tar)",
        ],
    }


def classify_mailbox_format(path: str) -> Dict[str, Any]:
    """Classify mailbox format from file header magic bytes or directory layout."""
    norm_path = os.path.normpath(path)
    if not os.path.exists(norm_path):
        raise FileNotFoundError(f"Path does not exist: {path}")

    is_dir = os.path.isdir(norm_path)
    size_bytes = 0

    if not is_dir:
        size_bytes = os.path.getsize(norm_path)
        with open(norm_path, "rb") as f:
            header = f.read(512)
        fmt = mail_formats._sniff_stream_format(header)
        ext = os.path.splitext(norm_path)[1].lower()

        format_names = {
            "pst": "Microsoft Outlook Personal Storage Table (Unicode PST)",
            "msg": "Microsoft Outlook Item (Compound File Binary Format)",
            "zip": "ZIP Compressed Archive (e.g. Google Takeout)",
            "gz": "Gzip Compressed Mailbox",
            "bz2": "Bzip2 Compressed Mailbox",
            "xz": "LZMA/XZ Compressed Mailbox",
            "tar": "TAR Unix Archive",
            "mmdf": "MMDF Mailbox Format",
            "babyl": "Emacs Babyl Mailbox Format",
            "jmap": "JMAP RFC 8620 / 8621 JSON Payload",
            "mbox": "Standard MBOX Mailbox (mboxo / mboxrd)",
            "emlx": "Apple Mail Message (.emlx)",
            "eml": "Standard RFC 5322 MIME Message (.eml)",
        }
        name = format_names.get(fmt, f"Generic ({ext or 'unknown'})")
        return {
            "path": norm_path,
            "format": fmt.upper(),
            "format_name": name,
            "size_bytes": size_bytes,
            "size_human": f"{size_bytes / (1024 * 1024):.2f} MB",
            "is_directory": False,
            "recommended_action": "mail2mail_convert or mail2mail_audit",
        }
    else:
        total_files = 0
        has_cur = False
        has_new = False
        has_sbd = False
        has_eml = False
        has_msg = False
        has_numbered = False

        for root, dirs, files in os.walk(norm_path):
            total_files += len(files)
            for d in dirs:
                dl = d.lower()
                if dl == "cur":
                    has_cur = True
                elif dl == "new":
                    has_new = True
                elif dl.endswith(".sbd"):
                    has_sbd = True
            for f in files:
                fl = f.lower()
                try:
                    size_bytes += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
                if fl.endswith(".eml"):
                    has_eml = True
                elif fl.endswith(".msg"):
                    has_msg = True
                elif fl.isdigit():
                    has_numbered = True

        if has_cur and has_new:
            fmt = "MAILDIR"
            name = "Maildir / Maildir++ Directory Hierarchy"
        elif has_sbd:
            fmt = "THUNDERBIRD"
            name = "Mozilla Thunderbird Profile / ImapMail Directory"
        elif norm_path.lower().endswith(".mbox") or norm_path.lower().endswith(".imapmbox"):
            fmt = "APPLE_MBOX"
            name = "Apple Mail Directory Bundle"
        elif has_numbered:
            fmt = "MH"
            name = "MH / Sylpheed / Claws Mail Numbered Message Store"
        elif has_eml:
            fmt = "EML_TREE"
            name = "RFC 5322 EML Directory Tree"
        elif has_msg:
            fmt = "MSG_TREE"
            name = "Outlook .MSG File Directory Tree"
        else:
            fmt = "DIRECTORY"
            name = "Generic Directory Mailbox Store"

        return {
            "path": norm_path,
            "format": fmt,
            "format_name": name,
            "size_bytes": size_bytes,
            "size_human": f"{size_bytes / (1024 * 1024):.2f} MB",
            "file_count": total_files,
            "is_directory": True,
            "recommended_action": "mail2mail_convert",
        }


def _safe_cli_path(raw: str, label: str) -> str:
    """Resolve a path to an absolute normalized path so leading '-' cannot inject CLI flags."""
    if not isinstance(raw, str) or not raw.strip() or any(ord(ch) < 32 for ch in raw):
        raise ValueError(f"Invalid {label} path")
    resolved = os.path.abspath(os.path.normpath(raw))
    if resolved.startswith("-"):
        raise ValueError(f"Unsafe {label} path cannot start with '-'")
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
                    "or use the companion pure-Rust tool 'mail2rust' (https://github.com/adpaolucci/mail2rust) "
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
    norm_path = os.path.normpath(path)
    if not os.path.exists(norm_path):
        raise FileNotFoundError(f"Path does not exist: {path}")

    total_items = 0
    total_bytes = 0
    sha256_list: List[str] = []
    current_bates = 1000

    rows = []
    for rec in mail_formats.iter_mail_records(norm_path):
        total_items += 1
        raw = rec.raw_bytes
        size = len(raw)
        total_bytes += size
        digest = hashlib.sha256(raw).hexdigest()
        sha256_list.append(digest)

        bates_num = f"{bates_prefix}-{current_bates:07d}" if bates_prefix else "N/A"
        current_bates += 1

        folder_str = "/".join(rec.folder_parts) if rec.folder_parts else "Inbox"
        rows.append({
            "item_index": total_items,
            "bates_number": mail_audit.csv_safe_cell(bates_num),
            "folder": mail_audit.csv_safe_cell(folder_str),
            "source_name": mail_audit.csv_safe_cell(rec.source_name),
            "size_bytes": size,
            "sha256": digest,
        })

    combined_hash = hashlib.sha256("".join(sha256_list).encode("ascii")).hexdigest() if sha256_list else ""
    bates_start = rows[0]["bates_number"] if rows and bates_prefix else "N/A"
    bates_end = rows[-1]["bates_number"] if rows and bates_prefix else "N/A"

    if output_csv is not None:
        if not isinstance(output_csv, str):
            raise ValueError("output_csv must be a string path")
        output_csv = output_csv.strip() or None

    if output_csv:
        csv_path = os.path.normpath(output_csv)
        if os.path.dirname(csv_path):
            os.makedirs(os.path.dirname(os.path.abspath(csv_path)), exist_ok=True)
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=["item_index", "bates_number", "folder", "source_name", "size_bytes", "sha256"],
            )
            writer.writeheader()
            writer.writerows(rows)

    return {
        "status": "success",
        "case_number": case_number,
        "examiner": examiner,
        "path": norm_path,
        "total_items": total_items,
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
                    "or use the companion pure-Rust tool 'mail2rust' (https://github.com/adpaolucci/mail2rust) "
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
                    "max_volume_mb": {"type": "integer", "description": "Maximum size per volume in MB"},
                    "split_by": {"type": "string", "enum": ["size", "year"], "description": "Split mode"},
                    "target_format": {"type": "string", "enum": ["eml", "mbox", "pst"], "description": "Target format"},
                    "dry_run": {"type": "boolean", "description": "Preview split plan without writing files"},
                    "confirm_destructive": {"type": "boolean", "description": "Must be true under --allow-mutating policy"},
                },
                "required": ["source", "destination_dir"],
            },
        },
    ]


def _is_mutating_call(name: str, args: Dict[str, Any]) -> bool:
    if name in ("mail2mail_convert", "mail2mail_split"):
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


def handle_jsonrpc(
    req: Any,
    allow_mutating: bool = False,
    dry_run_only: bool = False,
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
                "capabilities": {"tools": {}},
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

        try:
            if _is_mutating_call(name, args) and args.get("dry_run") is True:
                res = {
                    "dry_run": True,
                    "tool": name,
                    "applied": False,
                    "arguments": {k: v for k, v in args.items() if k != "confirm_destructive"},
                }
            elif name == "mail2mail_info":
                res = get_system_info()
            elif name == "mail2mail_sniff":
                res = classify_mailbox_format(args["path"])
            elif name == "mail2mail_convert":
                res = run_convert(
                    source=args["source"],
                    destination=args["destination"],
                    target_format=args.get("target_format"),
                    dedup=args.get("dedup", False),
                    since=args.get("since"),
                    until=args.get("until"),
                    audit_log=args.get("audit_log"),
                )
            elif name == "mail2mail_audit":
                res = run_audit(
                    path=args["path"],
                    output_csv=args.get("output_csv"),
                    case_number=args.get("case_number", "CASE-2026-M2M"),
                    examiner=args.get("examiner", "Autonomous Agent"),
                    bates_prefix=args.get("bates_prefix"),
                )
            elif name == "mail2mail_split":
                res = run_split(
                    source=args["source"],
                    destination_dir=args["destination_dir"],
                    max_volume_mb=args.get("max_volume_mb", 20000),
                    split_by=args.get("split_by", "size"),
                    target_format=args.get("target_format", "eml"),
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

    if req_id is None:
        return None

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_stdio_server(allow_mutating: bool = False, dry_run_only: bool = False) -> None:
    """Run standard I/O newline-delimited JSON-RPC loop."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")

    for line in sys.stdin:
        trimmed = line.strip()
        if not trimmed:
            continue
        try:
            req = json.loads(trimmed)
            resp = handle_jsonrpc(req, allow_mutating=allow_mutating, dry_run_only=dry_run_only)
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
        except json.JSONDecodeError as err:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {err}"},
            }
            sys.stdout.write(json.dumps(err_resp) + "\n")
            sys.stdout.flush()


def main(argv: Optional[List[str]] = None) -> None:
    args = argv if argv is not None else sys.argv[1:]
    if "--tools" in args:
        print(json.dumps(get_tools_manifest(), indent=2))
        return

    if "--help" in args or "-h" in args:
        print(
            "mail2mail MCP Server (Model Context Protocol)\n\n"
            "Usage:\n"
            "  python mail2mcp.py                   Run stdio JSON-RPC server (ReadOnlyOnly default)\n"
            "  python mail2mcp.py --dry-run-only    Allow read-only tools and dry_run=true previews only\n"
            "  python mail2mcp.py --allow-mutating  Permit disk-writing tools with confirm_destructive=true\n"
            "  python mail2mcp.py --tools           Print tool schemas in JSON format\n"
        )
        return

    allow_mutating = "--allow-mutating" in args
    dry_run_only = "--dry-run-only" in args
    run_stdio_server(allow_mutating=allow_mutating, dry_run_only=dry_run_only)


if __name__ == "__main__":
    main()
