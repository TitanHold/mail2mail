#!/usr/bin/env python3
"""
jmap_logger.py — Dedicated Structured Logging Module for JMAP Operations (mail2mail)

Captures JMAP RFC 8620 / RFC 8621 operational telemetry into a structured JSON Lines
(.jsonl) log file with guaranteed secret redaction and thread-safe flushing:
  - Session discovery and authentication outcomes (never logging raw Bearer tokens)
  - API request/response timings (duration_ms, HTTP status, payload sizes, JMAP methods)
  - Per-folder and per-page synchronization progress metrics
  - Attachment blob download timings and failures
  - Structured reconciliation errors (Email/query vs Email/get gaps, notFound IDs,
    RFC 8620 method error responses, server totalEmails count drift, missing blobs,
    checkpoint errors, and export count mismatches)
  - Aggregated latency percentiles (min, avg, p50, p95, max) overall and per JMAP method
"""

from __future__ import annotations

import itertools
import json
import math
import os
import re
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

from mail_io_utils import atomic_write_json as _shared_atomic_write_json


LEVEL_ORDER = {
    "DEBUG": 10,
    "INFO": 20,
    "WARN": 30,
    "WARNING": 30,
    "ERROR": 40,
}

_SENSITIVE_QUERY_KEYS = {
    "token",
    "access_token",
    "auth",
    "authorization",
    "key",
    "api_key",
    "apikey",
    "secret",
    "password",
    "passwd",
}

_BEARER_RE = re.compile(r"(Bearer\s+)([^\s\"',;]+)", re.IGNORECASE)
_RUN_SEQ = itertools.count(1)
_RUN_SEQ_LOCK = threading.Lock()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _normalize_level(level: str) -> str:
    up = str(level or "INFO").strip().upper()
    if up == "WARNING":
        return "WARN"
    if up not in LEVEL_ORDER:
        raise ValueError(f"Unsupported JMAP log level {level!r}; expected DEBUG, INFO, WARN, or ERROR.")
    return up


def _validate_log_path(path: str, label: str = "log_file") -> str:
    if not isinstance(path, str) or not path.strip():
        raise ValueError(f"'{label}' must be a non-empty path string.")
    raw = path.strip()
    if "\x00" in raw:
        raise ValueError(f"'{label}' contains an illegal null byte.")
    if raw.startswith("-"):
        raise ValueError(f"'{label}' cannot start with '-': {raw!r}")
    return os.path.normpath(os.path.abspath(os.path.expanduser(raw)))


def sanitize_url(url: str, secrets: Optional[Iterable[str]] = None) -> str:
    """Remove credentials, userinfo, and sensitive query parameters from a URL before logging."""
    if not isinstance(url, str) or not url:
        return ""
    try:
        parsed = urllib.parse.urlsplit(url)
        netloc = parsed.netloc
        if "@" in netloc:
            netloc = "<REDACTED>@" + netloc.rsplit("@", 1)[1]
        query = parsed.query
        if query:
            pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
            clean_pairs = [
                (k, "<REDACTED>" if k.lower() in _SENSITIVE_QUERY_KEYS else v)
                for k, v in pairs
            ]
            query = urllib.parse.urlencode(clean_pairs)
        cleaned = urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, query, ""))
    except Exception:
        cleaned = url
    return redact_text(cleaned, secrets)


def redact_text(text: Any, secrets: Optional[Iterable[str]] = None) -> str:
    """Redact Bearer tokens and any registered secret strings from arbitrary text."""
    if text is None:
        return ""
    out = str(text)
    out = _BEARER_RE.sub(r"\1<REDACTED>", out)
    if secrets:
        for secret in secrets:
            if secret and len(secret) >= 4 and secret in out:
                out = out.replace(secret, "<REDACTED>")
    return out


