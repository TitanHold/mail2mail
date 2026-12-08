#!/usr/bin/env python3
"""
mail2mail.py — Unified Universal Email & Mailbox Converter

Converts between any supported email/mailbox format (MBOX, Thunderbird ImapMail/Mail,
Maildir/Maildir++, Apple Mail .emlx/.mbox, Outlook .msg, Outlook for Mac .olm,
Outlook .pst, MH, MMDF, Babyl, EML, and .gz/.bz2/.xz/.zip/.tar* archives) and:
  - .eml directory hierarchies (`mail2mail eml ...` or `mail2eml`)
  - .mbox / .mbox.gz / .mbox.bz2 / .mbox.xz files (`mail2mail mbox ...` or `mail2mbox`)
  - Microsoft Outlook .pst archives (`mail2mail pst ...` or `mail2pst`)

Examples:
  # Subcommand syntax
  python mail2mail.py eml "D:\\Mail\\inbox.mbox.gz" "D:\\Export_EML" --layout month
  python mail2mail.py mbox "D:\\Export_EML" "D:\\Backups\\AllMail.mbox.gz"
  python mail2mail.py pst "D:\\Mail\\ImapMail" "D:\\PSTs\\Mailbox.pst"
  python mail2mail.py pst --src "D:\\Export_EML" --out-dir "D:\\PSTs" --split-by year --max-pst-gb 15

  # Auto-detected target syntax (inferred from destination extension or --to)
  python mail2mail.py "D:\\Mail\\export.olm" "D:\\PSTs\\MacMail.pst"
  python mail2mail.py "D:\\PSTs\\MacMail.pst" "D:\\Backups\\MacMail.mbox.gz"
  python mail2mail.py "D:\\PSTs\\MacMail.pst" "D:\\Export_EML"
"""

from __future__ import annotations

import sys
from typing import List, Optional, Tuple

import mail2eml
import mail2mbox


PST_EXCLUSIVE_FLAGS = {
    "--pst",
    "--split-by",
    "--splits",
    "--max-pst-gb",
    "--max-pst-size",
    "--split-pst",
    "--pst-root",
    "--flatten",
    "--overwrite-pst",
    "--flush-every",
    "--count-every",
}

MBOX_EXCLUSIVE_FLAGS = {
    "--max-mbox-gb",
    "--max-mbox-size",
    "--append",
}

EML_EXCLUSIVE_FLAGS = {
    "--naming",
    "--max-per-dir",
    "--max-dir-bytes",
    "--max-dir-size",
    "--sanitize-filenames",
}

FLAGS_WITH_VALUE = {
    "--src",
    "--mbox",
    "--out",
    "--pst",
    "--out-dir",
    "--base-name",
    "--split-by",
    "--splits",
    "--max-pst-gb",
    "--max-pst-size",
    "--split-pst",
    "--max-mbox-gb",
    "--max-mbox-size",
    "--pst-root",
    "--layout",
    "--start-year",
    "--end-year",
    "--since",
    "--after",
    "--until",
    "--before",
    "--include-folder",
    "--exclude-folder",
    "--state-file",
    "--split-size",
    "--max-dir-size",
    "--flush-every",
    "--count-every",
    "--naming",
    "--max-per-dir",
    "--max-dir-bytes",
    "--progress-every",
    "--eta-history",
    "--audit-log",
    "--error-log",
    "--log-file",
}


def _print_top_help() -> None:
    print(
        "usage: mail2mail {eml,mbox,pst,jmap,batch,validate,inspect,doctor,mcp,pick} [options] ...\n"
        "   or: mail2mail <src> <dest.pst | dest.mbox[.gz] | out_dir> [--to {eml,mbox,pst}] [options]\n\n"
        "mail2mail — Universal Email & Mailbox Converter (MBOX, Thunderbird ImapMail/Mail,\n"
        "Maildir/Maildir++, Apple Mail .emlx/.mbox, Outlook .msg/.olm/.pst, MH, MMDF, Babyl,\n"
        "EML, JMAP RFC 8620/8621, and .gz/.bz2/.xz/.zip/.tar* archives <-> EML, MBOX, or Outlook PST).\n\n"
        "Commands:\n"
        "  eml      (or mail2eml)            Convert any supported mail source into .eml files (No Outlook required)\n"
        "  mbox     (or mail2mbox)           Convert any supported mail source into .mbox / .mbox.gz files\n"
        "  pst      (or mail2pst)            Convert/import any supported mail source into Outlook .pst file(s)\n"
        "  jmap     (or mail2jmap)           Ingest live Fastmail or RFC 8620/8621 JMAP servers (or `jmap export` logs to CSV)\n"
        "  batch    (or mail2batch)          Run queued JSON batch conversions (`batch init` / `batch export`)\n"
        "  validate (or mail2mail_validate)  Validate generated mailbox files against original format specifications\n"
        "  inspect                           Detect local mailbox format, size, and recommended CLI commands\n"
        "  doctor                            Check local Python runtime, Outlook COM, file picker, and ETA history\n"
        "  mcp      (or mail2mcp)            Run Model Context Protocol (MCP) JSON-RPC stdio server for AI agents\n"
        "  pick     (or --pick)              Launch native host OS file/folder pickers interactively\n\n"
        "Options:\n"
        "  -V, --version                     Show mail2mail version and exit\n"
        "  -h, --help                        Show this help message and exit\n\n"
        "Run `mail2mail <command> --help` for full subcommand options."
    )


