#!/usr/bin/env python3
"""
file_picker.py - Native/Host OS File and Folder Selection for Mail Utilities

Provides cross-platform native file and folder pickers leveraging host OS dialogs:
- Windows: Native Win32 / Common Item Dialog via Tkinter or PowerShell COM/Forms fallback.
- macOS: Native Cocoa NSOpenPanel / NSSavePanel via Tkinter or osascript fallback.
- Linux: Native XDG Desktop Portal / Zenity / KDialog / Tkinter.

Includes standard mail format filters (*.pst, *.ost, *.mbox, *.eml, *.emlx, *.msg, *.olm, *.zip).
Can be imported as a module or executed directly from the command line.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from typing import List, Optional, Tuple, Union

# Standard email file filter sets
MAIL_FILETYPES: List[Tuple[str, str]] = [
    (
        "All Supported Mail Archives",
        "*.pst;*.ost;*.mbox;*.mbx;*.eml;*.emlx;*.msg;*.olm;*.zip;*.tar;*.tar.gz;*.tgz;*.tar.bz2;*.tar.xz;*.gz;*.bz2;*.xz",
    ),
    ("Outlook Personal Storage Table (*.pst, *.ost)", "*.pst;*.ost"),
    ("MBOX Mailboxes (*.mbox, *.mbx)", "*.mbox;*.mbx"),
    ("Individual Email Messages (*.eml, *.emlx, *.msg)", "*.eml;*.emlx;*.msg"),
    ("Outlook for Mac Archive (*.olm)", "*.olm"),
    ("Compressed Mail Archives (*.zip, *.tar*, *.gz, *.bz2, *.xz)", "*.zip;*.tar;*.gz;*.bz2;*.xz;*.tgz"),
    ("All Files (*.*)", "*.*"),
]

PST_SAVE_FILETYPES: List[Tuple[str, str]] = [
    ("Outlook Personal Storage Table (*.pst)", "*.pst"),
    ("All Files (*.*)", "*.*"),
]

MBOX_SAVE_FILETYPES: List[Tuple[str, str]] = [
    ("MBOX Mailbox (*.mbox)", "*.mbox"),
    ("Compressed MBOX (*.mbox.gz)", "*.mbox.gz"),
    ("All Files (*.*)", "*.*"),
]

CSV_SAVE_FILETYPES: List[Tuple[str, str]] = [
    ("CSV Spreadsheet (*.csv)", "*.csv"),
    ("All Files (*.*)", "*.*"),
]


def _is_headless() -> bool:
    """Return True if running in a headless CI/test environment without an active desktop display."""
    if os.environ.get("HEADLESS") or os.environ.get("CI"):
        return True
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return True
    return False


def _tkinter_available() -> bool:
    if _is_headless():
        return False
    try:
        import tkinter
        return True
    except Exception:
        return False


def _tk_pick_open_file(
    title: str,
    filetypes: List[Tuple[str, str]],
    multiple: bool,
    initialdir: Optional[str],
) -> Optional[Union[str, List[str]]]:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass

    kw = {"title": title, "filetypes": filetypes}
    if initialdir and os.path.exists(initialdir):
        kw["initialdir"] = initialdir

    try:
        if multiple:
            selected = filedialog.askopenfilenames(parent=root, **kw)
            return [os.path.normpath(p) for p in selected] if selected else None
        else:
            selected = filedialog.askopenfilename(parent=root, **kw)
            return os.path.normpath(selected) if selected else None
    finally:
        try:
            root.destroy()
        except Exception:
            pass


def _tk_pick_folder(title: str, initialdir: Optional[str]) -> Optional[str]:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass

    kw = {"title": title}
    if initialdir and os.path.exists(initialdir):
        kw["initialdir"] = initialdir

    try:
        selected = filedialog.askdirectory(parent=root, **kw)
        return os.path.normpath(selected) if selected else None
    finally:
        try:
            root.destroy()
        except Exception:
            pass


def _tk_pick_save_file(
    title: str,
    default_ext: str,
    filetypes: List[Tuple[str, str]],
    initialfile: str,
    initialdir: Optional[str],
) -> Optional[str]:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass

    kw = {
        "title": title,
        "defaultextension": default_ext,
        "filetypes": filetypes,
        "initialfile": initialfile,
    }
    if initialdir and os.path.exists(initialdir):
        kw["initialdir"] = initialdir

    try:
        selected = filedialog.asksaveasfilename(parent=root, **kw)
        return os.path.normpath(selected) if selected else None
    finally:
        try:
            root.destroy()
        except Exception:
            pass


def _ps_escape(value: str) -> str:
    """Sanitize a string for safe interpolation inside a PowerShell single-quoted literal."""
    cleaned = value.replace("\x00", "").replace("\r", " ").replace("\n", " ")
    # PowerShell treats ASCII ' and curly single quotes U+2018-U+201B as string delimiters;
    # doubling each prevents premature quote termination across parser versions.
    for quote in ("'", "\u2018", "\u2019", "\u201a", "\u201b"):
        cleaned = cleaned.replace(quote, quote * 2)
    return cleaned


def _powershell_pick_file(
    title: str = "Select Mail File",
    filter_spec: str = "All Supported Mail Files|*.pst;*.ost;*.mbox;*.mbx;*.eml;*.emlx;*.msg;*.olm;*.zip|All Files|*.*",
    initialdir: Optional[str] = None,
    multiple: bool = False,
) -> Optional[Union[str, List[str]]]:
    """Fallback Windows file picker using PowerShell System.Windows.Forms."""
    multiselect = "$true" if multiple else "$false"
    init_dir = f"$dialog.InitialDirectory = '{_ps_escape(initialdir)}';" if initialdir and os.path.exists(initialdir) else ""
    ps_script = f"""
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.OpenFileDialog
$dialog.Title = '{_ps_escape(title)}'
$dialog.Filter = '{_ps_escape(filter_spec)}'
$dialog.Multiselect = {multiselect}
{init_dir}
$res = $dialog.ShowDialog()
if ($res -eq [System.Windows.Forms.DialogResult]::OK) {{
    if ($dialog.Multiselect) {{
        $dialog.FileNames -join [Environment]::NewLine
    }} else {{
        $dialog.FileName
    }}
}}
"""
    try:
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        if res.returncode != 0:
            return None
        out = res.stdout.strip()
        if not out:
            return None
        if multiple:
            lines = [line.strip() for line in out.splitlines() if line.strip()]
            return lines if lines else None
        return out
    except Exception:
        return None


def _powershell_pick_folder(
    title: str = "Select Mail Directory",
    initialdir: Optional[str] = None,
) -> Optional[str]:
    """Fallback Windows folder browser dialog using PowerShell."""
    init_dir = f"$dialog.SelectedPath = '{_ps_escape(initialdir)}';" if initialdir and os.path.exists(initialdir) else ""
    ps_script = f"""
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = '{_ps_escape(title)}'
$dialog.ShowNewFolderButton = $true
{init_dir}
$res = $dialog.ShowDialog()
if ($res -eq [System.Windows.Forms.DialogResult]::OK) {{
    $dialog.SelectedPath
}}
"""
    try:
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        if res.returncode != 0:
            return None
        out = res.stdout.strip()
        return out if out else None
    except Exception:
        return None


def _powershell_save_file(
    title: str = "Save Destination File",
    default_ext: str = ".pst",
    filter_spec: str = "Outlook PST (*.pst)|*.pst|All Files|*.*",
    initialfile: str = "archive.pst",
    initialdir: Optional[str] = None,
) -> Optional[str]:
    """Fallback Windows save file dialog using PowerShell."""
    init_dir = f"$dialog.InitialDirectory = '{_ps_escape(initialdir)}';" if initialdir and os.path.exists(initialdir) else ""
    ps_script = f"""
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.SaveFileDialog
$dialog.Title = '{_ps_escape(title)}'
$dialog.Filter = '{_ps_escape(filter_spec)}'
$dialog.DefaultExt = '{_ps_escape(default_ext.lstrip("."))}'
$dialog.FileName = '{_ps_escape(initialfile)}'
{init_dir}
$res = $dialog.ShowDialog()
if ($res -eq [System.Windows.Forms.DialogResult]::OK) {{
    $dialog.FileName
}}
"""
    try:
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        if res.returncode != 0:
            return None
        out = res.stdout.strip()
        return out if out else None
    except Exception:
        return None


def _applescript_escape(s: str) -> str:
    """Escape a string for double-quoted AppleScript literals."""
    cleaned = s.replace("\x00", "").replace("\r", " ").replace("\n", " ")
    return cleaned.replace("\\", "\\\\").replace('"', '\\"')


def _macos_pick_open_file(
    title: str,
    multiple: bool = False,
    initialdir: Optional[str] = None,
) -> Optional[Union[str, List[str]]]:
    """Fallback macOS open file dialog via osascript."""
    if not shutil.which("osascript"):
        return None
    loc = ""
    if initialdir and os.path.exists(initialdir):
        loc = f' default location POSIX file "{_applescript_escape(os.path.abspath(initialdir))}"'
    if multiple:
        script = (
            f'set chosen to choose file with prompt "{_applescript_escape(title)}"{loc} with multiple selections allowed\n'
            'set outLines to {}\n'
            'repeat with f in chosen\n'
            '  set end of outLines to POSIX path of f\n'
            'end repeat\n'
            'set AppleScript\'s text item delimiters to linefeed\n'
            'return outLines as text'
        )
    else:
        script = f'POSIX path of (choose file with prompt "{_applescript_escape(title)}"{loc})'
    try:
        res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, check=False)
        if res.returncode != 0:
            return None
        lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
        if not lines:
            return None
        return lines if multiple else lines[0]
    except Exception:
        return None


def _macos_pick_folder(title: str, initialdir: Optional[str] = None) -> Optional[str]:
    """Fallback macOS folder dialog via osascript."""
    if not shutil.which("osascript"):
        return None
    loc = ""
    if initialdir and os.path.exists(initialdir):
        loc = f' default location POSIX file "{_applescript_escape(os.path.abspath(initialdir))}"'
    script = f'POSIX path of (choose folder with prompt "{_applescript_escape(title)}"{loc})'
    try:
        res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, check=False)
        out = res.stdout.strip()
        return out if res.returncode == 0 and out else None
    except Exception:
        return None


def _macos_pick_save_file(
    title: str,
    initialfile: str = "archive.pst",
    initialdir: Optional[str] = None,
) -> Optional[str]:
    """Fallback macOS save file dialog via osascript."""
    if not shutil.which("osascript"):
        return None
    loc = ""
    if initialdir and os.path.exists(initialdir):
        loc = f' default location POSIX file "{_applescript_escape(os.path.abspath(initialdir))}"'
    script = (
        f'POSIX path of (choose file name with prompt "{_applescript_escape(title)}" '
        f'default name "{_applescript_escape(initialfile)}"{loc})'
    )
    try:
        res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, check=False)
        out = res.stdout.strip()
        return out if res.returncode == 0 and out else None
    except Exception:
        return None


def _linux_pick_open_file(
    title: str,
    multiple: bool = False,
    initialdir: Optional[str] = None,
) -> Optional[Union[str, List[str]]]:
    """Fallback Linux open file dialog via zenity or kdialog."""
    zenity = shutil.which("zenity")
    if zenity:
        cmd = [zenity, "--file-selection", f"--title={title}"]
        if multiple:
            cmd.extend(["--multiple", "--separator=\n"])
        if initialdir and os.path.exists(initialdir):
            cmd.append(f"--filename={os.path.abspath(initialdir).rstrip('/')}/")
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if res.returncode != 0:
                return None
            lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
            if not lines:
                return None
            return lines if multiple else lines[0]
        except Exception:
            return None

    kdialog = shutil.which("kdialog")
    if kdialog:
        cmd = [kdialog, "--title", title, "--getopenfilename"]
        if multiple:
            cmd.extend(["--multiple", "--separate-output"])
        if initialdir and os.path.exists(initialdir):
            cmd.append(os.path.abspath(initialdir))
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if res.returncode != 0:
                return None
            lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
            if not lines:
                return None
            return lines if multiple else lines[0]
        except Exception:
            return None
    return None


def _linux_pick_folder(title: str, initialdir: Optional[str] = None) -> Optional[str]:
    """Fallback Linux directory dialog via zenity or kdialog."""
    zenity = shutil.which("zenity")
    if zenity:
        cmd = [zenity, "--file-selection", "--directory", f"--title={title}"]
        if initialdir and os.path.exists(initialdir):
            cmd.append(f"--filename={os.path.abspath(initialdir).rstrip('/')}/")
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
            out = res.stdout.strip()
            return out if res.returncode == 0 and out else None
        except Exception:
            return None

    kdialog = shutil.which("kdialog")
    if kdialog:
        cmd = [kdialog, "--title", title, "--getexistingdirectory"]
        if initialdir and os.path.exists(initialdir):
            cmd.append(os.path.abspath(initialdir))
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
            out = res.stdout.strip()
            return out if res.returncode == 0 and out else None
        except Exception:
            return None
    return None


def _linux_pick_save_file(
    title: str,
    initialfile: str = "archive.pst",
    initialdir: Optional[str] = None,
) -> Optional[str]:
    """Fallback Linux save file dialog via zenity or kdialog."""
    start_path = os.path.join(os.path.abspath(initialdir), initialfile) if initialdir and os.path.exists(initialdir) else initialfile
    zenity = shutil.which("zenity")
    if zenity:
        cmd = [zenity, "--file-selection", "--save", "--confirm-overwrite", f"--title={title}", f"--filename={start_path}"]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
            out = res.stdout.strip()
            return out if res.returncode == 0 and out else None
        except Exception:
            return None

    kdialog = shutil.which("kdialog")
    if kdialog:
        safe_start = os.path.abspath(start_path) if start_path else os.path.abspath(".")
        cmd = [kdialog, "--title", title, "--getsavefilename", safe_start]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
            out = res.stdout.strip()
            return out if res.returncode == 0 and out else None
        except Exception:
            return None
    return None


def pick_open_file(
    title: str = "Select Mailbox Archive File",
    filetypes: Optional[List[Tuple[str, str]]] = None,
    multiple: bool = False,
    initialdir: Optional[str] = None,
) -> Optional[Union[str, List[str]]]:
    """
    Open native host OS file dialog to select one or multiple files.
    Returns normalized file path string, list of strings (if multiple=True), or None if cancelled.
    """
    if filetypes is None:
        filetypes = MAIL_FILETYPES

    if _tkinter_available():
        try:
            return _tk_pick_open_file(title=title, filetypes=filetypes, multiple=multiple, initialdir=initialdir)
        except Exception:
            pass

    if not _is_headless():
        res: Optional[Union[str, List[str]]] = None
        if sys.platform == "win32":
            filter_parts = [f"{desc}|{exts}" for desc, exts in filetypes]
            filter_spec = "|".join(filter_parts)
            res = _powershell_pick_file(title=title, filter_spec=filter_spec, initialdir=initialdir, multiple=multiple)
        elif sys.platform == "darwin":
            res = _macos_pick_open_file(title=title, multiple=multiple, initialdir=initialdir)
        elif sys.platform.startswith("linux"):
            res = _linux_pick_open_file(title=title, multiple=multiple, initialdir=initialdir)
        if res:
            if isinstance(res, list):
                return [os.path.normpath(p) for p in res]
            return os.path.normpath(res)

    return None


def pick_folder(
    title: str = "Select Mailbox Directory (Thunderbird / Maildir / EML Tree)",
    initialdir: Optional[str] = None,
) -> Optional[str]:
    """
    Open native host OS directory selection dialog.
    Returns normalized folder path string, or None if cancelled.
    """
    if _tkinter_available():
        try:
            return _tk_pick_folder(title=title, initialdir=initialdir)
        except Exception:
            pass

    if not _is_headless():
        res: Optional[str] = None
        if sys.platform == "win32":
            res = _powershell_pick_folder(title=title, initialdir=initialdir)
        elif sys.platform == "darwin":
            res = _macos_pick_folder(title=title, initialdir=initialdir)
        elif sys.platform.startswith("linux"):
            res = _linux_pick_folder(title=title, initialdir=initialdir)
        if res:
            return os.path.normpath(res)

    return None


def pick_save_file(
    title: str = "Save Destination File",
    default_ext: str = ".pst",
    filetypes: Optional[List[Tuple[str, str]]] = None,
    initialfile: str = "archive.pst",
    initialdir: Optional[str] = None,
) -> Optional[str]:
    """
    Open native host OS Save As dialog.
    Returns normalized target path string, or None if cancelled.
    """
    if filetypes is None:
        if default_ext.lower() == ".pst":
            filetypes = PST_SAVE_FILETYPES
        elif default_ext.lower() in (".mbox", ".gz"):
            filetypes = MBOX_SAVE_FILETYPES
        elif default_ext.lower() == ".csv":
            filetypes = CSV_SAVE_FILETYPES
        else:
            filetypes = [("Target File", f"*{default_ext}"), ("All Files (*.*)", "*.*")]

    if _tkinter_available():
        try:
            return _tk_pick_save_file(
                title=title,
                default_ext=default_ext,
                filetypes=filetypes,
                initialfile=initialfile,
                initialdir=initialdir,
            )
        except Exception:
            pass

    if not _is_headless():
        res: Optional[str] = None
        if sys.platform == "win32":
            filter_parts = [f"{desc}|{exts}" for desc, exts in filetypes]
            filter_spec = "|".join(filter_parts)
            res = _powershell_save_file(
                title=title,
                default_ext=default_ext,
                filter_spec=filter_spec,
                initialfile=initialfile,
                initialdir=initialdir,
            )
        elif sys.platform == "darwin":
            res = _macos_pick_save_file(title=title, initialfile=initialfile, initialdir=initialdir)
        elif sys.platform.startswith("linux"):
            res = _linux_pick_save_file(title=title, initialfile=initialfile, initialdir=initialdir)
        if res:
            return os.path.normpath(res)

    return None


def pick_source(
    title: str = "Select Mail Source (Archive File or Directory)",
    initialdir: Optional[str] = None,
) -> Optional[str]:
    """
    Interactively choose whether to select an archive file or a directory container,
    then invoke the corresponding native host OS picker.
    """
    # If invoked in an interactive terminal, give user a quick choice
    if sys.stdin.isatty():
        print(f"\n[{title}]")
        print("  [1] Select Mail Archive File (.pst, .mbox, .eml, .msg, .olm, .zip, etc.)")
        print("  [2] Select Mailbox Directory (Thunderbird profile, Maildir, EML folder tree)")
        print("  [C] Cancel")
        try:
            choice = input("Choice [1/2/C] (default: 1): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return None

        if choice in ("2", "d", "dir", "folder"):
            return pick_folder(title=f"{title} - Directory", initialdir=initialdir)
        elif choice in ("c", "q", "exit", "cancel"):
            return None
        else:
            return pick_open_file(title=f"{title} - File", initialdir=initialdir)
    else:
        # Non-TTY or automated context: try file picker first
        return pick_open_file(title=title, initialdir=initialdir)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="file_picker - Native Host OS File and Folder Selection Utility for Mail2Mail / All2PST"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--file", action="store_true", help="Launch native file picker to select a mail file")
    group.add_argument("--files", action="store_true", help="Launch native multi-file picker to select multiple files")
    group.add_argument("--folder", action="store_true", help="Launch native directory picker")
    group.add_argument("--save", action="store_true", help="Launch native Save As file dialog")
    group.add_argument("--source", action="store_true", help="Interactive prompt to pick either file or directory")

    parser.add_argument("--title", default=None, help="Custom dialog window title")
    parser.add_argument("--ext", default=".pst", help="Default extension for save dialog (default: .pst)")
    parser.add_argument("--initialdir", default=None, help="Initial directory to browse from")
    parser.add_argument("--initialfile", default="archive.pst", help="Default file name for save dialog")

    args = parser.parse_args()

    result: Optional[Union[str, List[str]]] = None
    if args.file:
        title = args.title or "Select Mailbox Archive File"
        result = pick_open_file(title=title, initialdir=args.initialdir)
    elif args.files:
        title = args.title or "Select Mailbox Files to Merge"
        result = pick_open_file(title=title, multiple=True, initialdir=args.initialdir)
    elif args.folder:
        title = args.title or "Select Mailbox Directory"
        result = pick_folder(title=title, initialdir=args.initialdir)
    elif args.save:
        title = args.title or "Select Destination File"
        result = pick_save_file(
            title=title,
            default_ext=args.ext,
            initialfile=args.initialfile,
            initialdir=args.initialdir,
        )
    elif args.source:
        title = args.title or "Select Mail Source"
        result = pick_source(title=title, initialdir=args.initialdir)

    if result is None:
        print("Selection cancelled.", file=sys.stderr)
        sys.exit(1)

    if isinstance(result, list):
        for item in result:
            print(item)
    else:
        print(result)


if __name__ == "__main__":
    main()