def _redact_obj(value: Any, secrets: Set[str]) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, list):
        return [_redact_obj(v, secrets) for v in value]
    if isinstance(value, tuple):
        return [_redact_obj(v, secrets) for v in value]
    if isinstance(value, dict):
        return {str(k): _redact_obj(v, secrets) for k, v in value.items()}
    return redact_text(str(value), secrets)


def _compute_latency_stats(samples: List[float]) -> Dict[str, Any]:
    """Compute count, total, min, avg, p50, p95, and max latency metrics in milliseconds."""
    if not samples:
        return {
            "count": 0,
            "total_ms": 0.0,
            "min_ms": 0.0,
            "avg_ms": 0.0,
            "p50_ms": 0.0,
            "p95_ms": 0.0,
            "max_ms": 0.0,
        }
    ordered = sorted(samples)
    n = len(ordered)
    total = sum(ordered)

    def _percentile(p: float) -> float:
        if n == 1:
            return ordered[0]
        idx = (n - 1) * p
        lo = int(math.floor(idx))
        hi = int(math.ceil(idx))
        if lo == hi:
            return ordered[lo]
        return ordered[lo] + (ordered[hi] - ordered[lo]) * (idx - lo)

    return {
        "count": n,
        "total_ms": round(total, 3),
        "min_ms": round(ordered[0], 3),
        "avg_ms": round(total / n, 3),
        "p50_ms": round(_percentile(0.50), 3),
        "p95_ms": round(_percentile(0.95), 3),
        "max_ms": round(ordered[-1], 3),
    }


def compute_eta_ms(
    processed: int,
    total: Optional[int],
    elapsed_ms: float,
) -> Optional[float]:
    """Estimate remaining time in milliseconds from processed count, target total, and elapsed duration."""
    if total is None or total <= 0:
        return None
    done = max(0, int(processed))
    remaining = max(0, int(total) - done)
    if remaining == 0:
        return 0.0
    if done <= 0 or elapsed_ms <= 0.0:
        return None
    rate_per_ms = done / float(elapsed_ms)
    if rate_per_ms <= 0.0:
        return None
    return round(remaining / rate_per_ms, 3)


def format_eta(eta_ms: Optional[float]) -> str:
    """Format an ETA duration in milliseconds into a compact human-readable string."""
    if eta_ms is None or not math.isfinite(eta_ms) or eta_ms < 0:
        return "calculating"
    if eta_ms == 0:
        return "0s"
    secs = eta_ms / 1000.0
    if secs < 1.0:
        return f"{int(round(eta_ms))}ms"
    if secs < 60.0:
        return f"{secs:.1f}s"
    mins, rem_secs = divmod(int(round(secs)), 60)
    if mins < 60:
        return f"{mins}m {rem_secs:02d}s"
    hours, rem_mins = divmod(mins, 60)
    return f"{hours}h {rem_mins:02d}m"


def _atomic_write_json(path: str, data: Dict[str, Any]) -> None:
    _shared_atomic_write_json(path, data, prefix=".m2m_jmaplog_")


def _open_private_text(path: str, mode: str, *, encoding: str = "utf-8", newline: Optional[str] = None):
    """Open a telemetry log file with owner-only 0o600 permissions on POSIX."""
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if "a" in mode else os.O_TRUNC)
    if os.name == "posix" and hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    if os.name == "posix":
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
    return os.fdopen(fd, mode, encoding=encoding, newline=newline)


