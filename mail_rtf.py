#!/usr/bin/env python3
"""
mail_rtf.py — Outlook compressed RTF bodies (PR_RTF_COMPRESSED).

  * decompress_rtf():  [MS-OXRTFCP] LZFu / MELA decompression.
  * rtf_to_body():     [MS-OXRTFEX] de-encapsulation of the original HTML from
                       \\fromhtml1 RTF, or a plain-text rendering of ordinary RTF.

Pure Python, no dependencies. Both functions are defensive: malformed input
yields b"" / ("", "") rather than raising.
"""

from __future__ import annotations

import codecs
import re
import struct
from typing import List, Optional, Tuple

__all__ = ["decompress_rtf", "rtf_to_body", "compute_rtf_crc"]

# Dictionary pre-load from [MS-OXRTFCP] 2.1.3.1.1 (207 bytes).
_RTF_PREBUF = (
    b"{\\rtf1\\ansi\\mac\\deff0\\deftab720{\\fonttbl;}{\\f0\\fnil \\froman \\fswiss "
    b"\\fmodern \\fscript \\fdecor MS Sans SerifSymbolArialTimes New RomanCourier"
    b"{\\colortbl\\red0\\green0\\blue0\r\n\\par \\pard\\plain\\f0\\fs20\\b\\i\\u\\tab\\tx"
)
assert len(_RTF_PREBUF) == 207

_COMPRESSED = 0x75465A4C  # "LZFu"
_UNCOMPRESSED = 0x414C454D  # "MELA"
_MAX_RTF_BYTES = 64 * 1024 * 1024

_CRC_TABLE: List[int] = []
for _n in range(256):
    _c = _n
    for _ in range(8):
        _c = (_c >> 1) ^ 0xEDB88320 if _c & 1 else _c >> 1
    _CRC_TABLE.append(_c)


