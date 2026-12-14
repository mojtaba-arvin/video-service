"""Positive and negative tests for the canonical branch naming contract."""
from __future__ import annotations
import subprocess
import sys
import unittest
from pathlib import Path
from validate_branch_name import is_valid_branch_name

SCRIPT = Path(__file__).with_name("validate_branch_name.py")

class BranchNamePolicyTests(unittest.TestCase):
    def test_main_is_the_only_human_exception(self):
        self.assertTrue(is_valid_branch_name("main"))
        self.assertTrue(is_valid_branch_name("work/issue-123-execution"))
        for name in ("develop", "master", "trunk"):
            with self.subTest(name=name):
                self.assertFalse(is_valid_branch_name(name))

    def test_every_allowed_type_accepts_issue_linked_slug(self):
        for prefix in ("feat", "fix", "test", "docs", "refactor", "perf", "ci", "build", "chore", "audit", "quality"):
            with self.subTest(prefix=prefix):
                self.assertTrue(is_valid_branch_name(f"{prefix}/issue-123-add-audio-ingestion"))

    def test_unsupported_and_legacy_prefixes_are_rejected(self):
        for name in ("feature/issue-123-new-feature", "experiment/issue-81-prototype", "ops/issue-239-harness", "work/issue-123-implementation", "work/issue-123-execution-extra", "agent/issue-123-run", "release/issue-123-release", "dependabot/pip/example-1.2.3"):
            with self.subTest(name=name):
                self.assertFalse(is_valid_branch_name(name))

    def test_missing_issue_or_slug_is_rejected(self):
        for name in ("feat/add-audio-ingestion", "feat/issue-add-audio-ingestion", "feat/issue-123", "feat/issue-123-", "feat/issue--slug"):
            with self.subTest(name=name):
                self.assertFalse(is_valid_branch_name(name))

    def test_case_whitespace_underscores_and_bad_separators_are_rejected(self):
        for name in ("Feat/issue-123-new-feature", "feat/issue-123-New-Feature", "feat/issue-123-new_feature", "feat/issue-123-new feature", "feat/issue-123--new-feature", "feat/issue-123-new-feature-", " feat/issue-123-new-feature", "feat/issue-123-new-feature ", "feat/issue-123-new-feature\n", "feat/issue-123-new-feature/extra"):
            with self.subTest(name=repr(name)):
                self.assertFalse(is_valid_branch_name(name))

    def test_cli_exit_codes_and_diagnostics(self):
        valid = subprocess.run([sys.executable, str(SCRIPT), "fix/issue-124-handle-empty-input"], text=True, capture_output=True, check=False)
        self.assertEqual(valid.returncode, 0)
        self.assertIn("valid branch name", valid.stdout)
        invalid = subprocess.run([sys.executable, str(SCRIPT), "fix/handle-empty-input"], text=True, capture_output=True, check=False)
        self.assertEqual(invalid.returncode, 1)
        self.assertIn("invalid branch name", invalid.stderr)

    def test_builtin_self_test(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--self-test"], text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("self-test passed", result.stdout)

if __name__ == "__main__":
    unittest.main()
