#!/usr/bin/env python3
"""
tests/test_batch.py — Unit tests for the configuration-based JSON batch processor (mail_batch.py).
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

import mail_batch


class TestMailBatch(unittest.TestCase):
    def setUp(self):
        self.repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        self.samples_dir = os.path.join(self.repo_root, "samples")
        self.sample_mbox = os.path.join(self.samples_dir, "mbox", "sample_mailbox.mbox")
        self.sample_eml_thread = os.path.join(self.samples_dir, "eml", "thread")
        self.sample_jmap = os.path.join(self.samples_dir, "jmap", "sample_jmap_export.json")
        self.sample_manifest = os.path.join(self.samples_dir, "batch", "sample_batch_manifest.json")

    # ------------------------------------------------------------------
    # 1. Manifest Parsing & Validation
    # ------------------------------------------------------------------
    def test_validate_manifest_shorthand_list_and_format_inference(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            raw = [
                {"source": self.sample_mbox, "target": "out_eml"},
                {"src": self.sample_eml_thread, "dest": "archive.mbox.gz"},
                {"source": self.sample_mbox, "destination": "export.pst"},
            ]
            plan = mail_batch.normalize_and_validate_manifest(raw, manifest_dir=tmpdir)
            self.assertEqual(len(plan["jobs"]), 3)
            self.assertEqual(plan["jobs"][0]["id"], "job-001")
            self.assertEqual(plan["jobs"][0]["target_format"], "eml")
            self.assertEqual(plan["jobs"][1]["target_format"], "mbox")
            self.assertEqual(plan["jobs"][2]["target_format"], "pst")
            self.assertEqual(plan["jobs"][0]["target"], os.path.join(tmpdir, "out_eml"))

    def test_validate_manifest_rejects_bad_schema_cycles_and_path_injection(self):
        # Empty jobs list
        with self.assertRaises(mail_batch.ManifestValidationError):
            mail_batch.normalize_and_validate_manifest({"jobs": []})

        # Duplicate job IDs
        with self.assertRaises(mail_batch.ManifestValidationError) as ctx:
            mail_batch.normalize_and_validate_manifest({
                "jobs": [
                    {"id": "dup", "source": "a.mbox", "target": "out1"},
                    {"id": "dup", "source": "b.mbox", "target": "out2"},
                ]
            })
        self.assertTrue(any("Duplicate job id" in e for e in ctx.exception.errors))

        # Unknown dependency
        with self.assertRaises(mail_batch.ManifestValidationError) as ctx2:
            mail_batch.normalize_and_validate_manifest({
                "jobs": [
                    {"id": "j1", "source": "a.mbox", "target": "out1", "depends_on": ["missing_id"]}
                ]
            })
        self.assertTrue(any("unknown job id" in e for e in ctx2.exception.errors))

        # Circular dependency (A -> B -> A)
        with self.assertRaises(mail_batch.ManifestValidationError) as ctx3:
            mail_batch.normalize_and_validate_manifest({
                "jobs": [
                    {"id": "a", "source": "a.mbox", "target": "out_a", "depends_on": ["b"]},
                    {"id": "b", "source": "b.mbox", "target": "out_b", "depends_on": ["a"]},
                ]
            })
        self.assertTrue(any("Circular dependency" in e for e in ctx3.exception.errors))

        # Leading dash CLI flag injection in source path
        with self.assertRaises(mail_batch.ManifestValidationError) as ctx4:
            mail_batch.normalize_and_validate_manifest({
                "jobs": [{"id": "badpath", "source": "--evil-flag", "target": "out"}]
            })
        self.assertTrue(any("cannot start with '-'" in e for e in ctx4.exception.errors))

    # ------------------------------------------------------------------
    # 2. Queued Conversions, Defaults Inheritance & Post-Validation
    # ------------------------------------------------------------------
    def test_queued_conversions_with_defaults_and_validate_after(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            eml_out = os.path.join(tmpdir, "mbox_eml")
            mbox_out = os.path.join(tmpdir, "thread.mbox.gz")
            jmap_out = os.path.join(tmpdir, "jmap_eml")
            report_path = os.path.join(tmpdir, "batch_report.json")
            audit_dir = os.path.join(tmpdir, "audits")

            manifest = {
                "name": "Multi-Format Automation Batch",
                "on_error": "continue",
                "concurrency": 2,
                "validate_after": True,
                "defaults": {
                    "dedup": "auto",
                    "audit_dir": audit_dir,
                },
                "jobs": [
                    {
                        "id": "job-mbox-eml",
                        "source": self.sample_mbox,
                        "target": eml_out,
                        "target_format": "eml",
                        "layout": "month",
                    },
                    {
                        "id": "job-eml-mbox-gz",
                        "source": self.sample_eml_thread,
                        "target": mbox_out,
                        "target_format": "mbox",
                    },
                    {
                        "id": "job-jmap-eml",
                        "source": self.sample_jmap,
                        "target": jmap_out,
                        "target_format": "eml",
                    },
                    {
                        "id": "job-disabled",
                        "enabled": False,
                        "source": "nonexistent.mbox",
                        "target": os.path.join(tmpdir, "never_created"),
                    },
                ],
            }

            rep = mail_batch.run_batch(
                manifest,
                manifest_dir=tmpdir,
                report_path=report_path,
                install_signal_handlers=False,
            )

            self.assertEqual(rep["status"], "success", rep)
            self.assertEqual(rep["summary"]["total_jobs"], 4)
            self.assertEqual(rep["summary"]["succeeded"], 3)
            self.assertEqual(rep["summary"]["skipped"], 1)
            self.assertEqual(rep["summary"]["failed"], 0)

            self.assertTrue(os.path.isdir(eml_out))
            self.assertTrue(os.path.isfile(mbox_out))
            self.assertTrue(os.path.isdir(jmap_out))
            self.assertTrue(os.path.isfile(report_path))
            self.assertTrue(os.path.isfile(os.path.join(audit_dir, "job-mbox-eml_audit.csv")))

            # Every succeeded job passed post-conversion validation with source reconciliation
            for jres in rep["jobs"]:
                if jres["status"] == "succeeded":
                    self.assertIsNotNone(jres["validation"])
                    self.assertTrue(jres["validation"]["valid"], jres)
                    self.assertTrue(jres["validation"]["reconciliation"]["passed"], jres)

    # ------------------------------------------------------------------
    # 3. Dependency Chaining & Dependency Failure Propagation
    # ------------------------------------------------------------------
    def test_dependency_chaining_and_failure_propagation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            step1_eml = os.path.join(tmpdir, "stage1_eml")
            step2_mbox = os.path.join(tmpdir, "stage2.mbox.gz")

            # Stage 2 consumes output of Stage 1 (even though listed first to verify DAG ordering)
            manifest = {
                "concurrency": 2,
                "jobs": [
                    {
                        "id": "stage2",
                        "source": step1_eml,
                        "target": step2_mbox,
                        "depends_on": ["stage1"],
                        "validate_after": True,
                    },
                    {
                        "id": "stage1",
                        "source": self.sample_mbox,
                        "target": step1_eml,
                        "target_format": "eml",
                    },
                ],
            }
            rep = mail_batch.run_batch(manifest, manifest_dir=tmpdir, install_signal_handlers=False)
            self.assertEqual(rep["status"], "success", rep)
            self.assertTrue(os.path.isfile(step2_mbox))

            # Now test dependency failure skipping downstream job
            manifest_fail = {
                "on_error": "continue",
                "jobs": [
                    {
                        "id": "bad-root",
                        "source": os.path.join(tmpdir, "missing.mbox"),
                        "target": os.path.join(tmpdir, "bad_out"),
                    },
                    {
                        "id": "downstream",
                        "source": os.path.join(tmpdir, "bad_out"),
                        "target": os.path.join(tmpdir, "downstream.mbox"),
                        "depends_on": ["bad-root"],
                    },
                    {
                        "id": "independent",
                        "source": self.sample_mbox,
                        "target": os.path.join(tmpdir, "indep_out"),
                    },
                ],
            }
            rep_fail = mail_batch.run_batch(manifest_fail, manifest_dir=tmpdir, install_signal_handlers=False)
            self.assertEqual(rep_fail["status"], "failed")
            by_id = {j["id"]: j for j in rep_fail["jobs"]}
            self.assertEqual(by_id["bad-root"]["status"], "failed")
            self.assertEqual(by_id["downstream"]["status"], "skipped")
            self.assertIn("dependency_failed", by_id["downstream"]["reason"])
            self.assertEqual(by_id["independent"]["status"], "succeeded")

    # ------------------------------------------------------------------
    # 4. Fail-Fast (on_error="stop") Policy
    # ------------------------------------------------------------------
    def test_on_error_stop_aborts_remaining_jobs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            manifest = {
                "on_error": "stop",
                "concurrency": 1,
                "jobs": [
                    {
                        "id": "first-fail",
                        "source": os.path.join(tmpdir, "does_not_exist.mbox"),
                        "target": os.path.join(tmpdir, "out1"),
                    },
                    {
                        "id": "second-aborted",
                        "source": self.sample_mbox,
                        "target": os.path.join(tmpdir, "out2"),
                    },
                ],
            }
            rep = mail_batch.run_batch(manifest, manifest_dir=tmpdir, install_signal_handlers=False)
            self.assertEqual(rep["status"], "failed")
            self.assertEqual(rep["summary"]["failed"], 1)
            self.assertEqual(rep["summary"]["aborted"], 1)
            self.assertEqual(rep["jobs"][1]["status"], "aborted")
            self.assertFalse(os.path.exists(os.path.join(tmpdir, "out2")))

    # ------------------------------------------------------------------
    # 5. Checkpointing & Resume
    # ------------------------------------------------------------------
    def test_checkpoint_and_resume_skips_completed_jobs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ckpt = os.path.join(tmpdir, "batch_ckpt.json")
            out1 = os.path.join(tmpdir, "job1_out")
            out2 = os.path.join(tmpdir, "job2_out")
            missing_src = os.path.join(tmpdir, "late_arrival.mbox")

            manifest_path = os.path.join(tmpdir, "manifest.json")
            manifest = {
                "on_error": "continue",
                "checkpoint": ckpt,
                "jobs": [
                    {"id": "j1", "source": self.sample_mbox, "target": out1},
                    {"id": "j2", "source": missing_src, "target": out2},
                ],
            }
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(manifest, f)

            # Run 1: j1 succeeds and is checkpointed; j2 fails
            r1 = mail_batch.run_batch(manifest_path, install_signal_handlers=False)
            self.assertEqual(r1["status"], "failed")
            self.assertEqual(r1["jobs"][0]["status"], "succeeded")
            self.assertEqual(r1["jobs"][1]["status"], "failed")
            self.assertTrue(os.path.isfile(ckpt))

            # Now supply missing source and resume
            with open(self.sample_mbox, "rb") as src_f, open(missing_src, "wb") as dst_f:
                dst_f.write(src_f.read())

            r2 = mail_batch.run_batch(manifest_path, resume=True, install_signal_handlers=False)
            self.assertEqual(r2["status"], "success")
            self.assertEqual(r2["jobs"][0]["status"], "skipped_completed")
            self.assertEqual(r2["jobs"][1]["status"], "succeeded")
            self.assertTrue(os.path.isdir(out2))

    # ------------------------------------------------------------------
    # 6. Dry-Run, Validate-Only, --only/--skip & CLI Exit Codes
    # ------------------------------------------------------------------
    def test_cli_validate_only_dry_run_and_exit_codes(self):
        main_script = os.path.join(self.repo_root, "mail2mail.py")

        # Validate bundled sample manifest
        proc_val = subprocess.run(
            [sys.executable, main_script, "batch", self.sample_manifest, "--validate-only", "--json"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_val.returncode, 0, proc_val.stderr)
        vdata = json.loads(proc_val.stdout)
        self.assertTrue(vdata["valid"])
        self.assertEqual(vdata["job_count"], 3)

        # Dry-run bundled sample manifest (writes nothing to batch_out/)
        proc_dry = subprocess.run(
            [sys.executable, main_script, "batch", self.sample_manifest, "--dry-run", "--json"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_dry.returncode, 0, proc_dry.stderr)
        ddata = json.loads(proc_dry.stdout)
        self.assertEqual(ddata["status"], "success")
        self.assertTrue(ddata["dry_run"])
        self.assertEqual(ddata["summary"]["succeeded"], 3)
        self.assertFalse(os.path.exists(os.path.join(self.repo_root, "batch_out")))

        # --only filter executes just one job
        with tempfile.TemporaryDirectory() as tmpdir:
            mpath = os.path.join(tmpdir, "m.json")
            out_a = os.path.join(tmpdir, "out_a")
            out_b = os.path.join(tmpdir, "out_b")
            with open(mpath, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "jobs": [
                            {"id": "alpha", "source": self.sample_mbox, "target": out_a},
                            {"id": "beta", "source": self.sample_mbox, "target": out_b},
                        ]
                    },
                    f,
                )
            proc_only = subprocess.run(
                [sys.executable, main_script, "batch", mpath, "--only", "alpha", "--json"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_only.returncode, 0, proc_only.stderr)
            odata = json.loads(proc_only.stdout)
            self.assertTrue(os.path.isdir(out_a))
            self.assertFalse(os.path.exists(out_b))
            self.assertEqual(odata["summary"]["succeeded"], 1)
            self.assertEqual(odata["summary"]["skipped"], 1)

        # Missing manifest -> exit 2
        proc_missing = subprocess.run(
            [sys.executable, main_script, "batch", os.path.join(self.samples_dir, "missing_manifest.json")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_missing.returncode, 2)


if __name__ == "__main__":
    unittest.main()
