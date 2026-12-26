#!/usr/bin/env python3
"""
mail_batch.py — Configuration-Based Batch Mailbox Conversion Processor (mail2mail)

Executes queued mailbox conversions defined in a JSON manifest file with:
  - Global defaults merged with per-job overrides (source, target, target_format, filters, dedup, splitting)
  - Automatic target format inference (.pst, .mbox/.mbox.gz/.bz2/.xz, or EML directory)
  - Dependency-aware DAG scheduling (depends_on) with upfront cycle & reference validation
  - Configurable error handling (on_error: "continue" | "stop") and optional worker concurrency
  - Optional post-conversion structural validation via mail_validate (with source reconciliation)
  - Atomic JSON checkpointing and --resume support to skip already-completed jobs
  - Graceful Ctrl+C / SIGTERM shutdown via ShutdownController
  - Dry-run & --validate-only pre-flight modes and structured JSON execution reports
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

import mail2mbox
import mail_validate
from mail_audit import EXIT_PARTIAL
from mail_progress import (
    BatchEtaPredictor,
    CliProgressTracker,
    ThroughputHistoryStore,
    format_duration,
    format_eta,
)
from mail_csv_export import (
    CsvExportError,
    VALID_BATCH_FORMATS,
    VALID_BATCH_STATUS_FILTERS,
    default_csv_output_path,
    export_batch_queue_to_csv,
    export_batch_report_dict_to_csv,
    format_csv_export_summary,
)
from mail_shutdown import ShutdownController


MANIFEST_SCHEMA_VERSION = "1.0"
SUPPORTED_TARGET_FORMATS = ("eml", "mbox", "pst")
SUPPORTED_ON_ERROR = ("continue", "stop")
DEFAULT_JOB_TIMEOUT_SEC = 3600
# After an interruption, running jobs get this long to stop on their own before
# they are killed, so the drain never waits up to timeout_sec per job (R3d).
INTERRUPT_GRACE_SEC = 30.0
MAX_CAPTURED_OUTPUT_CHARS = 64 * 1024

ALLOWED_DEDUP_VALUES = ("auto", "message-id", "sha256", "none")
ALLOWED_EML_LAYOUTS = ("flat", "folder", "year", "month")
ALLOWED_EML_NAMING = ("subject", "date_subject", "id", "index")
ALLOWED_MBOX_LAYOUTS = ("single", "folder", "year", "month")

_KNOWN_OPTION_KEYS = {
    "dedup",
    "since",
    "until",
    "start_year",
    "end_year",
    "include_folders",
    "exclude_folders",
    "include_deleted",
    "audit_log",
    "error_log",
    "log_file",
    "state_file",
    "resume",
    "dry_run",
    "quiet",
    "verbose",
    "layout",
    "naming",
    "max_per_dir",
    "max_dir_size",
    "sanitize_filenames",
    "split_size",
    "max_mbox_gb",
    "append",
    "split_by",
    "splits",
    "max_pst_size",
    "max_pst_gb",
    "pst_root",
    "flatten",
    "overwrite_pst",
    "base_name",
    "flush_every",
    "validate_after",
    "validate_strict",
    "timeout_sec",
}


class ManifestValidationError(ValueError):
    """Raised when a batch manifest JSON file fails structural or schema validation."""

    def __init__(self, message: str, errors: Optional[List[str]] = None):
        super().__init__(message)
        self.errors = errors or [message]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _bound_text(text: Optional[str], max_chars: int = MAX_CAPTURED_OUTPUT_CHARS) -> str:
    if not text:
        return ""
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n...[truncated]"


_JOB_ITEM_PATTERNS = (
    re.compile(r"Total Scanned:\s*([0-9,]+)", re.IGNORECASE),
    re.compile(r"Exported:\s*([0-9,]+)", re.IGNORECASE),
    re.compile(r"Imported:\s*([0-9,]+)", re.IGNORECASE),
)


def _parse_job_item_count(stdout: str) -> Optional[int]:
    if not stdout:
        return None
    for pat in _JOB_ITEM_PATTERNS:
        m = pat.search(stdout)
        if m:
            try:
                val = int(m.group(1).replace(",", ""))
                if val > 0:
                    return val
            except ValueError:
                continue
    return None


def _validate_safe_path(value: Any, field_name: str, base_dir: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"'{field_name}' must be a non-empty string path")
    raw = value.strip()
    if "\x00" in raw:
        raise ValueError(f"'{field_name}' contains an illegal null byte")
    if raw.startswith("-"):
        raise ValueError(f"'{field_name}' cannot start with '-' (ambiguous CLI option): {raw!r}")
    expanded = os.path.expanduser(raw)
    if not os.path.isabs(expanded):
        expanded = os.path.join(base_dir, expanded)
    return os.path.normpath(expanded)


def _infer_target_format(target_path: str, explicit_format: Optional[str] = None) -> str:
    if explicit_format is not None and str(explicit_format).strip():
        fmt = str(explicit_format).strip().lower().lstrip(".")
        if fmt == "eml_tree":
            fmt = "eml"
        if fmt not in SUPPORTED_TARGET_FORMATS:
            raise ValueError(
                f"Unsupported target_format {explicit_format!r}; expected one of {SUPPORTED_TARGET_FORMATS}"
            )
        return fmt

    lower = target_path.lower()
    if lower.endswith(".pst"):
        return "pst"
    if mail2mbox.is_mbox_output_filename(lower):
        return "mbox"
    return "eml"


def _is_bool(val: Any) -> bool:
    return isinstance(val, bool)


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_strict_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


from mail_io_utils import atomic_write_json as _shared_atomic_write_json


def _atomic_write_json(path: str, payload: Dict[str, Any]) -> None:
    _shared_atomic_write_json(path, payload, prefix=".m2m_batch_")


def load_manifest_data(manifest_path: str) -> Tuple[Dict[str, Any], str]:
    """Load a JSON manifest file from disk and return (parsed_data, manifest_dir)."""
    norm_path = os.path.normpath(os.path.abspath(os.path.expanduser(manifest_path)))
    if not os.path.isfile(norm_path):
        raise FileNotFoundError(f"Batch manifest not found: {manifest_path}")
    try:
        with open(norm_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as exc:
        raise ManifestValidationError(f"Invalid JSON in batch manifest '{manifest_path}': {exc}") from exc

    if isinstance(data, list):
        data = {"jobs": data}
    if not isinstance(data, dict):
        raise ManifestValidationError("Batch manifest root must be a JSON object (or a list of job objects).")

    return data, os.path.dirname(norm_path) or os.getcwd()


def normalize_and_validate_manifest(
    raw_manifest: Any,
    manifest_dir: Optional[str] = None,
    check_sources_exist: bool = False,
) -> Dict[str, Any]:
    """
    Validate a batch manifest dictionary and return a normalized execution plan.
    Raises ManifestValidationError if any structural, option, or dependency error is found.
    """
    if isinstance(raw_manifest, list):
        raw_manifest = {"jobs": raw_manifest}
    if not isinstance(raw_manifest, dict):
        raise ManifestValidationError("Manifest root must be a JSON object or list of jobs.")

    root_dir = os.path.abspath(manifest_dir or os.getcwd())
    errors: List[str] = []

    raw_base = raw_manifest.get("base_dir")
    if raw_base is None:
        base_dir = root_dir
    elif isinstance(raw_base, str) and raw_base.strip():
        if "\x00" in raw_base or raw_base.strip().startswith("-"):
            errors.append(f"Invalid 'base_dir': {raw_base!r}")
            base_dir = root_dir
        else:
            exp_base = os.path.expanduser(raw_base.strip())
            base_dir = os.path.normpath(exp_base if os.path.isabs(exp_base) else os.path.join(root_dir, exp_base))
    else:
        errors.append("'base_dir' must be a non-empty string if provided.")
        base_dir = root_dir

    on_error = str(raw_manifest.get("on_error", "continue")).strip().lower()
    if on_error == "fail-fast":
        on_error = "stop"
    if on_error not in SUPPORTED_ON_ERROR:
        errors.append(f"Invalid 'on_error' value {on_error!r}; expected one of {SUPPORTED_ON_ERROR}.")
        on_error = "continue"

    raw_conc = raw_manifest.get("concurrency", 1)
    if not _is_strict_int(raw_conc) or raw_conc < 1 or raw_conc > 64:
        errors.append(f"'concurrency' must be an integer between 1 and 64, got {raw_conc!r}.")
        concurrency = 1
    else:
        concurrency = raw_conc

    raw_defaults = raw_manifest.get("defaults") or {}
    if not isinstance(raw_defaults, dict):
        errors.append("'defaults' must be a JSON object.")
        raw_defaults = {}

    # Top-level validate_after / validate_strict can also act as defaults
    top_validate_after = raw_manifest.get("validate_after")
    top_validate_strict = raw_manifest.get("validate_strict")
    if top_validate_after is not None and not _is_bool(top_validate_after):
        errors.append("'validate_after' at manifest root must be a boolean.")
    if top_validate_strict is not None and not _is_bool(top_validate_strict):
        errors.append("'validate_strict' at manifest root must be a boolean.")

    checkpoint_raw = raw_manifest.get("checkpoint")
    checkpoint_path: Optional[str] = None
    if checkpoint_raw is not None:
        try:
            checkpoint_path = _validate_safe_path(checkpoint_raw, "checkpoint", base_dir)
        except ValueError as exc:
            errors.append(str(exc))

    report_raw = raw_manifest.get("report")
    report_path: Optional[str] = None
    if report_raw is not None:
        try:
            report_path = _validate_safe_path(report_raw, "report", base_dir)
        except ValueError as exc:
            errors.append(str(exc))

    raw_jobs = raw_manifest.get("jobs")
    if not isinstance(raw_jobs, list) or len(raw_jobs) == 0:
        errors.append("Manifest must include a non-empty 'jobs' array.")
        raise ManifestValidationError("; ".join(errors), errors=errors)

    normalized_jobs: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()

    for idx, entry in enumerate(raw_jobs, 1):
        prefix = f"jobs[{idx - 1}]"
        if not isinstance(entry, dict):
            errors.append(f"{prefix} must be a JSON object.")
            continue

        raw_id = entry.get("id")
        if raw_id is None:
            job_id = f"job-{idx:03d}"
        elif isinstance(raw_id, str) and raw_id.strip():
            job_id = raw_id.strip()
        else:
            errors.append(f"{prefix}.id must be a non-empty string.")
            job_id = f"job-{idx:03d}"

        if job_id in seen_ids:
            errors.append(f"Duplicate job id '{job_id}' at {prefix}.")
        seen_ids.add(job_id)

        job_name = str(entry.get("name") or job_id)
        enabled = entry.get("enabled", True)
        if not _is_bool(enabled):
            errors.append(f"{prefix} ({job_id}): 'enabled' must be a boolean.")
            enabled = True

        # Source & Target
        raw_src = entry.get("source") if "source" in entry else entry.get("src")
        raw_tgt = (
            entry.get("target")
            if "target" in entry
            else entry.get("destination", entry.get("dest", entry.get("out")))
        )

        src_path = ""
        tgt_path = ""
        try:
            src_path = _validate_safe_path(raw_src, f"{prefix}.source", base_dir)
        except ValueError as exc:
            errors.append(f"{job_id}: {exc}")

        try:
            tgt_path = _validate_safe_path(raw_tgt, f"{prefix}.target", base_dir)
        except ValueError as exc:
            errors.append(f"{job_id}: {exc}")

        # Merge defaults + job options
        merged_opts: Dict[str, Any] = {}
        for k, v in raw_defaults.items():
            if k in _KNOWN_OPTION_KEYS and v is not None:
                merged_opts[k] = v
        if top_validate_after is not None and "validate_after" not in merged_opts:
            merged_opts["validate_after"] = top_validate_after
        if top_validate_strict is not None and "validate_strict" not in merged_opts:
            merged_opts["validate_strict"] = top_validate_strict

        nested_opts = entry.get("options")
        if nested_opts is not None:
            if not isinstance(nested_opts, dict):
                errors.append(f"{job_id}: 'options' must be a JSON object.")
            else:
                for k, v in nested_opts.items():
                    if k not in _KNOWN_OPTION_KEYS:
                        errors.append(f"{job_id}: unknown option '{k}' in options.")
                    elif v is not None:
                        merged_opts[k] = v

        for k in _KNOWN_OPTION_KEYS:
            if k in entry and entry[k] is not None:
                merged_opts[k] = entry[k]

        # Target format
        explicit_fmt = entry.get("target_format") or entry.get("format") or entry.get("to") or raw_defaults.get("target_format")
        try:
            target_format = _infer_target_format(tgt_path, explicit_fmt)
        except ValueError as exc:
            errors.append(f"{job_id}: {exc}")
            target_format = "eml"

        # Validate dependencies syntax
        raw_deps = entry.get("depends_on")
        deps: List[str] = []
        if raw_deps is None:
            deps = []
        elif isinstance(raw_deps, str):
            if raw_deps.strip():
                deps = [raw_deps.strip()]
        elif isinstance(raw_deps, list):
            for d in raw_deps:
                if not isinstance(d, str) or not d.strip():
                    errors.append(f"{job_id}: 'depends_on' entries must be non-empty strings.")
                else:
                    deps.append(d.strip())
        else:
            errors.append(f"{job_id}: 'depends_on' must be a string or list of job IDs.")

        # Validate individual typed options
        _validate_job_options(job_id, target_format, merged_opts, base_dir, errors)

        # Resolve optional audit_dir / state_dir from defaults if per-job log wasn't set
        if "audit_log" not in merged_opts and isinstance(raw_defaults.get("audit_dir"), str) and raw_defaults["audit_dir"].strip():
            try:
                audit_dir = _validate_safe_path(raw_defaults["audit_dir"], "defaults.audit_dir", base_dir)
                safe_id = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in job_id)
                merged_opts["audit_log"] = os.path.join(audit_dir, f"{safe_id}_audit.csv")
            except ValueError as exc:
                errors.append(str(exc))

        if "state_file" not in merged_opts and isinstance(raw_defaults.get("state_dir"), str) and raw_defaults["state_dir"].strip():
            try:
                state_dir = _validate_safe_path(raw_defaults["state_dir"], "defaults.state_dir", base_dir)
                safe_id = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in job_id)
                merged_opts["state_file"] = os.path.join(state_dir, f"{safe_id}.sqlite")
            except ValueError as exc:
                errors.append(str(exc))

        normalized_jobs.append(
            {
                "id": job_id,
                "name": job_name,
                "enabled": enabled,
                "source": src_path,
                "target": tgt_path,
                "target_format": target_format,
                "depends_on": deps,
                "options": merged_opts,
                "index": idx - 1,
            }
        )

    # Validate dependency references and check for DAG cycles
    id_set = {j["id"] for j in normalized_jobs}
    dep_map: Dict[str, List[str]] = {}
    for j in normalized_jobs:
        jid = j["id"]
        dep_map[jid] = list(j["depends_on"])
        for dep in j["depends_on"]:
            if dep == jid:
                errors.append(f"Job '{jid}' cannot depend on itself.")
            elif dep not in id_set:
                errors.append(f"Job '{jid}' depends on unknown job id '{dep}'.")

    cycle = _detect_dependency_cycle(dep_map)
    if cycle:
        errors.append(f"Circular dependency detected in batch jobs: {' -> '.join(cycle)}")
    else:
        errors.extend(_unordered_shared_target_errors(normalized_jobs, dep_map))

    # Optional pre-flight source existence check (skip jobs whose source is produced by a dependency)
    if check_sources_exist:
        produced_targets = {os.path.normcase(os.path.normpath(j["target"])) for j in normalized_jobs}
        for j in normalized_jobs:
            if not j["enabled"] or not j["source"]:
                continue
            norm_src_key = os.path.normcase(os.path.normpath(j["source"]))
            if not os.path.exists(j["source"]) and not (j["depends_on"] and norm_src_key in produced_targets):
                errors.append(f"Job '{j['id']}': source path does not exist: {j['source']}")

    if errors:
        raise ManifestValidationError(
            f"Batch manifest validation failed with {len(errors)} error(s): " + "; ".join(errors),
            errors=errors,
        )

    return {
        "version": str(raw_manifest.get("version") or MANIFEST_SCHEMA_VERSION),
        "name": str(raw_manifest.get("name") or "mail2mail Batch Migration"),
        "base_dir": base_dir,
        "on_error": on_error,
        "concurrency": concurrency,
        "checkpoint": checkpoint_path,
        "report": report_path,
        "jobs": normalized_jobs,
    }


def _validate_job_options(
    job_id: str,
    target_format: str,
    opts: Dict[str, Any],
    base_dir: str,
    errors: List[str],
) -> None:
    if "dedup" in opts:
        val = opts["dedup"]
        if not _is_bool(val) and (not isinstance(val, str) or val.lower() not in ALLOWED_DEDUP_VALUES):
            errors.append(f"{job_id}: 'dedup' must be a boolean or one of {ALLOWED_DEDUP_VALUES}.")

    for bool_key in (
        "include_deleted",
        "dry_run",
        "quiet",
        "verbose",
        "sanitize_filenames",
        "append",
        "flatten",
        "overwrite_pst",
        "validate_after",
        "validate_strict",
    ):
        if bool_key in opts and not _is_bool(opts[bool_key]):
            errors.append(f"{job_id}: '{bool_key}' must be a boolean.")

    for int_key in ("start_year", "end_year", "max_per_dir", "splits", "flush_every", "timeout_sec"):
        if int_key in opts:
            val = opts[int_key]
            if not _is_strict_int(val):
                errors.append(f"{job_id}: '{int_key}' must be an integer.")
            elif int_key in ("max_per_dir", "splits", "timeout_sec") and val < 1:
                errors.append(f"{job_id}: '{int_key}' must be >= 1.")

    for num_key in ("max_mbox_gb", "max_pst_gb"):
        if num_key in opts:
            val = opts[num_key]
            if not _is_strict_number(val) or val < 0:
                errors.append(f"{job_id}: '{num_key}' must be a non-negative number.")

    for str_key in ("since", "until", "max_dir_size", "split_size", "max_pst_size", "pst_root", "base_name", "split_by"):
        if str_key in opts:
            val = opts[str_key]
            if not isinstance(val, str) or not val.strip():
                errors.append(f"{job_id}: '{str_key}' must be a non-empty string.")
            elif val.strip().startswith("-") or any(ord(ch) < 32 for ch in val):
                errors.append(f"{job_id}: '{str_key}' cannot start with '-' or contain control characters.")

    if "split_by" in opts and isinstance(opts["split_by"], str) and opts["split_by"].lower() != "year":
        errors.append(f"{job_id}: 'split_by' must be 'year'.")

    if "layout" in opts:
        val = opts["layout"]
        allowed = ALLOWED_EML_LAYOUTS if target_format == "eml" else ALLOWED_MBOX_LAYOUTS
        if not isinstance(val, str) or val.lower() not in allowed:
            errors.append(f"{job_id}: invalid layout {val!r} for format '{target_format}'; expected one of {allowed}.")

    if "naming" in opts:
        val = opts["naming"]
        if not isinstance(val, str) or val.lower() not in ALLOWED_EML_NAMING:
            errors.append(f"{job_id}: invalid naming {val!r}; expected one of {ALLOWED_EML_NAMING}.")

    for list_key in ("include_folders", "exclude_folders"):
        if list_key in opts:
            val = opts[list_key]
            if isinstance(val, str):
                items = [val.strip()]
            elif isinstance(val, list) and all(isinstance(x, str) and x.strip() for x in val):
                items = [x.strip() for x in val]
            else:
                errors.append(f"{job_id}: '{list_key}' must be a list of non-empty strings.")
                continue
            if any(not item or item.startswith("-") or any(ord(ch) < 32 for ch in item) for item in items):
                errors.append(f"{job_id}: '{list_key}' entries cannot start with '-' or contain control characters.")
            else:
                opts[list_key] = items

    for path_key in ("audit_log", "error_log", "log_file", "state_file", "resume"):
        if path_key in opts:
            try:
                opts[path_key] = _validate_safe_path(opts[path_key], f"{job_id}.{path_key}", base_dir)
            except ValueError as exc:
                errors.append(str(exc))


def _target_key(path: str) -> str:
    """Comparison key for a target path, so different spellings of one path match."""
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def _unordered_shared_target_errors(
    jobs: List[Dict[str, Any]], dep_map: Dict[str, List[str]]
) -> List[str]:
    """
    Jobs that write the same target must be ordered by depends_on (directly or
    through other jobs); otherwise, with concurrency > 1, they can write it at the
    same time (R3b, docs/reviews/R3-batch.md finding 8). Disabled jobs never run
    and are ignored. Assumes dep_map has no cycles.
    """
    ancestors_cache: Dict[str, Set[str]] = {}

    def ancestors(jid: str) -> Set[str]:
        if jid in ancestors_cache:
            return ancestors_cache[jid]
        found: Set[str] = set()
        pending = list(dep_map.get(jid, []))
        while pending:
            dep = pending.pop()
            if dep in found or dep not in dep_map:
                continue
            found.add(dep)
            pending.extend(dep_map[dep])
        ancestors_cache[jid] = found
        return found

    by_target: Dict[str, List[Dict[str, Any]]] = {}
    for j in jobs:
        if j["enabled"]:
            by_target.setdefault(_target_key(j["target"]), []).append(j)

    errors: List[str] = []
    for group in by_target.values():
        for i, first in enumerate(group):
            for second in group[i + 1:]:
                a, b = first["id"], second["id"]
                if a in ancestors(b) or b in ancestors(a):
                    continue
                errors.append(
                    f"Jobs '{a}' and '{b}' both write {first['target']} but neither depends on "
                    f"the other; add depends_on so they run one after the other."
                )
    return errors


def _detect_dependency_cycle(dep_map: Dict[str, List[str]]) -> Optional[List[str]]:
    """Return a cycle path list if a cycle exists in dep_map, else None."""
    state: Dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=visited
    stack: List[str] = []

    def dfs(node: str) -> Optional[List[str]]:
        state[node] = 1
        stack.append(node)
        for nxt in dep_map.get(node, []):
            if nxt not in dep_map:
                continue
            st = state.get(nxt, 0)
            if st == 1:
                idx = stack.index(nxt)
                return stack[idx:] + [nxt]
            if st == 0:
                res = dfs(nxt)
                if res:
                    return res
        stack.pop()
        state[node] = 2
        return None

    for n in dep_map:
        if state.get(n, 0) == 0:
            found = dfs(n)
            if found:
                return found
    return None


def build_job_command(job: Dict[str, Any], global_dry_run: bool = False) -> List[str]:
    """Translate a normalized batch job into an argv list for mail2mail.py (no shell interpolation)."""
    script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mail2mail.py")
    fmt = job["target_format"]
    src = job["source"]
    tgt = job["target"]
    opts = job.get("options", {})

    cmd: List[str] = [sys.executable, script_path, fmt, src, tgt]

    # Shared flags
    if "dedup" in opts:
        d = opts["dedup"]
        if d is True:
            cmd.append("--dedup")
        elif isinstance(d, str) and d.lower() != "none":
            cmd.extend(["--dedup", d.lower()])

    if opts.get("since"):
        cmd.extend(["--since", str(opts["since"])])
    if opts.get("until"):
        cmd.extend(["--until", str(opts["until"])])
    if opts.get("start_year") is not None:
        cmd.extend(["--start-year", str(opts["start_year"])])
    if opts.get("end_year") is not None:
        cmd.extend(["--end-year", str(opts["end_year"])])

    for inc in opts.get("include_folders") or []:
        cmd.extend(["--include-folder", inc])
    for exc in opts.get("exclude_folders") or []:
        cmd.extend(["--exclude-folder", exc])

    if opts.get("include_deleted"):
        cmd.append("--include-deleted")
    if opts.get("audit_log"):
        cmd.extend(["--audit-log", str(opts["audit_log"])])
    if opts.get("error_log"):
        cmd.extend(["--error-log", str(opts["error_log"])])
    if opts.get("log_file"):
        cmd.extend(["--log-file", str(opts["log_file"])])
    if opts.get("state_file"):
        cmd.extend(["--state-file", str(opts["state_file"])])
    if opts.get("resume"):
        cmd.extend(["--resume", str(opts["resume"])])

    if global_dry_run or opts.get("dry_run"):
        cmd.append("--dry-run")
    if opts.get("quiet"):
        cmd.append("--quiet")
    if opts.get("verbose"):
        cmd.append("--verbose")

    # Format-specific flags
    if fmt == "eml":
        if opts.get("layout"):
            cmd.extend(["--layout", str(opts["layout"]).lower()])
        if opts.get("naming"):
            cmd.extend(["--naming", str(opts["naming"]).lower()])
        if opts.get("max_per_dir") is not None:
            cmd.extend(["--max-per-dir", str(opts["max_per_dir"])])
        if opts.get("max_dir_size"):
            cmd.extend(["--max-dir-size", str(opts["max_dir_size"])])
        if opts.get("sanitize_filenames"):
            cmd.append("--sanitize-filenames")
    elif fmt == "mbox":
        if opts.get("layout"):
            cmd.extend(["--layout", str(opts["layout"]).lower()])
        if opts.get("split_size"):
            cmd.extend(["--split-size", str(opts["split_size"])])
        if opts.get("max_mbox_gb") is not None:
            cmd.extend(["--max-mbox-gb", str(opts["max_mbox_gb"])])
        if opts.get("append"):
            cmd.append("--append")
    elif fmt == "pst":
        if opts.get("split_by"):
            cmd.extend(["--split-by", str(opts["split_by"]).lower()])
        if opts.get("splits") is not None:
            cmd.extend(["--splits", str(opts["splits"])])
        if opts.get("max_pst_size"):
            cmd.extend(["--max-pst-size", str(opts["max_pst_size"])])
        if opts.get("max_pst_gb") is not None:
            cmd.extend(["--max-pst-gb", str(opts["max_pst_gb"])])
        if opts.get("pst_root"):
            cmd.extend(["--pst-root", str(opts["pst_root"])])
        if opts.get("base_name"):
            cmd.extend(["--base-name", str(opts["base_name"])])
        if opts.get("flatten"):
            cmd.append("--flatten")
        if opts.get("overwrite_pst"):
            cmd.append("--overwrite-pst")
        if opts.get("flush_every") is not None:
            cmd.extend(["--flush-every", str(opts["flush_every"])])

    return cmd


class BatchLockedError(RuntimeError):
    """Raised when another batch run already holds the lock for the same checkpoint."""



def _child_popen_kwargs() -> Dict[str, Any]:
    """Start each job in its own process group.

    The batch then decides alone when a job is told to stop: a terminal Ctrl+C no
    longer reaches the job directly, so the job never sees it twice (once from the
    terminal, once forwarded) and force-exits mid-write.
    """
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def _signal_job(proc: subprocess.Popen, force: bool) -> None:
    """Ask a job (and anything it started) to stop, or kill it when ``force``."""
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            if force:
                try:
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=10,
                        check=False,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except Exception:
                    proc.kill()
                if proc.poll() is None:
                    proc.kill()
            else:
                # Reaches the job's ShutdownController as SIGBREAK.
                proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            sig = signal.SIGKILL if force else signal.SIGTERM
            try:
                os.killpg(proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                proc.send_signal(sig)
    except (OSError, ValueError):
        pass


class _JobProcessRegistry:
    """Running job processes of one batch, so an interruption can reach them (R3d).

    ``interrupt`` sends every running job a graceful stop and starts a timer; jobs
    still running when it expires are killed. A job that starts after the
    interruption (for example one that was waiting for the PST lock) is stopped as
    soon as it is registered. ``kill_all`` is the second-signal path.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._procs: Set[subprocess.Popen] = set()
        self._interrupted = False
        self._grace_expired = False
        self._grace_sec: Optional[float] = None
        self._timer: Optional[threading.Timer] = None

    @property
    def interrupted(self) -> bool:
        return self._interrupted

    @property
    def grace_expired(self) -> bool:
        return self._grace_expired

    @property
    def grace_sec(self) -> Optional[float]:
        return self._grace_sec

    def add(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.add(proc)
            interrupted = self._interrupted
            expired = self._grace_expired
        if interrupted:
            _signal_job(proc, force=expired)

    def remove(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._procs.discard(proc)

    def interrupt(self, grace_sec: float) -> None:
        with self._lock:
            if self._interrupted:
                return
            self._interrupted = True
            self._grace_sec = grace_sec
            procs = list(self._procs)
        for proc in procs:
            _signal_job(proc, force=False)
        timer = threading.Timer(max(0.0, grace_sec), self._on_grace_expired)
        timer.daemon = True
        self._timer = timer
        timer.start()

    def _on_grace_expired(self) -> None:
        self._grace_expired = True
        self.kill_all()

    def kill_all(self) -> None:
        with self._lock:
            procs = list(self._procs)
        for proc in procs:
            _signal_job(proc, force=True)

    def cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()


class BatchRunLock:
    """Exclusive, non-blocking OS file lock on ``<checkpoint>.lock``.

    The lock is held through an open file handle (``fcntl.flock`` on POSIX,
    ``msvcrt.locking`` on Windows), so the operating system releases it when the
    holding process exits or crashes; a lock file left on disk never blocks a
    later run. The file itself records who holds it, for the error message.
    """

    def __init__(self, checkpoint_path: str):
        self.path = os.path.abspath(checkpoint_path) + ".lock"
        self._fh: Optional[Any] = None

    def acquire(self) -> None:
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        fh = open(self.path, "a+", encoding="utf-8")
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            holder = ""
            try:
                fh.seek(0)
                holder = fh.read().strip()
            except (OSError, ValueError):
                pass
            fh.close()
            raise BatchLockedError(
                "Another mail2mail batch run is already running with checkpoint "
                f"{self.path[:-len('.lock')]} (lock file {self.path}"
                + (f", held by {holder}" if holder else "")
                + "). Wait for it to finish, or use a different checkpoint."
            ) from None
        fh.seek(0)
        fh.truncate()
        fh.write(f"pid {os.getpid()} since {_utc_now_iso()}\n")
        fh.flush()
        self._fh = fh

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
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
        finally:
            fh.close()

    def __enter__(self) -> "BatchRunLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.release()


def _load_checkpoint(checkpoint_path: Optional[str]) -> Dict[str, Any]:
    if not checkpoint_path or not os.path.isfile(checkpoint_path):
        return {"completed_jobs": {}}
    problem = "it does not contain a 'completed_jobs' object"
    try:
        with open(checkpoint_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("completed_jobs"), dict):
            return data
    except (OSError, ValueError) as exc:
        problem = str(exc)
    # Starting over silently would re-run every job (duplicating output for
    # append-mode or EML-directory targets), so say so.
    print(
        f"Warning: ignoring unreadable batch checkpoint {checkpoint_path}: {problem}. "
        "No jobs will be treated as completed.",
        file=sys.stderr,
    )
    return {"completed_jobs": {}}


def _checkpoint_entry_matches(entry: Any, job: Dict[str, Any]) -> bool:
    """True if a checkpoint entry records a successful run of this job as now defined."""
    if not isinstance(entry, dict) or entry.get("status") != "succeeded":
        return False
    if entry.get("target") != job["target"]:
        return False
    # Checkpoints written before the source was recorded carry no 'source' key.
    if "source" in entry and entry["source"] != job["source"]:
        return False
    return True


def _execute_single_job(
    job: Dict[str, Any],
    global_dry_run: bool,
    pst_lock: threading.Lock,
    env_overrides: Optional[Dict[str, str]] = None,
    process_registry: Optional[_JobProcessRegistry] = None,
) -> Dict[str, Any]:
    started_at = _utc_now_iso()
    t0 = time.monotonic()
    opts = job.get("options", {})
    is_dry_run = bool(global_dry_run or opts.get("dry_run"))
    timeout_sec = int(opts.get("timeout_sec") or DEFAULT_JOB_TIMEOUT_SEC)

    if not os.path.exists(job["source"]):
        return {
            "id": job["id"],
            "name": job["name"],
            "source": job["source"],
            "target": job["target"],
            "target_format": job["target_format"],
            "status": "failed",
            "exit_code": 2,
            "dry_run": is_dry_run,
            "started_at_utc": started_at,
            "finished_at_utc": _utc_now_iso(),
            "duration_sec": round(time.monotonic() - t0, 3),
            "error": f"Source path does not exist: {job['source']}",
            "validation": None,
        }

    # Ensure parent directory exists for output files/logs when executing live
    if not is_dry_run:
        if job["target_format"] in ("mbox", "pst") and (
            job["target"].lower().endswith(".pst") or mail2mbox.is_mbox_output_filename(job["target"].lower())
        ):
            parent = os.path.dirname(os.path.abspath(job["target"]))
            if parent:
                os.makedirs(parent, exist_ok=True)
        for pkey in ("audit_log", "error_log", "log_file", "state_file"):
            if opts.get(pkey):
                parent = os.path.dirname(os.path.abspath(opts[pkey]))
                if parent:
                    os.makedirs(parent, exist_ok=True)

    cmd = build_job_command(job, global_dry_run=global_dry_run)

    def _run_proc() -> subprocess.CompletedProcess:
        run_env = None
        if env_overrides:
            run_env = os.environ.copy()
            run_env.update(env_overrides)
        # Popen rather than subprocess.run so the batch can forward an
        # interruption to the job and kill it after a grace period (R3d).
        # stdin is closed: the batch, not its jobs, owns the keyboard.
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            env=run_env,
            **_child_popen_kwargs(),
        )
        if process_registry is not None:
            process_registry.add(proc)
        try:
            try:
                out, err = proc.communicate(timeout=timeout_sec)
            except subprocess.TimeoutExpired:
                _signal_job(proc, force=True)
                proc.communicate()
                raise
            except BaseException:
                _signal_job(proc, force=True)
                proc.wait()
                raise
        finally:
            if process_registry is not None:
                process_registry.remove(proc)
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)

    try:
        if job["target_format"] == "pst":
            with pst_lock:
                proc = _run_proc()
        else:
            proc = _run_proc()
    except subprocess.TimeoutExpired:
        return {
            "id": job["id"],
            "name": job["name"],
            "source": job["source"],
            "target": job["target"],
            "target_format": job["target_format"],
            "status": "failed",
            "exit_code": 124,
            "dry_run": is_dry_run,
            "started_at_utc": started_at,
            "finished_at_utc": _utc_now_iso(),
            "duration_sec": round(time.monotonic() - t0, 3),
            "error": f"Job timed out after {timeout_sec}s",
            "validation": None,
        }
    except Exception as exc:
        return {
            "id": job["id"],
            "name": job["name"],
            "source": job["source"],
            "target": job["target"],
            "target_format": job["target_format"],
            "status": "failed",
            "exit_code": 1,
            "dry_run": is_dry_run,
            "started_at_utc": started_at,
            "finished_at_utc": _utc_now_iso(),
            "duration_sec": round(time.monotonic() - t0, 3),
            "error": str(exc),
            "validation": None,
        }

    stdout = _bound_text(proc.stdout)
    stderr = _bound_text(proc.stderr)
    if (
        process_registry is not None
        and process_registry.interrupted
        and proc.returncode not in (0, EXIT_PARTIAL)
    ):
        # Stopped by a batch interruption: not a failure of the job itself, and
        # never checkpointed, so --resume runs it again.
        if process_registry.grace_expired:
            reason = f"Killed after the {process_registry.grace_sec:g}s interruption grace period"
        else:
            reason = f"Stopped by batch interruption (exit code {proc.returncode})"
        return {
            "id": job["id"],
            "name": job["name"],
            "source": job["source"],
            "target": job["target"],
            "target_format": job["target_format"],
            "status": "interrupted",
            "reason": "batch_interrupted",
            "exit_code": 130,
            "dry_run": is_dry_run,
            "started_at_utc": started_at,
            "finished_at_utc": _utc_now_iso(),
            "duration_sec": round(time.monotonic() - t0, 3),
            "error": reason,
            "validation": None,
            "stdout": stdout,
            "stderr": stderr,
        }
    # EXIT_PARTIAL (3): the conversion finished but some messages failed or were
    # degraded. The job still counts as succeeded; `partial` records it.
    partial = proc.returncode == EXIT_PARTIAL
    ok = proc.returncode == 0 or partial
    error_msg: Optional[str] = None
    validation_summary: Optional[Dict[str, Any]] = None

    if not ok:
        error_msg = (stderr or stdout or f"Exited with code {proc.returncode}").strip()
    elif opts.get("validate_after") and not is_dry_run:
        expected_fmt = "eml_tree" if job["target_format"] == "eml" else job["target_format"]
        try:
            vrep = mail_validate.validate_mailbox(
                path=job["target"],
                expected_format=expected_fmt,
                source_path=job["source"],
                strict=bool(opts.get("validate_strict", False)),
                include_deleted=bool(opts.get("include_deleted", False)),
            )
            validation_summary = {
                "valid": vrep["valid"],
                "status": vrep["status"],
                "detected_format": vrep["detected_format"],
                "error_count": vrep["summary"]["error_count"],
                "warning_count": vrep["summary"]["warning_count"],
                "reconciliation": vrep.get("reconciliation"),
            }
            if not vrep["valid"]:
                ok = False
                first_issue = vrep["issues"][0]["message"] if vrep.get("issues") else "Validation failed"
                error_msg = f"Post-conversion validation failed ({vrep['summary']['error_count']} error(s)): {first_issue}"
        except Exception as exc:
            ok = False
            error_msg = f"Post-conversion validation error: {exc}"

    return {
        "id": job["id"],
        "name": job["name"],
        "source": job["source"],
        "target": job["target"],
        "target_format": job["target_format"],
        "status": "succeeded" if ok else "failed",
        "partial": bool(partial and ok),
        "exit_code": (EXIT_PARTIAL if partial else 0) if ok else (proc.returncode if proc.returncode != 0 else 1),
        "dry_run": is_dry_run,
        "started_at_utc": started_at,
        "finished_at_utc": _utc_now_iso(),
        "duration_sec": round(time.monotonic() - t0, 3),
        "error": error_msg,
        "validation": validation_summary,
        "stdout": stdout,
        "stderr": stderr,
    }


