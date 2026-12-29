#!/usr/bin/env python3
"""
mail2jmap.py — Pure Python RFC 8620 / RFC 8621 JMAP Client & Mail Ingestion Engine

Connects to Fastmail or any standards-compliant JMAP (JSON Meta Application Protocol)
server (RFC 8620 Core, RFC 8621 Mail) to synchronize mailboxes directly into:
  - Microsoft Outlook .pst archives (via mail2pst)
  - Standard .mbox / .mbox.gz files (via mail2mbox)
  - Clean .eml directory trees (via mail2eml)

Zero third-party dependencies — built entirely on Python's standard library
(urllib.request, json, ssl, email).

Examples:
  # Ingest entire Fastmail account into an Outlook PST
  python mail2jmap.py --token "fmu1-xxxx-xxxx" --out "fastmail.pst"

  # Sync specific folders with incremental delta checkpointing
  python mail2jmap.py --token "fmu1-xxxx-xxxx" --folders "Inbox,Archive" --checkpoint "sync.json" --out "fastmail.mbox"

  # Connect to custom JMAP server (e.g. Stalwart, Apache James, Cyrus)
  python mail2jmap.py --session-url "https://mail.example.com/.well-known/jmap" --token "secret" --out "out_eml/"
"""

from __future__ import annotations

import argparse
import base64
import email.message
import email.utils
import ipaddress
import json
import mimetypes
import os
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

import mail_formats
from jmap_logger import JmapOperationLogger, format_eta
from mail_csv_export import (
    CsvExportError,
    VALID_LOG_LEVELS,
    default_csv_output_path,
    export_jmap_log_to_csv,
    format_csv_export_summary,
)
from mail_formats import MailRecord, default_flags
from mail_progress import CliProgressTracker, ThroughputHistoryStore, format_duration


# Default Fastmail session URL
FASTMAIL_SESSION_URL = "https://api.fastmail.com/jmap/session"
MAX_JMAP_RESPONSE_BYTES = 64 * 1024 * 1024  # 64 MiB cap on HTTP responses


def _is_blocked_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(addr, ipaddress.IPv4Address):
        return (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
            or addr.is_unspecified
            or (addr in ipaddress.ip_network("100.64.0.0/10"))
            or (addr in ipaddress.ip_network("198.18.0.0/15"))
        )
    if addr.ipv4_mapped is not None:
        return _is_blocked_ip(addr.ipv4_mapped)
    if addr.sixtofour is not None or addr.teredo is not None:
        return True
    if addr in ipaddress.ip_network("64:ff9b::/96"):
        embedded = ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
        return _is_blocked_ip(embedded)
    if (
        addr in ipaddress.ip_network("64:ff9b:1::/48")
        or addr in ipaddress.ip_network("2001:2::/48")
        or addr in ipaddress.ip_network("2001:10::/28")
        or addr in ipaddress.ip_network("2001:20::/28")
        or addr in ipaddress.ip_network("2001:db8::/32")
        or addr in ipaddress.ip_network("2002::/16")
        or addr in ipaddress.ip_network("fec0::/10")
    ):
        return True
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
        or addr.is_site_local
    )


def _validate_public_jmap_host(hostname: str) -> None:
    clean = hostname.strip().strip("[]")
    if not clean:
        raise JmapError("JMAP URL is missing a valid hostname.")
    try:
        ip_obj = ipaddress.ip_address(clean)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        if _is_blocked_ip(ip_obj):
            raise JmapError(f"Refusing to send JMAP Bearer token to non-public IP address '{clean}'.")
        return
    try:
        infos = socket.getaddrinfo(clean, None, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise JmapError(f"Unable to resolve JMAP host '{clean}': {exc}") from exc
    if not infos:
        raise JmapError(f"JMAP host '{clean}' resolved to zero addresses.")
    for info in infos:
        raw_addr = info[4][0].split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(raw_addr)
        except ValueError as exc:
            raise JmapError(f"JMAP host '{clean}' resolved to an invalid IP '{raw_addr}'.") from exc
        if _is_blocked_ip(resolved_ip):
            raise JmapError(
                f"Refusing to send JMAP Bearer token to host '{clean}' resolving to non-public IP '{raw_addr}'."
            )


def _is_loopback_host(host: Optional[str]) -> bool:
    """Return True strictly for loopback hostnames/addresses (127.0.0.1, localhost, ::1)."""
    if not host:
        return False
    normalized = host.strip().strip("[]").lower()
    return normalized in ("127.0.0.1", "localhost", "::1")


def _contains_control_chars(value: str) -> bool:
    """Return True if value contains ASCII control characters (including CR/LF/NUL/DEL)."""
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _sanitize_header_value(value: Any) -> str:
    """Strip CR, LF, and NUL bytes from untrusted header text so EmailMessage never raises ValueError."""
    if value is None:
        return ""
    text = str(value).replace("\x00", "")
    return re.sub(r"[\r\n]+", " ", text).strip()


def _format_safe_address(entry: Any) -> str:
    """Format a JMAP address dict safely with CR/LF stripped."""
    if not isinstance(entry, dict):
        return _sanitize_header_value(entry)
    name = _sanitize_header_value(entry.get("name") or "")
    addr = _sanitize_header_value(entry.get("email") or "")
    if not addr:
        return name
    return _sanitize_header_value(email.utils.formataddr((name, addr)))


def _effective_port(parsed: urllib.parse.ParseResult) -> int:
    if parsed.port is not None:
        return parsed.port
    return 443 if parsed.scheme.lower() == "https" else 80


def _validate_session_api_url(session_url: str, api_url: str) -> None:
    """Reject https->http downgrade and cross-origin apiUrl redirects during JMAP session discovery."""
    if not isinstance(api_url, str) or not api_url.strip():
        raise JmapError("JMAP session did not specify an apiUrl.")
    if _contains_control_chars(api_url) or any(ch.isspace() for ch in api_url):
        raise JmapError("Invalid JMAP apiUrl: must not contain control characters, CR/LF, or whitespace.")

    sess_parsed = urllib.parse.urlparse(session_url)
    api_parsed = urllib.parse.urlparse(api_url)
    sess_scheme = sess_parsed.scheme.lower()
    api_scheme = api_parsed.scheme.lower()

    if api_scheme not in ("https", "http") or not api_parsed.netloc or not api_parsed.hostname:
        raise JmapError(f"Unsupported or invalid JMAP apiUrl scheme: {api_url}")

    if sess_scheme == "https" and api_scheme != "https":
        raise JmapError(
            f"Refusing JMAP session apiUrl downgrade from https:// to {api_scheme}:// ({api_url})."
        )

    if api_scheme == "http" and not _is_loopback_host(api_parsed.hostname):
        raise JmapError(
            f"Refusing plaintext http:// JMAP apiUrl to non-loopback host '{api_parsed.hostname}'."
        )

    sess_host = (sess_parsed.hostname or "").strip().strip("[]").lower()
    api_host = (api_parsed.hostname or "").strip().strip("[]").lower()
    if sess_host != api_host:
        raise JmapError(
            f"Refusing cross-origin JMAP apiUrl host '{api_host}' (expected session host '{sess_host}')."
        )

    try:
        sess_port = _effective_port(sess_parsed)
        api_port = _effective_port(api_parsed)
    except ValueError as exc:
        raise JmapError(f"Invalid port in JMAP URL: {exc}") from exc

    port_ok = (
        sess_port == api_port
        if sess_scheme == api_scheme
        else (
            sess_port == api_port
            or (
                _is_loopback_host(api_host)
                and sess_scheme == "http"
                and api_scheme == "https"
                and sess_port == 80
                and api_port == 443
            )
        )
    )
    if not port_ok:
        raise JmapError(
            f"Refusing cross-origin JMAP apiUrl port {api_port} (expected session port {sess_port})."
        )

    decoded_path = urllib.parse.unquote(api_parsed.path or "")
    if ".." in decoded_path.replace("\\", "/").split("/"):
        raise JmapError(f"Refusing JMAP URL with path traversal segment ('..'): {api_url}")


def _safe_output_path(output: str) -> str:
    """Validate output path and reject leading '-' CLI flag injection before forwarding to exporters."""
    if not isinstance(output, str) or not output.strip() or _contains_control_chars(output):
        raise JmapError(f"Invalid output path: {output!r}")
    if output.lstrip().startswith("-"):
        raise JmapError(
            f"Refusing unsafe output path starting with '-': {output!r}; pass an explicit path such as './{output.lstrip()}'."
        )
    resolved = os.path.abspath(os.path.normpath(output))
    if resolved.startswith("-"):
        raise JmapError(f"Unsafe resolved output path cannot start with '-': {resolved!r}")
    return resolved


class JmapError(Exception):
    """Base exception for JMAP protocol and network failures."""
    pass


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse all HTTP redirects on JMAP requests to prevent Bearer credential leaks and TLS downgrades."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise JmapError(
            f"Refusing HTTP {code} redirect during JMAP request (redirects are disabled to protect Bearer credentials and TLS)."
        )

    def http_error_302(self, req, fp, code, msg, headers):
        raise JmapError(
            f"Refusing HTTP {code} redirect during JMAP request (redirects are disabled to protect Bearer credentials and TLS)."
        )

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


