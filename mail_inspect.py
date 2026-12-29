#!/usr/bin/env python3
"""
mail_inspect.py — Shared Mailbox Format Inspector & Local Environment Diagnostics (mail2mail)

Provides zero-dependency local inspection and environment diagnostics shared by both the
`mail2mail` CLI (`mail2mail inspect`, `mail2mail doctor`) and the MCP server (`mail2mcp.py`):
  - Magic-byte and directory-structure mailbox classification (`classify_mailbox_format`)
  - Fast pre-flight workload estimation (byte size and message count where available)
  - Recommended local CLI conversion & validation commands
  - Local workstation capability check (`run_doctor`, `get_system_info`): Python version,
    OS platform, Outlook COM availability, native OS file-picker backend, and ETA history store.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shlex
import shutil
import sys
from typing import Any, Dict, List, Optional

import file_picker
import mail_formats
import mail_validate
from mail_progress import ThroughputHistoryStore, estimate_workload, format_bytes


MAIL2MAIL_VERSION = "2.3.0"


def _quote_cmd_arg(value: str) -> str:
    if os.name == "nt":
        escaped = value.replace('"', '\\"')
        return f'"{escaped}"' if (" " in value or not value) else value
    return shlex.quote(value)


def detect_native_picker_backend() -> str:
    """Detect which native OS file/folder dialog backend is available on this workstation."""
    if file_picker._is_headless():
        return "headless"
    if file_picker._tkinter_available():
        return "tkinter"
    if sys.platform == "win32":
        return "powershell" if shutil.which("powershell.exe") or shutil.which("powershell") else "none"
    if sys.platform == "darwin":
        return "osascript" if shutil.which("osascript") else "none"
    if sys.platform.startswith("linux"):
        if shutil.which("zenity"):
            return "zenity"
        if shutil.which("kdialog"):
            return "kdialog"
    return "none"


def get_system_info(
    server_name: str = "mail2mail-mcp",
    version: str = MAIL2MAIL_VERSION,
) -> Dict[str, Any]:
    """Inspect local operating environment and toolchain availability."""
    is_windows = sys.platform == "win32"
    has_win32com = False
    outlook_available = False

    if is_windows:
        try:
            import win32com.client  # type: ignore # noqa: F401

            has_win32com = True
        except ImportError:
            pass

        try:
            import winreg  # type: ignore

            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "Outlook.Application"):
                outlook_available = True
        except (OSError, ImportError):
            pass

    return {
        "server": server_name,
        "version": version,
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
                "use the companion pure-Rust tool 'mail2rust' (https://github.com/TitanHold/mail2rust)."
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


def _recommended_cli_commands(norm_path: str, fmt_upper: str) -> Dict[str, str]:
    base_name = os.path.splitext(os.path.basename(norm_path.rstrip(os.sep)))[0] or "mailbox"
    q_src = _quote_cmd_arg(norm_path)
    q_eml_out = _quote_cmd_arg(f"./{base_name}_eml")
    q_mbox_out = _quote_cmd_arg(f"./{base_name}.mbox.gz")
    q_pst_out = _quote_cmd_arg(f"./{base_name}.pst")

    cmds: Dict[str, str] = {
        "to_eml": f"mail2mail eml {q_src} {q_eml_out} --layout month",
        "to_mbox": f"mail2mail mbox {q_src} {q_mbox_out}",
        "validate": f"mail2mail validate {q_src}",
    }
    if fmt_upper != "PST":
        cmds["to_pst"] = f"mail2mail pst {q_src} {q_pst_out}"
    return cmds


def classify_mailbox_format(path: str) -> Dict[str, Any]:
    """Classify mailbox format from file header magic bytes or directory layout."""
    norm_path = os.path.normpath(path)
    if not os.path.exists(norm_path):
        raise FileNotFoundError(f"Path does not exist: {path}")

    is_dir = os.path.isdir(norm_path)
    size_bytes = 0

    try:
        workload = estimate_workload(norm_path)
        estimated_messages = workload.total_items
    except Exception:
        estimated_messages = None

    if not is_dir:
        size_bytes = os.path.getsize(norm_path)
        with open(norm_path, "rb") as f:
            header = f.read(512)
        fmt = mail_formats._sniff_stream_format(header)
        ext = os.path.splitext(norm_path)[1].lower()
        if fmt == "zip" and ext == ".olm":
            fmt = "olm"

        format_names = {
            "pst": "Microsoft Outlook Personal Storage Table (Unicode PST)",
            "msg": "Microsoft Outlook Item (Compound File Binary Format)",
            "olm": "Outlook for Mac Archive (.olm ZIP + XML)",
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
        fmt_upper = fmt.upper()
        name = format_names.get(fmt, f"Generic ({ext or 'unknown'})")
        spec = mail_validate.FORMAT_SPECS.get(fmt_upper, "Standard Email / Archive Container")
        return {
            "path": norm_path,
            "format": fmt_upper,
            "format_name": name,
            "specification": spec,
            "size_bytes": size_bytes,
            "size_human": format_bytes(size_bytes),
            "estimated_messages": estimated_messages,
            "is_directory": False,
            "recommended_action": "mail2mail_convert or mail2mail_audit",
            "recommended_commands": _recommended_cli_commands(norm_path, fmt_upper),
        }

    total_files = 0
    has_cur = False
    has_new = False
    has_sbd = False
    has_eml = False
    has_emlx = False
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
            if fl.endswith(".emlx"):
                has_emlx = True
            elif fl.endswith(".eml"):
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
    elif norm_path.lower().endswith(".mbox") or norm_path.lower().endswith(".imapmbox") or has_emlx:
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

    spec = mail_validate.FORMAT_SPECS.get(fmt, "Directory-Based Mailbox Store")
    return {
        "path": norm_path,
        "format": fmt,
        "format_name": name,
        "specification": spec,
        "size_bytes": size_bytes,
        "size_human": format_bytes(size_bytes),
        "file_count": total_files,
        "estimated_messages": estimated_messages,
        "is_directory": True,
        "recommended_action": "mail2mail_convert",
        "recommended_commands": _recommended_cli_commands(norm_path, fmt),
    }


def run_doctor() -> Dict[str, Any]:
    """Run local workstation diagnostics for mail2mail offline CLI operation."""
    sys_info = get_system_info(server_name="mail2mail", version=MAIL2MAIL_VERSION)
    picker_backend = detect_native_picker_backend()
    history_store = ThroughputHistoryStore.default()
    history_path = history_store.path
    history_exists = bool(history_path and os.path.exists(history_path))
    py_ok = sys.version_info >= (3, 10)

    checks: List[Dict[str, str]] = [
        {
            "id": "python_runtime",
            "label": "Python Runtime (>= 3.10)",
            "status": "pass" if py_ok else "warn",
            "detail": f"Python {sys_info['python_version']} on {sys_info['os_name']} ({sys_info['platform']})",
        },
        {
            "id": "stdlib_zero_deps",
            "label": "Zero-Dependency Core Engine",
            "status": "pass",
            "detail": "EML, MBOX, JMAP, Batch, Validate, and MCP modules ready using Python stdlib.",
        },
        {
            "id": "outlook_com",
            "label": "Outlook PST COM Automation",
            "status": "pass" if sys_info["pst_export_supported_locally"] else "info",
            "detail": sys_info["pst_note"],
        },
        {
            "id": "native_picker",
            "label": "Native OS File Picker",
            "status": "pass" if picker_backend not in ("none", "headless") else "info",
            "detail": (
                f"Active backend: {picker_backend}"
                if picker_backend not in ("none", "headless")
                else f"Unavailable in current environment ({picker_backend}); pass paths directly via CLI."
            ),
        },
        {
            "id": "throughput_history",
            "label": "Predictive ETA History Store",
            "status": "pass" if history_path else "info",
            "detail": (
                f"{history_path} ({'present' if history_exists else 'will be created on first run'})"
                if history_path
                else "Disabled via MAIL2MAIL_THROUGHPUT_HISTORY"
            ),
        },
    ]

    return {
        "version": MAIL2MAIL_VERSION,
        "python_version": sys_info["python_version"],
        "python_ok": py_ok,
        "platform": sys_info["platform"],
        "os_name": sys_info["os_name"],
        "outlook_com_available": sys_info["windows_com_available"],
        "microsoft_outlook_installed": sys_info["microsoft_outlook_installed"],
        "pst_export_supported_locally": sys_info["pst_export_supported_locally"],
        "native_picker_backend": picker_backend,
        "throughput_history_path": history_path,
        "throughput_history_exists": history_exists,
        "checks": checks,
    }


def format_inspect_report(info: Dict[str, Any]) -> str:
    """Format a mailbox inspection dictionary into readable CLI output."""
    lines = [
        "=" * 72,
        "                     MAIL2MAIL MAILBOX INSPECTION",
        "=" * 72,
        f"Path:          {info['path']}",
        f"Type:          {'Directory' if info.get('is_directory') else 'File'}",
        f"Format:        {info['format']} — {info['format_name']}",
        f"Specification: {info.get('specification', 'N/A')}",
        f"Size:          {info['size_human']} ({info['size_bytes']:,} bytes)",
    ]
    if info.get("is_directory") and info.get("file_count") is not None:
        lines.append(f"Files:         {info['file_count']:,}")
    if info.get("estimated_messages") is not None:
        lines.append(f"Est. Messages: ~{info['estimated_messages']:,}")
    else:
        lines.append("Est. Messages: Streaming container (count computed during scan)")

    cmds = info.get("recommended_commands") or {}
    if cmds:
        lines.append("-" * 72)
        lines.append("Suggested Commands:")
        for key, cmd in cmds.items():
            lines.append(f"  {key:10}: {cmd}")
    lines.append("=" * 72)
    return "\n".join(lines)


def format_doctor_report(report: Dict[str, Any]) -> str:
    """Format a local workstation doctor report into readable CLI output."""
    lines = [
        "=" * 72,
        f"                  MAIL2MAIL DOCTOR (v{report['version']})",
        "=" * 72,
        f"Python:        {report['python_version']} ({report['os_name']} / {report['platform']})",
        f"Outlook COM:   {'Available' if report['pst_export_supported_locally'] else 'Unavailable (Windows + Outlook required for .pst)'}",
        f"File Picker:   {report['native_picker_backend']}",
        f"ETA History:   {report['throughput_history_path'] or 'Disabled'} "
        f"({'exists' if report['throughput_history_exists'] else 'not yet created'})",
        "-" * 72,
        "Checks:",
    ]
    for chk in report.get("checks", []):
        badge = chk["status"].upper()
        lines.append(f"  [{badge:4}] {chk['label']}: {chk['detail']}")
    lines.append("=" * 72)
    return "\n".join(lines)


def run_inspect_cli(argv: List[str], prog: Optional[str] = None) -> None:
    ap = argparse.ArgumentParser(
        prog=prog or "mail2mail inspect",
        description="Inspect a local mailbox file or directory to detect its format, size, and recommended CLI commands.",
    )
    ap.add_argument("path", help="Path to local mailbox file or directory")
    ap.add_argument("--json", dest="as_json", action="store_true", help="Output structured JSON report")
    args = ap.parse_args(argv)

    try:
        info = classify_mailbox_format(args.path)
    except (FileNotFoundError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(2)

    if args.as_json:
        print(json.dumps(info, indent=2))
    else:
        print(format_inspect_report(info))


def run_doctor_cli(argv: List[str], prog: Optional[str] = None) -> None:
    ap = argparse.ArgumentParser(
        prog=prog or "mail2mail doctor",
        description="Check local Python runtime, Outlook COM availability, native OS file pickers, and ETA history store.",
    )
    ap.add_argument("--json", dest="as_json", action="store_true", help="Output structured JSON diagnostics")
    args = ap.parse_args(argv)

    report = run_doctor()
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_doctor_report(report))
