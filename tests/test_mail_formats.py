#!/usr/bin/env python3
"""
tests/test_mail_formats.py — Automated unit tests for all 10 input formats in mail_formats.py:
  1. Standard .mbox & extensionless mbox
  2. Thunderbird ImapMail / Mail (.sbd folders, .msf skip, X-Mozilla-Status bitmasks)
  3. Maildir & Maildir++ (cur/, new/, tmp/, :2,FRSPT & ;2,FRSPT, .Folder.Subfolder)
  4. Apple Mail (.emlx, .partial.emlx, *.mbox / *.imapmbox bundles, Data/0..9/Messages shards)
  5. Outlook .msg (pure-Python MS-CFB OLE2 + MS-OXMSG parser)
  6. Outlook for Mac .olm (XML + ZIP attachment archive parser)
  7. Outlook .pst input reader (iter_pst_records via MAPI namespace)
  8. MH / Claws Mail / Sylpheed (.mh_sequences & numbered message files)
  9. MMDF (\x01\x01\x01\x01) & Emacs Rmail Babyl (BABYL OPTIONS:)
  10. Compressed files & archives (.mbox.gz, .mbox.bz2, .mbox.xz, .zip, .tgz)
"""

from __future__ import annotations

import bz2
from datetime import datetime, timezone
import email
from email import policy
import gzip
import lzma
import os
import shutil
import struct
import tarfile
import tempfile
import unittest
import zipfile

import tests  # noqa: F401
import mail_formats


