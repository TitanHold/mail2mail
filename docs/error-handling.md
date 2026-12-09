# Error handling inventory (ROADMAP F1)

Inventory of every broad exception handler (`except Exception`, `except BaseException`
or a bare `except`) in the converter modules, as of `main` at `12921cb`
(8 December 2026). Line numbers refer to that commit.

| Module | Broad handlers |
| --- | --- |
| `mail_formats.py` | 50 |
| `mail2pst.py` | 50 |
| `mail2mbox.py` | 9 |
| `mail2eml.py` | 3 |
| `mail_rtf.py` | 0 |
| **Total** | **112** |

Each handler gets one decision:

- **Handle**: catch the specific error and recover deliberately.
- **Report**: record the failure in the audit (FAILED or DEGRADED with a reason)
  and keep going.
- **Keep**: the fallback is correct as it is; the reason is given.

## Finding: damaged archives lose messages silently

Reproduced on `main`, with the summary each run printed:

| Input | Messages in the file | Saved | Audit summary |
| --- | --- | --- | --- |
| `.mbox.gz` cut to two thirds of its length | 5 | 2 | 100.0% saved, 0 failed |
| `.zip` holding one `.mbox`, one byte flipped mid-file | 5 | 1 | 100.0% saved, 0 failed |

A damaged archive cannot always be recovered, but the loss must be reported.
Two mechanisms cause it:

1. **Errors inside generators are swallowed.** The archive branches of
   `_iter_records_from_bytes` (lines 2395, 2434, 2451, 2468) and `iter_file_records`
   (line 2949) wrap a `yield from`. An error after some messages were yielded is
   caught with `pass`, so the rest of the archive disappears without a trace.
2. **Fall-through to other formats.** After such a `pass` in
   `_iter_records_from_bytes`, control continues to the next format branch and, if
   nothing matches, to the final fallback, which yields the entire input bytes as one
   "message". Depending on the input, a failed archive can be re-read as a different
   format or saved as a single garbage `.eml`.

Tracked as ROADMAP F7 and F8. The PST reader skips messages, folders and attachments the
same silent way (ROADMAP F10).

## Handlers that can lose data

| Location | What happens on error | Decision | Item |
| --- | --- | --- | --- |
| `mail_formats.py:2395` `_iter_records_from_bytes`, tar archives | Rest of archive dropped; falls through to other branches | Report; never fall through after yielding | F7 |
| `mail_formats.py:2434` same, `.gz` / `.bz2` / `.xz` | Rest of stream dropped (truncated `.mbox.gz` case) | Report; never fall through | F7 |
| `mail_formats.py:2451` same, `.zip` / `.olm` | Rest of archive dropped | Report; never fall through | F7 |
| `mail_formats.py:2468` same, `.tar` | Rest of archive dropped | Report; never fall through | F7 |
| `mail_formats.py:2476` same, JMAP | Falls through to other branches | Report | F7 |
| `mail_formats.py:2505` same, `.msg` | Message dropped silently | Report | F2 |
| `mail_formats.py:2949` `iter_file_records`, archive files on disk | Rest of archive dropped (damaged `.zip` case) | Report | F7 |
| `mail_formats.py:2873`, `:2970` `iter_file_records`, JMAP | Falls through to other branches | Report | F7 |
| `mail_formats.py:2656` `iter_zip_or_olm_records`, member read | A zip member that fails its CRC or decompression is skipped | Report each skipped member | F8 |
| `mail_formats.py:2642` same, nested mailbox member | Whole nested mailbox skipped | Report | F8 |
| `mail_formats.py:1372` `parse_msg_bytes` | Returns an empty message | Report the parse error (keep `strict=` for callers) | F2 |
| `mail_formats.py:1712` `iter_olm_records`, XML parse | Whole XML file (one or more messages) skipped | Report | F3 |
| `mail_formats.py:1899` `_walk_pst_folder`, item count | Every message in the folder skipped | Report the folder | F10 |
| `mail_formats.py:2015` same, one message | Message skipped | Report | F10 |
| `mail_formats.py:2021`, `:2029` same, subfolders | Subfolder and everything under it skipped | Report the folder | F10 |
| `mail_formats.py:2005` same, attachment | Attachment dropped from the message | Report as DEGRADED | F10 |

