#!/usr/bin/env python3
"""
tests/test_msg_structure.py — Outlook .msg structural fidelity:
  - Recipient property streams use the 8-byte [MS-OXMSG] header, so PR_RECIPIENT_TYPE
    is read and Cc/Bcc recipients are not demoted to To.
  - Attached e-mails (embedded message objects) are kept as message/rfc822 parts,
    recursively, instead of being silently dropped.
  - Threading / reply headers (In-Reply-To, References, Reply-To) are carried over.
"""

from __future__ import annotations

import email
from email import policy
import unittest

import tests  # noqa: F401
from tests import msg_builder as mb
from mail_formats import _msg_props_header_size, parse_msg_bytes


def _parse(tree) -> email.message.EmailMessage:
    raw, _flags = parse_msg_bytes(mb.build_cfb(tree), strict=True)
    return email.message_from_bytes(raw, policy=policy.default)


def _addrs(msg, name):
    return [a.addr_spec for a in msg[name].addresses] if msg[name] else []


class TestMsgPropertyHeaders(unittest.TestCase):
    def test_header_sizes_follow_ms_oxmsg(self):
        self.assertEqual(_msg_props_header_size(""), 32)
        self.assertEqual(_msg_props_header_size("__recip_version1.0_#00000000"), 8)
        self.assertEqual(_msg_props_header_size("__attach_version1.0_#00000001"), 8)
        self.assertEqual(_msg_props_header_size("__attach_version1.0_#00000000/__substg1.0_3701000D"), 24)
        self.assertEqual(
            _msg_props_header_size(
                "__attach_version1.0_#00000000/__substg1.0_3701000D/__recip_version1.0_#00000002"
            ),
            8,
        )

    def test_recipient_types_are_preserved(self):
        msg = _parse(mb.message(
            "types", "body",
            recipients=[
                mb.recipient("To One", "to@example.com", 1),
                mb.recipient("Cc One", "cc@example.com", 2),
                mb.recipient("Bcc One", "bcc@example.com", 3),
                mb.recipient("Cc Two", "cc2@example.com", 2),
            ],
        ))
        self.assertEqual(_addrs(msg, "To"), ["to@example.com"])
        self.assertEqual(_addrs(msg, "Cc"), ["cc@example.com", "cc2@example.com"])
        self.assertEqual(_addrs(msg, "Bcc"), ["bcc@example.com"])


class TestMsgEmbeddedMessages(unittest.TestCase):
    def test_attached_email_is_kept_as_rfc822(self):
        inner = mb.message(
            "Original report", "Numbers attached.", sender="bob@example.com", embedded=True,
            recipients=[mb.recipient("Ann", "ann@example.com", 1), mb.recipient("Cid", "cid@example.com", 2)],
            attachments=[mb.file_attachment("q3.csv", b"a,b\n1,2\n", "text/csv")],
        )
        msg = _parse(mb.message(
            "Fwd: report", "See forwarded mail.",
            attachments=[
                mb.file_attachment("notes.txt", b"hello notes\n", "text/plain"),
                mb.embedded_message_attachment("Original report", inner),
            ],
        ))
        files = {p.get_filename(): p for p in msg.iter_attachments()}
        self.assertEqual(set(files), {"notes.txt", "Original report.eml"})
        self.assertEqual(files["notes.txt"].get_payload(decode=True), b"hello notes\n")

        part = files["Original report.eml"]
        self.assertEqual(part.get_content_type(), "message/rfc822")
        embedded = part.get_content()
        self.assertEqual(embedded["Subject"], "Original report")
        self.assertEqual(_addrs(embedded, "From"), ["bob@example.com"])
        self.assertEqual(_addrs(embedded, "To"), ["ann@example.com"])
        self.assertEqual(_addrs(embedded, "Cc"), ["cid@example.com"])
        self.assertIsNone(embedded["X-Mozilla-Status"])
        inner_files = {p.get_filename(): p.get_payload(decode=True) for p in embedded.iter_attachments()}
        self.assertEqual(inner_files, {"q3.csv": b"a,b\n1,2\n"})

    def test_nested_attached_emails(self):
        deepest = mb.message("Level 2", "deep body", embedded=True)
        middle = mb.message(
            "Level 1", "middle body", embedded=True,
            attachments=[mb.embedded_message_attachment("Level 2", deepest)],
        )
        msg = _parse(mb.message("Level 0", "top body", attachments=[mb.embedded_message_attachment("Level 1", middle)]))
        lvl1 = next(msg.iter_attachments()).get_content()
        lvl2 = next(lvl1.iter_attachments()).get_content()
        self.assertEqual((lvl1["Subject"], lvl2["Subject"]), ("Level 1", "Level 2"))
        self.assertEqual(lvl2.get_body(("plain",)).get_content().strip(), "deep body")


class TestMsgThreadingHeaders(unittest.TestCase):
    def test_threading_from_mapi_properties(self):
        msg = _parse(mb.message(
            "Re: plan", "reply",
            extra_str_props={
                0x1035: "<child@example.com>",
                0x1042: "<parent@example.com>",
                0x1039: "<root@example.com> <parent@example.com>",
            },
        ))
        self.assertEqual(msg["Message-ID"], "<child@example.com>")
        self.assertEqual(msg["In-Reply-To"], "<parent@example.com>")
        self.assertEqual(msg["References"], "<root@example.com> <parent@example.com>")

    def test_threading_and_reply_to_from_transport_headers(self):
        transport = (
            "Received: from mx.example.org\r\n"
            "From: Alice <alice@example.com>\r\n"
            "Reply-To: Team List <team@example.com>\r\n"
            "In-Reply-To: <parent@example.com>\r\n"
            "References: <root@example.com>\r\n"
            "\t<parent@example.com>\r\n"
            "Subject: Re: plan\r\n"
        )
        msg = _parse(mb.message("Re: plan", "reply", extra_str_props={0x007D: transport}))
        self.assertEqual(msg["In-Reply-To"], "<parent@example.com>")
        self.assertEqual(msg["References"], "<root@example.com> <parent@example.com>")
        self.assertEqual(_addrs(msg, "Reply-To"), ["team@example.com"])


if __name__ == "__main__":
    unittest.main()
