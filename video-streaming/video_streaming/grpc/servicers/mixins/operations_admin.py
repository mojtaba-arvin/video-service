"""Authenticated administrative and bounded operational-history RPCs."""

import grpc

from video_streaming.grpc.authentication import get_request_principal
from video_streaming.security import AuthorizationError, require_scope
from video_streaming.workflows.domain import InvalidStateTransition
from video_streaming.workflows.service import get_workflow_repository


class OperationsAdminMixin:
    """Expose narrow operator and Job-owner repository operations over gRPC."""

    @staticmethod
    def _operator_principal(context):
        principal = get_request_principal()
        try:
            require_scope(principal, "video.tenant.quota.admin")
        except AuthorizationError:
            context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "Quota administration permission is required",
            )
        return principal

    @staticmethod
    def _isoformat(value):
        return value.isoformat() if value is not None else ""

    def provision_tenant_job_quota_policy(self, request, context):
        principal = self._operator_principal(context)
        repository = get_workflow_repository(required=True)
        try:
            result = repository.provision_tenant_job_quota_policy(
                tenant_id=request.tenant_id,
                max_active_jobs=request.max_active_jobs,
                operator_principal=principal,
                reason=request.reason,
                max_submissions_per_minute=(
                    request.max_submissions_per_minute or 60
                ),
            )
            updated_at = self._isoformat(result["updated_at"])
        except AuthorizationError:
            context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "Quota administration permission is required",
            )
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        return self.pb2.TenantJobQuotaPolicyResponse(
            tenant_id=result["tenant_id"],
            max_active_jobs=result["max_active_jobs"],
            policy_version=result["policy_version"],
            max_submissions_per_minute=result["max_submissions_per_minute"],
            updated_at=updated_at,
        )

    def list_tenant_job_quota_policies(self, request, context):
        principal = self._operator_principal(context)
        repository = get_workflow_repository(required=True)
        limit = request.limit or 100
        try:
            policies = repository.list_tenant_job_quota_policies(
                principal, limit=limit
            )
        except AuthorizationError:
            context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "Quota administration permission is required",
            )
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        return self.pb2.ListTenantJobQuotaPoliciesResponse(
            policies=[
                self.pb2.TenantJobQuotaPolicyResponse(
                    tenant_id=item["tenant_id"],
                    max_active_jobs=item["max_active_jobs"],
                    policy_version=item["policy_version"],
                    max_submissions_per_minute=item["max_submissions_per_minute"],
                    updated_at=self._isoformat(item["updated_at"]),
                )
                for item in policies
            ]
        )

    def list_tenant_job_quota_audit_events(self, request, context):
        principal = self._operator_principal(context)
        repository = get_workflow_repository(required=True)
        limit = request.limit or 100
        try:
            events = repository.list_tenant_job_quota_audit_events(
                principal,
                tenant_id=request.tenant_id or None,
                limit=limit,
            )
        except AuthorizationError:
            context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "Quota administration permission is required",
            )
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        return self.pb2.ListTenantJobQuotaAuditEventsResponse(
            events=[
                self.pb2.TenantJobQuotaAuditEvent(
                    tenant_id=item["tenant_id"],
                    previous_max_active_jobs=(
                        item["previous_max_active_jobs"] or 0
                    ),
                    previous_limit_available=(
                        item["previous_max_active_jobs"] is not None
                    ),
                    max_active_jobs=item["max_active_jobs"],
                    policy_version=item["policy_version"],
                    operator_issuer=item["operator_issuer"],
                    operator_subject=item["operator_subject"],
                    reason=item["reason"],
                    created_at=self._isoformat(item["created_at"]),
                    previous_max_submissions_per_minute=(
                        item["previous_max_submissions_per_minute"] or 0
                    ),
                    previous_rate_limit_available=(
                        item["previous_max_submissions_per_minute"] is not None
                    ),
                    max_submissions_per_minute=(
                        item["max_submissions_per_minute"] or 0
                    ),
                    max_submissions_per_minute_available=(
                        item["max_submissions_per_minute"] is not None
                    ),
                )
                for item in events
            ]
        )

    def get_webhook_delivery_history(self, request, context):
        principal = get_request_principal()
        repository = get_workflow_repository(required=True)
        limit = request.limit or 50
        try:
            events = repository.list_webhook_delivery_history(
                request.tracking_id, principal, limit=limit
            )
        except AuthorizationError:
            context.abort(
                grpc.StatusCode.NOT_FOUND,
                "Resource not found",
            )
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        return self.pb2.WebhookDeliveryHistoryResponse(
            tracking_id=request.tracking_id,
            events=[
                self.pb2.WebhookDeliveryAttemptEvent(
                    event_type=item["event_type"],
                    occurred_at=self._isoformat(item["occurred_at"]),
                    stage_id=item["stage_id"] or "",
                    attempt_id=item["attempt_id"] or "",
                    delivery_id=item["payload"].get("delivery_id", ""),
                    http_status=item["payload"].get("http_status") or 0,
                    http_status_available=(
                        item["payload"].get("http_status") is not None
                    ),
                    failure_code=item["payload"].get("failure_code", ""),
                )
                for item in events
            ]
        )

    @staticmethod
    def _capacity_operator_principal(context):
        principal = get_request_principal()
        try:
            require_scope(principal, "video.capacity.admin")
        except AuthorizationError:
            context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "Capacity administration permission is required",
            )
        return principal

    def provision_capacity_pool(self, request, context):
        principal = self._capacity_operator_principal(context)
        if not request.HasField("enabled"):
            context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                "Capacity pool enabled must be explicitly specified",
            )
        repository = get_workflow_repository(required=True)
        try:
            result = repository.provision_capacity_pool(
                pool_id=request.pool_id,
                cpu_capacity_units=request.cpu_capacity_units,
                operator_principal=principal,
                reason=request.reason,
                enabled=request.enabled,
                pool_kind=request.pool_kind or "CPU",
            )
        except AuthorizationError:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Capacity administration permission is required")
        except InvalidStateTransition as exc:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, str(exc))
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        return self.pb2.CapacityPoolResponse(
            pool_id=result["pool_id"],
            pool_kind=result["pool_kind"],
            cpu_capacity_units=result["cpu_capacity_units"],
            enabled=result["enabled"],
            policy_version=result["policy_version"],
            updated_at=self._isoformat(result["updated_at"]),
        )

    def list_capacity_pools(self, request, context):
        principal = self._capacity_operator_principal(context)
        repository = get_workflow_repository(required=True)
        try:
            rows = repository.list_capacity_pools(principal, limit=request.limit or 100)
        except AuthorizationError:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Capacity administration permission is required")
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        return self.pb2.ListCapacityPoolsResponse(
            pools=[self.pb2.CapacityPoolResponse(
                pool_id=row["pool_id"],
                pool_kind=row["pool_kind"],
                cpu_capacity_units=row["cpu_capacity_units"],
                enabled=row["enabled"],
                policy_version=row["policy_version"],
                updated_at=self._isoformat(row["updated_at"]),
            ) for row in rows]
        )

    def list_capacity_pool_audit_events(self, request, context):
        principal = self._capacity_operator_principal(context)
        repository = get_workflow_repository(required=True)
        try:
            rows = repository.list_capacity_pool_audit_events(
                principal, pool_id=request.pool_id or None,
                limit=request.limit or 100,
            )
        except AuthorizationError:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Capacity administration permission is required")
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        return self.pb2.ListCapacityPoolAuditEventsResponse(
            events=[self.pb2.CapacityPoolAuditEvent(
                pool_id=row["pool_id"],
                pool_kind=row["pool_kind"],
                operator_issuer=row["operator_issuer"],
                operator_subject=row["operator_subject"],
                reason=row["reason"],
                previous_cpu_capacity_units=row["previous_cpu_capacity_units"] or 0,
                previous_capacity_available=row["previous_cpu_capacity_units"] is not None,
                previous_enabled=bool(row["previous_enabled"]),
                previous_enabled_available=row["previous_enabled"] is not None,
                cpu_capacity_units=row["cpu_capacity_units"],
                enabled=row["enabled"],
                policy_version=row["policy_version"],
                created_at=self._isoformat(row["created_at"]),
            ) for row in rows]
        )

    def provision_tenant_capacity_policy(self, request, context):
        principal = self._capacity_operator_principal(context)
        if not (
                request.HasField("max_active_attempts")
                and request.HasField("max_cpu_units")):
            context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                "max_active_attempts and max_cpu_units must be explicitly provided",
            )
        repository = get_workflow_repository(required=True)
        try:
            result = repository.provision_tenant_capacity_policy(
                tenant_id=request.tenant_id,
                max_active_attempts=request.max_active_attempts,
                max_cpu_units=request.max_cpu_units,
                operator_principal=principal,
                reason=request.reason,
            )
        except AuthorizationError:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Capacity administration permission is required")
        except InvalidStateTransition as exc:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, str(exc))
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        return self.pb2.TenantCapacityPolicyResponse(
            tenant_id=result["tenant_id"],
            max_active_attempts=result["max_active_attempts"],
            max_cpu_units=result["max_cpu_units"],
            policy_version=result["policy_version"],
            updated_at=self._isoformat(result["updated_at"]),
        )

    def list_tenant_capacity_policies(self, request, context):
        principal = self._capacity_operator_principal(context)
        repository = get_workflow_repository(required=True)
        try:
            rows = repository.list_tenant_capacity_policies(
                principal, limit=request.limit or 100
            )
        except AuthorizationError:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Capacity administration permission is required")
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        return self.pb2.ListTenantCapacityPoliciesResponse(
            policies=[self.pb2.TenantCapacityPolicyResponse(
                tenant_id=row["tenant_id"],
                max_active_attempts=row["max_active_attempts"],
                max_cpu_units=row["max_cpu_units"],
                policy_version=row["policy_version"],
                updated_at=self._isoformat(row["updated_at"]),
            ) for row in rows]
        )

    def list_tenant_capacity_policy_audit_events(self, request, context):
        principal = self._capacity_operator_principal(context)
        repository = get_workflow_repository(required=True)
        try:
            rows = repository.list_tenant_capacity_policy_audit_events(
                principal, tenant_id=request.tenant_id or None,
                limit=request.limit or 100,
            )
        except AuthorizationError:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Capacity administration permission is required")
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        return self.pb2.ListTenantCapacityPolicyAuditEventsResponse(
            events=[self.pb2.TenantCapacityPolicyAuditEvent(
                tenant_id=row["tenant_id"],
                operator_issuer=row["operator_issuer"],
                operator_subject=row["operator_subject"],
                reason=row["reason"],
                previous_max_active_attempts=row["previous_max_active_attempts"] or 0,
                previous_attempt_limit_available=row["previous_max_active_attempts"] is not None,
                previous_max_cpu_units=row["previous_max_cpu_units"] or 0,
                previous_cpu_limit_available=row["previous_max_cpu_units"] is not None,
                max_active_attempts=row["max_active_attempts"],
                max_cpu_units=row["max_cpu_units"],
                policy_version=row["policy_version"],
                created_at=self._isoformat(row["created_at"]),
            ) for row in rows]
        )

    def list_capacity_reservations_requiring_reconciliation(self, request, context):
        principal = self._capacity_operator_principal(context)
        repository = get_workflow_repository(required=True)
        try:
            rows = repository.list_capacity_reservations_requiring_reconciliation(
                principal, limit=request.limit or 100
            )
        except AuthorizationError:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Capacity administration permission is required")
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        return self.pb2.ListCapacityReservationsResponse(
            reservations=[self.pb2.CapacityReservationReconciliationItem(
                job_id=row["job_id"],
                workflow_id=row["workflow_id"],
                stage_id=row["stage_id"],
                attempt_id=row["attempt_id"],
                tenant_id=row["tenant_id"],
                pool_id=row["pool_id"],
                cpu_units=row["cpu_units"],
                lease_owner=row["lease_owner"],
                lease_expires_at=self._isoformat(row["lease_expires_at"]),
                state=row["state"],
            ) for row in rows]
        )

    def reconcile_capacity_reservation(self, request, context):
        principal = self._capacity_operator_principal(context)
        repository = get_workflow_repository(required=True)
        try:
            result = repository.reconcile_capacity_reservation(
                attempt_id=request.attempt_id,
                operator_principal=principal,
                termination_evidence=request.termination_evidence_reference,
                reason=request.reason,
            )
        except AuthorizationError:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "Capacity administration permission is required")
        except InvalidStateTransition as exc:
            context.abort(grpc.StatusCode.FAILED_PRECONDITION, str(exc))
        except ValueError as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        return self.pb2.ReconcileCapacityReservationResponse(
            attempt_id=result["attempt_id"],
            state=result["state"],
            released_at=self._isoformat(result["released_at"]),
            termination_evidence_sha256=result["termination_evidence_sha256"],
        )