def run_batch(
    manifest_or_path: Any,
    manifest_dir: Optional[str] = None,
    dry_run: bool = False,
    on_error_override: Optional[str] = None,
    concurrency_override: Optional[int] = None,
    only_jobs: Optional[List[str]] = None,
    skip_jobs: Optional[List[str]] = None,
    checkpoint_path: Optional[str] = None,
    resume: bool = False,
    report_path: Optional[str] = None,
    validate_after_override: Optional[bool] = None,
    install_signal_handlers: bool = True,
    show_progress: bool = False,
    eta_history_path: Optional[str] = None,
    use_eta_history: bool = True,
) -> Dict[str, Any]:
    """
    Validate and execute a configuration-based batch conversion queue.
    Accepts either a manifest file path (str) or an in-memory manifest dict/list.
    """
    source_manifest_path: Optional[str] = None
    if isinstance(manifest_or_path, str):
        source_manifest_path = os.path.normpath(os.path.abspath(os.path.expanduser(manifest_or_path)))
        raw_data, resolved_dir = load_manifest_data(source_manifest_path)
    else:
        raw_data = manifest_or_path
        resolved_dir = os.path.abspath(manifest_dir or os.getcwd())

    plan = normalize_and_validate_manifest(raw_data, manifest_dir=resolved_dir, check_sources_exist=False)

    on_error = plan["on_error"]
    if on_error_override:
        ov = on_error_override.strip().lower()
        if ov == "fail-fast":
            ov = "stop"
        if ov not in SUPPORTED_ON_ERROR:
            raise ManifestValidationError(f"Unsupported on_error policy: {on_error_override!r}")
        on_error = ov

    concurrency = plan["concurrency"]
    if concurrency_override is not None:
        if not _is_strict_int(concurrency_override) or concurrency_override < 1 or concurrency_override > 64:
            raise ManifestValidationError(f"concurrency must be between 1 and 64, got {concurrency_override!r}")
        concurrency = concurrency_override

    eff_checkpoint = checkpoint_path or plan["checkpoint"]
    eff_report = report_path or plan["report"]

    # Two runs sharing a checkpoint would overwrite each other's entries and
    # convert the same targets at once, so only one may run (R3a). Dry runs
    # write neither, and runs without a checkpoint have nothing to share.
    run_lock = BatchRunLock(eff_checkpoint) if (eff_checkpoint and not dry_run) else None
    if run_lock is not None:
        run_lock.acquire()
    try:
        return _execute_batch_plan(
            plan=plan,
            source_manifest_path=source_manifest_path,
            on_error=on_error,
            concurrency=concurrency,
            eff_checkpoint=eff_checkpoint,
            eff_report=eff_report,
            dry_run=dry_run,
            resume=resume,
            only_jobs=only_jobs,
            skip_jobs=skip_jobs,
            validate_after_override=validate_after_override,
            install_signal_handlers=install_signal_handlers,
            show_progress=show_progress,
            eta_history_path=eta_history_path,
            use_eta_history=use_eta_history,
        )
    finally:
        if run_lock is not None:
            run_lock.release()


