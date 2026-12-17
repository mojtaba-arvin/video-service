"""Guard the maintainer-only, ancestry-preserving PR sync workflow."""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]


class PullRequestBranchSyncWorkflowTests(unittest.TestCase):
    def test_workflow_is_owner_only_and_uses_a_maintainer_authored_merge(self):
        workflow = (ROOT / ".github/workflows/pr-branch-sync.yml").read_text()
        self.assertIn("issue_comment:", workflow)
        self.assertIn("types: [created]", workflow)
        self.assertIn("github.event.comment.user.login == github.repository_owner", workflow)
        self.assertIn("github.event.comment.body == '/update-branch'", workflow)
        self.assertIn("permissions: {}", workflow)
        self.assertIn("actions/create-github-app-token@bcd2ba49218906704ab6c1aa796996da409d3eb1", workflow)
        self.assertIn("PR_BRANCH_SYNC_APP_CLIENT_ID", workflow)
        self.assertIn("PR_BRANCH_SYNC_APP_PRIVATE_KEY", workflow)
        self.assertIn("permission-contents: write", workflow)
        self.assertIn("permission-pull-requests: read", workflow)
        self.assertIn("permission-workflows: write", workflow)
        self.assertIn("token: ${{ steps.app-token.outputs.token }}", workflow)
        self.assertIn("GH_TOKEN: ${{ steps.app-token.outputs.token }}", workflow)
        self.assertIn("Require the dedicated synchronization App credentials", workflow)
        self.assertNotIn("github.token", workflow)
        self.assertIn("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", workflow)
        self.assertIn("ref: ${{ github.event.repository.default_branch }}", workflow)
        self.assertIn("GIT_AUTHOR_NAME: Mojtaba Arvin", workflow)
        self.assertIn("GIT_AUTHOR_EMAIL: m.arvin@live.com", workflow)
        self.assertIn('git config user.name "$GIT_AUTHOR_NAME"', workflow)
        self.assertIn('git config user.email "$GIT_AUTHOR_EMAIL"', workflow)
        self.assertIn('git merge-base --is-ancestor "$target_sha" "$head_sha"', workflow)
        self.assertIn("git merge --no-ff --no-edit", workflow)
        self.assertIn("HEAD^1", workflow)
        self.assertIn("HEAD^2", workflow)
        self.assertIn("current_base_ref", workflow)
        self.assertIn("current_head_sha", workflow)
        self.assertIn("updated_base_ref", workflow)
        self.assertIn("updated_head_sha", workflow)
        self.assertIn('git push origin "HEAD:refs/heads/${head_ref}"', workflow)
        self.assertIn('"$pr_state" != "open"', workflow)
        self.assertIn('"$base_ref" != "main"', workflow)
        self.assertNotIn('"$base_ref" != "develop"', workflow)
        self.assertIn("default integration branch main", workflow)
        self.assertIn('"$head_repo" != "$REPOSITORY"', workflow)
        self.assertIn('"$head_ref" == "$target_ref" || "$head_ref" == -*', workflow)
        self.assertNotIn("pulls/${PR_NUMBER}/update-branch", workflow)
        self.assertNotIn("--force", workflow)
        self.assertNotIn("secrets.", workflow.replace("${{ secrets.PR_BRANCH_SYNC_APP_PRIVATE_KEY }}", ""))


if __name__ == "__main__":
    unittest.main()