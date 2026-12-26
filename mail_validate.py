#!/usr/bin/env python3
"""
mail_validate.py — Post-Conversion Mailbox & Format Specification Validator (mail2mail)

Validates generated or existing mailbox files and directory trees against their
original format specifications to verify structural integrity post-conversion:
  - MBOX / mboxrd / compressed MBOX (.mbox, .mbx, .mbox.gz, .mbox.bz2, .mbox.xz):
      RFC 4155 From-envelope framing, mboxrd escaping, compression stream integrity,
      and per-message RFC 5322 / RFC 2045-2046 MIME validation.
  - EML / EML Directory Trees (.eml):
      RFC 5322 header & date syntax, stray envelope detection, MIME multipart
      boundary integrity, Content-Transfer-Encoding decoding, and parser defects.
  - Outlook PST (.pst):
      [MS-PST] header magic (!BDN), client signature, format version (ANSI/Unicode),
      minimum header size, EOF size consistency, and crypt method validation.
  - Outlook MSG (.msg):
      [MS-CFB] OLE2 Compound File Binary header/FAT/directory structure and
      [MS-OXMSG] property/message reconstruction integrity.
  - Outlook for Mac (.olm):
      ZIP container CRC integrity, com.microsoft.__Messages XML well-formedness
      (with DTD/ENTITY safety checks), and RFC 5322 message reconstruction.
  - Maildir / Maildir++:
      cur/new/tmp directory structure, filename flag syntax (:2, / ;2,), and
      contained RFC 5322 message integrity.
  - Apple Mail (.emlx / *.mbox bundles):
      Decimal byte-count prefix accuracy, trailing XML <plist> well-formedness,
      and contained RFC 5322 message integrity.
  - JMAP (.json / .jmap):
      RFC 8620/8621 JSON structure, Mailbox/get & Email/get schemas, timestamps,
      and RFC 5322 message conversion integrity.
  - MH / MMDF / Babyl & Compressed Archives (.zip, .tar*):
      Container delimiter framing, archive integrity, and contained message checks.

Optionally reconciles a converted mailbox against an original source mailbox
(--source) to verify message count preservation, Message-ID / content coverage,
header fidelity, and attachment count retention.
"""

from __future__ import annotations

import argparse
import base64
import bz2
import email
import email.parser
import email.policy
import email.utils
import gzip
import hashlib
import json
import lzma
import mailbox
import os
import plistlib
import quopri
import re
import struct
import sys
import tarfile
import time
import zipfile
import zlib
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Any, BinaryIO, Dict, List, Optional, Tuple

import mail_formats
import mail2jmap
from mail_formats import (
    ArchiveSizeLimitError,
    MAX_ARCHIVE_ENTRY_BYTES,
    MAX_ARCHIVE_TOTAL_BYTES,
    OLE2_MAGIC,
    PST_MAGIC,
    _BoundedStream,
    _Ole2Reader,
    _xml_has_prohibited_declarations,
    count_message_attachments,
    is_mbox_from_line,
    iter_mail_records,
    parse_msg_bytes,
    safe_get_header,
    win_long_path,
)
from mail_progress import CliProgressTracker, estimate_workload, format_duration

RFC5322_HEADER_NAME_RE = re.compile(rb"^[!-9;-~]+$")
VALID_CTE_VALUES = {"7bit", "8bit", "binary", "quoted-printable", "base64", "x-uuencode", "uuencode"}
MAILDIR_VALID_FLAGS = set("DFPRSTaAbBcCdDeEfFgGhHiIjJkKlLmMnNoOpPqQrRsStTuUvVwWxXyYzZ")
MAILDIR_STANDARD_FLAGS = set("DFPRST")

FORMAT_SPECS: Dict[str, str] = {
    "MBOX": "RFC 4155 / mboxrd + RFC 5322 / RFC 2045-2046 MIME",
    "EML": "RFC 5322 Internet Message Format + RFC 2045-2047 MIME",
    "EML_TREE": "RFC 5322 EML Directory Tree + RFC 2045-2047 MIME",
    "PST": "Microsoft [MS-PST] Personal Storage Table Binary Format",
    "MSG": "Microsoft [MS-CFB] OLE2 + [MS-OXMSG] Outlook Item Format",
    "MSG_TREE": "Microsoft [MS-CFB] + [MS-OXMSG] Directory Tree",
    "OLM": "Outlook for Mac .olm ZIP + XML Message Archive",
    "MAILDIR": "D. J. Bernstein Maildir / Maildir++ + RFC 5322 MIME",
    "THUNDERBIRD": "Mozilla Thunderbird MBOX/Maildir Profile + RFC 4155 / RFC 5322",
    "EMLX": "Apple Mail .emlx Byte-Count + XML <plist> + RFC 5322",
    "APPLE_MBOX": "Apple Mail *.mbox Bundle (.emlx) + RFC 5322",
    "JMAP": "RFC 8620 JMAP Core + RFC 8621 JMAP for Mail",
    "MMDF": "MMDF (\\x01\\x01\\x01\\x01) Mailbox + RFC 5322 MIME",
    "BABYL": "Emacs Rmail Babyl (BABYL OPTIONS:) + RFC 5322 MIME",
    "MH": "RAND MH Numbered Store (.mh_sequences) + RFC 5322 MIME",
    "ZIP": "PKZIP Archive Container + Inner Mailbox Specifications",
    "TAR": "POSIX TAR Archive Container + Inner Mailbox Specifications",
    "DIRECTORY": "Generic Mailbox Directory + RFC 5322 MIME",
}


class _ValidationCollector:
    """Collects structured check results and capped issue diagnostics."""

    def __init__(self, max_issues: int = 200) -> None:
        self.max_issues = max(1, int(max_issues))
        self.checks: List[Dict[str, Any]] = []
        self.issues: List[Dict[str, Any]] = []
        self.error_count = 0
        self.warning_count = 0
        self.truncated_issues = 0

    def add_check(self, check: str, passed: bool, details: str) -> None:
        self.checks.append({"check": check, "passed": bool(passed), "details": details})

    def add_error(self, code: str, message: str, location: str = "") -> None:
        self.error_count += 1
        if len(self.issues) < self.max_issues:
            self.issues.append({
                "severity": "error",
                "code": code,
                "location": location,
                "message": message,
            })
        else:
            self.truncated_issues += 1

    def add_warning(self, code: str, message: str, location: str = "") -> None:
        self.warning_count += 1
        if len(self.issues) < self.max_issues:
            self.issues.append({
                "severity": "warning",
                "code": code,
                "location": location,
                "message": message,
            })
        else:
            self.truncated_issues += 1


def _set_maildir_info_separator(box: "mailbox.Maildir", folder_path: str) -> None:
    """Point the stdlib Maildir reader at the info separator actually used on disk.

    ``mailbox.Maildir`` assumes ``:`` before ``2,<flags>``. Windows cannot store ``:``
    in filenames (NTFS treats it as an alternate data stream), so Windows Maildir
    writers use ``;`` or ``!`` instead. Without this, flags such as ``T`` (trashed)
    are invisible to the independent reader on Windows-created Maildirs.
    """
    for sub in ("cur", "new"):
        try:
            names = os.listdir(os.path.join(folder_path, sub))
        except OSError:
            continue
        for name in names:
            for sep in (":", ";", "!"):
                if sep + "2," in name:
                    box.colon = sep
                    return


def _detect_format(path: str) -> str:
    """Detect normalized format token for a file or directory."""
    lp = win_long_path(path)
    if os.path.isdir(lp):
        low_path = path.lower()
        if low_path.endswith((".mbox", ".imapmbox")):
            return "APPLE_MBOX"
        has_cur = False
        has_new = False
        has_sbd = False
        has_eml = False
        has_emlx = False
        has_msg = False
        has_mbox = False
        has_numbered = False
        for _, dirs, files in os.walk(lp):
            for d in dirs:
                dl = d.lower()
                if dl == "cur":
                    has_cur = True
                elif dl == "new":
                    has_new = True
                elif dl.endswith(".sbd"):
                    has_sbd = True
            for fn in files:
                fl = fn.lower()
                if fl.endswith(".eml"):
                    has_eml = True
                elif fl.endswith(".emlx"):
                    has_emlx = True
                elif fl.endswith(".msg"):
                    has_msg = True
                elif fl.endswith((".mbox", ".mbx", ".mbox.gz", ".mbox.bz2", ".mbox.xz")):
                    has_mbox = True
                elif fl.isdigit():
                    has_numbered = True
        if has_cur and has_new:
            return "MAILDIR"
        if has_sbd:
            return "THUNDERBIRD"
        if has_emlx:
            return "APPLE_MBOX"
        if has_mbox and not has_eml:
            return "MBOX"
        if has_eml:
            return "EML_TREE"
        if has_msg:
            return "MSG_TREE"
        if has_numbered:
            return "MH"
        return "DIRECTORY"

    low = path.lower()
    with open(lp, "rb") as f:
        header = f.read(1024)

    if low.endswith(".olm"):
        return "OLM"
    if header.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(lp, "r") as zf:
                if any("com.microsoft.__messages" in n.lower() for n in zf.namelist()):
                    return "OLM"
        except Exception:
            pass
        return "ZIP"
    if low.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")):
        return "TAR"
    if low.endswith((".mbox.gz", ".mbox.bz2", ".mbox.xz", ".mbox", ".mbx")):
        return "MBOX"
    if low.endswith(".pst"):
        return "PST"
    if low.endswith(".msg"):
        return "MSG"
    if low.endswith((".emlx", ".partial.emlx")):
        return "EMLX"
    if low.endswith((".jmap", ".json")):
        return "JMAP"
    if low.endswith(".eml"):
        return "EML"

    sniffed = mail_formats._sniff_stream_format(header)
    if sniffed in ("gz", "bz2", "xz"):
        # Peek inside compressed stream to distinguish compressed mbox vs tar vs eml
        inner_head = _peek_compressed_head(path, sniffed)
        if inner_head is not None:
            if len(inner_head) > 262 and inner_head[257:262] == b"ustar":
                return "TAR"
            inner_fmt = mail_formats._sniff_stream_format(inner_head)
            if inner_fmt in ("mbox", "mmdf", "babyl", "jmap", "eml", "emlx"):
                return inner_fmt.upper()
    return sniffed.upper() if sniffed else "EML"