def _execute_batch_plan(
    *,
    plan: Dict[str, Any],
    source_manifest_path: Optional[str],
    on_error: str,
    concurrency: int,
    eff_checkpoint: Optional[str],
    eff_report: Optional[str],
    dry_run: bool,
    resume: bool,
    only_jobs: Optional[List[str]],
    skip_jobs: Optional[List[str]],
    validate_after_override: Optional[bool],
    install_signal_handlers: bool,
    show_progress: bool,
    eta_history_path: Optional[str],
    use_eta_history: bool,
) -> Dict[str, Any]:
    """Run a validated plan. Called by run_batch while it holds the checkpoint lock."""
    # The checkpoint is always loaded so that a run without --resume (or with
    # --only/--skip) keeps the entries of jobs it does not touch. Entries are
    # only used to skip jobs when resuming.
    checkpoint_data = _load_checkpoint(eff_checkpoint) if eff_checkpoint else {"completed_jobs": {}}
    completed_from_ckpt: Dict[str, Any] = checkpoint_data.get("completed_jobs", {})

    only_set = {x.strip() for x in (only_jobs or []) if x and x.strip()}
    skip_set = {x.strip() for x in (skip_jobs or []) if x and x.strip()}

    jobs: List[Dict[str, Any]] = plan["jobs"]
    if validate_after_override is not None:
        for j in jobs:
            j["options"]["validate_after"] = bool(validate_after_override)

    job_by_id = {j["id"]: j for j in jobs}
    results_by_id: Dict[str, Dict[str, Any]] = {}

    started_at = _utc_now_iso()
    t_batch_start = time.monotonic()
    pst_lock = threading.Lock()
    ckpt_lock = threading.Lock()
    stop_triggered = False
    interrupted = False

    def _save_ckpt_locked() -> None:
        if not eff_checkpoint or dry_run:
            return
        with ckpt_lock:
            payload = {
                "version": MANIFEST_SCHEMA_VERSION,
                "manifest": source_manifest_path,
                "updated_at_utc": _utc_now_iso(),
                "completed_jobs": completed_from_ckpt,
            }
            _atomic_write_json(eff_checkpoint, payload)

    def _record_job_started(jid: str) -> None:
        # A job that is about to (re)write its target is no longer complete:
        # drop its entry first so a crash or failure cannot leave a stale
        # "succeeded" behind for a later --resume to trust.
        if dry_run or job_by_id[jid]["options"].get("dry_run"):
            return
        with ckpt_lock:
            had_entry = completed_from_ckpt.pop(jid, None) is not None
        if had_entry:
            _save_ckpt_locked()

    def _record_job_succeeded(jid: str, res: Dict[str, Any]) -> None:
        if res.get("dry_run"):
            return
        with ckpt_lock:
            completed_from_ckpt[jid] = {
                "status": "succeeded",
                "finished_at_utc": res.get("finished_at_utc"),
                "source": res.get("source"),
                "target": res["target"],
                # R3e: a partial job is complete (--resume does not re-run it, since a
                # re-run repeats the same failures and is not idempotent yet, R3c), but
                # the flag is kept so a resumed run still reports it.
                "partial": bool(res.get("partial")),
            }
        _save_ckpt_locked()

    # Pre-mark disabled, filtered, or already-completed (resumed) jobs
    pending_ids: List[str] = []
    for j in jobs:
        jid = j["id"]
        if not j["enabled"]:
            results_by_id[jid] = {
                "id": jid,
                "name": j["name"],
                "source": j["source"],
                "target": j["target"],
                "target_format": j["target_format"],
                "status": "skipped",
                "reason": "disabled_in_manifest",
                "exit_code": 0,
                "dry_run": dry_run,
                "duration_sec": 0.0,
                "error": None,
                "validation": None,
            }
        elif only_set and jid not in only_set:
            results_by_id[jid] = {
                "id": jid,
                "name": j["name"],
                "source": j["source"],
                "target": j["target"],
                "target_format": j["target_format"],
                "status": "skipped",
                "reason": "filtered_by_only",
                "exit_code": 0,
                "dry_run": dry_run,
                "duration_sec": 0.0,
                "error": None,
                "validation": None,
            }
        elif jid in skip_set:
            results_by_id[jid] = {
                "id": jid,
                "name": j["name"],
                "source": j["source"],
                "target": j["target"],
                "target_format": j["target_format"],
                "status": "skipped",
                "reason": "filtered_by_skip",
                "exit_code": 0,
                "dry_run": dry_run,
                "duration_sec": 0.0,
                "error": None,
                "validation": None,
            }
        elif resume and _checkpoint_entry_matches(completed_from_ckpt.get(jid), j):
            was_partial = bool(completed_from_ckpt[jid].get("partial"))
            results_by_id[jid] = {
                "id": jid,
                "name": j["name"],
                "source": j["source"],
                "target": j["target"],
                "target_format": j["target_format"],
                "status": "skipped_completed",
                "reason": "resumed_from_checkpoint",
                "partial": was_partial,
                "exit_code": EXIT_PARTIAL if was_partial else 0,
                "dry_run": dry_run,
                "duration_sec": 0.0,
                "error": None,
                "validation": None,
            }
        else:
            pending_ids.append(jid)

    def _dep_succeeded(dep_id: str) -> bool:
        res = results_by_id.get(dep_id)
        return res is not None and res["status"] in ("succeeded", "skipped_completed")

    def _dep_failed_or_blocked(dep_id: str) -> bool:
        res = results_by_id.get(dep_id)
        return res is not None and res["status"] not in ("succeeded", "skipped_completed")

    shutdown = ShutdownController(tool_name="mail2mail batch", enabled=install_signal_handlers)
    # Forward an interruption to running jobs and bound the drain (R3d). The grace
    # period is read when the signal arrives, so tests can shorten it.
    job_procs = _JobProcessRegistry()
    shutdown.register_callback(lambda: job_procs.interrupt(INTERRUPT_GRACE_SEC))
    shutdown.register_force_callback(job_procs.kill_all)
    history_store = ThroughputHistoryStore.default(
        override_path=eta_history_path,
        enabled=use_eta_history,
    )
    child_env_overrides: Optional[Dict[str, str]] = None
    if not use_eta_history:
        child_env_overrides = {"MAIL2MAIL_THROUGHPUT_HISTORY": "off"}
    elif eta_history_path:
        child_env_overrides = {
            "MAIL2MAIL_THROUGHPUT_HISTORY": os.path.abspath(os.path.expanduser(eta_history_path))
        }

    batch_predictor = BatchEtaPredictor(
        jobs=[job_by_id[jid] for jid in pending_ids],
        concurrency=concurrency,
        history_store=history_store,
    )
    initial_eta_snap = batch_predictor.predict()
    progress = CliProgressTracker(
        label="mail2batch",
        unit="job",
        total=len(pending_ids),
        stream=sys.stderr,
        enabled=bool(show_progress and len(pending_ids) > 0),
        update_every=1,
        use_history=False,
        record_history=False,
    )
    progress.set_override_prediction(initial_eta_snap.to_eta_prediction())
    if progress.enabled:
        progress.render_initial_estimate(detail=f"queued: {len(pending_ids)} jobs")

    ok_cnt = 0
    fail_cnt = 0
    skip_dep_cnt = 0

    try:
        with shutdown:
            in_flight: Dict[concurrent.futures.Future, str] = {}
            with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
                while pending_ids or in_flight:
                    if shutdown.is_interrupted:
                        interrupted = True
                        break

                    # First propagate dependency failures for any remaining pending jobs
                    progressed = True
                    while progressed:
                        progressed = False
                        still_pending: List[str] = []
                        for jid in pending_ids:
                            j = job_by_id[jid]
                            failed_deps = [d for d in j["depends_on"] if _dep_failed_or_blocked(d)]
                            if failed_deps:
                                results_by_id[jid] = {
                                    "id": jid,
                                    "name": j["name"],
                                    "source": j["source"],
                                    "target": j["target"],
                                    "target_format": j["target_format"],
                                    "status": "skipped",
                                    "reason": f"dependency_failed: {', '.join(failed_deps)}",
                                    "exit_code": 0,
                                    "dry_run": dry_run,
                                    "duration_sec": 0.0,
                                    "error": None,
                                    "validation": None,
                                }
                                skip_dep_cnt += 1
                                batch_predictor.mark_skipped(jid)
                                eta_snap = batch_predictor.predict()
                                progress.update(
                                    delta=1,
                                    detail=f"ok: {ok_cnt} fail: {fail_cnt} skip: {skip_dep_cnt} last: {jid}",
                                    eta_override=eta_snap.to_eta_prediction(),
                                )
                                progressed = True
                            else:
                                still_pending.append(jid)
                        pending_ids = still_pending

                    # Submit ready jobs up to concurrency limit unless fail-fast stop was triggered
                    if not stop_triggered and not shutdown.is_interrupted:
                        next_pending: List[str] = []
                        for jid in pending_ids:
                            if len(in_flight) < concurrency and all(_dep_succeeded(d) for d in job_by_id[jid]["depends_on"]):
                                batch_predictor.mark_started(jid)
                                _record_job_started(jid)
                                fut = pool.submit(
                                    _execute_single_job,
                                    job_by_id[jid],
                                    dry_run,
                                    pst_lock,
                                    child_env_overrides,
                                    process_registry=job_procs,
                                )
                                in_flight[fut] = jid
                            else:
                                next_pending.append(jid)
                        pending_ids = next_pending

                    if not in_flight:
                        # Either stop_triggered with remaining pending jobs or all done
                        break

                    done, _ = concurrent.futures.wait(
                        in_flight.keys(),
                        return_when=concurrent.futures.FIRST_COMPLETED,
                        timeout=0.25,
                    )
                    for fut in done:
                        jid = in_flight.pop(fut)
                        try:
                            res = fut.result()
                        except Exception as exc:
                            j = job_by_id[jid]
                            res = {
                                "id": jid,
                                "name": j["name"],
                                "source": j["source"],
                                "target": j["target"],
                                "target_format": j["target_format"],
                                "status": "failed",
                                "exit_code": 1,
                                "dry_run": dry_run,
                                "duration_sec": 0.0,
                                "error": str(exc),
                                "validation": None,
                            }
                        results_by_id[jid] = res
                        if res["status"] == "succeeded":
                            ok_cnt += 1
                            _record_job_succeeded(jid, res)
                        elif res["status"] == "failed":
                            fail_cnt += 1
                            if on_error == "stop":
                                stop_triggered = True
                        parsed_items = _parse_job_item_count(res.get("stdout", ""))
                        batch_predictor.mark_completed(
                            jid,
                            duration_sec=float(res.get("duration_sec") or 0.0),
                            succeeded=(res["status"] == "succeeded"),
                            items_processed=parsed_items,
                            record_history=(not dry_run and use_eta_history),
                        )
                        eta_snap = batch_predictor.predict()
                        progress.update(
                            delta=1,
                            detail=f"ok: {ok_cnt} fail: {fail_cnt} last: {jid}",
                            eta_override=eta_snap.to_eta_prediction(),
                        )

                # The signal may have stopped the last running job, ending the loop
                # before its top-of-loop check saw the interruption.
                if shutdown.is_interrupted:
                    interrupted = True

                # Wait for any already-running jobs to finish cleanly if interrupted
                for fut, jid in list(in_flight.items()):
                    try:
                        res = fut.result()
                    except Exception as exc:
                        j = job_by_id[jid]
                        res = {
                            "id": jid,
                            "name": j["name"],
                            "source": j["source"],
                            "target": j["target"],
                            "target_format": j["target_format"],
                            "status": "failed",
                            "exit_code": 1,
                            "dry_run": dry_run,
                            "duration_sec": 0.0,
                            "error": str(exc),
                            "validation": None,
                        }
                    results_by_id[jid] = res
                    if res["status"] == "succeeded":
                        ok_cnt += 1
                        # Jobs that finish while an interruption drains must be
                        # checkpointed too, or --resume would run them again.
                        _record_job_succeeded(jid, res)
                    elif res["status"] == "failed":
                        fail_cnt += 1
                    parsed_items = _parse_job_item_count(res.get("stdout", ""))
                    batch_predictor.mark_completed(
                        jid,
                        duration_sec=float(res.get("duration_sec") or 0.0),
                        succeeded=(res["status"] == "succeeded"),
                        items_processed=parsed_items,
                        record_history=(not dry_run and use_eta_history),
                    )
                    eta_snap = batch_predictor.predict()
                    progress.update(
                        delta=1,
                        detail=f"ok: {ok_cnt} fail: {fail_cnt} last: {jid}",
                        eta_override=eta_snap.to_eta_prediction(),
                    )

                # Mark any unstarted jobs as aborted or interrupted
                for jid in pending_ids:
                    j = job_by_id[jid]
                    results_by_id[jid] = {
                        "id": jid,
                        "name": j["name"],
                        "source": j["source"],
                        "target": j["target"],
                        "target_format": j["target_format"],
                        "status": "interrupted" if interrupted else "aborted",
                        "reason": shutdown.interruption_reason if interrupted else "stopped_on_error",
                        "exit_code": 130 if interrupted else 0,
                        "dry_run": dry_run,
                        "duration_sec": 0.0,
                        "error": None,
                        "validation": None,
                    }
    finally:
        job_procs.cancel_timer()
        progress.finish(
            status="Paused" if interrupted else ("Failed" if fail_cnt > 0 else "Done"),
            detail=f"ok: {ok_cnt} fail: {fail_cnt}",
        )

    final_eta_snap = batch_predictor.predict()

    ordered_results = [results_by_id[j["id"]] for j in jobs]
    succeeded = sum(1 for r in ordered_results if r["status"] == "succeeded")
    failed = sum(1 for r in ordered_results if r["status"] == "failed")
    skipped = sum(1 for r in ordered_results if r["status"] in ("skipped", "skipped_completed"))
    aborted = sum(1 for r in ordered_results if r["status"] in ("aborted", "interrupted"))
    # Partial jobs (EXIT_PARTIAL from the converter, F5) are also counted in
    # succeeded or skipped; this count keeps their signal visible (R3e).
    partial_cnt = sum(
        1 for r in ordered_results
        if r.get("partial") and r["status"] in ("succeeded", "skipped_completed")
    )

    if interrupted:
        overall_status = "interrupted"
    elif failed > 0:
        overall_status = "failed"
    else:
        overall_status = "success"

    report: Dict[str, Any] = {
        "status": overall_status,
        "manifest": source_manifest_path,
        "name": plan["name"],
        "version": plan["version"],
        "dry_run": bool(dry_run),
        "on_error": on_error,
        "concurrency": concurrency,
        "checkpoint": eff_checkpoint,
        "started_at_utc": started_at,
        "finished_at_utc": _utc_now_iso(),
        "duration_sec": round(time.monotonic() - t_batch_start, 3),
        "predictive_eta": {
            "initial_eta_sec": round(initial_eta_snap.eta_sec, 3) if initial_eta_snap.eta_sec is not None else None,
            "initial_eta_low_sec": round(initial_eta_snap.eta_low_sec, 3) if initial_eta_snap.eta_low_sec is not None else None,
            "initial_eta_high_sec": round(initial_eta_snap.eta_high_sec, 3) if initial_eta_snap.eta_high_sec is not None else None,
            "used_historical_throughput": initial_eta_snap.used_historical_throughput,
            "final_calibration_factor": round(final_eta_snap.calibration_factor, 3),
            "total_estimated_items": final_eta_snap.total_estimated_items,
            "completed_items": final_eta_snap.completed_items,
        },
        "summary": {
            "total_jobs": len(ordered_results),
            "succeeded": succeeded,
            "failed": failed,
            "skipped": skipped,
            "aborted": aborted,
            "partial": partial_cnt,
        },
        "jobs": ordered_results,
    }

    if eff_report and not dry_run:
        _atomic_write_json(eff_report, report)

    return report


