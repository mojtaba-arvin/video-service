"""Bounded synthetic multi-tenant load and isolation acceptance for Provider v1."""

import hashlib
import json
import platform
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from video_streaming import settings
from video_streaming.security import AuthorizationError, RequestPrincipal
from video_streaming.workflows.application import authorize_tenant_storage_reference
from video_streaming.workflows.domain import StageAlreadyRunning
from video_streaming.workflows.relay import WorkflowOutboxRelay
from video_streaming.workflows.repository import WorkflowRepository
from video_streaming.workflows.transcode_provider import (
    TranscodeProviderApplicationService,
    TranscodeProviderError,
    get_supported_output_profiles,
)


class FakePublisher:
    def __init__(self):
        self.messages = []

    def send_task(self, name, **kwargs):
        self.messages.append((name, kwargs))
        return object()


class ProviderTenantLoadAcceptanceTests(unittest.TestCase):
    TENANTS = ("tenant-a", "tenant-b", "tenant-c")

    @staticmethod
    def _principal(tenant_id, scopes):
        return RequestPrincipal(
            issuer="https://load-acceptance.example.test/",
            subject="synthetic-client-" + tenant_id,
            tenant_id=tenant_id,
            scopes=frozenset(scopes),
            roles=frozenset(),
            authentication_method="bearer",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )

    @staticmethod
    def _plan(job_id, normalized_request, **_kwargs):
        output = normalized_request["playlists"][0]
        return {
            "schema_version": 1,
            "workflow_name": "video.vod",
            "workflow_version": "1",
            "job_id": job_id,
            "nodes": [{
                "node_id": "playlist-0-upload",
                "operation": "video.output.upload_directory",
                "stage_key": output.get("output_id") or "playlist-0-upload",
                "depends_on": [],
                "parameters": {
                    "bucket": output["bucket"],
                    "key": output["key"],
                    "output_id": "playlist-0",
                    "protocol": output["protocol"],
                    "dont_replace": output["dont_replace"],
                },
                "retry_policy": {
                    "max_attempts": 3,
                    "backoff": "exponential",
                    "initial_delay_seconds": 2,
                    "max_delay_seconds": 120,
                },
                "resource_profile": "upload",
            }],
        }

    @staticmethod
    def _percentile(values, fraction):
        ordered = sorted(values)
        if not ordered:
            return 0.0
        index = min(
            len(ordered) - 1,
            int((len(ordered) - 1) * fraction + 0.999999),
        )
        return round(ordered[index], 3)

    def test_sustained_mixed_tenant_workload_and_latency_fingerprint(self):
        profile = next(
            item for item in get_supported_output_profiles()
            if item.codec == "h264"
            and item.packaging == "hls"
            and item.quality_name == "720p"
        )
        profile_request = {
            "codec": profile.codec,
            "packaging": profile.packaging,
            "width": profile.width,
            "height": profile.height,
            "video_bitrate_bps": profile.video_bitrate_bps,
            "audio_bitrate_bps": profile.audio_bitrate_bps,
        }
        storage_policy = {
            tenant: {
                "input": [{
                    "bucket": "provider-source",
                    "prefix": tenant + "/",
                }],
                "output": [{
                    "bucket": "provider-output",
                    "prefix": tenant + "/",
                }],
            }
            for tenant in self.TENANTS
        }
        config = SimpleNamespace(
            WORKFLOW_DURABLE_DISPATCH_ENABLED=True,
            TENANT_JOB_QUOTA_ENFORCEMENT_ENABLED=True,
            WORKFLOW_PROVIDER_MAX_ACTIVE_JOBS=20,
            WEBHOOK_ALLOW_LOOPBACK_CALLBACKS=False,
        )
        principals = {
            tenant: self._principal(
                tenant,
                {"video.jobs:create", "video.jobs:read", "video.jobs:cancel"},
            )
            for tenant in self.TENANTS
        }
        operator = self._principal(
            "load-operator", {"video.tenant.quota.admin"}
        )

        with tempfile.TemporaryDirectory() as directory:
            database_path = directory + "/provider-load.sqlite"
            engine = create_engine(
                "sqlite:///" + database_path,
                connect_args={"check_same_thread": False, "timeout": 30},
                poolclass=NullPool,
                future=True,
            )
            with engine.connect() as connection:
                connection.exec_driver_sql("PRAGMA journal_mode=WAL")
            repository = WorkflowRepository(
                None, engine=engine, create_schema=True
            )
            self.addCleanup(repository.close)

            for tenant in self.TENANTS:
                repository.provision_tenant_job_quota_policy(
                    tenant,
                    max_active_jobs=2,
                    operator_principal=operator,
                    reason="bounded synthetic tenant-load acceptance",
                    max_submissions_per_minute=3,
                )

            service = TranscodeProviderApplicationService(
                repository=repository,
                config=config,
                secret_key_provider_factory=lambda: object(),
            )
            accepted_at = {}
            submit_latencies = []
            job_tenant = {}
            jobs_by_tenant = {tenant: [] for tenant in self.TENANTS}
            workload_started = time.perf_counter()

            with patch.object(
                settings, "TENANT_STORAGE_NAMESPACE_MAP",
                storage_policy, create=True,
            ), patch(
                (
                    "video_streaming.workflows.transcode_provider."
                    "get_verified_output_profiles"
                ),
                return_value=(profile,),
            ), patch(
                "video_streaming.workflows.transcode_provider.build_vod_execution_plan",
                side_effect=self._plan,
            ):
                # Three independent tenant producers submit concurrently.
                def submit_pair(tenant):
                    records = []
                    idempotent_replays = 0
                    for ordinal in range(2):
                        idempotency_key = "{}-load-{}".format(
                            tenant, ordinal
                        )
                        input_uri = (
                            "s3://provider-source/{}/fixture.mp4".format(
                                tenant
                            )
                        )
                        started = time.perf_counter()
                        result = service.submit(
                            principal=principals[tenant],
                            tenant_id=tenant,
                            input_uri=input_uri,
                            output_profile=profile_request,
                            idempotency_key=idempotency_key,
                        )
                        accepted = time.perf_counter()
                        records.append((
                            result.job_id,
                            accepted,
                            (accepted - started) * 1000,
                        ))
                        if ordinal == 0:
                            replay = service.submit(
                                principal=principals[tenant],
                                tenant_id=tenant,
                                input_uri=input_uri,
                                output_profile=profile_request,
                                idempotency_key=idempotency_key,
                            )
                            self.assertEqual(replay.job_id, result.job_id)
                            self.assertFalse(replay.created)
                            idempotent_replays += 1
                    return tenant, records, idempotent_replays

                with ThreadPoolExecutor(max_workers=3) as executor:
                    producer_results = list(
                        executor.map(submit_pair, self.TENANTS)
                    )
                idempotent_replays = 0
                for tenant, records, replay_count in producer_results:
                    idempotent_replays += replay_count
                    for job_id, accepted, latency in records:
                        accepted_at[job_id] = accepted
                        submit_latencies.append(latency)
                        job_tenant[job_id] = tenant
                        jobs_by_tenant[tenant].append(job_id)

                # A third active Job is rejected independently for every tenant.
                active_quota_rejections = 0
                for tenant in self.TENANTS:
                    with self.assertRaises(TranscodeProviderError) as raised:
                        service.submit(
                            principal=principals[tenant],
                            tenant_id=tenant,
                            input_uri=(
                                "s3://provider-source/{}/fixture.mp4".format(
                                    tenant
                                )
                            ),
                            output_profile=profile_request,
                            idempotency_key=tenant + "-active-quota-denied",
                        )
                    self.assertEqual(raised.exception.code, "RESOURCE_EXCEEDED")
                    active_quota_rejections += 1

                # Cancelling one queued Job releases its active slot atomically.
                cancelled_jobs = []
                for tenant in self.TENANTS:
                    job_id = jobs_by_tenant[tenant][0]
                    result = service.cancel(job_id, principals[tenant])
                    self.assertEqual(result.job_id, job_id)
                    cancelled_jobs.append(job_id)

                # A replacement is accepted, but still consumes the rolling
                # submission-rate budget for that tenant.
                for tenant in self.TENANTS:
                    started = time.perf_counter()
                    result = service.submit(
                        principal=principals[tenant],
                        tenant_id=tenant,
                        input_uri=(
                        "s3://provider-source/{}/fixture.mp4".format(tenant)
                    ),
                        output_profile=profile_request,
                        idempotency_key=tenant + "-load-replacement",
                    )
                    accepted = time.perf_counter()
                    submit_latencies.append((accepted - started) * 1000)
                    accepted_at[result.job_id] = accepted
                    job_tenant[result.job_id] = tenant
                    jobs_by_tenant[tenant].append(result.job_id)

                active_jobs = [
                    job_id for tenant in self.TENANTS
                    for job_id in jobs_by_tenant[tenant][1:]
                ]

                # Cross-tenant status and cancellation are indistinguishable
                # from a missing Job; no artifact URI is returned.
                owner_job = jobs_by_tenant["tenant-a"][1]
                other_principal = principals["tenant-b"]
                with self.assertRaises(TranscodeProviderError) as status_error:
                    service.get_status(owner_job, other_principal)
                self.assertEqual(status_error.exception.code, "NOT_FOUND")
                with self.assertRaises(TranscodeProviderError) as cancel_error:
                    service.cancel(owner_job, other_principal)
                self.assertEqual(cancel_error.exception.code, "NOT_FOUND")

                # Fair relay dispatch: a tenant with a deeper backlog cannot
                # take the first three dispatch opportunities.
                publisher = FakePublisher()
                relay = WorkflowOutboxRelay(
                    repository,
                    publisher,
                    owner="tenant-load-acceptance",
                    queue="workflow-control",
                    batch_size=25,
                )
                relay_result = relay.run_once()
                self.assertEqual(relay_result["published"], len(active_jobs))
                dispatched = [
                    message["args"][0] for _name, message in publisher.messages
                ]
                first_three_tenants = [
                    job_tenant[job_id] for job_id in dispatched[:3]
                ]
                self.assertEqual(set(first_three_tenants), set(self.TENANTS))

                queue_wait_ms = []
                completion_latency_ms = []
                artifact_uris = {}
                stage_keys = {
                    job_id: next(
                        stage["key"]
                        for stage in repository.get_job_snapshot(job_id)["stages"]
                        if stage["operation"] == "video.output.upload_directory"
                    )
                    for job_id in dispatched
                }
                retry_attempts = 0
                duplicate_delivery_rejections = 0
                retry_quota_rejections = 0
                for job_id in dispatched:
                    tenant = job_tenant[job_id]
                    started = time.perf_counter()
                    if job_id == owner_job:
                        first_attempt_id, first_attempt_number, first_token, _ = (
                            repository.claim_node_attempt(
                                job_id,
                                stage_keys[job_id],
                                lease_owner="synthetic-retry-worker",
                                lease_ttl_seconds=30,
                            )
                        )
                        # A concurrent duplicate delivery cannot acquire a
                        # second lease while the first Attempt is running.
                        with self.assertRaises(StageAlreadyRunning):
                            repository.claim_node_attempt(
                                job_id,
                                stage_keys[job_id],
                                lease_owner="synthetic-duplicate-delivery",
                                lease_ttl_seconds=30,
                            )
                        duplicate_delivery_rejections += 1
                        self.assertTrue(repository.fail_attempt(
                            job_id,
                            stage_keys[job_id],
                            first_attempt_id,
                            retryable=True,
                            error_code="SYNTHETIC_TRANSIENT_FAILURE",
                            error_message="TimeoutError",
                            lease_token=first_token,
                            retry_after_seconds=1,
                        ))

                        # Replaying the same idempotency key during retry
                        # returns the original Job; a new key remains blocked
                        # by the tenant's active-Job ceiling.
                        replay = service.submit(
                            principal=principals[tenant],
                            tenant_id=tenant,
                            input_uri=(
                                "s3://provider-source/{}/fixture.mp4".format(
                                    tenant
                                )
                            ),
                            output_profile=profile_request,
                            idempotency_key="{}-load-1".format(tenant),
                        )
                        self.assertEqual(replay.job_id, job_id)
                        self.assertFalse(replay.created)
                        idempotent_replays += 1
                        with self.assertRaises(TranscodeProviderError) as retry_quota:
                            service.submit(
                                principal=principals[tenant],
                                tenant_id=tenant,
                                input_uri=(
                                    "s3://provider-source/{}/fixture.mp4".format(
                                        tenant
                                    )
                                ),
                                output_profile=profile_request,
                                idempotency_key=tenant + "-retry-in-progress-denied",
                            )
                        self.assertEqual(
                            retry_quota.exception.code, "RESOURCE_EXCEEDED"
                        )
                        retry_quota_rejections += 1

                        # The durable retry outbox row becomes eligible under
                        # the immutable plan's one-second backoff. Publish it
                        # once, then model the broker redelivery at the claim
                        # boundary.
                        time.sleep(1.2)
                        retry_dispatch = relay.run_once()
                        self.assertEqual(retry_dispatch["published"], 1)
                        self.assertEqual(
                            publisher.messages[-1][1]["args"][0], job_id
                        )
                        attempt_id, attempt_number, lease_token, _expiry = (
                            repository.claim_node_attempt(
                                job_id,
                                stage_keys[job_id],
                                lease_owner="synthetic-retry-worker-2",
                                lease_ttl_seconds=30,
                            )
                        )
                        self.assertEqual(
                            attempt_number, first_attempt_number + 1
                        )
                        with self.assertRaises(StageAlreadyRunning):
                            repository.claim_node_attempt(
                                job_id,
                                stage_keys[job_id],
                                lease_owner="synthetic-redelivered-copy",
                                lease_ttl_seconds=30,
                            )
                        duplicate_delivery_rejections += 1
                        retry_attempts += 1
                    else:
                        attempt_id, _attempt_number, lease_token, _expiry = (
                            repository.claim_node_attempt(
                                job_id,
                                stage_keys[job_id],
                                lease_owner="synthetic-worker",
                                lease_ttl_seconds=30,
                            )
                        )
                    queue_wait_ms.append(
                        (started - accepted_at[job_id]) * 1000
                    )
                    time.sleep(0.001)
                    artifact_uri = (
                        "s3://provider-output/{}/synthetic/{}/master.m3u8"
                        .format(tenant, job_id)
                    )
                    repository.complete_node_attempt(
                        job_id,
                        stage_keys[job_id],
                        attempt_id,
                        {"valid": True, "errors": []},
                        lease_token,
                        artifacts=[{
                            "logical_name": "master",
                            "artifact_type": "manifest",
                            "output_id": "playlist-0",
                            "uri": artifact_uri,
                            "media_type": "application/vnd.apple.mpegurl",
                            "size_bytes": 64,
                            "checksum_sha256": hashlib.sha256(
                                job_id.encode("utf-8")
                            ).hexdigest(),
                        }],
                    )
                    completed = time.perf_counter()
                    completion_latency_ms.append(
                        (completed - accepted_at[job_id]) * 1000
                    )
                    artifact_uris[job_id] = artifact_uri
                    if job_id == owner_job:
                        attempts = repository.get_job_snapshot(job_id)["stages"][0]["attempts"]
                        self.assertEqual(len(attempts), 2)
                        self.assertEqual(
                            [item["status"] for item in attempts],
                            ["RETRYABLE", "SUCCEEDED"],
                        )

                # The owner sees its completed artifact; another tenant cannot
                # authorize a read against that tenant's storage prefix.
                owner_status = service.get_status(
                    owner_job, principals["tenant-a"]
                )
                self.assertEqual(owner_status["status"], "FINISHED")
                owner_artifact_uris = [
                    item["uri"]
                    for item in owner_status["stages"][0]["artifacts"]
                ]
                self.assertIn(artifact_uris[owner_job], owner_artifact_uris)
                with self.assertRaises(
                    TranscodeProviderError
                ) as artifact_status_error:
                    service.get_status(owner_job, principals["tenant-b"])
                self.assertEqual(
                    artifact_status_error.exception.code, "NOT_FOUND"
                )
                parsed_key = artifact_uris[owner_job].split("/", 3)[-1]
                with self.assertRaises(AuthorizationError):
                    authorize_tenant_storage_reference(
                        principals["tenant-b"],
                        "provider-output",
                        parsed_key,
                        "output",
                    )

                # Completed/cancelled Jobs release active quota, but accepted
                # submissions remain in the rolling rate window.
                rate_limit_rejections = 0
                for tenant in self.TENANTS:
                    with self.assertRaises(TranscodeProviderError) as raised:
                        service.submit(
                            principal=principals[tenant],
                            tenant_id=tenant,
                            input_uri=(
                                "s3://provider-source/{}/fixture.mp4".format(
                                    tenant
                                )
                            ),
                            output_profile=profile_request,
                            idempotency_key=tenant + "-rate-limit-denied",
                        )
                    self.assertEqual(raised.exception.code, "RESOURCE_EXCEEDED")
                    self.assertTrue(raised.exception.retryable)
                    rate_limit_rejections += 1

            workload_elapsed = max(
                0.000001, time.perf_counter() - workload_started
            )
            completed_jobs = len(completion_latency_ms)
            report = {
                "schema_version": 1,
                "workload": {
                    "tenants": len(self.TENANTS),
                    "accepted_jobs": len(accepted_at),
                    "idempotent_replays": idempotent_replays,
                    "cancelled_jobs": len(cancelled_jobs),
                    "completed_jobs": completed_jobs,
                    "active_quota_rejections": active_quota_rejections,
                    "rate_limit_rejections": rate_limit_rejections,
                    "retry_attempts": retry_attempts,
                    "duplicate_delivery_rejections": duplicate_delivery_rejections,
                    "retry_quota_rejections": retry_quota_rejections,
                    "per_tenant_active_limit": 2,
                    "per_tenant_rate_limit_per_minute": 3,
                    "global_active_job_limit": 20,
                    "producer_concurrency": 3,
                    "synthetic_worker_count": 1,
                    "synthetic_stage_delay_ms": 1,
                    "profile": "h264-hls-720p",
                },
                "environment": {
                    "database": "file-backed SQLite WAL",
                    "sqlite_version": sqlite3.sqlite_version,
                    "python_version": platform.python_version(),
                    "platform": platform.platform(),
                    "execution": "synthetic no-op workflow node; not FFmpeg staging",
                },
                "results": {
                    "throughput_jobs_per_second": round(
                        completed_jobs / workload_elapsed, 3
                    ),
                    "submit_latency_ms": {
                        "p50": self._percentile(submit_latencies, 0.50),
                        "p95": self._percentile(submit_latencies, 0.95),
                        "p99": self._percentile(submit_latencies, 0.99),
                    },
                    "queue_wait_ms": {
                        "p50": self._percentile(queue_wait_ms, 0.50),
                        "p95": self._percentile(queue_wait_ms, 0.95),
                        "p99": self._percentile(queue_wait_ms, 0.99),
                    },
                    "completion_latency_ms": {
                        "p50": self._percentile(completion_latency_ms, 0.50),
                        "p95": self._percentile(completion_latency_ms, 0.95),
                        "p99": self._percentile(completion_latency_ms, 0.99),
                    },
                },
            }
            self.assertEqual(len(accepted_at), 9)
            self.assertEqual(completed_jobs, 6)
            self.assertGreater(
                report["results"]["throughput_jobs_per_second"], 0
            )
            self.assertEqual(idempotent_replays, 4)
            self.assertEqual(active_quota_rejections, 3)
            self.assertEqual(rate_limit_rejections, 3)
            self.assertEqual(retry_attempts, 1)
            self.assertEqual(duplicate_delivery_rejections, 2)
            self.assertEqual(retry_quota_rejections, 1)
            for metric in ("queue_wait_ms", "completion_latency_ms"):
                values = report["results"][metric]
                self.assertLessEqual(values["p50"], values["p95"])
                self.assertLessEqual(values["p95"], values["p99"])
            print(
                "PROVIDER_TENANT_LOAD_REPORT="
                + json.dumps(report, sort_keys=True)
            )
