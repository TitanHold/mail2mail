#!/usr/bin/env python3
"""
tests/test_maildir_dot_underscore.py — A Maildir++ folder whose name starts with "_"
(stored as a "._name" directory, e.g. "._sent_mail") must be read, while macOS AppleDouble
"._" files are still skipped. Found with the Enron corpus: 82 of 1,041 messages in
"_sent_mail" folders were silently dropped.
"""

from __future__ import annotations

import io
import os
import tarfile
import tempfile
import unittest
import zipfile

import tests  # noqa: F401
from mail_formats import iter_mail_records

# NTFS treats ":" as an alternate data stream marker, so Windows Maildirs use ";".
SEP = ";" if os.name == "nt" else ":"


def _msg(n: int) -> bytes:
    return f"From: a@example.com\r\nSubject: m{n}\r\nMessage-ID: <m{n}@x>\r\n\r\nbody {n}\r\n".encode()


def _maildir(path: str, msgs) -> None:
    for d in ("cur", "new", "tmp"):
        os.makedirs(os.path.join(path, d), exist_ok=True)
    for name, data in msgs:
        with open(os.path.join(path, "cur", name), "wb") as f:
            f.write(data)


class TestDotUnderscoreFolders(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.md = os.path.join(self.tmp, "box")
        _maildir(self.md, [(f"1.h{SEP}2,S", _msg(1))])
        _maildir(os.path.join(self.md, "._sent_mail"), [(f"2.h{SEP}2,S", _msg(2)), (f"3.h{SEP}2,S", _msg(3))])
        _maildir(os.path.join(self.md, ".deleted_items"), [(f"4.h{SEP}2,S", _msg(4))])
        # AppleDouble metadata file next to real mail: must still be ignored.
        with open(os.path.join(self.md, "cur", f"._1.h{SEP}2,S"), "wb") as f:
            f.write(b"\x00\x05\x16\x07AppleDouble junk")

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def _subjects(recs):
        return sorted(r.raw_bytes.split(b"Subject: ", 1)[1].split(b"\r\n", 1)[0].decode() for r in recs)

    def test_folder_is_read_and_appledouble_skipped(self):
        recs = list(iter_mail_records(self.md, include_deleted=True))
        self.assertEqual(self._subjects(recs), ["m1", "m2", "m3", "m4"])
        self.assertTrue(any("_sent_mail" in "/".join(r.folder_parts) for r in recs), [r.folder_parts for r in recs])

    def test_folder_inside_tar_gz_is_read(self):
        arc = os.path.join(self.tmp, "box.tar.gz")
        with tarfile.open(arc, "w:gz") as t:
            t.add(self.md, arcname="box")
        recs = list(iter_mail_records(arc, include_deleted=True))
        self.assertEqual(self._subjects(recs), ["m1", "m2", "m3", "m4"])

    def test_appledouble_files_in_zip_are_still_skipped(self):
        arc = os.path.join(self.tmp, "mail.zip")
        with zipfile.ZipFile(arc, "w") as z:
            z.writestr("mail/one.eml", _msg(1))
            z.writestr("mail/._one.eml", b"\x00\x05\x16\x07AppleDouble junk")
            z.writestr("__MACOSX/mail/._one.eml", b"\x00\x05\x16\x07AppleDouble junk")
        recs = list(iter_mail_records(arc))
        self.assertEqual(self._subjects(recs), ["m1"])


if __name__ == "__main__":
    unittest.main()
