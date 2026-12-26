"""Runtime and persistence tests for provider PlanOutputs v2."""

import copy
import json
import unittest
from pathlib import Path
from uuid import uuid4

from video_streaming.workflows.domain import IdempotencyConflict
from video_streaming.workflows.executor import _bind_declared_output_identity
from video_streaming.grpc.servicers.transcode_provider import (
    _latest_output_artifact_records,
    _output_resource_usage,
)
from video_streaming.workflows.plan_outputs import (
    plan_outputs_sha256,
    validate_plan_outputs_match_execution_plan,
    validate_provider_plan_outputs,
)
from video_streaming.workflows.repository import (
    ArtifactRecord,
    PlanOutputsRecord,
    StageRecord,
    WorkflowRecord,
    WorkflowRepository,
)
from video_streaming.workflows.vod_plan import (
    build_provider_plan_outputs_v2,
    build_vod_execution_plan,
)


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = (
    ROOT
    / "video-streaming"
    / "tests"
    / "fixtures"
    / "provider-plan-outputs-v2"
    / "valid-vod-outputs.json"
)


def sample_request():
    return {
        "video": {"bucket": "source", "key": "incoming/source.mp4"},
        "watermark": {},
        "playlists": [{
            "bucket": "output",
            "key": "tenant/jobs/output/master.m3u8",
            "output_id": "legacy-playlist-stage",
            "protocol": "hls",
            "quality_names": ["360p"],
            "custom_qualities": [],
            "encode_format": "h264",
            "video_codec": "libx264",
            "audio_codec": "aac",
            "fragmented": False,
            "use_watermark": False,
            "create_bucket": False,
            "dont_replace": True,
        }],
        "thumbnails": [],
        "lifecycle_hint": "warm",
    }