def _infer_mode(argv: List[str]) -> Tuple[str, List[str]]:
    """
    Determine which subcommand or conversion mode argv targets and strip any explicit
    subcommand or '--to {eml,mbox,pst}' flag.
    """
    if not argv or argv[0] in ("-h", "--help"):
        return "help", argv

    first = argv[0].lower()
    if argv[0] in ("-V", "--version") or first == "version":
        return "version", argv[1:]
    if first in ("inspect", "sniff", "info"):
        return "inspect", argv[1:]
    if first in ("doctor", "diag", "diagnose"):
        return "doctor", argv[1:]
    if first in ("pick", "to-pick", "browse", "--pick", "--browse"):
        return "pick", argv[1:]
    if first in ("eml", "to-eml", "mail2eml"):
        return "eml", argv[1:]
    if first in ("mbox", "to-mbox", "mail2mbox"):
        return "mbox", argv[1:]
    if first in ("pst", "to-pst", "mail2pst"):
        return "pst", argv[1:]
    if first in ("jmap", "to-jmap", "mail2jmap"):
        return "jmap", argv[1:]
    if first in ("mcp", "mail2mcp"):
        return "mcp", argv[1:]
    if first in ("validate", "mail2mail_validate", "mail2validate"):
        return "validate", argv[1:]
    if first in ("batch", "mail2batch", "mail2mail_batch"):
        return "batch", argv[1:]

    # Check for explicit --to {eml,mbox,pst}
    cleaned: List[str] = []
    explicit_to: Optional[str] = None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--to" and i + 1 < len(argv):
            explicit_to = argv[i + 1].lower().lstrip(".")
            i += 2
            continue
        if arg.startswith("--to="):
            explicit_to = arg.split("=", 1)[1].lower().lstrip(".")
            i += 1
            continue
        cleaned.append(arg)
        i += 1

    if explicit_to in ("eml", "mbox", "pst"):
        return explicit_to, cleaned

    # Check for mode-exclusive CLI flags and collect destination targets
    positionals: List[str] = []
    explicit_out: Optional[str] = None
    j = 0
    while j < len(cleaned):
        arg = cleaned[j]
        flag_name = arg.split("=", 1)[0]
        if flag_name in PST_EXCLUSIVE_FLAGS:
            return "pst", cleaned
        if flag_name in MBOX_EXCLUSIVE_FLAGS:
            return "mbox", cleaned
        if flag_name in EML_EXCLUSIVE_FLAGS:
            return "eml", cleaned

        if flag_name == "--out":
            if "=" in arg:
                explicit_out = arg.split("=", 1)[1]
            elif j + 1 < len(cleaned):
                explicit_out = cleaned[j + 1]
                j += 2
                continue
        elif flag_name == "--dedup":
            if "=" not in arg and j + 1 < len(cleaned) and cleaned[j + 1] in ("auto", "message-id", "sha256", "none"):
                j += 2
                continue
        elif flag_name == "--resume":
            if "=" not in arg and j + 1 < len(cleaned) and not cleaned[j + 1].startswith("-") and cleaned[j + 1].lower().endswith((".csv", ".jsonl", ".json", ".ndjson")):
                j += 2
                continue
        elif flag_name in FLAGS_WITH_VALUE and "=" not in arg:
            j += 2
            continue
        elif not arg.startswith("-"):
            positionals.append(arg)
        j += 1

    target_candidate = explicit_out or (positionals[1] if len(positionals) >= 2 else (positionals[0] if len(positionals) == 1 else ""))
    if target_candidate:
        lower_target = target_candidate.lower()
        if lower_target.endswith(".pst"):
            return "pst", cleaned
        if mail2mbox.is_mbox_output_filename(lower_target):
            return "mbox", cleaned

    return "eml", cleaned


