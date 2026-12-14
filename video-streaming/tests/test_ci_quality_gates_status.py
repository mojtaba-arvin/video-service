"""Protect the required branch-protection status context."""
from pathlib import Path
import unittest


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


class QualityGatesCommitStatusTests(unittest.TestCase):
    def test_production_container_acceptance_runs_after_merge_only(self):
        workflow = (
            REPOSITORY_ROOT / ".github/workflows/ci.yml"
        ).read_text(encoding="utf-8")
        container = workflow.split("  container-runtime:", 1)[1].split(
            "  cgroup-v2-linux-acceptance:", 1
        )[0]
        self.assertIn(
            "if: needs.detect-changes.outputs.runtime == 'true' "
            "&& github.event_name != 'pull_request'",
            container,
        )

        aggregate = workflow.split("  quality-gates:", 1)[1]
        container_check = aggregate.index(
            '[[ "$CONTAINER_RESULT" == "success" ]]'
        )
        post_merge_only = aggregate.index(
            'if [[ "$IS_PULL_REQUEST" != "true" ]]'
        )
        self.assertLess(post_merge_only, container_check)

    def test_durable_dispatch_acceptance_is_required_on_integration_events(self):
        workflow = (
            REPOSITORY_ROOT / ".github/workflows/ci.yml"
        ).read_text(encoding="utf-8")
        job = workflow.split("  durable-dispatch-integration:", 1)[1].split(
            "  quality-gates:", 1
        )[0]
        self.assertIn(
            "if: github.event_name != 'pull_request' "
            "&& needs.detect-changes.outputs.durable_dispatch == 'true'",
            job,
        )

        aggregate = workflow.split("  quality-gates:", 1)[1]
        self.assertIn("      - durable-dispatch-integration", aggregate)
        self.assertIn(
            'if [[ "$IS_PULL_REQUEST" != "true" && "$DURABLE_DISPATCH_CHANGED" == "true" ]]',
            aggregate,
        )
        self.assertIn(
            '[[ "$DURABLE_DISPATCH_RESULT" == "success" ]]',
            aggregate,
        )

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