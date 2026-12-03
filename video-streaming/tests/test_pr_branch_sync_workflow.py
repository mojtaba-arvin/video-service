"""Guard the maintainer-only, ancestry-preserving PR sync workflow."""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]


class PullRequestBranchSyncWorkflowTests(unittest.TestCase):
    def test_workflow_is_owner_only_and_uses_expected_head_sha(self):
        workflow = (ROOT / ".github/workflows/pr-branch-sync.yml").read_text()
        self.assertIn("issue_comment:", workflow)
        self.assertIn("types: [created]", workflow)
        self.assertIn("github.event.comment.user.login == github.repository_owner", workflow)
        self.assertIn("github.event.comment.body == '/update-branch'", workflow)
        self.assertIn('"$pr_state" != "open"', workflow)
        self.assertIn('"$base_ref" != "develop"', workflow)
        self.assertIn('"$head_repo" != "$REPOSITORY"', workflow)
        self.assertIn("expected_head_sha=${head_sha}", workflow)
        self.assertIn("compare/${base_ref}...${head_sha}", workflow)
        self.assertIn('"$behind_by" == "0"', workflow)
        self.assertIn("pulls/${PR_NUMBER}/update-branch", workflow)
        self.assertIn("contents: write", workflow)
        self.assertIn("pull-requests: write", workflow)
        self.assertNotIn("actions/checkout", workflow)
        self.assertNotIn("force=true", workflow)


if __name__ == "__main__":
    unittest.main()