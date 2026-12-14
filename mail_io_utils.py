#!/usr/bin/env python3
"""
mail_io_utils.py — Shared pure-stdlib atomic file I/O and CSV safety utilities for mail2mail.

Centralizes reusable persistence and spreadsheet-safety primitives used across
jmap_logger, mail_batch, mail_audit, and mail_csv_export with zero third-party dependencies.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from typing import Any

CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_CSV_FORMULA_LEAD_TRIGGERS = ("=", "+", "-", "@", "\uff1d", "\uff0b", "\uff0d", "\uff20")
_PLAIN_NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def atomic_write_json(
    path: str,
    payload: Any,
    *,
    prefix: str = ".m2m_json_",
    indent: int = 2,
) -> None:
    """Atomically serialize JSON to disk via temp file + fsync + os.replace."""
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=parent or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=indent)
            fh.write("\n")
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def csv_formula_safe_str(text: str, *, allow_plain_numbers: bool = False) -> str:
    """Neutralize spreadsheet formula-injection prefixes on untrusted string cells."""
    if not text:
        return ""
    stripped_leading = text.lstrip(" \t\r\n\v\f\ufeff")
    if text[0] in CSV_FORMULA_PREFIXES or (
        stripped_leading and stripped_leading[0] in _CSV_FORMULA_LEAD_TRIGGERS
    ):
        if allow_plain_numbers and _PLAIN_NUMBER_RE.match(text):
            return text
        return "'" + text
    return text
