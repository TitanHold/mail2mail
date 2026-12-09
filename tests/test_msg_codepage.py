#!/usr/bin/env python3
"""
tests/test_msg_codepage.py — 8-bit (PT_STRING8, 001E) string properties in Outlook .msg
files are decoded with the message's code page (ROADMAP M1).
"""

from __future__ import annotations

import email
from email import policy
import struct
import unittest

import tests  # noqa: F401
from tests import msg_builder as mb
from mail_formats import _codec_for_windows_codepage, parse_msg_bytes

SUBJECT = "Отчёт за квартал"
BODY = "Добрый день, отчёт во вложении."
SENDER = "Иван Петров"


def _string8_msg(text_codepage: str, codepage_tag: int, codepage_value: int) -> bytes:
    def s8(prop_id: int, value: str):
        return f"__substg1.0_{prop_id:04X}001E", value.encode(text_codepage)

    header = bytearray(32)
    props = bytes(header) + struct.pack("<IIQ", 0x0E070003, 0x06, 1)
    if codepage_tag:
        props += struct.pack("<IIQ", codepage_tag, 0x06, codepage_value)
    tree = dict([
        ("__properties_version1.0", props),
        s8(0x0037, SUBJECT),
        s8(0x1000, BODY),
        s8(0x0C1A, SENDER),
        mb.str_prop(0x5D01, "ivan@example.ru"),
    ])
    return mb.build_cfb(tree)


def _parse(data: bytes):
    raw, _ = parse_msg_bytes(data, strict=True)
    return email.message_from_bytes(raw, policy=policy.default)


class TestMsgCodepage(unittest.TestCase):
    def test_message_codepage_decodes_cyrillic(self):
        msg = _parse(_string8_msg("cp1251", 0x3FFD0003, 1251))
        self.assertEqual(msg["Subject"], SUBJECT)
        self.assertIn(BODY, msg.get_body(("plain",)).get_content())
        self.assertEqual(msg["From"].addresses[0].display_name, SENDER)

    def test_internet_cpid_used_when_message_codepage_missing(self):
        msg = _parse(_string8_msg("koi8_r", 0x3FDE0003, 20866))
        self.assertEqual(msg["Subject"], SUBJECT)

    def test_without_codepage_previous_guessing_is_kept(self):
        msg = _parse(_string8_msg("utf-8", 0, 0))
        self.assertEqual(msg["Subject"], SUBJECT)

    def test_codec_mapping(self):
        self.assertEqual(_codec_for_windows_codepage(1251), "cp1251")
        self.assertEqual(_codec_for_windows_codepage(65001), "utf-8")
        self.assertEqual(_codec_for_windows_codepage(28592), "iso8859_2")
        self.assertEqual(_codec_for_windows_codepage(50220), "iso2022_jp")
        self.assertIsNone(_codec_for_windows_codepage(99999))
        self.assertIsNone(_codec_for_windows_codepage(0))


if __name__ == "__main__":
    unittest.main()
