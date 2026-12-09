#!/usr/bin/env python3
"""
tests/test_batch_shared_targets.py — R3b: jobs that share a target must be ordered.

Two jobs writing the same target with no dependency path between them can run at the
same time (concurrency > 1) and corrupt the file. Validation must reject that, while
still allowing several jobs to append to one target in a dependency chain.
"""

import os
import tempfile
import unittest

import mail_batch


class TestSharedTargetOrdering(unittest.TestCase):
    def setUp(self):
        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        self.src = os.path.join(repo_root, "samples", "mbox", "sample_mailbox.mbox")
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _validate(self, jobs):
        return mail_batch.normalize_and_validate_manifest({"jobs": jobs}, manifest_dir=self.tmpdir)

    def test_unordered_jobs_with_same_target_are_rejected(self):
        with self.assertRaises(mail_batch.ManifestValidationError) as ctx:
            self._validate([
                {"id": "a", "source": self.src, "target": "same.mbox"},
                {"id": "b", "source": self.src, "target": "same.mbox"},
            ])
        joined = " ".join(ctx.exception.errors)
        self.assertIn("same.mbox", joined)
        self.assertIn("'a'", joined)
        self.assertIn("'b'", joined)
        self.assertIn("depends_on", joined)

    def test_same_target_spelled_differently_is_still_shared(self):
        abs_target = os.path.join(self.tmpdir, "same.mbox")
        with self.assertRaises(mail_batch.ManifestValidationError):
            self._validate([
                {"id": "a", "source": self.src, "target": "same.mbox"},
                {"id": "b", "source": self.src, "target": abs_target},
                {"id": "c", "source": self.src, "target": "./sub/../same.mbox"},
            ])

    def test_shared_eml_directory_target_is_rejected(self):
        with self.assertRaises(mail_batch.ManifestValidationError):
            self._validate([
                {"id": "a", "source": self.src, "target": "out_eml"},
                {"id": "b", "source": self.src, "target": "out_eml/"},
            ])

    def test_direct_dependency_allows_shared_target(self):
        plan = self._validate([
            {"id": "a", "source": self.src, "target": "same.mbox"},
            {"id": "b", "source": self.src, "target": "same.mbox", "depends_on": "a", "append": True},
        ])
        self.assertEqual(len(plan["jobs"]), 2)

    def test_transitive_dependency_chain_allows_shared_target(self):
        # a and c share a target; c depends on a only through b.
        plan = self._validate([
            {"id": "a", "source": self.src, "target": "same.mbox"},
            {"id": "b", "source": self.src, "target": "other.mbox", "depends_on": "a"},
            {"id": "c", "source": self.src, "target": "same.mbox", "depends_on": "b", "append": True},
        ])
        self.assertEqual(len(plan["jobs"]), 3)

    def test_siblings_of_a_common_parent_are_not_ordered(self):
        # b and c both depend on a, but not on each other: they can run together.
        with self.assertRaises(mail_batch.ManifestValidationError) as ctx:
            self._validate([
                {"id": "a", "source": self.src, "target": "first.mbox"},
                {"id": "b", "source": self.src, "target": "same.mbox", "depends_on": "a"},
                {"id": "c", "source": self.src, "target": "same.mbox", "depends_on": "a"},
            ])
        joined = " ".join(ctx.exception.errors)
        self.assertIn("'b'", joined)
        self.assertIn("'c'", joined)

    def test_disabled_job_does_not_conflict(self):
        plan = self._validate([
            {"id": "a", "source": self.src, "target": "same.mbox"},
            {"id": "b", "source": self.src, "target": "same.mbox", "enabled": False},
        ])
        self.assertEqual(len(plan["jobs"]), 2)

    def test_three_jobs_one_unordered_pair_reports_only_that_pair(self):
        with self.assertRaises(mail_batch.ManifestValidationError) as ctx:
            self._validate([
                {"id": "a", "source": self.src, "target": "same.mbox"},
                {"id": "b", "source": self.src, "target": "same.mbox", "depends_on": "a", "append": True},
                {"id": "c", "source": self.src, "target": "same.mbox", "depends_on": "a", "append": True},
            ])
        shared = [e for e in ctx.exception.errors if "same.mbox" in e]
        self.assertEqual(len(shared), 1, shared)
        self.assertIn("'b'", shared[0])
        self.assertIn("'c'", shared[0])


if __name__ == "__main__":
    unittest.main()
