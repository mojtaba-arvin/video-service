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

    def test_ffmpeg_runtime_reproducibility_runs_before_merge(self):
        workflow = (
            REPOSITORY_ROOT / ".github/workflows/ci.yml"
        ).read_text(encoding="utf-8")
        reproducibility = workflow.split(
            "  ffmpeg-runtime-reproducibility:", 1
        )[1].split("  container-runtime:", 1)[0]
        self.assertIn(
            "if: needs.detect-changes.outputs.runtime_qualification == 'true'",
            reproducibility,
        )
        self.assertIn("scripts/compare_ffmpeg_runtime_qualification.py", reproducibility)
        self.assertIn("video-service-runtime-current-qualification", reproducibility)
        self.assertIn("video-service-runtime-baseline-qualification", reproducibility)
        self.assertNotIn("video-service-runtime-baseline-qualification-qualification", reproducibility)
        self.assertIn("video-service-runtime-rebuild-qualification", reproducibility)
        self.assertNotIn("video-service-runtime-ci", reproducibility)
        self.assertNotIn(
            "Import the mounted application under the production runtime",
            reproducibility,
        )
        self.assertNotIn("--push", reproducibility)
        self.assertIn("Upload FFmpeg runtime qualification evidence", reproducibility)

        aggregate = workflow.split("  quality-gates:", 1)[1]
        self.assertIn("      - ffmpeg-runtime-reproducibility", aggregate)
        self.assertIn(
            "REPRODUCIBILITY_RESULT: ${{ needs.ffmpeg-runtime-reproducibility.result }}",
            aggregate,
        )
        self.assertIn(
            '[[ "$REPRODUCIBILITY_RESULT" == "success" ]]',
            aggregate,
        )

    def test_ffmpeg_worker_image_publish_is_post_merge_and_readback_verified(self):
        workflow = (
            REPOSITORY_ROOT / ".github/workflows/ci.yml"
        ).read_text(encoding="utf-8")
        reproducibility = workflow.split(
            "  ffmpeg-runtime-reproducibility:", 1
        )[1].split("  container-runtime:", 1)[0]
        self.assertNotIn("--push", reproducibility)
        self.assertIn("-m unittest discover -s tests -p test_streaming_package_validation.py", reproducibility)
        self.assertIn("actions/download-artifact@", reproducibility)
        self.assertIn("Verify downloaded AV1 media artifacts and their hashes", reproducibility)
        self.assertIn("ffprobe", reproducibility)
        self.assertIn('chmod 0777 "$output_dir"', reproducibility)
        self.assertNotIn('--user "$(id -u):$(id -g)"', reproducibility)

        publish = workflow.split(
            "  ffmpeg-worker-image-publish:", 1
        )[1].split("  quality-gates:", 1)[0]
        self.assertIn(
            "if: github.event_name == 'push' && github.ref == 'refs/heads/main'",
            publish,
        )
        self.assertIn("packages: write", publish)
        self.assertIn("--push", publish)
        self.assertIn("docker pull", publish)
        self.assertIn("containerimage.digest", publish)
        self.assertIn("readback-qualification.json", publish)
        self.assertIn('chmod 0777 "$output_dir"', publish)

        aggregate = workflow.split("  quality-gates:", 1)[1]
        self.assertIn("      - ffmpeg-worker-image-publish", aggregate)
        self.assertIn(
            "FFMPEG_PUBLISH_RESULT: ${{ needs.ffmpeg-worker-image-publish.result }}",
            aggregate,
        )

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

    def test_automatic_compose_acceptance_uses_smoke_scope_and_manual_keeps_full(self):
        workflow = (
            REPOSITORY_ROOT / ".github/workflows/ci.yml"
        ).read_text(encoding="utf-8")
        integration = workflow.split("  durable-dispatch-integration:", 1)[1].split(
            "  quality-gates:", 1
        )[0]
        self.assertIn("DURABLE_ACCEPTANCE_SCOPE: compose-smoke", integration)
        compose = (
            REPOSITORY_ROOT / "docker-compose.durable-dispatch.yml"
        ).read_text(encoding="utf-8")
        self.assertEqual(compose.count("DURABLE_ACCEPTANCE_SCOPE: ${DURABLE_ACCEPTANCE_SCOPE:-full}"), 2)

        manual = (
            REPOSITORY_ROOT / ".github/workflows/durable-dispatch-acceptance.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("DURABLE_ACCEPTANCE_SCOPE: full", manual)
        smoke = (
            REPOSITORY_ROOT / "video-streaming/tests/test_workflow_redis_celery_smoke.py"
        ).read_text(encoding="utf-8")
        self.assertIn("test_relay_process_crash_after_real_broker_acceptance_republishes_same_task_id", smoke)
        self.assertIn("test_broker_connection_outage_retries_then_recovers_to_real_redis", smoke)
        self.assertIn("test_redelivery_recovers_an_expired_attempt_after_worker_loss", smoke)

    def test_compose_smoke_scope_keeps_migration_broker_and_worker_recovery(self):
        runner = (
            REPOSITORY_ROOT / "scripts/run_durable_dispatch_acceptance.py"
        ).read_text(encoding="utf-8")
        self.assertIn('"acceptance_scope": scope', runner)
        self.assertIn('"migration_history_rollback_forward_preservation"', runner)
        self.assertIn('"real_redis_celery_smoke"', runner)
        self.assertIn('"test_relay_process_crash_after_real_broker_acceptance_republishes_same_task_id"', runner)
        self.assertIn('"test_broker_connection_outage_retries_then_recovers_to_real_redis"', runner)
        self.assertIn('"test_redelivery_recovers_an_expired_attempt_after_worker_loss"', runner)
        self.assertIn('"real_worker_process_recovery"', runner)

    def test_ffmpeg_install_is_bounded_and_retries_transient_network_failures(self):
        workflow = (
            REPOSITORY_ROOT / ".github/workflows/ci.yml"
        ).read_text(encoding="utf-8")
        ffmpeg = workflow.split("      - name: Ensure FFmpeg is available", 1)[1].split(
            "      - name:", 1
        )[0]
        self.assertIn("actions/cache@0400d5f644dc74513175e3cd8d07132dd4860809", workflow)
        self.assertIn("path: /var/cache/apt/archives", workflow)
        self.assertIn("ffmpeg-apt-ubuntu-24.04-", workflow)
        self.assertIn("timeout 180s sudo apt-get update", ffmpeg)
        self.assertIn("Acquire::Retries=2", ffmpeg)
        self.assertIn("Acquire::http::Timeout=20", ffmpeg)
        self.assertIn("Acquire::https::Timeout=20", ffmpeg)
        self.assertIn("timeout 1200s sudo env DEBIAN_FRONTEND=noninteractive apt-get install", ffmpeg)

    def test_jit_benchmark_is_required_only_for_jit_changes(self):
        workflow = (
            REPOSITORY_ROOT / ".github/workflows/ci.yml"
        ).read_text(encoding="utf-8")
        aggregate = workflow.split("  quality-gates:", 1)[1]
        self.assertIn(
            'if [[ "$JIT_CMAF_CHANGED" == "true" ]]; then',
            aggregate,
        )
        self.assertNotIn(
            'if [[ "$JIT_CMAF_CHANGED" == "true" || "$RUNTIME_CHANGED" == "true" ]]; then',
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