#!/usr/bin/env python3
"""
mail2eml.py — Universal Mail/Mailbox -> EML Exporter (part of mail2mail)

Converts any supported email or mailbox format (MBOX, Thunderbird ImapMail/Mail,
Maildir/Maildir++, Apple Mail .emlx/.mbox, Outlook .msg, Outlook for Mac .olm,
Outlook .pst, MH, MMDF, Babyl, EML, and compressed .gz/.bz2/.xz/.zip/.tar* archives)
into standard .eml files with:
  - Flexible directory layouts: --layout {folder,year,month,flat}
  - Filename styles: --naming {subject,index}
  - Date range filtering: --start-year / --end-year
  - Per-directory file count & byte limits: --max-per-dir / --max-dir-bytes
  - Normalized status headers (Status, X-Status, X-Message-Flag, X-Mozilla-Status)
  - Deleted/expunged message filtering (override with --include-deleted)

Cross-platform (Windows, macOS, Linux); uses only the Python standard library
(except when reading an Outlook .pst source on Windows, which uses pywin32).
"""

from __future__ import annotations

import argparse
import email.parser
import hashlib
import os
import sys
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Set, Tuple

from mail_formats import (
    MSG_FLAG_EXPUNGED,
    MSG_FLAG_FORWARDED,
    MSG_FLAG_MARKED,
    MSG_FLAG_READ,
    MSG_FLAG_REPLIED,
    WINDOWS_RESERVED_NAMES,
    count_message_attachments,
    decode_imap_utf7,
    decode_modified_utf7,
    extract_best_datetime,
    extract_message_flags,
    iter_mail_records,
    normalize_eml_bytes_with_flags,
    pick_year_month,
    safe_get_all_headers,
    safe_get_header,
    sanitize_name,
    update_status_headers,
    win_long_path,
)
from mail_audit import EXIT_PARTIAL, AuditLogger, AuditRecord, compare_message_content, compute_sha256, perform_dry_run
from mail_filter import DateFilter, FolderFilter, MigrationState, parse_size_bytes
from mail_progress import CliProgressTracker, ThroughputHistoryStore, estimate_workload
from mail_shutdown import ShutdownController

_HEADER_PARSER = email.parser.BytesHeaderParser()


# ----------------------- EML Filename & Limit Helpers -----------------------

def ensure_dir(path: str) -> str:
    os.makedirs(win_long_path(path), exist_ok=True)
    return path


def unique_eml_name(idx: int, msg) -> str:
    """Create a unique .eml filename using Subject + SHA-1(Message-ID + index + time)."""
    mid = safe_get_header(msg, "Message-ID", "").encode("utf-8", errors="ignore")
    h = hashlib.sha1(mid + str(idx).encode() + str(time.time_ns()).encode()).hexdigest()[:12]
    subj = sanitize_name(safe_get_header(msg, "Subject", "no_subject") or "no_subject", default="no_subject", max_len=100)
    return f"{subj}__{h}.eml"


def fits_limits(count_in_dir: int, bytes_in_dir: int, incoming_size: int, max_per_dir: int, max_dir_bytes: int) -> bool:
    if max_per_dir and count_in_dir >= max_per_dir:
        return False
    if max_dir_bytes and bytes_in_dir > 0 and (bytes_in_dir + incoming_size > max_dir_bytes):
        return False
    return True