class JmapSession:
    """Represents an RFC 8620 JMAP Session Resource."""

    def __init__(
        self,
        session_url: str,
        token: str = "",
        insecure: bool = False,
        logger: Optional[JmapOperationLogger] = None,
    ) -> None:
        self.session_url = session_url
        self.token = token or os.environ.get("MAIL2MAIL_JMAP_TOKEN", "")
        self.insecure = insecure
        self.logger: Optional[JmapOperationLogger] = logger
        if self.logger and self.token:
            self.logger.register_secret(self.token)
        self.api_url: str = ""
        self.download_url: str = ""
        self.upload_url: str = ""
        self.primary_account_id: str = ""
        self.accounts: Dict[str, Any] = {}
        self.capabilities: Dict[str, Any] = {}
        self.raw_session: Dict[str, Any] = {}

    def __repr__(self) -> str:
        return (
            f"JmapSession(session_url={self.session_url!r}, "
            f"token='<REDACTED>', insecure={self.insecure!r}, "
            f"primary_account_id={self.primary_account_id!r})"
        )

    def _create_ssl_context(self, hostname: Optional[str] = None) -> ssl.SSLContext:
        if self.insecure:
            target_host = hostname if hostname is not None else urllib.parse.urlparse(self.session_url).hostname
            raise JmapError(
                f"Refusing --insecure for host '{target_host}': TLS certificate verification cannot be "
                f"disabled (CERT_NONE is prohibited); use a trusted certificate or loopback http:// for local tests."
            )
        ctx = ssl.create_default_context()
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        return ctx

    def _validated_bearer_token(self) -> str:
        """Validate the active JMAP Bearer token before attaching an Authorization header."""
        token = self.token or ""
        if not token or not token.strip():
            raise JmapError(
                "Missing JMAP Bearer token: provide --token or set the MAIL2MAIL_JMAP_TOKEN environment variable."
            )
        if _contains_control_chars(token) or any(ch.isspace() for ch in token):
            raise JmapError(
                "Invalid JMAP Bearer token: must not contain whitespace, control characters, or CR/LF."
            )
        if self.logger:
            self.logger.register_secret(token)
        return token

    def request(
        self,
        method: str,
        url: str,
        json_data: Optional[Dict[str, Any]] = None,
        jmap_methods: Optional[List[str]] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        """Perform an HTTP request with JMAP Bearer Token authentication."""
        t0 = time.perf_counter()
        req_bytes = 0
        try:
            if _contains_control_chars(method) or not method.strip():
                raise JmapError("Invalid HTTP method: must not contain control characters or CR/LF.")
            if _contains_control_chars(url) or any(ch.isspace() for ch in url):
                raise JmapError("Invalid JMAP URL: must not contain control characters, CR/LF, or whitespace.")
            bearer_token = self._validated_bearer_token()

            parsed = urllib.parse.urlparse(url)
            scheme = parsed.scheme.lower()
            if scheme not in ("https", "http") or not parsed.netloc or not parsed.hostname:
                raise JmapError(f"Unsupported or invalid JMAP URL scheme: {url}")

            if scheme == "http" and not _is_loopback_host(parsed.hostname):
                raise JmapError(
                    f"Refusing to send JMAP Bearer token over plaintext http:// to non-loopback host "
                    f"'{parsed.hostname}'; use https://."
                )

            if not (scheme == "http" and _is_loopback_host(parsed.hostname)):
                _validate_public_jmap_host(parsed.hostname)

            headers = {
                "Authorization": f"Bearer {bearer_token}",
                "User-Agent": "mail2mail/2.3.0 (Python RFC8620/8621 JMAP Client)",
                "Accept": "application/json",
            }
            body_bytes = None
            if json_data is not None:
                headers["Content-Type"] = "application/json"
                body_bytes = json.dumps(json_data).encode("utf-8")
                req_bytes = len(body_bytes)

            req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)
            ctx = self._create_ssl_context(parsed.hostname)
            opener = urllib.request.build_opener(
                _NoRedirectHandler(),
                urllib.request.HTTPSHandler(context=ctx),
            )

            with opener.open(req, timeout=30) as resp:
                status = resp.status
                raw_bytes = resp.read(MAX_JMAP_RESPONSE_BYTES + 1)
                if len(raw_bytes) > MAX_JMAP_RESPONSE_BYTES:
                    raise JmapError(
                        f"JMAP HTTP response exceeded maximum allowed size ({MAX_JMAP_RESPONSE_BYTES} bytes)."
                    )
                raw = raw_bytes.decode("utf-8")
                parsed_json = json.loads(raw) if raw.strip() else {}
                if self.logger:
                    self.logger.log_api_call(
                        http_method=method,
                        url=url,
                        duration_ms=(time.perf_counter() - t0) * 1000.0,
                        ok=(200 <= status < 300),
                        http_status=status,
                        jmap_methods=jmap_methods,
                        request_bytes=req_bytes,
                        response_bytes=len(raw_bytes),
                    )
                return status, parsed_json
        except JmapError as e:
            if self.logger:
                self.logger.log_api_call(
                    http_method=method,
                    url=url,
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=False,
                    jmap_methods=jmap_methods,
                    request_bytes=req_bytes,
                    error=str(e),
                )
            raise
        except urllib.error.HTTPError as e:
            raw_err = e.read(65536).decode("utf-8", errors="replace")
            safe_err = raw_err.replace(self.token, "<REDACTED>") if self.token else raw_err
            if e.code in (401, 403):
                err_msg = (
                    f"JMAP Bearer token authentication failed (HTTP {e.code} {e.reason}): "
                    f"verify your token is valid and authorized. {safe_err}".strip()
                )
            else:
                err_msg = f"HTTP {e.code} ({e.reason}): {safe_err}"
            if self.logger:
                self.logger.log_api_call(
                    http_method=method,
                    url=url,
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=False,
                    http_status=e.code,
                    jmap_methods=jmap_methods,
                    request_bytes=req_bytes,
                    response_bytes=len(raw_err.encode("utf-8", errors="replace")),
                    error=err_msg,
                )
            raise JmapError(err_msg) from e
        except Exception as e:
            if self.logger:
                self.logger.log_api_call(
                    http_method=method,
                    url=url,
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=False,
                    jmap_methods=jmap_methods,
                    request_bytes=req_bytes,
                    error=f"Network error communicating with JMAP server: {e}",
                )
            raise JmapError(f"Network error communicating with JMAP server: {e}") from e

    def connect(self) -> None:
        """Fetch and parse the RFC 8620 Session object."""
        t0 = time.perf_counter()
        try:
            status, data = self.request("GET", self.session_url, jmap_methods=["session_discovery"])
            if status != 200:
                raise JmapError(f"Session discovery failed with HTTP {status}: {data}")

            discovered_api_url = data.get("apiUrl", "")
            _validate_session_api_url(self.session_url, discovered_api_url)
            discovered_download_url = data.get("downloadUrl", "")
            if discovered_download_url:
                probe_download_url = (
                    discovered_download_url.replace("{accountId}", "a")
                    .replace("{blobId}", "b")
                    .replace("{name}", "c")
                    .replace("{type}", "application%2Foctet-stream")
                )
                _validate_session_api_url(self.session_url, probe_download_url)

            self.raw_session = data
            self.api_url = discovered_api_url
            self.download_url = discovered_download_url
            self.upload_url = data.get("uploadUrl", "")
            self.capabilities = data.get("capabilities", {})
            self.accounts = data.get("accounts", {})

            primary_accounts = data.get("primaryAccounts", {})
            self.primary_account_id = primary_accounts.get("urn:ietf:params:jmap:mail") or ""
            if not self.primary_account_id and self.accounts:
                self.primary_account_id = next(iter(self.accounts.keys()))

            if not self.primary_account_id:
                raise JmapError("No mail-capable JMAP account found in session response.")

            if self.logger:
                self.logger.log_session_discovery(
                    session_url=self.session_url,
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=True,
                    http_status=status,
                    account_id=self.primary_account_id,
                    capabilities_count=len(self.capabilities),
                )
        except Exception as exc:
            if self.logger:
                self.logger.log_session_discovery(
                    session_url=self.session_url,
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=False,
                    error=str(exc),
                )
            raise


