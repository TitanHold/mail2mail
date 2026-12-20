#!/usr/bin/env python3
"""
mail_progress.py — Unified CLI Progress & Predictive Time-to-Completion (ETA) Engine for mail2mail

Provides a zero-dependency, thread-safe, TTY-aware progress and predictive ETA engine
used across all mail2mail CLI commands (eml, mbox, pst, jmap, batch, validate, dry-run):
  - Fast pre-flight workload estimation (item counts and/or byte totals without full parsing)
  - Persistent historical transfer throughput store (ThroughputHistoryStore) with outlier-resistant EWMA
  - Empirical-Bayes adaptive predictive ETA (blending historical prior, live overall throughput,
    and online EWMA velocity across both remaining items and remaining bytes)
  - Concurrency- and DAG-aware predictive batch makespan estimator (BatchEtaPredictor)
  - Interactive single-line progress bar on TTY streams, clean periodic milestone lines on pipes/logs
"""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import errno
import json
import math
import os
import statistics
import sys
import tempfile
import threading
import time
import zipfile
from typing import Any, Callable, Deque, Dict, Iterator, List, Optional, Sequence, TextIO, Tuple

from mail_formats import win_long_path


_COMPRESSED_EXTS = (
    ".gz",
    ".bz2",
    ".xz",
    ".tgz",
    ".tbz2",
    ".txz",
    ".zip",
    ".olm",
    ".tar.gz",
    ".tar.bz2",
    ".tar.xz",
)
_SINGLE_MESSAGE_EXTS = (".eml", ".emlx", ".partial.emlx", ".msg")
_IGNORED_METADATA_EXTS = (".msf", ".dat", ".sqlite", ".sqlite-wal", ".sqlite-shm", ".json", ".log", ".csv", ".jsonl")
_MAX_ESTIMATE_WALK_FILES = 250_000

HISTORY_SCHEMA_VERSION = "1.0"
MAX_HISTORY_SAMPLES_PER_OP = 30
MAX_HISTORY_PROFILES = 256
MAX_OPERATION_KEY_LEN = 128
MAX_HISTORY_FILE_BYTES = 2 * 1024 * 1024
_HISTORY_LOCK_TIMEOUT_SEC = 5.0
ENV_HISTORY_PATH = "MAIL2MAIL_THROUGHPUT_HISTORY"
_DISABLED_ENV_VALUES = {"off", "none", "false", "0", "disabled"}


def format_duration(seconds: Optional[float]) -> str:
    """Format an elapsed duration in seconds into a concise, readable string."""
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return "0.0s"
    if seconds < 60.0:
        return f"{seconds:.1f}s"
    total_secs = int(round(seconds))
    mins, rem_secs = divmod(total_secs, 60)
    if mins < 60:
        return f"{mins}m {rem_secs:02d}s"
    hours, rem_mins = divmod(mins, 60)
    return f"{hours}h {rem_mins:02d}m {rem_secs:02d}s"


def format_eta(seconds: Optional[float]) -> str:
    """Format an estimated time remaining (in seconds) for CLI progress displays."""
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return "--"
    if seconds == 0:
        return "0s"
    if seconds < 1.0:
        return "<1s"
    if seconds < 60.0:
        return f"{int(round(seconds))}s"
    total_secs = int(round(seconds))
    mins, rem_secs = divmod(total_secs, 60)
    if mins < 60:
        return f"{mins}m {rem_secs:02d}s"
    hours, rem_mins = divmod(mins, 60)
    return f"{hours}h {rem_mins:02d}m"


def format_bytes(num_bytes: float) -> str:
    """Format a byte count into human-readable B / KB / MB / GB / TB."""
    if not math.isfinite(num_bytes) or num_bytes <= 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB", "TB")
    val = float(num_bytes)
    idx = 0
    while val >= 1024.0 and idx < len(units) - 1:
        val /= 1024.0
        idx += 1
    if idx == 0:
        return f"{int(round(val))} B"
    return f"{val:.1f} {units[idx]}"


def compute_eta_seconds(
    completed: float,
    total: Optional[float],
    elapsed_sec: float,
    recent_rate: Optional[float] = None,
) -> Optional[float]:
    """
    Estimate remaining seconds using overall throughput blended with recent velocity
    (60% overall + 40% recent) for responsive yet jitter-resistant ETA predictions.
    """
    if total is None or not math.isfinite(total) or total <= 0:
        return None
    if not math.isfinite(completed) or completed < 0:
        return None
    if completed >= total:
        return 0.0
    if completed == 0 or not math.isfinite(elapsed_sec) or elapsed_sec <= 0:
        return None

    avg_rate = completed / elapsed_sec
    if recent_rate is not None and math.isfinite(recent_rate) and recent_rate > 0:
        blended_rate = (avg_rate * 0.6) + (recent_rate * 0.4)
    else:
        blended_rate = avg_rate

    if blended_rate <= 0:
        return None
    remaining = max(0.0, total - completed)
    return round(remaining / blended_rate, 3)


# ----------------------- Workload Estimation -----------------------

@dataclass(frozen=True)
class WorkloadEstimate:
    """Lightweight pre-flight estimate of a source mailbox's item count and byte size."""

    total_items: Optional[int] = None
    total_bytes: Optional[int] = None
    is_compressed: bool = False


def estimate_workload(src_path: str) -> WorkloadEstimate:
    """
    Perform a fast, non-destructive pre-flight estimate of source workload size
    (file count for per-message stores like EML/Maildir/EMLX/MSG/MH, byte size
    for streaming single-file stores like MBOX/MMDF/Babyl/PST, or ZIP/OLM entry counts).
    """
    if not src_path:
        return WorkloadEstimate()

    lp = win_long_path(src_path)
    if not os.path.exists(lp):
        return WorkloadEstimate()

    if os.path.isfile(lp):
        try:
            fsize = os.path.getsize(lp)
        except OSError:
            fsize = None
        low = src_path.lower()
        if low.endswith(_SINGLE_MESSAGE_EXTS):
            return WorkloadEstimate(total_items=1, total_bytes=fsize, is_compressed=False)
        if low.endswith(".olm"):
            try:
                with zipfile.ZipFile(lp, "r") as zf:
                    msg_entries = sum(
                        1
                        for n in zf.namelist()
                        if not n.endswith("/")
                        and n.lower().endswith(".xml")
                        and ("com.microsoft.__messages" in n.lower() or os.path.basename(n).lower().startswith("message_"))
                        and os.path.basename(n).lower() not in ("categories.xml", "accounts.xml", "account.xml")
                    )
                    if msg_entries > 0:
                        return WorkloadEstimate(total_items=msg_entries, total_bytes=fsize, is_compressed=True)
            except Exception:
                pass
            return WorkloadEstimate(total_items=None, total_bytes=fsize, is_compressed=True)
        if low.endswith(_COMPRESSED_EXTS):
            return WorkloadEstimate(total_items=None, total_bytes=fsize, is_compressed=True)
        # Plain single-file mailbox (.mbox, .mbx, .mmdf, .babyl, .pst, .jmap)
        return WorkloadEstimate(total_items=None, total_bytes=fsize, is_compressed=False)

    # Directory walk: count individual message files if the tree consists purely of them
    total_bytes = 0
    item_files = 0
    has_container_files = False
    has_compressed = False
    scanned = 0

    try:
        for root, _, files in os.walk(lp):
            parent_name = os.path.basename(root).lower()
            is_maildir_leaf = parent_name in ("cur", "new")
            for fn in files:
                scanned += 1
                if scanned > _MAX_ESTIMATE_WALK_FILES:
                    return WorkloadEstimate(total_items=None, total_bytes=total_bytes or None, is_compressed=has_compressed)

                low_fn = fn.lower()
                if fn.startswith(".") or low_fn.endswith(_IGNORED_METADATA_EXTS):
                    continue

                fpath = os.path.join(root, fn)
                try:
                    total_bytes += os.path.getsize(fpath)
                except OSError:
                    pass

                if low_fn.endswith(_COMPRESSED_EXTS):
                    has_compressed = True
                    has_container_files = True
                elif low_fn.endswith(_SINGLE_MESSAGE_EXTS) or is_maildir_leaf or fn.isdigit():
                    item_files += 1
                else:
                    # Could be Thunderbird extensionless MBOX, .mbox, .pst, etc.
                    has_container_files = True
    except OSError:
        return WorkloadEstimate()

    total_items = item_files if (item_files > 0 and not has_container_files) else None
    return WorkloadEstimate(
        total_items=total_items,
        total_bytes=total_bytes if total_bytes > 0 else None,
        is_compressed=has_compressed,
    )


# ----------------------- Historical Transfer Throughput Store -----------------------