def _peek_compressed_head(path: str, comp: str) -> Optional[bytes]:
    lp = win_long_path(path)
    try:
        if comp == "gz":
            with gzip.open(lp, "rb") as fp:
                return fp.read(1024)
        if comp == "bz2":
            with bz2.open(lp, "rb") as fp:
                return fp.read(1024)
        if comp == "xz":
            with lzma.open(lp, "rb") as fp:
                return fp.read(1024)
    except Exception:
        return None
    return None


def _split_headers_and_body(raw_bytes: bytes) -> Tuple[bytes, bytes, bool]:
    """Split RFC 5322 message bytes into (header_bytes, body_bytes, has_separator)."""
    idx_crlf = raw_bytes.find(b"\r\n\r\n")
    idx_lf = raw_bytes.find(b"\n\n")
    candidates = []
    if idx_crlf != -1:
        candidates.append((idx_crlf, 4))
    if idx_lf != -1:
        candidates.append((idx_lf, 2))
    if candidates:
        pos, sep_len = min(candidates, key=lambda x: x[0])
        return raw_bytes[:pos], raw_bytes[pos + sep_len :], True
    return raw_bytes, b"", False


def validate_rfc5322_message(
    raw_bytes: bytes,
    location: str,
    collector: _ValidationCollector,
    strict: bool = False,
    allow_mbox_envelope: bool = False,
) -> bool:
    """
    Validate a single RFC 5322 + RFC 2045/2046 MIME message buffer.
    Returns True if no errors were recorded for this message.
    """
    err_before = collector.error_count
    if not raw_bytes or not raw_bytes.strip():
        collector.add_error("EMPTY_MESSAGE", "Message payload is empty.", location)
        return False

    first_nl = raw_bytes.find(b"\n")
    first_line = raw_bytes[:first_nl] if first_nl != -1 else raw_bytes
    if not allow_mbox_envelope and is_mbox_from_line(first_line):
        collector.add_error(
            "STRAY_MBOX_ENVELOPE",
            "Message begins with a raw MBOX 'From ' envelope line instead of RFC 5322 headers.",
            location,
        )

    hdr_block, body_block, has_sep = _split_headers_and_body(raw_bytes)
    if not has_sep:
        collector.add_warning(
            "MISSING_HEADER_BODY_SEPARATOR",
            "No blank line separating RFC 5322 headers from message body.",
            location,
        )

    # Validate raw RFC 5322 header field syntax
    hdr_lines = hdr_block.splitlines()
    saw_any_header = False
    for line_no, hline in enumerate(hdr_lines, 1):
        if not hline:
            continue
        if hline[0:1] in (b" ", b"\t"):
            if not saw_any_header:
                collector.add_error(
                    "ORPHAN_HEADER_FOLDING",
                    f"Header continuation line at line {line_no} precedes any header field.",
                    location,
                )
            continue
        if line_no == 1 and allow_mbox_envelope and is_mbox_from_line(hline):
            continue
        colon = hline.find(b":")
        if colon <= 0:
            collector.add_error(
                "MALFORMED_HEADER_LINE",
                f"Malformed RFC 5322 header line {line_no} missing field-name colon.",
                location,
            )
            continue
        fname = hline[:colon]
        if not RFC5322_HEADER_NAME_RE.match(fname):
            collector.add_error(
                "INVALID_HEADER_NAME",
                f"Header field name on line {line_no} contains invalid RFC 5322 characters.",
                location,
            )
        saw_any_header = True

    if not saw_any_header:
        collector.add_error("NO_HEADERS", "No valid RFC 5322 headers found.", location)
        return False

    # Parse full MIME tree with Python stdlib email parser to inspect structural defects
    try:
        parser = email.parser.BytesParser(policy=email.policy.compat32)
        msg = parser.parsebytes(raw_bytes)
    except Exception as exc:
        collector.add_error("MIME_PARSE_ERROR", f"Failed to parse RFC 5322/MIME message: {exc}", location)
        return False

    # Check required/recommended RFC 5322 headers
    from_hdr = safe_get_header(msg, "From", "").strip()
    date_hdr = safe_get_header(msg, "Date", "").strip()
    mid_hdr = safe_get_header(msg, "Message-ID", "").strip()

    if not from_hdr:
        if strict:
            collector.add_error("MISSING_FROM_HEADER", "RFC 5322 requires a 'From' header.", location)
        else:
            collector.add_warning("MISSING_FROM_HEADER", "Message is missing a 'From' header.", location)

    if not date_hdr:
        if strict:
            collector.add_error("MISSING_DATE_HEADER", "RFC 5322 requires a 'Date' header.", location)
        else:
            collector.add_warning("MISSING_DATE_HEADER", "Message is missing a 'Date' header.", location)
    else:
        try:
            email.utils.parsedate_to_datetime(date_hdr)
        except Exception:
            if strict:
                collector.add_error("INVALID_DATE_HEADER", f"Unparseable RFC 5322 Date header: {date_hdr!r}", location)
            else:
                collector.add_warning("INVALID_DATE_HEADER", f"Non-standard Date header: {date_hdr!r}", location)

    if strict and mid_hdr and not (mid_hdr.startswith("<") and mid_hdr.endswith(">")):
        collector.add_warning("MALFORMED_MESSAGE_ID", f"Message-ID is not angle-bracketed: {mid_hdr!r}", location)

    # Check MIME defects iteratively across all parts
    severe_defect_names = {
        "NoBoundaryInMultipartDefect",
        "StartBoundaryNotFoundDefect",
        "CloseBoundaryNotFoundDefect",
        "InvalidBase64PaddingDefect",
        "InvalidBase64CharactersDefect",
        "InvalidBase64LengthDefect",
        "MisplacedEnvelopeHeaderDefect",
        "MultipartInvariantViolationDefect",
    }

    if msg.get_content_maintype() == "multipart":
        if not safe_get_header(msg, "MIME-Version", "").strip():
            collector.add_warning("MISSING_MIME_VERSION", "Multipart message lacks 'MIME-Version: 1.0' header.", location)
        boundary = msg.get_boundary()
        if not boundary:
            collector.add_error("MISSING_MIME_BOUNDARY", "Multipart Content-Type is missing a boundary parameter.", location)
        else:
            b_bytes = boundary.encode("ascii", errors="replace")
            if b"--" + b_bytes not in body_block:
                collector.add_error(
                    "MISSING_OPENING_BOUNDARY",
                    f"Multipart opening boundary '--{boundary}' not found in message body.",
                    location,
                )
            if b"--" + b_bytes + b"--" not in body_block:
                collector.add_error(
                    "MISSING_CLOSING_BOUNDARY",
                    f"Multipart closing boundary '--{boundary}--' not found (possible truncation).",
                    location,
                )

    stack = [msg]
    while stack:
        part = stack.pop()
        for defect in getattr(part, "defects", []) or []:
            dname = type(defect).__name__
            if dname in severe_defect_names:
                collector.add_error(f"MIME_DEFECT_{dname.upper()}", f"MIME structural defect ({dname}): {defect}", location)
            elif strict:
                collector.add_warning(f"MIME_DEFECT_{dname.upper()}", f"MIME defect ({dname}): {defect}", location)

        if part.get_content_maintype() == "multipart":
            subparts = part.get_payload()
            if isinstance(subparts, list):
                for sub in reversed(subparts):
                    if hasattr(sub, "get_content_maintype"):
                        stack.append(sub)
            continue

        cte = safe_get_header(part, "Content-Transfer-Encoding", "").strip().lower()
        if cte:
            if cte not in VALID_CTE_VALUES:
                collector.add_warning(
                    "UNKNOWN_TRANSFER_ENCODING",
                    f"Non-standard Content-Transfer-Encoding: {cte!r}",
                    location,
                )
            elif cte == "base64":
                raw_payload = part.get_payload(decode=False)
                if isinstance(raw_payload, str):
                    try:
                        ascii_payload = raw_payload.encode("ascii", errors="strict")
                    except UnicodeEncodeError as exc:
                        collector.add_error(
                            "CORRUPT_BASE64_PAYLOAD",
                            f"Non-ASCII byte(s) in base64 payload of {part.get_content_type()} part: {exc}",
                            location,
                        )
                        continue
                    compact = re.sub(rb"\s+", b"", ascii_payload)
                    if compact:
                        try:
                            base64.b64decode(compact, validate=True)
                        except Exception as exc:
                            collector.add_error(
                                "CORRUPT_BASE64_PAYLOAD",
                                f"Invalid base64 payload in {part.get_content_type()} part: {exc}",
                                location,
                            )
            elif cte == "quoted-printable":
                raw_payload = part.get_payload(decode=False)
                if isinstance(raw_payload, str):
                    try:
                        quopri.decodestring(raw_payload.encode("latin-1", errors="replace"))
                    except Exception as exc:
                        collector.add_error(
                            "CORRUPT_QP_PAYLOAD",
                            f"Invalid quoted-printable payload: {exc}",
                            location,
                        )

    return collector.error_count == err_before


def _open_mbox_stream(path: str, collector: _ValidationCollector) -> Tuple[Optional[BinaryIO], List[Any], str]:
    """Open an MBOX (plain or .gz/.bz2/.xz) file safely, returning (stream, handles_to_close, compression)."""
    lp = win_long_path(path)
    with open(lp, "rb") as f:
        magic = f.read(6)
    handles: List[Any] = []
    comp = "none"
    if magic.startswith(b"\x1f\x8b"):
        comp = "gz"
        fp = gzip.open(lp, "rb")
        handles.append(fp)
    elif magic.startswith(b"BZh"):
        comp = "bz2"
        fp = bz2.open(lp, "rb")
        handles.append(fp)
    elif magic.startswith(b"\xfd7zXZ\x00"):
        comp = "xz"
        fp = lzma.open(lp, "rb")
        handles.append(fp)
    else:
        fp = open(lp, "rb")
        handles.append(fp)
    return fp, handles, comp