def _existing_eml_digests(dest_folder: str) -> Dict[str, List[str]]:
    """Map SHA-256 of each .eml file already in dest_folder to the paths holding those bytes.

    Used so that running the same conversion again (or resuming one) skips messages
    whose exact output is already on disk instead of writing a second copy (ROADMAP R3c).
    A list per digest keeps identical messages that occur several times in the source:
    each existing copy accounts for one occurrence.
    """
    digests: Dict[str, List[str]] = {}
    try:
        names = sorted(os.listdir(win_long_path(dest_folder)))
    except OSError:
        return digests
    for fn in names:
        if not fn.lower().endswith(".eml"):
            continue
        path = os.path.join(dest_folder, fn)
        try:
            h = hashlib.sha256()
            with open(win_long_path(path), "rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    h.update(chunk)
            digest = h.hexdigest()
        except OSError as exc:
            sys.stderr.write(f"[WARN] Skipping unreadable existing .eml '{path}' during dedup scan: {exc}\n")
            continue
        digests.setdefault(digest, []).append(path)
    return digests


def _next_eml_index(dest_folder: str) -> int:
    """Return the highest existing numeric .eml index in dest_folder so collisions append cleanly."""
    max_idx = 0
    try:
        for fn in os.listdir(win_long_path(dest_folder)):
            if fn.lower().endswith(".eml"):
                stem = os.path.splitext(fn)[0]
                if stem.isdigit():
                    max_idx = max(max_idx, int(stem))
    except OSError:
        pass
    return max_idx


# ----------------------- Core Multi-Format -> EML Exporter -----------------------

def export_to_eml(
    src_path: str,
    out_root: str,
    layout: str = "folder",
    naming: str = "subject",
    start_year: Optional[int] = None,
    end_year: Optional[int] = None,
    since: Optional[Any] = None,
    until: Optional[Any] = None,
    include_folders: Optional[List[str]] = None,
    exclude_folders: Optional[List[str]] = None,
    state_file: Optional[str] = None,
    max_per_dir: int = 0,
    max_dir_gb: float = 0.0,
    include_deleted: bool = False,
    normalize_headers: bool = True,
    progress_every: int = 1000,
    logger: Optional[AuditLogger] = None,
    dedup: str = "none",
    resume: Optional[Any] = None,
    parse_gmail: bool = True,
    shutdown: Optional[ShutdownController] = None,
    show_progress: bool = True,
    eta_history_path: Optional[str] = None,
    use_eta_history: bool = True,
) -> Tuple[int, int, Dict[str, int], Dict[str, int]]:
    """
    Export messages from any supported format into .eml files.
    Returns (exported_count, skipped_count, dir_counts, dir_bytes).
    """
    ensure_dir(out_root)
    max_dir_bytes = int(max_dir_gb * (1024**3)) if max_dir_gb and max_dir_gb > 0 else 0

    controller = shutdown or ShutdownController.get_active()
    date_filter = DateFilter(since=since, until=until, start_year=start_year, end_year=end_year)
    folder_filter = FolderFilter(include_patterns=include_folders, exclude_patterns=exclude_folders)
    state = MigrationState(state_file) if state_file else None

    dir_counts: Dict[str, int] = {}
    dir_bytes: Dict[str, int] = {}
    active_part: Dict[str, int] = {}
    folder_indices: Dict[str, int] = {}
    existing_by_dir: Dict[str, Dict[str, List[str]]] = {}

    seen_keys: Set[str] = set()
    seen_mid_signatures: Dict[str, Tuple[str, str, str]] = {}
    skipped_duplicate = 0
    skipped_folder = 0
    skipped_state = 0

    if resume:
        resume_source = resume if isinstance(resume, str) and os.path.isfile(resume) else (logger.audit_log_path if logger else None)
        if resume_source and os.path.isfile(win_long_path(resume_source)):
            existing = AuditLogger.load_completed_keys(resume_source)
            seen_keys.update(existing)
            if logger:
                logger.info(f"[*] Resuming: loaded {len(existing):,} previously completed message signatures from {resume_source}")
        elif resume is not True and logger:
            logger.warn(f"Resume source manifest not found: {resume}")

    exported = 0
    skipped = 0
    skipped_date = 0
    skipped_deleted = 0
    failed = 0
    degraded = 0
    total_bytes = 0
    started = time.time()
    i = 0

    workload = estimate_workload(src_path)
    progress_enabled = bool(show_progress and (not logger or not logger.quiet) and progress_every != 0)
    history_store = ThroughputHistoryStore.default(
        override_path=eta_history_path,
        enabled=use_eta_history,
    )
    progress = CliProgressTracker(
        label="mail2eml",
        unit="msg",
        total=workload.total_items,
        total_bytes=(workload.total_bytes if not workload.is_compressed else None),
        enabled=progress_enabled,
        update_every=progress_every if progress_every and progress_every > 0 else 1000,
        operation_key="eml",
        history_store=history_store,
    )
    if progress_enabled:
        progress.render_initial_estimate(detail="starting...")

    has_pending_progress = False
    pending_progress_bytes = 0

    try:
        for i, rec in enumerate(iter_mail_records(src_path, include_deleted=True, parse_gmail=parse_gmail, include_errors=True), 1):
            if has_pending_progress:
                progress.update(
                    delta=1,
                    bytes_delta=pending_progress_bytes,
                    detail=f"exported: {exported:,} skipped: {skipped:,}",
                )
                has_pending_progress = False
            if controller and controller.is_interrupted:
                progress.clear_line()
                if logger:
                    logger.warn(f"Graceful stop initiated: {controller.interruption_reason}")
                break
            if controller:
                controller.check_pause()

            raw = rec.raw_bytes
            raw_len = len(raw)
            pending_progress_bytes = raw_len
            has_pending_progress = True
            folder_display = os.sep.join(rec.folder_parts) if rec.folder_parts else "Root"
            if rec.error:
                failed += 1
                if logger:
                    logger.error(f"Could not read {rec.source_name}: {rec.error}")
                    logger.record_failure(
                        source_file=rec.source_name,
                        source_folder=folder_display,
                        message_id="",
                        subject="",
                        error_type="SourceReadError",
                        error_details=rec.error,
                    )
                continue

            # 1. Folder Inclusion / Exclusion Rule Filtering
            if not folder_filter.matches(rec.folder_parts):
                skipped += 1
                skipped_folder += 1
                if logger and logger.audit_log_path:
                    logger.record_message(AuditRecord(
                        timestamp=datetime.now(timezone.utc).isoformat(),
                        status="SKIPPED_FOLDER",
                        source_file=rec.source_name,
                        source_folder=folder_display,
                        target_location="",
                        message_id="",
                        subject="",
                        date="",
                        sender="",
                        recipients="",
                        size_bytes=len(raw),
                        attachment_count=0,
                        notes=f"Filtered by folder rule ({folder_filter.describe()})",
                    ))
                continue

            msg = _HEADER_PARSER.parsebytes(raw)
            _, _, _, _, is_expunged = extract_message_flags(msg)

            mid = safe_get_header(msg, "Message-ID", "").strip()
            subj_val = safe_get_header(msg, "Subject", "(no subject)").strip()
            date_val = safe_get_header(msg, "Date", "").strip()

            # 2. Incremental Migration State Cache Check
            if state and state.is_active:
                sha_check = compute_sha256(raw) if not mid else ""
                if state.is_completed(mid, sha_check):
                    skipped += 1
                    skipped_state += 1
                    if logger and logger.audit_log_path:
                        logger.record_message(AuditRecord(
                            timestamp=datetime.now(timezone.utc).isoformat(),
                            status="SKIPPED_STATE_CACHE",
                            source_file=rec.source_name,
                            source_folder=folder_display,
                            target_location="",
                            message_id=mid,
                            subject=subj_val,
                            date=date_val,
                            sender=safe_get_header(msg, "From", ""),
                            recipients="; ".join(safe_get_all_headers(msg, "To")),
                            size_bytes=len(raw),
                            attachment_count=0,
                            notes="Previously migrated in delta state cache",
                        ))
                    continue

            is_dup = False
            dup_key = None
            sha = ""

            if dedup != "none" or resume:
                sha = compute_sha256(raw) if (dedup in ("sha256", "auto") or not mid or resume) else ""
                if dedup == "message-id":
                    dup_key = f"mid:{mid}" if mid else None
                    if dup_key and dup_key in seen_keys:
                        is_dup = True
                elif dedup == "sha256":
                    dup_key = f"sha256:{sha}" if sha else None
                    if dup_key and dup_key in seen_keys:
                        is_dup = True
                else:  # auto or resume
                    if resume and mid and f"mid:{mid}" in seen_keys:
                        is_dup = True
                        dup_key = f"mid:{mid}"
                    elif resume and sha and f"sha256:{sha}" in seen_keys:
                        is_dup = True
                        dup_key = f"sha256:{sha}"
                    elif dedup == "auto":
                        if mid and mid in seen_mid_signatures:
                            prev_sha, prev_subj, prev_date = seen_mid_signatures[mid]
                            if sha == prev_sha or (prev_date and prev_date == date_val) or (prev_subj and prev_subj == subj_val):
                                is_dup = True
                                dup_key = f"mid:{mid}"
                            # else: distinct message colliding on Message-ID, preserve it!
                        elif sha and f"sha256:{sha}" in seen_keys:
                            is_dup = True
                            dup_key = f"sha256:{sha}"
                        else:
                            dup_key = f"mid:{mid}" if mid else (f"sha256:{sha}" if sha else None)

            if is_dup:
                skipped += 1
                skipped_duplicate += 1
                if logger and logger.audit_log_path:
                    logger.record_message(AuditRecord(
                        timestamp=datetime.now(timezone.utc).isoformat(),
                        status="SKIPPED_DUPLICATE",
                        source_file=rec.source_name,
                        source_folder=folder_display,
                        target_location="",
                        message_id=mid,
                        subject=safe_get_header(msg, "Subject", "(no subject)"),
                        date=safe_get_header(msg, "Date", ""),
                        sender=safe_get_header(msg, "From", ""),
                        recipients="; ".join(safe_get_all_headers(msg, "To")),
                        size_bytes=len(raw),
                        attachment_count=0,
                        notes="Skipped duplicate message (dedup/resume)",
                    ))
                continue

            if dup_key:
                seen_keys.add(dup_key)
                if mid:
                    seen_mid_signatures[mid] = (sha, subj_val, date_val)
                    if dedup in ("sha256", "auto") or resume:
                        sha = compute_sha256(raw) if not sha else sha
                        seen_keys.add(f"mid:{mid}")
                        seen_keys.add(f"sha256:{sha}")

            rec_flags_deleted = bool(rec.flags and rec.flags.get("is_deleted"))
            if not include_deleted and (rec.is_deleted or rec_flags_deleted or is_expunged):
                skipped += 1
                skipped_deleted += 1
                if logger and logger.audit_log_path:
                    logger.record_message(AuditRecord(
                        timestamp=datetime.now(timezone.utc).isoformat(),
                        status="SKIPPED_DELETED",
                        source_file=rec.source_name,
                        source_folder=folder_display,
                        target_location="",
                        message_id=safe_get_header(msg, "Message-ID", ""),
                        subject=safe_get_header(msg, "Subject", "(no subject)"),
                        date=safe_get_header(msg, "Date", ""),
                        sender=safe_get_header(msg, "From", ""),
                        recipients="; ".join(safe_get_all_headers(msg, "To")),
                        size_bytes=len(raw),
                        attachment_count=0,
                        notes="Message marked deleted/expunged",
                    ))
                continue

            # 3. Granular Date Range Filtering
            msg_dt = extract_best_datetime(msg, fallback_timestamp=rec.file_mtime)
            year, month = (msg_dt.year, msg_dt.month) if msg_dt else pick_year_month(msg)
            if not date_filter.matches(msg_dt, fallback_year=year):
                skipped += 1
                skipped_date += 1
                if logger and logger.audit_log_path:
                    logger.record_message(AuditRecord(
                        timestamp=datetime.now(timezone.utc).isoformat(),
                        status="SKIPPED_DATE",
                        source_file=rec.source_name,
                        source_folder=folder_display,
                        target_location="",
                        message_id=safe_get_header(msg, "Message-ID", ""),
                        subject=safe_get_header(msg, "Subject", "(no subject)"),
                        date=safe_get_header(msg, "Date", ""),
                        sender=safe_get_header(msg, "From", ""),
                        recipients="; ".join(safe_get_all_headers(msg, "To")),
                        size_bytes=len(raw),
                        attachment_count=0,
                        notes=f"Filtered by date range ({date_filter.describe()})",
                    ))
                continue

            if layout == "flat":
                base_dir = out_root
            elif layout == "year":
                base_dir = os.path.join(out_root, f"{year:04d}")
            elif layout == "month":
                base_dir = os.path.join(out_root, f"{year:04d}", f"{month:02d}")
            else:  # 'folder'
                safe_parts = [sanitize_name(p, default="Unnamed_Folder", max_len=100) for p in (rec.folder_parts or ["Inbox"])]
                base_dir = os.path.join(out_root, *safe_parts)

            out_bytes = normalize_eml_bytes_with_flags(raw, rec.flags) if normalize_headers else raw
            size = len(out_bytes)
            total_bytes += size

            part = active_part.get(base_dir, 1)
            dest_dir = base_dir if part == 1 else f"{base_dir}__part{part}"
            c = dir_counts.get(dest_dir, 0)
            b = dir_bytes.get(dest_dir, 0)

            while not fits_limits(c, b, size, max_per_dir, max_dir_bytes):
                part += 1
                active_part[base_dir] = part
                dest_dir = f"{base_dir}__part{part}"
                c = dir_counts.get(dest_dir, 0)
                b = dir_bytes.get(dest_dir, 0)

            ensure_dir(dest_dir)

            # R3c: a file with exactly these bytes from an earlier run is already here.
            if dest_dir not in existing_by_dir:
                existing_by_dir[dest_dir] = _existing_eml_digests(dest_dir)
            present = existing_by_dir[dest_dir].get(hashlib.sha256(out_bytes).hexdigest())
            if present:
                existing_path = present.pop(0)
                # Count it where it lies so directory limits place later messages as before.
                dir_counts[dest_dir] = c + 1
                dir_bytes[dest_dir] = b + size
                skipped += 1
                skipped_duplicate += 1
                if logger and logger.audit_log_path:
                    logger.record_message(AuditRecord(
                        timestamp=datetime.now(timezone.utc).isoformat(),
                        status="SKIPPED_DUPLICATE",
                        source_file=rec.source_name,
                        source_folder=folder_display,
                        target_location=existing_path,
                        message_id=safe_get_header(msg, "Message-ID", ""),
                        subject=safe_get_header(msg, "Subject", "(no subject)"),
                        date=safe_get_header(msg, "Date", ""),
                        sender=safe_get_header(msg, "From", ""),
                        recipients="; ".join(safe_get_all_headers(msg, "To")),
                        size_bytes=size,
                        attachment_count=count_message_attachments(raw),
                        sha256=compute_sha256(raw),
                        notes="Identical message already present in target (earlier run)",
                    ))
                if state and state.is_active:
                    state.record_success(
                        mid=mid,
                        sha256=sha if sha else compute_sha256(raw),
                        source_file=rec.source_name,
                        folder=folder_display,
                    )
                continue

            if naming == "index":
                if dest_dir not in folder_indices:
                    folder_indices[dest_dir] = _next_eml_index(dest_dir)
                folder_indices[dest_dir] += 1
                fname = f"{folder_indices[dest_dir]:06d}.eml"
            else:
                fname = unique_eml_name(i, msg)

            dest_path = os.path.join(dest_dir, fname)
            base_fname, ext = os.path.splitext(fname)
            open_flags = (
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_BINARY", 0)
            )
            counter = 0
            try:
                while True:
                    candidate = dest_path if counter == 0 else os.path.join(dest_dir, f"{base_fname}_{counter}{ext}")
                    try:
                        fd = os.open(win_long_path(candidate), open_flags, 0o600)
                        dest_path = candidate
                        break
                    except FileExistsError:
                        counter += 1
                with os.fdopen(fd, "wb") as f:
                    f.write(out_bytes)
                dir_counts[dest_dir] = c + 1
                dir_bytes[dest_dir] = b + size
                exported += 1
                degraded_reason = compare_message_content(raw, out_bytes)
                if degraded_reason:
                    degraded += 1
                    if logger:
                        logger.warn(f"Content changed while converting {rec.source_name}: {degraded_reason}")
                if logger and logger.audit_log_path:
                    logger.record_message(AuditRecord(
                        timestamp=datetime.now(timezone.utc).isoformat(),
                        status="DEGRADED" if degraded_reason else "SUCCESS",
                        notes=degraded_reason or "",
                        source_file=rec.source_name,
                        source_folder=folder_display,
                        target_location=dest_path,
                        message_id=safe_get_header(msg, "Message-ID", ""),
                        subject=safe_get_header(msg, "Subject", "(no subject)"),
                        date=safe_get_header(msg, "Date", ""),
                        sender=safe_get_header(msg, "From", ""),
                        recipients="; ".join(safe_get_all_headers(msg, "To")),
                        size_bytes=size,
                        attachment_count=count_message_attachments(raw),
                        sha256=compute_sha256(raw) if logger.audit_log_path else "",
                    ))

                if state and state.is_active:
                    state.record_success(
                        mid=mid,
                        sha256=sha if sha else compute_sha256(raw),
                        source_file=rec.source_name,
                        folder=folder_display,
                    )
            except Exception as e:
                # Zero-Data-Loss Emergency Fallback: preserve unwritten bytes to disk
                fb_dir = os.path.join(out_root, "_unwritten_messages")
                ensure_dir(fb_dir)
                fb_path = os.path.join(fb_dir, f"unwritten_{i}_{sanitize_name(fname, max_len=60)}")
                try:
                    with open(win_long_path(fb_path), "wb") as fb:
                        fb.write(out_bytes)
                    if logger:
                        logger.warn(f"Emergency preservation: saved unwritten EML to {fb_path}")
                except Exception:
                    pass

                if logger:
                    progress.clear_line()
                    logger.error(f"Failed to save {dest_path}", exc=e)
                    logger.record_failure(
                        source_file=rec.source_name,
                        source_folder=folder_display,
                        message_id=safe_get_header(msg, "Message-ID", ""),
                        subject=safe_get_header(msg, "Subject", "(no subject)"),
                        error_type=type(e).__name__,
                        error_details=str(e),
                    )
                else:
                    progress.log_line(f"[WARN] Failed to save {dest_path}: {e}")
                skipped += 1
                failed += 1

    except KeyboardInterrupt:
        if controller:
            controller.request_stop("KeyboardInterrupt (Ctrl+C)")
        elif logger:
            progress.clear_line()
            logger.warn("Interrupted by user (Ctrl+C)")
    finally:
        if has_pending_progress:
            progress.update(
                delta=1,
                bytes_delta=pending_progress_bytes,
                detail=f"exported: {exported:,} skipped: {skipped:,}",
            )
            has_pending_progress = False
        is_halted_now = bool(controller and controller.is_interrupted)
        progress.finish(
            status="Paused" if is_halted_now else "Done",
            detail=f"exported: {exported:,} skipped: {skipped:,}",
        )
        if state:
            state.close()

    is_halted = bool(controller and controller.is_interrupted)
    if logger:
        logger.print_reconciliation_summary(
            degraded=degraded,
            source=src_path,
            target=out_root,
            start_time=started,
            total_scanned=i,
            exported=exported,
            skipped_date=skipped_date,
            skipped_deleted=skipped_deleted,
            failed=failed,
            total_bytes=total_bytes,
            extra_details={"Distinct EML Directories": f"{len(dir_counts):,}"},
            skipped_duplicate=skipped_duplicate,
            skipped_folder=skipped_folder,
            skipped_state=skipped_state,
            interrupted=is_halted,
            interruption_reason=controller.interruption_reason if controller else "",
        )

    if is_halted and controller:
        controller.print_resumption_banner(
            resume_file=logger.audit_log_path if logger else None,
            state_file=state_file,
            tool="eml",
        )

    return exported, skipped, dir_counts, dir_bytes


# ----------------------- CLI Entrypoint -----------------------

def build_arg_parser(prog: Optional[str] = None) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog=prog,
        description=(
            "mail2eml — Convert any mail format (MBOX, Thunderbird ImapMail/Mail, "
            "Maildir/Maildir++, Apple Mail .emlx/.mbox, Outlook .msg/.olm/.pst, MH, MMDF, "
            "Babyl, or .zip/.tgz/.gz archives) into .eml files."
        ),
    )
    ap.add_argument("src_pos", nargs="?", help="Source mail directory, mailbox file, or archive")
    ap.add_argument("out_pos", nargs="?", help="Destination directory for exported .eml files")
    ap.add_argument("--src", "--mbox", dest="src_opt", help="Source mail directory, mailbox file, or archive")
    ap.add_argument("--out-dir", "--out", dest="out_opt", help="Destination directory for .eml files")
    ap.add_argument(
        "--layout",
        choices=["folder", "year", "month", "flat"],
        default="folder",
        help="Output directory layout: 'folder' (1:1 folder hierarchy), 'year' (YYYY), 'month' (YYYY/MM), or 'flat' (default: folder)",
    )
    ap.add_argument(
        "--naming",
        choices=["subject", "index"],
        default="subject",
        help="EML filename format: 'subject' (<subject>__<hash>.eml) or 'index' (000001.eml)",
    )
    ap.add_argument("--since", "--after", dest="since", help="Filter messages on or after date/time (e.g. 2023-01-01 or 2023-01-01T00:00:00)")
    ap.add_argument("--until", "--before", dest="until", help="Filter messages on or before date/time (e.g. 2023-12-31 or 2023-12-31T23:59:59)")
    ap.add_argument("--include-folder", dest="include_folders", action="append", help="Include only folders matching name/glob (repeatable)")
    ap.add_argument("--exclude-folder", dest="exclude_folders", action="append", help="Exclude folders matching name/glob (repeatable)")
    ap.add_argument("--start-year", type=int, default=None, help="Export from this year (inclusive)")
    ap.add_argument("--end-year", type=int, default=None, help="Export up to this year (inclusive)")
    ap.add_argument("--max-per-dir", type=int, default=0, help="Max files per directory before rolling to __part2 (0 = unlimited)")
    ap.add_argument("--split-size", "--max-dir-size", dest="split_size", help="Max directory size (e.g. 10GB, 500MB) before rolling to __part2")
    ap.add_argument("--max-dir-bytes", type=float, default=0.0, help="Max size per directory in GB before rolling to __part2 (0 = unlimited)")
    ap.add_argument("--sanitize-filenames", action="store_true", help="Sanitize filenames (enabled by default)")
    ap.add_argument("--include-deleted", action="store_true", help="Include messages marked expunged/deleted")
    ap.add_argument(
        "--dedup",
        choices=["auto", "message-id", "sha256", "none"],
        nargs="?",
        const="auto",
        default="none",
        help="Deduplicate messages by Message-ID, SHA-256 content hash, or auto (default: none)",
    )
    ap.add_argument(
        "--resume",
        nargs="?",
        const=True,
        default=None,
        help="Resume an interrupted migration by skipping messages already marked SUCCESS in the audit log or specified manifest file",
    )
    ap.add_argument(
        "--state-file",
        dest="state_file",
        help="Path to persistent SQLite or JSONL state database for incremental / delta cutover sync across runs",
    )
    ap.add_argument(
        "--no-gmail-labels",
        action="store_true",
        help="Disable automatic Google Takeout X-Gmail-Labels folder hierarchy reconstruction",
    )
    ap.add_argument("--progress-every", type=int, default=1000, help="Log progress every N messages on non-TTY streams (0 = disabled)")
    ap.add_argument("--no-progress", action="store_true", help="Disable live CLI progress bar and ETA output")
    ap.add_argument("--eta-history", dest="eta_history", default=None, help="Path to JSON file storing historical throughput for predictive ETA")
    ap.add_argument("--no-eta-history", action="store_true", help="Disable loading/saving historical transfer throughput for predictive ETA")
    ap.add_argument("--audit-log", help="Path to write structured audit manifest (.csv or .jsonl)")
    ap.add_argument("--error-log", help="Path to write structured failure report (.jsonl)")
    ap.add_argument("--log-file", help="Path to write persistent operational log file")
    ap.add_argument("--pick", "--browse", action="store_true", help="Launch native host OS file/folder picker dialogs to select source and/or destination")
    ap.add_argument("--dry-run", action="store_true", help="Perform pre-flight inspection and report without modifying disk")
    ap.add_argument(
        "--allow-partial",
        action="store_true",
        help="Exit 0 even when some messages failed or were degraded (default: exit code 3)",
    )
    ap.add_argument("-v", "--verbose", action="store_true", help="Enable verbose logging")
    ap.add_argument("-q", "--quiet", action="store_true", help="Suppress progress output, show only summary and errors")
    return ap