def _confirm_optional_dry_run(runner, base_args: List[str], extra_args: List[str], prog: str) -> None:
    if "--dry-run" in extra_args:
        runner(base_args + extra_args, prog=prog)
        return
    try:
        preview = input("Run --dry-run preview first? [y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return
    if preview in ("y", "yes"):
        runner(base_args + ["--dry-run"] + extra_args, prog=prog)
        try:
            proceed = input("Proceed with live conversion? [y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return
        if proceed not in ("y", "yes"):
            print("Cancelled after dry-run preview.")
            return
    runner(base_args + extra_args, prog=prog)


def _run_interactive_pick(argv: List[str]) -> None:
    import file_picker

    print("\n--- Mail2Mail Interactive Host OS Picker ---")
    src = file_picker.pick_source("Select Source Mail Archive File or Directory")
    if not src:
        print("Cancelled: No source selected.", file=sys.stderr)
        return
    print(f"Selected source: {src}")

    print("\nChoose action or destination format:")
    print("  [1] Convert to Microsoft Outlook PST (.pst)")
    print("  [2] Convert to Standard MBOX (.mbox)")
    print("  [3] Convert to EML Directory Hierarchy (.eml)")
    print("  [4] Inspect Mailbox Format (read-only)")
    print("  [5] Validate Mailbox Archive (read-only)")
    try:
        fmt_choice = input("Choice [1/2/3/4/5] (default: 1): ").strip()
    except (EOFError, KeyboardInterrupt):
        return

    if fmt_choice == "4":
        import mail_inspect
        mail_inspect.run_inspect_cli([src] + argv, prog="mail2mail inspect")
    elif fmt_choice == "5":
        import mail_validate
        mail_validate.main([src] + argv, prog="mail2mail validate")
    elif fmt_choice == "2":
        dest = file_picker.pick_save_file(
            title="Select Destination MBOX File", default_ext=".mbox", initialfile="output.mbox"
        )
        if not dest:
            print("Cancelled: No destination selected.", file=sys.stderr)
            return
        import mail2mbox
        _confirm_optional_dry_run(mail2mbox.main, [src, dest], argv, prog="mail2mail mbox")
    elif fmt_choice == "3":
        dest = file_picker.pick_folder(title="Select Destination EML Directory")
        if not dest:
            print("Cancelled: No destination selected.", file=sys.stderr)
            return
        import mail2eml
        _confirm_optional_dry_run(mail2eml.main, [src, dest], argv, prog="mail2mail eml")
    else:
        dest = file_picker.pick_save_file(
            title="Select Destination Outlook PST File", default_ext=".pst", initialfile="output.pst"
        )
        if not dest:
            print("Cancelled: No destination selected.", file=sys.stderr)
            return
        import mail2pst
        _confirm_optional_dry_run(mail2pst.main, [src, dest], argv, prog="mail2mail pst")


def main(argv: Optional[List[str]] = None) -> None:
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(errors="replace")
            except Exception:
                pass

    args = list(sys.argv[1:] if argv is None else argv)
    mode, forwarded = _infer_mode(args)

    if mode == "help":
        _print_top_help()
        return

    if mode == "version":
        import mail_inspect
        print(f"mail2mail {mail_inspect.MAIL2MAIL_VERSION}")
        return

    try:
        if mode == "inspect":
            import mail_inspect
            mail_inspect.run_inspect_cli(forwarded, prog="mail2mail inspect")
        elif mode == "doctor":
            import mail_inspect
            mail_inspect.run_doctor_cli(forwarded, prog="mail2mail doctor")
        elif mode == "pick":
            _run_interactive_pick(forwarded)
        elif mode == "pst":
            import mail2pst
            mail2pst.main(forwarded, prog="mail2mail pst")
        elif mode == "mbox":
            import mail2mbox
            mail2mbox.main(forwarded, prog="mail2mail mbox")
        elif mode == "jmap":
            import mail2jmap
            mail2jmap.main(forwarded, prog="mail2mail jmap")
        elif mode == "mcp":
            import mail2mcp
            mail2mcp.main(forwarded)
        elif mode == "validate":
            import mail_validate
            mail_validate.main(forwarded, prog="mail2mail validate")
        elif mode == "batch":
            import mail_batch
            mail_batch.main(forwarded, prog="mail2mail batch")
        else:
            mail2eml.main(forwarded, prog="mail2mail eml")
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