def _validate_mbox_file(
    path: str,
    collector: _ValidationCollector,
    strict: bool = False,
    progress: Optional[CliProgressTracker] = None,
) -> Tuple[int, int]:
    """Validate an MBOX / compressed MBOX file against RFC 4155 & mboxrd + RFC 5322."""
    total_msgs = 0
    valid_msgs = 0
    handles: List[Any] = []
    try:
        fp, handles, comp = _open_mbox_stream(path, collector)
        if fp is None:
            return 0, 0
        bounded = _BoundedStream(fp, MAX_ARCHIVE_TOTAL_BYTES, label=path) if comp != "none" else fp

        envelope_count = 0
        malformed_envelopes = 0
        unescaped_body_from = 0
        missing_blank_sep = 0

        in_msg = False
        in_headers = False
        msg_lines: List[bytes] = []
        last_line_was_blank = True
        saw_any_content = False

        for line_no, line in enumerate(bounded, 1):
            if not saw_any_content:
                if line in (b"\n", b"\r\n"):
                    continue
                saw_any_content = True
                if not is_mbox_from_line(line):
                    collector.add_error(
                        "MBOX_MISSING_INITIAL_ENVELOPE",
                        f"MBOX does not start with a valid RFC 4155 'From <sender> <ctime>' envelope (line {line_no}).",
                        path,
                    )
                    in_msg = True
                    in_headers = True
                    msg_lines = [line]
                    last_line_was_blank = False
                    continue

            if is_mbox_from_line(line):
                if in_msg:
                    if not last_line_was_blank:
                        missing_blank_sep += 1
                    # Finalize previous message
                    total_msgs += 1
                    while msg_lines and msg_lines[-1] in (b"\n", b"\r\n"):
                        msg_lines.pop()
                    raw = b"".join(msg_lines)
                    if validate_rfc5322_message(raw, f"{path}#msg{total_msgs}", collector, strict=strict):
                        valid_msgs += 1
                    if progress is not None:
                        progress.update(delta=1, bytes_delta=len(raw), detail=f"errors: {collector.error_count:,}")
                envelope_count += 1
                if not mail_formats.MBOX_FROM_RE.match(line):
                    malformed_envelopes += 1
                in_msg = True
                in_headers = True
                msg_lines = []
                last_line_was_blank = False
                continue

            if in_msg:
                if in_headers:
                    if line in (b"\n", b"\r\n"):
                        in_headers = False
                    msg_lines.append(line)
                else:
                    if line.startswith(b"From ") and not is_mbox_from_line(line):
                        unescaped_body_from += 1
                    # Un-escape mboxrd >+From lines before RFC 5322 validation
                    stripped = line.lstrip(b">")
                    if stripped.startswith(b"From ") and line.startswith(b">"):
                        line = line[1:]
                    msg_lines.append(line)
                last_line_was_blank = line in (b"\n", b"\r\n")

        if in_msg and msg_lines:
            total_msgs += 1
            while msg_lines and msg_lines[-1] in (b"\n", b"\r\n"):
                msg_lines.pop()
            raw = b"".join(msg_lines)
            if validate_rfc5322_message(raw, f"{path}#msg{total_msgs}", collector, strict=strict):
                valid_msgs += 1
            if progress is not None:
                progress.update(delta=1, bytes_delta=len(raw), detail=f"errors: {collector.error_count:,}")

        if not saw_any_content:
            collector.add_error("EMPTY_MBOX", "MBOX file contains no messages.", path)
            collector.add_check("mbox_envelope_framing", False, "Empty MBOX file")
            return 0, 0

        if comp != "none":
            collector.add_check("compression_stream_integrity", True, f"Decompressed {comp} stream cleanly.")

        if malformed_envelopes > 0:
            msg_txt = f"{malformed_envelopes} 'From ' envelope line(s) do not strictly match RFC 4155 ctime format."
            if strict:
                collector.add_error("MBOX_NONSTANDARD_ENVELOPE", msg_txt, path)
            else:
                collector.add_warning("MBOX_NONSTANDARD_ENVELOPE", msg_txt, path)

        if unescaped_body_from > 0:
            msg_txt = f"Found {unescaped_body_from} unescaped 'From ' line(s) inside message body (violates mboxrd quoting)."
            if strict:
                collector.add_error("MBOX_UNESCAPED_BODY_FROM", msg_txt, path)
            else:
                collector.add_warning("MBOX_UNESCAPED_BODY_FROM", msg_txt, path)

        if missing_blank_sep > 0 and strict:
            collector.add_warning(
                "MBOX_MISSING_BLANK_SEPARATOR",
                f"{missing_blank_sep} message boundary/boundaries lacked a trailing blank line before the next 'From ' envelope.",
                path,
            )

        collector.add_check(
            "mbox_envelope_framing",
            envelope_count > 0 and (not strict or malformed_envelopes == 0),
            f"Verified {envelope_count} RFC 4155 envelope(s) and {total_msgs} message(s).",
        )
    except ArchiveSizeLimitError as exc:
        collector.add_error("ARCHIVE_SIZE_LIMIT", str(exc), path)
        collector.add_check("compression_stream_integrity", False, str(exc))
    except (EOFError, OSError, gzip.BadGzipFile, lzma.LZMAError, zlib.error) as exc:
        collector.add_error("CORRUPT_COMPRESSED_STREAM", f"Corrupt or truncated compressed MBOX stream: {exc}", path)
        collector.add_check("compression_stream_integrity", False, str(exc))
    finally:
        for h in reversed(handles):
            try:
                h.close()
            except Exception:
                pass

    return total_msgs, valid_msgs


def _validate_pst_file(
    path: str,
    collector: _ValidationCollector,
    strict: bool = False,
    progress: Optional[CliProgressTracker] = None,
) -> Tuple[int, int]:
    """Validate a Microsoft Outlook .pst file against [MS-PST] binary header specifications."""
    lp = win_long_path(path)
    fsize = os.path.getsize(lp)
    with open(lp, "rb") as f:
        hdr = f.read(600)

    if fsize < 512 or len(hdr) < 512:
        collector.add_error("PST_TRUNCATED_HEADER", f"PST file too small ({fsize} bytes; minimum header is 512 bytes).", path)
        collector.add_check("pst_header_magic", False, "Truncated PST header")
        return 0, 0

    magic = hdr[:4]
    if magic != PST_MAGIC:
        collector.add_error("PST_INVALID_MAGIC", f"Invalid MS-PST magic bytes {magic!r}; expected {PST_MAGIC!r}.", path)
        collector.add_check("pst_header_magic", False, f"Expected !BDN, found {magic!r}")
        return 0, 0
    collector.add_check("pst_header_magic", True, "Verified !BDN (0x4E444221) header magic.")

    client_magic = hdr[8:10]
    if client_magic not in (b"SM", b"MS"):
        collector.add_error("PST_INVALID_CLIENT_MAGIC", f"Unexpected wMagicClient {client_magic!r}; expected b'SM' or b'MS'.", path)
    else:
        collector.add_check("pst_client_magic", True, f"Client magic {client_magic!r} recognized.")

    w_ver = struct.unpack_from("<H", hdr, 10)[0]
    is_unicode = w_ver >= 23
    if w_ver in (14, 15):
        ver_label = f"ANSI PST (wVer={w_ver})"
    elif w_ver in (23, 36):
        ver_label = f"Unicode 64-bit PST (wVer={w_ver})"
    else:
        ver_label = f"Unknown PST version (wVer={w_ver})"
        collector.add_error("PST_UNSUPPORTED_VERSION", f"Invalid MS-PST wVer={w_ver}; expected 14, 15, 23, or 36.", path)
    collector.add_check("pst_format_version", w_ver in (14, 15, 23, 36), ver_label)

    if is_unicode:
        if len(hdr) < 564:
            collector.add_error("PST_TRUNCATED_UNICODE_HEADER", f"Unicode PST header truncated ({len(hdr)} < 564 bytes).", path)
        else:
            eof_b8 = struct.unpack_from("<Q", hdr, 0xB8)[0]
            eof_bc = struct.unpack_from("<Q", hdr, 0xBC)[0]
            eof_matches = (eof_b8 == fsize) or (eof_bc == fsize)
            if not eof_matches:
                msg_txt = f"Header ibFileEof ({eof_b8}) does not match actual file size ({fsize} bytes)."
                if strict:
                    collector.add_error("PST_EOF_SIZE_MISMATCH", msg_txt, path)
                else:
                    collector.add_warning("PST_EOF_SIZE_MISMATCH", msg_txt, path)
            collector.add_check("pst_eof_size_consistency", eof_matches, f"File size {fsize:,} bytes.")

            crypt_method = hdr[0x201]
            if crypt_method not in (0, 1, 2):
                collector.add_warning("PST_UNKNOWN_CRYPT_METHOD", f"Unrecognized bCryptMethod byte: 0x{crypt_method:02X}", path)
            else:
                crypt_names = {0: "NDB_CRYPT_NONE", 1: "NDB_CRYPT_PERMUTE", 2: "NDB_CRYPT_CYCLIC"}
                collector.add_check("pst_crypt_method", True, f"Encryption mode: {crypt_names[crypt_method]}.")
    else:
        eof_a8 = struct.unpack_from("<I", hdr, 0xA8)[0]
        if eof_a8 != fsize:
            msg_txt = f"ANSI PST ibFileEof ({eof_a8}) does not match actual file size ({fsize} bytes)."
            if strict:
                collector.add_error("PST_EOF_SIZE_MISMATCH", msg_txt, path)
            else:
                collector.add_warning("PST_EOF_SIZE_MISMATCH", msg_txt, path)
        collector.add_check("pst_eof_size_consistency", eof_a8 == fsize, f"ANSI file size {fsize:,} bytes.")

    # On Windows with pywin32/Outlook installed, also validate contained messages via MAPI
    total_msgs = 0
    valid_msgs = 0
    if sys.platform == "win32":
        try:
            for rec in mail_formats.iter_pst_records(path, include_deleted=True):
                total_msgs += 1
                if validate_rfc5322_message(rec.raw_bytes, f"{path}::{rec.source_name}", collector, strict=strict):
                    valid_msgs += 1
                if progress is not None:
                    progress.update(delta=1, bytes_delta=len(rec.raw_bytes), detail=f"errors: {collector.error_count:,}")
        except Exception as exc:
            collector.add_warning("PST_MAPI_INSPECTION_SKIPPED", f"Skipped deep MAPI item walk: {exc}", path)

    return total_msgs, valid_msgs