@dataclass(frozen=True)
class ThroughputProfile:
    """Aggregated historical transfer throughput statistics for an operation profile."""

    operation_key: str
    runs: int
    ewma_item_rate: Optional[float]
    ewma_byte_rate: Optional[float]
    avg_bytes_per_item: Optional[float]
    avg_duration_sec: Optional[float]
    rate_cv: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "operation_key": self.operation_key,
            "runs": self.runs,
            "ewma_item_rate": round(self.ewma_item_rate, 4) if self.ewma_item_rate is not None else None,
            "ewma_byte_rate": round(self.ewma_byte_rate, 2) if self.ewma_byte_rate is not None else None,
            "avg_bytes_per_item": round(self.avg_bytes_per_item, 2) if self.avg_bytes_per_item is not None else None,
            "avg_duration_sec": round(self.avg_duration_sec, 4) if self.avg_duration_sec is not None else None,
            "rate_cv": round(self.rate_cv, 4) if self.rate_cv is not None else None,
        }


def _safe_pos_float(value: Any) -> Optional[float]:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        f = float(value)
        if math.isfinite(f) and f > 0:
            return f
    return None


def _winsorize_rate(candidate: float, history_rates: Sequence[float]) -> float:
    """
    Clamp an extreme single-run throughput spike/stall relative to historical median
    so one anomalous run cannot poison the EWMA prior while allowing real drift to adapt.
    """
    valid = [r for r in history_rates if math.isfinite(r) and r > 0]
    if len(valid) < 3:
        return candidate
    med = statistics.median(valid)
    if med <= 0:
        return candidate
    low_bound = med * 0.15
    high_bound = med * 6.0
    return max(low_bound, min(high_bound, candidate))


def _compute_cv(values: Sequence[float]) -> Optional[float]:
    """Compute coefficient of variation (stddev / mean) for positive rate samples."""
    valid = [v for v in values if math.isfinite(v) and v > 0]
    if len(valid) < 2:
        return None
    mean_v = statistics.mean(valid)
    if mean_v <= 0:
        return None
    stdev_v = statistics.pstdev(valid)
    return min(1.5, max(0.0, stdev_v / mean_v))


def default_history_path() -> Optional[str]:
    """
    Resolve the default path for persistent historical throughput telemetry.
    Returns None if disabled via MAIL2MAIL_THROUGHPUT_HISTORY=off/none/0.
    """
    env_val = os.environ.get(ENV_HISTORY_PATH)
    if env_val is not None:
        cleaned = env_val.strip()
        if not cleaned or cleaned.lower() in _DISABLED_ENV_VALUES:
            return None
        return os.path.normpath(os.path.abspath(os.path.expanduser(cleaned)))
    home = os.path.expanduser("~")
    if not home or home == "~":
        return None
    return os.path.join(home, ".mail2mail", "throughput_history.json")


def _parse_utc_epoch(value: Any) -> float:
    """Parse an ISO-8601 UTC timestamp string into epoch seconds (0.0 if missing/invalid)."""
    if not isinstance(value, str) or not value.strip():
        return 0.0
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _profile_sort_key(entry: Dict[str, Any], idx: int) -> Tuple[float, int]:
    """Order profiles oldest-first by updated_at_utc, last sample timestamp, then dict position."""
    ts = _parse_utc_epoch(entry.get("updated_at_utc"))
    if ts == 0.0:
        samples = entry.get("recent_samples")
        if isinstance(samples, list) and samples and isinstance(samples[-1], dict):
            ts = _parse_utc_epoch(samples[-1].get("recorded_at_utc"))
    return (ts, idx)


@contextmanager
def _history_file_lock(
    history_path: str,
    timeout_sec: float = _HISTORY_LOCK_TIMEOUT_SEC,
) -> Iterator[str]:
    """Acquire a bounded cross-process advisory exclusive lock on ``<history_path>.lock``.

    Yields ``"acquired"`` when the OS lock is held, ``"unavailable"`` when locking is
    unsupported/inaccessible on this platform or filesystem, or ``"timeout"`` when
    contention or a symlinked lock file prevents acquiring the lock safely.
    The lock file itself is never deleted so concurrent waiters keep sharing one inode.
    """
    lock_path = os.path.abspath(history_path) + ".lock"
    parent = os.path.dirname(lock_path)
    parent_lp = win_long_path(parent) if parent else "."
    lock_lp = win_long_path(lock_path)
    fd: Optional[int] = None
    fh = None
    locked = False
    try:
        if parent:
            os.makedirs(parent_lp, exist_ok=True)
        flags = os.O_CREAT | os.O_RDWR
        if os.name == "posix" and hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(lock_lp, flags, 0o600)
        if os.name == "posix":
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
        fh = os.fdopen(fd, "a+", encoding="utf-8", newline="\n")
        fd = None
    except OSError as exc:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if exc.errno == getattr(errno, "ELOOP", None):
            yield "timeout"
            return
        yield "unavailable"
        return

    try:
        deadline = time.monotonic() + max(0.0, float(timeout_sec))
        unsupported_errnos = (
            errno.ENOSYS,
            errno.ENOLCK,
            errno.EINVAL,
            getattr(errno, "EOPNOTSUPP", None),
        )
        if os.name == "nt":
            try:
                import msvcrt
            except ImportError:
                state = "unavailable"
            else:
                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        locked = True
                        state = "acquired"
                        break
                    except OSError as exc:
                        if exc.errno in unsupported_errnos:
                            state = "unavailable"
                            break
                        if time.monotonic() >= deadline:
                            state = "timeout"
                            break
                        time.sleep(0.01)
        else:
            try:
                import fcntl
            except ImportError:
                state = "unavailable"
            else:
                while True:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked = True
                        state = "acquired"
                        break
                    except OSError as exc:
                        if exc.errno in (errno.EACCES, errno.EAGAIN):
                            if time.monotonic() >= deadline:
                                state = "timeout"
                                break
                            time.sleep(0.01)
                            continue
                        state = "unavailable"
                        break
        yield state
    finally:
        if locked and fh is not None:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass


class ThroughputHistoryStore:
    """
    Thread-safe, atomic local store of historical transfer throughput per CLI operation.

    Stores bounded per-operation samples and robust EWMA item/byte rates to power
    cold-start and Empirical-Bayes predictive ETA calculations across conversion and
    batch commands.
    """

    def __init__(self, path: Optional[str] = None, enabled: bool = True) -> None:
        self.path: Optional[str] = (
            os.path.normpath(os.path.abspath(os.path.expanduser(path))) if (enabled and path) else None
        )
        self.enabled: bool = bool(enabled)
        self._lock = threading.Lock()
        self._profiles: Dict[str, Dict[str, Any]] = {}
        self._persist_blocked: bool = False
        if self.enabled and self.path:
            self._load_locked()

    @classmethod
    def default(cls, override_path: Optional[str] = None, enabled: bool = True) -> "ThroughputHistoryStore":
        if not enabled:
            return cls(path=None, enabled=False)
        if override_path is not None:
            cleaned = override_path.strip()
            if not cleaned or cleaned.lower() in _DISABLED_ENV_VALUES:
                return cls(path=None, enabled=False)
            return cls(path=cleaned, enabled=True)
        resolved = default_history_path()
        return cls(path=resolved, enabled=(resolved is not None))

    def _evict_profiles_locked(self, max_profiles: int = MAX_HISTORY_PROFILES) -> None:
        if len(self._profiles) <= max_profiles:
            return
        if max_profiles <= 0:
            self._profiles.clear()
            return
        ranked = [
            (_profile_sort_key(entry, idx), key)
            for idx, (key, entry) in enumerate(self._profiles.items())
        ]
        ranked.sort(key=lambda item: item[0])
        drop_keys = {key for _, key in ranked[: len(ranked) - max_profiles]}
        self._profiles = {k: v for k, v in self._profiles.items() if k not in drop_keys}

    def _load_locked(self) -> bool:
        self._persist_blocked = False
        if not self.path:
            return True
        lp = win_long_path(self.path)
        if not os.path.isfile(lp):
            return True
        try:
            if os.path.getsize(lp) > MAX_HISTORY_FILE_BYTES:
                self._profiles = {}
                self._persist_blocked = True
                return False
            with open(lp, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            self._profiles = {}
            self._persist_blocked = True
            return False

        if not isinstance(data, dict) or not isinstance(data.get("profiles"), dict):
            self._profiles = {}
            self._persist_blocked = True
            return False

        loaded: Dict[str, Dict[str, Any]] = {}
        for raw_k, raw_v in data["profiles"].items():
            if not isinstance(raw_k, str) or not isinstance(raw_v, dict):
                continue
            k = self._normalize_key(raw_k)
            if not k:
                continue
            entry = dict(raw_v)
            samples = entry.get("recent_samples")
            if isinstance(samples, list):
                entry["recent_samples"] = samples[-MAX_HISTORY_SAMPLES_PER_OP:]
            else:
                entry["recent_samples"] = []
            loaded.pop(k, None)
            loaded[k] = entry
        self._profiles = loaded
        self._evict_profiles_locked()
        return True

    def _save_locked(self) -> None:
        if not self.enabled or not self.path or self._persist_blocked:
            return
        self._evict_profiles_locked()
        payload = {
            "version": HISTORY_SCHEMA_VERSION,
            "updated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "profiles": self._profiles,
        }
        try:
            serialized = json.dumps(payload, indent=2) + "\n"
            encoded_len = len(serialized.encode("utf-8"))
            while encoded_len > MAX_HISTORY_FILE_BYTES and len(self._profiles) > 1:
                target_count = max(1, len(self._profiles) - max(1, len(self._profiles) // 4))
                self._evict_profiles_locked(target_count)
                payload["profiles"] = self._profiles
                serialized = json.dumps(payload, indent=2) + "\n"
                encoded_len = len(serialized.encode("utf-8"))
            if encoded_len > MAX_HISTORY_FILE_BYTES:
                return

            parent = os.path.dirname(os.path.abspath(self.path))
            parent_lp = win_long_path(parent) if parent else "."
            dest_lp = win_long_path(self.path)
            if parent:
                os.makedirs(parent_lp, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(prefix=".m2m_eta_", suffix=".tmp", dir=parent_lp)
            tmp_lp = win_long_path(tmp_path)
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                    f.write(serialized)
                    f.flush()
                    try:
                        os.fsync(f.fileno())
                    except OSError:
                        pass
                os.replace(tmp_lp, dest_lp)
            except Exception:
                try:
                    if os.path.exists(tmp_lp):
                        os.remove(tmp_lp)
                except OSError:
                    pass
        except Exception:
            # Never fail a CLI conversion if the home directory is read-only
            pass

    def _normalize_key(self, operation_key: str) -> str:
        key = (operation_key or "").strip().lower()
        if not key or len(key) > MAX_OPERATION_KEY_LEN:
            return ""
        return key

    def get_profile(self, operation_key: str) -> Optional[ThroughputProfile]:
        """
        Retrieve historical throughput statistics for `operation_key`.
        For compound keys like 'batch:eml', falls back to the base operation ('eml')
        if no batch-specific history has been recorded yet.
        """
        if not self.enabled:
            return None
        key = self._normalize_key(operation_key)
        if not key:
            return None
        with self._lock:
            entry = self._profiles.get(key)
            used_key = key
            if entry is None and ":" in key:
                fallback = key.split(":", 1)[1]
                entry = self._profiles.get(fallback)
                used_key = fallback
            if not isinstance(entry, dict):
                return None
            runs = int(entry.get("runs") or 0)
            if runs <= 0:
                return None
            samples = entry.get("recent_samples") if isinstance(entry.get("recent_samples"), list) else []
            item_rates = [
                r for s in samples if isinstance(s, dict)
                for r in (_safe_pos_float(s.get("item_rate")),) if r is not None
            ]
            byte_rates = [
                r for s in samples if isinstance(s, dict)
                for r in (_safe_pos_float(s.get("byte_rate")),) if r is not None
            ]
            cv = _compute_cv(item_rates) if len(item_rates) >= 2 else _compute_cv(byte_rates)
            return ThroughputProfile(
                operation_key=used_key,
                runs=runs,
                ewma_item_rate=_safe_pos_float(entry.get("ewma_item_rate")),
                ewma_byte_rate=_safe_pos_float(entry.get("ewma_byte_rate")),
                avg_bytes_per_item=_safe_pos_float(entry.get("avg_bytes_per_item")),
                avg_duration_sec=_safe_pos_float(entry.get("avg_duration_sec")),
                rate_cv=cv,
            )

    def record_run(
        self,
        operation_key: str,
        items: int,
        bytes_done: int,
        duration_sec: float,
    ) -> Optional[ThroughputProfile]:
        """Record a completed run's throughput metrics and persist atomically."""
        if not self.enabled:
            return None
        key = self._normalize_key(operation_key)
        if not key:
            return None
        if not math.isfinite(duration_sec) or duration_sec < 0.001:
            return None
        items_i = max(0, int(items))
        bytes_i = max(0, int(bytes_done))
        if items_i <= 0 and bytes_i <= 0:
            return None

        raw_item_rate = (items_i / duration_sec) if items_i > 0 else None
        raw_byte_rate = (bytes_i / duration_sec) if bytes_i > 0 else None
        raw_bpi = (bytes_i / items_i) if (items_i > 0 and bytes_i > 0) else None

        def _apply_run_locked() -> None:
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            entry = self._profiles.get(key)
            if not isinstance(entry, dict):
                entry = {
                    "runs": 0,
                    "ewma_item_rate": None,
                    "ewma_byte_rate": None,
                    "avg_bytes_per_item": None,
                    "avg_duration_sec": None,
                    "recent_samples": [],
                }

            samples = entry.get("recent_samples")
            if not isinstance(samples, list):
                samples = []

            prev_runs = int(entry.get("runs") or 0)
            alpha = max(0.25, 1.0 / (prev_runs + 1))

            if raw_item_rate is not None:
                hist_item_rates = [
                    r for s in samples if isinstance(s, dict)
                    for r in (_safe_pos_float(s.get("item_rate")),) if r is not None
                ]
                adj_item_rate = _winsorize_rate(raw_item_rate, hist_item_rates)
                prev_ir = _safe_pos_float(entry.get("ewma_item_rate"))
                entry["ewma_item_rate"] = (
                    adj_item_rate if prev_ir is None else ((1.0 - alpha) * prev_ir + alpha * adj_item_rate)
                )

            if raw_byte_rate is not None:
                hist_byte_rates = [
                    r for s in samples if isinstance(s, dict)
                    for r in (_safe_pos_float(s.get("byte_rate")),) if r is not None
                ]
                adj_byte_rate = _winsorize_rate(raw_byte_rate, hist_byte_rates)
                prev_br = _safe_pos_float(entry.get("ewma_byte_rate"))
                entry["ewma_byte_rate"] = (
                    adj_byte_rate if prev_br is None else ((1.0 - alpha) * prev_br + alpha * adj_byte_rate)
                )

            if raw_bpi is not None:
                prev_bpi = _safe_pos_float(entry.get("avg_bytes_per_item"))
                entry["avg_bytes_per_item"] = (
                    raw_bpi if prev_bpi is None else ((1.0 - alpha) * prev_bpi + alpha * raw_bpi)
                )

            prev_dur = _safe_pos_float(entry.get("avg_duration_sec"))
            entry["avg_duration_sec"] = (
                duration_sec if prev_dur is None else ((1.0 - alpha) * prev_dur + alpha * duration_sec)
            )

            entry["runs"] = prev_runs + 1
            entry["updated_at_utc"] = now_iso
            samples.append({
                "items": items_i,
                "bytes": bytes_i,
                "duration_sec": round(duration_sec, 4),
                "item_rate": round(raw_item_rate, 4) if raw_item_rate is not None else None,
                "byte_rate": round(raw_byte_rate, 2) if raw_byte_rate is not None else None,
                "recorded_at_utc": now_iso,
            })
            if len(samples) > MAX_HISTORY_SAMPLES_PER_OP:
                samples = samples[-MAX_HISTORY_SAMPLES_PER_OP:]
            entry["recent_samples"] = samples
            self._profiles.pop(key, None)
            self._profiles[key] = entry
            self._evict_profiles_locked()

        with self._lock:
            if self.path:
                with _history_file_lock(self.path) as lock_state:
                    if lock_state == "timeout":
                        return None
                    if not self._load_locked():
                        return None
                    _apply_run_locked()
                    self._save_locked()
            else:
                _apply_run_locked()

        return self.get_profile(key)


# ----------------------- Empirical-Bayes Predictive ETA Algorithm -----------------------

@dataclass(frozen=True)
class EtaPrediction:
    """Structured predictive ETA output with uncertainty bounds and provenance."""

    eta_sec: Optional[float]
    eta_low_sec: Optional[float] = None
    eta_high_sec: Optional[float] = None
    remaining_items: Optional[int] = None
    remaining_bytes: Optional[int] = None
    effective_item_rate: Optional[float] = None
    effective_byte_rate: Optional[float] = None
    historical_item_rate: Optional[float] = None
    historical_byte_rate: Optional[float] = None
    prior_weight: float = 0.0
    confidence: str = "none"  # "historical" | "low" | "medium" | "high" | "none"
    basis: str = "none"       # "items" | "bytes" | "items+bytes" | "batch_dag" | "none"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "eta_sec": round(self.eta_sec, 3) if self.eta_sec is not None else None,
            "eta_low_sec": round(self.eta_low_sec, 3) if self.eta_low_sec is not None else None,
            "eta_high_sec": round(self.eta_high_sec, 3) if self.eta_high_sec is not None else None,
            "remaining_items": self.remaining_items,
            "remaining_bytes": self.remaining_bytes,
            "effective_item_rate": round(self.effective_item_rate, 3) if self.effective_item_rate is not None else None,
            "effective_byte_rate": round(self.effective_byte_rate, 2) if self.effective_byte_rate is not None else None,
            "historical_item_rate": round(self.historical_item_rate, 3) if self.historical_item_rate is not None else None,
            "historical_byte_rate": round(self.historical_byte_rate, 2) if self.historical_byte_rate is not None else None,
            "prior_weight": round(self.prior_weight, 4),
            "confidence": self.confidence,
            "basis": self.basis,
        }


def compute_predictive_eta(
    completed_items: int,
    total_items: Optional[int],
    bytes_done: int = 0,
    total_bytes: Optional[int] = None,
    elapsed_sec: float = 0.0,
    recent_item_rate: Optional[float] = None,
    recent_byte_rate: Optional[float] = None,
    ewma_item_rate: Optional[float] = None,
    ewma_byte_rate: Optional[float] = None,
    historical_profile: Optional[ThroughputProfile] = None,
    rate_cv: Optional[float] = None,
    prior_strength: float = 3.0,
) -> EtaPrediction:
    """
    Predict remaining time using Empirical-Bayes shrinkage between historical transfer
    throughput and live session velocity (overall + online EWMA), combining item-count
    and byte-size remaining workloads whenever both are available.
    """
    rem_items: Optional[int] = (
        max(0, int(total_items) - max(0, int(completed_items)))
        if (total_items is not None and total_items > 0)
        else None
    )
    rem_bytes: Optional[int] = (
        max(0, int(total_bytes) - max(0, int(bytes_done)))
        if (total_bytes is not None and total_bytes > 0)
        else None
    )

    hist_item_rate = historical_profile.ewma_item_rate if historical_profile else None
    hist_byte_rate = historical_profile.ewma_byte_rate if historical_profile else None
    hist_runs = historical_profile.runs if historical_profile else 0

    # Immediate completion check
    if rem_items == 0 and (total_items is not None and total_items > 0):
        return EtaPrediction(
            eta_sec=0.0,
            eta_low_sec=0.0,
            eta_high_sec=0.0,
            remaining_items=0,
            remaining_bytes=rem_bytes,
            historical_item_rate=hist_item_rate,
            historical_byte_rate=hist_byte_rate,
            prior_weight=0.0,
            confidence="high",
            basis="items",
        )
    if rem_items is None and rem_bytes == 0 and (total_bytes is not None and total_bytes > 0):
        return EtaPrediction(
            eta_sec=0.0,
            eta_low_sec=0.0,
            eta_high_sec=0.0,
            remaining_items=None,
            remaining_bytes=0,
            historical_item_rate=hist_item_rate,
            historical_byte_rate=hist_byte_rate,
            prior_weight=0.0,
            confidence="high",
            basis="bytes",
        )

    # Live session rates (overall + trend velocity)
    safe_elapsed = elapsed_sec if (math.isfinite(elapsed_sec) and elapsed_sec > 0) else 0.0
    overall_item_rate = (completed_items / safe_elapsed) if (safe_elapsed > 0 and completed_items > 0) else None
    overall_byte_rate = (bytes_done / safe_elapsed) if (safe_elapsed > 0 and bytes_done > 0) else None

    trend_item_rate = _safe_pos_float(ewma_item_rate) or _safe_pos_float(recent_item_rate)
    trend_byte_rate = _safe_pos_float(ewma_byte_rate) or _safe_pos_float(recent_byte_rate)

    live_item_rate: Optional[float] = None
    if overall_item_rate is not None:
        live_item_rate = (
            (overall_item_rate * 0.55) + (trend_item_rate * 0.45)
            if trend_item_rate is not None
            else overall_item_rate
        )

    live_byte_rate: Optional[float] = None
    if overall_byte_rate is not None:
        live_byte_rate = (
            (overall_byte_rate * 0.55) + (trend_byte_rate * 0.45)
            if trend_byte_rate is not None
            else overall_byte_rate
        )

    # Compute live evidence score for smooth Empirical-Bayes prior decay
    time_evidence = safe_elapsed / 2.5
    if total_items is not None and total_items > 0:
        progress_evidence = (completed_items / total_items) * 20.0
    elif total_bytes is not None and total_bytes > 0 and bytes_done > 0:
        progress_evidence = (bytes_done / total_bytes) * 20.0
    else:
        progress_evidence = completed_items / 25.0
    live_evidence = max(0.0, time_evidence + progress_evidence)

    has_history = (hist_item_rate is not None) or (hist_byte_rate is not None)
    if has_history and prior_strength > 0:
        maturity = min(1.0, (hist_runs + 1.0) / 4.0)
        eff_prior = prior_strength * maturity
        w_hist = eff_prior / (eff_prior + live_evidence) if (eff_prior + live_evidence) > 0 else 0.0
    else:
        w_hist = 0.0

    # Blend historical prior + live session rate
    def _blend(hist_r: Optional[float], live_r: Optional[float]) -> Optional[float]:
        if hist_r is not None and live_r is not None:
            return (w_hist * hist_r) + ((1.0 - w_hist) * live_r)
        if live_r is not None:
            return live_r
        if hist_r is not None:
            return hist_r
        return None

    eff_item_rate = _blend(hist_item_rate, live_item_rate)
    eff_byte_rate = _blend(hist_byte_rate, live_byte_rate)

    # Compute item-domain and byte-domain ETAs
    item_eta: Optional[float] = None
    if rem_items is not None and eff_item_rate is not None and eff_item_rate > 0:
        item_eta = rem_items / eff_item_rate

    byte_eta: Optional[float] = None
    if rem_bytes is not None and eff_byte_rate is not None and eff_byte_rate > 0:
        byte_eta = rem_bytes / eff_byte_rate

    eta_sec: Optional[float] = None
    basis = "none"
    if item_eta is not None and byte_eta is not None:
        # Combine item and byte remaining projections (handles mixed-size attachments + per-item overhead)
        eta_sec = (item_eta * 0.55) + (byte_eta * 0.45)
        basis = "items+bytes"
    elif item_eta is not None:
        eta_sec = item_eta
        basis = "items"
    elif byte_eta is not None:
        eta_sec = byte_eta
        basis = "bytes"

    if eta_sec is None:
        return EtaPrediction(
            eta_sec=None,
            remaining_items=rem_items,
            remaining_bytes=rem_bytes,
            effective_item_rate=eff_item_rate,
            effective_byte_rate=eff_byte_rate,
            historical_item_rate=hist_item_rate,
            historical_byte_rate=hist_byte_rate,
            prior_weight=w_hist if has_history else 0.0,
            confidence="none",
            basis="none",
        )

    # Confidence & predictive interval bounds
    eff_cv = rate_cv if (rate_cv is not None and math.isfinite(rate_cv)) else (
        historical_profile.rate_cv if (historical_profile and historical_profile.rate_cv is not None) else None
    )
    has_live = (live_item_rate is not None) or (live_byte_rate is not None)
    if not has_live:
        confidence = "historical"
        spread = min(0.5, max(0.20, eff_cv or 0.30))
    elif live_evidence >= 6.0 and (eff_cv is None or eff_cv <= 0.30):
        confidence = "high"
        spread = min(0.25, max(0.08, eff_cv or 0.12))
    elif live_evidence >= 1.5:
        confidence = "medium"
        spread = min(0.35, max(0.12, eff_cv or 0.20))
    else:
        confidence = "low"
        spread = min(0.45, max(0.18, eff_cv or 0.28))

    eta_rounded = round(max(0.0, eta_sec), 3)
    eta_low = round(max(0.0, eta_rounded * (1.0 - spread)), 3)
    eta_high = round(eta_rounded * (1.0 + spread), 3)

    return EtaPrediction(
        eta_sec=eta_rounded,
        eta_low_sec=eta_low,
        eta_high_sec=eta_high,
        remaining_items=rem_items,
        remaining_bytes=rem_bytes,
        effective_item_rate=eff_item_rate,
        effective_byte_rate=eff_byte_rate,
        historical_item_rate=hist_item_rate,
        historical_byte_rate=hist_byte_rate,
        prior_weight=(w_hist if (has_history and has_live) else (1.0 if (has_history and not has_live) else 0.0)),
        confidence=confidence,
        basis=basis,
    )


# ----------------------- Workload-Aware Predictive Batch ETA -----------------------

@dataclass(frozen=True)
class BatchEtaSnapshot:
    """Predictive time-to-completion snapshot for a queued/concurrent batch DAG run."""

    total_jobs: int
    completed_jobs: int
    remaining_jobs: int
    in_flight_jobs: int
    total_estimated_items: int
    completed_items: int
    remaining_items: int
    total_estimated_bytes: int
    completed_bytes: int
    remaining_bytes: int
    eta_sec: Optional[float]
    eta_low_sec: Optional[float]
    eta_high_sec: Optional[float]
    calibration_factor: float
    confidence: str
    used_historical_throughput: bool

    def to_eta_prediction(self) -> EtaPrediction:
        return EtaPrediction(
            eta_sec=self.eta_sec,
            eta_low_sec=self.eta_low_sec,
            eta_high_sec=self.eta_high_sec,
            remaining_items=self.remaining_items if self.total_estimated_items > 0 else None,
            remaining_bytes=self.remaining_bytes if self.total_estimated_bytes > 0 else None,
            prior_weight=1.0 if (self.completed_jobs == 0 and self.used_historical_throughput) else 0.0,
            confidence=self.confidence,
            basis="batch_dag",
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_jobs": self.total_jobs,
            "completed_jobs": self.completed_jobs,
            "remaining_jobs": self.remaining_jobs,
            "in_flight_jobs": self.in_flight_jobs,
            "total_estimated_items": self.total_estimated_items,
            "completed_items": self.completed_items,
            "remaining_items": self.remaining_items,
            "total_estimated_bytes": self.total_estimated_bytes,
            "completed_bytes": self.completed_bytes,
            "remaining_bytes": self.remaining_bytes,
            "eta_sec": round(self.eta_sec, 3) if self.eta_sec is not None else None,
            "eta_low_sec": round(self.eta_low_sec, 3) if self.eta_low_sec is not None else None,
            "eta_high_sec": round(self.eta_high_sec, 3) if self.eta_high_sec is not None else None,
            "calibration_factor": round(self.calibration_factor, 3),
            "confidence": self.confidence,
            "used_historical_throughput": self.used_historical_throughput,
        }


class BatchEtaPredictor:
    """
    Concurrency- and DAG-aware predictive ETA estimator for `mail_batch.py`.

    Uses pre-flight workload estimation (remaining items and bytes per queued job),
    historical transfer throughput from `ThroughputHistoryStore`, live runtime
    calibration as jobs finish, and parallel makespan simulation (respecting
    dependencies and single-threaded Outlook PST serialization).
    """

    def __init__(
        self,
        jobs: Sequence[Dict[str, Any]],
        concurrency: int = 1,
        history_store: Optional[ThroughputHistoryStore] = None,
        workloads: Optional[Dict[str, WorkloadEstimate]] = None,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self._lock = threading.Lock()
        # perf_counter: monotonic and high-resolution on every platform. Before Python 3.13,
        # time.monotonic() on Windows ticks every ~15.6 ms, so short runs measured 0 s.
        self._clock = clock or time.perf_counter
        self.concurrency = max(1, int(concurrency))
        self.history_store = history_store
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._workloads: Dict[str, WorkloadEstimate] = {}
        self._base_pred_sec: Dict[str, float] = {}
        self._has_hist_pred: Dict[str, bool] = {}
        self._status: Dict[str, str] = {}  # "pending" | "running" | "done" | "skipped"
        self._started_at: Dict[str, float] = {}
        self._actual_dur: Dict[str, float] = {}
        self._completed_items: int = 0
        self._completed_bytes: int = 0
        self._calibration_factor: float = 1.0
        self._calib_samples: int = 0
        self._live_avg_job_sec: Optional[float] = None
        self._start_ts: float = self._clock()

        for j in jobs:
            jid = str(j["id"])
            self._jobs[jid] = {
                "id": jid,
                "target_format": str(j.get("target_format") or "eml").lower(),
                "source": str(j.get("source") or ""),
                "depends_on": list(j.get("depends_on") or []),
            }
            if workloads and jid in workloads:
                w = workloads[jid]
            else:
                src = self._jobs[jid]["source"]
                w = estimate_workload(src) if (src and os.path.exists(win_long_path(src))) else WorkloadEstimate()
            self._workloads[jid] = w
            pred_s, used_hist = self._estimate_job_duration(self._jobs[jid]["target_format"], w)
            self._base_pred_sec[jid] = pred_s
            self._has_hist_pred[jid] = used_hist
            self._status[jid] = "pending"

    def _estimate_job_duration(self, target_format: str, workload: WorkloadEstimate) -> Tuple[float, bool]:
        profile = self.history_store.get_profile(f"batch:{target_format}") if self.history_store else None
        if profile is None:
            return 0.0, False

        item_est: Optional[float] = None
        if workload.total_items is not None and workload.total_items > 0 and profile.ewma_item_rate:
            item_est = workload.total_items / profile.ewma_item_rate

        byte_est: Optional[float] = None
        if (
            workload.total_bytes is not None
            and workload.total_bytes > 0
            and not workload.is_compressed
            and profile.ewma_byte_rate
        ):
            byte_est = workload.total_bytes / profile.ewma_byte_rate

        if item_est is not None and byte_est is not None:
            return max(0.05, (item_est * 0.55) + (byte_est * 0.45)), True
        if item_est is not None:
            return max(0.05, item_est), True
        if byte_est is not None:
            return max(0.05, byte_est), True
        if profile.avg_duration_sec is not None:
            return max(0.05, profile.avg_duration_sec), True
        return 0.0, False

    def refresh_job_workload(self, job_id: str) -> None:
        """Re-estimate workload right before starting a job whose source was produced by a dependency."""
        with self._lock:
            j = self._jobs.get(job_id)
            if not j:
                return
            w = self._workloads.get(job_id, WorkloadEstimate())
            if w.total_items is None and w.total_bytes is None and j["source"]:
                if os.path.exists(win_long_path(j["source"])):
                    new_w = estimate_workload(j["source"])
                    self._workloads[job_id] = new_w
                    pred_s, used_hist = self._estimate_job_duration(j["target_format"], new_w)
                    if pred_s > 0:
                        self._base_pred_sec[job_id] = pred_s
                        self._has_hist_pred[job_id] = used_hist

    def mark_started(self, job_id: str) -> None:
        self.refresh_job_workload(job_id)
        with self._lock:
            if job_id in self._status:
                self._status[job_id] = "running"
                self._started_at[job_id] = self._clock()

    def mark_skipped(self, job_id: str) -> None:
        with self._lock:
            if job_id in self._status:
                self._status[job_id] = "skipped"

    def mark_completed(
        self,
        job_id: str,
        duration_sec: float,
        succeeded: bool = True,
        items_processed: Optional[int] = None,
        bytes_processed: Optional[int] = None,
        record_history: bool = True,
    ) -> None:
        with self._lock:
            if job_id not in self._status:
                return
            self._status[job_id] = "done"
            dur = max(0.001, float(duration_sec)) if (math.isfinite(duration_sec) and duration_sec > 0) else 0.001
            self._actual_dur[job_id] = dur

            w = self._workloads.get(job_id, WorkloadEstimate())
            eff_items = items_processed if (items_processed is not None and items_processed > 0) else (w.total_items or 0)
            eff_bytes = bytes_processed if (bytes_processed is not None and bytes_processed > 0) else (w.total_bytes or 0)
            self._completed_items += eff_items
            self._completed_bytes += eff_bytes

            # Update live mean job duration
            if self._live_avg_job_sec is None:
                self._live_avg_job_sec = dur
            else:
                self._live_avg_job_sec = (0.65 * self._live_avg_job_sec) + (0.35 * dur)

            # Update live calibration ratio when this job had a historical prediction
            base_pred = self._base_pred_sec.get(job_id, 0.0)
            if base_pred > 0.01 and self._has_hist_pred.get(job_id, False):
                ratio = max(0.2, min(5.0, dur / base_pred))
                self._calib_samples += 1
                alpha = max(0.3, 1.0 / (self._calib_samples + 1))
                self._calibration_factor = ((1.0 - alpha) * self._calibration_factor) + (alpha * ratio)

            fmt = self._jobs[job_id]["target_format"]

        # Persist throughput history outside self._lock
        if succeeded and record_history and self.history_store and (eff_items > 0 or eff_bytes > 0):
            self.history_store.record_run(
                operation_key=f"batch:{fmt}",
                items=eff_items,
                bytes_done=eff_bytes,
                duration_sec=dur,
            )

    def _effective_job_duration_locked(self, jid: str) -> Optional[float]:
        base = self._base_pred_sec.get(jid, 0.0)
        if base > 0:
            return max(0.05, base * self._calibration_factor)
        if self._live_avg_job_sec is not None:
            return max(0.05, self._live_avg_job_sec)
        return None

    def predict(self) -> BatchEtaSnapshot:
        """Compute a concurrency- and dependency-aware predictive ETA snapshot for remaining jobs."""
        with self._lock:
            now = self._clock()
            total_jobs = len(self._jobs)
            completed_jobs = sum(1 for st in self._status.values() if st in ("done", "skipped"))
            in_flight_ids = [jid for jid, st in self._status.items() if st == "running"]
            pending_ids = [jid for jid, st in self._status.items() if st == "pending"]
            remaining_jobs = len(in_flight_ids) + len(pending_ids)

            total_est_items = sum((w.total_items or 0) for w in self._workloads.values())
            total_est_bytes = sum((w.total_bytes or 0) for w in self._workloads.values())
            rem_items = sum(
                (self._workloads[jid].total_items or 0)
                for jid, st in self._status.items()
                if st in ("pending", "running")
            )
            rem_bytes = sum(
                (self._workloads[jid].total_bytes or 0)
                for jid, st in self._status.items()
                if st in ("pending", "running")
            )
            used_hist = any(self._has_hist_pred.values())

            if remaining_jobs == 0:
                return BatchEtaSnapshot(
                    total_jobs=total_jobs,
                    completed_jobs=completed_jobs,
                    remaining_jobs=0,
                    in_flight_jobs=0,
                    total_estimated_items=total_est_items,
                    completed_items=self._completed_items,
                    remaining_items=0,
                    total_estimated_bytes=total_est_bytes,
                    completed_bytes=self._completed_bytes,
                    remaining_bytes=0,
                    eta_sec=0.0,
                    eta_low_sec=0.0,
                    eta_high_sec=0.0,
                    calibration_factor=self._calibration_factor,
                    confidence="high",
                    used_historical_throughput=used_hist,
                )

            # Check if we can estimate durations for remaining jobs
            rem_durations: Dict[str, float] = {}
            missing_estimate = False
            for jid in in_flight_ids:
                est_total = self._effective_job_duration_locked(jid)
                if est_total is None:
                    missing_estimate = True
                    break
                elapsed_j = max(0.0, now - self._started_at.get(jid, now))
                if elapsed_j < est_total:
                    rem_durations[jid] = max(0.1, est_total - elapsed_j)
                else:
                    # Smooth overrun extension when a job takes longer than initially predicted
                    rem_durations[jid] = max(0.5, elapsed_j * 0.25)

            if not missing_estimate:
                for jid in pending_ids:
                    est_d = self._effective_job_duration_locked(jid)
                    if est_d is None:
                        missing_estimate = True
                        break
                    rem_durations[jid] = est_d

            if missing_estimate:
                # Fallback to simple live job-rate if we have completed jobs but no workload/history estimates
                elapsed_all = max(0.0, now - self._start_ts)
                done_real = sum(1 for st in self._status.values() if st == "done")
                if done_real > 0 and elapsed_all > 0:
                    fallback_eta = (remaining_jobs / (done_real / elapsed_all))
                    return BatchEtaSnapshot(
                        total_jobs=total_jobs,
                        completed_jobs=completed_jobs,
                        remaining_jobs=remaining_jobs,
                        in_flight_jobs=len(in_flight_ids),
                        total_estimated_items=total_est_items,
                        completed_items=self._completed_items,
                        remaining_items=rem_items,
                        total_estimated_bytes=total_est_bytes,
                        completed_bytes=self._completed_bytes,
                        remaining_bytes=rem_bytes,
                        eta_sec=round(fallback_eta, 3),
                        eta_low_sec=round(fallback_eta * 0.7, 3),
                        eta_high_sec=round(fallback_eta * 1.35, 3),
                        calibration_factor=self._calibration_factor,
                        confidence="low",
                        used_historical_throughput=False,
                    )
                return BatchEtaSnapshot(
                    total_jobs=total_jobs,
                    completed_jobs=completed_jobs,
                    remaining_jobs=remaining_jobs,
                    in_flight_jobs=len(in_flight_ids),
                    total_estimated_items=total_est_items,
                    completed_items=self._completed_items,
                    remaining_items=rem_items,
                    total_estimated_bytes=total_est_bytes,
                    completed_bytes=self._completed_bytes,
                    remaining_bytes=rem_bytes,
                    eta_sec=None,
                    eta_low_sec=None,
                    eta_high_sec=None,
                    calibration_factor=self._calibration_factor,
                    confidence="none",
                    used_historical_throughput=False,
                )

            # Simulate parallel DAG makespan across `self.concurrency` worker slots
            # (with PST jobs serialized onto a single exclusive PST lock timeline)
            finish_times: Dict[str, float] = {
                jid: 0.0 for jid, st in self._status.items() if st in ("done", "skipped")
            }
            worker_avail: List[float] = [0.0] * self.concurrency
            pst_avail: float = 0.0

            # Assign currently running jobs first
            for idx, jid in enumerate(in_flight_ids):
                dur = rem_durations[jid]
                slot = idx % self.concurrency
                if self._jobs[jid]["target_format"] == "pst":
                    start_t = max(worker_avail[slot], pst_avail)
                    end_t = start_t + dur
                    pst_avail = end_t
                else:
                    start_t = worker_avail[slot]
                    end_t = start_t + dur
                worker_avail[slot] = end_t
                finish_times[jid] = end_t

            # Greedy DAG schedule of remaining pending jobs (longest predicted first when ready)
            unscheduled = set(pending_ids)
            guard = len(unscheduled) + 2
            while unscheduled and guard > 0:
                guard -= 1
                ready = [
                    jid for jid in unscheduled
                    if all(dep in finish_times for dep in self._jobs[jid]["depends_on"])
                ]
                if not ready:
                    # Safety fallback if a dependency isn't in this subset
                    ready = list(unscheduled)
                ready.sort(key=lambda jid: rem_durations.get(jid, 0.0), reverse=True)
                for jid in ready:
                    unscheduled.remove(jid)
                    dep_ready = max(
                        (finish_times.get(dep, 0.0) for dep in self._jobs[jid]["depends_on"]),
                        default=0.0,
                    )
                    # Pick earliest-free worker slot
                    slot_idx = min(range(self.concurrency), key=lambda i: worker_avail[i])
                    start_t = max(worker_avail[slot_idx], dep_ready)
                    if self._jobs[jid]["target_format"] == "pst":
                        start_t = max(start_t, pst_avail)
                        end_t = start_t + rem_durations[jid]
                        pst_avail = end_t
                    else:
                        end_t = start_t + rem_durations[jid]
                    worker_avail[slot_idx] = end_t
                    finish_times[jid] = end_t

            makespan = max(finish_times.values(), default=0.0)
            done_real = sum(1 for st in self._status.values() if st == "done")
            if done_real == 0 and used_hist:
                confidence = "historical"
                spread = 0.30
            elif self._calib_samples >= 2:
                confidence = "high"
                spread = 0.15
            elif done_real >= 1 or used_hist:
                confidence = "medium"
                spread = 0.22
            else:
                confidence = "low"
                spread = 0.35

            eta_r = round(max(0.0, makespan), 3)
            return BatchEtaSnapshot(
                total_jobs=total_jobs,
                completed_jobs=completed_jobs,
                remaining_jobs=remaining_jobs,
                in_flight_jobs=len(in_flight_ids),
                total_estimated_items=total_est_items,
                completed_items=self._completed_items,
                remaining_items=rem_items,
                total_estimated_bytes=total_est_bytes,
                completed_bytes=self._completed_bytes,
                remaining_bytes=rem_bytes,
                eta_sec=eta_r,
                eta_low_sec=round(max(0.0, eta_r * (1.0 - spread)), 3),
                eta_high_sec=round(eta_r * (1.0 + spread), 3),
                calibration_factor=self._calibration_factor,
                confidence=confidence,
                used_historical_throughput=used_hist,
            )


# ----------------------- CLI Progress Tracker -----------------------

@dataclass(frozen=True)
class ProgressSnapshot:
    """Immutable point-in-time snapshot of CLI progress and predictive ETA metrics."""

    label: str
    unit: str
    completed: int
    total: Optional[int]
    bytes_done: int
    total_bytes: Optional[int]
    percent: Optional[float]
    elapsed_sec: float
    item_rate: float
    byte_rate: float
    eta_sec: Optional[float]
    eta_utc: Optional[str]
    detail: str
    finished: bool
    remaining_items: Optional[int] = None
    eta_low_sec: Optional[float] = None
    eta_high_sec: Optional[float] = None
    eta_confidence: str = "none"
    eta_basis: str = "none"
    prior_weight: float = 0.0
    historical_item_rate: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "label": self.label,
            "unit": self.unit,
            "completed": self.completed,
            "total": self.total,
            "remaining_items": self.remaining_items,
            "bytes_done": self.bytes_done,
            "total_bytes": self.total_bytes,
            "percent": round(self.percent, 2) if self.percent is not None else None,
            "elapsed_sec": round(self.elapsed_sec, 3),
            "item_rate": round(self.item_rate, 2),
            "byte_rate": round(self.byte_rate, 2),
            "eta_sec": round(self.eta_sec, 3) if self.eta_sec is not None else None,
            "eta_low_sec": round(self.eta_low_sec, 3) if self.eta_low_sec is not None else None,
            "eta_high_sec": round(self.eta_high_sec, 3) if self.eta_high_sec is not None else None,
            "eta_utc": self.eta_utc,
            "eta_confidence": self.eta_confidence,
            "eta_basis": self.eta_basis,
            "prior_weight": round(self.prior_weight, 4),
            "historical_item_rate": round(self.historical_item_rate, 3) if self.historical_item_rate is not None else None,
            "detail": self.detail,
            "finished": self.finished,
        }


class CliProgressTracker:
    """
    Thread-safe, TTY-aware CLI progress bar and predictive time-to-completion tracker.

    - Uses Empirical-Bayes predictive ETA blending persistent historical transfer
      throughput (`ThroughputHistoryStore`) with live overall + online EWMA velocity
      across remaining item counts and remaining bytes.
    - On interactive TTY streams, renders a single-line overwriting progress bar
      throttled to `min_interval_sec` (default 0.2s) so tight message loops stay fast.
    - On non-TTY streams (piped output, CI logs, redirected files), writes clean
      newline-terminated progress lines at `update_every` items or `non_tty_interval_sec`.
    """

    def __init__(
        self,
        label: str,
        unit: str = "msg",
        total: Optional[int] = None,
        total_bytes: Optional[int] = None,
        enabled: bool = True,
        stream: Optional[TextIO] = None,
        min_interval_sec: float = 0.2,
        non_tty_interval_sec: float = 5.0,
        update_every: int = 0,
        bar_width: int = 20,
        clock: Optional[Callable[[], float]] = None,
        is_tty: Optional[bool] = None,
        operation_key: Optional[str] = None,
        history_store: Optional[ThroughputHistoryStore] = None,
        use_history: bool = True,
        record_history: bool = True,
        ewma_alpha: float = 0.30,
    ) -> None:
        self.label = label
        self.unit = unit
        self.total = total if (total is not None and total > 0) else None
        self.total_bytes = total_bytes if (total_bytes is not None and total_bytes > 0) else None
        self.enabled = bool(enabled)
        self.stream: TextIO = stream if stream is not None else sys.stdout
        self.min_interval_sec = max(0.0, float(min_interval_sec))
        self.non_tty_interval_sec = max(0.0, float(non_tty_interval_sec))
        self.update_every = max(0, int(update_every))
        self.bar_width = max(8, int(bar_width))
        # perf_counter: see BatchEtaPredictor. A coarse clock made fast conversions measure
        # 0 s, so their throughput was never recorded to the ETA history file.
        self._clock: Callable[[], float] = clock or time.perf_counter
        self._ewma_alpha: float = max(0.05, min(0.95, float(ewma_alpha)))

        self.operation_key: Optional[str] = operation_key.strip().lower() if operation_key else None
        self.record_history: bool = bool(record_history)
        if history_store is not None:
            self.history_store: Optional[ThroughputHistoryStore] = history_store
        elif self.operation_key and use_history:
            self.history_store = ThroughputHistoryStore.default()
        else:
            self.history_store = None

        self._historical_profile: Optional[ThroughputProfile] = (
            self.history_store.get_profile(self.operation_key)
            if (self.history_store is not None and self.operation_key)
            else None
        )

        if is_tty is not None:
            self._is_tty = bool(is_tty)
        else:
            try:
                self._is_tty = bool(hasattr(self.stream, "isatty") and self.stream.isatty())
            except Exception:
                self._is_tty = False

        self._lock = threading.Lock()
        self._start_ts: float = self._clock()
        self._last_render_ts: float = self._start_ts
        self._completed: int = 0
        self._bytes_done: int = 0
        self._detail: str = ""
        self._finished: bool = False
        self._has_active_tty_line: bool = False
        self._last_tty_len: int = 0

        # Sliding window of (ts, completed, bytes_done) + online EWMA velocity
        self._history: Deque[Tuple[float, int, int]] = deque(maxlen=16)
        self._history.append((self._start_ts, 0, 0))
        self._ewma_item_rate: Optional[float] = None
        self._ewma_byte_rate: Optional[float] = None
        self._interval_item_rates: Deque[float] = deque(maxlen=16)
        self._interval_byte_rates: Deque[float] = deque(maxlen=16)
        self._override_prediction: Optional[EtaPrediction] = None

    def __enter__(self) -> "CliProgressTracker":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if not self._finished:
            status = "Interrupted" if exc_type is KeyboardInterrupt else ("Failed" if exc_type else "Done")
            self.finish(status=status)

    def set_total(
        self,
        total: Optional[int] = None,
        total_bytes: Optional[int] = None,
    ) -> None:
        """Update known total items and/or total bytes dynamically."""
        with self._lock:
            if total is not None:
                self.total = total if total > 0 else None
            if total_bytes is not None:
                self.total_bytes = total_bytes if total_bytes > 0 else None

    def set_override_prediction(self, prediction: Optional[EtaPrediction]) -> None:
        """Inject an external predictive ETA (e.g. concurrency-aware BatchEtaPredictor)."""
        with self._lock:
            self._override_prediction = prediction

    def update(
        self,
        delta: int = 1,
        bytes_delta: int = 0,
        completed: Optional[int] = None,
        bytes_done: Optional[int] = None,
        detail: Optional[str] = None,
        force: bool = False,
        eta_override: Optional[EtaPrediction] = None,
    ) -> None:
        """Advance progress counters, update EWMA velocity, and render if cadence threshold is met."""
        with self._lock:
            now = self._clock()
            if completed is not None:
                self._completed = max(0, int(completed))
            else:
                self._completed = max(0, self._completed + int(delta))

            if bytes_done is not None:
                self._bytes_done = max(0, int(bytes_done))
            elif bytes_delta:
                self._bytes_done = max(0, self._bytes_done + int(bytes_delta))

            if detail is not None:
                self._detail = detail
            if eta_override is not None:
                self._override_prediction = eta_override

            # Update sliding window & online EWMA velocity on meaningful time/count intervals
            last_ts, last_c, last_b = self._history[-1]
            dt = now - last_ts
            dc = self._completed - last_c
            db = self._bytes_done - last_b
            if dt >= 0.25 or (dt > 0 and (dc >= 50 or force)):
                if dt > 0:
                    if dc > 0:
                        inst_ir = dc / dt
                        self._interval_item_rates.append(inst_ir)
                        self._ewma_item_rate = (
                            inst_ir
                            if self._ewma_item_rate is None
                            else ((1.0 - self._ewma_alpha) * self._ewma_item_rate + self._ewma_alpha * inst_ir)
                        )
                    if db > 0:
                        inst_br = db / dt
                        self._interval_byte_rates.append(inst_br)
                        self._ewma_byte_rate = (
                            inst_br
                            if self._ewma_byte_rate is None
                            else ((1.0 - self._ewma_alpha) * self._ewma_byte_rate + self._ewma_alpha * inst_br)
                        )
                self._history.append((now, self._completed, self._bytes_done))

            if not self.enabled:
                return

            should_render = force
            if not should_render:
                if self._is_tty:
                    should_render = (now - self._last_render_ts) >= self.min_interval_sec
                else:
                    if self.update_every > 0 and self._completed > 0 and (self._completed % self.update_every == 0):
                        should_render = True
                    elif self.non_tty_interval_sec > 0 and (now - self._last_render_ts) >= self.non_tty_interval_sec:
                        should_render = True

            if should_render:
                self._render_locked(now=now, final=False)

    def snapshot(self) -> ProgressSnapshot:
        """Return a thread-safe immutable snapshot of current progress and predictive ETA."""
        with self._lock:
            return self._build_snapshot_locked(self._clock())

    def _compute_recent_rates_locked(self, now: float) -> Tuple[Optional[float], Optional[float]]:
        if len(self._history) < 2:
            return None, None
        oldest_ts, oldest_c, oldest_b = self._history[0]
        dt = now - oldest_ts
        if dt <= 0:
            return None, None
        dc = self._completed - oldest_c
        db = self._bytes_done - oldest_b
        recent_item_rate = (dc / dt) if dc > 0 else None
        recent_byte_rate = (db / dt) if db > 0 else None
        return recent_item_rate, recent_byte_rate

    def _build_snapshot_locked(self, now: float) -> ProgressSnapshot:
        elapsed = max(0.0, now - self._start_ts)
        item_rate = (self._completed / elapsed) if elapsed > 0 and self._completed > 0 else 0.0
        byte_rate = (self._bytes_done / elapsed) if elapsed > 0 and self._bytes_done > 0 else 0.0
        recent_item_rate, recent_byte_rate = self._compute_recent_rates_locked(now)

        percent: Optional[float] = None
        if self.total is not None and self.total > 0:
            percent = min(100.0, (self._completed / self.total) * 100.0)
        elif self.total_bytes is not None and self.total_bytes > 0 and self._bytes_done > 0:
            percent = min(100.0, (self._bytes_done / self.total_bytes) * 100.0)

        if self._finished:
            rem_items = 0 if (self.total is not None and self.total > 0) else None
            pred = EtaPrediction(
                eta_sec=0.0,
                eta_low_sec=0.0,
                eta_high_sec=0.0,
                remaining_items=rem_items,
                remaining_bytes=0 if (self.total_bytes is not None and self.total_bytes > 0) else None,
                effective_item_rate=item_rate if item_rate > 0 else None,
                effective_byte_rate=byte_rate if byte_rate > 0 else None,
                historical_item_rate=(self._historical_profile.ewma_item_rate if self._historical_profile else None),
                historical_byte_rate=(self._historical_profile.ewma_byte_rate if self._historical_profile else None),
                prior_weight=0.0,
                confidence="high",
                basis="items" if self.total else ("bytes" if self.total_bytes else "none"),
            )
        elif self._override_prediction is not None:
            pred = self._override_prediction
        else:
            live_cv = _compute_cv(self._interval_item_rates) or _compute_cv(self._interval_byte_rates)
            pred = compute_predictive_eta(
                completed_items=self._completed,
                total_items=self.total,
                bytes_done=self._bytes_done,
                total_bytes=self.total_bytes,
                elapsed_sec=elapsed,
                recent_item_rate=recent_item_rate,
                recent_byte_rate=recent_byte_rate,
                ewma_item_rate=self._ewma_item_rate,
                ewma_byte_rate=self._ewma_byte_rate,
                historical_profile=self._historical_profile,
                rate_cv=live_cv,
            )

        eta_sec = pred.eta_sec
        eta_utc: Optional[str] = None
        if eta_sec is not None and not self._finished:
            try:
                est_dt = datetime.now(timezone.utc) + timedelta(seconds=eta_sec)
                eta_utc = est_dt.strftime("%H:%M:%S UTC")
            except Exception:
                eta_utc = None

        return ProgressSnapshot(
            label=self.label,
            unit=self.unit,
            completed=self._completed,
            total=self.total,
            bytes_done=self._bytes_done,
            total_bytes=self.total_bytes,
            percent=percent,
            elapsed_sec=elapsed,
            item_rate=item_rate,
            byte_rate=byte_rate,
            eta_sec=eta_sec,
            eta_utc=eta_utc,
            detail=self._detail,
            finished=self._finished,
            remaining_items=pred.remaining_items,
            eta_low_sec=pred.eta_low_sec,
            eta_high_sec=pred.eta_high_sec,
            eta_confidence=pred.confidence,
            eta_basis=pred.basis,
            prior_weight=pred.prior_weight,
            historical_item_rate=pred.historical_item_rate,
        )

    def _format_bar(self, percent: float) -> str:
        clamped = max(0.0, min(100.0, percent))
        filled = int(round((clamped / 100.0) * self.bar_width))
        empty = self.bar_width - filled
        return "[" + ("#" * filled) + ("-" * empty) + "]"

    def _format_line(self, snap: ProgressSnapshot, final: bool = False, status: str = "") -> str:
        parts = [f"[{snap.label}]"]
        unit_plural = snap.unit if snap.completed == 1 else f"{snap.unit}s"

        if snap.percent is not None:
            if self._is_tty:
                parts.append(f"{self._format_bar(snap.percent)} {snap.percent:5.1f}%")
            else:
                parts.append(f"{snap.percent:5.1f}%")

        if snap.total is not None:
            count_str = f"{snap.completed:,}/{snap.total:,} {unit_plural}"
            if not final and snap.remaining_items is not None and snap.remaining_items > 0:
                if snap.eta_basis == "batch_dag" and snap.unit != "msg":
                    rem_unit = "msg" if snap.remaining_items == 1 else "msgs"
                    count_str += f" ({snap.remaining_items:,} {rem_unit} rem)"
                else:
                    count_str += f" ({snap.remaining_items:,} rem)"
            parts.append(count_str)
        else:
            count_part = f"{snap.completed:,} {unit_plural}"
            if snap.bytes_done > 0:
                if snap.total_bytes is not None:
                    count_part += f" ({format_bytes(snap.bytes_done)}/{format_bytes(snap.total_bytes)})"
                else:
                    count_part += f" ({format_bytes(snap.bytes_done)})"
            parts.append(count_part)

        if snap.item_rate > 0:
            rate_str = f"{snap.item_rate:.1f} {snap.unit}/s"
            if snap.byte_rate > 0:
                mb_s = snap.byte_rate / (1024.0 * 1024.0)
                if mb_s >= 0.05:
                    rate_str += f" ({mb_s:.2f} MB/s)"
            parts.append(rate_str)

        parts.append(f"Elapsed {format_duration(snap.elapsed_sec)}")

        if final:
            if status:
                parts.append(status)
        elif snap.eta_sec is not None:
            eta_prefix = "~" if snap.eta_confidence == "historical" else ""
            parts.append(f"ETA {eta_prefix}{format_eta(snap.eta_sec)}")

        if snap.detail:
            parts.append(snap.detail)

        return " | ".join(parts)

    def render_initial_estimate(self, detail: Optional[str] = None) -> Optional[ProgressSnapshot]:
        """
        Emit an immediate cold-start predictive ETA line when historical throughput
        data is available and progress output is enabled.
        """
        with self._lock:
            if detail is not None:
                self._detail = detail
            now = self._clock()
            snap = self._build_snapshot_locked(now)
            if self.enabled and snap.eta_sec is not None:
                self._render_locked(now=now, final=False)
            return snap

    def _render_locked(self, now: float, final: bool = False, status: str = "") -> None:
        snap = self._build_snapshot_locked(now)
        line = self._format_line(snap, final=final, status=status)
        self._last_render_ts = now
        try:
            if self._is_tty:
                pad = max(0, self._last_tty_len - len(line))
                suffix = "\n" if final else ""
                self.stream.write("\r" + line + (" " * pad) + suffix)
                self.stream.flush()
                self._last_tty_len = 0 if final else len(line)
                self._has_active_tty_line = not final
            else:
                self.stream.write(line + "\n")
                self.stream.flush()
        except Exception:
            pass

    def clear_line(self) -> None:
        """Clear any active interactive TTY progress bar before printing separate log output."""
        with self._lock:
            if self._is_tty and self._has_active_tty_line:
                try:
                    self.stream.write("\r" + (" " * self._last_tty_len) + "\r")
                    self.stream.flush()
                except Exception:
                    pass
                self._has_active_tty_line = False
                self._last_tty_len = 0

    def log_line(self, message: str, stream: Optional[TextIO] = None) -> None:
        """Safely write a standalone log line without colliding with an active TTY progress bar."""
        target = stream if stream is not None else self.stream
        with self._lock:
            if self._is_tty and self._has_active_tty_line:
                try:
                    self.stream.write("\r" + (" " * self._last_tty_len) + "\r")
                    self.stream.flush()
                except Exception:
                    pass
                self._has_active_tty_line = False
                self._last_tty_len = 0
            try:
                target.write(message + "\n")
                target.flush()
            except Exception:
                pass

    def finish(
        self,
        status: str = "Done",
        detail: Optional[str] = None,
        emit_final_line: bool = True,
    ) -> ProgressSnapshot:
        """
        Mark the operation finished, emit the final timing summary line, record
        historical transfer throughput (when enabled), and return the snapshot.
        """
        should_record = False
        rec_items = 0
        rec_bytes = 0
        rec_elapsed = 0.0
        rec_key: Optional[str] = None

        with self._lock:
            now = self._clock()
            self._finished = True
            if detail is not None:
                self._detail = detail
            snap = self._build_snapshot_locked(now)
            if self.enabled and (emit_final_line or self._has_active_tty_line):
                self._render_locked(now=now, final=True, status=status)

            if (
                self.record_history
                and self.history_store is not None
                and self.operation_key
                and status.lower() not in ("failed", "error")
                and (self._completed > 0 or self._bytes_done > 0)
                and snap.elapsed_sec >= 0.001
            ):
                should_record = True
                rec_items = self._completed
                rec_bytes = self._bytes_done
                rec_elapsed = snap.elapsed_sec
                rec_key = self.operation_key

        if should_record and self.history_store is not None and rec_key is not None:
            self.history_store.record_run(
                operation_key=rec_key,
                items=rec_items,
                bytes_done=rec_bytes,
                duration_sec=rec_elapsed,
            )

        return snap
