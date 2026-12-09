#!/usr/bin/env python3
"""
tests/test_pst_reader_failures.py — ROADMAP F10: the Outlook PST reader reports folders,
messages and attachments it cannot read instead of skipping them. Outlook is replaced by
small fake COM objects passed through iter_pst_records(namespace=...).
"""

from __future__ import annotations

import os
import tempfile
import unittest

import tests  # noqa: F401
import mail_formats


class FakeAttachment:
    def __init__(self, name: str, data: bytes, broken: bool = False):
        self.FileName = name
        self._data = data
        self._broken = broken
        self.PropertyAccessor = None

    def SaveAsFile(self, path: str) -> None:
        if self._broken:
            raise RuntimeError("MAPI_E_CORRUPT_DATA")
        with open(path, "wb") as f:
            f.write(self._data)


class FakeCollection:
    def __init__(self, items=None, count_error: bool = False, item_errors=()):
        self._items = list(items or [])
        self._count_error = count_error
        self._item_errors = set(item_errors)

    @property
    def Count(self):
        if self._count_error:
            raise RuntimeError("MAPI_E_NO_ACCESS")
        return len(self._items)

    def Item(self, idx: int):
        if idx in self._item_errors:
            raise RuntimeError("MAPI_E_NOT_FOUND")
        return self._items[idx - 1]


class FakeMail:
    Class = 43

    def __init__(self, subject: str, attachments=(), broken: bool = False):
        self._subject = subject
        self._broken = broken
        self.UnRead = False
        self.FlagStatus = 0
        self.PropertyAccessor = None
        self.SenderName = "Alice"
        self.SenderEmailAddress = "alice@example.com"
        self.To = "bob@example.com"
        self.CC = ""
        self.BCC = ""
        self.Body = f"body of {subject}"
        self.HTMLBody = ""
        self.Attachments = FakeCollection(attachments)

    @property
    def Subject(self):
        if self._broken:
            raise RuntimeError("MAPI_E_CALL_FAILED")
        return self._subject


class FakeFolder:
    def __init__(self, name: str, items=None, subfolders=None, items_error: bool = False, folders_error: bool = False,
                 subfolder_item_errors=()):
        self.Name = name
        self.Items = FakeCollection(items, count_error=items_error)
        self.Folders = FakeCollection(subfolders, count_error=folders_error, item_errors=subfolder_item_errors)


class FakeStore:
    def __init__(self, path, root):
        self.StoreID = "store1"
        self.FilePath = path
        self._root = root

    def GetRootFolder(self):
        return self._root


class FakeNamespace:
    def __init__(self, store):
        self.Stores = [store]

    def RemoveStore(self, root):
        pass


class TestPstReaderFailures(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.pst = os.path.join(self._tmp.name, "input.pst")

    def tearDown(self):
        self._tmp.cleanup()

    def _records(self, root):
        ns = FakeNamespace(FakeStore(self.pst, root))
        return list(mail_formats.iter_pst_records(self.pst, namespace=ns))

    def test_unreadable_parts_are_reported(self):
        root = FakeFolder(
            "Top",
            items=[
                FakeMail("good"),
                FakeMail("broken", broken=True),
                FakeMail("with files", attachments=[FakeAttachment("ok.txt", b"ok"), FakeAttachment("lost.pdf", b"", broken=True)]),
            ],
            subfolders=[
                FakeFolder("Archive", items=[FakeMail("archived")]),
                FakeFolder("Locked", items_error=True),
                FakeFolder("Unreachable"),
            ],
            subfolder_item_errors={3},
        )
        recs = self._records(root)
        saved = [r for r in recs if not r.error]
        errors = [r.error for r in recs if r.error]

        saved_subjects = sorted(r.raw_bytes.split(b"Subject: ", 1)[1].split(b"\r\n", 1)[0].decode() for r in saved)
        self.assertEqual(saved_subjects, ["archived", "good", "with files"])
        self.assertEqual(len(errors), 4, errors)
        self.assertTrue(any("Could not read message 2" in e and "MAPI_E_CALL_FAILED" in e for e in errors), errors)
        self.assertTrue(any("1 attachment(s) could not be read" in e and "lost.pdf" in e for e in errors), errors)
        self.assertTrue(any("Could not list messages in PST folder Locked" in e for e in errors), errors)
        self.assertTrue(any("Could not read PST folder" in e and "MAPI_E_NOT_FOUND" in e for e in errors), errors)

        with_files = next(r for r in saved if b"Subject: with files" in r.raw_bytes)
        self.assertIn(b'filename="ok.txt"', with_files.raw_bytes)
        self.assertNotIn(b"lost.pdf", with_files.raw_bytes)

    def test_clean_pst_yields_no_errors(self):
        root = FakeFolder("Top", items=[FakeMail("a")], subfolders=[FakeFolder("B", items=[FakeMail("b")])])
        recs = self._records(root)
        self.assertEqual([r.error for r in recs], [None, None])

    def test_default_iteration_hides_errors(self):
        root = FakeFolder("Top", items=[FakeMail("good"), FakeMail("bad", broken=True)])
        ns = FakeNamespace(FakeStore(self.pst, root))
        original = mail_formats.iter_pst_records

        def fake_iter(path, folder_parts, include_deleted=False, **_kw):
            return original(path, folder_parts, include_deleted=include_deleted, namespace=ns)

        mail_formats.iter_pst_records = fake_iter
        try:
            with open(self.pst, "wb") as f:
                f.write(b"!BDN" + b"\x00" * 600)
            default = list(mail_formats.iter_mail_records(self.pst))
            with_errors = list(mail_formats.iter_mail_records(self.pst, include_errors=True))
        finally:
            mail_formats.iter_pst_records = original
        self.assertEqual(len(default), 1)
        self.assertEqual(len(with_errors), 2)


if __name__ == "__main__":
    unittest.main()