def _validate_msg_file(
    path: str,
    collector: _ValidationCollector,
    strict: bool = False,
) -> Tuple[int, int]:
    """Validate an Outlook .msg file against [MS-CFB] OLE2 + [MS-OXMSG]."""
    lp = win_long_path(path)
    with open(lp, "rb") as f:
        data = f.read(MAX_ARCHIVE_ENTRY_BYTES + 1)
    if len(data) > MAX_ARCHIVE_ENTRY_BYTES:
        collector.add_error("MSG_TOO_LARGE", f".msg exceeds safety limit ({MAX_ARCHIVE_ENTRY_BYTES} bytes).", path)
        return 0, 0
    if len(data) < 512 or data[:8] != OLE2_MAGIC:
        collector.add_error("MSG_INVALID_OLE2_MAGIC", "File does not start with valid [MS-CFB] OLE2 magic bytes.", path)
        collector.add_check("cfb_ole2_structure", False, "Missing OLE2 signature")
        return 0, 0

    try:
        ole = _Ole2Reader(data)
    except Exception as exc:
        collector.add_error("MSG_CORRUPT_OLE2", f"Corrupt [MS-CFB] Compound File Binary container: {exc}", path)
        collector.add_check("cfb_ole2_structure", False, str(exc))
        return 0, 0

    has_oxmsg_streams = any(
        s.lower().startswith(("__properties_version1.0", "__substg1.0_"))
        for s in ole.streams
    )
    collector.add_check(
        "cfb_ole2_structure",
        has_oxmsg_streams,
        f"Parsed {len(ole.streams)} OLE2 stream(s) (sector_size={ole.sector_size}).",
    )
    if not has_oxmsg_streams:
        collector.add_error("MSG_MISSING_OXMSG_STREAMS", "OLE2 container has no [MS-OXMSG] property/substg streams.", path)
        return 0, 0

    try:
        raw_eml, _ = parse_msg_bytes(data, strict=True)
    except Exception as exc:
        collector.add_error("MSG_RECONSTRUCTION_FAILED", f"Failed to reconstruct RFC 5322 message from .msg: {exc}", path)
        return 1, 0

    if not raw_eml:
        collector.add_error("MSG_EMPTY_RECONSTRUCTION", "Reconstructed message from .msg is empty.", path)
        return 1, 0
    ok = validate_rfc5322_message(raw_eml, path, collector, strict=strict)
    return 1, 1 if ok else 0


_ZIP_INTEGRITY_CHUNK_BYTES = 64 * 1024


def _verify_zip_integrity_bounded(zf: zipfile.ZipFile) -> Optional[str]:
    """Verify ZIP member CRCs while enforcing the decompression safety caps.

    Returns the name of the first corrupt/encrypted member, or None when every
    member verifies. Raises ArchiveSizeLimitError as soon as a member or the
    archive total would exceed MAX_ARCHIVE_ENTRY_BYTES / MAX_ARCHIVE_TOTAL_BYTES,
    instead of letting zipfile.ZipFile.testzip() decompress an archive bomb
    without limits.
    """
    remaining_total = MAX_ARCHIVE_TOTAL_BYTES
    for info in zf.infolist():
        if info.is_dir():
            continue
        member = info.filename
        if info.flag_bits & 0x1:
            return member
        entry_read = 0
        try:
            with zf.open(info, "r") as fp:
                while True:
                    room = min(MAX_ARCHIVE_ENTRY_BYTES - entry_read, remaining_total)
                    chunk = fp.read(min(_ZIP_INTEGRITY_CHUNK_BYTES, room + 1))
                    if not chunk:
                        break
                    entry_read += len(chunk)
                    remaining_total -= len(chunk)
                    if entry_read > MAX_ARCHIVE_ENTRY_BYTES:
                        raise ArchiveSizeLimitError(
                            f"Decompressed archive entry '{member}' exceeds maximum allowed size "
                            f"({MAX_ARCHIVE_ENTRY_BYTES} bytes)"
                        )
                    if remaining_total < 0:
                        raise ArchiveSizeLimitError(
                            f"Decompressed archive total '{member}' exceeds maximum allowed size "
                            f"({MAX_ARCHIVE_TOTAL_BYTES} bytes)"
                        )
        except zipfile.BadZipFile:
            return member
    return None


def _validate_olm_file(
    path: str,
    collector: _ValidationCollector,
    strict: bool = False,
    progress: Optional[CliProgressTracker] = None,
) -> Tuple[int, int]:
    """Validate an Outlook for Mac .olm ZIP + XML archive."""
    lp = win_long_path(path)
    total_msgs = 0
    valid_msgs = 0
    try:
        with zipfile.ZipFile(lp, "r") as zf:
            bad_member = _verify_zip_integrity_bounded(zf)
            if bad_member is not None:
                collector.add_error("OLM_ZIP_CRC_ERROR", f"ZIP CRC failure on archive member '{bad_member}'.", path)
                collector.add_check("olm_zip_integrity", False, f"Corrupt ZIP entry: {bad_member}")
                return 0, 0
            collector.add_check("olm_zip_integrity", True, f"ZIP container CRC verified ({len(zf.namelist())} entries).")

            xml_members = [
                n for n in zf.namelist()
                if not n.endswith("/") and n.lower().endswith(".xml")
                and ("com.microsoft.__messages" in n.lower() or os.path.basename(n).lower().startswith("message_"))
                and os.path.basename(n).lower() not in ("categories.xml", "accounts.xml", "account.xml")
            ]
            if not xml_members:
                collector.add_error("OLM_NO_MESSAGE_XML", "OLM archive contains no message XML entries.", path)
                collector.add_check("olm_xml_schema", False, "No message XML files found")
                return 0, 0

            xml_errors = 0
            for member in xml_members:
                with zf.open(member, "r") as mf:
                    xml_bytes = mf.read(MAX_ARCHIVE_ENTRY_BYTES + 1)
                if len(xml_bytes) > MAX_ARCHIVE_ENTRY_BYTES:
                    raise ArchiveSizeLimitError(
                        f"OLM XML member '{member}' exceeds safety limit ({MAX_ARCHIVE_ENTRY_BYTES} bytes)."
                    )
                if _xml_has_prohibited_declarations(xml_bytes):
                    xml_errors += 1
                    collector.add_error("OLM_PROHIBITED_XML_DECL", "Prohibited DTD/ENTITY declaration in OLM XML.", f"{path}!{member}")
                    continue
                try:
                    ET.fromstring(xml_bytes)
                except ET.ParseError as exc:
                    xml_errors += 1
                    collector.add_error("OLM_MALFORMED_XML", f"Malformed XML: {exc}", f"{path}!{member}")
            collector.add_check("olm_xml_schema", xml_errors == 0, f"Checked {len(xml_members)} OLM XML file(s).")

            for rec in mail_formats.iter_olm_records(zf, include_deleted=True):
                total_msgs += 1
                if validate_rfc5322_message(rec.raw_bytes, f"{path}::{rec.source_name}", collector, strict=strict):
                    valid_msgs += 1
                if progress is not None:
                    progress.update(delta=1, bytes_delta=len(rec.raw_bytes), detail=f"errors: {collector.error_count:,}")
    except zipfile.BadZipFile as exc:
        collector.add_error("OLM_BAD_ZIP", f"Not a valid ZIP/OLM archive: {exc}", path)
        collector.add_check("olm_zip_integrity", False, str(exc))
    except ArchiveSizeLimitError as exc:
        collector.add_error("ARCHIVE_SIZE_LIMIT", str(exc), path)

    return total_msgs, valid_msgs


def _validate_emlx_file(
    path: str,
    collector: _ValidationCollector,
    strict: bool = False,
) -> Tuple[int, int]:
    """Validate an Apple Mail .emlx / .partial.emlx file."""
    lp = win_long_path(path)
    with open(lp, "rb") as f:
        data = f.read(MAX_ARCHIVE_ENTRY_BYTES + 1)
    if len(data) > MAX_ARCHIVE_ENTRY_BYTES:
        collector.add_error("EMLX_TOO_LARGE", ".emlx exceeds safety size limit.", path)
        return 0, 0

    first_nl = data.find(b"\n")
    if first_nl == -1:
        collector.add_error("EMLX_MISSING_BYTE_COUNT", "Missing leading byte-count line in .emlx file.", path)
        return 0, 0

    first_line = data[:first_nl].strip()
    if not first_line.isdigit():
        collector.add_error("EMLX_INVALID_BYTE_COUNT", f"First line is not a decimal byte count: {first_line!r}", path)
        return 0, 0

    declared_len = int(first_line)
    payload_start = first_nl + 1
    candidate_end = payload_start + declared_len
    if candidate_end > len(data):
        collector.add_error(
            "EMLX_TRUNCATED_PAYLOAD",
            f"Declared payload length ({declared_len} bytes) exceeds available file bytes ({len(data) - payload_start}).",
            path,
        )
        return 1, 0

    rfc_bytes = data[payload_start:candidate_end]
    remainder = data[candidate_end:].lstrip()
    if remainder:
        if _xml_has_prohibited_declarations(remainder):
            # Standard Apple Mail plist includes <!DOCTYPE plist ...>, so only reject <!ENTITY
            if b"<!entity" in remainder.lower():
                collector.add_error("EMLX_PROHIBITED_ENTITY", "Prohibited <!ENTITY declaration in .emlx plist.", path)
        try:
            pl = plistlib.loads(remainder)
            if not isinstance(pl, dict):
                collector.add_warning("EMLX_NON_DICT_PLIST", "Trailing XML plist is not a dictionary.", path)
        except Exception as exc:
            collector.add_error("EMLX_INVALID_PLIST", f"Malformed trailing XML <plist>: {exc}", path)
    elif strict:
        collector.add_warning("EMLX_MISSING_PLIST", "Apple Mail .emlx file has no trailing XML <plist> metadata.", path)

    ok = validate_rfc5322_message(rfc_bytes, path, collector, strict=strict)
    return 1, 1 if ok else 0


