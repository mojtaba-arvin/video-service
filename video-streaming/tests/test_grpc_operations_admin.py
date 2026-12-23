"""Tests for operator quota administration and owner-scoped history RPCs."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import grpc

from video_streaming.grpc import exceptions
from video_streaming.grpc.protos import streaming_pb2, streaming_pb2_grpc
from video_streaming.grpc.servicers.mixins.operations_admin import (
    OperationsAdminMixin,
)
from video_streaming.grpc.servicers.streaming_servicer import Streaming
from video_streaming.security import AuthorizationError, RequestPrincipal
from video_streaming.workflows.domain import TenantSubmissionRateExceeded


class AbortCall(Exception):
    def __init__(self, code, details):
        self.code = code
        self.details = details


class FakeContext:
    def abort(self, code, details):
        raise AbortCall(code, details)

    def set_code(self, code):
        self.code = code

    def set_details(self, details):
        self.details = details


class FakeRepository:
    def __init__(self):
        self.provision_args = None
        self.policy_limit = None
        self.audit_args = None
        self.webhook_args = None
        self.capacity_args = None

    def provision_tenant_job_quota_policy(self, **kwargs):
        self.provision_args = kwargs
        return {
            "tenant_id": kwargs["tenant_id"],
            "max_active_jobs": kwargs["max_active_jobs"],
            "max_submissions_per_minute": kwargs["max_submissions_per_minute"],
            "policy_version": 3,
            "updated_at": datetime(2026, 11, 25, tzinfo=timezone.utc),
        }

    def list_tenant_job_quota_policies(self, principal, limit):
        self.policy_limit = limit
        return [{
            "tenant_id": "tenant-a",
            "max_active_jobs": 12,
            "max_submissions_per_minute": 30,
            "policy_version": 3,
            "updated_at": datetime(2026, 11, 25, tzinfo=timezone.utc),
        }]

    def list_tenant_job_quota_audit_events(
            self, principal, tenant_id, limit):
        self.audit_args = (tenant_id, limit)
        return [
            {
                "tenant_id": "tenant-a",
                "previous_max_active_jobs": None,
                "max_active_jobs": 12,
                "previous_max_submissions_per_minute": None,
                "max_submissions_per_minute": None,
                "policy_version": 1,
                "operator_issuer": principal.issuer,
                "operator_subject": principal.subject,
                "reason": "Initial allocation",
                "created_at": datetime(2026, 11, 25, tzinfo=timezone.utc),
            },
            {
                "tenant_id": "tenant-a",
                "previous_max_active_jobs": 12,
                "max_active_jobs": 12,
                "previous_max_submissions_per_minute": 60,
                "max_submissions_per_minute": 30,
                "policy_version": 2,
                "operator_issuer": principal.issuer,
                "operator_subject": principal.subject,
                "reason": "Rate policy update",
                "created_at": datetime(2026, 11, 26, tzinfo=timezone.utc),
            },
        ]

    def provision_capacity_pool(self, **kwargs):
        self.capacity_args = kwargs
        return {
            "pool_id": kwargs["pool_id"], "pool_kind": kwargs["pool_kind"],
            "cpu_capacity_units": kwargs["cpu_capacity_units"],
            "enabled": kwargs["enabled"], "policy_version": 2,
            "updated_at": datetime(2026, 12, 2, tzinfo=timezone.utc),
        }

    def list_capacity_pools(self, principal, limit):
        return [{
            "pool_id": "cpu-default", "pool_kind": "CPU",
            "cpu_capacity_units": 64, "enabled": True,
            "policy_version": 2,
            "updated_at": datetime(2026, 12, 2, tzinfo=timezone.utc),
        }]

    def list_capacity_pool_audit_events(self, principal, pool_id, limit):
        return [{
            "pool_id": "cpu-default", "pool_kind": "CPU",
            "operator_issuer": principal.issuer, "operator_subject": principal.subject,
            "reason": "Initial CPU pool", "previous_cpu_capacity_units": None,
            "previous_enabled": None, "cpu_capacity_units": 64, "enabled": True,
            "policy_version": 1,
            "created_at": datetime(2026, 12, 2, tzinfo=timezone.utc),
        }]

    def provision_tenant_capacity_policy(self, **kwargs):
        self.capacity_args = kwargs
        return {
            "tenant_id": kwargs["tenant_id"], "max_active_attempts": kwargs["max_active_attempts"],
            "max_cpu_units": kwargs["max_cpu_units"], "policy_version": 1,
            "updated_at": datetime(2026, 12, 2, tzinfo=timezone.utc),
        }

    def list_tenant_capacity_policies(self, principal, limit):
        return [{
            "tenant_id": "tenant-a", "max_active_attempts": 8,
            "max_cpu_units": 32, "policy_version": 1,
            "updated_at": datetime(2026, 12, 2, tzinfo=timezone.utc),
        }]

    def list_tenant_capacity_policy_audit_events(self, principal, tenant_id, limit):
        return [{
            "tenant_id": "tenant-a", "operator_issuer": principal.issuer,
            "operator_subject": principal.subject, "reason": "Initial tenant budget",
            "previous_max_active_attempts": None, "previous_max_cpu_units": None,
            "max_active_attempts": 8, "max_cpu_units": 32, "policy_version": 1,
            "created_at": datetime(2026, 12, 2, tzinfo=timezone.utc),
        }]

    def list_capacity_reservations_requiring_reconciliation(self, principal, limit):
        return [{
            "job_id": "job-1", "workflow_id": "workflow-1",
            "stage_id": "stage-1", "attempt_id": "attempt-1",
            "tenant_id": "tenant-a", "pool_id": "cpu-default",
            "cpu_units": 4, "lease_owner": "worker-1",
            "lease_expires_at": datetime(2026, 12, 1, tzinfo=timezone.utc),
            "state": "RECONCILE_REQUIRED",
        }]

    def reconcile_capacity_reservation(self, **kwargs):
        self.capacity_args = kwargs
        return {
            "attempt_id": kwargs["attempt_id"], "state": "EXPIRED",
            "released_at": datetime(2026, 12, 2, tzinfo=timezone.utc),
            "termination_evidence_sha256": "a" * 64,
        }

    def list_webhook_delivery_history(self, tracking_id, principal, limit):
        self.webhook_args = (tracking_id, principal, limit)
        return [{
            "event_type": "WEBHOOK_DELIVERY_ATTEMPT_FAILED",
            "occurred_at": datetime(2026, 11, 25, tzinfo=timezone.utc),
            "stage_id": "stage-1",
            "attempt_id": "attempt-1",
            "payload": {
                "delivery_id": "d" * 64,
                "http_status": 503,
                "failure_code": "HTTP_5XX",
            },
        }]


class OperationsAdminService(OperationsAdminMixin):
    pb2 = streaming_pb2


class OperationsAdminRpcTests(unittest.TestCase):
    def setUp(self):
        self.principal = RequestPrincipal(
            issuer="https://issuer.example.test/",
            subject="operator-1",
            tenant_id="operator-tenant",
            scopes=frozenset(["video.tenant.quota.admin", "video.capacity.admin", "video.jobs:read"]),
            roles=frozenset(),
            authentication_method="bearer",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        self.repository = FakeRepository()
        self.service = OperationsAdminService()
        self.context = FakeContext()

    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_workflow_repository"
    )
    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_request_principal"
    )
    def test_capacity_admin_rejects_omitted_policy_fields(
            self, get_principal, get_repository):
        get_principal.return_value = self.principal
        get_repository.return_value = self.repository
        with self.assertRaises(AbortCall) as pool_error:
            self.service.provision_capacity_pool(
                streaming_pb2.ProvisionCapacityPoolRequest(
                    pool_id="cpu-default", cpu_capacity_units=64,
                    pool_kind="CPU", reason="Missing enabled presence",
                ),
                self.context,
            )
        self.assertEqual(pool_error.exception.code, grpc.StatusCode.INVALID_ARGUMENT)

        with self.assertRaises(AbortCall) as tenant_error:
            self.service.provision_tenant_capacity_policy(
                streaming_pb2.ProvisionTenantCapacityPolicyRequest(
                    tenant_id="tenant-a", max_cpu_units=32,
                    reason="Missing attempt budget presence",
                ),
                self.context,
            )
        self.assertEqual(tenant_error.exception.code, grpc.StatusCode.INVALID_ARGUMENT)
        self.assertIsNone(self.repository.capacity_args)

    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_workflow_repository"
    )
    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_request_principal"
    )
    def test_capacity_admin_provision_inventory_and_reconciliation(
            self, get_principal, get_repository):
        get_principal.return_value = self.principal
        get_repository.return_value = self.repository

        pool = self.service.provision_capacity_pool(
            streaming_pb2.ProvisionCapacityPoolRequest(
                pool_id="cpu-default", cpu_capacity_units=64,
                enabled=True, pool_kind="CPU", reason="Initial CPU pool",
            ),
            self.context,
        )
        self.assertEqual(pool.policy_version, 2)
        self.assertEqual(self.repository.capacity_args["reason"], "Initial CPU pool")
        self.assertEqual(self.repository.capacity_args["operator_principal"], self.principal)

        pools = self.service.list_capacity_pools(
            streaming_pb2.ListCapacityPoolsRequest(limit=20), self.context
        )
        self.assertEqual(pools.pools[0].pool_id, "cpu-default")

        pool_audit = self.service.list_capacity_pool_audit_events(
            streaming_pb2.ListCapacityPoolAuditEventsRequest(
                pool_id="cpu-default", limit=20
            ), self.context
        )
        self.assertEqual(pool_audit.events[0].reason, "Initial CPU pool")
        self.assertFalse(pool_audit.events[0].previous_capacity_available)

        tenant_policy = self.service.provision_tenant_capacity_policy(
            streaming_pb2.ProvisionTenantCapacityPolicyRequest(
                tenant_id="tenant-a", max_active_attempts=8,
                max_cpu_units=32, reason="Initial tenant budget",
            ), self.context
        )
        self.assertEqual(tenant_policy.max_cpu_units, 32)
        tenant_policies = self.service.list_tenant_capacity_policies(
            streaming_pb2.ListTenantCapacityPoliciesRequest(limit=20), self.context
        )
        self.assertEqual(tenant_policies.policies[0].tenant_id, "tenant-a")
        tenant_audit = self.service.list_tenant_capacity_policy_audit_events(
            streaming_pb2.ListTenantCapacityPolicyAuditEventsRequest(
                tenant_id="tenant-a", limit=20
            ), self.context
        )
        self.assertEqual(tenant_audit.events[0].reason, "Initial tenant budget")

        reservations = self.service.list_capacity_reservations_requiring_reconciliation(
            streaming_pb2.ListCapacityReservationsRequest(limit=20), self.context
        )
        self.assertEqual(reservations.reservations[0].state, "RECONCILE_REQUIRED")
        self.assertEqual(reservations.reservations[0].attempt_id, "attempt-1")

        reconciled = self.service.reconcile_capacity_reservation(
            streaming_pb2.ReconcileCapacityReservationRequest(
                attempt_id="attempt-1",
                termination_evidence_reference="supervisor-receipt:attempt-1:abc12345",
                reason="Verified worker process termination",
            ),
            self.context,
        )
        self.assertEqual(reconciled.state, "EXPIRED")
        self.assertEqual(reconciled.termination_evidence_sha256, "a" * 64)
        self.assertEqual(
            self.repository.capacity_args["termination_evidence"],
            "supervisor-receipt:attempt-1:abc12345",
        )

    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_workflow_repository"
    )
    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_request_principal"
    )
    def test_provision_policy_uses_authenticated_operator_and_reason(
            self, get_principal, get_repository):
        get_principal.return_value = self.principal
        get_repository.return_value = self.repository
        request = streaming_pb2.ProvisionTenantJobQuotaPolicyRequest(
            tenant_id="tenant-a",
            max_active_jobs=12,
            max_submissions_per_minute=30,
            reason="Approved capacity increase",
        )

        response = self.service.provision_tenant_job_quota_policy(
            request, self.context
        )

        self.assertEqual(response.tenant_id, "tenant-a")
        self.assertEqual(response.max_active_jobs, 12)
        self.assertEqual(response.max_submissions_per_minute, 30)
        self.assertEqual(response.policy_version, 3)
        self.assertEqual(
            self.repository.provision_args["operator_principal"],
            self.principal,
        )
        self.assertEqual(
            self.repository.provision_args["reason"],
            "Approved capacity increase",
        )
        self.assertEqual(
            self.repository.provision_args["max_submissions_per_minute"], 30
        )

    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_workflow_repository"
    )
    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_request_principal"
    )
    def test_quota_admin_rpc_fails_closed_without_admin_scope(
            self, get_principal, get_repository):
        unprivileged = RequestPrincipal(
            issuer=self.principal.issuer,
            subject="ordinary-user",
            tenant_id="tenant-a",
            scopes=frozenset(["video.jobs:read"]),
            roles=frozenset(),
            authentication_method="bearer",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        )
        get_principal.return_value = unprivileged
        get_repository.return_value = self.repository
        with self.assertRaises(AbortCall) as caught:
            self.service.list_tenant_job_quota_policies(
                streaming_pb2.ListTenantJobQuotaPoliciesRequest(),
                self.context,
            )
        self.assertEqual(caught.exception.code, grpc.StatusCode.PERMISSION_DENIED)
        self.assertIsNone(self.repository.policy_limit)

    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_workflow_repository"
    )
    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_request_principal"
    )
    def test_policy_inventory_and_audit_history_are_bounded(
            self, get_principal, get_repository):
        get_principal.return_value = self.principal
        get_repository.return_value = self.repository

        policies = self.service.list_tenant_job_quota_policies(
            streaming_pb2.ListTenantJobQuotaPoliciesRequest(limit=25),
            self.context,
        )
        self.assertEqual(self.repository.policy_limit, 25)
        self.assertEqual(policies.policies[0].max_active_jobs, 12)
        self.assertEqual(
            policies.policies[0].max_submissions_per_minute, 30
        )

        audit = self.service.list_tenant_job_quota_audit_events(
            streaming_pb2.ListTenantJobQuotaAuditEventsRequest(
                tenant_id="tenant-a", limit=10
            ),
            self.context,
        )
        self.assertEqual(self.repository.audit_args, ("tenant-a", 10))
        self.assertEqual(len(audit.events), 2)
        historical, current = audit.events
        self.assertFalse(historical.previous_limit_available)
        self.assertFalse(historical.previous_rate_limit_available)
        self.assertEqual(historical.max_submissions_per_minute, 0)
        self.assertFalse(historical.max_submissions_per_minute_available)
        self.assertEqual(historical.reason, "Initial allocation")
        self.assertTrue(current.previous_rate_limit_available)
        self.assertEqual(current.previous_max_submissions_per_minute, 60)
        self.assertEqual(current.max_submissions_per_minute, 30)
        self.assertTrue(current.max_submissions_per_minute_available)
        self.assertEqual(current.reason, "Rate policy update")

    def test_submission_rate_limit_sets_resource_exhausted_on_the_wire(self):
        context = FakeContext()
        with self.assertRaises(
            exceptions.TenantSubmissionRateExceededException
        ) as caught:
            Streaming._exception_handler(TenantSubmissionRateExceeded(), context)
        self.assertEqual(
            caught.exception.status_code, grpc.StatusCode.RESOURCE_EXHAUSTED
        )
        self.assertEqual(context.code, grpc.StatusCode.RESOURCE_EXHAUSTED)
        self.assertEqual(
            context.details,
            "Tenant submission rate limit has been reached",
        )

    def test_submission_rate_limit_is_resource_exhausted_over_loopback_grpc(self):
        server = grpc.server(ThreadPoolExecutor(max_workers=1))
        servicer = Streaming()

        def reject_submission(_request, _context):
            raise TenantSubmissionRateExceeded()

        servicer._create_job = reject_submission
        servicer._add_to_server(server)
        port = server.add_insecure_port("127.0.0.1:0")
        self.assertGreater(port, 0)
        server.start()
        channel = grpc.insecure_channel("127.0.0.1:{}".format(port))
        try:
            stub = streaming_pb2_grpc.StreamingStub(channel)
            with self.assertRaises(grpc.RpcError) as caught:
                stub.create_job(streaming_pb2.JobRequest(), timeout=3)
            self.assertEqual(
                caught.exception.code(), grpc.StatusCode.RESOURCE_EXHAUSTED
            )
            self.assertEqual(
                caught.exception.details(),
                "Tenant submission rate limit has been reached",
            )
        finally:
            channel.close()
            server.stop(0).wait()

    def test_active_job_quota_sets_resource_exhausted_on_the_wire(self):
        from video_streaming.workflows.domain import TenantQuotaExceeded
        context = FakeContext()
        with self.assertRaises(exceptions.TenantJobQuotaExceededException):
            Streaming._exception_handler(TenantQuotaExceeded(), context)
        self.assertEqual(context.code, grpc.StatusCode.RESOURCE_EXHAUSTED)

    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_workflow_repository"
    )
    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_request_principal"
    )
    def test_webhook_history_maps_only_allowlisted_delivery_fields(
            self, get_principal, get_repository):
        get_principal.return_value = self.principal
        get_repository.return_value = self.repository

        response = self.service.get_webhook_delivery_history(
            streaming_pb2.GetWebhookDeliveryHistoryRequest(
                tracking_id="job-1", limit=20
            ),
            self.context,
        )

        self.assertEqual(self.repository.webhook_args[0], "job-1")
        self.assertEqual(self.repository.webhook_args[2], 20)
        event = response.events[0]
        self.assertEqual(event.event_type, "WEBHOOK_DELIVERY_ATTEMPT_FAILED")
        self.assertEqual(event.http_status, 503)
        self.assertTrue(event.http_status_available)
        self.assertEqual(event.failure_code, "HTTP_5XX")
        self.assertEqual(event.delivery_id, "d" * 64)

    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_workflow_repository"
    )
    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_request_principal"
    )
    def test_webhook_history_hides_missing_and_foreign_jobs(
            self, get_principal, get_repository):
        get_principal.return_value = self.principal
        repository = self.repository

        def denied(*_args, **_kwargs):
            raise AuthorizationError("Resource not found or access denied")

        repository.list_webhook_delivery_history = denied
        get_repository.return_value = repository
        with self.assertRaises(AbortCall) as caught:
            self.service.get_webhook_delivery_history(
                streaming_pb2.GetWebhookDeliveryHistoryRequest(
                    tracking_id="foreign-job"
                ),
                self.context,
            )
        self.assertEqual(caught.exception.code, grpc.StatusCode.NOT_FOUND)


    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_workflow_repository"
    )
    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_request_principal"
    )
    def test_capacity_pool_requires_explicit_enabled_presence(
            self, get_principal, get_repository):
        get_principal.return_value = self.principal
        get_repository.return_value = self.repository
        request = streaming_pb2.ProvisionCapacityPoolRequest(
            pool_id="cpu-default",
            cpu_capacity_units=64,
            pool_kind="CPU",
            reason="Explicit presence test",
        )
        self.assertFalse(request.HasField("enabled"))
        with self.assertRaises(AbortCall) as caught:
            self.service.provision_capacity_pool(request, self.context)
        self.assertEqual(caught.exception.code, grpc.StatusCode.INVALID_ARGUMENT)
        get_repository.assert_not_called()
        self.assertIsNone(self.repository.capacity_args)

        request.enabled = False
        self.assertTrue(request.HasField("enabled"))
        self.service.provision_capacity_pool(request, self.context)
        self.assertFalse(self.repository.capacity_args["enabled"])

    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_workflow_repository"
    )
    @patch(
        "video_streaming.grpc.servicers.mixins.operations_admin.get_request_principal"
    )
    def test_capacity_pool_presence_validation_does_not_mask_permission_denial(
            self, get_principal, get_repository):
        get_principal.return_value = RequestPrincipal(
            issuer=self.principal.issuer,
            subject=self.principal.subject,
            tenant_id=self.principal.tenant_id,
            scopes=frozenset(["video.jobs:read"]),
            roles=frozenset(),
            authentication_method="bearer",
            expires_at=self.principal.expires_at,
        )
        get_repository.return_value = self.repository
        request = streaming_pb2.ProvisionCapacityPoolRequest(
            pool_id="cpu-default",
            cpu_capacity_units=64,
            pool_kind="CPU",
            reason="Unauthorized presence test",
        )
        with self.assertRaises(AbortCall) as caught:
            self.service.provision_capacity_pool(request, self.context)
        self.assertEqual(caught.exception.code, grpc.StatusCode.PERMISSION_DENIED)
        self.assertIsNone(self.repository.capacity_args)


if __name__ == "__main__":
    unittest.main()
