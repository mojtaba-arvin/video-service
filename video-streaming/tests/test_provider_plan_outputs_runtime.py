"""Runtime and persistence tests for provider PlanOutputs v2."""

import copy
import json
import unittest
from pathlib import Path
from uuid import uuid4

from video_streaming.workflows.domain import IdempotencyConflict
from video_streaming.workflows.executor import _bind_declared_output_identity
from video_streaming.workflows.plan_outputs import (
    plan_outputs_sha256,
    validate_provider_plan_outputs,
)
from video_streaming.workflows.repository import (
    PlanOutputsRecord,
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
                workflow = session.query(
                    __import__(
                        "video_streaming.workflows.repository",
                        fromlist=["WorkflowRecord"],
                    ).WorkflowRecord
                ).filter_by(job_id=job_id).one()
                stored = session.get(PlanOutputsRecord, workflow.id)
                self.assertEqual(stored.sha256, plan_outputs_sha256(plan_outputs))
                self.assertEqual(stored.document_json, plan_outputs)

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
                workflow = session.query(
                    __import__(
                        "video_streaming.workflows.repository",
                        fromlist=["WorkflowRecord"],
                    ).WorkflowRecord
                ).filter_by(job_id=job_id).one()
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