def _validate_jmap_file(
    path: str,
    collector: _ValidationCollector,
    strict: bool = False,
    progress: Optional[CliProgressTracker] = None,
) -> Tuple[int, int]:
    """Validate a JMAP RFC 8620/8621 JSON export file."""
    lp = win_long_path(path)
    try:
        with open(lp, "rb") as f:
            raw_json = f.read(MAX_ARCHIVE_ENTRY_BYTES + 1)
        if len(raw_json) > MAX_ARCHIVE_ENTRY_BYTES:
            collector.add_error(
                "JMAP_TOO_LARGE",
                f"JMAP JSON file exceeds safety size limit ({MAX_ARCHIVE_ENTRY_BYTES} bytes).",
                path,
            )
            collector.add_check("jmap_json_schema", False, "Payload exceeds safety size limit")
            return 0, 0
        data = json.loads(raw_json.decode("utf-8"))
    except Exception as exc:
        collector.add_error("JMAP_INVALID_JSON", f"Invalid JSON payload: {exc}", path)
        collector.add_check("jmap_json_schema", False, str(exc))
        return 0, 0

    email_items: List[Dict[str, Any]] = []
    if isinstance(data, dict):
        if "methodResponses" in data:
            if not isinstance(data["methodResponses"], list):
                collector.add_error("JMAP_INVALID_METHOD_RESPONSES", "'methodResponses' must be a JSON array.", path)
            else:
                for resp in data["methodResponses"]:
                    if isinstance(resp, list) and len(resp) >= 2 and resp[0] == "Email/get" and isinstance(resp[1], dict):
                        email_items.extend(resp[1].get("list", []))
        elif "list" in data and isinstance(data["list"], list):
            email_items.extend(data["list"])
        elif "id" in data:
            email_items.append(data)
    elif isinstance(data, list):
        email_items = [e for e in data if isinstance(e, dict)]

    if not email_items:
        collector.add_error("JMAP_NO_EMAILS", "No RFC 8621 Email objects found in JMAP payload.", path)
        collector.add_check("jmap_json_schema", False, "0 Email objects found")
        return 0, 0

    schema_errors = 0
    for idx, item in enumerate(email_items, 1):
        loc = f"{path}#email[{idx}]"
        if not item.get("id"):
            schema_errors += 1
            collector.add_error("JMAP_MISSING_ID", "JMAP Email object is missing required 'id' field.", loc)
        if "mailboxIds" in item and not isinstance(item["mailboxIds"], dict):
            schema_errors += 1
            collector.add_error("JMAP_INVALID_MAILBOX_IDS", "'mailboxIds' must be an object mapping mailbox IDs to booleans.", loc)
        for ts_field in ("sentAt", "receivedAt"):
            ts_val = item.get(ts_field)
            if ts_val:
                try:
                    datetime.fromisoformat(str(ts_val).replace("Z", "+00:00"))
                except Exception:
                    if strict:
                        schema_errors += 1
                        collector.add_error("JMAP_INVALID_TIMESTAMP", f"Invalid ISO-8601 {ts_field}: {ts_val!r}", loc)
                    else:
                        collector.add_warning("JMAP_INVALID_TIMESTAMP", f"Non-ISO-8601 {ts_field}: {ts_val!r}", loc)

    collector.add_check("jmap_json_schema", schema_errors == 0, f"Validated {len(email_items)} RFC 8621 Email object(s).")

    total_msgs = 0
    valid_msgs = 0
    for rec in mail2jmap.iter_jmap_records(data, include_deleted=True):
        total_msgs += 1
        if validate_rfc5322_message(rec.raw_bytes, f"{path}::{rec.source_name}", collector, strict=strict):
            valid_msgs += 1
        if progress is not None:
            progress.update(delta=1, bytes_delta=len(rec.raw_bytes), detail=f"errors: {collector.error_count:,}")
    return total_msgs, valid_msgs


def _validate_mmdf_file(
    path: str,
    collector: _ValidationCollector,
    strict: bool = False,
    progress: Optional[CliProgressTracker] = None,
) -> Tuple[int, int]:
    lp = win_long_path(path)
    total_msgs = 0
    valid_msgs = 0
    delim_count = 0
    with open(lp, "rb") as f:
        for line in f:
            if line.strip(b"\r\n") == b"\x01\x01\x01\x01":
                delim_count += 1

    with open(lp, "rb") as f:
        for rec in mail_formats.iter_mmdf_stream(f, ["Inbox"], include_deleted=True):
            total_msgs += 1
            if validate_rfc5322_message(rec.raw_bytes, f"{path}#{total_msgs}", collector, strict=strict):
                valid_msgs += 1
            if progress is not None:
                progress.update(delta=1, bytes_delta=len(rec.raw_bytes), detail=f"errors: {collector.error_count:,}")

    strictly_paired = delim_count >= 2 and delim_count % 2 == 0
    single_sep_variant = total_msgs > 0 and delim_count == total_msgs + 1
    if delim_count < 2:
        collector.add_error(
            "MMDF_UNBALANCED_DELIMITERS",
            f"Expected at least 2 \\x01\\x01\\x01\\x01 delimiter lines; found {delim_count}.",
            path,
        )
    elif not strictly_paired:
        msg_txt = (
            f"Expected paired \\x01\\x01\\x01\\x01 open/close delimiters; found {delim_count} "
            f"delimiter line(s) for {total_msgs} message(s)."
        )
        if strict or not single_sep_variant:
            collector.add_error("MMDF_UNBALANCED_DELIMITERS", msg_txt, path)
        else:
            collector.add_warning("MMDF_SINGLE_SEPARATOR_VARIANT", msg_txt, path)

    collector.add_check(
        "mmdf_delimiter_framing",
        strictly_paired or (not strict and single_sep_variant),
        f"Found {delim_count} MMDF delimiter lines for {total_msgs} message(s).",
    )
    return total_msgs, valid_msgs


def _validate_babyl_file(
    path: str,
    collector: _ValidationCollector,
    strict: bool = False,
    progress: Optional[CliProgressTracker] = None,
) -> Tuple[int, int]:
    lp = win_long_path(path)
    with open(lp, "rb") as f:
        head = f.read(64)
    has_header = head.startswith(b"BABYL OPTIONS:")
    if not has_header:
        collector.add_error("BABYL_MISSING_HEADER", "Babyl file does not start with 'BABYL OPTIONS:'.", path)
    collector.add_check("babyl_header_framing", has_header, "Verified BABYL OPTIONS header.")

    total_msgs = 0
    valid_msgs = 0
    with open(lp, "rb") as f:
        for rec in mail_formats.iter_babyl_stream(f, ["Inbox"], include_deleted=True):
            total_msgs += 1
            if validate_rfc5322_message(rec.raw_bytes, f"{path}#{total_msgs}", collector, strict=strict):
                valid_msgs += 1
            if progress is not None:
                progress.update(delta=1, bytes_delta=len(rec.raw_bytes), detail=f"errors: {collector.error_count:,}")
    return total_msgs, valid_msgs


def _validate_maildir(
    path: str,
    collector: _ValidationCollector,
    strict: bool = False,
    progress: Optional[CliProgressTracker] = None,
) -> Tuple[int, int]:
    """Validate Maildir / Maildir++ directory structure, flag filenames, and contained messages."""
    lp = win_long_path(path)
    has_cur = os.path.isdir(os.path.join(lp, "cur"))
    has_new = os.path.isdir(os.path.join(lp, "new"))
    has_tmp = os.path.isdir(os.path.join(lp, "tmp"))

    # Also support Maildir++ root containing nested Maildir folders
    maildir_roots = []
    for root, dirs, _ in os.walk(lp):
        dset = {d.lower() for d in dirs}
        if "cur" in dset or "new" in dset:
            maildir_roots.append((root, "cur" in dset, "new" in dset, "tmp" in dset))

    if not maildir_roots:
        collector.add_error("MAILDIR_MISSING_SUBDIRS", "No Maildir 'cur/' or 'new/' directories found.", path)
        collector.add_check("maildir_structure", False, "Missing cur/new subdirectories")
        return 0, 0

    missing_tmp = sum(1 for _, _, _, t in maildir_roots if not t)
    if missing_tmp > 0:
        msg_txt = f"{missing_tmp} Maildir folder(s) are missing a 'tmp/' directory."
        if strict:
            collector.add_error("MAILDIR_MISSING_TMP", msg_txt, path)
        else:
            collector.add_warning("MAILDIR_MISSING_TMP", msg_txt, path)

    collector.add_check(
        "maildir_structure",
        len(maildir_roots) > 0 and (not strict or missing_tmp == 0),
        f"Verified {len(maildir_roots)} Maildir folder(s) (root cur={has_cur}, new={has_new}, tmp={has_tmp}).",
    )

    total_msgs = 0
    valid_msgs = 0
    flag_errors = 0

    for root, _, _ , _ in maildir_roots:
        for sub in ("cur", "new"):
            sub_dir = os.path.join(root, sub)
            if not os.path.isdir(sub_dir):
                continue
            for fn in sorted(os.listdir(sub_dir)):
                if fn.startswith("."):
                    continue
                fpath = os.path.join(sub_dir, fn)
                if not os.path.isfile(fpath):
                    continue
                # Validate Maildir info suffix (:2,<flags>, ;2,<flags>, or !2,<flags> on Windows)
                for sep in (":2,", ";2,", "!2,"):
                    if sep in fn:
                        flags_str = fn.split(sep, 1)[1]
                        if not set(flags_str).issubset(MAILDIR_VALID_FLAGS):
                            flag_errors += 1
                            msg_txt = f"Non-standard Maildir flag characters in '{fn}'."
                            if strict:
                                collector.add_error("MAILDIR_INVALID_FLAG_CHAR", msg_txt, fpath)
                            else:
                                collector.add_warning("MAILDIR_INVALID_FLAG_CHAR", msg_txt, fpath)
                        elif strict and flags_str != "".join(sorted(flags_str)):
                            collector.add_warning("MAILDIR_UNSORTED_FLAGS", f"Maildir flags in '{fn}' are not ASCII-sorted.", fpath)
                        break
                total_msgs += 1
                with open(fpath, "rb") as f:
                    raw = f.read(MAX_ARCHIVE_ENTRY_BYTES + 1)
                if len(raw) > MAX_ARCHIVE_ENTRY_BYTES:
                    collector.add_error(
                        "MAILDIR_MSG_TOO_LARGE",
                        f"Maildir message exceeds safety size limit ({MAX_ARCHIVE_ENTRY_BYTES} bytes).",
                        fpath,
                    )
                    continue
                if validate_rfc5322_message(raw, fpath, collector, strict=strict):
                    valid_msgs += 1
                if progress is not None:
                    progress.update(delta=1, bytes_delta=len(raw), detail=f"errors: {collector.error_count:,}")

    collector.add_check(
        "maildir_flag_syntax",
        flag_errors == 0 or not strict,
        f"Checked {total_msgs} Maildir message filename(s) ({flag_errors} non-standard flag suffix(es)).",
    )
    return total_msgs, valid_msgs


