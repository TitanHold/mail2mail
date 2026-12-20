#!/usr/bin/env python3
"""
tests/test_validate.py — Comprehensive unit tests for mail_validate / mail2mail_validate.

Covers structural validation against original mailbox format specifications
(RFC 4155 MBOX, RFC 5322 + RFC 2045-2047 MIME EML, MS-PST, MS-CFB/MS-OXMSG,
OLM ZIP+XML, Maildir/Maildir++, Apple Mail EMLX, RFC 8620/8621 JMAP, MMDF,
Babyl, MH, ZIP/TAR), post-conversion reconciliation, strict mode, and CLI exit codes.
"""

import base64
import gzip
import io
import json
import os
import plistlib
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

import mail2eml
import mail2mbox
import mail_validate


def _make_sample_eml(
    subject: str = "Quarterly Update",
    sender: str = "alice@example.com",
    recipient: str = "bob@example.com",
    msg_id: str = "<msg-001@example.com>",
    date: str = "Fri, 06 Nov 2026 14:30:00 +0000",
    body: str = "Hello Bob,\r\nThis is a valid RFC 5322 message.\r\n",
    attachment: tuple | None = None,
) -> bytes:
    if attachment is None:
        return (
            f"From: {sender}\r\n"
            f"To: {recipient}\r\n"
            f"Date: {date}\r\n"
            f"Subject: {subject}\r\n"
            f"Message-ID: {msg_id}\r\n"
            f"MIME-Version: 1.0\r\n"
            f"Content-Type: text/plain; charset=\"utf-8\"\r\n"
            f"\r\n"
            f"{body}"
        ).encode("utf-8")

    att_name, att_bytes = attachment
    b64 = base64.b64encode(att_bytes).decode("ascii")
    boundary = "----=_Part_ValidateTest_001"
    return (
        f"From: {sender}\r\n"
        f"To: {recipient}\r\n"
        f"Date: {date}\r\n"
        f"Subject: {subject}\r\n"
        f"Message-ID: {msg_id}\r\n"
        f"MIME-Version: 1.0\r\n"
        f"Content-Type: multipart/mixed; boundary=\"{boundary}\"\r\n"
        f"\r\n"
        f"--{boundary}\r\n"
        f"Content-Type: text/plain; charset=\"utf-8\"\r\n"
        f"\r\n"
        f"{body}\r\n"
        f"--{boundary}\r\n"
        f"Content-Type: application/octet-stream; name=\"{att_name}\"\r\n"
        f"Content-Disposition: attachment; filename=\"{att_name}\"\r\n"
        f"Content-Transfer-Encoding: base64\r\n"
        f"\r\n"
        f"{b64}\r\n"
        f"--{boundary}--\r\n"
    ).encode("utf-8")


def _make_minimal_valid_pst(path: str, file_size: int = 2048, eof_override: int | None = None) -> None:
    buf = bytearray(file_size)
    buf[0:4] = b"!BDN"
    buf[8:10] = b"SM"
    struct.pack_into("<H", buf, 10, 23)  # Unicode 64-bit PST
    struct.pack_into("<Q", buf, 0xB8, file_size if eof_override is None else eof_override)
    buf[0x201] = 1  # NDB_CRYPT_PERMUTE
    with open(path, "wb") as f:
        f.write(buf)


