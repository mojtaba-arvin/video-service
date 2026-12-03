"""Keep operational runbooks honest about integration versus deployment evidence."""

import unittest
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


class OperationsEvidenceBoundaryTests(unittest.TestCase):
    def test_aws_free_acceptance_is_not_staging_or_production_approval(self):
        content = (
            REPOSITORY_ROOT
            / "docs/operations/durable-dispatch-staging-acceptance.md"
        ).read_text(encoding="utf-8")
        self.assertIn("AWS-FREE EPHEMERAL INTEGRATION: PASSED", content)
        self.assertIn("DEPLOYED STAGING ACCEPTANCE: BLOCKED", content)
        self.assertIn("AWS_FREE_EPHEMERAL_INTEGRATION_NOT_STAGING", content)
        self.assertIn("feature_gate_environment=false", content)
        self.assertIn("Keep `WORKFLOW_DURABLE_DISPATCH_ENABLED=false`", content)

    def test_observability_artifact_does_not_claim_live_alert_delivery(self):
        content = (
            REPOSITORY_ROOT
            / "docs/operations/durable-dispatch-observability.md"
        ).read_text(encoding="utf-8")
        self.assertIn("does not establish a deployed", content)
        self.assertIn("Alertmanager receiver", content)
        self.assertIn("deployment-only evidence ledger above therefore remains NOT RUN", content)

    def test_secret_canaries_do_not_replace_deployed_sink_inspection(self):
        content = (
            REPOSITORY_ROOT
            / "docs/operations/issue-214-secret-cutover-acceptance.md"
        ).read_text(encoding="utf-8")
        self.assertIn("Gate E therefore remains a mandatory staging exercise", content)
        self.assertIn("external sinks are configured identically", content)


if __name__ == "__main__":
    unittest.main()
