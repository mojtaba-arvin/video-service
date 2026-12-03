"""Protect the required branch-protection status context."""
from pathlib import Path
import unittest


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


class QualityGatesCommitStatusTests(unittest.TestCase):
    def test_quality_gates_publishes_exact_pr_head_status_after_aggregate(self):
        workflow = (
            REPOSITORY_ROOT / ".github/workflows/ci.yml"
        ).read_text(encoding="utf-8")
        aggregate = workflow.split("  quality-gates:", 1)[1]
        self.assertIn("    permissions:\n      statuses: write", aggregate)
        self.assertIn("id: enforce", aggregate)
        self.assertIn("if: always() && github.event_name == 'pull_request'", aggregate)
        self.assertIn("HEAD_SHA: ${{ github.event.pull_request.head.sha }}", aggregate)
        self.assertIn("ENFORCEMENT_OUTCOME: ${{ steps.enforce.outcome }}", aggregate)
        self.assertIn('--arg context "Quality gates"', aggregate)
        self.assertIn("/statuses/${HEAD_SHA}", aggregate)
        self.assertIn("state=failure", aggregate)
        self.assertIn("state=success", aggregate)


if __name__ == "__main__":
    unittest.main()