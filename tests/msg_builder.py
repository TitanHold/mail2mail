"""
tests/msg_builder.py — Minimal MS-CFB / MS-OXMSG writer for test fixtures.

Builds Outlook .msg files with nested storages (recipients, attachments and
embedded messages) so the pure-Python reader in mail_formats can be exercised
against the layouts Outlook produces. Every stream is stored in regular sectors
(no mini stream), which the reader supports.
"""

from __future__ import annotations

import struct
from typing import Dict, List, Optional, Tuple, Union

import mail_formats

SECTOR = 512
ENDOFCHAIN = 0xFFFFFFFE
FREESECT = 0xFFFFFFFF
FATSECT = 0xFFFFFFFD

# Property-stream header sizes from [MS-OXMSG] 2.4.1.
HDR_TOP_LEVEL = 32
HDR_EMBEDDED = 24
HDR_RECIP_OR_ATTACH = 8

Tree = Dict[str, Union[bytes, "Tree"]]


def props_stream(header_size: int, fixed: List[Tuple[int, int]]) -> bytes:
    """Build a __properties_version1.0 stream: header + 16-byte fixed-property entries."""
    out = bytearray(header_size)
    for tag, value in fixed:
        out += struct.pack("<IIQ", tag, 0x06, value)
    return bytes(out)


def str_prop(prop_id: int, value: str) -> Tuple[str, bytes]:
    """A PT_UNICODE (001F) property stream entry."""
    return f"__substg1.0_{prop_id:04X}001F", value.encode("utf-16-le")


def bin_prop(prop_id: int, value: bytes) -> Tuple[str, bytes]:
    """A PT_BINARY (0102) property stream entry."""
    return f"__substg1.0_{prop_id:04X}0102", value


def recipient(name: str, addr: str, rtype: int) -> Tree:
    """Recipient storage. rtype: 1=To, 2=Cc, 3=Bcc. PR_RECIPIENT_TYPE is the first entry."""
    return dict([
        ("__properties_version1.0", props_stream(HDR_RECIP_OR_ATTACH, [(0x0C150003, rtype), (0x0FFE0003, 6)])),
        str_prop(0x3001, name),
        str_prop(0x39FE, addr),
    ])


def file_attachment(name: str, data: bytes, mime: Optional[str] = None) -> Tree:
    tree: Tree = dict([
        ("__properties_version1.0", props_stream(HDR_RECIP_OR_ATTACH, [(0x37050003, 1)])),
        str_prop(0x3707, name),
        bin_prop(0x3701, data),
    ])
    if mime:
        tree.update([str_prop(0x370E, mime)])
    return tree


def message(
    subject: str,
    body: str,
    sender: str = "alice@example.com",
    recipients: Optional[List[Tree]] = None,
    attachments: Optional[List[Tree]] = None,
    extra_str_props: Optional[Dict[int, str]] = None,
    embedded: bool = False,
) -> Tree:
    """Message storage (top-level when embedded=False, else an embedded message object)."""
    recipients = recipients or []
    attachments = attachments or []
    hdr = HDR_EMBEDDED if embedded else HDR_TOP_LEVEL
    header = bytearray(hdr)
    if hdr >= 24:
        struct.pack_into("<IIII", header, 8, len(recipients), len(attachments), len(recipients), len(attachments))
    fixed = bytes(header) + b"".join(
        struct.pack("<IIQ", tag, 0x06, val) for tag, val in [(0x0E070003, 1)]
    )
    tree: Tree = dict([
        ("__properties_version1.0", fixed),
        str_prop(0x0037, subject),
        str_prop(0x1000, body),
        str_prop(0x5D01, sender),
    ])
    for prop_id, value in (extra_str_props or {}).items():
        tree.update([str_prop(prop_id, value)])
    for i, r in enumerate(recipients):
        tree[f"__recip_version1.0_#{i:08X}"] = r
    for i, a in enumerate(attachments):
        tree[f"__attach_version1.0_#{i:08X}"] = a
    return tree