def _make_minimal_valid_ole2_msg(path: str) -> None:
    """Build a minimal valid [MS-CFB] v3 OLE2 file with Root Entry + __substg1.0_0037001F (Subject)."""
    sector_size = 512
    # Header (512 bytes) + Sector 0 (FAT) + Sector 1 (Directory) + Sector 2 (Subject stream)
    header = bytearray(sector_size)
    header[0:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<H", header, 24, 0x003E)  # minor ver
    struct.pack_into("<H", header, 26, 0x0003)  # major ver 3
    struct.pack_into("<H", header, 28, 0xFFFE)  # little-endian BOM
    struct.pack_into("<H", header, 30, 9)       # sector shift -> 512
    struct.pack_into("<H", header, 32, 6)       # mini sector shift -> 64
    struct.pack_into("<I", header, 44, 1)       # total FAT sectors = 1
    struct.pack_into("<I", header, 48, 1)       # first dir sector = 1
    struct.pack_into("<I", header, 56, 4096)    # mini stream cutoff
    struct.pack_into("<I", header, 60, 0xFFFFFFFE)  # no mini FAT
    struct.pack_into("<I", header, 64, 0)
    struct.pack_into("<I", header, 68, 0xFFFFFFFE)  # no DIFAT chain
    struct.pack_into("<I", header, 72, 0)
    # DIFAT[0] = sector 0 (FAT), rest FREESECT
    struct.pack_into("<I", header, 76, 0)
    for i in range(1, 109):
        struct.pack_into("<I", header, 76 + i * 4, 0xFFFFFFFF)

    # Sector 0: FAT
    fat = bytearray(sector_size)
    for i in range(128):
        struct.pack_into("<I", fat, i * 4, 0xFFFFFFFF)
    struct.pack_into("<I", fat, 0 * 4, 0xFFFFFFFD)  # FATSECT
    struct.pack_into("<I", fat, 1 * 4, 0xFFFFFFFE)  # Directory ENDOFCHAIN
    struct.pack_into("<I", fat, 2 * 4, 0xFFFFFFFE)  # Subject stream ENDOFCHAIN

    # Sector 1: Directory (4 entries x 128 bytes)
    directory = bytearray(sector_size)

    def _write_dir_entry(slot: int, name: str, obj_type: int, start_sec: int, size: int, child: int = 0xFFFFFFFF):
        base = slot * 128
        name_u16 = (name + "\x00").encode("utf-16-le")
        directory[base:base + len(name_u16)] = name_u16
        struct.pack_into("<H", directory, base + 64, len(name_u16))
        directory[base + 66] = obj_type
        directory[base + 67] = 1  # black
        struct.pack_into("<I", directory, base + 68, 0xFFFFFFFF)  # left
        struct.pack_into("<I", directory, base + 72, 0xFFFFFFFF)  # right
        struct.pack_into("<I", directory, base + 76, child)       # child
        struct.pack_into("<I", directory, base + 116, start_sec)
        struct.pack_into("<Q", directory, base + 120, size)

    subj_data = "Outlook OLE2 Test Subject".encode("utf-16-le")
    # Pad stream to >4096 or use regular stream? _Ole2Reader uses regular stream if size >= mini_cutoff or mini_stream empty.
    # Make size >= 4096 or leave mini_stream empty; let's check by keeping root start_sec=ENDOFCHAIN (empty mini stream) and storing stream in sector 2?
    # Better: make subject payload in sector 2 and set mini_cutoff=0 so _Ole2Reader always reads from regular FAT.
    struct.pack_into("<I", header, 56, 0)
    _write_dir_entry(0, "Root Entry", 5, 0xFFFFFFFE, 0, child=1)
    _write_dir_entry(1, "__substg1.0_0037001F", 2, 2, len(subj_data))

    # Sector 2: Subject stream payload
    sec2 = bytearray(sector_size)
    sec2[:len(subj_data)] = subj_data

    with open(path, "wb") as f:
        f.write(header + fat + directory + sec2)


class TestMailValidate(unittest.TestCase):
    def setUp(self):
        self.repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        self.samples_dir = os.path.join(self.repo_root, "samples")

    # ------------------------------------------------------------------
    # 1. Valid Sample Fixture Coverage
    # ------------------------------------------------------------------
    def test_valid_repository_samples(self):
        cases = [
            ("mbox/sample_mailbox.mbox", "MBOX", 3),
            ("mbox/sample_mailbox.mbox.gz", "MBOX", 3),
            ("eml/standalone_message.eml", "EML", 1),
            ("eml/thread", "EML_TREE", 3),
            ("pst/sample_standard.pst", "PST", 0),
            ("pst/sample_unicode.pst", "PST", 0),
            ("pst/sample_encrypted_password.pst", "PST", 0),
            ("mh", "MH", 2),
            ("babyl/sample_babyl.txt", "BABYL", 1),
            ("jmap/sample_jmap_export.json", "JMAP", 2),
            ("takeout/sample_google_takeout.zip", "ZIP", 3),
        ]
        for rel_path, expected_fmt, expected_msgs in cases:
            if expected_fmt == "PST" and sys.platform == "win32" and os.environ.get("GUAP_ENABLE_OUTLOOK_COM") != "1":
                continue
            full_path = os.path.join(self.samples_dir, rel_path)
            report = mail_validate.validate_mailbox(full_path, expected_format=expected_fmt)
            self.assertTrue(report["valid"], f"Expected {rel_path} valid, got issues: {report['issues']}")
            self.assertEqual(report["detected_format"], expected_fmt)
            self.assertEqual(report["summary"]["total_messages"], expected_msgs)
            self.assertEqual(report["summary"]["error_count"], 0)

    def test_sample_maildir_and_mmdf_warn_non_strict_and_fail_strict(self):
        maildir_path = os.path.join(self.samples_dir, "maildir")
        r_lenient = mail_validate.validate_mailbox(maildir_path, expected_format="maildir", strict=False)
        self.assertTrue(r_lenient["valid"])
        self.assertEqual(r_lenient["status"], "valid_with_warnings")
        r_strict = mail_validate.validate_mailbox(maildir_path, expected_format="maildir", strict=True)
        self.assertFalse(r_strict["valid"])
        self.assertTrue(any(i["code"] == "MAILDIR_INVALID_FLAG_CHAR" for i in r_strict["issues"]))

        mmdf_path = os.path.join(self.samples_dir, "mmdf", "sample_mmdf.txt")
        m_lenient = mail_validate.validate_mailbox(mmdf_path, expected_format="mmdf", strict=False)
        self.assertTrue(m_lenient["valid"])
        self.assertEqual(m_lenient["status"], "valid_with_warnings")
        m_strict = mail_validate.validate_mailbox(mmdf_path, expected_format="mmdf", strict=True)
        self.assertFalse(m_strict["valid"])
        self.assertTrue(any(i["code"] == "MMDF_UNBALANCED_DELIMITERS" for i in m_strict["issues"]))

    def test_maildir_exclamation_separator_flags_validated(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            for sub in ("cur", "new", "tmp"):
                os.makedirs(os.path.join(tmpdir, sub), exist_ok=True)
            msg_bytes = _make_sample_eml(subject="Maildir Bang Separator")
            # Use '!' separator (NTFS-safe alternative to ':' alongside ';') and '@' (invalid flag char, NTFS-safe)
            bad_path = os.path.join(tmpdir, "cur", "1700000001.M123P1.host!2,S@")
            with open(bad_path, "wb") as f:
                f.write(msg_bytes)
            r_strict = mail_validate.validate_mailbox(tmpdir, expected_format="maildir", strict=True)
            self.assertFalse(r_strict["valid"])
            self.assertTrue(any(i["code"] == "MAILDIR_INVALID_FLAG_CHAR" for i in r_strict["issues"]))

            os.remove(bad_path)
            good_path = os.path.join(tmpdir, "cur", "1700000002.M123P1.host!2,RS")
            with open(good_path, "wb") as f:
                f.write(msg_bytes)
            r_good = mail_validate.validate_mailbox(tmpdir, expected_format="maildir", strict=True)
            self.assertTrue(r_good["valid"], r_good["issues"])

    # ------------------------------------------------------------------
    # 2. Format Specification Violation Detection
    # ------------------------------------------------------------------
    def test_mbox_detects_missing_envelope_and_corrupt_gzip(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_mbox = os.path.join(tmpdir, "bad.mbox")
            with open(bad_mbox, "wb") as f:
                f.write(b"From: a@b.com\r\nSubject: No Envelope\r\n\r\nBody\r\n")
            rep = mail_validate.validate_mailbox(bad_mbox, expected_format="mbox")
            self.assertFalse(rep["valid"])
            self.assertTrue(any(i["code"] == "MBOX_MISSING_INITIAL_ENVELOPE" for i in rep["issues"]))

            corrupt_gz = os.path.join(tmpdir, "corrupt.mbox.gz")
            with open(corrupt_gz, "wb") as f:
                f.write(b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03CORRUPT_DEFLATE_STREAM")
            rep_gz = mail_validate.validate_mailbox(corrupt_gz, expected_format="mbox")
            self.assertFalse(rep_gz["valid"])
            self.assertTrue(any(i["code"] == "CORRUPT_COMPRESSED_STREAM" for i in rep_gz["issues"]))

    def test_eml_detects_stray_from_envelope_truncated_mime_and_bad_base64(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            # 1. Stray MBOX envelope inside .eml
            stray_eml = os.path.join(tmpdir, "stray.eml")
            with open(stray_eml, "wb") as f:
                f.write(b"From sender@host.com Fri Nov  6 14:30:00 2026\r\n" + _make_sample_eml())
            rep1 = mail_validate.validate_mailbox(stray_eml)
            self.assertFalse(rep1["valid"])
            self.assertTrue(any(i["code"] == "STRAY_MBOX_ENVELOPE" for i in rep1["issues"]))

            # 2. Truncated multipart (missing closing boundary)
            trunc_eml = os.path.join(tmpdir, "trunc.eml")
            raw_multipart = _make_sample_eml(attachment=("report.bin", b"1234567890"))
            raw_truncated = raw_multipart.rsplit(b"----=_Part_ValidateTest_001--", 1)[0]
            with open(trunc_eml, "wb") as f:
                f.write(raw_truncated)
            rep2 = mail_validate.validate_mailbox(trunc_eml)
            self.assertFalse(rep2["valid"])
            self.assertTrue(any(i["code"] == "MISSING_CLOSING_BOUNDARY" for i in rep2["issues"]))

            # 3. Corrupt base64 attachment payload
            bad_b64_eml = os.path.join(tmpdir, "bad_b64.eml")
            bad_raw = (
                b"From: a@example.com\r\n"
                b"To: b@example.com\r\n"
                b"Date: Fri, 06 Nov 2026 14:30:00 +0000\r\n"
                b"Subject: Bad Base64\r\n"
                b"MIME-Version: 1.0\r\n"
                b"Content-Type: text/plain\r\n"
                b"Content-Transfer-Encoding: base64\r\n\r\n"
                b"!!!NOT_VALID_BASE64@@@\r\n"
            )
            with open(bad_b64_eml, "wb") as f:
                f.write(bad_raw)
            rep3 = mail_validate.validate_mailbox(bad_b64_eml)
            self.assertFalse(rep3["valid"])
            self.assertTrue(any(i["code"] == "CORRUPT_BASE64_PAYLOAD" for i in rep3["issues"]))

    @unittest.skipIf(
        sys.platform == "win32" and os.environ.get("GUAP_ENABLE_OUTLOOK_COM") != "1",
        "Set GUAP_ENABLE_OUTLOOK_COM=1 on Windows to run classic Outlook COM PST validation",
    )
    def test_pst_binary_header_validation_valid_and_corrupt(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            good_pst = os.path.join(tmpdir, "good.pst")
            _make_minimal_valid_pst(good_pst)
            rep = mail_validate.validate_mailbox(good_pst, expected_format="pst", strict=True)
            self.assertTrue(rep["valid"], rep["issues"])

            # Mismatched ibFileEof: warning in default mode, error in strict mode
            eof_pst = os.path.join(tmpdir, "eof_mismatch.pst")
            _make_minimal_valid_pst(eof_pst, file_size=2048, eof_override=99999)
            rep_warn = mail_validate.validate_mailbox(eof_pst, expected_format="pst", strict=False)
            self.assertTrue(rep_warn["valid"])
            self.assertTrue(any(i["code"] == "PST_EOF_SIZE_MISMATCH" for i in rep_warn["issues"]))
            rep_strict = mail_validate.validate_mailbox(eof_pst, expected_format="pst", strict=True)
            self.assertFalse(rep_strict["valid"])
            self.assertTrue(any(i["code"] == "PST_EOF_SIZE_MISMATCH" for i in rep_strict["issues"]))

            # Truncated / bad magic PST
            bad_pst = os.path.join(tmpdir, "bad.pst")
            with open(bad_pst, "wb") as f:
                f.write(b"NOT_A_PST" + b"\x00" * 600)
            rep_bad = mail_validate.validate_mailbox(bad_pst, expected_format="pst")
            self.assertFalse(rep_bad["valid"])
            self.assertTrue(any(i["code"] == "PST_INVALID_MAGIC" for i in rep_bad["issues"]))

    def test_msg_ole2_validation_valid_and_corrupt(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            good_msg = os.path.join(tmpdir, "good.msg")
            _make_minimal_valid_ole2_msg(good_msg)
            rep = mail_validate.validate_mailbox(good_msg, expected_format="msg")
            self.assertTrue(rep["valid"], rep["issues"])
            self.assertEqual(rep["detected_format"], "MSG")

            # Repo's zero-padded stub .msg is properly detected as corrupt OLE2
            stub_msg = os.path.join(self.samples_dir, "msg", "sample_outlook.msg")
            rep_stub = mail_validate.validate_mailbox(stub_msg, expected_format="msg")
            self.assertFalse(rep_stub["valid"])
            self.assertTrue(any(i["code"] == "MSG_CORRUPT_OLE2" for i in rep_stub["issues"]))

    def test_olm_validation_valid_and_malformed_xml_or_xxe(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            good_olm = os.path.join(tmpdir, "good.olm")
            xml_ok = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<email>'
                '<OPFMessageCopySubject>Valid OLM Subject</OPFMessageCopySubject>'
                '<OPFMessageCopySenderAddress>mac@example.com</OPFMessageCopySenderAddress>'
                '<OPFMessageCopyBody>Hello from Mac Outlook.</OPFMessageCopyBody>'
                '</email>'
            )
            with zipfile.ZipFile(good_olm, "w") as zf:
                zf.writestr("Accounts/acc/com.microsoft.__Messages/message_00001.xml", xml_ok)
            rep = mail_validate.validate_mailbox(good_olm, expected_format="olm")
            self.assertTrue(rep["valid"], rep["issues"])
            self.assertEqual(rep["summary"]["total_messages"], 1)

            xxe_olm = os.path.join(tmpdir, "xxe.olm")
            xml_xxe = '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><email>&xxe;</email>'
            with zipfile.ZipFile(xxe_olm, "w") as zf:
                zf.writestr("com.microsoft.__Messages/message_00001.xml", xml_xxe)
            rep_xxe = mail_validate.validate_mailbox(xxe_olm, expected_format="olm")
            self.assertFalse(rep_xxe["valid"])
            self.assertTrue(any(i["code"] == "OLM_PROHIBITED_XML_DECL" for i in rep_xxe["issues"]))

            # Oversized OLM XML member must trip ARCHIVE_SIZE_LIMIT without unbounded read
            from unittest import mock

            big_olm = os.path.join(tmpdir, "big.olm")
            with zipfile.ZipFile(big_olm, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("com.microsoft.__Messages/message_00001.xml", "<email>" + ("A" * 4096) + "</email>")
            with mock.patch.object(mail_validate, "MAX_ARCHIVE_ENTRY_BYTES", 512):
                rep_big = mail_validate.validate_mailbox(big_olm, expected_format="olm")
            self.assertFalse(rep_big["valid"])
            self.assertTrue(any(i["code"] == "ARCHIVE_SIZE_LIMIT" for i in rep_big["issues"]))

    def test_archive_validation_bounds_zip_and_tar_decompression(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmpdir:
            def _fail_testzip(self):
                raise AssertionError("unbounded ZipFile.testzip() must not be used for validation")

            # ZIP: 8 MiB inflated member under a 1 MiB archive cap must be rejected
            bomb_zip = os.path.join(tmpdir, "bomb.zip")
            with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                with zf.open("big.eml", "w", force_zip64=True) as entry:
                    chunk = b"A" * (1024 * 1024)
                    for _ in range(8):
                        entry.write(chunk)
            with mock.patch.object(zipfile.ZipFile, "testzip", _fail_testzip), \
                 mock.patch.object(mail_validate, "MAX_ARCHIVE_ENTRY_BYTES", 8 * 1024 * 1024), \
                 mock.patch.object(mail_validate, "MAX_ARCHIVE_TOTAL_BYTES", 1024 * 1024):
                rep_zip = mail_validate.validate_mailbox(bomb_zip, expected_format="zip")
            self.assertFalse(rep_zip["valid"])
            self.assertIn("ARCHIVE_SIZE_LIMIT", [i["code"] for i in rep_zip["issues"]])

            # OLM: oversized XML member rejected via the same bounded CRC pass
            bomb_olm = os.path.join(tmpdir, "bomb.olm")
            with zipfile.ZipFile(bomb_olm, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                with zf.open(
                    "com.microsoft.__Messages/message_00001.xml", "w", force_zip64=True
                ) as entry:
                    entry.write(b"<email>" + b"A" * (1024 * 1024))
            with mock.patch.object(zipfile.ZipFile, "testzip", _fail_testzip), \
                 mock.patch.object(mail_validate, "MAX_ARCHIVE_ENTRY_BYTES", 64 * 1024):
                rep_olm = mail_validate.validate_mailbox(bomb_olm, expected_format="olm")
            self.assertFalse(rep_olm["valid"])
            self.assertIn("ARCHIVE_SIZE_LIMIT", [i["code"] for i in rep_olm["issues"]])

            # TAR.GZ bomb: container integrity scan is bounded by the archive budget
            bomb_tar = os.path.join(tmpdir, "bomb.tar.gz")
            with tarfile.open(bomb_tar, "w:gz") as tf:
                ti = tarfile.TarInfo("Inbox/big.eml")
                payload = b"B" * (4 * 1024 * 1024)
                ti.size = len(payload)
                tf.addfile(ti, io.BytesIO(payload))
            with mock.patch.object(mail_validate, "MAX_ARCHIVE_TOTAL_BYTES", 512 * 1024):
                rep_tar = mail_validate.validate_mailbox(bomb_tar, expected_format="tar")
            self.assertFalse(rep_tar["valid"])
            self.assertIn("ARCHIVE_SIZE_LIMIT", [i["code"] for i in rep_tar["issues"]])

            # Valid compressed TAR still passes after the bounded rewrite
            good_tar = os.path.join(tmpdir, "good.tar.gz")
            with open(os.path.join(self.samples_dir, "eml", "standalone_message.eml"), "rb") as f:
                eml_bytes = f.read()
            with tarfile.open(good_tar, "w:gz") as tf:
                ti = tarfile.TarInfo("Inbox/standalone_message.eml")
                ti.size = len(eml_bytes)
                tf.addfile(ti, io.BytesIO(eml_bytes))
            rep_good = mail_validate.validate_mailbox(good_tar, expected_format="tar")
            self.assertTrue(rep_good["valid"], rep_good["issues"])

    def test_emlx_validation_valid_and_truncated(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            msg_bytes = _make_sample_eml(subject="Apple Mail EMLX Valid")
            plist_bytes = plistlib.dumps({"flags": 1, "date-sent": 1700000000})
            good_emlx = os.path.join(tmpdir, "1001.emlx")
            with open(good_emlx, "wb") as f:
                f.write(f"{len(msg_bytes)}\n".encode("ascii") + msg_bytes + plist_bytes)

            rep = mail_validate.validate_mailbox(good_emlx, expected_format="emlx")
            self.assertTrue(rep["valid"], rep["issues"])
            self.assertEqual(rep["summary"]["valid_messages"], 1)

            # Truncated byte count
            trunc_emlx = os.path.join(tmpdir, "1002.emlx")
            with open(trunc_emlx, "wb") as f:
                f.write(f"{len(msg_bytes) + 500}\n".encode("ascii") + msg_bytes)
            rep_bad = mail_validate.validate_mailbox(trunc_emlx, expected_format="emlx")
            self.assertFalse(rep_bad["valid"])
            self.assertTrue(any(i["code"] == "EMLX_TRUNCATED_PAYLOAD" for i in rep_bad["issues"]))

    def test_jmap_validation_missing_id_and_invalid_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_jmap = os.path.join(tmpdir, "bad_jmap.json")
            with open(bad_jmap, "w", encoding="utf-8") as f:
                json.dump([{"subject": "No ID field", "from": [{"email": "a@b.com"}]}], f)
            rep = mail_validate.validate_mailbox(bad_jmap, expected_format="jmap")
            self.assertFalse(rep["valid"])
            self.assertTrue(any(i["code"] == "JMAP_MISSING_ID" for i in rep["issues"]))

    def test_expected_format_mismatch(self):
        mbox_path = os.path.join(self.samples_dir, "mbox", "sample_mailbox.mbox")
        rep = mail_validate.validate_mailbox(mbox_path, expected_format="pst")
        self.assertFalse(rep["valid"])
        self.assertTrue(any(i["code"] == "FORMAT_MISMATCH" for i in rep["issues"]))

    # ------------------------------------------------------------------
    # 3. Post-Conversion Round-Trip & Source Reconciliation
    # ------------------------------------------------------------------
    def test_post_conversion_mbox_to_eml_and_eml_to_mbox_gz_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src_mbox = os.path.join(tmpdir, "original.mbox")
            m1 = _make_sample_eml(
                subject="Alpha Proposal",
                msg_id="<alpha-1@example.com>",
                attachment=("spec.pdf", b"%PDF-1.4 mock binary content"),
            )
            m2 = _make_sample_eml(
                subject="Beta Review",
                msg_id="<beta-2@example.com>",
                body="From the desk of Alice\r\nSecond line.\r\n",
            )
            with open(src_mbox, "wb") as f:
                for raw in (m1, m2):
                    f.write(b"From alice@example.com Fri Nov  6 14:30:00 2026\n")
                    f.write(raw.replace(b"\r\n", b"\n").replace(b"\nFrom ", b"\n>From "))
                    f.write(b"\n\n")

            # Convert MBOX -> EML directory
            eml_dir = os.path.join(tmpdir, "exported_eml")
            mail2eml.main([src_mbox, eml_dir])

            rep_eml = mail_validate.validate_mailbox(
                eml_dir,
                expected_format="eml_tree",
                source_path=src_mbox,
                strict=True,
            )
            self.assertTrue(rep_eml["valid"], rep_eml["issues"])
            self.assertEqual(rep_eml["summary"]["total_messages"], 2)
            self.assertTrue(rep_eml["reconciliation"]["passed"])
            self.assertEqual(rep_eml["reconciliation"]["missing_count"], 0)
            self.assertEqual(rep_eml["reconciliation"]["attachment_mismatches"], 0)

            # Convert EML directory -> compressed MBOX.GZ
            out_mbox_gz = os.path.join(tmpdir, "roundtrip.mbox.gz")
            mail2mbox.main([eml_dir, out_mbox_gz])

            rep_mbox = mail_validate.validate_mailbox(
                out_mbox_gz,
                expected_format="mbox",
                source_path=src_mbox,
            )
            self.assertTrue(rep_mbox["valid"], rep_mbox["issues"])
            self.assertTrue(rep_mbox["reconciliation"]["passed"])
            self.assertEqual(rep_mbox["reconciliation"]["source_message_count"], 2)
            self.assertEqual(rep_mbox["reconciliation"]["target_message_count"], 2)

            # Corrupt target by deleting one EML and confirm reconciliation catches missing message
            eml_files = []
            for root, _, files in os.walk(eml_dir):
                for fn in files:
                    if fn.endswith(".eml"):
                        eml_files.append(os.path.join(root, fn))
            os.remove(eml_files[0])

            rep_missing = mail_validate.validate_mailbox(
                eml_dir,
                expected_format="eml_tree",
                source_path=src_mbox,
            )
            self.assertFalse(rep_missing["valid"])
            self.assertFalse(rep_missing["reconciliation"]["passed"])
            self.assertEqual(rep_missing["reconciliation"]["missing_count"], 1)
            self.assertTrue(any(i["code"] == "RECONCILE_MISSING_MESSAGES" for i in rep_missing["issues"]))

    def test_reconciliation_detects_attachment_loss(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src_eml = os.path.join(tmpdir, "src.eml")
            dst_eml = os.path.join(tmpdir, "dst.eml")
            with open(src_eml, "wb") as f:
                f.write(_make_sample_eml(msg_id="<att-check@example.com>", attachment=("invoice.txt", b"100 USD")))
            with open(dst_eml, "wb") as f:
                f.write(_make_sample_eml(msg_id="<att-check@example.com>", attachment=None))

            rep = mail_validate.validate_mailbox(dst_eml, source_path=src_eml)
            self.assertFalse(rep["valid"])
            self.assertEqual(rep["reconciliation"]["attachment_mismatches"], 1)
            self.assertTrue(any(i["code"] == "RECONCILE_ATTACHMENT_COUNT_MISMATCH" for i in rep["issues"]))

    # ------------------------------------------------------------------
    # 4. CLI Entrypoints & Exit Codes
    # ------------------------------------------------------------------
    def test_cli_mail2mail_validate_exit_codes_and_json_output(self):
        main_script = os.path.join(self.repo_root, "mail2mail.py")
        valid_mbox = os.path.join(self.samples_dir, "mbox", "sample_mailbox.mbox")

        # Valid target -> exit 0 + valid JSON
        proc_ok = subprocess.run(
            [sys.executable, main_script, "validate", valid_mbox, "--expected-format", "mbox", "--json"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
        payload = json.loads(proc_ok.stdout)
        self.assertTrue(payload["valid"])
        self.assertEqual(payload["detected_format"], "MBOX")

        # Format mismatch -> exit 1
        proc_fail = subprocess.run(
            [sys.executable, main_script, "validate", valid_mbox, "--expected-format", "pst"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_fail.returncode, 1)
        self.assertIn("FORMAT_MISMATCH", proc_fail.stdout)

        # Non-existent path -> exit 2
        proc_missing = subprocess.run(
            [sys.executable, main_script, "validate", os.path.join(self.samples_dir, "does_not_exist.mbox")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_missing.returncode, 2)


if __name__ == "__main__":
    unittest.main()