def _validate_directory_tree(
    path: str,
    detected: str,
    collector: _ValidationCollector,
    strict: bool = False,
    progress: Optional[CliProgressTracker] = None,
) -> Tuple[int, int]:
    """Validate EML_TREE, APPLE_MBOX, MSG_TREE, MH, THUNDERBIRD, or generic MBOX directory trees."""
    lp = win_long_path(path)
    total_msgs = 0
    valid_msgs = 0

    if detected == "EML_TREE":
        eml_files = []
        for root, _, files in os.walk(lp):
            for fn in sorted(files):
                if fn.lower().endswith(".eml"):
                    eml_files.append(os.path.join(root, fn))
        if not eml_files:
            collector.add_error("EML_TREE_EMPTY", "No .eml files found in directory tree.", path)
            collector.add_check("eml_tree_structure", False, "0 .eml files found")
            return 0, 0
        for fpath in eml_files:
            total_msgs += 1
            with open(fpath, "rb") as f:
                raw = f.read(MAX_ARCHIVE_ENTRY_BYTES + 1)
            if len(raw) > MAX_ARCHIVE_ENTRY_BYTES:
                collector.add_error(
                    "EML_TOO_LARGE",
                    f".eml message exceeds safety size limit ({MAX_ARCHIVE_ENTRY_BYTES} bytes).",
                    fpath,
                )
                continue
            if validate_rfc5322_message(raw, fpath, collector, strict=strict):
                valid_msgs += 1
            if progress is not None:
                progress.update(delta=1, bytes_delta=len(raw), detail=f"errors: {collector.error_count:,}")
        collector.add_check("eml_tree_structure", valid_msgs == total_msgs, f"Validated {valid_msgs}/{total_msgs} .eml file(s).")
        return total_msgs, valid_msgs

    if detected == "APPLE_MBOX":
        emlx_files = []
        for root, _, files in os.walk(lp):
            for fn in sorted(files):
                if fn.lower().endswith((".emlx", ".partial.emlx")):
                    emlx_files.append(os.path.join(root, fn))
        if not emlx_files:
            collector.add_error("APPLE_MBOX_EMPTY", "No .emlx files found inside Apple Mail bundle.", path)
            collector.add_check("apple_mail_bundle", False, "0 .emlx files found")
            return 0, 0
        for fpath in emlx_files:
            t, v = _validate_emlx_file(fpath, collector, strict=strict)
            total_msgs += t
            valid_msgs += v
            if progress is not None and t:
                progress.update(delta=t, detail=f"errors: {collector.error_count:,}")
        collector.add_check("apple_mail_bundle", valid_msgs == total_msgs, f"Validated {valid_msgs}/{total_msgs} .emlx file(s).")
        return total_msgs, valid_msgs

    if detected == "MSG_TREE":
        msg_files = []
        for root, _, files in os.walk(lp):
            for fn in sorted(files):
                if fn.lower().endswith(".msg"):
                    msg_files.append(os.path.join(root, fn))
        for fpath in msg_files:
            t, v = _validate_msg_file(fpath, collector, strict=strict)
            total_msgs += t
            valid_msgs += v
            if progress is not None and t:
                progress.update(delta=t, detail=f"errors: {collector.error_count:,}")
        collector.add_check("msg_tree_structure", total_msgs > 0 and valid_msgs == total_msgs, f"Validated {valid_msgs}/{total_msgs} .msg file(s).")
        return total_msgs, valid_msgs

    if detected == "MBOX":
        mbox_files = []
        for root, _, files in os.walk(lp):
            for fn in sorted(files):
                if fn.lower().endswith((".mbox", ".mbx", ".mbox.gz", ".mbox.bz2", ".mbox.xz")):
                    mbox_files.append(os.path.join(root, fn))
        for fpath in mbox_files:
            t, v = _validate_mbox_file(fpath, collector, strict=strict, progress=progress)
            total_msgs += t
            valid_msgs += v
        return total_msgs, valid_msgs

    if detected == "MH":
        seq_checked = 0
        for root, _, files in os.walk(lp):
            if ".mh_sequences" in files:
                seq_path = os.path.join(root, ".mh_sequences")
                try:
                    mail_formats.parse_mh_sequences(seq_path)
                    seq_checked += 1
                except Exception as exc:
                    collector.add_error("MH_INVALID_SEQUENCES", f"Invalid .mh_sequences file: {exc}", seq_path)
            for fn in sorted(files):
                if fn.isdigit():
                    fpath = os.path.join(root, fn)
                    total_msgs += 1
                    with open(fpath, "rb") as f:
                        raw = f.read(MAX_ARCHIVE_ENTRY_BYTES + 1)
                    if len(raw) > MAX_ARCHIVE_ENTRY_BYTES:
                        collector.add_error(
                            "MH_MSG_TOO_LARGE",
                            f"MH message exceeds safety size limit ({MAX_ARCHIVE_ENTRY_BYTES} bytes).",
                            fpath,
                        )
                        continue
                    if validate_rfc5322_message(raw, fpath, collector, strict=strict):
                        valid_msgs += 1
                    if progress is not None:
                        progress.update(delta=1, bytes_delta=len(raw), detail=f"errors: {collector.error_count:,}")
        collector.add_check("mh_store_structure", total_msgs > 0, f"Validated {valid_msgs}/{total_msgs} MH message(s) ({seq_checked} .mh_sequences).")
        return total_msgs, valid_msgs

    # Thunderbird / generic directory fallback: walk via iter_mail_records
    for rec in iter_mail_records(path, include_deleted=True):
        total_msgs += 1
        if validate_rfc5322_message(rec.raw_bytes, f"{path}::{rec.source_name}", collector, strict=strict):
            valid_msgs += 1
        if progress is not None:
            progress.update(delta=1, bytes_delta=len(rec.raw_bytes), detail=f"errors: {collector.error_count:,}")
    collector.add_check("directory_messages", total_msgs > 0 and valid_msgs == total_msgs, f"Validated {valid_msgs}/{total_msgs} message(s).")
    return total_msgs, valid_msgs


def _validate_archive_file(
    path: str,
    detected: str,
    collector: _ValidationCollector,
    strict: bool = False,
    progress: Optional[CliProgressTracker] = None,
) -> Tuple[int, int]:
    """Validate ZIP or TAR container integrity and all contained mail records."""
    lp = win_long_path(path)
    if detected == "ZIP":
        try:
            with zipfile.ZipFile(lp, "r") as zf:
                bad = _verify_zip_integrity_bounded(zf)
                if bad is not None:
                    collector.add_error("ZIP_CRC_ERROR", f"ZIP CRC failure on member '{bad}'.", path)
                    collector.add_check("zip_container_integrity", False, f"Corrupt member: {bad}")
                    return 0, 0
                collector.add_check("zip_container_integrity", True, f"Verified ZIP CRC ({len(zf.namelist())} entries).")
        except ArchiveSizeLimitError as exc:
            collector.add_error("ARCHIVE_SIZE_LIMIT", str(exc), path)
            collector.add_check("zip_container_integrity", False, str(exc))
            return 0, 0
        except zipfile.BadZipFile as exc:
            collector.add_error("ZIP_CORRUPT", f"Invalid ZIP archive: {exc}", path)
            collector.add_check("zip_container_integrity", False, str(exc))
            return 0, 0
    elif detected == "TAR":
        close_handles: List[Any] = []
        try:
            comp = mail_formats._peek_tar_compression(lp)
            if comp in ("gz", "bz2", "xz"):
                decomp = (
                    gzip.open(lp, "rb")
                    if comp == "gz"
                    else bz2.open(lp, "rb")
                    if comp == "bz2"
                    else lzma.open(lp, "rb")
                )
                close_handles.append(decomp)
                bounded_tar = _BoundedStream(
                    decomp,
                    MAX_ARCHIVE_TOTAL_BYTES,
                    label=path,
                    limit_kind="archive total",
                )
                tf = tarfile.open(fileobj=bounded_tar, mode="r|")
            else:
                raw_tar = open(lp, "rb")
                close_handles.append(raw_tar)
                tf = tarfile.open(fileobj=raw_tar, mode="r|")
            close_handles.append(tf)
            member_count = 0
            for _member in tf:
                member_count += 1
            collector.add_check("tar_container_integrity", True, f"Verified TAR archive ({member_count} entries).")
        except ArchiveSizeLimitError as exc:
            collector.add_error("ARCHIVE_SIZE_LIMIT", str(exc), path)
            collector.add_check("tar_container_integrity", False, str(exc))
            return 0, 0
        except Exception as exc:
            collector.add_error("TAR_CORRUPT", f"Invalid or truncated TAR archive: {exc}", path)
            collector.add_check("tar_container_integrity", False, str(exc))
            return 0, 0
        finally:
            for handle in reversed(close_handles):
                try:
                    handle.close()
                except Exception:
                    pass

    total_msgs = 0
    valid_msgs = 0
    try:
        for rec in iter_mail_records(path, include_deleted=True):
            total_msgs += 1
            if validate_rfc5322_message(rec.raw_bytes, f"{path}::{rec.source_name}", collector, strict=strict):
                valid_msgs += 1
            if progress is not None:
                progress.update(delta=1, bytes_delta=len(rec.raw_bytes), detail=f"errors: {collector.error_count:,}")
    except ArchiveSizeLimitError as exc:
        collector.add_error("ARCHIVE_SIZE_LIMIT", str(exc), path)
    return total_msgs, valid_msgs


def _header_marked_deleted(raw: bytes) -> bool:
    """Deleted per the Status/X-Status/X-Mozilla-Status headers (mail2mail's skip policy, not its parsing)."""
    try:
        flags, _has = mail_formats.extract_flags_from_headers(raw)
        return bool(flags.get("is_deleted"))
    except Exception:
        return False


_INDEPENDENT_READER = "independent (Python standard library mailbox/email)"
_MAIL2MAIL_READER = "mail2mail readers"


def _stdlib_attachment_count(raw_bytes: bytes) -> int:
    """Attachment count using only the standard library email parser (no mail2mail code)."""
    msg = email.message_from_bytes(raw_bytes, policy=email.policy.compat32)
    count = 0
    for part in msg.walk():
        if part.is_multipart():
            continue
        disposition = (part.get("Content-Disposition") or "").split(";", 1)[0].strip().lower()
        if disposition == "attachment" or part.get_filename():
            count += 1
    return count


def _iter_independent_messages(path: str, include_deleted: bool = True) -> Optional[List[bytes]]:
    """
    Read every message in `path` with Python's standard library only, for formats it
    supports: an mbox file, a Maildir, a single .eml, or a folder tree holding only .eml
    files. Returns None for anything else (Outlook formats, archives, compressed or mixed
    sources), where reconciliation falls back to mail2mail's own readers.
    """
    try:
        if os.path.isfile(path):
            low = path.lower()
            if low.endswith(".eml"):
                with open(path, "rb") as f:
                    return [f.read()]
            with open(path, "rb") as f:
                head = f.read(5)
            if low.endswith((".mbox", ".mbx")) or head == b"From ":
                box = mailbox.mbox(path, create=False)
                try:
                    msgs = [box.get_bytes(key) for key in box.keys()]
                finally:
                    box.close()
                return msgs if include_deleted else [m for m in msgs if not _header_marked_deleted(m)]
            return None
        if os.path.isdir(path):
            if all(os.path.isdir(os.path.join(path, d)) for d in ("cur", "new", "tmp")):
                box = mailbox.Maildir(path, factory=None, create=False)
                _set_maildir_info_separator(box, path)
                messages: List[bytes] = []
                folders = [box]
                for sub in box.list_folders():
                    folder = box.get_folder(sub)
                    _set_maildir_info_separator(folder, os.path.join(path, "." + sub))
                    folders.append(folder)
                for b in folders:
                    for key in b.keys():
                        if not include_deleted and "T" in b.get_message(key).get_flags():
                            continue  # Maildir "trashed" flag
                        messages.append(b.get_bytes(key))
                return messages
            emls: List[str] = []
            for root, dirs, files in os.walk(path):
                dirs[:] = [d for d in dirs if not d.startswith(".") and d != "_unwritten_messages"]
                for name in files:
                    if name.startswith("."):
                        continue
                    if not name.lower().endswith(".eml"):
                        return None  # mixed folder: leave it to mail2mail's readers
                    emls.append(os.path.join(root, name))
            out = []
            for p in sorted(emls):
                with open(p, "rb") as f:
                    out.append(f.read())
            return out
    except Exception:
        return None
    return None