def embedded_message_attachment(name: str, inner: Tree) -> Tree:
    """Attachment whose PR_ATTACH_DATA_OBJ (3701000D) is an embedded message storage."""
    return {
        "__properties_version1.0": props_stream(HDR_RECIP_OR_ATTACH, [(0x37050003, 5)]),
        str_prop(0x3001, name)[0]: str_prop(0x3001, name)[1],
        "__substg1.0_3701000D": inner,
    }


def build_cfb(root: Tree) -> bytes:
    """Serialise a nested {name: bytes | dict} tree into an MS-CFB (v3, 512-byte sector) file."""
    entries: List[bytearray] = []
    payloads: List[Tuple[int, bytes]] = []  # (entry index, stream bytes)

    def new_entry(name: str, obj_type: int) -> int:
        raw_name = (name + "\x00").encode("utf-16-le")
        if len(raw_name) > 64:
            raise ValueError(f"CFB entry name too long: {name}")
        buf = bytearray(128)
        buf[: len(raw_name)] = raw_name
        struct.pack_into("<H", buf, 64, len(raw_name))
        buf[66] = obj_type
        buf[67] = 1  # black
        struct.pack_into("<iii", buf, 68, -1, -1, -1)
        struct.pack_into("<I", buf, 116, ENDOFCHAIN)
        entries.append(buf)
        return len(entries) - 1

    def add_children(parent_idx: int, tree: Tree) -> None:
        prev = -1
        for name, value in tree.items():
            if isinstance(value, dict):
                idx = new_entry(name, 1)
                add_children(idx, value)
            else:
                idx = new_entry(name, 2)
                payloads.append((idx, value))
            if prev == -1:
                struct.pack_into("<i", entries[parent_idx], 76, idx)  # child
            else:
                struct.pack_into("<i", entries[prev], 72, idx)  # right sibling
            prev = idx

    root_idx = new_entry("Root Entry", 5)
    add_children(root_idx, root)
    while len(entries) % (SECTOR // 128):
        entries.append(bytearray(128))

    dir_bytes = b"".join(entries)
    dir_secs = len(dir_bytes) // SECTOR
    stream_secs = [(len(p) + SECTOR - 1) // SECTOR for _, p in payloads]
    data_secs = dir_secs + sum(stream_secs)

    fat_secs = 1
    while fat_secs * (SECTOR // 4) < fat_secs + data_secs:
        fat_secs += 1
    if fat_secs > 109:
        raise ValueError("fixture too large for header DIFAT")

    fat = [FATSECT] * fat_secs
    first_dir = len(fat)
    for i in range(dir_secs):
        fat.append(first_dir + i + 1 if i < dir_secs - 1 else ENDOFCHAIN)
    body = bytearray(dir_bytes)
    for (idx, payload), n in zip(payloads, stream_secs):
        start = len(fat)
        for i in range(n):
            fat.append(start + i + 1 if i < n - 1 else ENDOFCHAIN)
        struct.pack_into("<I", body, idx * 128 + 116, start if n else ENDOFCHAIN)
        struct.pack_into("<Q", body, idx * 128 + 120, len(payload))
        body += payload + b"\x00" * (n * SECTOR - len(payload))
    fat += [FREESECT] * (fat_secs * (SECTOR // 4) - len(fat))

    hdr = bytearray(512)
    hdr[:8] = mail_formats.OLE2_MAGIC
    struct.pack_into("<HHHHH", hdr, 24, 0x003E, 0x0003, 0xFFFE, 9, 6)
    struct.pack_into("<I", hdr, 44, fat_secs)
    struct.pack_into("<I", hdr, 48, first_dir)
    struct.pack_into("<I", hdr, 56, 4096)
    struct.pack_into("<I", hdr, 60, ENDOFCHAIN)
    struct.pack_into("<I", hdr, 68, ENDOFCHAIN)
    for i in range(109):
        struct.pack_into("<I", hdr, 76 + i * 4, i if i < fat_secs else FREESECT)

    return bytes(hdr) + struct.pack(f"<{len(fat)}I", *fat) + bytes(body)