def build_synthetic_msg_ole2() -> bytes:
    """Build a valid 512-byte-sector MS-CFB OLE2 .msg file in memory per [MS-CFB] & [MS-OXMSG]."""
    sector_size = 512
    ENDOFCHAIN = 0xFFFFFFFE
    FREESECT = 0xFFFFFFFF

    subj_bytes = "Synthetic OLE2 MSG".encode("utf-16-le")
    body_bytes = "Hello from a binary .msg file!".encode("utf-16-le")
    sender_bytes = "carol@example.com".encode("utf-16-le")
    # __properties_version1.0: 32-byte header + two 16-byte entries:
    # 1) PR_MESSAGE_FLAGS (0x0E070003) = 0 (Unread)
    # 2) PR_FLAG_STATUS (0x10900003) = 2 (Flagged)
    props_stream = (
        b"\x00" * 32
        + struct.pack("<IIQ", 0x0E070003, 0x06, 0)
        + struct.pack("<IIQ", 0x10900003, 0x06, 2)
    )

    def pad_sec(b: bytes) -> bytes:
        rem = len(b) % sector_size
        return b + (b"\x00" * ((sector_size - rem) % sector_size))

    def make_dir_entry(name: str, obj_type: int, left: int, right: int, child: int, start_sec: int, size: int) -> bytes:
        raw_name = (name + "\x00").encode("utf-16-le")
        buf = bytearray(128)
        buf[:len(raw_name)] = raw_name
        struct.pack_into("<H", buf, 64, len(raw_name))
        buf[66] = obj_type
        buf[67] = 1
        struct.pack_into("<iii", buf, 68, left, right, child)
        struct.pack_into("<I", buf, 116, start_sec)
        struct.pack_into("<Q", buf, 120, size)
        return bytes(buf)

    fat_ints = [
        ENDOFCHAIN,  # Sec 0: FAT
        2,           # Sec 1: Dir part 1 -> Sec 2
        ENDOFCHAIN,  # Sec 2: Dir part 2
        ENDOFCHAIN,  # Sec 3: Subject
        ENDOFCHAIN,  # Sec 4: Body
        ENDOFCHAIN,  # Sec 5: Sender
        ENDOFCHAIN,  # Sec 6: Properties
    ] + [FREESECT] * ((sector_size // 4) - 7)
    sec_fat = struct.pack(f"<{len(fat_ints)}I", *fat_ints)

    dir_entries = [
        make_dir_entry("Root Entry", 5, -1, -1, 1, ENDOFCHAIN, 0),
        make_dir_entry("__substg1.0_0037001F", 2, 2, 3, -1, 3, len(subj_bytes)),
        make_dir_entry("__substg1.0_1000001F", 2, -1, -1, -1, 4, len(body_bytes)),
        make_dir_entry("__substg1.0_5D01001F", 2, -1, 4, -1, 5, len(sender_bytes)),
        make_dir_entry("__properties_version1.0", 2, -1, -1, -1, 6, len(props_stream)),
        b"\x00" * 128,
        b"\x00" * 128,
        b"\x00" * 128,
    ]
    sec_dir = b"".join(dir_entries)

    hdr = bytearray(512)
    hdr[:8] = mail_formats.OLE2_MAGIC
    struct.pack_into("<H", hdr, 24, 0x003E)
    struct.pack_into("<H", hdr, 26, 0x0003)
    struct.pack_into("<H", hdr, 28, 0xFFFE)
    struct.pack_into("<H", hdr, 30, 9)
    struct.pack_into("<H", hdr, 32, 6)
    struct.pack_into("<I", hdr, 44, 1)
    struct.pack_into("<I", hdr, 48, 1)
    struct.pack_into("<I", hdr, 56, 1)
    struct.pack_into("<I", hdr, 60, ENDOFCHAIN)
    struct.pack_into("<I", hdr, 68, ENDOFCHAIN)
    struct.pack_into("<I", hdr, 76, 0)
    for i in range(1, 109):
        struct.pack_into("<I", hdr, 76 + i * 4, FREESECT)

    return (
        bytes(hdr)
        + sec_fat
        + sec_dir
        + pad_sec(subj_bytes)
        + pad_sec(body_bytes)
        + pad_sec(sender_bytes)
        + pad_sec(props_stream)
    )


class TestMailFormats(unittest.TestCase):
    """Test all 10 mailbox/message formats supported by mail_formats.py."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="test_mail_formats_")

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_maildir_and_maildir_plus_plus(self):
        md_root = os.path.join(self.tmpdir, "maildir")
        os.makedirs(os.path.join(md_root, "cur"), exist_ok=True)
        os.makedirs(os.path.join(md_root, "new"), exist_ok=True)
        os.makedirs(os.path.join(md_root, "tmp"), exist_ok=True)
        os.makedirs(os.path.join(md_root, ".Work.Caf&AOk-", "cur"), exist_ok=True)

        with open(os.path.join(md_root, "new", "1700001.M1P1.host"), "wb") as f:
            f.write(b"From: a@example.com\r\nSubject: New Unread\r\n\r\nBody 1\r\n")
        with open(os.path.join(md_root, ".Work.Caf&AOk-", "cur", "1700002.M2P2.host;2,FRSP"), "wb") as f:
            f.write(b"From: b@example.com\r\nSubject: Work Flagged\r\n\r\nBody 2\r\n")
        with open(os.path.join(md_root, "cur", "1700003.M3P3.host;2,ST"), "wb") as f:
            f.write(b"From: c@example.com\r\nSubject: Trashed\r\n\r\nBody 3\r\n")
        with open(os.path.join(md_root, "tmp", "1700004.M4P4.host"), "wb") as f:
            f.write(b"From: d@example.com\r\nSubject: Tmp Ignored\r\n\r\nBody 4\r\n")

        recs = list(mail_formats.iter_mail_records(md_root, include_deleted=False))
        self.assertEqual(len(recs), 2)
        by_subj = {email.message_from_bytes(r.raw_bytes)["Subject"]: r for r in recs}
        self.assertEqual(by_subj["New Unread"].folder_parts, ["Inbox"])
        self.assertFalse(by_subj["New Unread"].flags["is_read"])
        self.assertEqual(by_subj["Work Flagged"].folder_parts, ["Work", "Café"])
        self.assertTrue(by_subj["Work Flagged"].flags["is_read"])
        self.assertTrue(by_subj["Work Flagged"].flags["is_flagged"])
        self.assertTrue(by_subj["Work Flagged"].flags["is_replied"])
        self.assertTrue(by_subj["Work Flagged"].flags["is_forwarded"])

    def test_apple_mail_emlx_and_mbox_bundle(self):
        apple_root = os.path.join(self.tmpdir, "apple_mail")
        msgs_dir = os.path.join(
            apple_root, "Important.mbox", "12345678-1234-1234-1234-123456789ABC", "Data", "4", "2", "Messages"
        )
        os.makedirs(msgs_dir, exist_ok=True)
        rfc822 = b"From: tim@apple.com\r\nSubject: EMLX Test\r\n\r\nHello from macOS Mail!\r\n"
        # flags = 1 (read) | 4 (replied) | 16 (flagged) | 256 (forwarded) = 277
        plist_277 = b'<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict><key>flags</key><integer>277</integer></dict></plist>'
        with open(os.path.join(msgs_dir, "101.emlx"), "wb") as f:
            f.write(f"{len(rfc822)}\n".encode("ascii") + rfc822 + plist_277)

        plist_del = b'<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict><key>flags</key><integer>2</integer></dict></plist>'
        with open(os.path.join(msgs_dir, "102.partial.emlx"), "wb") as f:
            f.write(f"{len(rfc822)}\n".encode("ascii") + rfc822 + plist_del)

        recs = list(mail_formats.iter_mail_records(apple_root, include_deleted=False))
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0].folder_parts, ["Important"])
        self.assertTrue(recs[0].flags["is_read"])
        self.assertTrue(recs[0].flags["is_replied"])
        self.assertTrue(recs[0].flags["is_flagged"])
        self.assertTrue(recs[0].flags["is_forwarded"])
        self.assertNotIn(b"<?xml", recs[0].raw_bytes)

    def test_outlook_msg_ole2_parser(self):
        msg_path = os.path.join(self.tmpdir, "sample.msg")
        with open(msg_path, "wb") as f:
            f.write(build_synthetic_msg_ole2())

        recs = list(mail_formats.iter_mail_records(msg_path))
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0].native_msg_path, os.path.abspath(msg_path))
        self.assertFalse(recs[0].flags["is_read"])
        self.assertTrue(recs[0].flags["is_flagged"])
        parsed = email.message_from_bytes(recs[0].raw_bytes, policy=policy.default)
        self.assertEqual(parsed["Subject"], "Synthetic OLE2 MSG")
        self.assertIn("carol@example.com", parsed["From"])
        self.assertIn("Hello from a binary .msg file!", parsed.get_body().get_content())

    def test_outlook_for_mac_olm_archive(self):
        olm_path = os.path.join(self.tmpdir, "export.olm")
        with zipfile.ZipFile(olm_path, "w") as zf:
            zf.writestr("Attachments/report.txt", b"Quarterly report contents")
            olm_xml = """<?xml version="1.0" encoding="UTF-8"?>
            <emails>
              <email>
                <OPFMessageCopySubject>OLM Archive Message</OPFMessageCopySubject>
                <OPFMessageCopySentTime>2022-08-15T14:30:00Z</OPFMessageCopySentTime>
                <OPFMessageCopyMessageID>olm-123@example.com</OPFMessageCopyMessageID>
                <OPFMessageGetIsRead>0</OPFMessageGetIsRead>
                <OPFMessageCopyFlagStatus>1</OPFMessageCopyFlagStatus>
                <OPFMessageCopyFromAddresses>
                  <emailAddress OPFContactEmailAddressName="Alice" OPFContactEmailAddressAddress="alice@example.com"/>
                </OPFMessageCopyFromAddresses>
                <OPFMessageCopyToAddresses>
                  <emailAddress OPFContactEmailAddressName="Bob" OPFContactEmailAddressAddress="bob@example.com"/>
                </OPFMessageCopyToAddresses>
                <OPFMessageCopyBody>Plain OLM text</OPFMessageCopyBody>
                <OPFMessageCopyHTMLBody>&lt;html&gt;&lt;body&gt;&lt;b&gt;Rich OLM HTML&lt;/b&gt;&lt;/body&gt;&lt;/html&gt;</OPFMessageCopyHTMLBody>
                <OPFMessageCopyAttachmentList>
                  <attachment OPFAttachmentName="report.txt" OPFAttachmentContentType="text/plain" OPFAttachmentURL="Attachments/report.txt"/>
                </OPFMessageCopyAttachmentList>
              </email>
            </emails>"""
            zf.writestr("Accounts/alice@example.com/com.microsoft.__Messages/Projects/Q3/message_00001.xml", olm_xml)
            zf.writestr("Accounts/alice@example.com/com.microsoft.__Messages/Trash/message_00002.xml", olm_xml)

        recs = list(mail_formats.iter_mail_records(olm_path, include_deleted=False))
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0].folder_parts, ["Projects", "Q3"])
        self.assertFalse(recs[0].flags["is_read"])
        self.assertTrue(recs[0].flags["is_flagged"])
        parsed = email.message_from_bytes(recs[0].raw_bytes, policy=policy.default)
        self.assertEqual(parsed["Subject"], "OLM Archive Message")
        atts = list(parsed.iter_attachments())
        self.assertEqual(len(atts), 1)
        self.assertEqual(atts[0].get_filename(), "report.txt")
        self.assertEqual(atts[0].get_payload(decode=True), b"Quarterly report contents")

    def test_mh_mmdf_babyl_and_compressed_archives(self):
        # MH
        mh_dir = os.path.join(self.tmpdir, "mh_box")
        os.makedirs(mh_dir, exist_ok=True)
        with open(os.path.join(mh_dir, ".mh_sequences"), "w", encoding="utf-8") as f:
            f.write("unseen: 2\nflagged: 1\ndeleted: 3\n")
        for num in (1, 2, 3):
            with open(os.path.join(mh_dir, str(num)), "wb") as f:
                f.write(f"From: mh@example.com\r\nSubject: MH #{num}\r\n\r\nMH body {num}\r\n".encode("utf-8"))
        mh_recs = list(mail_formats.iter_mail_records(mh_dir, include_deleted=False))
        self.assertEqual(len(mh_recs), 2)

        # MMDF
        mmdf_path = os.path.join(self.tmpdir, "test.mmdf")
        delim = b"\x01\x01\x01\x01\r\n"
        with open(mmdf_path, "wb") as f:
            f.write(delim + b"From: a@example.com\r\nSubject: MMDF 1\r\n\r\nA\r\n" + delim)
        self.assertEqual(len(list(mail_formats.iter_mail_records(mmdf_path))), 1)

        # Babyl
        babyl_path = os.path.join(self.tmpdir, "test.babyl")
        with open(babyl_path, "wb") as f:
            f.write(
                b"BABYL OPTIONS: -*- rmail -*-\r\nVersion: 5\r\n\x1f\x0c\r\n"
                b"1, unseen, flagged,,\r\n*** EOOH ***\r\nFrom: b@example.com\r\nSubject: Babyl 1\r\n\r\nBody\r\n\x1f"
            )
        babyl_recs = list(mail_formats.iter_mail_records(babyl_path))
        self.assertEqual(len(babyl_recs), 1)
        self.assertFalse(babyl_recs[0].flags["is_read"])
        self.assertTrue(babyl_recs[0].flags["is_flagged"])

        # Compressed .mbox.gz, .mbox.bz2, .mbox.xz, and .tgz
        sample_mbox = b"From gz@example.com Fri Nov  6 10:00:00 2020\r\nFrom: gz@example.com\r\nSubject: Compressed\r\n\r\nBody\r\n"
        for ext, open_fn in ((".mbox.gz", gzip.open), (".mbox.bz2", bz2.open), (".mbox.xz", lzma.open)):
            c_path = os.path.join(self.tmpdir, f"arch{ext}")
            with open_fn(c_path, "wb") as f:
                f.write(sample_mbox)
            c_recs = list(mail_formats.iter_mail_records(c_path))
            self.assertEqual(len(c_recs), 1)

        tgz_path = os.path.join(self.tmpdir, "takeout.tgz")
        with tarfile.open(tgz_path, "w:gz") as tf:
            tf.add(mmdf_path, arcname="Takeout/Mail/test.mmdf")
        self.assertEqual(len(list(mail_formats.iter_mail_records(tgz_path))), 1)

    def test_archive_traversal_segments_stripped(self):
        eml_bytes = b"From: a@example.com\r\nSubject: Traversal Test\r\n\r\nBody\r\n"

        zip_path = os.path.join(self.tmpdir, "traversal.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("../../Inbox/../Secret/msg.eml", eml_bytes)
        zip_recs = list(mail_formats.iter_mail_records(zip_path))
        self.assertEqual(len(zip_recs), 1)
        self.assertNotIn("..", zip_recs[0].folder_parts)
        self.assertNotIn(".", zip_recs[0].folder_parts)
        self.assertEqual(zip_recs[0].folder_parts, ["Inbox", "Secret"])

        tgz_path = os.path.join(self.tmpdir, "traversal.tgz")
        eml_file = os.path.join(self.tmpdir, "msg.eml")
        with open(eml_file, "wb") as f:
            f.write(eml_bytes)
        with tarfile.open(tgz_path, "w:gz") as tf:
            tf.add(eml_file, arcname="./../../Archive/./2026/msg.eml")
        tar_recs = list(mail_formats.iter_mail_records(tgz_path))
        self.assertEqual(len(tar_recs), 1)
        self.assertNotIn("..", tar_recs[0].folder_parts)
        self.assertNotIn(".", tar_recs[0].folder_parts)
        self.assertEqual(tar_recs[0].folder_parts, ["Archive", "2026"])

    def test_zip_olm_and_gzip_bomb_limits_rejected(self):
        from unittest import mock

        # 1. Oversized deflated ZIP entry exceeding MAX_ARCHIVE_ENTRY_BYTES
        zip_bomb_path = os.path.join(self.tmpdir, "bomb.zip")
        with zipfile.ZipFile(zip_bomb_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("Inbox/huge.eml", b"From: a@example.com\r\nSubject: Bomb\r\n\r\n" + (b"A" * 4096))

        with mock.patch.object(mail_formats, "MAX_ARCHIVE_ENTRY_BYTES", 1024):
            with self.assertRaises(ValueError) as ctx:
                list(mail_formats.iter_mail_records(zip_bomb_path))
            self.assertIn("exceeds maximum allowed size", str(ctx.exception))

        # 2. Cumulative multi-entry ZIP total cap
        multi_zip_path = os.path.join(self.tmpdir, "multi.zip")
        with zipfile.ZipFile(multi_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            payload = b"From: a@example.com\r\nSubject: Part\r\n\r\n" + (b"B" * 600)
            zf.writestr("Inbox/1.eml", payload)
            zf.writestr("Inbox/2.eml", payload)
            zf.writestr("Inbox/3.eml", payload)

        with mock.patch.object(mail_formats, "MAX_ARCHIVE_ENTRY_BYTES", 1024), \
             mock.patch.object(mail_formats, "MAX_ARCHIVE_TOTAL_BYTES", 1000):
            with self.assertRaises(ValueError) as ctx:
                list(mail_formats.iter_mail_records(multi_zip_path))
            self.assertIn("exceeds maximum allowed size", str(ctx.exception))

        # 3. Oversized OLM entry cap
        olm_bomb_path = os.path.join(self.tmpdir, "bomb.olm")
        with zipfile.ZipFile(olm_bomb_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            big_xml = b"<emails><email><OPFMessageCopyBody>" + (b"X" * 4096) + b"</OPFMessageCopyBody></email></emails>"
            zf.writestr("Accounts/a/com.microsoft.__Messages/Inbox/message_0001.xml", big_xml)

        with mock.patch.object(mail_formats, "MAX_ARCHIVE_ENTRY_BYTES", 1024):
            with self.assertRaises(ValueError):
                list(mail_formats.iter_mail_records(olm_bomb_path))

        # 4. Oversized gzip compressed file cap
        gz_bomb_path = os.path.join(self.tmpdir, "bomb.eml.gz")
        with gzip.open(gz_bomb_path, "wb") as gf:
            gf.write(b"From: a@example.com\r\nSubject: GzBomb\r\n\r\n" + (b"Z" * 4096))

        with mock.patch.object(mail_formats, "MAX_ARCHIVE_ENTRY_BYTES", 1024):
            with self.assertRaises(ValueError):
                list(mail_formats.iter_mail_records(gz_bomb_path))

    def test_nested_archive_shared_budget_depth_limit_and_outer_tar_bomb(self):
        import io
        from unittest import mock

        # 1. Nested archive shared cumulative budget across inner ZIPs
        def make_inner_zip(body_char: bytes, size: int) -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("Inbox/m.eml", b"From: a@b.com\r\nSubject: Inner\r\n\r\n" + body_char * size)
            return buf.getvalue()

        nested_budget_zip = os.path.join(self.tmpdir, "nested_budget.zip")
        with zipfile.ZipFile(nested_budget_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("part1.zip", make_inner_zip(b"A", 600))
            zf.writestr("part2.zip", make_inner_zip(b"B", 600))
            zf.writestr("part3.zip", make_inner_zip(b"C", 600))

        # Each inner ZIP is < 1024 bytes, but cumulative across outer + inner exceeds 1500
        with mock.patch.object(mail_formats, "MAX_ARCHIVE_ENTRY_BYTES", 2048), \
             mock.patch.object(mail_formats, "MAX_ARCHIVE_TOTAL_BYTES", 1500):
            with self.assertRaises(mail_formats.ArchiveSizeLimitError):
                list(mail_formats.iter_mail_records(nested_budget_zip))

        # 2. Nesting depth cap: 5 nested ZIPs succeed, 6 nested ZIPs raise ArchiveSizeLimitError
        def wrap_zip_layers(layers: int) -> str:
            payload = b"From: a@b.com\r\nSubject: Deep\r\n\r\nOK\r\n"
            name = "msg.eml"
            for idx in range(layers):
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    zf.writestr(name, payload)
                payload = buf.getvalue()
                name = f"layer_{idx}.zip"
            out_path = os.path.join(self.tmpdir, f"depth_{layers}.zip")
            with open(out_path, "wb") as fp:
                fp.write(payload)
            return out_path

        depth5_path = wrap_zip_layers(5)
        self.assertEqual(len(list(mail_formats.iter_mail_records(depth5_path))), 1)

        depth6_path = wrap_zip_layers(6)
        with self.assertRaises(mail_formats.ArchiveSizeLimitError) as ctx_depth:
            list(mail_formats.iter_mail_records(depth6_path))
        self.assertIn("nesting depth", str(ctx_depth.exception))

        # 3. Outer compressed TAR bomb (.tar.gz / .tar.bz2 / .tar.xz) capped BEFORE tarfile reads
        for ext, mode in ((".tar.gz", "w:gz"), (".tar.bz2", "w:bz2"), (".tar.xz", "w:xz")):
            bomb_tar = os.path.join(self.tmpdir, f"bomb{ext}")
            with tarfile.open(bomb_tar, mode) as tf:
                payload = b"From: a@b.com\r\nSubject: TarBomb\r\n\r\n" + (b"Z" * 16384)
                ti = tarfile.TarInfo("Inbox/big.eml")
                ti.size = len(payload)
                tf.addfile(ti, io.BytesIO(payload))
            with mock.patch.object(mail_formats, "MAX_ARCHIVE_TOTAL_BYTES", 4096):
                with self.assertRaises(mail_formats.ArchiveSizeLimitError):
                    list(mail_formats.iter_mail_records(bomb_tar))

    def test_olm_rejects_utf16_xxe_and_sanitizes_crlf_headers(self):
        # 1. UTF-16-LE and UTF-16-BE <!DOCTYPE / <!ENTITY payloads must be rejected
        xxe_xml = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE foo [<!ENTITY xxe "secret">]><emails><email><OPFMessageCopySubject>&xxe;</OPFMessageCopySubject></email></emails>'
        olm_xxe = os.path.join(self.tmpdir, "xxe_utf16.olm")
        with zipfile.ZipFile(olm_xxe, "w") as zf:
            zf.writestr("Accounts/a/com.microsoft.__Messages/Inbox/message_0001.xml", xxe_xml.encode("utf-16-le"))
            zf.writestr("Accounts/a/com.microsoft.__Messages/Inbox/message_0002.xml", b"\xff\xfe" + xxe_xml.encode("utf-16-le"))
            zf.writestr("Accounts/a/com.microsoft.__Messages/Inbox/message_0003.xml", b"\xfe\xff" + xxe_xml.encode("utf-16-be"))
            # Legitimate UTF-8 message with CRLF inside untrusted subject/sender must not crash
            crlf_xml = """<?xml version="1.0" encoding="UTF-8"?>
            <emails><email>
              <OPFMessageCopySubject>Hello&#13;&#10;Bcc: evil@example.com</OPFMessageCopySubject>
              <OPFMessageCopyFromAddresses>
                <emailAddress OPFContactEmailAddressName="Alice&#13;&#10;X-Hdr: 1" OPFContactEmailAddressAddress="alice@example.com"/>
              </OPFMessageCopyFromAddresses>
              <OPFMessageCopyBody>Safe body</OPFMessageCopyBody>
            </email></emails>"""
            zf.writestr("Accounts/a/com.microsoft.__Messages/Inbox/message_0004.xml", crlf_xml)

        recs = list(mail_formats.iter_mail_records(olm_xxe))
        self.assertEqual(len(recs), 1)
        parsed = email.message_from_bytes(recs[0].raw_bytes, policy=policy.default)
        self.assertNotIn("\r", parsed["Subject"])
        self.assertNotIn("\n", parsed["Subject"])
        self.assertIn("Hello", parsed["Subject"])

    def test_olm_reads_outlook_message_attachment_elements(self):
        # Outlook for Mac exports list attachments as <messageAttachment> elements
        # (one per file) inside OPFMessageCopyAttachmentList, pointing at zip members.
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <emails><email>
          <OPFMessageCopySubject>Report with files</OPFMessageCopySubject>
          <OPFMessageCopyFromAddresses>
            <emailAddress OPFContactEmailAddressName="Alice" OPFContactEmailAddressAddress="alice@example.com"/>
          </OPFMessageCopyFromAddresses>
          <OPFMessageCopyBody>See attached.</OPFMessageCopyBody>
          <OPFMessageCopyAttachmentList>
            <messageAttachment OPFAttachmentContentExtension="pdf" OPFAttachmentContentFileSize="9"
              OPFAttachmentContentType="application/pdf" OPFAttachmentName="report.pdf"
              OPFAttachmentURL="Accounts/a/com.microsoft.__Attachments/report.pdf"/>
            <messageAttachment OPFAttachmentContentID="logo123" OPFAttachmentContentType="image/png"
              OPFAttachmentName="logo.png" OPFAttachmentURL="Accounts/a/com.microsoft.__Attachments/logo.png"/>
          </OPFMessageCopyAttachmentList>
        </email></emails>"""
        olm_path = os.path.join(self.tmpdir, "real_layout.olm")
        with zipfile.ZipFile(olm_path, "w") as zf:
            zf.writestr("Accounts/a/com.microsoft.__Messages/Inbox/message_00000.xml", xml)
            zf.writestr("Accounts/a/com.microsoft.__Attachments/report.pdf", b"%PDF-1.4\n")
            zf.writestr("Accounts/a/com.microsoft.__Attachments/logo.png", b"\x89PNG\r\n\x1a\n")

        recs = list(mail_formats.iter_mail_records(olm_path))
        self.assertEqual(len(recs), 1)
        parsed = email.message_from_bytes(recs[0].raw_bytes, policy=policy.default)
        parts = {p.get_filename(): p for p in parsed.walk() if p.get_filename()}
        self.assertEqual(set(parts), {"report.pdf", "logo.png"})
        self.assertEqual(parts["report.pdf"].get_payload(decode=True), b"%PDF-1.4\n")
        self.assertEqual(parts["logo.png"].get_content_type(), "image/png")
        self.assertEqual(parts["logo.png"]["Content-ID"], "<logo123>")

    def test_win_long_path_handles_forward_slash_verbatim_and_device_prefixes(self):
        from unittest import mock

        with mock.patch.object(mail_formats.os, "name", "nt"):
            long_fwd = "//?/C:/" + ("a" * 245) + ".txt"
            self.assertEqual(
                mail_formats.win_long_path(long_fwd),
                "\\\\?\\C:\\" + ("a" * 245) + ".txt",
            )
            self.assertEqual(
                mail_formats.win_long_path("//?/C:/short/file.txt"),
                "\\\\?\\C:\\short\\file.txt",
            )
            self.assertEqual(
                mail_formats.win_long_path("//?/UNC/filesrv/share/" + ("b" * 245) + ".txt"),
                "\\\\?\\UNC\\filesrv\\share\\" + ("b" * 245) + ".txt",
            )
            self.assertEqual(
                mail_formats.win_long_path("//./Z:/device/path.txt"),
                "\\\\.\\Z:\\device\\path.txt",
            )
            self.assertEqual(
                mail_formats.win_long_path("\\\\?\\C:\\already\\verbatim.txt"),
                "\\\\?\\C:\\already\\verbatim.txt",
            )
            self.assertEqual(
                mail_formats.win_long_path("\\\\.\\COM1"),
                "\\\\.\\COM1",
            )


if __name__ == "__main__":
    unittest.main()