class JmapClient:
    """Client for RFC 8620 and RFC 8621 operations."""

    def __init__(
        self,
        session_url: str = FASTMAIL_SESSION_URL,
        token: str = "",
        insecure: bool = False,
        logger: Optional[JmapOperationLogger] = None,
    ) -> None:
        self.logger: Optional[JmapOperationLogger] = logger
        self.session = JmapSession(session_url, token, insecure=insecure, logger=logger)

    @classmethod
    def fastmail(cls, token: str, logger: Optional[JmapOperationLogger] = None) -> JmapClient:
        return cls(FASTMAIL_SESSION_URL, token, logger=logger)

    def connect(self) -> None:
        self.session.connect()

    @property
    def account_id(self) -> str:
        return self.session.primary_account_id

    def call(self, method_calls: List[List[Any]]) -> List[List[Any]]:
        """Invoke RFC 8620 batch method calls against apiUrl."""
        payload = {
            "using": [
                "urn:ietf:params:jmap:core",
                "urn:ietf:params:jmap:mail",
            ],
            "methodCalls": method_calls,
        }
        method_names = [
            str(mc[0]) for mc in method_calls if isinstance(mc, (list, tuple)) and len(mc) >= 1
        ]
        _, resp = self.session.request(
            "POST",
            self.session.api_url,
            json_data=payload,
            jmap_methods=method_names,
        )
        responses = resp.get("methodResponses", [])
        if self.logger:
            for entry in responses:
                if isinstance(entry, list) and len(entry) >= 2 and entry[0] == "error":
                    err_args = entry[1] if isinstance(entry[1], dict) else {"raw": entry[1]}
                    call_tag = entry[2] if len(entry) >= 3 else None
                    self.logger.log_reconciliation_error(
                        code="METHOD_ERROR_RESPONSE",
                        message=(
                            f"JMAP server returned method error ({err_args.get('type', 'unknown')}): "
                            f"{err_args.get('description', '')}"
                        ).strip(),
                        details={"methods": method_names, "call_id": call_tag, "error": err_args},
                    )
        return responses

    def list_mailboxes(self, account_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Retrieve all mailboxes via Mailbox/get."""
        acc_id = account_id or self.account_id
        responses = self.call([
            ["Mailbox/get", {"accountId": acc_id, "ids": None}, "m0"]
        ])
        for name, args, _ in responses:
            if name == "Mailbox/get":
                return args.get("list", [])
        return []

    def query_emails(
        self,
        mailbox_id: str,
        limit: int = 200,
        position: int = 0,
        account_id: Optional[str] = None,
    ) -> List[str]:
        """Query email IDs within a mailbox via Email/query."""
        acc_id = account_id or self.account_id
        responses = self.call([
            [
                "Email/query",
                {
                    "accountId": acc_id,
                    "filter": {"inMailbox": mailbox_id},
                    "sort": [{"property": "receivedAt", "isAscending": True}],
                    "limit": limit,
                    "position": position,
                },
                "q0",
            ]
        ])
        for name, args, _ in responses:
            if name == "Email/query":
                return args.get("ids", [])
        return []

    def get_emails(
        self,
        email_ids: List[str],
        account_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch email entities via Email/get."""
        if not email_ids:
            return []
        acc_id = account_id or self.account_id
        responses = self.call([
            [
                "Email/get",
                {
                    "accountId": acc_id,
                    "ids": email_ids,
                    "properties": [
                        "id", "blobId", "threadId", "mailboxIds", "keywords", "size",
                        "receivedAt", "sentAt", "messageId", "inReplyTo", "references",
                        "subject", "from", "to", "cc", "bcc", "replyTo",
                        "textBody", "htmlBody", "bodyValues", "attachments",
                    ],
                    "bodyProperties": ["partId", "blobId", "size", "name", "type", "cid", "disposition"],
                    "fetchTextBodyValues": True,
                    "fetchHTMLBodyValues": True,
                },
                "e0",
            ]
        ])
        for name, args, _ in responses:
            if name == "Email/get":
                items = args.get("list", [])
                not_found = args.get("notFound") or []
                if self.logger:
                    returned_ids = {str(it.get("id", "")) for it in items if isinstance(it, dict)}
                    missing_ids = [eid for eid in email_ids if str(eid) not in returned_ids]
                    all_missing = sorted(set(str(x) for x in not_found) | set(str(x) for x in missing_ids))
                    if all_missing:
                        self.logger.log_reconciliation_error(
                            code="EMAIL_QUERY_GET_MISMATCH",
                            message=(
                                f"Email/get returned {len(items)} of {len(email_ids)} requested IDs; "
                                f"{len(all_missing)} ID(s) missing or notFound."
                            ),
                            expected=len(email_ids),
                            actual=len(items),
                            details={"missing_ids": all_missing[:50], "not_found": list(not_found)[:50]},
                        )
                return items
        if self.logger and email_ids:
            self.logger.log_reconciliation_error(
                code="EMAIL_QUERY_GET_MISMATCH",
                message=f"Email/get response absent for {len(email_ids)} requested email ID(s).",
                expected=len(email_ids),
                actual=0,
                details={"missing_ids": list(email_ids[:50])},
            )
        return []

    def download_blob(
        self,
        blob_id: str,
        name: str = "attachment.bin",
        content_type: str = "application/octet-stream",
        account_id: Optional[str] = None,
        email_id: Optional[str] = None,
    ) -> Optional[bytes]:
        """Download a binary attachment blob via RFC 8620 downloadUrl with size and origin safety checks."""
        template = self.session.download_url
        if not template or not blob_id:
            return None
        acc_id = account_id or self.account_id
        url = (
            template.replace("{accountId}", urllib.parse.quote(str(acc_id), safe=""))
            .replace("{blobId}", urllib.parse.quote(str(blob_id), safe=""))
            .replace("{name}", urllib.parse.quote(str(name or "attachment.bin"), safe=""))
            .replace("{type}", urllib.parse.quote(str(content_type or "application/octet-stream"), safe=""))
        )
        _validate_session_api_url(self.session.session_url, url)
        bearer_token = self.session._validated_bearer_token()
        parsed = urllib.parse.urlparse(url)
        if not (parsed.scheme.lower() == "http" and _is_loopback_host(parsed.hostname)):
            _validate_public_jmap_host(parsed.hostname)
        headers = {
            "Authorization": f"Bearer {bearer_token}",
            "User-Agent": "mail2mail/2.3.0 (RFC8620-JMAP-Client)",
        }
        req = urllib.request.Request(url, headers=headers, method="GET")
        ctx = self.session._create_ssl_context(parsed.hostname)
        opener = urllib.request.build_opener(
            _NoRedirectHandler(),
            urllib.request.HTTPSHandler(context=ctx),
        )
        t0 = time.perf_counter()
        try:
            with opener.open(req, timeout=30) as resp:
                if resp.status != 200:
                    dur_ms = (time.perf_counter() - t0) * 1000.0
                    if self.logger:
                        self.logger.log_blob_download(
                            blob_id=blob_id,
                            duration_ms=dur_ms,
                            ok=False,
                            filename=name,
                            email_id=email_id,
                            http_status=resp.status,
                            error=f"HTTP {resp.status}",
                        )
                        self.logger.log_reconciliation_error(
                            code="ATTACHMENT_BLOB_MISSING",
                            message=f"Attachment blob '{blob_id}' ({name}) returned HTTP {resp.status}.",
                            email_id=email_id,
                            details={"blob_id": blob_id, "filename": name, "http_status": resp.status},
                        )
                    return None
                raw = resp.read(MAX_JMAP_RESPONSE_BYTES + 1)
                if len(raw) > MAX_JMAP_RESPONSE_BYTES:
                    raise JmapError(
                        f"JMAP attachment blob '{blob_id}' exceeded maximum allowed size ({MAX_JMAP_RESPONSE_BYTES} bytes)."
                    )
                if self.logger:
                    self.logger.log_blob_download(
                        blob_id=blob_id,
                        duration_ms=(time.perf_counter() - t0) * 1000.0,
                        ok=True,
                        filename=name,
                        email_id=email_id,
                        size_bytes=len(raw),
                        http_status=resp.status,
                    )
                return raw
        except urllib.error.HTTPError as exc:
            dur_ms = (time.perf_counter() - t0) * 1000.0
            if exc.code in (401, 403):
                auth_msg = (
                    f"JMAP Bearer token authentication failed while downloading blob '{blob_id}' "
                    f"(HTTP {exc.code} {exc.reason})."
                )
                if self.logger:
                    self.logger.log_blob_download(
                        blob_id=blob_id,
                        duration_ms=dur_ms,
                        ok=False,
                        filename=name,
                        email_id=email_id,
                        http_status=exc.code,
                        error=auth_msg,
                    )
                raise JmapError(auth_msg) from exc
            if self.logger:
                self.logger.log_blob_download(
                    blob_id=blob_id,
                    duration_ms=dur_ms,
                    ok=False,
                    filename=name,
                    email_id=email_id,
                    http_status=exc.code,
                    error=f"HTTP {exc.code} ({exc.reason})",
                )
                self.logger.log_reconciliation_error(
                    code="ATTACHMENT_BLOB_MISSING",
                    message=f"Attachment blob '{blob_id}' ({name}) returned HTTP {exc.code}.",
                    email_id=email_id,
                    details={"blob_id": blob_id, "filename": name, "http_status": exc.code},
                )
            return None
        except JmapError as exc:
            if self.logger:
                self.logger.log_blob_download(
                    blob_id=blob_id,
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=False,
                    filename=name,
                    email_id=email_id,
                    error=str(exc),
                )
            raise
        except Exception as exc:
            if self.logger:
                self.logger.log_blob_download(
                    blob_id=blob_id,
                    duration_ms=(time.perf_counter() - t0) * 1000.0,
                    ok=False,
                    filename=name,
                    email_id=email_id,
                    error=str(exc),
                )
                self.logger.log_reconciliation_error(
                    code="ATTACHMENT_BLOB_MISSING",
                    message=f"Failed to download attachment blob '{blob_id}' ({name}): {exc}",
                    email_id=email_id,
                    details={"blob_id": blob_id, "filename": name, "error": str(exc)},
                )
            return None

    def iter_all_items(
        self,
        folder_filter: Optional[List[str]] = None,
        checkpoint: Optional[Dict[str, Any]] = None,
        max_per_folder: Optional[int] = None,
        show_progress: bool = True,
        eta_history_path: Optional[str] = None,
        use_eta_history: bool = True,
    ) -> Iterator[Tuple[Dict[str, Any], Dict[str, str]]]:
        """Stream raw JMAP email dictionaries along with mailbox mapping."""
        mailboxes = self.list_mailboxes()
        mailbox_map: Dict[str, str] = {}
        for mb in mailboxes:
            mailbox_map[mb.get("id", "")] = mb.get("name", "Inbox")

        migrated_ids: Set[str] = set()
        if checkpoint and "migrated_message_ids" in checkpoint:
            migrated_ids = set(checkpoint["migrated_message_ids"])

        selected_mailboxes: List[Dict[str, Any]] = []
        for mb in mailboxes:
            mb_name = mb.get("name", "Inbox")
            if folder_filter and not any(f.lower() == mb_name.lower() for f in folder_filter):
                continue
            selected_mailboxes.append(mb)

        expected_total = 0
        has_expected_total = False
        for mb in selected_mailboxes:
            raw_t = mb.get("totalEmails")
            if isinstance(raw_t, int) and not isinstance(raw_t, bool) and raw_t >= 0:
                capped = min(raw_t, max_per_folder) if max_per_folder else raw_t
                expected_total += capped
                has_expected_total = True
        if self.logger and has_expected_total:
            self.logger.set_total_expected_messages(expected_total)

        history_store = ThroughputHistoryStore.default(
            override_path=eta_history_path,
            enabled=use_eta_history,
        )
        progress = CliProgressTracker(
            label="mail2jmap",
            unit="msg",
            total=(expected_total if has_expected_total else None),
            enabled=show_progress,
            update_every=1,
            operation_key="jmap",
            history_store=history_store,
        )
        if show_progress:
            progress.render_initial_estimate(detail="syncing mailboxes...")
        total_fetched = 0
        folders_done = 0

        try:
            for mb in selected_mailboxes:
                mb_name = mb.get("name", "Inbox")
                mb_id = mb.get("id", "")
                raw_total = mb.get("totalEmails")
                server_total: Optional[int] = raw_total if isinstance(raw_total, int) and not isinstance(raw_total, bool) else None

                t_folder = time.perf_counter()
                if self.logger:
                    self.logger.log_folder_start(
                        mailbox_id=mb_id,
                        mailbox_name=mb_name,
                        server_total_emails=server_total,
                    )

                position = 0
                page_size = 200
                folder_count = 0
                folder_queried = 0
                folder_skipped_ckpt = 0

                while True:
                    remaining = (max_per_folder - folder_count) if max_per_folder else page_size
                    if remaining <= 0:
                        break
                    curr_limit = min(page_size, remaining)

                    t_page = time.perf_counter()
                    ids = self.query_emails(mb_id, limit=curr_limit, position=position)
                    if not ids:
                        break

                    folder_queried += len(ids)
                    fetch_ids = [i for i in ids if i not in migrated_ids]
                    page_skipped = len(ids) - len(fetch_ids)
                    folder_skipped_ckpt += page_skipped

                    items: List[Dict[str, Any]] = []
                    if fetch_ids:
                        items = self.get_emails(fetch_ids)

                    page_dur_ms = (time.perf_counter() - t_page) * 1000.0
                    total_fetched += len(items)
                    if self.logger:
                        self.logger.log_sync_progress(
                            mailbox_id=mb_id,
                            mailbox_name=mb_name,
                            position=position + len(ids),
                            page_queried=len(ids),
                            page_fetched=len(items),
                            page_skipped_checkpoint=page_skipped,
                            folder_fetched_total=folder_count + len(items),
                            server_total_emails=server_total,
                            duration_ms=page_dur_ms,
                        )
                    folder_total_disp = f"/{server_total}" if server_total is not None else ""
                    progress.update(
                        delta=len(ids),
                        detail=f"[{mb_name}] {position + len(ids)}{folder_total_disp} | fetched: {total_fetched:,}",
                    )

                    for item in items:
                        migrated_ids.add(item.get("id", ""))
                        if checkpoint is not None:
                            checkpoint.setdefault("migrated_message_ids", []).append(item.get("id", ""))
                            checkpoint["total_messages_migrated"] = checkpoint.get("total_messages_migrated", 0) + 1
                        folder_count += 1
                        yield item, mailbox_map

                    position += len(ids)
                    if len(ids) < curr_limit:
                        break

                folders_done += 1
                if self.logger:
                    folder_dur_ms = (time.perf_counter() - t_folder) * 1000.0
                    self.logger.log_folder_complete(
                        mailbox_id=mb_id,
                        mailbox_name=mb_name,
                        queried_total=folder_queried,
                        fetched_total=folder_count,
                        skipped_checkpoint_total=folder_skipped_ckpt,
                        server_total_emails=server_total,
                        duration_ms=folder_dur_ms,
                    )
                    if max_per_folder is None and server_total is not None and folder_queried != server_total:
                        self.logger.log_reconciliation_error(
                            code="FOLDER_COUNT_MISMATCH",
                            message=(
                                f"Mailbox '{mb_name}' reported totalEmails={server_total}, "
                                f"but Email/query yielded {folder_queried} message ID(s)."
                            ),
                            mailbox_id=mb_id,
                            mailbox_name=mb_name,
                            expected=server_total,
                            actual=folder_queried,
                        )
        finally:
            progress.finish(
                status="Done",
                detail=f"fetched: {total_fetched:,} folders: {folders_done}/{len(selected_mailboxes)}",
            )

    def iter_all_records(
        self,
        folder_filter: Optional[List[str]] = None,
        checkpoint: Optional[Dict[str, Any]] = None,
        max_per_folder: Optional[int] = None,
        show_progress: bool = True,
        eta_history_path: Optional[str] = None,
        use_eta_history: bool = True,
    ) -> Iterator[MailRecord]:
        """Stream MailRecord instances across all mailboxes."""
        for item, mb_map in self.iter_all_items(
            folder_filter,
            checkpoint,
            max_per_folder,
            show_progress=show_progress,
            eta_history_path=eta_history_path,
            use_eta_history=use_eta_history,
        ):
            yield jmap_item_to_mail_record(item, mb_map)


def jmap_item_to_email_message(
    item: Dict[str, Any],
    mailbox_map: Optional[Dict[str, str]] = None,
    blob_fetcher: Optional[Callable[[str, str, str], Optional[bytes]]] = None,
) -> email.message.EmailMessage:
    """Convert an RFC 8621 JMAP Email dictionary into a Python EmailMessage."""
    msg = email.message.EmailMessage()

    # Subject
    msg["Subject"] = _sanitize_header_value(item.get("subject")) or "(No Subject)"

    # Addresses
    if item.get("from"):
        from_val = _format_safe_address(item["from"][0])
        if from_val:
            msg["From"] = from_val

    if item.get("to"):
        to_val = ", ".join(filter(None, (_format_safe_address(r) for r in item["to"])))
        if to_val:
            msg["To"] = to_val
    if item.get("cc"):
        cc_val = ", ".join(filter(None, (_format_safe_address(r) for r in item["cc"])))
        if cc_val:
            msg["Cc"] = cc_val
    if item.get("bcc"):
        bcc_val = ", ".join(filter(None, (_format_safe_address(r) for r in item["bcc"])))
        if bcc_val:
            msg["Bcc"] = bcc_val
    if item.get("replyTo"):
        reply_val = ", ".join(filter(None, (_format_safe_address(r) for r in item["replyTo"])))
        if reply_val:
            msg["Reply-To"] = reply_val

    # Identifiers
    msg_ids = item.get("messageId") or []
    safe_msg_id = _sanitize_header_value(msg_ids[0]) if msg_ids else ""
    if safe_msg_id:
        msg["Message-ID"] = safe_msg_id
    else:
        safe_id = _sanitize_header_value(item.get("id", "unknown")) or "unknown"
        msg["Message-ID"] = f"<{safe_id}@jmap.local>"

    in_reply = item.get("inReplyTo") or []
    if in_reply:
        safe_in_reply = _sanitize_header_value(in_reply[0])
        if safe_in_reply:
            msg["In-Reply-To"] = safe_in_reply

    refs = item.get("references") or []
    if refs:
        safe_refs = " ".join(filter(None, (_sanitize_header_value(r) for r in refs)))
        if safe_refs:
            msg["References"] = safe_refs

    # Dates
    date_str = item.get("sentAt") or item.get("receivedAt")
    if date_str:
        try:
            dt = datetime.fromisoformat(_sanitize_header_value(date_str).replace("Z", "+00:00"))
            msg["Date"] = _sanitize_header_value(email.utils.format_datetime(dt))
        except Exception:
            msg["Date"] = email.utils.formatdate(timeval=None, localtime=False, usegmt=True)
    else:
        msg["Date"] = email.utils.formatdate(timeval=None, localtime=False, usegmt=True)

    # Body values
    body_values = item.get("bodyValues") or {}
    text_parts = item.get("textBody") or []
    html_parts = item.get("htmlBody") or []

    text_content = ""
    for part in text_parts:
        pid = part.get("partId")
        if pid and pid in body_values:
            text_content += body_values[pid].get("value", "")

    html_content = ""
    for part in html_parts:
        pid = part.get("partId")
        if pid and pid in body_values:
            html_content += body_values[pid].get("value", "")

    if html_content and text_content:
        msg.set_content(text_content)
        msg.add_alternative(html_content, subtype="html")
    elif html_content:
        msg.set_content(html_content, subtype="html")
    else:
        msg.set_content(text_content or "")

    # Attachments (from inline base64 'content' or live blob_fetcher)
    for idx_att, att in enumerate(item.get("attachments") or [], 1):
        if not isinstance(att, dict):
            continue
        att_name = _sanitize_header_value(att.get("name") or f"attachment_{idx_att}.bin") or f"attachment_{idx_att}.bin"
        att_type = _sanitize_header_value(att.get("type") or "")
        if "/" not in att_type:
            guessed, _ = mimetypes.guess_type(att_name)
            att_type = guessed or "application/octet-stream"
        maintype, subtype = (_sanitize_header_value(p) for p in att_type.split("/", 1))
        if not maintype or not subtype:
            maintype, subtype = "application", "octet-stream"

        att_bytes: Optional[bytes] = None
        if isinstance(att.get("content"), str) and att["content"]:
            try:
                att_bytes = base64.b64decode(att["content"])
            except Exception:
                att_bytes = None
        elif blob_fetcher and att.get("blobId"):
            try:
                att_bytes = blob_fetcher(str(att["blobId"]), att_name, f"{maintype}/{subtype}")
            except Exception:
                att_bytes = None

        if att_bytes is None:
            continue

        att_cid = _sanitize_header_value(att.get("cid") or "").strip("<>")
        att_disp = _sanitize_header_value(att.get("disposition") or "").lower()
        if att_cid and att_disp == "inline":
            msg.add_attachment(
                att_bytes,
                maintype=maintype,
                subtype=subtype,
                filename=att_name,
                cid=f"<{att_cid}>",
                disposition="inline",
            )
        else:
            msg.add_attachment(
                att_bytes,
                maintype=maintype,
                subtype=subtype,
                filename=att_name,
            )

    return msg


def jmap_item_to_mail_record(
    item: Dict[str, Any],
    mailbox_map: Optional[Dict[str, str]] = None,
    blob_fetcher: Optional[Callable[[str, str, str], Optional[bytes]]] = None,
) -> MailRecord:
    """Transform an RFC 8621 JMAP Email dictionary into a unified MailRecord."""
    mb_map = mailbox_map or {}
    folder_parts: List[str] = []

    mailbox_ids = item.get("mailboxIds") or {}
    for mid in mailbox_ids:
        if mid in mb_map:
            folder_parts = [mb_map[mid]]
            break
        mid_low = mid.lower()
        if "inbox" in mid_low:
            folder_parts = ["Inbox"]
            break
        elif "sent" in mid_low:
            folder_parts = ["Sent"]
            break
        elif "archive" in mid_low:
            folder_parts = ["Archive"]
            break
        elif "trash" in mid_low:
            folder_parts = ["Trash"]
            break

    if not folder_parts:
        folder_parts = ["Inbox"]

    msg = jmap_item_to_email_message(item, mb_map, blob_fetcher=blob_fetcher)
    raw_bytes = msg.as_bytes()

    keywords = item.get("keywords") or {}
    is_read = "$seen" in keywords
    is_flagged = "$flagged" in keywords
    is_replied = "$answered" in keywords
    is_draft = "$draft" in keywords
    is_deleted = "$deleted" in keywords

    # Timestamp
    mtime = None
    rec_at = item.get("receivedAt") or item.get("sentAt")
    if rec_at:
        try:
            mtime = datetime.fromisoformat(rec_at.replace("Z", "+00:00")).timestamp()
        except Exception:
            pass

    return MailRecord(
        raw_bytes=raw_bytes,
        folder_parts=folder_parts,
        source_name=f"{item.get('id', 'msg')}.eml",
        is_deleted=is_deleted,
        flags={
            "is_read": is_read,
            "is_replied": is_replied,
            "is_flagged": is_flagged,
            "is_forwarded": False,
            "is_deleted": is_deleted,
            "is_draft": is_draft,
        },
        file_mtime=mtime,
    )


def iter_jmap_records(
    file_or_data: Any,
    folder_parts: Optional[List[str]] = None,
    include_deleted: bool = False,
) -> Iterator[MailRecord]:
    """
    Parse a JMAP JSON file, stream, or raw text and yield MailRecords.
    Supports single JMAP Email entities, lists of Email entities,
    or RFC 8620 batch method responses (Email/get).
    """
    if isinstance(file_or_data, (str, bytes)):
        if isinstance(file_or_data, str) and os.path.exists(file_or_data):
            with open(file_or_data, "r", encoding="utf-8", errors="replace") as fp:
                data = json.load(fp)
        elif isinstance(file_or_data, bytes):
            data = json.loads(file_or_data.decode("utf-8", errors="replace"))
        else:
            data = json.loads(file_or_data)
    elif hasattr(file_or_data, "read"):
        content = file_or_data.read()
        if isinstance(content, bytes):
            content = content.decode("utf-8", errors="replace")
        data = json.loads(content)
    else:
        data = file_or_data

    # Extract email dictionaries and optional mailbox ID -> name mapping
    email_items: List[Dict[str, Any]] = []
    mailbox_map: Dict[str, str] = {}

    if isinstance(data, dict):
        if isinstance(data.get("mailboxes"), dict):
            for k, v in data["mailboxes"].items():
                if isinstance(v, str) and v.strip():
                    mailbox_map[str(k)] = v.strip()
        elif isinstance(data.get("mailboxes"), list):
            for mb in data["mailboxes"]:
                if isinstance(mb, dict) and mb.get("id") and mb.get("name"):
                    mailbox_map[str(mb["id"])] = str(mb["name"])

        if "methodResponses" in data:
            for resp in data["methodResponses"]:
                if not (isinstance(resp, list) and len(resp) >= 2 and isinstance(resp[1], dict)):
                    continue
                if resp[0] == "Mailbox/get":
                    for mb in resp[1].get("list", []):
                        if isinstance(mb, dict) and mb.get("id") and mb.get("name"):
                            mailbox_map[str(mb["id"])] = str(mb["name"])
                elif resp[0] == "Email/get":
                    email_items.extend(resp[1].get("list", []))
        elif "list" in data and isinstance(data["list"], list):
            email_items.extend(data["list"])
        elif "id" in data and ("mailboxIds" in data or "subject" in data or "bodyValues" in data):
            email_items.append(data)
    elif isinstance(data, list):
        for entry in data:
            if isinstance(entry, dict) and "id" in entry:
                email_items.append(entry)

    for item in email_items:
        rec = jmap_item_to_mail_record(item, mailbox_map=mailbox_map or None)
        if folder_parts:
            rec.folder_parts = list(folder_parts)
        if rec.is_deleted and not include_deleted:
            continue
        yield rec


def export_jmap(
    session_url: str,
    token: str,
    output: str,
    target_format: Optional[str] = None,
    folders: Optional[List[str]] = None,
    checkpoint_file: Optional[str] = None,
    max_per_folder: Optional[int] = None,
    insecure: bool = False,
    log_file: Optional[str] = None,
    log_summary_file: Optional[str] = None,
    log_level: str = "INFO",
    logger: Optional[JmapOperationLogger] = None,
    show_progress: bool = True,
    quiet: bool = False,
    eta_history_path: Optional[str] = None,
    use_eta_history: bool = True,
) -> int:
    """Connect to a JMAP server, stream all emails, and export to PST, MBOX, or EML."""
    safe_output = _safe_output_path(output)
    eff_progress = bool(show_progress and not quiet)
    owns_logger = False
    jlog: Optional[JmapOperationLogger] = logger
    if jlog is None and (log_file or log_summary_file):
        jlog = JmapOperationLogger(
            log_file=log_file,
            summary_file=log_summary_file,
            min_level=log_level,
            secrets=[token] if token else None,
        )
        owns_logger = True
    elif jlog is not None and token:
        jlog.register_secret(token)

    try:
        client = JmapClient(session_url=session_url, token=token, insecure=insecure, logger=jlog)
        if not quiet:
            print(f"[*] Connecting to JMAP session: {session_url}...")
        client.connect()
        if not quiet:
            print(f"[*] Authenticated as primary mail account: {client.account_id}")

        chk: Dict[str, Any] = {}
        if checkpoint_file and os.path.isfile(checkpoint_file):
            try:
                with open(checkpoint_file, "r", encoding="utf-8") as fp:
                    chk = json.load(fp)
                if not quiet:
                    print(
                        f"[*] Resuming from checkpoint: {checkpoint_file} "
                        f"({chk.get('total_messages_migrated', 0)} previously migrated)"
                    )
            except Exception as e:
                print(f"[!] Warning: could not load checkpoint file ({e}), starting fresh.")
                if jlog:
                    jlog.log_reconciliation_error(
                        code="CHECKPOINT_LOAD_ERROR",
                        message=f"Could not load checkpoint file '{checkpoint_file}': {e}",
                        severity="WARN",
                    )
                chk = {}

        out_low = safe_output.lower()
        mbox_exts = (".mbox", ".mbx", ".mbox.gz", ".mbox.bz2", ".mbox.xz")
        inferred_fmt = target_format or ("pst" if out_low.endswith(".pst") else ("mbox" if out_low.endswith(mbox_exts) else "eml"))

        if jlog:
            jlog.log_sync_start(
                session_url=session_url,
                account_id=client.account_id,
                output=safe_output,
                target_format=inferred_fmt,
                folders_filter=folders,
                checkpoint_file=checkpoint_file,
                previously_migrated=int(chk.get("total_messages_migrated", 0) or 0),
                max_per_folder=max_per_folder,
            )

        raw_items: List[Dict[str, Any]] = []
        combined_mb_map: Dict[str, str] = {}
        for item, mb_map in client.iter_all_items(
            folder_filter=folders,
            checkpoint=chk,
            max_per_folder=max_per_folder,
            show_progress=eff_progress,
            eta_history_path=eta_history_path,
            use_eta_history=use_eta_history,
        ):
            if mb_map:
                combined_mb_map.update(mb_map)
            if client.session.download_url and item.get("attachments"):
                enriched_atts = []
                for att in item["attachments"]:
                    if isinstance(att, dict) and att.get("blobId") and not att.get("content"):
                        blob = client.download_blob(
                            str(att["blobId"]),
                            name=str(att.get("name") or "attachment.bin"),
                            content_type=str(att.get("type") or "application/octet-stream"),
                            email_id=str(item.get("id") or ""),
                        )
                        if blob is not None:
                            att_copy = dict(att)
                            att_copy["content"] = base64.b64encode(blob).decode("ascii")
                            enriched_atts.append(att_copy)
                            continue
                    enriched_atts.append(att)
                item = dict(item)
                item["attachments"] = enriched_atts
            raw_items.append(item)

        total_count = len(raw_items)
        if not quiet:
            print(f"[*] Retrieved {total_count} emails via JMAP.")

        if total_count == 0:
            if checkpoint_file:
                chk["timestamp"] = datetime.now(timezone.utc).isoformat()
                try:
                    with open(checkpoint_file, "w", encoding="utf-8") as fp:
                        json.dump(chk, fp, indent=2)
                except Exception as e:
                    if jlog:
                        jlog.log_reconciliation_error(
                            code="CHECKPOINT_SAVE_ERROR",
                            message=f"Failed to save checkpoint file '{checkpoint_file}': {e}",
                            severity="WARN",
                        )
            if jlog:
                jlog.set_exported_count(0)
                jlog.log_sync_complete()
            return 0

        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".jmap", encoding="utf-8", delete=False) as tf:
            temp_path = tf.name
            method_responses: List[List[Any]] = []
            if combined_mb_map:
                method_responses.append([
                    "Mailbox/get",
                    {
                        "accountId": client.account_id,
                        "list": [{"id": mb_id, "name": mb_name} for mb_id, mb_name in combined_mb_map.items()],
                    },
                    "m0",
                ])
            method_responses.append([
                "Email/get",
                {
                    "accountId": client.account_id,
                    "list": raw_items,
                },
                "e0",
            ])
            jmap_export = {
                "using": ["urn:ietf:params:jmap:core", "urn:ietf:params:jmap:mail"],
                "methodResponses": method_responses,
            }
            json.dump(jmap_export, tf, indent=2)

        sub_args = [temp_path, safe_output]
        if quiet:
            sub_args.append("--quiet")
        elif not eff_progress:
            sub_args.append("--no-progress")
        if not use_eta_history:
            sub_args.append("--no-eta-history")
        elif eta_history_path:
            sub_args.extend(["--eta-history", eta_history_path])

        try:
            if inferred_fmt == "pst":
                import mail2pst
                if not quiet:
                    print(f"[*] Exporting to Outlook PST: {safe_output}...")
                mail2pst.main(sub_args, prog="mail2jmap")
            elif inferred_fmt == "mbox":
                import mail2mbox
                if not quiet:
                    print(f"[*] Exporting to MBOX: {safe_output}...")
                mail2mbox.main(sub_args, prog="mail2jmap")
            else:
                import mail2eml
                if not quiet:
                    print(f"[*] Exporting to EML directory: {safe_output}...")
                mail2eml.main(sub_args, prog="mail2jmap")
        finally:
            try:
                os.remove(temp_path)
            except OSError:
                pass

        # Post-export reconciliation count check for EML / MBOX targets
        exported_count = total_count
        if jlog and inferred_fmt in ("eml", "mbox") and os.path.exists(safe_output):
            try:
                exported_count = sum(1 for _ in mail_formats.iter_mail_records(safe_output, include_deleted=True))
                non_deleted_expected = sum(
                    1 for it in raw_items if not ((it.get("keywords") or {}).get("$deleted"))
                )
                if exported_count != non_deleted_expected:
                    jlog.log_reconciliation_error(
                        code="EXPORT_COUNT_MISMATCH",
                        message=(
                            f"Exported {exported_count} message(s) to '{safe_output}', "
                            f"expected {non_deleted_expected} non-deleted JMAP message(s)."
                        ),
                        expected=non_deleted_expected,
                        actual=exported_count,
                    )
            except Exception as exc:
                jlog.log_reconciliation_error(
                    code="EXPORT_VERIFICATION_ERROR",
                    message=f"Could not verify exported output '{safe_output}': {exc}",
                    severity="WARN",
                )

        if checkpoint_file:
            chk["timestamp"] = datetime.now(timezone.utc).isoformat()
            chk["status"] = "completed"
            try:
                with open(checkpoint_file, "w", encoding="utf-8") as fp:
                    json.dump(chk, fp, indent=2)
                if not quiet:
                    print(f"[*] Saved final checkpoint state to: {checkpoint_file}")
            except Exception as e:
                print(f"[!] Warning: Failed to save checkpoint file: {e}")
                if jlog:
                    jlog.log_reconciliation_error(
                        code="CHECKPOINT_SAVE_ERROR",
                        message=f"Failed to save final checkpoint file '{checkpoint_file}': {e}",
                        severity="WARN",
                    )

        if jlog:
            jlog.set_exported_count(exported_count)
            jlog.log_sync_complete()

        return total_count
    except Exception as exc:
        if jlog:
            jlog.log_sync_complete(status="failed", error=str(exc))
        raise
    finally:
        if owns_logger and jlog is not None:
            jlog.close()