def format_batch_report(report: Dict[str, Any]) -> str:
    """Format a batch execution report dictionary into a clear human-readable CLI summary."""
    s = report["summary"]
    lines = [
        "=" * 74,
        "                   MAIL2MAIL BATCH EXECUTION REPORT",
        "=" * 74,
        f"Batch Name:   {report['name']}",
        f"Manifest:     {report['manifest'] or '(in-memory)'}",
        f"Mode:         {'DRY-RUN' if report['dry_run'] else 'LIVE'} | on_error={report['on_error']} | concurrency={report['concurrency']}",
        f"Status:       {report['status'].upper()} ({format_duration(report['duration_sec'])} / {report['duration_sec']:.2f}s)",
    ]
    pe = report.get("predictive_eta")
    if isinstance(pe, dict) and pe.get("initial_eta_sec") is not None:
        hist_tag = "history" if pe.get("used_historical_throughput") else "live"
        lines.append(
            f"Predictive:   Initial ETA {format_eta(pe['initial_eta_sec'])} | "
            f"calibration={pe.get('final_calibration_factor', 1.0):.2f}x | source={hist_tag}"
        )
    lines.extend([
        "-" * 74,
        f"Summary:      Total={s['total_jobs']} | Succeeded={s['succeeded']} | Failed={s['failed']} | Skipped={s['skipped']} | Aborted={s['aborted']} | Partial={s.get('partial', 0)}",
        "-" * 74,
        "Jobs:",
    ])
    for j in report["jobs"]:
        badge = j["status"].upper()
        if j.get("partial") and j["status"] == "succeeded":
            badge = "SUCCEEDED-PARTIAL"
        val_txt = ""
        if j.get("validation"):
            v = j["validation"]
            val_txt = f" | validate={'PASS' if v['valid'] else 'FAIL'}"
        extra = ""
        if j.get("reason"):
            extra = f" ({j['reason']})"
        elif j.get("error"):
            first_line = str(j["error"]).splitlines()[0][:120]
            extra = f" -> {first_line}"
        lines.append(
            f"  [{badge:17}] {j['id']} ({j['target_format']}): {j['source']} -> {j['target']} "
            f"[{j.get('duration_sec', 0.0):.2f}s]{val_txt}{extra}"
        )
    lines.append("=" * 74)
    return "\n".join(lines)