## Handlers that only lose metadata

These keep the message but can silently drop a property. Low severity; the audit
should eventually count them as DEGRADED once F4 exists.

| Location | Lost on error | Decision |
| --- | --- | --- |
| `mail_formats.py:1473` `_build_msg_from_ole`, delivery time | `Date` header | Keep; a later fallback reads `Date` from the transport headers |
| `mail_formats.py:1536` same, threading headers | `In-Reply-To`, `References`, `Reply-To` | Keep; only malformed values are refused |
| `mail_formats.py:1418` same, compressed RTF | RTF body, when another body exists | Keep; the RTF body is only a gap-filler |
| `mail_formats.py:1097` `parse_emlx_bytes`, plist flags | Read/flagged state | Keep; a regex fallback follows |
| `mail2pst.py:589`, `:596`, `:622`, `:624`, `:632` `populate_mailitem` | Read state, flag, sent date, extended flags in the PST | Report as DEGRADED once F4 exists | F9 |
| `mail2pst.py:1518` fallback item dates | Dates on the raw-message fallback item | Keep; the item itself is preserved |
| `mail2pst.py:1532` moving the saved item to its folder | Folder placement: the item can stay in the wrong folder | Report as DEGRADED once F4 exists | F9 |
| `mail_formats.py:1918`, `:1966`, `:1999` PST reader, reply state, Message-ID, attachment Content-ID | Replied/forwarded state, `Message-ID`, inline-image links | Report as DEGRADED once F4 exists | F10 |

## Handlers that are correct as they are

| Group | Locations | Reason to keep |
| --- | --- | --- |
| Header and date decoding fallbacks | `mail_formats.py:335, 437, 450, 457, 468, 476, 489, 494, 530, 613, 623, 635, 637, 645, 657, 692, 1630`; `mail2mbox.py:90` | They return the undecoded value or try the next source; the message itself is unaffected |
| Metadata-only re-parse for filtering | `mail2mbox.py:141, 457`; `mail2pst.py:1285` | A placeholder message is used only for envelope and filter fields; the original bytes are still written |
| Write failures with recovery | `mail2eml.py:449, 459`; `mail2mbox.py:645, 659` | Counted as failed and written to a fallback location, with an audit entry |
| PST item conversion fallback | `mail2pst.py:1463, 1469, 1482, 1492, 1561` | Logs a warning and preserves the raw message as an attachment, or records a failure |
| Cleanup and close | `mail_formats.py:2787, 2827`; `mail2mbox.py:211, 230, 277`; `mail2pst.py:888, 970, 1696, 1702` | Errors while closing handles after the work is done |
| Optional platform modules and COM plumbing | `mail2pst.py:48, 140, 148, 189, 1455, 1571, 1590, 1597, 1608` | Optional imports, COM retry wrappers and message pumping; failures are retried or logged |
| PST store and folder setup | `mail2pst.py:688, 722, 743, 753, 760, 766, 769, 777, 783, 802, 805, 817, 827` | Each tries an alternative way to open or create the store or folder; a final failure raises |
| PST attachment handling | `mail2pst.py:309, 311, 380, 385, 428, 446` | Size-limit probing, and failures saved to disk with an error message |
| PST writer text helpers | `mail2pst.py:222, 231, 481, 510` | Body and header decoding fallbacks |
| PST reader store setup and teardown | `mail_formats.py:1848, 1865, 1871, 1881, 2039, 2045` | Opening, finding and closing the Outlook store; a failure to open raises a clear error |
| CLI stream and cleanup | `mail2pst.py:1072`; `mail2eml.py:612`; `mail2mbox.py:799` | Console encoding setup and cleanup at exit |

The PST reader and writer depend on Outlook over COM and were classified from the
code only; none of these handlers was exercised.