def compute_rtf_crc(data: bytes) -> int:
    """CRC-32 as defined in [MS-OXRTFCP] 2.1.3.2 (initial value 0, no final XOR)."""
    crc = 0
    for b in data:
        crc = _CRC_TABLE[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc


def decompress_rtf(data: bytes) -> bytes:
    """Decompress a PR_RTF_COMPRESSED stream. Returns b"" if it is not a valid stream."""
    if len(data) < 16:
        return b""
    comp_size, raw_size, comp_type, _crc = struct.unpack_from("<IIII", data, 0)
    raw_size = min(raw_size, _MAX_RTF_BYTES)
    if comp_type == _UNCOMPRESSED:
        return bytes(data[16 : 16 + raw_size])
    if comp_type != _COMPRESSED:
        return b""

    end = min(len(data), 4 + comp_size) if comp_size >= 12 else len(data)
    dictionary = bytearray(4096)
    dictionary[: len(_RTF_PREBUF)] = _RTF_PREBUF
    write_pos = len(_RTF_PREBUF)
    out = bytearray()
    pos = 16
    while pos < end:
        control = data[pos]
        pos += 1
        for bit in range(8):
            if pos >= end:
                return bytes(out[:raw_size])
            if control & (1 << bit):
                if pos + 1 >= end:
                    return bytes(out[:raw_size])
                ref = (data[pos] << 8) | data[pos + 1]
                pos += 2
                offset, length = ref >> 4, (ref & 0x0F) + 2
                if offset == write_pos:
                    return bytes(out[:raw_size])
                for i in range(length):
                    b = dictionary[(offset + i) & 0xFFF]
                    out.append(b)
                    dictionary[write_pos] = b
                    write_pos = (write_pos + 1) & 0xFFF
            else:
                b = data[pos]
                pos += 1
                out.append(b)
                dictionary[write_pos] = b
                write_pos = (write_pos + 1) & 0xFFF
            if len(out) >= raw_size:
                return bytes(out[:raw_size])
    return bytes(out[:raw_size])


_TOKEN_RE = re.compile(
    rb"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?"  # control word
    rb"|\\'([0-9a-fA-F]{2})"  # hex escape
    rb"|\\(.)"  # control symbol
    rb"|([{}])"  # group
    rb"|[\r\n]+"  # raw line breaks carry no meaning in RTF
    rb"|([^\\{}\r\n]+)",  # text
    re.DOTALL,
)

# Destinations whose content is never body text.
_SKIP_DESTINATIONS = {
    b"fonttbl", b"colortbl", b"stylesheet", b"info", b"pict", b"object", b"header",
    b"footer", b"headerl", b"headerr", b"footerl", b"footerr", b"footnote",
    b"listtable", b"listoverridetable", b"revtbl", b"rsidtbl", b"generator",
    b"xmlnstbl", b"themedata", b"colorschememapping", b"latentstyles", b"datastore",
    b"filetbl", b"bkmkstart", b"bkmkend", b"fldinst",
}
# \field itself is not skipped: its \fldrslt group holds the visible result (a
# hyperlink's display text, for example); only the \fldinst instruction is dropped.
_CHAR_WORDS = {
    b"par": "\r\n", b"line": "\r\n", b"tab": "\t", b"lquote": "\u2018",
    b"rquote": "\u2019", b"ldblquote": "\u201c", b"rdblquote": "\u201d",
    b"emdash": "\u2014", b"endash": "\u2013", b"bullet": "\u2022",
    b"emspace": "\u2003", b"enspace": "\u2002", b"qmspace": "\u2005",
}
_SYMBOLS = {b"\\": "\\", b"{": "{", b"}": "}", b"~": "\u00a0", b"_": "\u2011", b"-": ""}


def _codec_for(cpg: int) -> str:
    name = f"cp{cpg}"
    try:
        codecs.lookup(name)
        return name
    except LookupError:
        return "cp1252"


def rtf_to_body(rtf: bytes) -> Tuple[str, str]:
    """
    Return (kind, text) for an RTF document: ("html", original_html) when the RTF
    encapsulates HTML (\\fromhtml1), ("text", plain_text) for ordinary RTF, or
    ("", "") if nothing usable could be extracted.
    """
    if not rtf or not rtf.lstrip().startswith(b"{\\rtf"):
        return "", ""
    head = rtf[:4096]
    from_html = b"\\fromhtml1" in head
    m_cpg = re.search(rb"\\ansicpg(\d+)", head)
    codec = _codec_for(int(m_cpg.group(1))) if m_cpg else "cp1252"

    out: List[str] = []
    pending = bytearray()  # \'hh bytes awaiting decoding as one sequence

    def flush() -> None:
        if pending:
            out.append(pending.decode(codec, errors="replace"))
            pending.clear()

    # Group state: [skip, in_htmltag, htmlrtf_suppressed, uc_skip_count]
    stack: List[List] = []
    state: List = [False, False, False, 1]
    expect_dest = False  # previous token was \* (ignorable destination marker)
    uc_pending = 0  # fallback characters still to skip after a \uN
    first_in_group = False
    last_mhtml_num: Optional[bytes] = None  # number of the latest \mhtmltagN

    for m in _TOKEN_RE.finditer(rtf):
        word, num, hexb, sym, grp, text = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5), m.group(6)
        skip, in_tag, suppressed, uc = state

        if grp == b"{":
            flush()
            stack.append(state)
            state = list(state)
            first_in_group = True
            expect_dest = False
            continue
        if grp == b"}":
            flush()
            if stack:
                state = stack.pop()
            first_in_group = False
            expect_dest = False
            uc_pending = 0
            continue

        was_first, first_in_group = first_in_group, False
        if uc_pending and (text is not None or hexb is not None):
            if hexb is not None:
                uc_pending -= 1
                continue
            consumed = min(uc_pending, len(text))
            uc_pending -= consumed
            text = text[consumed:]
            if not text:
                continue

        emit = not skip and (in_tag or not (from_html and suppressed))

        if word is not None:
            if expect_dest:
                expect_dest = False
                if word in (b"htmltag", b"mhtmltag") and from_html:
                    # \mhtmltagN carries the original markup (e.g. cid: image URLs) and is
                    # followed by \htmltagN with Outlook's rewritten copy: keep the original.
                    if word == b"mhtmltag":
                        last_mhtml_num = num
                        state[0], state[1] = skip, True
                    else:
                        dup = last_mhtml_num is not None and num == last_mhtml_num
                        last_mhtml_num = None
                        state[0], state[1] = skip or dup, True
                else:
                    state[0] = True
                continue
            if was_first and word in _SKIP_DESTINATIONS:
                state[0] = True
                continue
            if word == b"htmlrtf":
                state[2] = num != b"0"
                continue
            if word == b"uc" and num is not None:
                state[3] = max(0, int(num))
                continue
            if word == b"u" and num is not None:
                flush()
                cp = int(num)
                if cp < 0:
                    cp += 65536
                if emit:
                    out.append(chr(cp) if cp < 0x110000 else "\ufffd")
                uc_pending = uc
                continue
            if word in _CHAR_WORDS:
                flush()
                if emit:
                    out.append(_CHAR_WORDS[word])
                continue
            continue  # formatting control word
        if sym is not None:
            if sym == b"*":
                expect_dest = was_first or expect_dest
                continue
            flush()
            if emit and sym in _SYMBOLS:
                out.append(_SYMBOLS[sym])
            continue
        if hexb is not None:
            if emit:
                pending.append(int(hexb, 16))
            continue
        if text is not None:
            flush()
            if emit:
                out.append(text.decode(codec, errors="replace"))
    flush()

    result = "".join(out)
    if from_html:
        return ("html", result) if result.strip() else ("", "")
    result = result.strip("\r\n")
    return ("text", result + "\r\n") if result.strip() else ("", "")