def build_export_arg_parser(prog: Optional[str] = None) -> argparse.ArgumentParser:
    base_prog = prog or "mail2batch"
    ap = argparse.ArgumentParser(
        prog=f"{base_prog} export",
        description="Dump a batch execution queue report or batch manifest JSON file directly to a formatted CSV file.",
    )
    ap.add_argument(
        "input",
        help="Path to batch execution report JSON or batch manifest JSON file",
    )
    ap.add_argument(
        "output",
        nargs="?",
        default=None,
        help="Destination CSV file path, or '-' to stream CSV to stdout (default: <input>.csv)",
    )
    ap.add_argument(
        "-o", "--out",
        dest="out_flag",
        default=None,
        help="Destination CSV file path, or '-' for stdout (overrides positional output)",
    )
    ap.add_argument(
        "--status",
        choices=list(VALID_BATCH_STATUS_FILTERS),
        default="all",
        help="Filter exported batch tasks by status bucket (default: all)",
    )
    ap.add_argument(
        "--format",
        dest="target_format",
        choices=list(VALID_BATCH_FORMATS),
        default="all",
        help="Filter exported batch tasks by target format (default: all)",
    )
    ap.add_argument(
        "--include-options",
        action="store_true",
        help="Include an options_json column containing per-job conversion options",
    )
    ap.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Print structured JSON export summary",
    )
    ap.add_argument(
        "-q", "--quiet",
        action="store_true",
        help="Suppress human-readable export confirmation message",
    )
    return ap


