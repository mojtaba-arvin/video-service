#!/usr/bin/env python3
"""Unit tests for the commit-message validator."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_commit_message as policy


class CommitMessageTests(unittest.TestCase):
    def test_valid_subjects(self):
        for message in (
            "feat(api): add endpoint",
            "security(webhooks): reject unsafe redirects",
            "feat(ops,security)!: remove legacy secret transport\n\n"
            "BREAKING CHANGE: clients must use encrypted references",
            "merge: sync develop into feature branch",
        ):
            with self.subTest(message=message):
                self.assertEqual([], policy.validate_message(message))

    def test_invalid_subjects(self):
        for message in (
            "Update README.md", "Feat(api): add endpoint",
            "feature(api): add endpoint", "fix: fix stuff",
            "feat(api): add endpoint.", "feat(api): ",
            "feat(Bad_Scope): add endpoint", "feat(api): " + ("x" * 100),
        ):
            with self.subTest(message=message):
                self.assertTrue(policy.validate_message(message))

    def test_breaking_marker_requires_footer(self):
        self.assertTrue(policy.validate_message("feat(api)!: remove field"))
        self.assertEqual([], policy.validate_message(
            "feat(api)!: remove field\n\nBREAKING CHANGE: use replacement"
        ))

    def test_merge_exception_requires_multiple_parents(self):
        subject = "Merge branch 'develop' into feature/example"
        self.assertEqual([], policy.validate_message(
            subject, parents=[{"sha": "a"}, {"sha": "b"}]
        ))
        self.assertTrue(policy.validate_message(subject, parents=[{"sha": "a"}]))

    def test_invalid_non_head_commit_fails_pr(self):
        commits = [
            {"sha": "a" * 40, "commit": {"message": "feat(api): add endpoint"}},
            {"sha": "b" * 40, "commit": {"message": "bad second commit"}},
        ]
        errors = policy.validate_pr("feat(api): add endpoint", "", commits)
        self.assertTrue(any("commit 2" in error for error in errors))

    def test_invalid_pr_title_fails(self):
        commits = [{"sha": "a" * 40, "commit": {"message": "feat(api): add endpoint"}}]
        self.assertTrue(policy.validate_pr("Add endpoint", "", commits))

    def test_complete_pagination_and_fail_closed_cases(self):
        commits = [{"sha": f"{i:040x}", "commit": {"message": "feat: add item"}}
                   for i in range(250)]
        self.assertEqual(250, len(policy.collect_commits(
            250, lambda page: commits[(page-1)*100:page*100]
        )))
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            policy.collect_commits(101, lambda page: commits[:100] if page == 1 else [])
        with self.assertRaisesRegex(RuntimeError, "duplicate"):
            policy.collect_commits(2, lambda page: [commits[0], commits[0]])
        with self.assertRaisesRegex(RuntimeError, "limit"):
            policy.collect_commits(251, lambda page: [])
        with self.assertRaisesRegex(RuntimeError, "malformed"):
            policy.collect_commits(1, lambda page: {"bad": "page"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
