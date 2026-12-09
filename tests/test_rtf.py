#!/usr/bin/env python3
"""
tests/test_rtf.py — Outlook compressed RTF bodies (mail_rtf.py and the .msg reader):
  - [MS-OXRTFCP] decompression (spec example, CRC, MELA, malformed input)
  - [MS-OXRTFEX] HTML de-encapsulation and plain-text rendering
  - .msg files whose only body is PR_RTF_COMPRESSED
"""

from __future__ import annotations

import email
from email import policy
import random
import struct
import unittest

import tests  # noqa: F401
from tests import msg_builder as mb
from mail_formats import parse_msg_bytes
from mail_rtf import compute_rtf_crc, decompress_rtf, rtf_to_body

# [MS-OXRTFCP] 3.1.1 worked example.
SPEC_COMPRESSED = bytes.fromhex(
    "2d0000002b0000004c5a4675f1c5c7a703000a007263706731323542320af32068656c09"
    "0020627705b06c647d0a800fa0"
)
SPEC_RAW = b"{\\rtf1\\ansi\\ansicpg1252\\pard hello world}\r\n"

HTML_RTF = rb"""{\rtf1\ansi\ansicpg1252\fromhtml1 \fbidis \deff0{\fonttbl
{\f0\fswiss Arial;}}
{\colortbl\red0\green0\blue0;\red0\green0\blue255;}
\uc1\pard\plain\deftab360 \f0\fs24
{\*\htmltag19 <html>}
{\*\htmltag34 <head>}
{\*\htmltag161 <style>p \{ color: red; \}</style>}
{\*\htmltag41 </head>}
{\*\htmltag50 <body>}\htmlrtf {\htmlrtf0
{\*\htmltag64 <p>}\htmlrtf {\htmlrtf0 Caf\'e9 na\u239?ve \u8364? 5\htmlrtf\par
}\htmlrtf0
{\*\htmltag72 </p>}
{\*\mhtmltag84 <img src="cid:logo@x">}{\*\htmltag84 <img src="file:///C:/tmp/logo.png">}
{\*\htmltag58 </body>}
{\*\htmltag27 </html>}}"""

PLAIN_RTF = (
    rb"{\rtf1\ansi\ansicpg1252\deff0{\fonttbl{\f0 Arial;}}{\*\generator Riched20;}"
    rb"\pard\f0\fs20 Hello \b world\b0 ,\par second line \'e9t\'e9\tab tabbed\par "
    rb"{\*\unknowndest hidden}visible}"
)


class TestRtfDecompression(unittest.TestCase):
    def test_spec_example(self):
        self.assertEqual(decompress_rtf(SPEC_COMPRESSED), SPEC_RAW)

    def test_spec_example_crc(self):
        crc = struct.unpack_from("<I", SPEC_COMPRESSED, 12)[0]
        self.assertEqual(compute_rtf_crc(SPEC_COMPRESSED[16:]), crc)

    def test_uncompressed_mela_stream(self):
        data = struct.pack("<IIII", len(SPEC_RAW) + 12, len(SPEC_RAW), 0x414C454D, 0) + SPEC_RAW
        self.assertEqual(decompress_rtf(data), SPEC_RAW)

    def test_round_trip_with_dictionary_wraparound(self):
        raw = PLAIN_RTF * 200  # > 4096 bytes, so the ring buffer wraps
        self.assertEqual(decompress_rtf(mb.compress_rtf(raw)), raw)

    def test_malformed_input_never_raises(self):
        rng = random.Random(1234)
        self.assertEqual(decompress_rtf(b""), b"")
        self.assertEqual(decompress_rtf(b"\x00" * 16), b"")
        for _ in range(300):
            blob = SPEC_COMPRESSED[:16] + bytes(rng.randrange(256) for _ in range(rng.randrange(64)))
            self.assertIsInstance(decompress_rtf(blob), bytes)
            self.assertIsInstance(rtf_to_body(blob), tuple)


class TestRtfToBody(unittest.TestCase):
    def test_encapsulated_html_is_recovered(self):
        kind, html = rtf_to_body(HTML_RTF)
        self.assertEqual(kind, "html")
        self.assertEqual(
            html,
            "<html><head><style>p { color: red; }</style></head><body>"
            "<p>Caf\u00e9 na\u00efve \u20ac 5</p><img src=\"cid:logo@x\"></body></html>",
        )

    def test_plain_rtf_is_rendered_as_text(self):
        self.assertEqual(
            rtf_to_body(PLAIN_RTF),
            ("text", "Hello world,\r\nsecond line \u00e9t\u00e9\ttabbed\r\nvisible\r\n"),
        )

    def test_plain_rtf_keeps_hyperlink_display_text(self):
        rtf = (
            rb"{\rtf1\ansi\ansicpg1252 Please {\field{\*\fldinst{HYPERLINK \"https://example.com/r\"}}"
            rb"{\fldrslt{\ul\cf1 click here}}} to read it.\par "
            rb"See {\field{\fldinst HYPERLINK https://x.test}{\fldrslt the docs}} now.}"
        )
        self.assertEqual(
            rtf_to_body(rtf),
            ("text", "Please click here to read it.\r\nSee the docs now.\r\n"),
        )

    def test_non_rtf_input(self):
        self.assertEqual(rtf_to_body(b"not rtf"), ("", ""))
        self.assertEqual(rtf_to_body(b"{\\rtf1 }"), ("", ""))


class TestMsgRtfBodies(unittest.TestCase):
    def _parse(self, tree):
        raw, _ = parse_msg_bytes(mb.build_cfb(tree), strict=True)
        return email.message_from_bytes(raw, policy=policy.default)

    def test_msg_with_only_html_in_rtf(self):
        msg = self._parse(mb.message("rtf html", None, rtf=HTML_RTF))
        html = msg.get_body(("html",))
        self.assertIsNotNone(html)
        self.assertIn("<p>Caf\u00e9 na\u00efve \u20ac 5</p>", html.get_content())

    def test_msg_with_only_plain_rtf(self):
        msg = self._parse(mb.message("rtf plain", None, rtf=PLAIN_RTF))
        self.assertIsNone(msg.get_body(("html",)))
        self.assertIn("second line \u00e9t\u00e9", msg.get_body(("plain",)).get_content())

    def test_plain_body_kept_and_html_added_from_rtf(self):
        msg = self._parse(mb.message("both", "Plain version", rtf=HTML_RTF))
        self.assertEqual(msg.get_body(("plain",)).get_content().strip(), "Plain version")
        self.assertIn("<p>Caf\u00e9", msg.get_body(("html",)).get_content())

    def test_plain_rtf_does_not_replace_existing_plain_body(self):
        msg = self._parse(mb.message("both", "Original plain", rtf=PLAIN_RTF))
        self.assertEqual(msg.get_body(("plain",)).get_content().strip(), "Original plain")


if __name__ == "__main__":
    unittest.main()