def run_export_cli(argv: List[str], prog: Optional[str] = None) -> None:
    ap = build_export_arg_parser(prog=prog)
    args = ap.parse_args(argv)
    output_path = args.out_flag if args.out_flag is not None else (args.output or default_csv_output_path(args.input))
    try:
        summary = export_batch_queue_to_csv(
            args.input,
            output_path,
            status=args.status,
            target_format=args.target_format,
            include_options=bool(args.include_options),
        )
    except (FileNotFoundError, CsvExportError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(2)

    if output_path.strip() == "-":
        if args.as_json:
            print(json.dumps(summary, indent=2), file=sys.stderr)
        return

    if args.as_json:
        print(json.dumps(summary, indent=2))
    elif not args.quiet:
        print(format_csv_export_summary(summary))


_SCAN_MAIL_FILE_EXTS = (
    ".mbox",
    ".mbx",
    ".mbox.gz",
    ".mbox.bz2",
    ".mbox.xz",
    ".eml",
    ".emlx",
    ".msg",
    ".olm",
    ".pst",
    ".zip",
    ".tar",
    ".tar.gz",
    ".tgz",
    ".tar.bz2",
    ".tar.xz",
)


def _slugify_job_id(name: str, seen: Set[str]) -> str:
    stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.strip().lower()).strip("_") or "mailbox_job"
    if stem.startswith("-"):
        stem = f"job_{stem.lstrip('-')}"
    candidate = stem
    idx = 2
    while candidate in seen:
        candidate = f"{stem}_{idx}"
        idx += 1
    seen.add(candidate)
    return candidate