def _extract_message_fingerprint(raw_bytes: bytes, independent: bool = False) -> Dict[str, Any]:
    """Extract normalized identity and header metadata for source-vs-target reconciliation."""
    hdr_parser = email.parser.BytesHeaderParser(policy=email.policy.default)
    try:
        msg = hdr_parser.parsebytes(raw_bytes)
    except Exception:
        msg = hdr_parser.parsebytes(b"")
    mid = safe_get_header(msg, "Message-ID", "").strip()
    subj = safe_get_header(msg, "Subject", "").strip()
    frm = safe_get_header(msg, "From", "").strip()
    dt_raw = safe_get_header(msg, "Date", "").strip()
    att_count = _stdlib_attachment_count(raw_bytes) if independent else count_message_attachments(raw_bytes)
    if mid:
        key = f"mid:{mid}"
    else:
        sig = f"{frm}|{subj}|{dt_raw}".encode("utf-8", errors="replace")
        key = f"hdr:{hashlib.sha256(sig).hexdigest()[:24]}"
    return {
        "key": key,
        "message_id": mid,
        "subject": subj,
        "from": frm,
        "date": dt_raw,
        "attachment_count": att_count,
    }


def _reconcile_with_source(
    source_path: str,
    target_path: str,
    collector: _ValidationCollector,
    include_deleted: bool = False,
    progress: Optional[CliProgressTracker] = None,
) -> Dict[str, Any]:
    """Compare source mailbox messages against converted target mailbox for completeness and header/attachment fidelity."""
    src_map: Dict[str, List[Dict[str, Any]]] = {}
    tgt_map: Dict[str, List[Dict[str, Any]]] = {}
    src_total = 0
    tgt_total = 0
    unreadable: List[str] = []

    # Prefer an independent reader on BOTH sides, so a bug in mail2mail's readers cannot
    # hide the same loss in the source and the converted copy. Mixing readers would
    # compare differently-normalised messages, so it is both sides or neither.
    src_independent = _iter_independent_messages(source_path, include_deleted=include_deleted)
    tgt_independent = (
        _iter_independent_messages(target_path, include_deleted=include_deleted) if src_independent is not None else None
    )
    independent = src_independent is not None and tgt_independent is not None
    reader = _INDEPENDENT_READER if independent else _MAIL2MAIL_READER

    if independent:
        source_messages = src_independent
    else:
        source_messages = []
        # include_errors: source items the readers could not read must count as not
        # converted, not vanish from the comparison.
        for rec in iter_mail_records(source_path, include_deleted=include_deleted, include_errors=True):
            if rec.error:
                unreadable.append(f"{rec.source_name}: {rec.error}")
                continue
            source_messages.append(rec.raw_bytes)
    for raw in source_messages:
        src_total += 1
        fp = _extract_message_fingerprint(raw, independent=independent)
        src_map.setdefault(fp["key"], []).append(fp)
        if progress is not None:
            progress.update(delta=1, bytes_delta=len(raw), detail=f"source: {src_total:,}")

    target_messages = tgt_independent if independent else (
        rec.raw_bytes for rec in iter_mail_records(target_path, include_deleted=include_deleted)
    )
    for raw in target_messages:
        tgt_total += 1
        fp = _extract_message_fingerprint(raw, independent=independent)
        tgt_map.setdefault(fp["key"], []).append(fp)
        if progress is not None:
            progress.update(delta=1, bytes_delta=len(raw), detail=f"source: {src_total:,} target: {tgt_total:,}")

    missing_keys = [k for k in src_map if k not in tgt_map]
    extra_keys = [k for k in tgt_map if k not in src_map]
    matched_keys = [k for k in src_map if k in tgt_map]

    header_mismatches = 0
    attachment_mismatches = 0
    for k in matched_keys:
        s_fp = src_map[k][0]
        t_fp = tgt_map[k][0]
        if s_fp["subject"] != t_fp["subject"]:
            header_mismatches += 1
            collector.add_warning(
                "RECONCILE_SUBJECT_MISMATCH",
                f"Subject drift for {k}: source={s_fp['subject']!r} vs target={t_fp['subject']!r}",
                target_path,
            )
        if s_fp["attachment_count"] != t_fp["attachment_count"]:
            attachment_mismatches += 1
            collector.add_error(
                "RECONCILE_ATTACHMENT_COUNT_MISMATCH",
                f"Attachment count mismatch for {k}: source={s_fp['attachment_count']} vs target={t_fp['attachment_count']}",
                target_path,
            )

    fewer_copies = {
        k: (len(src_map[k]), len(tgt_map[k])) for k in matched_keys if len(src_map[k]) > len(tgt_map[k])
    }
    if fewer_copies:
        k0, (s_n, t_n) = next(iter(fewer_copies.items()))
        collector.add_warning(
            "RECONCILE_FEWER_COPIES",
            f"{len(fewer_copies)} message identity(ies) have fewer copies in the converted mailbox than in the "
            f"source (e.g. {k0}: source={s_n}, target={t_n}). Expected if deduplication removed them; otherwise "
            f"messages sharing a Message-ID (or sender, subject and date) were lost.",
            target_path,
        )
    if unreadable:
        collector.add_error(
            "RECONCILE_SOURCE_UNREADABLE",
            f"{len(unreadable)} source item(s) could not be read, so they cannot be in the converted mailbox "
            f"(e.g. {unreadable[0]}).",
            source_path,
        )

    if missing_keys:
        sample = ", ".join(missing_keys[:5])
        collector.add_error(
            "RECONCILE_MISSING_MESSAGES",
            f"{len(missing_keys)} source message(s) missing from converted mailbox (e.g. {sample}).",
            target_path,
        )
    if extra_keys:
        collector.add_warning(
            "RECONCILE_EXTRA_MESSAGES",
            f"{len(extra_keys)} unexpected extra message(s) present in converted mailbox.",
            target_path,
        )

    passed = (len(missing_keys) == 0) and (attachment_mismatches == 0) and not unreadable
    collector.add_check(
        "source_reconciliation",
        passed,
        f"Matched {len(matched_keys)}/{len(src_map)} unique message(s) using {reader} (source={src_total}, target={tgt_total}, "
        f"missing={len(missing_keys)}, unreadable_source={len(unreadable)}, "
        f"fewer_copies={len(fewer_copies)}, attachment_mismatches={attachment_mismatches}).",
    )

    return {
        "source_path": os.path.normpath(source_path),
        "source_message_count": src_total,
        "target_message_count": tgt_total,
        "matched_unique_messages": len(matched_keys),
        "missing_count": len(missing_keys),
        "missing_sample": missing_keys[:10],
        "reader": reader,
        "unreadable_source_count": len(unreadable),
        "unreadable_source_sample": unreadable[:10],
        "fewer_copies_count": len(fewer_copies),
        "extra_count": len(extra_keys),
        "header_mismatches": header_mismatches,
        "attachment_mismatches": attachment_mismatches,
        "passed": passed,
    }


def _normalize_expected_format(fmt: Optional[str]) -> Optional[str]:
    if not fmt:
        return None
    f = fmt.strip().upper().lstrip(".")
    aliases = {
        "MBOXRD": "MBOX",
        "MBOXO": "MBOX",
        "MBX": "MBOX",
        "MBOX.GZ": "MBOX",
        "MBOX.BZ2": "MBOX",
        "MBOX.XZ": "MBOX",
        "EML_DIR": "EML_TREE",
        "MAILDIR++": "MAILDIR",
        "JSON": "JMAP",
    }
    return aliases.get(f, f)