class ProviderPlanOutputsRuntimeTests(unittest.TestCase):
    def test_shared_fixture_digests_match_cross_language_contract(self):
        expected = {
            "valid-vod-outputs.json": (
                "925fb5b3930f2ea8e8d7238d5756f1afbe67ce2f7414922fbe66a90889c3270f"
            ),
            "valid-dash-custom-quality.json": (
                "ff27c273f80d04814fffcaffc429f6494f22f1347b4e2c65e33ad82b11e98d57"
            ),
        }
        for name, digest in expected.items():
            document = json.loads((FIXTURE.parent / name).read_text(encoding="utf-8"))
            self.assertEqual(plan_outputs_sha256(document), digest)

    def test_packaged_schema_is_identical_to_canonical_contract(self):
        canonical = ROOT / "schemas" / "provider-plan-outputs-v2.schema.json"
        packaged = (
            ROOT / "video-streaming" / "video_streaming" / "workflows"
            / "provider-plan-outputs-v2.schema.json"
        )
        self.assertEqual(
            canonical.read_bytes(),
            packaged.read_bytes(),
        )

    def test_canonical_digest_is_independent_of_object_key_order(self):
        with FIXTURE.open("r", encoding="utf-8") as handle:
            document = json.load(handle)
        reordered = dict(reversed(list(document.items())))
        self.assertEqual(
            plan_outputs_sha256(document),
            plan_outputs_sha256(reordered),
        )

    def test_validator_rejects_url_like_and_unsafe_destination_keys(self):
        with FIXTURE.open("r", encoding="utf-8") as handle:
            document = json.load(handle)
        for key in (
            "s3://bucket/key",
            "../private/output.m3u8",
            "https://bucket/output.m3u8?signature=secret",
            "tenant\\output.m3u8",
        ):
            candidate = copy.deepcopy(document)
            candidate["outputs"][0]["destination"]["key"] = key
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    validate_provider_plan_outputs(candidate)

    def test_upload_node_binds_provider_output_id_to_each_artifact(self):
        node = {"parameters": {"output_id": "playlist-0"}}
        artifacts = [{
            "logical_name": "master.m3u8",
            "artifact_type": "playlist",
            "uri": "s3://output/master.m3u8",
            "media_type": "application/vnd.apple.mpegurl",
            "size_bytes": 10,
            "checksum_sha256": "a" * 64,
        }]
        bound = _bind_declared_output_identity(
            "video.output.upload_directory", node, artifacts
        )
        self.assertEqual(bound[0]["output_id"], "playlist-0")
        with self.assertRaisesRegex(ValueError, "does not match"):
            _bind_declared_output_identity(
                "video.output.upload_directory",
                node,
                [{**artifacts[0], "output_id": "thumbnail-0"}],
            )

    def test_resource_usage_joins_only_artifacts_for_the_stable_output_id(self):
        snapshot = {
            "metadata": {
                "provider_output_id": "playlist-0",
                "output_profile": {"video_codec": "libx264"},
            },
            "stages": [{
                "operation": "video.output.upload_directory",
                "attempts": [{
                    "id": "attempt-1",
                    "number": 1,
                    "status": "SUCCEEDED",
                    "cpu_seconds": 2.5,
                    "peak_memory_bytes": 4096,
                    "metrics": {},
                }],
                "artifacts": [
                    {
                        "id": "artifact-playlist",
                        "attempt_id": "attempt-1",
                        "output_id": "playlist-0",
                        "type": "streaming_manifest",
                        "status": "AVAILABLE",
                        "uri": "s3://output/master.m3u8",
                        "size_bytes": 512,
                        "metadata": {"readback_verified": True},
                    },
                    {
                        "id": "artifact-thumbnail",
                        "attempt_id": "attempt-1",
                        "output_id": "thumbnail-0",
                        "type": "media_file",
                        "status": "AVAILABLE",
                        "uri": "s3://output/thumbnail.jpg",
                        "size_bytes": 128,
                        "metadata": {"readback_verified": True},
                    },
                ],
            }],
        }
        artifacts, complete = _latest_output_artifact_records(
            snapshot, output_id="playlist-0"
        )
        self.assertTrue(complete)
        self.assertEqual([item["id"] for item in artifacts], ["artifact-playlist"])
        usage = _output_resource_usage(snapshot)
        self.assertEqual(usage.output_id, "playlist-0")
        self.assertEqual(list(usage.artifact_ids), ["artifact-playlist"])

    def test_v1_adapter_keeps_legacy_output_id_as_stage_key(self):
        job_id = str(uuid4())
        request = sample_request()
        document = build_provider_plan_outputs_v2(
            job_id, request, workflow_version="1"
        )
        output = document["outputs"][0]
        self.assertEqual(output["output_id"], "playlist-0")
        self.assertEqual(output["stage_key"], "legacy-playlist-stage")
        self.assertEqual(
            output["publication"]["requested_lifecycle_hint"], "warm"
        )
        self.assertEqual(output["destination"]["key"], request["playlists"][0]["key"])

    def test_plan_outputs_must_match_immutable_upload_nodes(self):
        job_id = str(uuid4())
        request = sample_request()
        execution_plan = build_vod_execution_plan(job_id, request)
        document = build_provider_plan_outputs_v2(
            job_id, request,
            workflow_version=execution_plan["workflow_version"],
        )
        self.assertEqual(
            validate_plan_outputs_match_execution_plan(
                document, execution_plan
            ),
            document,
        )
        mismatched = copy.deepcopy(document)
        mismatched["outputs"][0]["destination"]["key"] = (
            "tenant/jobs/output/other.m3u8"
        )
        with self.assertRaisesRegex(ValueError, "does not match"):
            validate_plan_outputs_match_execution_plan(
                mismatched, execution_plan
            )

    def test_job_workflow_and_plan_outputs_commit_atomically_and_replay_exactly(self):
        job_id = str(uuid4())
        request = sample_request()
        execution_plan = build_vod_execution_plan(job_id, request)
        plan_outputs = build_provider_plan_outputs_v2(
            job_id, request,
            workflow_version=execution_plan["workflow_version"],
        )
        repository = WorkflowRepository(
            "sqlite:///:memory:", create_schema=True
        )
        try:
            created_id, created = repository.create_job(
                job_id=job_id,
                idempotency_key="plan-outputs-" + job_id,
                request_hash="a" * 64,
                workflow_name="video.vod",
                execution_plan=execution_plan,
                plan_outputs=plan_outputs,
            )
            self.assertTrue(created)
            self.assertEqual(created_id, job_id)
            with repository._session() as session:
                workflow = session.query(WorkflowRecord).filter_by(
                    job_id=job_id
                ).one()
                stored = session.get(PlanOutputsRecord, workflow.id)
                self.assertEqual(stored.sha256, plan_outputs_sha256(plan_outputs))
                self.assertEqual(stored.document_json, plan_outputs)
                upload_stage = session.query(StageRecord).filter_by(
                    workflow_id=workflow.id,
                    stage_key=plan_outputs["outputs"][0]["stage_key"],
                ).one()
                session.add(ArtifactRecord(
                    id=str(uuid4()),
                    job_id=job_id,
                    stage_id=upload_stage.id,
                    attempt_id=None,
                    artifact_type="streaming_manifest",
                    output_id="playlist-0",
                    logical_name="master.m3u8",
                    uri="s3://output/master.m3u8",
                    media_type="application/vnd.apple.mpegurl",
                    size_bytes=512,
                    checksum_sha256="c" * 64,
                    status="AVAILABLE",
                    metadata_json={"readback_verified": True},
                ))
                session.commit()
            snapshot = repository.get_job_snapshot(job_id)
            output_stage = next(
                item for item in snapshot["stages"]
                if item["key"] == plan_outputs["outputs"][0]["stage_key"]
            )
            self.assertEqual(
                output_stage["artifacts"][0]["output_id"], "playlist-0"
            )

            replay_job_id = str(uuid4())
            replay_plan = build_vod_execution_plan(replay_job_id, request)
            replay_outputs = build_provider_plan_outputs_v2(
                replay_job_id, request,
                workflow_version=replay_plan["workflow_version"],
            )
            replay_id, replay_created = repository.create_job(
                job_id=replay_job_id,
                idempotency_key="plan-outputs-" + job_id,
                request_hash="a" * 64,
                workflow_name="video.vod",
                execution_plan=replay_plan,
                plan_outputs=replay_outputs,
            )
            self.assertEqual(replay_id, job_id)
            self.assertFalse(replay_created)

            changed_job_id = str(uuid4())
            changed_plan = build_vod_execution_plan(changed_job_id, request)
            changed = build_provider_plan_outputs_v2(
                changed_job_id, request,
                workflow_version=changed_plan["workflow_version"],
            )
            changed["outputs"][0]["publication"]["requested_lifecycle_hint"] = "cold"
            with self.assertRaises(IdempotencyConflict):
                repository.create_job(
                    job_id=changed_job_id,
                    idempotency_key="plan-outputs-" + job_id,
                    request_hash="a" * 64,
                    workflow_name="video.vod",
                    execution_plan=changed_plan,
                    plan_outputs=changed,
                )
        finally:
            repository.engine.dispose()

    def test_legacy_and_mixed_version_replays_preserve_accepted_plan_state(self):
        repository = WorkflowRepository(
            "sqlite:///:memory:", create_schema=True
        )
        request = sample_request()
        try:
            # A pre-migration Job has an ExecutionPlan but no PlanOutputs row.
            legacy_job_id = str(uuid4())
            legacy_plan = build_vod_execution_plan(legacy_job_id, request)
            created_id, created = repository.create_job(
                job_id=legacy_job_id,
                idempotency_key="legacy-plan-" + legacy_job_id,
                request_hash="c" * 64,
                workflow_name="video.vod",
                execution_plan=legacy_plan,
            )
            self.assertTrue(created)
            self.assertEqual(created_id, legacy_job_id)

            replay_job_id = str(uuid4())
            replay_plan = build_vod_execution_plan(replay_job_id, request)
            replay_outputs = build_provider_plan_outputs_v2(
                replay_job_id, request,
                workflow_version=replay_plan["workflow_version"],
            )
            replay_id, replay_created = repository.create_job(
                job_id=replay_job_id,
                idempotency_key="legacy-plan-" + legacy_job_id,
                request_hash="c" * 64,
                workflow_name="video.vod",
                execution_plan=replay_plan,
                plan_outputs=replay_outputs,
            )
            self.assertEqual(replay_id, legacy_job_id)
            self.assertFalse(replay_created)
            with repository._session() as session:
                legacy_workflow = session.query(WorkflowRecord).filter_by(
                    job_id=legacy_job_id
                ).one()
                self.assertIsNone(
                    session.get(PlanOutputsRecord, legacy_workflow.id)
                )

            # An older ingress version may replay a new Job without the
            # additive PlanOutputs argument; the accepted row stays unchanged.
            current_job_id = str(uuid4())
            current_plan = build_vod_execution_plan(current_job_id, request)
            current_outputs = build_provider_plan_outputs_v2(
                current_job_id, request,
                workflow_version=current_plan["workflow_version"],
            )
            repository.create_job(
                job_id=current_job_id,
                idempotency_key="current-plan-" + current_job_id,
                request_hash="d" * 64,
                workflow_name="video.vod",
                execution_plan=current_plan,
                plan_outputs=current_outputs,
            )
            old_ingress_job_id = str(uuid4())
            old_ingress_plan = build_vod_execution_plan(
                old_ingress_job_id, request
            )
            replay_id, replay_created = repository.create_job(
                job_id=old_ingress_job_id,
                idempotency_key="current-plan-" + current_job_id,
                request_hash="d" * 64,
                workflow_name="video.vod",
                execution_plan=old_ingress_plan,
            )
            self.assertEqual(replay_id, current_job_id)
            self.assertFalse(replay_created)
        finally:
            repository.engine.dispose()

    def test_optional_stage_key_binds_by_provider_output_id(self):
        document = json.loads(FIXTURE.read_text(encoding="utf-8"))
        execution_plan = {
            "nodes": [
                {
                    "operation": "video.output.upload_directory",
                    "stage_key": "playlist.master",
                    "parameters": {
                        "output_id": "playlist-0",
                        "bucket": "video-output",
                        "key": "jobs/job-1/hls/master.m3u8",
                        "dont_replace": False,
                    },
                },
                {
                    "operation": "video.output.upload_file",
                    "stage_key": "thumbnail.preview",
                    "parameters": {
                        "output_id": "thumbnail-0",
                        "bucket": "video-output",
                        "key": "jobs/job-1/thumbnails/preview.jpg",
                        "dont_replace": True,
                    },
                },
                {
                    "operation": "video.output.upload_file",
                    "stage_key": "watermarked-video-upload",
                    "parameters": {
                        "output_id": "watermarked-video",
                        "bucket": "video-output",
                        "key": "jobs/job-1/watermarked/output.mp4",
                        "dont_replace": False,
                    },
                },
            ]
        }
        self.assertEqual(
            validate_plan_outputs_match_execution_plan(document, execution_plan),
            document,
        )
        wrong_operation = copy.deepcopy(execution_plan)
        wrong_operation["nodes"][0]["operation"] = "video.output.upload_file"
        with self.assertRaisesRegex(ValueError, "kind"):
            validate_plan_outputs_match_execution_plan(document, wrong_operation)

    def test_accepted_plan_outputs_reject_orm_updates(self):
        job_id = str(uuid4())
        request = sample_request()
        execution_plan = build_vod_execution_plan(job_id, request)
        plan_outputs = build_provider_plan_outputs_v2(job_id, request)
        repository = WorkflowRepository(
            "sqlite:///:memory:", create_schema=True
        )
        try:
            _, created = repository.create_job(
                job_id=job_id,
                idempotency_key="immutable-plan-" + job_id,
                request_hash="b" * 64,
                workflow_name="video.vod",
                execution_plan=execution_plan,
                plan_outputs=plan_outputs,
            )
            self.assertTrue(created)
            with repository._session() as session:
                workflow = session.query(WorkflowRecord).filter_by(
                    job_id=job_id
                ).one()
                record = session.get(PlanOutputsRecord, workflow.id)
                record.document_json = {"tampered": True}
                with self.assertRaisesRegex(
                    ValueError, "PlanOutputs v2 documents are immutable"
                ):
                    session.commit()
                session.rollback()
        finally:
            repository.engine.dispose()


if __name__ == "__main__":
    unittest.main()