class JmapOperationLogger:
    """
    Thread-safe structured JSONL logger dedicated to JMAP sync operations.

    Tracks:
      - API response times (overall and per JMAP method / endpoint)
      - Folder & page synchronization progress
      - Attachment blob download performance and failures
      - Reconciliation errors with machine-readable error codes and details
    """

    def __init__(
        self,
        log_file: Optional[str] = None,
        summary_file: Optional[str] = None,
        min_level: str = "INFO",
        secrets: Optional[Iterable[str]] = None,
        run_id: Optional[str] = None,
    ) -> None:
        self.log_file: Optional[str] = _validate_log_path(log_file, "log_file") if log_file else None
        self.summary_file: Optional[str] = _validate_log_path(summary_file, "summary_file") if summary_file else None
        self.min_level: str = _normalize_level(min_level)
        self._min_level_num: int = LEVEL_ORDER[self.min_level]

        self._secrets: Set[str] = {s for s in (secrets or []) if isinstance(s, str) and len(s) >= 4}
        with _RUN_SEQ_LOCK:
            seq = next(_RUN_SEQ)
        self.run_id: str = run_id or f"jmap-{int(time.time() * 1000)}-{os.getpid()}-{seq:04d}"

        self._lock = threading.Lock()
        self._fh: Optional[Any] = None
        self._closed = False
        self._started_monotonic = time.monotonic()
        self.started_at_utc = _utc_now_iso()

        # In-memory telemetry accumulators
        self._event_count = 0
        self._api_latencies_ms: List[float] = []
        self._method_latencies_ms: Dict[str, List[float]] = {}
        self._api_error_count = 0
        self._total_request_bytes = 0
        self._total_response_bytes = 0

        self._folders_scanned = 0
        self._messages_queried = 0
        self._messages_fetched = 0
        self._messages_skipped_checkpoint = 0
        self._messages_exported = 0
        self._blobs_downloaded = 0
        self._blobs_failed = 0
        self._total_expected_messages: Optional[int] = None
        self._folder_elapsed_ms: Dict[str, float] = {}
        self._folder_processed: Dict[str, int] = {}

        self._reconciliation_errors: List[Dict[str, Any]] = []
        self._reconciliation_counts_by_code: Dict[str, int] = {}

        if self.log_file:
            parent = os.path.dirname(self.log_file)
            if parent:
                os.makedirs(parent, exist_ok=True)
            self._fh = _open_private_text(self.log_file, "a", encoding="utf-8")

    def register_secret(self, secret: Optional[str]) -> None:
        """Register a sensitive token string so it is redacted from every logged field."""
        if isinstance(secret, str) and len(secret) >= 4:
            with self._lock:
                self._secrets.add(secret)

    def _secrets_snapshot(self) -> Set[str]:
        with self._lock:
            return set(self._secrets)

    def _emit(self, level: str, event: str, **fields: Any) -> Dict[str, Any]:
        norm_level = _normalize_level(level)
        record: Dict[str, Any] = {
            "timestamp_utc": _utc_now_iso(),
            "run_id": self.run_id,
            "level": norm_level,
            "event": event,
        }
        with self._lock:
            secrets_snapshot = set(self._secrets)
            for k, v in fields.items():
                if v is not None:
                    record[k] = _redact_obj(v, secrets_snapshot)

            self._event_count += 1
            if LEVEL_ORDER[norm_level] >= self._min_level_num and self._fh is not None and not self._closed:
                self._fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                self._fh.flush()
        return record

    # ------------------------------------------------------------------
    # Structured Event Helpers
    # ------------------------------------------------------------------
    def log_session_discovery(
        self,
        session_url: str,
        duration_ms: float,
        ok: bool,
        http_status: Optional[int] = None,
        account_id: Optional[str] = None,
        capabilities_count: Optional[int] = None,
        error: Optional[str] = None,
    ) -> Dict[str, Any]:
        dur = round(max(0.0, float(duration_ms)), 3)
        with self._lock:
            self._method_latencies_ms.setdefault("session_discovery", []).append(dur)
        return self._emit(
            "INFO" if ok else "ERROR",
            "session_discovery",
            session_url=sanitize_url(session_url, self._secrets_snapshot()),
            http_status=http_status,
            duration_ms=dur,
            ok=bool(ok),
            account_id=account_id,
            capabilities_count=capabilities_count,
            error=error,
        )

    def log_api_call(
        self,
        http_method: str,
        url: str,
        duration_ms: float,
        ok: bool,
        http_status: Optional[int] = None,
        jmap_methods: Optional[List[str]] = None,
        request_bytes: int = 0,
        response_bytes: int = 0,
        error: Optional[str] = None,
    ) -> Dict[str, Any]:
        dur = round(max(0.0, float(duration_ms)), 3)
        methods = list(jmap_methods) if jmap_methods else []
        with self._lock:
            self._api_latencies_ms.append(dur)
            self._total_request_bytes += max(0, int(request_bytes))
            self._total_response_bytes += max(0, int(response_bytes))
            if not ok:
                self._api_error_count += 1
            if methods:
                for m in methods:
                    self._method_latencies_ms.setdefault(m, []).append(dur)
            else:
                self._method_latencies_ms.setdefault(f"HTTP_{http_method.upper()}", []).append(dur)

        return self._emit(
            "INFO" if ok else "ERROR",
            "api_call",
            http_method=http_method.upper(),
            url=sanitize_url(url, self._secrets_snapshot()),
            jmap_methods=methods or None,
            http_status=http_status,
            duration_ms=dur,
            request_bytes=max(0, int(request_bytes)),
            response_bytes=max(0, int(response_bytes)),
            ok=bool(ok),
            error=error,
        )

    def log_blob_download(
        self,
        blob_id: str,
        duration_ms: float,
        ok: bool,
        filename: Optional[str] = None,
        email_id: Optional[str] = None,
        size_bytes: int = 0,
        http_status: Optional[int] = None,
        error: Optional[str] = None,
    ) -> Dict[str, Any]:
        dur = round(max(0.0, float(duration_ms)), 3)
        with self._lock:
            self._method_latencies_ms.setdefault("blob_download", []).append(dur)
            if ok:
                self._blobs_downloaded += 1
                self._total_response_bytes += max(0, int(size_bytes))
            else:
                self._blobs_failed += 1
        return self._emit(
            "DEBUG" if ok else "WARN",
            "blob_download",
            blob_id=blob_id,
            email_id=email_id,
            filename=filename,
            http_status=http_status,
            size_bytes=max(0, int(size_bytes)),
            duration_ms=dur,
            ok=bool(ok),
            error=error,
        )

    def set_total_expected_messages(self, total: Optional[int]) -> None:
        """Set the aggregate expected message count across all target folders for run-level ETA calculations."""
        with self._lock:
            if total is None or total < 0:
                self._total_expected_messages = None
            else:
                self._total_expected_messages = int(total)

    def log_sync_start(
        self,
        session_url: str,
        account_id: str,
        output: str,
        target_format: str,
        folders_filter: Optional[List[str]] = None,
        checkpoint_file: Optional[str] = None,
        previously_migrated: int = 0,
        max_per_folder: Optional[int] = None,
        total_expected_messages: Optional[int] = None,
    ) -> Dict[str, Any]:
        if total_expected_messages is not None and total_expected_messages >= 0:
            self.set_total_expected_messages(total_expected_messages)
        return self._emit(
            "INFO",
            "sync_start",
            session_url=sanitize_url(session_url, self._secrets_snapshot()),
            account_id=account_id,
            output=output,
            target_format=target_format,
            folders_filter=folders_filter,
            checkpoint_file=checkpoint_file,
            previously_migrated=previously_migrated,
            max_per_folder=max_per_folder,
            total_expected_messages=total_expected_messages,
        )

    def log_folder_start(
        self,
        mailbox_id: str,
        mailbox_name: str,
        server_total_emails: Optional[int] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            self._folders_scanned += 1
            folder_key = mailbox_id or mailbox_name or "unknown"
            self._folder_elapsed_ms[folder_key] = 0.0
            self._folder_processed[folder_key] = 0
        return self._emit(
            "INFO",
            "folder_sync_start",
            mailbox_id=mailbox_id,
            mailbox_name=mailbox_name,
            server_total_emails=server_total_emails,
        )

    def log_sync_progress(
        self,
        mailbox_id: str,
        mailbox_name: str,
        position: int,
        page_queried: int,
        page_fetched: int,
        page_skipped_checkpoint: int,
        folder_fetched_total: int,
        server_total_emails: Optional[int] = None,
        duration_ms: Optional[float] = None,
    ) -> Dict[str, Any]:
        clean_dur_ms = round(max(0.0, float(duration_ms)), 3) if duration_ms is not None else None
        page_processed = max(0, int(page_fetched)) + max(0, int(page_skipped_checkpoint))
        folder_key = mailbox_id or mailbox_name or "unknown"

        with self._lock:
            self._messages_queried += max(0, int(page_queried))
            self._messages_fetched += max(0, int(page_fetched))
            self._messages_skipped_checkpoint += max(0, int(page_skipped_checkpoint))
            cum_fetched = self._messages_fetched
            cum_skipped = self._messages_skipped_checkpoint
            cum_processed = cum_fetched + cum_skipped
            total_expected = self._total_expected_messages
            elapsed_ms = max(0.0, (time.monotonic() - self._started_monotonic) * 1000.0)

            self._folder_processed[folder_key] = self._folder_processed.get(folder_key, 0) + page_processed
            if clean_dur_ms is not None:
                self._folder_elapsed_ms[folder_key] = self._folder_elapsed_ms.get(folder_key, 0.0) + clean_dur_ms
            folder_done = max(self._folder_processed[folder_key], int(position))
            folder_elapsed_ms = self._folder_elapsed_ms.get(folder_key, 0.0)

        pct: Optional[float] = None
        if server_total_emails and server_total_emails > 0:
            pct = round(min(100.0, (position / server_total_emails) * 100.0), 2)

        overall_pct: Optional[float] = None
        remaining_messages: Optional[int] = None
        eta_ms: Optional[float] = None

        effective_elapsed_ms = folder_elapsed_ms if folder_elapsed_ms > 0 else elapsed_ms
        if total_expected is not None and total_expected > 0:
            overall_pct = round(min(100.0, (cum_processed / total_expected) * 100.0), 2)
            remaining_messages = max(0, total_expected - cum_processed)
            eta_ms = compute_eta_ms(cum_processed, total_expected, elapsed_ms if elapsed_ms > 0 else effective_elapsed_ms)
        elif server_total_emails and server_total_emails > 0:
            remaining_messages = max(0, server_total_emails - folder_done)
            eta_ms = compute_eta_ms(folder_done, server_total_emails, effective_elapsed_ms)

        processing_rate: Optional[float] = None
        if clean_dur_ms is not None and clean_dur_ms > 0 and page_processed > 0:
            processing_rate = round(page_processed / (clean_dur_ms / 1000.0), 2)
        elif elapsed_ms > 0 and cum_processed > 0:
            processing_rate = round(cum_processed / (elapsed_ms / 1000.0), 2)

        return self._emit(
            "INFO",
            "sync_progress",
            mailbox_id=mailbox_id,
            mailbox_name=mailbox_name,
            page_position=position,
            page_queried=page_queried,
            page_fetched=page_fetched,
            page_skipped_checkpoint=page_skipped_checkpoint,
            folder_fetched_total=folder_fetched_total,
            server_total_emails=server_total_emails,
            progress_pct=pct,
            overall_progress_pct=overall_pct,
            cumulative_fetched=cum_fetched,
            cumulative_skipped_checkpoint=cum_skipped,
            remaining_messages=remaining_messages,
            processing_rate_msg_per_sec=processing_rate,
            eta_ms=eta_ms,
            duration_ms=clean_dur_ms,
        )

    def log_folder_complete(
        self,
        mailbox_id: str,
        mailbox_name: str,
        queried_total: int,
        fetched_total: int,
        skipped_checkpoint_total: int,
        server_total_emails: Optional[int] = None,
        duration_ms: Optional[float] = None,
    ) -> Dict[str, Any]:
        return self._emit(
            "INFO",
            "folder_sync_complete",
            mailbox_id=mailbox_id,
            mailbox_name=mailbox_name,
            queried_total=queried_total,
            fetched_total=fetched_total,
            skipped_checkpoint_total=skipped_checkpoint_total,
            server_total_emails=server_total_emails,
            duration_ms=round(max(0.0, float(duration_ms)), 3) if duration_ms is not None else None,
        )

    def log_reconciliation_error(
        self,
        code: str,
        message: str,
        mailbox_id: Optional[str] = None,
        mailbox_name: Optional[str] = None,
        email_id: Optional[str] = None,
        expected: Optional[Any] = None,
        actual: Optional[Any] = None,
        details: Optional[Dict[str, Any]] = None,
        severity: str = "ERROR",
    ) -> Dict[str, Any]:
        """Record a structured JMAP reconciliation discrepancy or protocol/integrity error."""
        norm_sev = _normalize_level(severity)
        rec = self._emit(
            norm_sev,
            "reconciliation_error",
            code=code,
            message=message,
            mailbox_id=mailbox_id,
            mailbox_name=mailbox_name,
            email_id=email_id,
            expected=expected,
            actual=actual,
            details=details,
        )
        with self._lock:
            self._reconciliation_errors.append(rec)
            self._reconciliation_counts_by_code[code] = self._reconciliation_counts_by_code.get(code, 0) + 1
        return rec

    def set_exported_count(self, count: int) -> None:
        with self._lock:
            self._messages_exported = max(0, int(count))

    def build_summary(self, status: Optional[str] = None, error: Optional[str] = None) -> Dict[str, Any]:
        """Build a structured summary snapshot of sync progress, API response times, and reconciliation errors."""
        with self._lock:
            elapsed_ms = round((time.monotonic() - self._started_monotonic) * 1000.0, 3)
            api_overall = _compute_latency_stats(self._api_latencies_ms)
            api_overall["error_count"] = self._api_error_count
            api_overall["total_request_bytes"] = self._total_request_bytes
            api_overall["total_response_bytes"] = self._total_response_bytes

            by_method = {
                method: _compute_latency_stats(samples)
                for method, samples in sorted(self._method_latencies_ms.items())
            }
            rec_count = len(self._reconciliation_errors)
            rec_by_code = dict(self._reconciliation_counts_by_code)

            if status is None:
                if error:
                    eff_status = "failed"
                elif rec_count > 0 or self._api_error_count > 0:
                    eff_status = "completed_with_errors"
                else:
                    eff_status = "completed"
            else:
                eff_status = status

            total_processed = self._messages_fetched + self._messages_skipped_checkpoint
            avg_throughput = (
                round(total_processed / (elapsed_ms / 1000.0), 2)
                if elapsed_ms > 0 and total_processed > 0
                else 0.0
            )
            overall_progress_pct: Optional[float] = None
            if self._total_expected_messages and self._total_expected_messages > 0:
                overall_progress_pct = round(
                    min(100.0, (total_processed / self._total_expected_messages) * 100.0),
                    2,
                )
            eta_ms: Optional[float] = (
                0.0
                if eff_status in ("completed", "completed_with_errors", "failed")
                else compute_eta_ms(total_processed, self._total_expected_messages, elapsed_ms)
            )

            return {
                "run_id": self.run_id,
                "status": eff_status,
                "started_at_utc": self.started_at_utc,
                "finished_at_utc": _utc_now_iso(),
                "duration_ms": elapsed_ms,
                "log_file": self.log_file,
                "sync_progress": {
                    "folders_scanned": self._folders_scanned,
                    "messages_queried": self._messages_queried,
                    "messages_fetched": self._messages_fetched,
                    "messages_skipped_checkpoint": self._messages_skipped_checkpoint,
                    "messages_exported": self._messages_exported,
                    "blobs_downloaded": self._blobs_downloaded,
                    "blobs_failed": self._blobs_failed,
                    "total_expected_messages": self._total_expected_messages,
                    "overall_progress_pct": overall_progress_pct,
                    "avg_throughput_msg_per_sec": avg_throughput,
                    "eta_ms": eta_ms,
                },
                "api_metrics": {
                    "overall": api_overall,
                    "by_method": by_method,
                },
                "reconciliation": {
                    "error_count": rec_count,
                    "errors_by_code": rec_by_code,
                    "passed": rec_count == 0,
                },
                "error": redact_text(error, self._secrets) if error else None,
            }

    def log_sync_complete(self, status: Optional[str] = None, error: Optional[str] = None) -> Dict[str, Any]:
        """Emit the final sync_complete event and persist summary_file if configured."""
        summary = self.build_summary(status=status, error=error)
        self._emit(
            "ERROR" if summary["status"] == "failed" else ("WARN" if summary["status"] == "completed_with_errors" else "INFO"),
            "sync_complete",
            status=summary["status"],
            duration_ms=summary["duration_ms"],
            sync_progress=summary["sync_progress"],
            api_metrics=summary["api_metrics"],
            reconciliation=summary["reconciliation"],
            error=summary["error"],
        )
        if self.summary_file:
            _atomic_write_json(self.summary_file, summary)
        return summary

    def close(self) -> None:
        with self._lock:
            if self._fh is not None and not self._closed:
                try:
                    self._fh.flush()
                    self._fh.close()
                finally:
                    self._closed = True
                    self._fh = None

    def __enter__(self) -> JmapOperationLogger:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()


def load_jmap_log(log_file: str) -> List[Dict[str, Any]]:
    """Read a structured JMAP JSONL log file into a list of event dictionaries."""
    norm = _validate_log_path(log_file, "log_file")
    events: List[Dict[str, Any]] = []
    with open(norm, "r", encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, 1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                entry = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Malformed JSON on line {line_no} of '{log_file}': {exc}") from exc
            if isinstance(entry, dict):
                events.append(entry)
    return events


def summarize_jmap_log(log_file: str) -> Dict[str, Any]:
    """Parse a JMAP JSONL log file and compute aggregate API timing, sync progress, and reconciliation metrics."""
    events = load_jmap_log(log_file)
    api_latencies: List[float] = []
    by_method: Dict[str, List[float]] = {}
    api_errors = 0
    reconciliation_errors: List[Dict[str, Any]] = []
    rec_by_code: Dict[str, int] = {}
    progress_events = 0
    latest_complete: Optional[Dict[str, Any]] = None

    for ev in events:
        etype = ev.get("event")
        if etype == "api_call":
            dur = float(ev.get("duration_ms", 0.0))
            api_latencies.append(dur)
            if not ev.get("ok", True):
                api_errors += 1
            methods = ev.get("jmap_methods") or [f"HTTP_{ev.get('http_method', 'UNKNOWN')}"]
            for m in methods:
                by_method.setdefault(str(m), []).append(dur)
        elif etype == "reconciliation_error":
            reconciliation_errors.append(ev)
            code = str(ev.get("code", "UNKNOWN"))
            rec_by_code[code] = rec_by_code.get(code, 0) + 1
        elif etype == "sync_progress":
            progress_events += 1
        elif etype == "sync_complete":
            latest_complete = ev

    overall = _compute_latency_stats(api_latencies)
    overall["error_count"] = api_errors
    return {
        "log_file": os.path.abspath(log_file),
        "total_events": len(events),
        "progress_events": progress_events,
        "api_metrics": {
            "overall": overall,
            "by_method": {k: _compute_latency_stats(v) for k, v in sorted(by_method.items())},
        },
        "reconciliation": {
            "error_count": len(reconciliation_errors),
            "errors_by_code": rec_by_code,
            "errors": reconciliation_errors,
        },
        "latest_sync_complete": latest_complete,
    }
