#!/usr/bin/env python3
"""
tests/test_mbox_boundaries.py — mbox message-boundary fidelity:
  - Body prose ending in a 4-digit year must not be mistaken for an envelope line
    in unescaped (mboxo) mailboxes.
  - Legitimate envelope variants are still recognised.
  - Trailing blank lines that belong to a message body survive mbox -> eml and
    an mbox write/read round trip.
"""

from __future__ import annotations

import io
import unittest

import tests  # noqa: F401
import mail2mbox
from mail_formats import is_mbox_from_line, iter_mbox_stream


def _records(data: bytes):
    return list(iter_mbox_stream(io.BytesIO(data), ["Inbox"], "t"))


def _body(raw: bytes) -> bytes:
    raw = raw.replace(b"\r\n", b"\n")
    return raw[raw.find(b"\n\n") + 2:]


class TestMboxFromLineDetection(unittest.TestCase):
    def test_real_envelopes_are_recognised(self):
        for line in (
            b"From MAILER-DAEMON Mon Jan  1 10:00:00 2024\n",
            b"From a@b.c Sat Jan 3 01:05:34 1996\n",
            b"From - Sat Jan 03 01:05:34 1996\n",
            b"From a@b.c Mon Jan  1 10:00:00 EST 2024\n",
            b"From a@b.c Mon Jan  1 10:00:00 +0000 2024\n",
            b"From a@b.c Mon Jan  1 10:00 2024\n",
        ):
            self.assertTrue(is_mbox_from_line(line), line)

    def test_body_prose_ending_in_year_is_not_an_envelope(self):
        for line in (
            b"From 2019 through 2024\n",
            b"From time to time, since 2019\n",
            b"From the archives of 1996\n",
            b"From 9 to 5 every weekday in 2024\n",
        ):
            self.assertFalse(is_mbox_from_line(line), line)


class TestMboxStreamBoundaries(unittest.TestCase):
    def test_unescaped_body_line_does_not_split_message(self):
        data = (
            b"From MAILER-DAEMON Mon Jan  1 10:00:00 2024\n"
            b"From: a@x.com\nSubject: budget\nMessage-ID: <m1@x>\n\n"
            b"Revenue grew strongly\nFrom 2019 through 2024\nand we expect more.\n\n"
            b"From MAILER-DAEMON Mon Jan  1 11:00:00 2024\n"
            b"From: c@x.com\nSubject: second\nMessage-ID: <m2@x>\n\nok\n\n"
        )
        recs = _records(data)
        self.assertEqual(len(recs), 2)
        self.assertEqual(
            _body(recs[0].raw_bytes),
            b"Revenue grew strongly\nFrom 2019 through 2024\nand we expect more.\n",
        )

    def test_trailing_blank_lines_in_body_are_preserved(self):
        data = (
            b"From MAILER-DAEMON Mon Jan  1 10:00:00 2024\n"
            b"From: a@x.com\nSubject: one\n\nbody\n\n\n"  # body ends with two blank lines
            b"\n"  # separator
            b"From MAILER-DAEMON Mon Jan  1 11:00:00 2024\n"
            b"From: a@x.com\nSubject: two\n\nlast\n\n"
        )
        recs = _records(data)
        self.assertEqual(len(recs), 2)
        self.assertEqual(_body(recs[0].raw_bytes), b"body\n\n\n")
        self.assertEqual(_body(recs[1].raw_bytes), b"last\n")

    def test_mboxrd_write_read_round_trip_preserves_bodies(self):
        bodies = [
            b"plain\n",
            b"ends with blanks\n\n\n",
            b"From the start\n>From quoted\nFrom 2019 through 2024\n",
        ]
        out = b""
        for i, body in enumerate(bodies):
            raw = b"From: a@x.com\nSubject: m%d\nMessage-ID: <m%d@x>\n\n" % (i, i) + body
            out += mail2mbox.format_mboxrd_entry(raw)
        recs = _records(out)
        self.assertEqual(len(recs), len(bodies))
        for rec, body in zip(recs, bodies):
            self.assertEqual(_body(rec.raw_bytes), body)


if __name__ == "__main__":
    unittest.main()