def _is_scannable_mail_file(filename: str) -> bool:
    lower = filename.lower()
    return any(lower.endswith(ext) for ext in _SCAN_MAIL_FILE_EXTS)


def _is_scannable_mail_dir(dir_path: str) -> bool:
    lower = os.path.basename(dir_path).lower()
    if lower.endswith((".mbox", ".imapmbox", ".sbd")):
        return True
    try:
        entries = os.listdir(dir_path)
    except OSError:
        return False
    lower_entries = {e.lower() for e in entries}
    if "cur" in lower_entries and "new" in lower_entries:
        return True
    for entry in entries:
        el = entry.lower()
        if el.endswith((".eml", ".emlx", ".msg", ".sbd")):
            return True
    return False


def _target_path_for_scanned_source(base_name: str, target_format: str, out_dir: str) -> str:
    clean_out = out_dir.rstrip("/\\") or "./converted"
    if target_format == "mbox":
        return os.path.join(clean_out, f"{base_name}.mbox.gz")
    if target_format == "pst":
        return os.path.join(clean_out, f"{base_name}.pst")
    return os.path.join(clean_out, f"{base_name}_eml")


def build_starter_manifest(
    *,
    name: Optional[str] = None,
    scan_dir: Optional[str] = None,
    target_format: str = "eml",
    out_dir: Optional[str] = None,
    concurrency: int = 2,
    on_error: str = "continue",
    validate_after: bool = True,
    manifest_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Generate a schema-valid v1.0 batch manifest dictionary either from a clean starter template
    or by scanning a local directory for mailbox archives.
    """
    fmt = target_format.strip().lower().lstrip(".")
    if fmt not in SUPPORTED_TARGET_FORMATS:
        raise ValueError(f"Unsupported target format {target_format!r}; expected one of {SUPPORTED_TARGET_FORMATS}")
    if on_error not in SUPPORTED_ON_ERROR:
        raise ValueError(f"Unsupported on_error policy {on_error!r}; expected one of {SUPPORTED_ON_ERROR}")
    if not _is_strict_int(concurrency) or concurrency < 1:
        raise ValueError(f"concurrency must be an integer >= 1, got {concurrency!r}")

    jobs: List[Dict[str, Any]] = []
    if scan_dir is not None:
        resolved_scan = os.path.abspath(os.path.expanduser(scan_dir))
        if not os.path.isdir(resolved_scan):
            raise FileNotFoundError(f"Scan directory does not exist or is not a directory: {scan_dir}")
        dest_root = out_dir or f"./converted_{fmt}"
        seen_ids: Set[str] = set()
        for entry in sorted(os.listdir(resolved_scan)):
            if entry.startswith("."):
                continue
            full_path = os.path.join(resolved_scan, entry)
            is_candidate = False
            if os.path.isfile(full_path) and _is_scannable_mail_file(entry):
                is_candidate = True
            elif os.path.isdir(full_path) and _is_scannable_mail_dir(full_path):
                is_candidate = True
            if not is_candidate:
                continue

            stem = entry
            for multi_ext in (".mbox.gz", ".mbox.bz2", ".mbox.xz", ".tar.gz", ".tar.bz2", ".tar.xz"):
                if stem.lower().endswith(multi_ext):
                    stem = stem[: -len(multi_ext)]
                    break
            else:
                stem = os.path.splitext(stem)[0] or entry

            job_id = _slugify_job_id(stem, seen_ids)
            source_ref = (
                os.path.relpath(full_path, manifest_dir)
                if manifest_dir
                else full_path
            )
            if source_ref.startswith("-"):
                source_ref = full_path
            jobs.append(
                {
                    "id": job_id,
                    "name": f"Convert {entry} to {fmt.upper()}",
                    "source": source_ref,
                    "target": _target_path_for_scanned_source(job_id, fmt, dest_root),
                    "target_format": fmt,
                    "enabled": True,
                }
            )
        if not jobs:
            raise ValueError(f"No supported mailbox files or directories were discovered in {scan_dir!r}.")
    else:
        dest_root = out_dir or "./converted"
        jobs = [
            {
                "id": "archive_primary",
                "name": "Primary MBOX to EML Hierarchy",
                "source": "./mailboxes/primary.mbox",
                "target": _target_path_for_scanned_source("primary", fmt, dest_root),
                "target_format": fmt,
                "options": {"dedup": "auto"},
                "enabled": True,
            },
            {
                "id": "archive_thunderbird",
                "name": "Thunderbird Maildir to Compressed MBOX",
                "source": "./mailboxes/thunderbird_profile",
                "target": os.path.join(dest_root, "thunderbird_backup.mbox.gz"),
                "target_format": "mbox",
                "depends_on": ["archive_primary"],
                "enabled": True,
            },
        ]

    manifest: Dict[str, Any] = {
        "version": MANIFEST_SCHEMA_VERSION,
        "name": name or (f"Scanned {os.path.basename(os.path.abspath(scan_dir))} Migration" if scan_dir else "Local Mailbox Migration Batch"),
        "on_error": on_error,
        "concurrency": concurrency,
        "checkpoint": "./batch_checkpoint.json",
        "report": "./batch_report.json",
        "defaults": {
            "dedup": "auto",
            "validate_after": bool(validate_after),
        },
        "jobs": jobs,
    }
    # Validate generated manifest against canonical schema before returning
    normalize_and_validate_manifest(manifest, manifest_dir=manifest_dir or os.getcwd(), check_sources_exist=False)
    return manifest


def build_init_arg_parser(prog: Optional[str] = None) -> argparse.ArgumentParser:
    base_prog = prog or "mail2batch"
    ap = argparse.ArgumentParser(
        prog=f"{base_prog} init",
        description="Scaffold a valid v1.0 JSON batch conversion manifest from a starter template or by scanning a local directory.",
    )
    ap.add_argument(
        "output",
        nargs="?",
        default="batch_manifest.json",
        help="Destination JSON manifest path (default: batch_manifest.json)",
    )
    ap.add_argument(
        "--scan",
        dest="scan_dir",
        default=None,
        help="Optional local folder to scan for supported mailbox files/directories",
    )
    ap.add_argument(
        "--to",
        dest="target_format",
        choices=list(SUPPORTED_TARGET_FORMATS),
        default="eml",
        help="Target output format for generated jobs (default: eml)",
    )
    ap.add_argument(
        "--out-dir",
        dest="out_dir",
        default=None,
        help="Output base directory for generated job targets",
    )
    ap.add_argument(
        "--name",
        default=None,
        help="Human-readable batch name stored in the manifest",
    )
    ap.add_argument(
        "--concurrency",
        type=int,
        default=2,
        help="Worker concurrency stored in the manifest (default: 2)",
    )
    ap.add_argument(
        "--on-error",
        choices=list(SUPPORTED_ON_ERROR),
        default="continue",
        help="Error handling policy stored in the manifest (default: continue)",
    )
    ap.add_argument(
        "--no-validate-after",
        action="store_true",
        help="Disable default post-conversion validation in generated defaults",
    )
    ap.add_argument(
        "--force",
        action="store_true",
        help="Overwrite output manifest if it already exists",
    )
    ap.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Print generated manifest summary as JSON",
    )
    return ap


def run_init_cli(argv: List[str], prog: Optional[str] = None) -> None:
    ap = build_init_arg_parser(prog=prog)
    args = ap.parse_args(argv)
    out_path = os.path.normpath(os.path.abspath(os.path.expanduser(args.output)))

    if os.path.exists(out_path) and not args.force:
        print(f"Error: Manifest already exists at {out_path}. Pass --force to overwrite.", file=sys.stderr)
        sys.exit(2)

    try:
        manifest = build_starter_manifest(
            name=args.name,
            scan_dir=args.scan_dir,
            target_format=args.target_format,
            out_dir=args.out_dir,
            concurrency=args.concurrency,
            on_error=args.on_error,
            validate_after=not args.no_validate_after,
            manifest_dir=os.path.dirname(out_path) or os.getcwd(),
        )
        _atomic_write_json(out_path, manifest)
    except (FileNotFoundError, ValueError, ManifestValidationError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(2)

    summary = {
        "manifest": out_path,
        "name": manifest["name"],
        "version": manifest["version"],
        "job_count": len(manifest["jobs"]),
        "target_format": args.target_format,
        "scanned_dir": os.path.abspath(args.scan_dir) if args.scan_dir else None,
    }
    if args.as_json:
        print(json.dumps(summary, indent=2))
    else:
        mode_note = f" (scanned {summary['scanned_dir']})" if summary["scanned_dir"] else " (starter template)"
        print(f"Created batch manifest: {out_path} — {summary['job_count']} job(s){mode_note}")
        print(f"Validate next: mail2mail batch {out_path} --validate-only")


def build_arg_parser(prog: Optional[str] = None) -> argparse.ArgumentParser:
    base_prog = prog or "mail2batch"
    ap = argparse.ArgumentParser(
        prog=base_prog,
        description="Execute queued mailbox conversions from a JSON batch manifest file.",
        epilog=(
            "Subcommands:\n"
            f"  {base_prog} init [output.json] [--scan <dir>] [--to eml|mbox|pst]\n"
            "      Generate a valid v1.0 starter batch manifest or auto-scan a local folder.\n"
            f"  {base_prog} export <input.json> [output.csv]\n"
            "      Dump a batch queue report or manifest to formatted CSV.\n"
            f"  Run `{base_prog} init --help` or `{base_prog} export --help` for full options."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("manifest", help="Path to JSON batch manifest file")
    ap.add_argument("--dry-run", action="store_true", help="Preview all queued conversions without writing output files")
    ap.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate manifest JSON schema, dependencies, and source paths without running conversions",
    )
    ap.add_argument(
        "--validate-after",
        action="store_true",
        default=None,
        help="Run mail2mail_validate with source reconciliation after every converted job",
    )
    ap.add_argument(
        "--on-error",
        choices=["continue", "stop"],
        default=None,
        help="Override manifest error policy: 'continue' (default) or 'stop' (fail-fast)",
    )
    ap.add_argument(
        "--concurrency",
        type=int,
        default=None,
        help="Override worker concurrency for independent jobs (default from manifest or 1)",
    )
    ap.add_argument(
        "--only",
        help="Comma-separated list of job IDs to execute (skips all other jobs)",
    )
    ap.add_argument(
        "--skip",
        help="Comma-separated list of job IDs to skip",
    )
    ap.add_argument(
        "--checkpoint",
        help="Path to JSON batch checkpoint file for saving progress across runs",
    )
    ap.add_argument(
        "--resume",
        action="store_true",
        help="Resume from checkpoint file, skipping jobs previously marked succeeded",
    )
    ap.add_argument(
        "--report",
        help="Path to write full JSON batch execution report",
    )
    ap.add_argument(
        "--allow-partial",
        action="store_true",
        help=(
            f"Exit 0 instead of {EXIT_PARTIAL} when every job succeeded but some were partial "
            "(their converter reported FAILED or DEGRADED messages)"
        ),
    )
    ap.add_argument(
        "--export-csv",
        dest="export_csv",
        default=None,
        help="Path to dump the completed batch queue execution report directly to a formatted CSV file (or '-' for stdout)",
    )
    ap.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Print structured JSON report to stdout",
    )
    ap.add_argument(
        "--no-progress",
        action="store_true",
        help="Disable live CLI progress bar and ETA output on stderr",
    )
    ap.add_argument(
        "--eta-history",
        help="Path to JSON file storing historical throughput for predictive batch ETA",
    )
    ap.add_argument(
        "--no-eta-history",
        action="store_true",
        help="Disable historical throughput lookup and persistence for predictive batch ETA",
    )
    ap.add_argument(
        "-q", "--quiet",
        action="store_true",
        help="Suppress live progress output",
    )
    return ap


def main(argv: Optional[List[str]] = None, prog: Optional[str] = None) -> None:
    argv_list = list(sys.argv[1:] if argv is None else argv)
    if argv_list and argv_list[0].lower() in ("export", "export-csv"):
        run_export_cli(argv_list[1:], prog=prog)
        return
    if argv_list and argv_list[0].lower() in ("init", "init-manifest"):
        run_init_cli(argv_list[1:], prog=prog)
        return

    ap = build_arg_parser(prog=prog)
    args = ap.parse_args(argv_list)

    only_list = [x.strip() for x in args.only.split(",") if x.strip()] if args.only else None
    skip_list = [x.strip() for x in args.skip.split(",") if x.strip()] if args.skip else None

    if args.validate_only:
        try:
            raw_data, resolved_dir = load_manifest_data(args.manifest)
            plan = normalize_and_validate_manifest(raw_data, manifest_dir=resolved_dir, check_sources_exist=True)
        except (FileNotFoundError, ManifestValidationError) as exc:
            if args.as_json:
                print(
                    json.dumps(
                        {
                            "valid": False,
                            "manifest": args.manifest,
                            "errors": getattr(exc, "errors", [str(exc)]),
                        },
                        indent=2,
                    )
                )
            else:
                print(f"Manifest validation failed: {exc}", file=sys.stderr)
            sys.exit(2)

        summary = {
            "valid": True,
            "manifest": os.path.abspath(args.manifest),
            "name": plan["name"],
            "job_count": len(plan["jobs"]),
            "enabled_jobs": sum(1 for j in plan["jobs"] if j["enabled"]),
            "on_error": plan["on_error"],
            "concurrency": plan["concurrency"],
            "jobs": [
                {
                    "id": j["id"],
                    "source": j["source"],
                    "target": j["target"],
                    "target_format": j["target_format"],
                    "depends_on": j["depends_on"],
                    "enabled": j["enabled"],
                }
                for j in plan["jobs"]
            ],
        }
        if args.as_json:
            print(json.dumps(summary, indent=2))
        else:
            print(f"Manifest valid: {plan['name']} ({summary['enabled_jobs']}/{summary['job_count']} job(s) enabled)")
        return

    try:
        report = run_batch(
            manifest_or_path=args.manifest,
            dry_run=bool(args.dry_run),
            on_error_override=args.on_error,
            concurrency_override=args.concurrency,
            only_jobs=only_list,
            skip_jobs=skip_list,
            checkpoint_path=args.checkpoint,
            resume=bool(args.resume),
            report_path=args.report,
            validate_after_override=True if args.validate_after else None,
            show_progress=(not args.as_json and not args.quiet and not args.no_progress),
            eta_history_path=args.eta_history,
            use_eta_history=not args.no_eta_history,
        )
    except (FileNotFoundError, ManifestValidationError, BatchLockedError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(2)
    except Exception as exc:
        print(f"Batch execution failed: {exc}", file=sys.stderr)
        sys.exit(2)

    report_stream = sys.stderr if (args.export_csv and args.export_csv.strip() == "-") else sys.stdout
    if args.export_csv:
        try:
            csv_summary = export_batch_report_dict_to_csv(
                report,
                args.export_csv,
                source_label=report.get("manifest") or os.path.abspath(args.manifest),
            )
            if not args.as_json and not args.quiet and args.export_csv.strip() != "-":
                print(format_csv_export_summary(csv_summary))
        except (CsvExportError, OSError) as exc:
            print(f"Error exporting batch queue CSV: {exc}", file=sys.stderr)
            sys.exit(2)

    if args.as_json:
        print(json.dumps(report, indent=2), file=report_stream)
    elif not (args.export_csv and args.export_csv.strip() == "-"):
        print(format_batch_report(report), file=report_stream)

    if report["status"] == "interrupted":
        sys.exit(130)
    if report["status"] != "success":
        sys.exit(1)
    partial_jobs = report["summary"].get("partial", 0)
    if partial_jobs and not args.allow_partial:
        print(
            f"{partial_jobs} job(s) finished with failed or degraded messages; exiting with code "
            f"{EXIT_PARTIAL}. Pass --allow-partial to exit 0.",
            file=sys.stderr,
        )
        sys.exit(EXIT_PARTIAL)


if __name__ == "__main__":
    main()
