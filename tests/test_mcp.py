#!/usr/bin/env python3
"""
tests/test_mcp.py — Unit tests for mail2mail Model Context Protocol (MCP) server
"""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import mail2mcp


class TestMail2Mcp(unittest.TestCase):
    def setUp(self):
        self.samples_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "samples"))
        self.sample_mbox = os.path.join(self.samples_dir, "mbox", "sample_mailbox.mbox")

    def test_tools_manifest_structure(self):
        tools = mail2mcp.get_tools_manifest()
        self.assertIsInstance(tools, list)
        self.assertGreaterEqual(len(tools), 8)

        tool_names = [t["name"] for t in tools]
        self.assertIn("mail2mail_info", tool_names)
        self.assertIn("mail2mail_sniff", tool_names)
        self.assertIn("mail2mail_convert", tool_names)
        self.assertIn("mail2mail_audit", tool_names)
        self.assertIn("mail2mail_split", tool_names)
        self.assertIn("mail2mail_validate", tool_names)
        self.assertIn("mail2mail_batch", tool_names)
        self.assertIn("mail2mail_export_csv", tool_names)

        for t in tools:
            self.assertIn("inputSchema", t)
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertIs(t["inputSchema"].get("additionalProperties"), False, f"{t['name']} missing additionalProperties: false")
            self.assertIn("annotations", t)
            self.assertIsInstance(t["annotations"]["readOnlyHint"], bool)
            self.assertFalse(t["annotations"]["destructiveHint"])

        ro_count = sum(1 for t in tools if t["annotations"]["readOnlyHint"] is True)
        mut_count = sum(1 for t in tools if t["annotations"]["readOnlyHint"] is False)
        self.assertEqual(ro_count, 4)
        self.assertEqual(mut_count, 4)

    def test_system_info(self):
        info = mail2mcp.get_system_info()
        self.assertEqual(info["server"], "mail2mail-mcp")
        self.assertEqual(info["version"], "2.3.0")
        self.assertIn("python_version", info)
        self.assertIn("supported_formats", info)
        self.assertIsInstance(info["supported_formats"], list)

    def test_classify_mailbox_format_mbox(self):
        if os.path.exists(self.sample_mbox):
            res = mail2mcp.classify_mailbox_format(self.sample_mbox)
            self.assertEqual(res["format"], "MBOX")
            self.assertFalse(res["is_directory"])
            self.assertGreater(res["size_bytes"], 0)

    def test_classify_mailbox_format_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            eml_file = os.path.join(tmpdir, "test.eml")
            with open(eml_file, "wb") as f:
                f.write(b"From: a@b.com\r\nSubject: Test\r\n\r\nBody")
            res = mail2mcp.classify_mailbox_format(tmpdir)
            self.assertTrue(res["is_directory"])
            self.assertEqual(res["format"], "EML_TREE")

    def test_handle_jsonrpc_initialize(self):
        req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        }
        resp = mail2mcp.handle_jsonrpc(req)
        self.assertIsNotNone(resp)
        self.assertEqual(resp["id"], 1)
        self.assertEqual(resp["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(resp["result"]["serverInfo"]["name"], "mail2mail-mcp")

    def test_handle_jsonrpc_tools_list(self):
        req = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {},
        }
        resp = mail2mcp.handle_jsonrpc(req)
        self.assertIsNotNone(resp)
        self.assertEqual(resp["id"], 2)
        tools = resp["result"]["tools"]
        self.assertGreaterEqual(len(tools), 5)

    def test_handle_jsonrpc_tools_call_sniff(self):
        if os.path.exists(self.sample_mbox):
            req = {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "mail2mail_sniff",
                    "arguments": {"path": self.sample_mbox},
                },
            }
            resp = mail2mcp.handle_jsonrpc(req)
            self.assertIsNotNone(resp)
            self.assertEqual(resp["id"], 3)
            self.assertFalse(resp["result"]["isError"])
            content_text = resp["result"]["content"][0]["text"]
            data = json.loads(content_text)
            self.assertEqual(data["format"], "MBOX")

    def test_handle_jsonrpc_tools_call_audit(self):
        if os.path.exists(self.sample_mbox):
            with tempfile.TemporaryDirectory() as tmpdir:
                csv_path = os.path.join(tmpdir, "audit_test.csv")
                # Under default ReadOnlyOnly, writing output_csv must return -32003
                blocked_req = {
                    "jsonrpc": "2.0",
                    "id": 40,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_audit",
                        "arguments": {
                            "path": self.sample_mbox,
                            "output_csv": csv_path,
                            "bates_prefix": "CASE-TEST",
                            "confirm_destructive": True,
                        },
                    },
                }
                blocked_resp = mail2mcp.handle_jsonrpc(blocked_req)
                self.assertEqual(blocked_resp["error"]["code"], -32003)
                self.assertFalse(os.path.exists(csv_path))

                # Read-only audit without output_csv (and with whitespace-only output_csv) succeeds under ReadOnlyOnly
                for req_id, extra in [(41, {}), (42, {"output_csv": "   "})]:
                    ro_req = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "tools/call",
                        "params": {
                            "name": "mail2mail_audit",
                            "arguments": {
                                "path": self.sample_mbox,
                                "bates_prefix": "CASE-TEST",
                                **extra,
                            },
                        },
                    }
                    ro_resp = mail2mcp.handle_jsonrpc(ro_req)
                    self.assertFalse(ro_resp["result"]["isError"])

                # Under allow_mutating with dry_run=True (no confirm_destructive), previews without writing CSV
                dry_audit_req = {
                    "jsonrpc": "2.0",
                    "id": 43,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_audit",
                        "arguments": {
                            "path": self.sample_mbox,
                            "output_csv": csv_path,
                            "dry_run": True,
                        },
                    },
                }
                dry_audit_resp = mail2mcp.handle_jsonrpc(dry_audit_req, allow_mutating=True)
                self.assertFalse(dry_audit_resp["result"]["isError"])
                self.assertTrue(json.loads(dry_audit_resp["result"]["content"][0]["text"])["dry_run"])
                self.assertFalse(os.path.exists(csv_path))

                # Under allow_mutating + confirm_destructive=True, writing output_csv succeeds
                req = {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_audit",
                        "arguments": {
                            "path": self.sample_mbox,
                            "output_csv": csv_path,
                            "bates_prefix": "CASE-TEST",
                            "confirm_destructive": True,
                        },
                    },
                }
                resp = mail2mcp.handle_jsonrpc(req, allow_mutating=True)
                self.assertIsNotNone(resp)
                self.assertEqual(resp["id"], 4)
                self.assertFalse(resp["result"]["isError"])
                data = json.loads(resp["result"]["content"][0]["text"])
                self.assertEqual(data["status"], "success")
                self.assertGreater(data["total_items"], 0)
                self.assertTrue(data["bates_start"].startswith("CASE-TEST"))
                self.assertTrue(os.path.exists(csv_path))

    def test_policy_gate_32003_and_cli_arg_injection_protection(self):
        # Mutating tools must return -32003 under ReadOnlyOnly default
        for tool_name, arguments in [
            ("mail2mail_convert", {"source": "a.mbox", "destination": "b.eml", "confirm_destructive": True}),
            ("mail2mail_split", {"source": "a.mbox", "destination_dir": "out", "confirm_destructive": True}),
        ]:
            resp = mail2mcp.handle_jsonrpc({
                "jsonrpc": "2.0",
                "id": 50,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            })
            self.assertEqual(resp["error"]["code"], -32003)

            # Under allow_mutating without confirm_destructive, still -32003
            no_confirm = {k: v for k, v in arguments.items() if k != "confirm_destructive"}
            resp_nc = mail2mcp.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": 51, "method": "tools/call", "params": {"name": tool_name, "arguments": no_confirm}},
                allow_mutating=True,
            )
            self.assertEqual(resp_nc["error"]["code"], -32003)

            # String truthiness bypasses ("false") must still return -32003
            for bad_flags in [
                {"confirm_destructive": "false"},
                {"dry_run": "false"},
                {"confirm_destructive": 1},
            ]:
                resp_bad = mail2mcp.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 53,
                        "method": "tools/call",
                        "params": {"name": tool_name, "arguments": dict(no_confirm, **bad_flags)},
                    },
                    allow_mutating=True,
                )
                self.assertEqual(resp_bad["error"]["code"], -32003)

            # Under allow_mutating with dry_run=True, preview succeeds without executing
            dry_args = dict(no_confirm, dry_run=True)
            resp_dry = mail2mcp.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": 52, "method": "tools/call", "params": {"name": tool_name, "arguments": dry_args}},
                allow_mutating=True,
            )
            self.assertFalse(resp_dry["result"]["isError"])
            self.assertTrue(json.loads(resp_dry["result"]["content"][0]["text"])["dry_run"])

        # CLI argument injection protection across both run_convert and run_split
        with tempfile.TemporaryDirectory() as tmpdir:
            dash_src = os.path.join(tmpdir, "-fakeflag.mbox")
            with open(dash_src, "wb") as f:
                f.write(b"From a@b.com Fri Nov 6 10:00:00 2026\r\nFrom: a@b.com\r\nSubject: S\r\n\r\nBody\r\n")
            cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                def _make_ok_popen(*args, **kwargs):
                    p = MagicMock()
                    p.stdout = io.BytesIO(b"ok")
                    p.stderr = io.BytesIO(b"")
                    p.returncode = 0
                    p.wait.return_value = 0
                    return p

                with patch("mail2mcp.subprocess.Popen", side_effect=_make_ok_popen) as mock_popen:
                    mail2mcp.run_convert(
                        "-fakeflag.mbox",
                        "-dest.eml",
                        target_format="eml",
                        audit_log="-audit.csv",
                    )
                    cmd = mock_popen.call_args[0][0]
                    # Neither positional source, destination, nor --audit-log value starts with '-'
                    self.assertFalse(cmd[3].startswith("-"))
                    self.assertFalse(cmd[4].startswith("-"))
                    audit_idx = cmd.index("--audit-log")
                    self.assertFalse(cmd[audit_idx + 1].startswith("-"))

                    # run_split (eml/mbox positional and pst flag forms) must also never pass leading-'-' paths
                    mail2mcp.run_split("-fakeflag.mbox", "-split-out", target_format="eml")
                    split_cmd = mock_popen.call_args[0][0]
                    self.assertFalse(split_cmd[3].startswith("-"))
                    self.assertFalse(split_cmd[4].startswith("-"))

                with patch("mail2mcp.get_system_info", return_value={"pst_export_supported_locally": True}):
                    with patch("mail2mcp.subprocess.Popen", side_effect=_make_ok_popen) as mock_popen:
                        mail2mcp.run_split("-fakeflag.mbox", "-split-pst", target_format="pst")
                        pst_cmd = mock_popen.call_args[0][0]
                        self.assertFalse(pst_cmd[pst_cmd.index("--src") + 1].startswith("-"))
                        self.assertFalse(pst_cmd[pst_cmd.index("--out-dir") + 1].startswith("-"))

                with self.assertRaises(ValueError):
                    mail2mcp.run_convert(dash_src, os.path.join(tmpdir, "out.eml"), target_format="eml", since="--evil")
                with self.assertRaises(ValueError):
                    mail2mcp.run_convert(dash_src, os.path.join(tmpdir, "out.eml"), target_format="eml", until="--evil")
                with self.assertRaises(ValueError):
                    mail2mcp.run_convert(dash_src, os.path.join(tmpdir, "out.eml"), target_format="eml", since="2026-01-01\n--evil")
                with self.assertRaises(ValueError):
                    mail2mcp.run_split(dash_src, os.path.join(tmpdir, "out"), split_by="--evil")
            finally:
                os.chdir(cwd)

    def test_handle_jsonrpc_unknown_method(self):
        req = {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "invalid_method",
        }
        resp = mail2mcp.handle_jsonrpc(req)
        self.assertIsNotNone(resp)
        self.assertEqual(resp["error"]["code"], -32601)

    def test_handle_jsonrpc_invalid_arguments_and_unknown_tool(self):
        bad_args_resp = mail2mcp.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 100,
                "method": "tools/call",
                "params": {"name": "mail2mail_info", "arguments": "not_object"},
            }
        )
        self.assertIsNotNone(bad_args_resp)
        self.assertEqual(bad_args_resp["error"]["code"], -32602)

        unknown_tool_resp = mail2mcp.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 101,
                "method": "tools/call",
                "params": {"name": "__nonexistent_mail2mail_tool", "arguments": {}},
            }
        )
        self.assertIsNotNone(unknown_tool_resp)
        self.assertEqual(unknown_tool_resp["error"]["code"], -32601)

    def test_cli_subcommand_mcp_tools(self):
        script = os.path.join(os.path.dirname(__file__), "..", "mail2mail.py")
        proc = subprocess.run(
            [sys.executable, script, "mcp", "--tools"],
            capture_output=True,
            text=True,
            check=True,
        )
        tools = json.loads(proc.stdout)
        self.assertIsInstance(tools, list)
        self.assertGreaterEqual(len(tools), 5)
        convert_tool = next(t for t in tools if t["name"] == "mail2mail_convert")
        self.assertNotIn("bates_prefix", convert_tool["inputSchema"]["properties"])

        # Verify `mail2mail.py mcp` enforces ReadOnlyOnly (-32003) by default and passes through `--allow-mutating`
        req_blocked = json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "mail2mail_convert",
                "arguments": {"source": "a.mbox", "destination": "b.eml", "confirm_destructive": True},
            },
        })
        proc_ro = subprocess.run(
            [sys.executable, script, "mcp"],
            input=req_blocked + "\n",
            capture_output=True,
            text=True,
            check=True,
        )
        resp_ro = json.loads(proc_ro.stdout.strip())
        self.assertEqual(resp_ro["error"]["code"], -32003)

        req_dry = json.dumps({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "mail2mail_convert",
                "arguments": {"source": "a.mbox", "destination": "b.eml", "dry_run": True},
            },
        })
        proc_rw = subprocess.run(
            [sys.executable, script, "mcp", "--allow-mutating"],
            input=req_dry + "\n",
            capture_output=True,
            text=True,
            check=True,
        )
        resp_rw = json.loads(proc_rw.stdout.strip())
        self.assertFalse(resp_rw["result"]["isError"])
        self.assertTrue(json.loads(resp_rw["result"]["content"][0]["text"])["dry_run"])

    def test_run_split_cli_flags(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src = os.path.join(tmpdir, "box.mbox")
            with open(src, "wb") as f:
                f.write(b"From a@b.com Fri Nov 6 10:00:00 2026\r\nFrom: a@b.com\r\nSubject: S\r\n\r\nBody\r\n")
            out_dir = os.path.join(tmpdir, "out")

            def _make_ok_popen(*args, **kwargs):
                p = MagicMock()
                p.stdout = io.BytesIO(b"ok")
                p.stderr = io.BytesIO(b"")
                p.returncode = 0
                p.wait.return_value = 0
                return p

            with patch("mail2mcp.subprocess.Popen", side_effect=_make_ok_popen) as mock_popen:
                mail2mcp.run_split(src, out_dir, split_by="year", target_format="eml")
                eml_cmd = mock_popen.call_args[0][0]
                self.assertIn("--layout", eml_cmd)
                self.assertIn("year", eml_cmd)
                self.assertNotIn("--split-by", eml_cmd)

                mail2mcp.run_split(src, out_dir, split_by="year", target_format="mbox")
                mbox_cmd = mock_popen.call_args[0][0]
                self.assertIn("--layout", mbox_cmd)
                self.assertIn("year", mbox_cmd)
                self.assertNotIn("--split-by", mbox_cmd)

            with patch("mail2mcp.get_system_info", return_value={"pst_export_supported_locally": True}):
                with patch("mail2mcp.subprocess.Popen", side_effect=_make_ok_popen) as mock_popen:
                    mail2mcp.run_split(src, out_dir, max_volume_mb=512, split_by="size", target_format="pst")
                    pst_cmd = mock_popen.call_args[0][0]
                    self.assertIn("--src", pst_cmd)
                    self.assertIn("--out-dir", pst_cmd)
                    self.assertIn("--max-pst-size", pst_cmd)
                    self.assertIn("512MB", pst_cmd)

            with patch("mail2mcp.get_system_info", return_value={"pst_export_supported_locally": False}):
                err_res = mail2mcp.run_split(src, out_dir, target_format="pst")
                self.assertEqual(err_res["status"], "error")
                self.assertEqual(err_res["error_type"], "PST_REQUIRES_OUTLOOK")

    def test_run_audit_neutralizes_csv_formulas(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src_root = os.path.join(tmpdir, "src")
            evil_dir = os.path.join(src_root, "=CMD('calc')")
            os.makedirs(evil_dir, exist_ok=True)
            eml_path = os.path.join(evil_dir, "+evil.eml")
            with open(eml_path, "wb") as f:
                f.write(b"From: a@b.com\r\nSubject: Test\r\n\r\nBody")
            csv_path = os.path.join(tmpdir, "audit.csv")
            res = mail2mcp.run_audit(src_root, output_csv=csv_path, bates_prefix="@BATES")
            self.assertEqual(res["status"], "success")
            import csv
            with open(csv_path, "r", encoding="utf-8", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 1)
            self.assertTrue(rows[0]["bates_number"].startswith("'@BATES"))
            self.assertTrue(rows[0]["folder"].startswith("'="))
            self.assertTrue(rows[0]["source_name"].startswith("'+"))

    def test_run_audit_accounts_for_error_records_in_manifest(self):
        import mail_formats
        with tempfile.TemporaryDirectory() as tmpdir:
            src_root = os.path.join(tmpdir, "src")
            os.makedirs(src_root, exist_ok=True)
            csv_path = os.path.join(tmpdir, "audit_partial.csv")
            ok_rec = mail_formats.MailRecord(
                raw_bytes=b"From: a@b.com\r\nSubject: OK\r\n\r\nHello",
                folder_parts=["Inbox"],
                source_name="ok.eml",
            )
            err_rec = mail_formats.MailRecord(
                raw_bytes=b"",
                folder_parts=["Inbox"],
                source_name="corrupt.eml",
                error="truncated archive member",
            )
            with patch("mail2mcp.mail_formats.iter_mail_records", return_value=iter([ok_rec, err_rec])):
                res = mail2mcp.run_audit(src_root, output_csv=csv_path, bates_prefix="EX")
            self.assertEqual(res["status"], "partial")
            self.assertEqual(res["total_items"], 1)
            self.assertEqual(res["failed_count"], 1)
            self.assertEqual(len(res["errors"]), 1)
            self.assertEqual(res["errors"][0]["source_name"], "corrupt.eml")
            import csv
            with open(csv_path, "r", encoding="utf-8", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["status"], "OK")
            self.assertEqual(rows[1]["status"], "FAILED")
            self.assertEqual(rows[1]["bates_number"], "FAILED")
            self.assertIn("truncated archive member", rows[1]["error"])

    def test_run_audit_rejects_symlink_output_csv(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src_root = os.path.join(tmpdir, "src")
            os.makedirs(src_root, exist_ok=True)
            target = os.path.join(tmpdir, "target.txt")
            with open(target, "w", encoding="utf-8") as f:
                f.write("KEEP")
            link = os.path.join(tmpdir, "audit.csv")
            try:
                os.symlink(target, link)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable in this environment")
            with self.assertRaises(ValueError):
                mail2mcp.run_audit(src_root, output_csv=link)
            with open(target, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "KEEP")

    def test_handle_jsonrpc_and_stdio_guard_non_dict_payloads_and_params(self):
        # Non-dict JSON payloads must return -32600 instead of raising AttributeError
        for bad_payload in ([1, 2, 3], 42, "hello", None, True):
            resp = mail2mcp.handle_jsonrpc(bad_payload)
            self.assertIsNotNone(resp)
            self.assertEqual(resp["error"]["code"], -32600)

        # Non-string method must return -32600
        resp_bad_method = mail2mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 7, "method": 123})
        self.assertEqual(resp_bad_method["error"]["code"], -32600)

        # Non-dict params must return -32602
        for bad_params in ("not_a_dict", [1, 2], 99):
            resp_bad_params = mail2mcp.handle_jsonrpc({
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": bad_params,
            })
            self.assertEqual(resp_bad_params["error"]["code"], -32602)

        # Stdio loop survives non-dict JSON lines cleanly
        script = os.path.join(os.path.dirname(__file__), "..", "mail2mcp.py")
        proc = subprocess.run(
            [sys.executable, script],
            input="[1, 2, 3]\nnull\n123\n",
            capture_output=True,
            text=True,
            check=True,
        )
        lines = [json.loads(ln) for ln in proc.stdout.strip().splitlines() if ln.strip()]
        self.assertEqual(len(lines), 3)
        for line_resp in lines:
            self.assertEqual(line_resp["error"]["code"], -32600)

    def test_subprocess_timeout_and_bounded_output(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src = os.path.join(tmpdir, "box.mbox")
            with open(src, "wb") as f:
                f.write(b"From a@b.com Fri Nov 6 10:00:00 2026\r\nFrom: a@b.com\r\nSubject: S\r\n\r\nBody\r\n")
            out_dir = os.path.join(tmpdir, "out")

            # TimeoutExpired is converted into clean RuntimeError and kills child process
            def _make_timeout_popen(*args, **kwargs):
                p = MagicMock()
                p.stdout = io.BytesIO(b"")
                p.stderr = io.BytesIO(b"")
                p.wait.side_effect = [subprocess.TimeoutExpired(cmd=["mail2mail.py"], timeout=1), 0]
                return p

            with patch("mail2mcp.subprocess.Popen", side_effect=_make_timeout_popen):
                with self.assertRaises(RuntimeError) as ctx_conv:
                    mail2mcp.run_convert(src, out_dir, target_format="eml")
                self.assertIn("timed out", str(ctx_conv.exception))

                with self.assertRaises(RuntimeError) as ctx_split:
                    mail2mcp.run_split(src, out_dir, target_format="eml")
                self.assertIn("timed out", str(ctx_split.exception))

            # Oversized stdout is truncated while streaming without unbounded buffering
            huge_proc = MagicMock()
            huge_proc.stdout = io.BytesIO(b"X" * (mail2mcp.MAX_SUBPROCESS_OUTPUT_BYTES + 1024))
            huge_proc.stderr = io.BytesIO(b"")
            huge_proc.returncode = 0
            huge_proc.wait.return_value = 0
            with patch("mail2mcp.subprocess.Popen", return_value=huge_proc):
                res = mail2mcp.run_convert(src, out_dir, target_format="eml")
                self.assertIn("...[truncated]", res["cli_output"])
                self.assertEqual(huge_proc.wait.call_args.kwargs.get("timeout"), mail2mcp.SUBPROCESS_TIMEOUT_SEC)

    def test_dry_run_only_policy_and_cli_flag_parity(self):
        # DryRunOnly allows dry_run=True preview but blocks live writes even with confirm_destructive=True
        live_req = {
            "jsonrpc": "2.0",
            "id": 201,
            "method": "tools/call",
            "params": {
                "name": "mail2mail_convert",
                "arguments": {"source": "a.mbox", "destination": "b.eml", "confirm_destructive": True},
            },
        }
        dry_req = {
            "jsonrpc": "2.0",
            "id": 202,
            "method": "tools/call",
            "params": {
                "name": "mail2mail_convert",
                "arguments": {"source": "a.mbox", "destination": "b.eml", "dry_run": True, "confirm_destructive": True},
            },
        }

        resp_live = mail2mcp.handle_jsonrpc(live_req, dry_run_only=True)
        self.assertEqual(resp_live["error"]["code"], -32003)
        self.assertIn("DryRunOnly", resp_live["error"]["message"])

        # Precedence: dry_run_only overrides allow_mutating (fail-safer)
        resp_both = mail2mcp.handle_jsonrpc(live_req, allow_mutating=True, dry_run_only=True)
        self.assertEqual(resp_both["error"]["code"], -32003)

        resp_dry = mail2mcp.handle_jsonrpc(dry_req, dry_run_only=True)
        self.assertFalse(resp_dry["result"]["isError"])
        preview = json.loads(resp_dry["result"]["content"][0]["text"])
        self.assertTrue(preview["dry_run"])
        self.assertFalse(preview["applied"])
        self.assertNotIn("confirm_destructive", preview["arguments"])

        # End-to-end CLI check via both mail2mcp.py and mail2mail.py mcp
        mcp_script = os.path.join(os.path.dirname(__file__), "..", "mail2mcp.py")
        main_script = os.path.join(os.path.dirname(__file__), "..", "mail2mail.py")
        payload = json.dumps(live_req) + "\n" + json.dumps(dry_req) + "\n"
        for cmd in (
            [sys.executable, mcp_script, "--dry-run-only"],
            [sys.executable, main_script, "mcp", "--allow-mutating", "--dry-run-only"],
        ):
            proc = subprocess.run(cmd, input=payload, capture_output=True, text=True, check=True)
            resps = [json.loads(ln) for ln in proc.stdout.strip().splitlines() if ln.strip()]
            self.assertEqual(len(resps), 2)
            self.assertEqual(resps[0]["error"]["code"], -32003)
            self.assertFalse(resps[1]["result"]["isError"])
            self.assertTrue(json.loads(resps[1]["result"]["content"][0]["text"])["dry_run"])

    def test_initialize_advertises_guap_rollback_and_exact_8_tools(self):
        init_resp = mail2mcp.handle_jsonrpc({
            "jsonrpc": "2.0",
            "id": 300,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        })
        self.assertTrue(init_resp["result"]["capabilities"]["experimental"]["guapRollback"])
        tools = mail2mcp.get_tools_manifest()
        self.assertEqual(len(tools), 8)

    def test_schema_validation_precedence_and_bool_int_guards(self):
        # -32003 policy check MUST precede -32602 schema validation
        for kwargs, args in [
            ({}, {"source": 123}),
            ({"dry_run_only": True}, {"source": 123}),
            ({"allow_mutating": True}, {"source": 123, "confirm_destructive": "false"}),
        ]:
            resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 301,
                    "method": "tools/call",
                    "params": {"name": "mail2mail_convert", "arguments": args},
                },
                **kwargs,
            )
            self.assertEqual(resp["error"]["code"], -32003, f"expected -32003 for {kwargs} / {args}: {resp}")

        # dry_run=True MUST NOT bypass schema validation (-32602)
        for tool_name, bad_args in [
            ("mail2mail_sniff", {}),
            ("mail2mail_sniff", {"path": None}),
            ("mail2mail_convert", {"source": "a.mbox", "dry_run": True}),
            ("mail2mail_convert", {"source": "a.mbox", "destination": "b.eml", "target_format": "zip", "dry_run": True}),
            ("mail2mail_split", {"source": "a.mbox", "destination_dir": "out", "max_volume_mb": 0, "dry_run": True}),
            ("mail2mail_split", {"source": "a.mbox", "destination_dir": "out", "max_volume_mb": -5, "dry_run": True}),
            ("mail2mail_split", {"source": "a.mbox", "destination_dir": "out", "max_volume_mb": True, "dry_run": True}),
            ("mail2mail_split", {"source": "a.mbox", "destination_dir": "out", "max_volume_mb": False, "dry_run": True}),
            ("mail2mail_split", {"source": "a.mbox", "destination_dir": "out", "max_volume_mb": "100", "dry_run": True}),
            ("mail2mail_split", {"source": "a.mbox", "destination_dir": "out", "max_volume_mb": 1.5, "dry_run": True}),
        ]:
            resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 302,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": bad_args},
                },
                dry_run_only=True,
            )
            self.assertEqual(resp["error"]["code"], -32602, f"expected -32602 for {tool_name} {bad_args}: {resp}")

        # Optional None is tolerated as absent, while required None is rejected
        ok_dry = mail2mcp.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 303,
                "method": "tools/call",
                "params": {
                    "name": "mail2mail_split",
                    "arguments": {
                        "source": "a.mbox",
                        "destination_dir": "out",
                        "max_volume_mb": None,
                        "target_format": None,
                        "dry_run": True,
                    },
                },
            },
            dry_run_only=True,
        )
        self.assertFalse(ok_dry["result"]["isError"])

        # Direct validator checks for enum bool!=1, minLength, minItems, items, additionalProperties
        sub_schema = {
            "type": "object",
            "properties": {
                "code": {"type": ["integer", "string"], "enum": [1, "ok"]},
                "name": {"type": "string", "minLength": 2, "maxLength": 5},
                "tags": {"type": "array", "minItems": 1, "items": {"type": "string"}},
            },
            "required": ["code"],
            "additionalProperties": False,
        }
        self.assertIsNone(mail2mcp._validate_against_schema(sub_schema, {"code": 1, "name": "ab", "tags": ["x"]}))
        self.assertIsNotNone(mail2mcp._validate_against_schema(sub_schema, {"code": True}))
        self.assertIsNotNone(mail2mcp._validate_against_schema(sub_schema, {"code": 1, "name": "a"}))
        self.assertIsNotNone(mail2mcp._validate_against_schema(sub_schema, {"code": 1, "tags": []}))
        self.assertIsNotNone(mail2mcp._validate_against_schema(sub_schema, {"code": 1, "tags": [42]}))
        self.assertIsNotNone(mail2mcp._validate_against_schema(sub_schema, {"code": 1, "extra": 1}))

    def test_guap_rollback_policy_matrix(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = os.path.join(tmpdir, "out.eml")
            snap = {
                "snapshot_id": "rb-m2m-1",
                "action": "mail2mail_convert",
                "target": target,
                "captured_at_utc": "2026-12-01T00:00:00Z",
                "before_state": {"destination": target, "dest_existed": False, "parent_existed": True},
                "restore_hint": "Remove out.eml",
                "restorable": True,
            }
            # ReadOnlyOnly -> -32003
            self.assertEqual(
                mail2mcp.handle_jsonrpc({
                    "jsonrpc": "2.0",
                    "id": 400,
                    "method": "guap/rollback",
                    "params": {"snapshot": snap, "confirm_destructive": True},
                })["error"]["code"],
                -32003,
            )
            # DryRunOnly: live -> -32003, dry_run=True -> ok
            self.assertEqual(
                mail2mcp.handle_jsonrpc(
                    {"jsonrpc": "2.0", "id": 401, "method": "guap/rollback", "params": {"snapshot": snap}},
                    dry_run_only=True,
                )["error"]["code"],
                -32003,
            )
            dry_conv = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 4019,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_convert",
                        "arguments": {
                            "source": os.path.join(tmpdir, "in.mbox"),
                            "destination": target,
                            "dry_run": True,
                        },
                    },
                },
                dry_run_only=True,
            )
            issued_dry_snap = json.loads(dry_conv["result"]["content"][0]["text"])["rollback_snapshot"]
            dry_rb = mail2mcp.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": 402, "method": "guap/rollback", "params": {"snapshot": issued_dry_snap, "dry_run": True}},
                dry_run_only=True,
            )
            self.assertEqual(dry_rb["result"]["structuredContent"]["status"], "dry_run")

            # AllowMutating without confirm_destructive -> -32003
            self.assertEqual(
                mail2mcp.handle_jsonrpc(
                    {"jsonrpc": "2.0", "id": 403, "method": "guap/rollback", "params": {"snapshot": snap}},
                    allow_mutating=True,
                )["error"]["code"],
                -32003,
            )
            # Non-restorable -> -32602 (when policy permits execution/dry-run)
            non_rest = dict(snap, restorable=False)
            self.assertEqual(
                mail2mcp.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 404,
                        "method": "guap/rollback",
                        "params": {"snapshot": non_rest, "confirm_destructive": True},
                    },
                    allow_mutating=True,
                )["error"]["code"],
                -32602,
            )
            # Policy gates (-32003) MUST precede restorable (-32602) under ReadOnlyOnly, DryRunOnly, and AllowMutating
            self.assertEqual(
                mail2mcp.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 4041,
                        "method": "guap/rollback",
                        "params": {"snapshot": non_rest, "confirm_destructive": True},
                    },
                )["error"]["code"],
                -32003,
            )
            self.assertEqual(
                mail2mcp.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 4042,
                        "method": "guap/rollback",
                        "params": {"snapshot": non_rest},
                    },
                    dry_run_only=True,
                )["error"]["code"],
                -32003,
            )
            self.assertEqual(
                mail2mcp.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 4043,
                        "method": "guap/rollback",
                        "params": {"snapshot": non_rest, "dry_run": False},
                    },
                    dry_run_only=True,
                )["error"]["code"],
                -32003,
            )
            self.assertEqual(
                mail2mcp.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 4044,
                        "method": "guap/rollback",
                        "params": {"snapshot": non_rest, "dry_run": True},
                    },
                    dry_run_only=True,
                )["error"]["code"],
                -32602,
            )
            self.assertEqual(
                mail2mcp.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 4045,
                        "method": "guap/rollback",
                        "params": {"snapshot": non_rest},
                    },
                    allow_mutating=True,
                )["error"]["code"],
                -32003,
            )
            # Unknown action -> -32601
            unk = dict(snap, action="mail2mail_unknown")
            self.assertEqual(
                mail2mcp.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 405,
                        "method": "guap/rollback",
                        "params": {"snapshot": unk, "confirm_destructive": True},
                    },
                    allow_mutating=True,
                )["error"]["code"],
                -32601,
            )

    def test_guap_rollback_roundtrips_for_convert_audit_and_split(self):
        if not os.path.exists(self.sample_mbox):
            self.skipTest("sample_mailbox.mbox not found")

        with tempfile.TemporaryDirectory() as tmpdir:
            # 1. Convert round-trip (mbox -> eml dir + audit_log)
            conv_dest = os.path.join(tmpdir, "conv_parent", "eml_out")
            audit_log = os.path.join(tmpdir, "conv_audit.csv")
            conv_resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 500,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_convert",
                        "arguments": {
                            "source": self.sample_mbox,
                            "destination": conv_dest,
                            "target_format": "eml",
                            "audit_log": audit_log,
                            "confirm_destructive": True,
                        },
                    },
                },
                allow_mutating=True,
            )
            self.assertFalse(conv_resp["result"]["isError"])
            conv_data = json.loads(conv_resp["result"]["content"][0]["text"])
            self.assertTrue(os.path.isdir(conv_dest))
            self.assertTrue(os.path.isfile(audit_log))
            conv_snap = conv_data["rollback_snapshot"]
            self.assertTrue(conv_snap["restorable"])

            rb_conv = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 501,
                    "method": "guap/rollback",
                    "params": {"snapshot": conv_snap, "confirm_destructive": True},
                },
                allow_mutating=True,
            )
            self.assertEqual(rb_conv["result"]["structuredContent"]["status"], "rolled_back")
            self.assertFalse(os.path.exists(conv_dest))
            self.assertFalse(os.path.exists(os.path.dirname(conv_dest)))
            self.assertFalse(os.path.exists(audit_log))

            # PST_REQUIRES_OUTLOOK marks rollback_snapshot non-restorable
            with patch("mail2mcp.get_system_info", return_value={"pst_export_supported_locally": False}):
                pst_resp = mail2mcp.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 502,
                        "method": "tools/call",
                        "params": {
                            "name": "mail2mail_convert",
                            "arguments": {
                                "source": self.sample_mbox,
                                "destination": os.path.join(tmpdir, "out.pst"),
                                "target_format": "pst",
                                "confirm_destructive": True,
                            },
                        },
                    },
                    allow_mutating=True,
                )
            pst_data = json.loads(pst_resp["result"]["content"][0]["text"])
            self.assertEqual(pst_data["error_type"], "PST_REQUIRES_OUTLOOK")
            self.assertFalse(pst_data["rollback_snapshot"]["restorable"])

            # 2. Audit round-trip (pre-existing CSV restored + read-only audit omits snapshot)
            ro_audit = mail2mcp.handle_jsonrpc({
                "jsonrpc": "2.0",
                "id": 503,
                "method": "tools/call",
                "params": {"name": "mail2mail_audit", "arguments": {"path": self.sample_mbox}},
            })
            self.assertNotIn("rollback_snapshot", json.loads(ro_audit["result"]["content"][0]["text"]))

            csv_path = os.path.join(tmpdir, "existing_audit.csv")
            with open(csv_path, "w", encoding="utf-8") as f:
                f.write("PREVIOUS,CSV\n")
            audit_resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 504,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_audit",
                        "arguments": {
                            "path": self.sample_mbox,
                            "output_csv": csv_path,
                            "confirm_destructive": True,
                        },
                    },
                },
                allow_mutating=True,
            )
            audit_data = json.loads(audit_resp["result"]["content"][0]["text"])
            with open(csv_path, "r", encoding="utf-8") as f:
                self.assertNotEqual(f.read(), "PREVIOUS,CSV\n")
            rb_audit = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 505,
                    "method": "guap/rollback",
                    "params": {"snapshot": audit_data["rollback_snapshot"], "confirm_destructive": True},
                },
                allow_mutating=True,
            )
            self.assertEqual(rb_audit["result"]["structuredContent"]["status"], "rolled_back")
            with open(csv_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "PREVIOUS,CSV\n")

            # 3. Split round-trip (new destination_dir removed on live rollback)
            split_dir = os.path.join(tmpdir, "split_rb_out")
            split_resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 506,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_split",
                        "arguments": {
                            "source": self.sample_mbox,
                            "destination_dir": split_dir,
                            "max_volume_mb": 5,
                            "target_format": "mbox",
                            "confirm_destructive": True,
                        },
                    },
                },
                allow_mutating=True,
            )
            split_data = json.loads(split_resp["result"]["content"][0]["text"])
            self.assertTrue(os.path.isdir(split_dir))
            self.assertGreater(len(split_data["rollback_snapshot"]["before_state"]["created_entries"]), 0)

            rb_split_dry = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 507,
                    "method": "guap/rollback",
                    "params": {"snapshot": split_data["rollback_snapshot"], "dry_run": True},
                },
                allow_mutating=True,
            )
            self.assertEqual(rb_split_dry["result"]["structuredContent"]["status"], "dry_run")
            self.assertTrue(os.path.isdir(split_dir))

            rb_split = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 508,
                    "method": "guap/rollback",
                    "params": {"snapshot": split_data["rollback_snapshot"], "confirm_destructive": True},
                },
                allow_mutating=True,
            )
            self.assertEqual(rb_split["result"]["structuredContent"]["status"], "rolled_back")
            self.assertFalse(os.path.exists(split_dir))

    def test_handle_jsonrpc_validate_read_only_and_schema(self):
        # mail2mail_validate is read-only and allowed under default ReadOnlyOnly policy
        req = {
            "jsonrpc": "2.0",
            "id": 600,
            "method": "tools/call",
            "params": {
                "name": "mail2mail_validate",
                "arguments": {
                    "path": self.sample_mbox,
                    "expected_format": "mbox",
                    "strict": False,
                },
            },
        }
        resp = mail2mcp.handle_jsonrpc(req)
        self.assertIsNotNone(resp)
        self.assertFalse(resp["result"]["isError"])
        data = json.loads(resp["result"]["content"][0]["text"])
        self.assertTrue(data["valid"])
        self.assertEqual(data["detected_format"], "MBOX")
        self.assertEqual(data["summary"]["total_messages"], 3)

        # Schema validation rejects invalid expected_format enum and invalid max_issues
        for bad_args in (
            {},
            {"path": self.sample_mbox, "expected_format": "not_a_format"},
            {"path": self.sample_mbox, "max_issues": 0},
            {"path": self.sample_mbox, "strict": "yes"},
        ):
            bad_resp = mail2mcp.handle_jsonrpc({
                "jsonrpc": "2.0",
                "id": 601,
                "method": "tools/call",
                "params": {"name": "mail2mail_validate", "arguments": bad_args},
            })
            self.assertEqual(bad_resp["error"]["code"], -32602)

        # Post-conversion validate with source_path via MCP
        with tempfile.TemporaryDirectory() as tmpdir:
            eml_out = os.path.join(tmpdir, "eml_out")
            conv_resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 602,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_convert",
                        "arguments": {
                            "source": self.sample_mbox,
                            "destination": eml_out,
                            "target_format": "eml",
                            "confirm_destructive": True,
                        },
                    },
                },
                allow_mutating=True,
            )
            self.assertFalse(conv_resp["result"]["isError"])

            val_resp = mail2mcp.handle_jsonrpc({
                "jsonrpc": "2.0",
                "id": 603,
                "method": "tools/call",
                "params": {
                    "name": "mail2mail_validate",
                    "arguments": {
                        "path": eml_out,
                        "expected_format": "eml_tree",
                        "source_path": self.sample_mbox,
                    },
                },
            })
            self.assertFalse(val_resp["result"]["isError"])
            vdata = json.loads(val_resp["result"]["content"][0]["text"])
            self.assertTrue(vdata["valid"])
            self.assertTrue(vdata["reconciliation"]["passed"])
            self.assertEqual(vdata["reconciliation"]["missing_count"], 0)

    def test_handle_jsonrpc_batch_policy_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_eml = os.path.join(tmpdir, "batch_eml")
            manifest_path = os.path.join(tmpdir, "batch.json")
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "name": "MCP Batch Test",
                        "jobs": [
                            {
                                "id": "j1",
                                "source": self.sample_mbox,
                                "target": out_eml,
                                "target_format": "eml",
                            }
                        ],
                    },
                    f,
                )

            # Blocked under default ReadOnlyOnly policy
            refused = mail2mcp.handle_jsonrpc({
                "jsonrpc": "2.0",
                "id": 700,
                "method": "tools/call",
                "params": {"name": "mail2mail_batch", "arguments": {"manifest_path": manifest_path}},
            })
            self.assertEqual(refused["error"]["code"], -32003)

            # Dry-run allowed under DryRunOnly
            dry = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 701,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_batch",
                        "arguments": {"manifest_path": manifest_path, "dry_run": True},
                    },
                },
                dry_run_only=True,
            )
            self.assertFalse(dry["result"]["isError"])
            self.assertFalse(os.path.exists(out_eml))

            # Live execution under AllowMutating + confirm_destructive, then rollback
            live = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 702,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_batch",
                        "arguments": {
                            "manifest_path": manifest_path,
                            "validate_after": True,
                            "confirm_destructive": True,
                        },
                    },
                },
                allow_mutating=True,
            )
            self.assertFalse(live["result"]["isError"])
            ldata = json.loads(live["result"]["content"][0]["text"])
            self.assertEqual(ldata["status"], "success")
            self.assertTrue(os.path.isdir(out_eml))
            self.assertTrue(ldata["rollback_snapshot"]["restorable"])

            rb = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 703,
                    "method": "guap/rollback",
                    "params": {"snapshot": ldata["rollback_snapshot"], "confirm_destructive": True},
                },
                allow_mutating=True,
            )
            self.assertEqual(rb["result"]["structuredContent"]["status"], "rolled_back")
            self.assertFalse(os.path.exists(out_eml))

    def test_handle_jsonrpc_tools_call_export_csv_policy_dry_run_and_rollback(self):
        sample_jmap = os.path.join(self.samples_dir, "jmap_logs", "fastmail_sync_with_errors.jsonl")
        sample_batch = os.path.join(self.samples_dir, "batch", "sample_batch_queue_report.json")
        if not (os.path.exists(sample_jmap) and os.path.exists(sample_batch)):
            self.skipTest("Sample JMAP log or batch queue fixture not present")

        with tempfile.TemporaryDirectory() as tmpdir:
            jmap_csv = os.path.join(tmpdir, "jmap_export.csv")
            batch_csv = os.path.join(tmpdir, "batch_export.csv")

            # Refused under default ReadOnlyOnly policy
            refused = mail2mcp.handle_jsonrpc({
                "jsonrpc": "2.0",
                "id": 800,
                "method": "tools/call",
                "params": {
                    "name": "mail2mail_export_csv",
                    "arguments": {
                        "kind": "jmap_log",
                        "input_path": sample_jmap,
                        "output_path": jmap_csv,
                        "confirm_destructive": True,
                    },
                },
            })
            self.assertEqual(refused["error"]["code"], -32003)
            self.assertFalse(os.path.exists(jmap_csv))

            # Allowed with dry_run=True under DryRunOnly without writing file
            dry = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 801,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_export_csv",
                        "arguments": {
                            "kind": "jmap_log",
                            "input_path": sample_jmap,
                            "output_path": jmap_csv,
                            "dry_run": True,
                        },
                    },
                },
                dry_run_only=True,
            )
            self.assertFalse(dry["result"]["isError"])
            self.assertTrue(json.loads(dry["result"]["content"][0]["text"])["dry_run"])
            self.assertFalse(os.path.exists(jmap_csv))

            # Live JMAP log export under AllowMutating + confirm_destructive, then rollback
            live_jmap = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 802,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_export_csv",
                        "arguments": {
                            "kind": "jmap_log",
                            "input_path": sample_jmap,
                            "output_path": jmap_csv,
                            "level": "ERROR",
                            "confirm_destructive": True,
                        },
                    },
                },
                allow_mutating=True,
            )
            self.assertFalse(live_jmap["result"]["isError"])
            jdata = json.loads(live_jmap["result"]["content"][0]["text"])
            self.assertEqual(jdata["status"], "success")
            self.assertGreater(jdata["rows_exported"], 0)
            self.assertTrue(os.path.isfile(jmap_csv))
            self.assertTrue(jdata["rollback_snapshot"]["restorable"])

            rb = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 803,
                    "method": "guap/rollback",
                    "params": {"snapshot": jdata["rollback_snapshot"], "confirm_destructive": True},
                },
                allow_mutating=True,
            )
            self.assertEqual(rb["result"]["structuredContent"]["status"], "rolled_back")
            self.assertFalse(os.path.exists(jmap_csv))

            # Live batch queue export with status filter
            live_batch = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 804,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_export_csv",
                        "arguments": {
                            "kind": "batch_queue",
                            "input_path": sample_batch,
                            "output_path": batch_csv,
                            "status": "failed",
                            "confirm_destructive": True,
                        },
                    },
                },
                allow_mutating=True,
            )
            self.assertFalse(live_batch["result"]["isError"])
            bdata = json.loads(live_batch["result"]["content"][0]["text"])
            self.assertEqual(bdata["status"], "success")
            self.assertEqual(bdata["kind"], "batch_queue")
            self.assertGreater(bdata["rows_exported"], 0)
            self.assertTrue(os.path.isfile(batch_csv))

    def test_guap_rollback_snapshot_authentication_and_replay_protection(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src_mbox = os.path.join(tmpdir, "src.mbox")
            with open(src_mbox, "wb") as f:
                f.write(b"From a@b.com Fri Nov 6 10:00:00 2026\r\nFrom: a@b.com\r\nSubject: S\r\n\r\nBody\r\n")

            victim = os.path.join(tmpdir, "victim.eml")
            with open(victim, "wb") as f:
                f.write(b"keep me")

            # 1. Forged snapshots (never server-issued, missing, or non-string snapshot_id) -> -32003
            base_forged = {
                "snapshot_id": "rb-forged-9999",
                "action": "mail2mail_convert",
                "target": victim,
                "captured_at_utc": "2026-12-01T00:00:00Z",
                "before_state": {"destination": victim, "dest_existed": False, "parent_existed": True},
                "restore_hint": "Remove victim.eml",
                "restorable": True,
            }
            for rb_params, kwargs in [
                ({"snapshot": base_forged, "dry_run": True}, {"dry_run_only": True}),
                ({"snapshot": base_forged, "confirm_destructive": True}, {"allow_mutating": True}),
                ({"snapshot": {k: v for k, v in base_forged.items() if k != "snapshot_id"}, "confirm_destructive": True}, {"allow_mutating": True}),
                ({"snapshot": dict(base_forged, snapshot_id=None), "confirm_destructive": True}, {"allow_mutating": True}),
                ({"snapshot": dict(base_forged, snapshot_id=""), "confirm_destructive": True}, {"allow_mutating": True}),
                ({"snapshot": dict(base_forged, snapshot_id=123), "confirm_destructive": True}, {"allow_mutating": True}),
                ({"snapshot": dict(base_forged, snapshot_id={}), "confirm_destructive": True}, {"allow_mutating": True}),
            ]:
                resp = mail2mcp.handle_jsonrpc(
                    {"jsonrpc": "2.0", "id": 900, "method": "guap/rollback", "params": rb_params},
                    **kwargs,
                )
                self.assertEqual(resp["error"]["code"], -32003, f"expected -32003 for {rb_params}: {resp}")
            self.assertTrue(os.path.exists(victim))

            # 2. Dry-run-issued snapshot works for dry_run=True preview, rejected (-32003) on live rollback
            dry_target = os.path.join(tmpdir, "dry_out")
            dry_resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 901,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_convert",
                        "arguments": {"source": src_mbox, "destination": dry_target, "dry_run": True},
                    },
                },
                dry_run_only=True,
            )
            dry_snap = json.loads(dry_resp["result"]["content"][0]["text"])["rollback_snapshot"]

            dry_preview = mail2mcp.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": 902, "method": "guap/rollback", "params": {"snapshot": dry_snap, "dry_run": True}},
                allow_mutating=True,
            )
            self.assertEqual(dry_preview["result"]["structuredContent"]["status"], "dry_run")

            os.makedirs(dry_target, exist_ok=True)
            dry_on_live = mail2mcp.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": 903, "method": "guap/rollback", "params": {"snapshot": dry_snap, "confirm_destructive": True}},
                allow_mutating=True,
            )
            self.assertEqual(dry_on_live["error"]["code"], -32003)
            self.assertTrue(os.path.isdir(dry_target))

            # 3. Live-issued snapshot: reject tampered variants (-32003), allow dry-run->live, reject replay (-32003)
            conv_dest = os.path.join(tmpdir, "live_eml_out")
            live_resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 904,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_convert",
                        "arguments": {
                            "source": src_mbox,
                            "destination": conv_dest,
                            "target_format": "eml",
                            "confirm_destructive": True,
                        },
                    },
                },
                allow_mutating=True,
            )
            self.assertFalse(live_resp["result"]["isError"])
            live_snap = json.loads(live_resp["result"]["content"][0]["text"])["rollback_snapshot"]
            self.assertTrue(os.path.isdir(conv_dest))

            tamper_dest = json.loads(json.dumps(live_snap))
            tamper_dest["before_state"]["destination"] = victim

            tamper_target = json.loads(json.dumps(live_snap))
            tamper_target["target"] = victim

            tamper_hint = json.loads(json.dumps(live_snap))
            tamper_hint["restore_hint"] = "tampered"

            tamper_extra = json.loads(json.dumps(live_snap))
            tamper_extra["extra"] = True

            tamper_bool_int = json.loads(json.dumps(live_snap))
            tamper_bool_int["before_state"]["dest_existed"] = 0

            for bad_snap in (tamper_dest, tamper_target, tamper_hint, tamper_extra, tamper_bool_int):
                bad_rb = mail2mcp.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 905,
                        "method": "guap/rollback",
                        "params": {"snapshot": bad_snap, "confirm_destructive": True},
                    },
                    allow_mutating=True,
                )
                self.assertEqual(bad_rb["error"]["code"], -32003)
            self.assertTrue(os.path.exists(victim))
            self.assertTrue(os.path.isdir(conv_dest))

            # Untampered dry_run preview succeeds without consuming snapshot
            live_dry_rb = mail2mcp.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": 906, "method": "guap/rollback", "params": {"snapshot": live_snap, "dry_run": True}},
                allow_mutating=True,
            )
            self.assertEqual(live_dry_rb["result"]["structuredContent"]["status"], "dry_run")
            self.assertTrue(os.path.isdir(conv_dest))

            # Untampered live rollback succeeds and pops snapshot
            live_rb = mail2mcp.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": 907, "method": "guap/rollback", "params": {"snapshot": live_snap, "confirm_destructive": True}},
                allow_mutating=True,
            )
            self.assertEqual(live_rb["result"]["structuredContent"]["status"], "rolled_back")
            self.assertFalse(os.path.exists(conv_dest))

            # Post-rollback replay must fail (-32003) even if destination is recreated
            os.makedirs(conv_dest, exist_ok=True)
            for replay_params in (
                {"snapshot": live_snap, "confirm_destructive": True},
                {"snapshot": live_snap, "dry_run": True},
            ):
                replay_rb = mail2mcp.handle_jsonrpc(
                    {"jsonrpc": "2.0", "id": 908, "method": "guap/rollback", "params": replay_params},
                    allow_mutating=True,
                )
                self.assertEqual(replay_rb["error"]["code"], -32003)
            self.assertTrue(os.path.isdir(conv_dest))

            # 4. Bounded registry evicts oldest entry beyond _MAX_ISSUED_SNAPSHOTS (1024)
            issued_snaps = []
            for idx in range(mail2mcp._MAX_ISSUED_SNAPSHOTS + 1):
                r = mail2mcp.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 1000 + idx,
                        "method": "tools/call",
                        "params": {
                            "name": "mail2mail_convert",
                            "arguments": {
                                "source": src_mbox,
                                "destination": os.path.join(tmpdir, f"bounded_{idx}"),
                                "dry_run": True,
                            },
                        },
                    },
                    dry_run_only=True,
                )
                issued_snaps.append(json.loads(r["result"]["content"][0]["text"])["rollback_snapshot"])
            self.assertEqual(len(mail2mcp._ISSUED_SNAPSHOTS), mail2mcp._MAX_ISSUED_SNAPSHOTS)

            evicted_rb = mail2mcp.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": 909, "method": "guap/rollback", "params": {"snapshot": issued_snaps[0], "dry_run": True}},
                dry_run_only=True,
            )
            self.assertEqual(evicted_rb["error"]["code"], -32003)

            latest_rb = mail2mcp.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": 910, "method": "guap/rollback", "params": {"snapshot": issued_snaps[-1], "dry_run": True}},
                dry_run_only=True,
            )
            self.assertEqual(latest_rb["result"]["structuredContent"]["status"], "dry_run")

    def test_mcp_bounded_subprocess_concurrency_cap_and_recursion_error_resilience(self):
        # 1. Streaming bounded subprocess capture truncates oversized output without unbounded buffering
        out = mail2mcp._run_cli_subprocess(
            [sys.executable, "-c", "import sys; sys.stdout.write('A' * 350000)"],
            "bounded_test",
        )
        self.assertTrue(out.endswith("...[truncated]"))
        self.assertLessEqual(len(out), mail2mcp.MAX_SUBPROCESS_OUTPUT_BYTES + 32)

        # 2. concurrency > 64 rejected by MCP schema (-32602)
        bad_conc = mail2mcp.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 920,
                "method": "tools/call",
                "params": {
                    "name": "mail2mail_batch",
                    "arguments": {"manifest_path": "batch.json", "concurrency": 10000, "dry_run": True},
                },
            },
            dry_run_only=True,
        )
        self.assertEqual(bad_conc["error"]["code"], -32602)

        # 3. RecursionError in json.loads does not crash run_stdio_server (-32700)
        fake_in = io.StringIO("{}\n")
        fake_out = io.StringIO()
        with patch.object(sys, "stdin", fake_in), patch.object(sys, "stdout", fake_out), patch(
            "mail2mcp.json.loads", side_effect=RecursionError("max recursion depth exceeded")
        ):
            mail2mcp.run_stdio_server()
        err_obj = json.loads(fake_out.getvalue().strip())
        self.assertEqual(err_obj["error"]["code"], -32700)

        # 4. Deeply nested schema validation RecursionError returns -32602 instead of crashing
        with patch("mail2mcp._validate_against_schema", side_effect=RecursionError("deep")):
            rec_resp = mail2mcp.handle_jsonrpc({
                "jsonrpc": "2.0",
                "id": 921,
                "method": "tools/call",
                "params": {"name": "mail2mail_audit", "arguments": {"path": self.sample_mbox}},
            })
        self.assertEqual(rec_resp["error"]["code"], -32602)

    def test_dry_run_previews_do_not_leak_existing_file_contents(self):
        sentinel = "TOP_SECRET_DRY_RUN_SENTINEL_DO_NOT_LEAK"
        with tempfile.TemporaryDirectory() as tmpdir:
            secret_path = os.path.join(tmpdir, "secret.txt")
            with open(secret_path, "w", encoding="utf-8") as f:
                f.write(sentinel)
            new_dest = os.path.join(tmpdir, "new_out.eml")

            cases = [
                (
                    "mail2mail_convert",
                    {
                        "source": self.sample_mbox,
                        "destination": new_dest,
                        "target_format": "eml",
                        "audit_log": secret_path,
                        "dry_run": True,
                    },
                    "previous_audit_text",
                ),
                (
                    "mail2mail_audit",
                    {
                        "path": self.sample_mbox,
                        "output_csv": secret_path,
                        "dry_run": True,
                    },
                    "previous_csv_text",
                ),
                (
                    "mail2mail_export_csv",
                    {
                        "kind": "jmap_log",
                        "input_path": secret_path,
                        "output_path": secret_path,
                        "dry_run": True,
                    },
                    "previous_csv_text",
                ),
            ]
            for tool_name, arguments, field_name in cases:
                resp = mail2mcp.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 950,
                        "method": "tools/call",
                        "params": {"name": tool_name, "arguments": arguments},
                    },
                    dry_run_only=True,
                )
                self.assertFalse(resp["result"]["isError"], resp)
                raw_text = resp["result"]["content"][0]["text"]
                self.assertNotIn(sentinel, raw_text, f"{tool_name} leaked file contents in dry_run")
                payload = json.loads(raw_text)
                self.assertIsNone(payload["rollback_snapshot"]["before_state"][field_name])
                self.assertFalse(payload["rollback_snapshot"]["restorable"])

    def test_stdio_server_rejects_oversized_line_and_drains(self):
        # Unit check on _read_bounded_line draining cleanly to next line
        stream = io.StringIO('0123456789ABCDEF\n{"ok":true}\n')
        self.assertEqual(mail2mcp._read_bounded_line(stream, max_bytes=8), (None, True))
        self.assertEqual(mail2mcp._read_bounded_line(stream, max_bytes=32), ('{"ok":true}\n', False))
        self.assertEqual(mail2mcp._read_bounded_line(stream, max_bytes=32), (None, False))

        # Integration check on run_stdio_server returning -32600 and handling next valid request
        oversized = "x" * 128 + "\n"
        ping = json.dumps({"jsonrpc": "2.0", "id": 951, "method": "ping"}) + "\n"
        fake_in = io.StringIO(oversized + ping)
        fake_out = io.StringIO()
        with (
            patch.object(sys, "stdin", fake_in),
            patch.object(sys, "stdout", fake_out),
            patch.object(mail2mcp, "_MAX_RPC_LINE_BYTES", 64),
        ):
            mail2mcp.run_stdio_server()
        lines = [json.loads(ln) for ln in fake_out.getvalue().splitlines() if ln.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["error"]["code"], -32600)
        self.assertIsNone(lines[0]["id"])
        self.assertEqual(lines[1]["id"], 951)



    def test_guap_rollback_dir_cross_instance_replay_tamper_dry_run_and_symlinks(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            src_mbox = os.path.join(tmpdir, "src.mbox")
            with open(src_mbox, "wb") as f:
                f.write(b"From a@b.com Fri Nov 6 10:00:00 2026\r\nFrom: a@b.com\r\nSubject: S\r\n\r\nBody\r\n")

            rb_dir = os.path.join(tmpdir, "rollback_store")
            conv_dest = os.path.join(tmpdir, "conv_out")
            dry_dest = os.path.join(tmpdir, "dry_out")

            mail2mcp._ISSUED_SNAPSHOTS.clear()

            # Dry-run never persists a file to rollback_dir
            dry_resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1200,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_convert",
                        "arguments": {"source": src_mbox, "destination": dry_dest, "dry_run": True},
                    },
                },
                dry_run_only=True,
                rollback_dir=rb_dir,
            )
            self.assertFalse(dry_resp["result"]["isError"])
            self.assertFalse(os.path.exists(rb_dir))

            # Server A issues a live restorable snapshot
            live_resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1201,
                    "method": "tools/call",
                    "params": {
                        "name": "mail2mail_convert",
                        "arguments": {
                            "source": src_mbox,
                            "destination": conv_dest,
                            "target_format": "eml",
                            "confirm_destructive": True,
                        },
                    },
                },
                allow_mutating=True,
                rollback_dir=rb_dir,
            )
            self.assertFalse(live_resp["result"]["isError"])
            live_snap = json.loads(live_resp["result"]["content"][0]["text"])["rollback_snapshot"]
            snap_id = live_snap["snapshot_id"]
            snap_file = os.path.join(rb_dir, f"{snap_id}.rollback.json")
            self.assertTrue(os.path.isfile(snap_file))
            self.assertTrue(os.path.isdir(conv_dest))
            if os.name == "posix":
                self.assertEqual(os.stat(rb_dir).st_mode & 0o777, 0o700)
                self.assertEqual(os.stat(snap_file).st_mode & 0o777, 0o600)

            # Save Server A's in-memory state, then clear to simulate a fresh Server B
            server_a_mem = mail2mcp._ISSUED_SNAPSHOTS.copy()
            mail2mcp._ISSUED_SNAPSHOTS.clear()

            # Tampered snapshot fails -32003 without deleting persisted snapshot file
            tampered = json.loads(json.dumps(live_snap))
            tampered["restore_hint"] = "tampered"
            tampered_resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1202,
                    "method": "guap/rollback",
                    "params": {"snapshot": tampered, "confirm_destructive": True},
                },
                allow_mutating=True,
                rollback_dir=rb_dir,
            )
            self.assertEqual(tampered_resp["error"]["code"], -32003)
            self.assertTrue(os.path.isfile(snap_file))
            self.assertTrue(os.path.isdir(conv_dest))

            # Traversal / invalid snapshot_id values rejected with -32003
            for bad_id in ("../evil", "a/b", "a\\b", ".", "..", "rb-missing-0001", "bad id!"):
                bad_snap = dict(live_snap, snapshot_id=bad_id)
                bad_resp = mail2mcp.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 1203,
                        "method": "guap/rollback",
                        "params": {"snapshot": bad_snap, "confirm_destructive": True},
                    },
                    allow_mutating=True,
                    rollback_dir=rb_dir,
                )
                self.assertEqual(bad_resp["error"]["code"], -32003, f"expected -32003 for {bad_id!r}")

            # Dry-run preview on Server B succeeds without consuming snapshot file
            preview_resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1204,
                    "method": "guap/rollback",
                    "params": {"snapshot": live_snap, "dry_run": True},
                },
                allow_mutating=True,
                rollback_dir=rb_dir,
            )
            self.assertEqual(preview_resp["result"]["structuredContent"]["status"], "dry_run")
            self.assertTrue(os.path.isfile(snap_file))
            self.assertTrue(os.path.isdir(conv_dest))

            # Fresh Server B consumes live snapshot once OK and unlinks snapshot file
            consume_resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1205,
                    "method": "guap/rollback",
                    "params": {"snapshot": live_snap, "confirm_destructive": True},
                },
                allow_mutating=True,
                rollback_dir=rb_dir,
            )
            self.assertEqual(consume_resp["result"]["structuredContent"]["status"], "rolled_back")
            self.assertFalse(os.path.exists(conv_dest))
            self.assertFalse(os.path.exists(snap_file))

            # Replay on Server B fails -32003
            os.makedirs(conv_dest, exist_ok=True)
            replay_b = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1206,
                    "method": "guap/rollback",
                    "params": {"snapshot": live_snap, "confirm_destructive": True},
                },
                allow_mutating=True,
                rollback_dir=rb_dir,
            )
            self.assertEqual(replay_b["error"]["code"], -32003)
            self.assertTrue(os.path.isdir(conv_dest))

            # Even Server A with stale in-memory entry cannot replay after Server B unlinked it
            mail2mcp._ISSUED_SNAPSHOTS.clear()
            mail2mcp._ISSUED_SNAPSHOTS.update(server_a_mem)
            replay_a = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1207,
                    "method": "guap/rollback",
                    "params": {"snapshot": live_snap, "confirm_destructive": True},
                },
                allow_mutating=True,
                rollback_dir=rb_dir,
            )
            self.assertEqual(replay_a["error"]["code"], -32003)
            self.assertTrue(os.path.isdir(conv_dest))

            # Receipt limit (10 MiB) is decoupled from raw inline backup cap (4 MiB)
            self.assertEqual(mail2mcp._MAX_INLINE_BACKUP_BYTES, 4 * 1024 * 1024)
            self.assertEqual(mail2mcp._MAX_ROLLBACK_RECEIPT_BYTES, 10 * 1024 * 1024)

            # A valid receipt between 4 MiB and 10 MiB is accepted (not rejected for size)
            mid_id = "rb-midsize-1"
            mid_snap = dict(live_snap, snapshot_id=mid_id, restore_hint="x" * (4 * 1024 * 1024 + 128 * 1024))
            mail2mcp._persist_rollback_snapshot(rb_dir, mid_snap)
            self.assertGreater(os.path.getsize(os.path.join(rb_dir, f"{mid_id}.rollback.json")), mail2mcp._MAX_INLINE_BACKUP_BYTES)
            mid_resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1208,
                    "method": "guap/rollback",
                    "params": {"snapshot": mid_snap, "dry_run": True},
                },
                allow_mutating=True,
                rollback_dir=rb_dir,
            )
            self.assertEqual(mid_resp["result"]["structuredContent"]["status"], "dry_run")

            # Oversized (> 10 MiB) receipt file rejected with -32003
            big_id = "rb-oversized-1"
            big_path = os.path.join(rb_dir, f"{big_id}.rollback.json")
            with open(big_path, "wb") as f:
                f.write(b" " * (mail2mcp._MAX_ROLLBACK_RECEIPT_BYTES + 64))
            big_resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1212,
                    "method": "guap/rollback",
                    "params": {"snapshot": dict(live_snap, snapshot_id=big_id), "confirm_destructive": True},
                },
                allow_mutating=True,
                rollback_dir=rb_dir,
            )
            self.assertEqual(big_resp["error"]["code"], -32003)
            self.assertIn("size limit", big_resp["error"]["message"])

            # Atomic persist cleans temp file if os.replace fails
            tmp_test_snap = dict(live_snap, snapshot_id="rb-cleanup-1")
            with patch("mail2mcp.os.replace", side_effect=OSError("simulated replace error")):
                with self.assertRaises(OSError):
                    mail2mcp._persist_rollback_snapshot(rb_dir, tmp_test_snap)
            leftovers = [n for n in os.listdir(rb_dir) if n.startswith(".rb_") and n.endswith(".tmp")]
            self.assertEqual(leftovers, [])

            # Symlinked rollback file and symlinked rollback_dir rejected (-32003)
            if hasattr(os, "symlink"):
                real_dir = os.path.join(tmpdir, "real_rb")
                os.makedirs(real_dir, exist_ok=True)
                sym_dir = os.path.join(tmpdir, "sym_rb")
                try:
                    os.symlink(real_dir, sym_dir)
                except OSError:
                    pass
                else:
                    blocked_dest = os.path.join(tmpdir, "never_created")
                    sym_conv = mail2mcp.handle_jsonrpc(
                        {
                            "jsonrpc": "2.0",
                            "id": 1209,
                            "method": "tools/call",
                            "params": {
                                "name": "mail2mail_convert",
                                "arguments": {
                                    "source": src_mbox,
                                    "destination": blocked_dest,
                                    "target_format": "eml",
                                    "confirm_destructive": True,
                                },
                            },
                        },
                        allow_mutating=True,
                        rollback_dir=sym_dir,
                    )
                    self.assertEqual(sym_conv["error"]["code"], -32003)
                    self.assertFalse(os.path.exists(blocked_dest))

                    sym_rb = mail2mcp.handle_jsonrpc(
                        {
                            "jsonrpc": "2.0",
                            "id": 1210,
                            "method": "guap/rollback",
                            "params": {"snapshot": live_snap, "confirm_destructive": True},
                        },
                        allow_mutating=True,
                        rollback_dir=sym_dir,
                    )
                    self.assertEqual(sym_rb["error"]["code"], -32003)

                sym_id = "rb-symlink-1"
                target_snap = dict(live_snap, snapshot_id=sym_id)
                real_snap_file = os.path.join(tmpdir, "real_snap.json")
                with open(real_snap_file, "w", encoding="utf-8") as f:
                    json.dump(target_snap, f)
                sym_snap_path = os.path.join(rb_dir, f"{sym_id}.rollback.json")
                try:
                    os.symlink(real_snap_file, sym_snap_path)
                except OSError:
                    pass
                else:
                    sym_file_rb = mail2mcp.handle_jsonrpc(
                        {
                            "jsonrpc": "2.0",
                            "id": 1211,
                            "method": "guap/rollback",
                            "params": {"snapshot": target_snap, "confirm_destructive": True},
                        },
                        allow_mutating=True,
                        rollback_dir=rb_dir,
                    )
                    self.assertEqual(sym_file_rb["error"]["code"], -32003)
                    self.assertTrue(os.path.isfile(real_snap_file))

    def test_cli_rollback_dir_flag_and_cross_process_roundtrip(self):
        mcp_script = os.path.join(os.path.dirname(__file__), "..", "mail2mcp.py")
        main_script = os.path.join(os.path.dirname(__file__), "..", "mail2mail.py")

        # Missing or empty --rollback-dir fails cleanly with exit code 2
        for bad_argv in (["--rollback-dir"], ["--rollback-dir="], ["--rollback-dir", "   "]):
            proc_bad = subprocess.run(
                [sys.executable, mcp_script, *bad_argv],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_bad.returncode, 2)

        with tempfile.TemporaryDirectory() as tmpdir:
            src_mbox = os.path.join(tmpdir, "src.mbox")
            with open(src_mbox, "wb") as f:
                f.write(b"From a@b.com Fri Nov 6 10:00:00 2026\r\nFrom: a@b.com\r\nSubject: S\r\n\r\nBody\r\n")
            rb_dir = os.path.join(tmpdir, "proc_rb")
            out_dir = os.path.join(tmpdir, "proc_eml_out")

            if hasattr(os, "symlink"):
                sym_rb = os.path.join(tmpdir, "sym_cli_rb")
                os.makedirs(rb_dir, exist_ok=True)
                try:
                    os.symlink(rb_dir, sym_rb)
                except OSError:
                    pass
                else:
                    proc_sym = subprocess.run(
                        [sys.executable, mcp_script, "--rollback-dir", sym_rb],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(proc_sym.returncode, 2)

            # Process A (via `mail2mail.py mcp`) converts and persists snapshot
            conv_req = json.dumps({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "mail2mail_convert",
                    "arguments": {
                        "source": src_mbox,
                        "destination": out_dir,
                        "target_format": "eml",
                        "confirm_destructive": True,
                    },
                },
            }) + "\n"
            proc_a = subprocess.run(
                [sys.executable, main_script, "mcp", "--allow-mutating", "--rollback-dir", rb_dir],
                input=conv_req,
                capture_output=True,
                text=True,
                check=True,
            )
            resp_a = json.loads(proc_a.stdout.strip())
            self.assertFalse(resp_a["result"]["isError"])
            snap = json.loads(resp_a["result"]["content"][0]["text"])["rollback_snapshot"]
            self.assertTrue(os.path.isdir(out_dir))

            # Process B (via `mail2mcp.py --rollback-dir=...`) consumes snapshot once, replay fails -32003
            rb_req = json.dumps({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "guap/rollback",
                "params": {"snapshot": snap, "confirm_destructive": True},
            }) + "\n"
            replay_req = json.dumps({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "guap/rollback",
                "params": {"snapshot": snap, "confirm_destructive": True},
            }) + "\n"
            proc_b = subprocess.run(
                [sys.executable, mcp_script, "--allow-mutating", f"--rollback-dir={rb_dir}"],
                input=rb_req + replay_req,
                capture_output=True,
                text=True,
                check=True,
            )
            resps_b = [json.loads(ln) for ln in proc_b.stdout.strip().splitlines() if ln.strip()]
            self.assertEqual(len(resps_b), 2)
            self.assertEqual(resps_b[0]["result"]["structuredContent"]["status"], "rolled_back")
            self.assertFalse(os.path.exists(out_dir))
            self.assertEqual(resps_b[1]["error"]["code"], -32003)

    def test_all_tools_reject_additional_properties_and_convert_rollback_symlink_guard(self):
        # Every tool rejects unknown properties with -32602 (after policy checks)
        cases = [
            ("mail2mail_info", {"unexpected": True}, {}),
            ("mail2mail_sniff", {"path": self.sample_mbox, "unexpected": True}, {}),
            ("mail2mail_validate", {"path": self.sample_mbox, "unexpected": True}, {}),
            ("mail2mail_convert", {"source": "a.mbox", "destination": "b.eml", "dry_run": True, "unexpected": True}, {"dry_run_only": True}),
            ("mail2mail_audit", {"path": self.sample_mbox, "unexpected": True}, {}),
            ("mail2mail_split", {"source": "a.mbox", "destination_dir": "out", "dry_run": True, "unexpected": True}, {"dry_run_only": True}),
            ("mail2mail_batch", {"manifest_path": "batch.json", "dry_run": True, "unexpected": True}, {"dry_run_only": True}),
            ("mail2mail_export_csv", {"kind": "jmap_log", "input_path": "a.jsonl", "output_path": "b.csv", "dry_run": True, "unexpected": True}, {"dry_run_only": True}),
        ]
        for tool_name, arguments, kwargs in cases:
            resp = mail2mcp.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1300,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": arguments},
                },
                **kwargs,
            )
            self.assertEqual(resp["error"]["code"], -32602, f"{tool_name} failed to reject unexpected property: {resp}")
            self.assertIn("unexpected", resp["error"]["message"])

        # mail2mail_convert rollback uses symlink-safe removal and refuses symlink targets
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = os.path.join(tmpdir, "out.eml")
            snap = {
                "snapshot_id": "rb-sym-conv",
                "action": "mail2mail_convert",
                "target": dest,
                "before_state": {"destination": dest, "dest_existed": False, "parent_existed": True},
                "restorable": True,
            }
            with patch("mail2mcp._is_link_or_junction", return_value=True):
                with self.assertRaises(ValueError):
                    mail2mcp._execute_rollback(snap, dry_run=False)


if __name__ == "__main__":
    unittest.main()