def main(argv: Optional[List[str]] = None, prog: Optional[str] = None) -> None:
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(errors="replace")
            except Exception:
                pass

    ap = build_arg_parser(prog=prog)
    args = ap.parse_args(argv)

    src = args.src_opt or args.src_pos
    if not src:
        if getattr(args, "pick", False) or (sys.stdin.isatty() and (argv is None or not argv)):
            import file_picker
            print("Launching native host OS picker for source mail file or directory...")
            src = file_picker.pick_source("Select Source Mail File or Directory")
            if not src:
                print("Operation cancelled: No source selected.", file=sys.stderr)
                sys.exit(0)
        else:
            ap.error("A source path (positional or --src/--mbox) is required. (Hint: use --pick to select via native file dialog)")

    src_path = os.path.normpath(src)
    if not os.path.exists(win_long_path(src_path)):
        print(f"Error: source path not found: {src_path}", file=sys.stderr)
        sys.exit(1)

    if args.dry_run:
        perform_dry_run(src_path, show_progress=(not args.quiet and not args.no_progress))
        return

    out_dir = args.out_opt or args.out_pos
    if not out_dir:
        if getattr(args, "pick", False) or (sys.stdin.isatty() and (argv is None or not argv)):
            import file_picker
            print("Launching native host OS folder picker for destination EML directory...")
            out_dir = file_picker.pick_folder(title="Select Destination EML Directory")
            if not out_dir:
                print("Operation cancelled: No destination directory selected.", file=sys.stderr)
                sys.exit(0)
            args.out_opt = out_dir
        else:
            ap.error("Both a source path (positional or --src/--mbox) and destination (--out-dir) are required. (Hint: use --pick to select via native file dialog)")

    out_root = os.path.normpath(out_dir)

    layout = args.layout or "folder"

    max_dir_gb = args.max_dir_bytes
    if args.split_size:
        max_dir_gb = parse_size_bytes(args.split_size) / (1024**3)

    resume_same_audit = bool(
        args.resume is True
        or (
            isinstance(args.resume, str)
            and args.audit_log
            and os.path.abspath(args.resume) == os.path.abspath(args.audit_log)
        )
    )
    logger = AuditLogger(
        audit_log_path=args.audit_log,
        error_log_path=args.error_log,
        log_file_path=args.log_file,
        quiet=args.quiet,
        verbose=args.verbose,
        append=resume_same_audit,
    )

    with ShutdownController(tool_name="mail2eml", logger=logger) as shutdown:
        try:
            logger.info(f"[*] Source: {src_path}")
            logger.info(f"[*] Output directory: {out_root} (layout={layout}, naming={args.naming})")

            exported, skipped, dir_counts, dir_bytes = export_to_eml(
                src_path=src_path,
                out_root=out_root,
                layout=layout,
                naming=args.naming,
                start_year=args.start_year,
                end_year=args.end_year,
                since=args.since,
                until=args.until,
                include_folders=args.include_folders,
                exclude_folders=args.exclude_folders,
                state_file=args.state_file,
                max_per_dir=args.max_per_dir,
                max_dir_gb=max_dir_gb,
                include_deleted=args.include_deleted,
                normalize_headers=True,
                progress_every=args.progress_every,
                logger=logger,
                dedup=args.dedup,
                resume=args.resume,
                parse_gmail=not args.no_gmail_labels,
                shutdown=shutdown,
                show_progress=(not args.quiet and not args.no_progress),
                eta_history_path=args.eta_history,
                use_eta_history=(not args.no_eta_history),
            )
            if shutdown.is_interrupted:
                sys.exit(130)
            partial = logger.partial_run_message()
            if partial and not args.allow_partial:
                logger.warn(partial)
                sys.exit(EXIT_PARTIAL)
        except KeyboardInterrupt:
            shutdown.request_stop("KeyboardInterrupt (Ctrl+C)")
            sys.exit(130)
        finally:
            logger.close()


if __name__ == "__main__":
    main()