def build_export_arg_parser(prog: Optional[str] = None) -> argparse.ArgumentParser:
    base_prog = prog or "mail2jmap"
    ap = argparse.ArgumentParser(
        prog=f"{base_prog} export",
        description="Dump a structured JMAP telemetry log (.jsonl) directly to a formatted CSV file.",
    )
    ap.add_argument(
        "input",
        help="Path to structured JMAP telemetry log file (.jsonl)",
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
        "--level",
        choices=list(VALID_LOG_LEVELS),
        default=None,
        help="Filter exported events to a specific severity level (DEBUG, INFO, WARN, ERROR)",
    )
    ap.add_argument(
        "--event",
        dest="event_type",
        default=None,
        help="Filter by event type or comma-separated event types (e.g. api_call,reconciliation_error)",
    )
    ap.add_argument(
        "--folder",
        default=None,
        help="Filter by mailbox folder name or mailbox ID (case-insensitive substring)",
    )
    ap.add_argument(
        "--method",
        default=None,
        help="Filter by JMAP method or HTTP method name (e.g. Email/get, POST)",
    )
    ap.add_argument(
        "--search",
        default=None,
        help="Case-insensitive substring filter across message, error, code, folder, method, and filename",
    )
    ap.add_argument(
        "--since",
        default=None,
        help="Include only events at or after this ISO-8601 UTC timestamp",
    )
    ap.add_argument(
        "--until",
        default=None,
        help="Include only events at or before this ISO-8601 UTC timestamp",
    )
    ap.add_argument(
        "--include-raw",
        action="store_true",
        help="Include a raw_json column containing each original JSONL record",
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
        summary = export_jmap_log_to_csv(
            args.input,
            output_path,
            level=args.level,
            event_type=args.event_type,
            folder=args.folder,
            method=args.method,
            search=args.search,
            since=args.since,
            until=args.until,
            include_raw_json=bool(args.include_raw),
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


def main(argv: Optional[List[str]] = None, prog: Optional[str] = None) -> None:
    argv_list = list(sys.argv[1:] if argv is None else argv)
    if argv_list and argv_list[0].lower() in ("export", "export-csv"):
        run_export_cli(argv_list[1:], prog=prog)
        return

    base_prog = prog or "mail2jmap"
    parser = argparse.ArgumentParser(
        prog=base_prog,
        description="Synchronize email directly from Fastmail or RFC 8620/8621 JMAP servers into PST, MBOX, or EML.",
        epilog=(
            "Subcommands:\n"
            f"  {base_prog} export <log.jsonl> [output.csv]  Dump a structured JMAP telemetry log to formatted CSV.\n"
            f"  Run `{base_prog} export --help` for filtering and output options."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--session-url",
        default=FASTMAIL_SESSION_URL,
        help=f"JMAP session resource URL (default: {FASTMAIL_SESSION_URL})",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="JMAP API Bearer token (e.g. Fastmail API token; falls back to MAIL2MAIL_JMAP_TOKEN env var)",
    )
    parser.add_argument(
        "--out", "-o",
        required=True,
        help="Output destination path (.pst, .mbox, or directory for .eml)",
    )
    parser.add_argument(
        "--folders",
        help="Comma-separated list of mailbox folder names to sync (e.g. 'Inbox,Sent,Archive')",
    )
    parser.add_argument(
        "--checkpoint",
        help="Path to JSON checkpoint file for resume and incremental delta synchronization",
    )
    parser.add_argument(
        "--max-per-folder",
        type=int,
        help="Maximum messages to retrieve per mailbox",
    )
    parser.add_argument(
        "--log-file", "--jmap-log",
        dest="log_file",
        help="Path to write structured JMAP operations log (.jsonl) capturing sync progress, API response times, and reconciliation errors",
    )
    parser.add_argument(
        "--export-log-csv",
        dest="export_log_csv",
        default=None,
        help="Optional path to automatically dump the structured --log-file telemetry log to formatted CSV after sync finishes",
    )
    parser.add_argument(
        "--log-summary",
        dest="log_summary",
        help="Optional path to write final structured JMAP JSON summary report",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARN", "ERROR"],
        help="Minimum severity level written to --log-file (default: INFO)",
    )
    parser.add_argument(
        "--no-progress",
        action="store_true",
        help="Disable live CLI progress bar and ETA output",
    )
    parser.add_argument(
        "--eta-history",
        dest="eta_history",
        default=None,
        help="Path to JSON file storing historical throughput for predictive ETA",
    )
    parser.add_argument(
        "--no-eta-history",
        action="store_true",
        help="Disable loading/saving historical transfer throughput for predictive ETA",
    )
    parser.add_argument(
        "-q", "--quiet",
        action="store_true",
        help="Suppress progress and informational output, showing only errors",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Deprecated (rejected): TLS certificate verification is strictly enforced (CERT_NONE is prohibited)",
    )

    args = parser.parse_args(argv_list)
    if args.export_log_csv and not args.log_file:
        parser.error("--export-log-csv requires --log-file (or --jmap-log) to capture telemetry records.")

    token = args.token if args.token is not None else os.environ.get("MAIL2MAIL_JMAP_TOKEN", "")
    if not token:
        parser.error("JMAP API token is required via --token or MAIL2MAIL_JMAP_TOKEN environment variable.")

    folder_list = [f.strip() for f in args.folders.split(",") if f.strip()] if args.folders else None

    started = time.monotonic()
    exit_code = 0
    try:
        count = export_jmap(
            session_url=args.session_url,
            token=token,
            output=args.out,
            folders=folder_list,
            checkpoint_file=args.checkpoint,
            max_per_folder=args.max_per_folder,
            insecure=args.insecure,
            log_file=args.log_file,
            log_summary_file=args.log_summary,
            log_level=args.log_level,
            show_progress=(not args.quiet and not args.no_progress),
            quiet=args.quiet,
            eta_history_path=args.eta_history,
            use_eta_history=(not args.no_eta_history),
        )
        elapsed = time.monotonic() - started
        if not args.quiet:
            print(f"[+] Successfully migrated {count} messages via JMAP to: {args.out} in {format_duration(elapsed)}")
    except KeyboardInterrupt:
        print("\n[!] Migration paused by user.")
        exit_code = 130
    except Exception as e:
        print(f"\n[ERROR] JMAP migration failed: {e}", file=sys.stderr)
        exit_code = 1
    finally:
        if args.export_log_csv and args.log_file and os.path.isfile(args.log_file):
            try:
                csv_summary = export_jmap_log_to_csv(args.log_file, args.export_log_csv)
                if not args.quiet and args.export_log_csv.strip() != "-":
                    print(format_csv_export_summary(csv_summary))
            except (CsvExportError, OSError) as exc:
                print(f"[ERROR] Failed to export JMAP telemetry CSV: {exc}", file=sys.stderr)
                if exit_code == 0:
                    exit_code = 2

    if exit_code != 0:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
