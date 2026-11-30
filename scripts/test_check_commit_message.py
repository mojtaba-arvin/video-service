#!/usr/bin/env python3
"""Unit tests for the commit-message validator."""
import sys
import unittest
import shutil
import subprocess
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_commit_message as policy
import check_commit_message_gate as gate


class CommitMessageTests(unittest.TestCase):
    def test_valid_subjects(self):
        for message in (
            "feat(api): add endpoint",
            "security(webhooks): reject unsafe redirects",
            "ops: consolidate durable dispatch readiness",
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
        self.assertTrue(policy.validate_message(
            "feat(api)!: remove field\nBREAKING CHANGE: not separated as a footer"
        ))
        self.assertEqual([], policy.validate_message(
            "feat(api)!: remove field\n\nBREAKING CHANGE: use replacement"
        ))

    def test_merge_exception_requires_multiple_parents(self):
        subject = "Merge branch 'develop' into feature/example"
        self.assertEqual([], policy.validate_message(
            subject, parents=[{"sha": "a"}, {"sha": "b"}]
        ))
        self.assertTrue(policy.validate_message(subject, parents=[{"sha": "a"}]))
        self.assertEqual([], policy.validate_message(
            "Merge develop and complete acceptance harness",
            parents=[{"sha": "a"}, {"sha": "b"}],
        ))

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

    def test_aggregate_gate_propagates_commit_message_failure(self):
        self.assertIsNone(gate.validate_gate_result(True, "success"))
        for result in ("failure", "cancelled", "skipped", "timed_out", "action_required"):
            with self.subTest(result=result):
                self.assertIsNotNone(gate.validate_gate_result(True, result))
        self.assertIsNone(gate.validate_gate_result(False, "skipped"))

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

    def test_local_commit_msg_hook_in_disposable_repository(self):
        source_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / ".githooks").mkdir()
            (repo / "scripts").mkdir()
            shutil.copy2(source_root / ".githooks" / "commit-msg",
                         repo / ".githooks" / "commit-msg")
            shutil.copy2(source_root / "scripts" / "check_commit_message.py",
                         repo / "scripts" / "check_commit_message.py")
            subprocess.run(["git", "config", "user.name", "Hook Test"],
                           cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "hook@example.org"],
                           cwd=repo, check=True)
            subprocess.run(["git", "config", "core.hooksPath", ".githooks"],
                           cwd=repo, check=True)
            (repo / "first.txt").write_text("valid\\n", encoding="utf-8")
            subprocess.run(["git", "add", "first.txt"], cwd=repo, check=True)
            valid = subprocess.run(
                ["git", "commit", "-m", "feat(test): exercise hook acceptance"],
                cwd=repo, capture_output=True, text=True,
            )
            self.assertEqual(0, valid.returncode, valid.stderr)
            (repo / "second.txt").write_text("invalid\\n", encoding="utf-8")
            subprocess.run(["git", "add", "second.txt"], cwd=repo, check=True)
            invalid = subprocess.run(
                ["git", "commit", "-m", "bad subject"],
                cwd=repo, capture_output=True, text=True,
            )
            self.assertNotEqual(0, invalid.returncode)
            self.assertIn("expected", invalid.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