def validate_mailbox(
    path: str,
    expected_format: Optional[str] = None,
    source_path: Optional[str] = None,
    strict: bool = False,
    max_issues: int = 200,
    include_deleted: bool = False,
    show_progress: bool = False,
) -> Dict[str, Any]:
    """
    Validate a mailbox file or directory against its format specification and
    optionally reconcile message/attachment integrity against an original source.
    """
    t_start = time.monotonic()
    norm_path = os.path.normpath(path)
    lp = win_long_path(norm_path)
    if not os.path.exists(lp):
        raise FileNotFoundError(f"Path does not exist: {path}")

    collector = _ValidationCollector(max_issues=max_issues)
    detected = _detect_format(norm_path)
    expected = _normalize_expected_format(expected_format)

    # Check expected format compatibility
    if expected:
        compatible = (
            detected == expected
            or (expected == "EML" and detected == "EML_TREE")
            or (expected == "EML_TREE" and detected == "EML")
            or (expected == "MSG" and detected == "MSG_TREE")
            or (expected == "EMLX" and detected == "APPLE_MBOX")
        )
        collector.add_check(
            "expected_format_match",
            compatible,
            f"Detected format '{detected}' against expected '{expected}'.",
        )
        if not compatible:
            collector.add_error(
                "FORMAT_MISMATCH",
                f"Detected format '{detected}' does not match expected format '{expected}'.",
                norm_path,
            )

    # Compute total size
    total_bytes = 0
    if os.path.isfile(lp):
        total_bytes = os.path.getsize(lp)
    else:
        for root, _, files in os.walk(lp):
            for fn in files:
                try:
                    total_bytes += os.path.getsize(os.path.join(root, fn))
                except OSError:
                    pass

    workload = estimate_workload(norm_path)
    progress = CliProgressTracker(
        label="validate",
        unit="msg",
        total=workload.total_items,
        total_bytes=(workload.total_bytes if not workload.is_compressed else None),
        stream=sys.stderr,
        enabled=show_progress,
        update_every=250,
        operation_key="validate",
    )

    total_msgs = 0
    valid_msgs = 0
    try:
        # Dispatch format-specific structural validation
        if os.path.isdir(lp):
            if detected == "MAILDIR":
                total_msgs, valid_msgs = _validate_maildir(norm_path, collector, strict=strict, progress=progress)
            else:
                total_msgs, valid_msgs = _validate_directory_tree(norm_path, detected, collector, strict=strict, progress=progress)
        else:
            if detected == "MBOX":
                total_msgs, valid_msgs = _validate_mbox_file(norm_path, collector, strict=strict, progress=progress)
            elif detected == "EML":
                with open(lp, "rb") as f:
                    raw = f.read()
                ok = validate_rfc5322_message(raw, norm_path, collector, strict=strict)
                total_msgs, valid_msgs = 1, (1 if ok else 0)
                progress.update(delta=1, bytes_delta=len(raw), detail=f"errors: {collector.error_count:,}")
                collector.add_check("rfc5322_structure", ok, "Validated standalone RFC 5322 .eml message.")
            elif detected == "PST":
                total_msgs, valid_msgs = _validate_pst_file(norm_path, collector, strict=strict, progress=progress)
            elif detected == "MSG":
                total_msgs, valid_msgs = _validate_msg_file(norm_path, collector, strict=strict)
                if total_msgs:
                    progress.update(delta=total_msgs, bytes_delta=total_bytes, detail=f"errors: {collector.error_count:,}")
            elif detected == "OLM":
                total_msgs, valid_msgs = _validate_olm_file(norm_path, collector, strict=strict, progress=progress)
            elif detected == "EMLX":
                total_msgs, valid_msgs = _validate_emlx_file(norm_path, collector, strict=strict)
                if total_msgs:
                    progress.update(delta=total_msgs, bytes_delta=total_bytes, detail=f"errors: {collector.error_count:,}")
                collector.add_check("emlx_structure", valid_msgs == total_msgs, "Validated Apple Mail .emlx framing and plist.")
            elif detected == "JMAP":
                total_msgs, valid_msgs = _validate_jmap_file(norm_path, collector, strict=strict, progress=progress)
            elif detected == "MMDF":
                total_msgs, valid_msgs = _validate_mmdf_file(norm_path, collector, strict=strict, progress=progress)
            elif detected == "BABYL":
                total_msgs, valid_msgs = _validate_babyl_file(norm_path, collector, strict=strict, progress=progress)
            elif detected in ("ZIP", "TAR"):
                total_msgs, valid_msgs = _validate_archive_file(norm_path, detected, collector, strict=strict, progress=progress)
            else:
                with open(lp, "rb") as f:
                    raw = f.read()
                ok = validate_rfc5322_message(raw, norm_path, collector, strict=strict)
                total_msgs, valid_msgs = 1, (1 if ok else 0)
                progress.update(delta=1, bytes_delta=len(raw), detail=f"errors: {collector.error_count:,}")
                collector.add_check("rfc5322_structure", ok, f"Validated {detected} message payload.")
    finally:
        progress.finish(
            status="Done",
            detail=f"valid: {valid_msgs:,}/{total_msgs:,} errors: {collector.error_count:,}",
        )

    reconciliation: Optional[Dict[str, Any]] = None
    if source_path:
        norm_src = os.path.normpath(source_path)
        if not os.path.exists(win_long_path(norm_src)):
            raise FileNotFoundError(f"Source path does not exist: {source_path}")
        if detected == "PST" and sys.platform != "win32":
            collector.add_warning(
                "PST_RECONCILE_SKIPPED_NON_WINDOWS",
                "Deep message reconciliation against .pst requires Outlook MAPI on Windows; binary header checks completed.",
                norm_path,
            )
            reconciliation = {
                "source_path": norm_src,
                "skipped": True,
                "reason": "PST message extraction requires Outlook MAPI on Windows",
            }
        else:
            src_work = estimate_workload(norm_src)
            est_rec_total = (
                (src_work.total_items + total_msgs)
                if src_work.total_items is not None
                else None
            )
            rec_progress = CliProgressTracker(
                label="reconcile",
                unit="msg",
                total=est_rec_total,
                stream=sys.stderr,
                enabled=show_progress,
                update_every=250,
                operation_key="reconcile",
            )
            try:
                reconciliation = _reconcile_with_source(
                    norm_src,
                    norm_path,
                    collector,
                    include_deleted=include_deleted,
                    progress=rec_progress,
                )
            finally:
                rec_progress.finish(
                    status="Done",
                    detail=(
                        f"matched: {reconciliation['matched_unique_messages']:,} missing: {reconciliation['missing_count']:,}"
                        if reconciliation and not reconciliation.get("skipped")
                        else ""
                    ),
                )

    elapsed = max(time.monotonic() - t_start, 1e-6)
    msg_rate = round(total_msgs / elapsed, 2) if total_msgs else 0.0

    is_valid = collector.error_count == 0
    if is_valid and collector.warning_count == 0:
        status = "valid"
    elif is_valid:
        status = "valid_with_warnings"
    else:
        status = "invalid"

    result: Dict[str, Any] = {
        "status": status,
        "valid": is_valid,
        "path": norm_path,
        "detected_format": detected,
        "expected_format": expected,
        "specification": FORMAT_SPECS.get(detected, "RFC 5322 / MIME"),
        "strict": bool(strict),
        "summary": {
            "total_messages": total_msgs,
            "valid_messages": valid_msgs,
            "error_count": collector.error_count,
            "warning_count": collector.warning_count,
            "total_bytes": total_bytes,
            "truncated_issues": collector.truncated_issues,
            "duration_sec": round(elapsed, 3),
            "messages_per_sec": msg_rate,
        },
        "checks": collector.checks,
        "issues": collector.issues,
    }
    if reconciliation is not None:
        result["reconciliation"] = reconciliation
    return result


def format_validation_report(report: Dict[str, Any]) -> str:
    """Format a validation report dictionary into a clear human-readable CLI summary."""
    dur = report["summary"].get("duration_sec")
    rate = report["summary"].get("messages_per_sec")
    lines = [
        "=" * 70,
        "                   MAILBOX VALIDATION REPORT",
        "=" * 70,
        f"Target:        {report['path']}",
        f"Format:        {report['detected_format']}"
        + (f" (expected: {report['expected_format']})" if report.get("expected_format") else ""),
        f"Specification: {report['specification']}",
        f"Strict Mode:   {'ON' if report['strict'] else 'OFF'}",
        f"Result:        {report['status'].upper()}",
        "-" * 70,
        "Summary:",
        f"  Messages Checked: {report['summary']['total_messages']:,}",
        f"  Valid Messages:   {report['summary']['valid_messages']:,}",
        f"  Errors:           {report['summary']['error_count']:,}",
        f"  Warnings:         {report['summary']['warning_count']:,}",
        f"  Total Bytes:      {report['summary']['total_bytes']:,}",
    ]
    if isinstance(dur, (int, float)):
        rate_str = f" | Speed: {rate:.1f} msg/s" if isinstance(rate, (int, float)) and rate > 0 else ""
        lines.append(f"  Duration:         {format_duration(dur)} ({dur:.2f}s){rate_str}")
    if report.get("checks"):
        lines.append("-" * 70)
        lines.append("Specification Checks:")
        for chk in report["checks"]:
            mark = "PASS" if chk["passed"] else "FAIL"
            lines.append(f"  [{mark}] {chk['check']}: {chk['details']}")

    if report.get("reconciliation"):
        rec = report["reconciliation"]
        lines.append("-" * 70)
        lines.append("Post-Conversion Reconciliation:")
        if rec.get("skipped"):
            lines.append(f"  [SKIP] {rec.get('reason')}")
        else:
            lines.append(
                f"  Source={rec['source_message_count']:,} | Target={rec['target_message_count']:,} | "
                f"Matched={rec['matched_unique_messages']:,} | Missing={rec['missing_count']:,} | "
                f"Extra={rec['extra_count']:,} | Attachment Mismatches={rec['attachment_mismatches']:,}"
            )

    if report.get("issues"):
        lines.append("-" * 70)
        lines.append("Issues:")
        for iss in report["issues"]:
            loc = f" ({iss['location']})" if iss.get("location") else ""
            lines.append(f"  [{iss['severity'].upper()}] {iss['code']}{loc}: {iss['message']}")
        if report["summary"].get("truncated_issues", 0) > 0:
            lines.append(f"  ... ({report['summary']['truncated_issues']} additional issue(s) omitted)")

    lines.append("=" * 70)
    return "\n".join(lines)


def build_arg_parser(prog: Optional[str] = None) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog=prog or "mail2mail_validate",
        description="Validate generated or existing mailbox files against original format specifications (RFC 4155, RFC 5322, MIME, MS-PST, MS-CFB/OXMSG, OLM, Maildir, EMLX, JMAP).",
    )
    ap.add_argument("path", help="Path to generated mailbox file or directory to validate")
    ap.add_argument(
        "--expected-format",
        dest="expected_format",
        help="Optional expected format (e.g. mbox, eml, eml_tree, pst, msg, olm, maildir, emlx, jmap)",
    )
    ap.add_argument(
        "--source",
        dest="source_path",
        help="Optional original source mailbox path to reconcile message counts, headers, and attachments",
    )
    ap.add_argument("--strict", action="store_true", help="Enable strict RFC compliance checks (e.g. mandatory From/Date headers, strict ctime envelopes)")
    ap.add_argument("--include-deleted", action="store_true", help="Include deleted/expunged messages during source reconciliation")
    ap.add_argument("--max-issues", type=int, default=200, help="Maximum number of individual issues to list (default: 200)")
    ap.add_argument("--json", dest="as_json", action="store_true", help="Print structured JSON validation report")
    ap.add_argument("--no-progress", action="store_true", help="Disable live CLI progress bar and ETA output on stderr")
    ap.add_argument("-q", "--quiet", action="store_true", help="Suppress live progress output")
    return ap


def main(argv: Optional[List[str]] = None, prog: Optional[str] = None) -> None:
    ap = build_arg_parser(prog=prog)
    args = ap.parse_args(argv)
    try:
        report = validate_mailbox(
            path=args.path,
            expected_format=args.expected_format,
            source_path=args.source_path,
            strict=args.strict,
            max_issues=args.max_issues,
            include_deleted=args.include_deleted,
            show_progress=(not args.as_json and not args.quiet and not args.no_progress),
        )
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(2)
    except Exception as exc:
        print(f"Validation failed: {exc}", file=sys.stderr)
        sys.exit(2)

    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_validation_report(report))

    if not report["valid"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
