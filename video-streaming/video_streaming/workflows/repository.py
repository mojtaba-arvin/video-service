"""SQLAlchemy-backed source of truth for jobs, workflows and artifacts."""

import hashlib
import hmac
import json
import math
import os
import re
import secrets
import uuid
from copy import deepcopy
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone

from sqlalchemy import (
    JSON, BigInteger, Boolean, CheckConstraint, Column, DateTime, Float, ForeignKey,
    ForeignKeyConstraint, Index, Integer, Numeric, PrimaryKeyConstraint, String, Text,
    UniqueConstraint, create_engine, and_, or_,
    select, func, text, lateral, true, event, update, union_all, case, cast, literal,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased, declarative_base, sessionmaker

from .execution_plan import (
    execution_plan_sha256,
    validate_execution_plan,
)
from .artifacts import attempt_scoped_object_key
from .scheduling import fair_queue_order
from video_streaming.execution.termination_receipts import verify_termination_receipt
from .domain import (
    AttemptLeaseLost,
    AttemptState,
    CapacityUnavailable,
    IdempotencyConflict,
    InvalidStateTransition,
    ProviderAdmissionCapacityExceeded,
    JobState,
    StageState,
    StageAlreadyRunning,
    WorkflowState,
    ALLOWED_STAGE_TRANSITIONS,
)


Base = declarative_base()


def utcnow():
    return datetime.now(timezone.utc)


def _normalize_utc_datetime(value):
    """Normalize database-returned timestamps before aware UTC comparisons."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _operation_requires_termination_evidence(operation, cgroup_enabled=None):
    from video_streaming import settings
    from video_streaming.workflows.operation_contracts import OPERATION_CONTRACTS

    if cgroup_enabled is None:
        cgroup_enabled = settings.ATTEMPT_CGROUP_V2_ENABLED
    contract = OPERATION_CONTRACTS.get(operation)
    return bool(
        cgroup_enabled
        and contract is not None
        and contract.cancellation == "process_group_termination"
    )


def _lock_provider_global_admission(session):
    """Serialize provider-wide active-Job checks across tenant admissions."""
    if session.get_bind().dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(CAST(:lock_key AS BIGINT))"),
            {"lock_key": 0x5650524F56},
        )


def new_id():
    return str(uuid.uuid4())


def _plan_selection_from_job(job):
    metadata = job.metadata_json if isinstance(job.metadata_json, dict) else {}
    selection = metadata.get("plan_selection")
    return deepcopy(selection) if isinstance(selection, dict) else None


def _metadata_with_plan_selection(metadata, job):
    result = deepcopy(metadata) if isinstance(metadata, dict) else {}
    selection = _plan_selection_from_job(job)
    if selection is not None:
        result["plan_selection"] = selection
    return result


def _attempt_metrics_with_plan_selection(metrics, job):
    return _metadata_with_plan_selection(metrics, job)


class JobRecord(Base):
    __tablename__ = "workflow_jobs"
    __table_args__ = (
        CheckConstraint(
            "(owner_tenant_id IS NULL AND owner_issuer IS NULL AND "
            "owner_subject IS NULL) OR "
            "(owner_tenant_id IS NOT NULL AND owner_issuer IS NOT NULL AND "
            "owner_subject IS NOT NULL)",
            name="ck_workflow_job_owner_identity_complete",
        ),
        UniqueConstraint(
            "id", "owner_tenant_id", "owner_issuer", "owner_subject",
            name="uq_workflow_jobs_secret_owner",
        ),
        UniqueConstraint(
            "id", "owner_tenant_id",
            name="uq_workflow_jobs_tenant_identity",
        ),
        ForeignKeyConstraint(
            ["project_id", "owner_tenant_id"],
            [
                "workflow_creative_projects.id",
                "workflow_creative_projects.tenant_id",
            ],
            ondelete="RESTRICT",
            name="fk_workflow_job_project_tenant",
        ),
        ForeignKeyConstraint(
            ["project_revision_id", "project_id", "owner_tenant_id"],
            [
                "workflow_creative_project_revisions.id",
                "workflow_creative_project_revisions.project_id",
                "workflow_creative_project_revisions.tenant_id",
            ],
            ondelete="RESTRICT",
            name="fk_workflow_job_project_revision_tenant",
        ),
        CheckConstraint(
            "(project_id IS NULL AND project_revision_id IS NULL) OR "
            "(project_id IS NOT NULL AND project_revision_id IS NOT NULL "
            "AND owner_tenant_id IS NOT NULL)",
            name="ck_workflow_job_project_revision_pin_complete",
        ),
        UniqueConstraint(
            "id", "project_id", "project_revision_id", "owner_tenant_id",
            name="uq_workflow_job_project_revision_pin",
        ),
        Index(
            "ix_workflow_jobs_owner_tenant_created",
            "owner_tenant_id",
            "created_at",
        ),
    )

    id = Column(String(36), primary_key=True)
    idempotency_key = Column(String(255), nullable=False, unique=True)
    request_hash = Column(String(64), nullable=False)
    reference_id = Column(String(255), nullable=False, default="")
    owner_tenant_id = Column(String(255), nullable=True)
    project_id = Column(String(36), nullable=True)
    project_revision_id = Column(String(36), nullable=True)
    owner_issuer = Column(String(512), nullable=True)
    owner_subject = Column(String(255), nullable=True)
    state = Column(String(24), nullable=False, default=JobState.QUEUED.value)
    metadata_json = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    version = Column(Integer, nullable=False, default=1)


class LegacyTaskExecutionRecord(Base):
    """Durable identity and lease for one legacy Celery scratch execution."""

    __tablename__ = "workflow_legacy_task_executions"
    __table_args__ = (
        UniqueConstraint(
            "job_id", "stage_key",
            name="uq_workflow_legacy_task_job_stage",
        ),
        CheckConstraint(
            "length(stage_key) BETWEEN 1 AND 128",
            name="ck_workflow_legacy_task_stage_key",
        ),
        CheckConstraint(
            "task_family IN ('DOWNLOAD_INPUT', 'PROCESS_OUTPUT')",
            name="ck_workflow_legacy_task_family",
        ),
        CheckConstraint(
            "state IN ('PENDING', 'ACTIVE', 'HANDED_OFF', 'COMPLETE', "
            "'FAILED', 'CANCELLED', 'QUARANTINED')",
            name="ck_workflow_legacy_task_state",
        ),
        CheckConstraint(
            "attempt_generation >= 0",
            name="ck_workflow_legacy_task_generation",
        ),
        CheckConstraint(
            "(worker_id IS NULL AND boot_id IS NULL) OR "
            "(worker_id IS NOT NULL AND length(worker_id) > 0 "
            "AND boot_id IS NOT NULL AND length(boot_id) > 0)",
            name="ck_workflow_legacy_task_host_identity",
        ),
        CheckConstraint(
            "(process_pid IS NULL AND process_start_ticks IS NULL "
            "AND pid_namespace_inode IS NULL) OR "
            "(process_pid > 0 AND process_start_ticks > 0 "
            "AND pid_namespace_inode > 0)",
            name="ck_workflow_legacy_task_process_identity",
        ),
        CheckConstraint(
            "(lease_token_sha256 IS NULL AND lease_expires_at IS NULL) OR "
            "(lease_token_sha256 IS NOT NULL AND "
            "length(lease_token_sha256) = 64 AND lease_expires_at IS NOT NULL)",
            name="ck_workflow_legacy_task_lease",
        ),
        CheckConstraint(
            "(state != 'ACTIVE') OR "
            "(worker_id IS NOT NULL AND boot_id IS NOT NULL "
            "AND process_pid IS NOT NULL AND process_start_ticks IS NOT NULL "
            "AND pid_namespace_inode IS NOT NULL "
            "AND lease_token_sha256 IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_workflow_legacy_task_active_identity",
        ),
        CheckConstraint(
            "length(source_ref_sha256) = 64",
            name="ck_workflow_legacy_task_source_hash",
        ),
        CheckConstraint(
            "(source_bucket IS NULL AND source_object_key IS NULL "
            "AND source_file_name IS NULL AND source_input_type IS NULL) OR "
            "(source_bucket IS NOT NULL AND length(source_bucket) > 0 "
            "AND source_object_key IS NOT NULL AND length(source_object_key) > 0 "
            "AND source_file_name IS NOT NULL AND length(source_file_name) > 0 "
            "AND source_input_type IS NOT NULL "
            "AND source_input_type IN ('video', 'watermark'))",
            name="ck_workflow_legacy_task_source_reference",
        ),
        CheckConstraint(
            "(handoff_sha256 IS NULL AND handoff_size_bytes IS NULL) OR "
            "(handoff_sha256 IS NOT NULL AND length(handoff_sha256) = 64 "
            "AND handoff_size_bytes >= 0)",
            name="ck_workflow_legacy_task_handoff",
        ),
        CheckConstraint(
            "(state != 'HANDED_OFF') OR "
            "(handoff_sha256 IS NOT NULL AND handoff_size_bytes IS NOT NULL)",
            name="ck_workflow_legacy_task_handoff_state",
        ),
        CheckConstraint(
            "(state IN ('COMPLETE', 'FAILED', 'CANCELLED', 'QUARANTINED') "
            "AND terminal_at IS NOT NULL) OR "
            "(state NOT IN ('COMPLETE', 'FAILED', 'CANCELLED', 'QUARANTINED') "
            "AND terminal_at IS NULL)",
            name="ck_workflow_legacy_task_terminal",
        ),
        ForeignKeyConstraint(
            ["job_id"], ["workflow_jobs.id"],
            ondelete="RESTRICT",
            name="fk_workflow_legacy_task_job",
        ),
        Index(
            "ix_workflow_legacy_task_reaper",
            "worker_id", "boot_id", "state", "lease_expires_at", "updated_at",
        ),
    )

    id = Column(String(36), primary_key=True)
    job_id = Column(String(36), nullable=False)
    stage_key = Column(String(128), nullable=False)
    task_family = Column(String(32), nullable=False)
    state = Column(String(24), nullable=False, default="PENDING")
    attempt_generation = Column(Integer, nullable=False, default=0)
    worker_id = Column(String(255), nullable=True)
    boot_id = Column(String(64), nullable=True)
    process_pid = Column(BigInteger, nullable=True)
    process_start_ticks = Column(BigInteger, nullable=True)
    pid_namespace_inode = Column(BigInteger, nullable=True)
    lease_token_sha256 = Column(String(64), nullable=True)
    lease_expires_at = Column(DateTime(timezone=True), nullable=True)
    source_ref_sha256 = Column(String(64), nullable=False)
    source_bucket = Column(String(255), nullable=True)
    source_object_key = Column(String(1024), nullable=True)
    source_file_name = Column(String(255), nullable=True)
    source_input_type = Column(String(32), nullable=True)
    handoff_sha256 = Column(String(64), nullable=True)
    handoff_size_bytes = Column(BigInteger, nullable=True)
    last_error_code = Column(String(128), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    terminal_at = Column(DateTime(timezone=True), nullable=True)



class LegacyTaskConsumerRecord(Base):
    """One durable output consumer of a shared legacy input execution."""

    __tablename__ = "workflow_legacy_task_consumers"
    __table_args__ = (
        UniqueConstraint(
            "execution_id", "consumer_key",
            name="uq_workflow_legacy_task_consumer_key",
        ),
        CheckConstraint(
            "length(consumer_key) BETWEEN 1 AND 128",
            name="ck_workflow_legacy_task_consumer_key",
        ),
        CheckConstraint(
            "state IN ('PENDING', 'COMPLETE', 'FAILED', 'CANCELLED')",
            name="ck_workflow_legacy_task_consumer_state",
        ),
        CheckConstraint(
            "(state = 'PENDING' AND terminal_at IS NULL) OR "
            "(state IN ('COMPLETE', 'FAILED', 'CANCELLED') "
            "AND terminal_at IS NOT NULL)",
            name="ck_workflow_legacy_task_consumer_terminal",
        ),
        ForeignKeyConstraint(
            ["execution_id"],
            ["workflow_legacy_task_executions.id"],
            ondelete="RESTRICT",
            name="fk_workflow_legacy_task_consumer_execution",
        ),
        Index(
            "ix_workflow_legacy_task_consumer_state",
            "execution_id", "state", "consumer_key",
        ),
    )

    id = Column(String(36), primary_key=True)
    execution_id = Column(String(36), nullable=False)
    consumer_key = Column(String(128), nullable=False)
    state = Column(String(16), nullable=False, default="PENDING")
    last_error_code = Column(String(128), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    terminal_at = Column(DateTime(timezone=True), nullable=True)


class LegacyTaskConsumerResultRecord(Base):
    """Short-lived durable result used to replay a completed consumer task."""

    __tablename__ = "workflow_legacy_task_consumer_results"
    __table_args__ = (
        CheckConstraint(
            "length(task_id_sha256) = 64",
            name="ck_workflow_legacy_task_consumer_result_task_digest",
        ),
        CheckConstraint(
            "length(result_sha256) = 64",
            name="ck_workflow_legacy_task_consumer_result_payload_digest",
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_workflow_legacy_task_consumer_result_expiry",
        ),
        Index(
            "ix_workflow_legacy_task_consumer_results_expires_at",
            "expires_at",
        ),
    )

    task_id_sha256 = Column(String(64), primary_key=True)
    result_json = Column(JSON, nullable=False)
    consumer_bindings = Column(JSON, nullable=False, default=list)
    result_sha256 = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    expires_at = Column(DateTime(timezone=True), nullable=False)


class TenantJobQuotaPolicyRecord(Base):
    """Provisioned per-tenant cap for active durable and legacy Jobs."""

    __tablename__ = "workflow_tenant_job_quota_policies"
    __table_args__ = (
        CheckConstraint(
            "max_active_jobs >= 0",
            name="ck_workflow_tenant_job_quota_nonnegative",
        ),
        CheckConstraint(
            "max_submissions_per_minute >= 1",
            name="ck_workflow_tenant_job_quota_rate_positive",
        ),
    )

    tenant_id = Column(String(255), primary_key=True)
    max_active_jobs = Column(Integer, nullable=False)
    max_submissions_per_minute = Column(
        Integer, nullable=False, default=60, server_default="60"
    )
    policy_version = Column(Integer, nullable=False, default=1)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class TenantJobQuotaAuditRecord(Base):
    """Append-only operator audit trail for tenant admission policy changes."""

    __tablename__ = "workflow_tenant_job_quota_audit"
    __table_args__ = (
        CheckConstraint(
            "max_active_jobs >= 0",
            name="ck_workflow_tenant_job_quota_audit_nonnegative",
        ),
        CheckConstraint(
            "max_submissions_per_minute >= 1",
            name="ck_workflow_tenant_job_quota_audit_rate_positive",
        ),
        CheckConstraint(
            "previous_max_submissions_per_minute IS NULL OR previous_max_submissions_per_minute >= 1",
            name="ck_workflow_tenant_job_quota_audit_previous_rate_positive",
        ),
        CheckConstraint(
            "policy_version >= 1",
            name="ck_workflow_tenant_job_quota_audit_version",
        ),
        Index(
            "ix_workflow_tenant_job_quota_audit_tenant_created",
            "tenant_id", "created_at",
        ),
    )

    id = Column(String(36), primary_key=True)
    tenant_id = Column(String(255), nullable=False)
    operator_issuer = Column(String(512), nullable=False)
    operator_subject = Column(String(255), nullable=False)
    reason = Column(String(1000), nullable=False)
    previous_max_active_jobs = Column(Integer, nullable=True)
    max_active_jobs = Column(Integer, nullable=False)
    previous_max_submissions_per_minute = Column(Integer, nullable=True)
    # NULL preserves historical events written before submission-rate policy existed.
    max_submissions_per_minute = Column(Integer, nullable=True)
    policy_version = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class CapacityPoolRecord(Base):
    """Provisioned CPU pool; unsupported accelerator pools remain disabled."""

    __tablename__ = "workflow_capacity_pools"
    __table_args__ = (
        CheckConstraint(
            "pool_kind IN ('CPU', 'GPU', 'SPOT')",
            name="ck_workflow_capacity_pool_kind",
        ),
        CheckConstraint(
            "cpu_capacity_units > 0",
            name="ck_workflow_capacity_pool_cpu_positive",
        ),
        CheckConstraint(
            "pool_kind = 'CPU' OR enabled = false",
            name="ck_workflow_capacity_pool_unsupported_disabled",
        ),
        CheckConstraint(
            "policy_version >= 1",
            name="ck_workflow_capacity_pool_policy_version",
        ),
    )

    pool_id = Column(String(128), primary_key=True)
    pool_kind = Column(String(16), nullable=False, default="CPU")
    cpu_capacity_units = Column(Integer, nullable=False)
    enabled = Column(Boolean, nullable=False, default=False)
    policy_version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class CapacityPoolAuditRecord(Base):
    """Append-only audit trail for CPU pool capacity and activation changes."""

    __tablename__ = "workflow_capacity_pool_audit"
    __table_args__ = (
        CheckConstraint(
            "pool_kind IN ('CPU', 'GPU', 'SPOT')",
            name="ck_workflow_capacity_pool_audit_kind",
        ),
        CheckConstraint(
            "cpu_capacity_units > 0",
            name="ck_workflow_capacity_pool_audit_cpu_positive",
        ),
        CheckConstraint(
            "pool_kind = 'CPU' OR enabled = false",
            name="ck_workflow_capacity_pool_audit_unsupported_disabled",
        ),
        CheckConstraint(
            "policy_version >= 1",
            name="ck_workflow_capacity_pool_audit_policy_version",
        ),
        Index(
            "ix_workflow_capacity_pool_audit_pool_created",
            "pool_id", "created_at",
        ),
    )

    id = Column(String(36), primary_key=True)
    pool_id = Column(String(128), nullable=False)
    pool_kind = Column(String(16), nullable=False)
    operator_issuer = Column(String(512), nullable=False)
    operator_subject = Column(String(255), nullable=False)
    reason = Column(String(1000), nullable=False)
    previous_cpu_capacity_units = Column(Integer, nullable=True)
    previous_enabled = Column(Boolean, nullable=True)
    cpu_capacity_units = Column(Integer, nullable=False)
    enabled = Column(Boolean, nullable=False)
    policy_version = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class TenantCapacityPolicyRecord(Base):
    """Explicit per-tenant active-Attempt and reserved-CPU budget."""

    __tablename__ = "workflow_tenant_capacity_policies"
    __table_args__ = (
        CheckConstraint(
            "max_active_attempts >= 0",
            name="ck_workflow_tenant_capacity_attempts_nonnegative",
        ),
        CheckConstraint(
            "max_cpu_units >= 0",
            name="ck_workflow_tenant_capacity_cpu_nonnegative",
        ),
        CheckConstraint(
            "policy_version >= 1",
            name="ck_workflow_tenant_capacity_policy_version",
        ),
    )

    tenant_id = Column(String(255), primary_key=True)
    max_active_attempts = Column(Integer, nullable=False)
    max_cpu_units = Column(Integer, nullable=False)
    policy_version = Column(Integer, nullable=False, default=1)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class TenantCapacityPolicyAuditRecord(Base):
    """Append-only audit trail for per-tenant capacity policy changes."""

    __tablename__ = "workflow_tenant_capacity_policy_audit"
    __table_args__ = (
        CheckConstraint(
            "max_active_attempts >= 0",
            name="ck_workflow_tenant_capacity_audit_attempts_nonnegative",
        ),
        CheckConstraint(
            "max_cpu_units >= 0",
            name="ck_workflow_tenant_capacity_audit_cpu_nonnegative",
        ),
        CheckConstraint(
            "policy_version >= 1",
            name="ck_workflow_tenant_capacity_audit_policy_version",
        ),
        Index(
            "ix_workflow_tenant_capacity_audit_tenant_created",
            "tenant_id", "created_at",
        ),
    )

    id = Column(String(36), primary_key=True)
    tenant_id = Column(String(255), nullable=False)
    operator_issuer = Column(String(512), nullable=False)
    operator_subject = Column(String(255), nullable=False)
    reason = Column(String(1000), nullable=False)
    previous_max_active_attempts = Column(Integer, nullable=True)
    previous_max_cpu_units = Column(Integer, nullable=True)
    max_active_attempts = Column(Integer, nullable=False)
    max_cpu_units = Column(Integer, nullable=False)
    policy_version = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)




class CreativeProjectRecord(Base):
    """Tenant-owned root for durable creative continuity."""

    __tablename__ = "workflow_creative_projects"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", name="uq_workflow_creative_project_tenant"),
        Index("ix_workflow_creative_projects_tenant_created", "tenant_id", "created_at"),
    )

    id = Column(String(36), primary_key=True)
    tenant_id = Column(String(255), nullable=False)
    name = Column(String(255), nullable=False)
    created_by_issuer = Column(String(512), nullable=False)
    created_by_subject = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class CreativeProjectRevisionRecord(Base):
    """Immutable, tenant-scoped canonical snapshot of creative project state."""

    __tablename__ = "workflow_creative_project_revisions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "tenant_id"],
            ["workflow_creative_projects.id", "workflow_creative_projects.tenant_id"],
            ondelete="RESTRICT",
            name="fk_workflow_project_revision_project_tenant",
        ),
        UniqueConstraint(
            "project_id", "tenant_id", "revision_number",
            name="uq_workflow_project_revision_number",
        ),
        UniqueConstraint(
            "id", "project_id", "tenant_id",
            name="uq_workflow_project_revision_identity",
        ),
        CheckConstraint("revision_number >= 1", name="ck_workflow_project_revision_positive"),
        CheckConstraint("length(content_sha256) = 64", name="ck_workflow_project_revision_hash_length"),
        Index(
            "ix_workflow_project_revisions_project_created",
            "project_id", "tenant_id", "created_at",
        ),
    )

    id = Column(String(36), primary_key=True)
    project_id = Column(String(36), nullable=False)
    tenant_id = Column(String(255), nullable=False)
    revision_number = Column(Integer, nullable=False)
    content_json = Column(JSON, nullable=False)
    content_sha256 = Column(String(64), nullable=False)
    created_by_issuer = Column(String(512), nullable=False)
    created_by_subject = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class CreativeSceneRecord(Base):
    """Stable, project-scoped scene identity; name/order are presentation data."""

    __tablename__ = "workflow_creative_scenes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "tenant_id"],
            ["workflow_creative_projects.id", "workflow_creative_projects.tenant_id"],
            ondelete="RESTRICT",
            name="fk_workflow_creative_scene_project",
        ),
        UniqueConstraint(
            "id", "project_id", "tenant_id",
            name="uq_workflow_creative_scene_project_identity",
        ),
        CheckConstraint("sort_order >= 0", name="ck_workflow_creative_scene_order"),
        Index(
            "ix_workflow_creative_scenes_project_order",
            "project_id", "tenant_id", "sort_order",
        ),
    )

    id = Column(String(36), primary_key=True)
    project_id = Column(String(36), nullable=False)
    tenant_id = Column(String(255), nullable=False)
    name = Column(String(255), nullable=False)
    sort_order = Column(Integer, nullable=False, default=0)
    created_by_issuer = Column(String(512), nullable=False)
    created_by_subject = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class CreativeShotRecord(Base):
    """Stable shot identity constrained to a scene in the same project/tenant."""

    __tablename__ = "workflow_creative_shots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "tenant_id"],
            ["workflow_creative_projects.id", "workflow_creative_projects.tenant_id"],
            ondelete="RESTRICT",
            name="fk_workflow_creative_shot_project",
        ),
        ForeignKeyConstraint(
            ["scene_id", "project_id", "tenant_id"],
            [
                "workflow_creative_scenes.id",
                "workflow_creative_scenes.project_id",
                "workflow_creative_scenes.tenant_id",
            ],
            ondelete="RESTRICT",
            name="fk_workflow_creative_shot_scene_project",
        ),
        UniqueConstraint(
            "id", "project_id", "tenant_id",
            name="uq_workflow_creative_shot_project_identity",
        ),
        CheckConstraint("sort_order >= 0", name="ck_workflow_creative_shot_order"),
        Index(
            "ix_workflow_creative_shots_scene_order",
            "scene_id", "project_id", "tenant_id", "sort_order",
        ),
    )

    id = Column(String(36), primary_key=True)
    project_id = Column(String(36), nullable=False)
    tenant_id = Column(String(255), nullable=False)
    scene_id = Column(String(36), nullable=False)
    name = Column(String(255), nullable=False)
    sort_order = Column(Integer, nullable=False, default=0)
    created_by_issuer = Column(String(512), nullable=False)
    created_by_subject = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class CreativeCharacterRecord(Base):
    """Stable, project-scoped character identity."""

    __tablename__ = "workflow_creative_characters"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "tenant_id"],
            ["workflow_creative_projects.id", "workflow_creative_projects.tenant_id"],
            ondelete="RESTRICT",
            name="fk_workflow_creative_character_project",
        ),
        UniqueConstraint(
            "id", "project_id", "tenant_id",
            name="uq_workflow_creative_character_project_identity",
        ),
        CheckConstraint(
            "sort_order >= 0", name="ck_workflow_creative_character_order"
        ),
        Index(
            "ix_workflow_creative_characters_project_order",
            "project_id", "tenant_id", "sort_order",
        ),
    )

    id = Column(String(36), primary_key=True)
    project_id = Column(String(36), nullable=False)
    tenant_id = Column(String(255), nullable=False)
    name = Column(String(255), nullable=False)
    sort_order = Column(Integer, nullable=False, default=0)
    created_by_issuer = Column(String(512), nullable=False)
    created_by_subject = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class CreativeAssetRecord(Base):
    """Project-scoped logical Asset bound to a same-tenant immutable artifact."""

    __tablename__ = "workflow_creative_assets"
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "tenant_id"],
            ["workflow_creative_projects.id", "workflow_creative_projects.tenant_id"],
            ondelete="RESTRICT",
            name="fk_workflow_creative_asset_project",
        ),
        ForeignKeyConstraint(
            ["source_job_id", "tenant_id"],
            ["workflow_jobs.id", "workflow_jobs.owner_tenant_id"],
            ondelete="RESTRICT",
            name="fk_workflow_creative_asset_source_job_tenant",
        ),
        ForeignKeyConstraint(
            ["artifact_id", "source_job_id"],
            ["workflow_artifacts.id", "workflow_artifacts.job_id"],
            ondelete="RESTRICT",
            name="fk_workflow_creative_asset_artifact_job",
        ),
        UniqueConstraint(
            "id", "project_id", "tenant_id",
            name="uq_workflow_creative_asset_project_identity",
        ),
        UniqueConstraint(
            "artifact_id", "project_id", "tenant_id",
            name="uq_workflow_creative_asset_artifact_project",
        ),
        UniqueConstraint(
            "id", "project_id", "tenant_id", "artifact_id", "source_job_id",
            name="uq_workflow_creative_asset_source_identity",
        ),
        UniqueConstraint(
            "id", "project_id", "tenant_id", "content_sha256",
            name="uq_workflow_creative_asset_content_identity",
        ),
        CheckConstraint("sort_order >= 0", name="ck_workflow_creative_asset_order"),
        CheckConstraint(
            "length(content_sha256) = 64",
            name="ck_workflow_creative_asset_hash_length",
        ),
        CheckConstraint(
            "size_bytes IS NULL OR size_bytes >= 0",
            name="ck_workflow_creative_asset_size",
        ),
        Index(
            "ix_workflow_creative_assets_project_order",
            "project_id", "tenant_id", "sort_order",
        ),
    )

    id = Column(String(36), primary_key=True)
    project_id = Column(String(36), nullable=False)
    tenant_id = Column(String(255), nullable=False)
    artifact_id = Column(String(36), nullable=False)
    source_job_id = Column(String(36), nullable=False)
    name = Column(String(255), nullable=False)
    asset_type = Column(String(64), nullable=False)
    content_sha256 = Column(String(64), nullable=False)
    media_type = Column(String(128), nullable=True)
    size_bytes = Column(BigInteger, nullable=True)
    sort_order = Column(Integer, nullable=False, default=0)
    created_by_issuer = Column(String(512), nullable=False)
    created_by_subject = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class CreativeProjectRevisionReferenceRecord(Base):
    """Immutable typed entity membership captured by one project revision."""

    __tablename__ = "workflow_creative_project_revision_references"
    __table_args__ = (
        ForeignKeyConstraint(
            ["revision_id", "project_id", "tenant_id"],
            [
                "workflow_creative_project_revisions.id",
                "workflow_creative_project_revisions.project_id",
                "workflow_creative_project_revisions.tenant_id",
            ],
            ondelete="RESTRICT",
            name="fk_workflow_project_revision_reference_revision",
        ),
        ForeignKeyConstraint(
            ["scene_id", "project_id", "tenant_id"],
            [
                "workflow_creative_scenes.id",
                "workflow_creative_scenes.project_id",
                "workflow_creative_scenes.tenant_id",
            ],
            ondelete="RESTRICT",
            name="fk_workflow_project_revision_reference_scene",
        ),
        ForeignKeyConstraint(
            ["shot_id", "project_id", "tenant_id"],
            [
                "workflow_creative_shots.id",
                "workflow_creative_shots.project_id",
                "workflow_creative_shots.tenant_id",
            ],
            ondelete="RESTRICT",
            name="fk_workflow_project_revision_reference_shot",
        ),
        ForeignKeyConstraint(
            ["character_id", "project_id", "tenant_id"],
            [
                "workflow_creative_characters.id",
                "workflow_creative_characters.project_id",
                "workflow_creative_characters.tenant_id",
            ],
            ondelete="RESTRICT",
            name="fk_workflow_project_revision_reference_character",
        ),
        ForeignKeyConstraint(
            ["asset_id", "project_id", "tenant_id"],
            [
                "workflow_creative_assets.id",
                "workflow_creative_assets.project_id",
                "workflow_creative_assets.tenant_id",
            ],
            ondelete="RESTRICT",
            name="fk_workflow_project_revision_reference_asset",
        ),
        CheckConstraint(
            "(CASE WHEN scene_id IS NULL THEN 0 ELSE 1 END + "
            "CASE WHEN shot_id IS NULL THEN 0 ELSE 1 END + "
            "CASE WHEN character_id IS NULL THEN 0 ELSE 1 END + "
            "CASE WHEN asset_id IS NULL THEN 0 ELSE 1 END) = 1",
            name="ck_workflow_project_revision_reference_one_type",
        ),
        UniqueConstraint(
            "revision_id", "scene_id",
            name="uq_workflow_project_revision_reference_scene",
        ),
        UniqueConstraint(
            "revision_id", "shot_id",
            name="uq_workflow_project_revision_reference_shot",
        ),
        UniqueConstraint(
            "revision_id", "character_id",
            name="uq_workflow_project_revision_reference_character",
        ),
        UniqueConstraint(
            "revision_id", "asset_id",
            name="uq_workflow_project_revision_reference_asset",
        ),
        Index(
            "ix_workflow_project_revision_references_revision",
            "revision_id", "project_id", "tenant_id",
        ),
    )

    id = Column(String(36), primary_key=True)
    revision_id = Column(String(36), nullable=False)
    project_id = Column(String(36), nullable=False)
    tenant_id = Column(String(255), nullable=False)
    scene_id = Column(String(36), nullable=True)
    shot_id = Column(String(36), nullable=True)
    character_id = Column(String(36), nullable=True)
    asset_id = Column(String(36), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class CreativeAssetProvenanceRecord(Base):
    """Immutable lineage for one committed project Asset."""

    __tablename__ = "workflow_creative_asset_provenance"
    __table_args__ = (
        ForeignKeyConstraint(
            ["asset_id", "project_id", "tenant_id", "artifact_id", "job_id"],
            [
                "workflow_creative_assets.id",
                "workflow_creative_assets.project_id",
                "workflow_creative_assets.tenant_id",
                "workflow_creative_assets.artifact_id",
                "workflow_creative_assets.source_job_id",
            ],
            ondelete="RESTRICT",
            name="fk_workflow_creative_provenance_asset",
        ),
        ForeignKeyConstraint(
            ["project_revision_id", "project_id", "tenant_id"],
            [
                "workflow_creative_project_revisions.id",
                "workflow_creative_project_revisions.project_id",
                "workflow_creative_project_revisions.tenant_id",
            ],
            ondelete="RESTRICT",
            name="fk_workflow_creative_provenance_revision",
        ),
        ForeignKeyConstraint(
            ["job_id", "tenant_id"],
            ["workflow_jobs.id", "workflow_jobs.owner_tenant_id"],
            ondelete="RESTRICT",
            name="fk_workflow_creative_provenance_job_tenant",
        ),
        ForeignKeyConstraint(
            ["job_id", "project_id", "project_revision_id", "tenant_id"],
            [
                "workflow_jobs.id",
                "workflow_jobs.project_id",
                "workflow_jobs.project_revision_id",
                "workflow_jobs.owner_tenant_id",
            ],
            ondelete="RESTRICT",
            name="fk_workflow_creative_provenance_job_revision_pin",
        ),
        ForeignKeyConstraint(
            ["workflow_id", "job_id"],
            ["workflow_workflows.id", "workflow_workflows.job_id"],
            ondelete="RESTRICT",
            name="fk_workflow_creative_provenance_workflow_job",
        ),
        ForeignKeyConstraint(
            ["stage_id", "workflow_id"],
            ["workflow_stages.id", "workflow_stages.workflow_id"],
            ondelete="RESTRICT",
            name="fk_workflow_creative_provenance_stage_workflow",
        ),
        ForeignKeyConstraint(
            ["attempt_id", "stage_id"],
            ["workflow_attempts.id", "workflow_attempts.stage_id"],
            ondelete="RESTRICT",
            name="fk_workflow_creative_provenance_attempt_stage",
        ),
        ForeignKeyConstraint(
            ["artifact_id", "job_id", "stage_id", "attempt_id"],
            [
                "workflow_artifacts.id",
                "workflow_artifacts.job_id",
                "workflow_artifacts.stage_id",
                "workflow_artifacts.attempt_id",
            ],
            ondelete="RESTRICT",
            name="fk_workflow_creative_provenance_artifact_execution",
        ),
        CheckConstraint(
            "operation_contract_version >= 1",
            name="ck_workflow_creative_provenance_operation_version",
        ),
        CheckConstraint(
            "execution_plan_schema_version >= 1",
            name="ck_workflow_creative_provenance_plan_schema_version",
        ),
        CheckConstraint(
            "length(execution_plan_fingerprint) = 64",
            name="ck_workflow_creative_provenance_plan_fingerprint",
        ),
        CheckConstraint(
            "length(validation_evidence_sha256) = 64",
            name="ck_workflow_creative_provenance_validation_hash",
        ),
        CheckConstraint(
            "(validation_evidence_json->>'status' = 'PASSED') IS TRUE",
            name="ck_workflow_creative_provenance_validation_passed",
        ),
        UniqueConstraint(
            "asset_id", "project_id", "tenant_id",
            name="uq_workflow_creative_asset_provenance_asset",
        ),
        UniqueConstraint(
            "id", "project_id", "tenant_id",
            name="uq_workflow_creative_asset_provenance_identity",
        ),
        Index(
            "ix_workflow_creative_asset_provenance_project_created",
            "project_id", "tenant_id", "created_at",
        ),
    )

    id = Column(String(36), primary_key=True)
    asset_id = Column(String(36), nullable=False)
    project_id = Column(String(36), nullable=False)
    tenant_id = Column(String(255), nullable=False)
    artifact_id = Column(String(36), nullable=False)
    job_id = Column(String(36), nullable=False)
    workflow_id = Column(String(36), nullable=False)
    stage_id = Column(String(36), nullable=False)
    attempt_id = Column(String(36), nullable=False)
    project_revision_id = Column(String(36), nullable=False)
    operation_id = Column(String(128), nullable=False)
    operation_contract_version = Column(Integer, nullable=False)
    workflow_version = Column(String(64), nullable=False)
    execution_plan_schema_version = Column(Integer, nullable=False)
    execution_plan_fingerprint = Column(String(64), nullable=False)
    prompt_config_revision_id = Column(String(128), nullable=False)
    validation_evidence_json = Column(JSON, nullable=False)
    validation_evidence_sha256 = Column(String(64), nullable=False)
    is_sealed = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class CreativeAssetProvenanceParentRecord(Base):
    """Immutable input Asset IDs and content hashes for one lineage record."""

    __tablename__ = "workflow_creative_asset_provenance_parents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["provenance_id", "project_id", "tenant_id"],
            [
                "workflow_creative_asset_provenance.id",
                "workflow_creative_asset_provenance.project_id",
                "workflow_creative_asset_provenance.tenant_id",
            ],
            ondelete="RESTRICT",
            name="fk_workflow_creative_provenance_parent_provenance",
        ),
        ForeignKeyConstraint(
            [
                "parent_asset_id", "project_id", "tenant_id",
                "parent_content_sha256",
            ],
            [
                "workflow_creative_assets.id",
                "workflow_creative_assets.project_id",
                "workflow_creative_assets.tenant_id",
                "workflow_creative_assets.content_sha256",
            ],
            ondelete="RESTRICT",
            name="fk_workflow_creative_provenance_parent_asset_hash",
        ),
        CheckConstraint(
            "length(parent_content_sha256) = 64",
            name="ck_workflow_creative_provenance_parent_hash",
        ),
        PrimaryKeyConstraint("provenance_id", "parent_asset_id"),
        Index(
            "ix_workflow_creative_provenance_parents_project",
            "project_id", "tenant_id", "parent_asset_id",
        ),
    )

    provenance_id = Column(String(36), nullable=False)
    project_id = Column(String(36), nullable=False)
    tenant_id = Column(String(255), nullable=False)
    parent_asset_id = Column(String(36), nullable=False)
    parent_content_sha256 = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class JobSecretRecord(Base):
    """Encrypted callback material bound to the exact durable Job owner."""

    __tablename__ = "workflow_job_secrets"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "tenant_id", "issuer", "subject"],
            [
                "workflow_jobs.id",
                "workflow_jobs.owner_tenant_id",
                "workflow_jobs.owner_issuer",
                "workflow_jobs.owner_subject",
            ],
            ondelete="CASCADE",
            name="fk_workflow_job_secrets_owner",
        ),
        UniqueConstraint(
            "job_id", "purpose", "version",
            name="uq_workflow_job_secret_purpose_version",
        ),
        CheckConstraint("version >= 1", name="ck_workflow_job_secret_version"),
        CheckConstraint(
            "status IN ('ACTIVE', 'REVOKED', 'DELETED')",
            name="ck_workflow_job_secret_status",
        ),
        Index(
            "ix_workflow_job_secrets_scope",
            "job_id", "tenant_id", "purpose", "status",
        ),
    )

    secret_id = Column(String(64), primary_key=True)
    job_id = Column(String(36), nullable=False)
    tenant_id = Column(String(255), nullable=False)
    issuer = Column(String(512), nullable=False)
    subject = Column(String(255), nullable=False)
    purpose = Column(String(128), nullable=False)
    version = Column(Integer, nullable=False, default=1)
    algorithm = Column(String(32), nullable=False)
    nonce = Column(String(64), nullable=False)
    ciphertext = Column(Text, nullable=False)
    wrapped_dek = Column(Text, nullable=False)
    kms_key_id = Column(String(512), nullable=False)
    status = Column(String(16), nullable=False, default="ACTIVE")
    created_at = Column(DateTime(timezone=True), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)


class PlanOutputsRecord(Base):
    """Immutable provider-owned output declarations accepted with a Workflow."""

    __tablename__ = "workflow_plan_outputs"
    __table_args__ = (
        CheckConstraint("schema_version = 2", name="ck_workflow_plan_outputs_schema_version"),
        CheckConstraint("length(sha256) = 64", name="ck_workflow_plan_outputs_sha256_length"),
    )

    workflow_id = Column(
        String(36), ForeignKey("workflow_workflows.id", ondelete="CASCADE"),
        primary_key=True,
    )
    schema_version = Column(Integer, nullable=False, default=2)
    sha256 = Column(String(64), nullable=False)
    document_json = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


@event.listens_for(PlanOutputsRecord, "before_update")
def _reject_plan_outputs_update(mapper, connection, target):
    raise ValueError("accepted PlanOutputs v2 documents are immutable")


class PlanOutputsV3Record(Base):
    """Immutable, tenant-scoped Pareto plans, keyed by source and request identity."""

    __tablename__ = "workflow_plan_outputs_v3"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "source_ref_sha256", "request_key",
            name="uq_workflow_plan_outputs_v3_request",
        ),
        CheckConstraint("schema_version = 3", name="ck_workflow_plan_outputs_v3_schema_version"),
        CheckConstraint("length(source_ref_sha256) = 64", name="ck_workflow_plan_outputs_v3_source_sha256"),
        CheckConstraint("length(request_hash) = 64", name="ck_workflow_plan_outputs_v3_request_hash"),
        CheckConstraint("length(plan_digest) = 64", name="ck_workflow_plan_outputs_v3_plan_digest"),
    )

    id = Column(String(36), primary_key=True)
    schema_version = Column(Integer, nullable=False, default=3)
    tenant_id = Column(String(255), nullable=False)
    source_ref_sha256 = Column(String(64), nullable=False)
    request_key = Column(String(128), nullable=False)
    request_hash = Column(String(64), nullable=False)
    plan_digest = Column(String(64), nullable=False)
    model_version = Column(String(64), nullable=False)
    profile_evidence_json = Column(JSON, nullable=False)
    price_card_versions_json = Column(JSON, nullable=False)
    document_json = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


@event.listens_for(PlanOutputsV3Record, "before_update")
def _reject_plan_outputs_v3_update(mapper, connection, target):
    raise ValueError("accepted PlanOutputs v3 documents are immutable")


@event.listens_for(PlanOutputsV3Record, "before_delete")
def _reject_plan_outputs_v3_delete(mapper, connection, target):
    raise ValueError("accepted PlanOutputs v3 documents are immutable")


class WorkflowRecord(Base):
    __tablename__ = "workflow_workflows"
    __table_args__ = (
        CheckConstraint(
            "(execution_plan_json IS NULL AND "
            "execution_plan_fingerprint IS NULL AND "
            "execution_plan_schema_version IS NULL AND workflow_version IS NULL) "
            "OR (execution_plan_json IS NOT NULL AND "
            "execution_plan_fingerprint IS NOT NULL AND "
            "execution_plan_schema_version IS NOT NULL AND workflow_version IS NOT NULL)",
            name="ck_workflow_execution_plan_snapshot_complete",
        ),
        UniqueConstraint(
            "id", "job_id", name="uq_workflow_workflow_job_identity"
        ),
    )

    id = Column(String(36), primary_key=True)
    job_id = Column(
        String(36), ForeignKey("workflow_jobs.id", ondelete="CASCADE"),
        nullable=False, unique=True,
    )
    name = Column(String(128), nullable=False)
    state = Column(String(24), nullable=False, default=WorkflowState.QUEUED.value)
    dispatch_enabled = Column(Boolean, nullable=False, default=True)
    execution_backend = Column(String(64), nullable=True)
    workflow_version = Column(String(64), nullable=True)
    execution_plan_schema_version = Column(Integer, nullable=True)
    execution_plan_fingerprint = Column(String(64), nullable=True)
    execution_plan_json = Column(JSON(none_as_null=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class StageRecord(Base):
    __tablename__ = "workflow_stages"
    __table_args__ = (
        UniqueConstraint("workflow_id", "stage_key", name="uq_workflow_stage_key"),
        UniqueConstraint("id", "workflow_id", name="uq_workflow_stage_id_workflow"),
        Index("ix_workflow_stages_status_updated", "status", "updated_at"),
        Index(
            "ix_workflow_stages_capacity_retry_scan",
            "status", "capacity_retry_not_before",
            "capacity_retry_scan_after", "capacity_wakeup_dead_at",
        ),
    )

    id = Column(String(36), primary_key=True)
    workflow_id = Column(
        String(36), ForeignKey("workflow_workflows.id", ondelete="CASCADE"),
        nullable=False,
    )
    stage_key = Column(String(128), nullable=False)
    operation = Column(String(128), nullable=False)
    status = Column(String(24), nullable=False, default=StageState.PENDING.value)
    ordinal = Column(Integer, nullable=False, default=0)
    input_contract_json = Column(JSON, nullable=False, default=dict)
    output_contract_json = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    version = Column(Integer, nullable=False, default=1)
    operation_contract_version = Column(Integer, nullable=False, default=1)
    capacity_retry_scan_after = Column(DateTime(timezone=True), nullable=True)
    capacity_wakeup_dead_at = Column(DateTime(timezone=True), nullable=True)
    capacity_retry_not_before = Column(DateTime(timezone=True), nullable=True)
    capacity_deferral_count = Column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    capacity_retry_reason_codes = Column(JSON, nullable=True)
    capacity_deferral_stage_version = Column(Integer, nullable=True)
    capacity_wakeup_sequence = Column(
        Integer, nullable=False, default=0, server_default=text("0")
    )


class StageDependencyRecord(Base):
    """Normalized, same-workflow dependency edge between durable stages."""

    __tablename__ = "workflow_stage_dependencies"
    __table_args__ = (
        CheckConstraint(
            "stage_id <> depends_on_stage_id",
            name="ck_workflow_stage_dependency_not_self",
        ),
        ForeignKeyConstraint(
            ["stage_id", "workflow_id"],
            ["workflow_stages.id", "workflow_stages.workflow_id"],
            ondelete="CASCADE",
            name="fk_workflow_stage_dependency_stage",
        ),
        ForeignKeyConstraint(
            ["depends_on_stage_id", "workflow_id"],
            ["workflow_stages.id", "workflow_stages.workflow_id"],
            ondelete="CASCADE",
            name="fk_workflow_stage_dependency_parent",
        ),
        Index(
            "ix_workflow_stage_dependencies_workflow",
            "workflow_id", "stage_id",
        ),
    )

    stage_id = Column(String(36), primary_key=True)
    depends_on_stage_id = Column(String(36), primary_key=True)
    workflow_id = Column(String(36), nullable=False)


class AttemptRecord(Base):
    __tablename__ = "workflow_attempts"
    __table_args__ = (
        UniqueConstraint("stage_id", "attempt_number", name="uq_stage_attempt_number"),
        UniqueConstraint("id", "stage_id", name="uq_workflow_attempt_stage_identity"),
        CheckConstraint(
            "(lease_owner IS NULL AND lease_token_hash IS NULL AND "
            "lease_expires_at IS NULL AND heartbeat_at IS NULL) OR "
            "(lease_owner IS NOT NULL AND lease_token_hash IS NOT NULL AND "
            "lease_expires_at IS NOT NULL AND heartbeat_at IS NOT NULL)",
            name="ck_workflow_attempt_lease_complete",
        ),
        Index("ix_workflow_attempts_state_started", "state", "started_at"),
        Index("ix_workflow_attempts_lease_expiry", "state", "lease_expires_at"),
        Index(
            "ix_workflow_attempts_supervisor_scan",
            "lease_owner", "state", "lease_expires_at",
            "supervisor_scan_attempted_at",
        ),
    )

    id = Column(String(36), primary_key=True)
    stage_id = Column(
        String(36), ForeignKey("workflow_stages.id", ondelete="CASCADE"),
        nullable=False,
    )
    attempt_number = Column(Integer, nullable=False)
    state = Column(String(24), nullable=False, default=AttemptState.RUNNING.value)
    execution_backend = Column(String(64), nullable=True)
    execution_ref = Column(String(255), nullable=True)
    lease_owner = Column(String(255), nullable=True)
    lease_token_hash = Column(String(64), nullable=True)
    lease_expires_at = Column(DateTime(timezone=True), nullable=True)
    heartbeat_at = Column(DateTime(timezone=True), nullable=True)
    supervisor_scan_attempted_at = Column(DateTime(timezone=True), nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    duration_ms = Column(BigInteger, nullable=True)
    cpu_seconds = Column(Float, nullable=True)
    peak_memory_bytes = Column(BigInteger, nullable=True)
    input_bytes = Column(BigInteger, nullable=True)
    output_bytes = Column(BigInteger, nullable=True)
    artifact_count = Column(Integer, nullable=False, default=0)
    estimated_cost = Column(Numeric(18, 8), nullable=True)
    cost_currency = Column(String(8), nullable=True)
    pricing_model_id = Column(String(128), nullable=True)
    pricing_model_version = Column(String(64), nullable=True)
    pricing_snapshot_json = Column(JSON, nullable=True)
    metrics_json = Column(JSON, nullable=False, default=dict)
    error_code = Column(String(128), nullable=True)
    error_message = Column(Text, nullable=True)


class CapacityReservationRecord(Base):
    """Lease-fenced CPU reservation owned by exactly one durable Attempt."""

    __tablename__ = "workflow_capacity_reservations"
    __table_args__ = (
        UniqueConstraint("attempt_id", name="uq_workflow_capacity_reservation_attempt"),
        ForeignKeyConstraint(
            ["job_id", "tenant_id"],
            ["workflow_jobs.id", "workflow_jobs.owner_tenant_id"],
            ondelete="CASCADE",
            name="fk_workflow_capacity_reservation_job_tenant",
        ),
        ForeignKeyConstraint(
            ["workflow_id", "job_id"],
            ["workflow_workflows.id", "workflow_workflows.job_id"],
            ondelete="CASCADE",
            name="fk_workflow_capacity_reservation_workflow_job",
        ),
        ForeignKeyConstraint(
            ["stage_id", "workflow_id"],
            ["workflow_stages.id", "workflow_stages.workflow_id"],
            ondelete="CASCADE",
            name="fk_workflow_capacity_reservation_stage_workflow",
        ),
        ForeignKeyConstraint(
            ["attempt_id", "stage_id"],
            ["workflow_attempts.id", "workflow_attempts.stage_id"],
            ondelete="CASCADE",
            name="fk_workflow_capacity_reservation_attempt_stage",
        ),
        ForeignKeyConstraint(
            ["pool_id"],
            ["workflow_capacity_pools.pool_id"],
            ondelete="RESTRICT",
            name="fk_workflow_capacity_reservation_pool",
        ),
        CheckConstraint(
            "cpu_units > 0",
            name="ck_workflow_capacity_reservation_cpu_positive",
        ),
        CheckConstraint(
            "policy_version >= 1",
            name="ck_workflow_capacity_reservation_policy_version",
        ),
        CheckConstraint(
            "state IN ('RESERVED', 'RELEASED', 'EXPIRED', 'RECONCILE_REQUIRED')",
            name="ck_workflow_capacity_reservation_state",
        ),
        CheckConstraint(
            "lease_owner IS NOT NULL AND lease_token_hash IS NOT NULL "
            "AND lease_expires_at IS NOT NULL",
            name="ck_workflow_capacity_reservation_lease_complete",
        ),
        CheckConstraint(
            "(state = 'RESERVED' AND released_at IS NULL) OR "
            "(state IN ('RELEASED', 'EXPIRED') AND released_at IS NOT NULL) OR "
            "state = 'RECONCILE_REQUIRED'",
            name="ck_workflow_capacity_reservation_release_state",
        ),
        Index(
            "ix_workflow_capacity_reservations_pool_state_expiry",
            "pool_id", "state", "lease_expires_at",
        ),
        Index(
            "ix_workflow_capacity_reservations_tenant_state",
            "tenant_id", "state",
        ),
        Index(
            "ix_workflow_capacity_reservations_supervisor_scan",
            "termination_evidence_required", "state", "lease_expires_at",
            "supervisor_scan_attempted_at",
        ),
    )

    id = Column(String(36), primary_key=True)
    job_id = Column(String(36), nullable=False)
    workflow_id = Column(String(36), nullable=False)
    stage_id = Column(String(36), nullable=False)
    attempt_id = Column(String(36), nullable=False)
    tenant_id = Column(String(255), nullable=False)
    pool_id = Column(String(128), nullable=False)
    cpu_units = Column(Integer, nullable=False)
    policy_version = Column(Integer, nullable=False)
    lease_owner = Column(String(255), nullable=False)
    lease_token_hash = Column(String(64), nullable=False)
    lease_expires_at = Column(DateTime(timezone=True), nullable=False)
    termination_evidence_required = Column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    state = Column(String(24), nullable=False, default="RESERVED")
    decision_json = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    released_at = Column(DateTime(timezone=True), nullable=True)
    supervisor_scan_attempted_at = Column(DateTime(timezone=True), nullable=True)




class ArtifactRecord(Base):
    __tablename__ = "workflow_artifacts"
    __table_args__ = (
        UniqueConstraint(
            "stage_id", "attempt_id", "logical_name",
            name="uq_stage_attempt_artifact_name",
        ),
        UniqueConstraint(
            "id", "job_id", name="uq_workflow_artifact_job_identity"
        ),
        UniqueConstraint(
            "id", "job_id", "stage_id", "attempt_id",
            name="uq_workflow_artifact_execution_identity",
        ),
        Index("ix_workflow_artifacts_job_type", "job_id", "artifact_type"),
        Index("ix_workflow_artifacts_job_output_attempt", "job_id", "output_id", "attempt_id"),
    )

    id = Column(String(36), primary_key=True)
    job_id = Column(
        String(36), ForeignKey("workflow_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    stage_id = Column(
        String(36), ForeignKey("workflow_stages.id", ondelete="SET NULL"),
        nullable=True,
    )
    attempt_id = Column(
        String(36), ForeignKey("workflow_attempts.id", ondelete="SET NULL"),
        nullable=True,
    )
    artifact_type = Column(String(64), nullable=False)
    output_id = Column(String(128), nullable=True)
    logical_name = Column(String(255), nullable=False)
    uri = Column(Text, nullable=True)
    media_type = Column(String(128), nullable=True)
    size_bytes = Column(BigInteger, nullable=True)
    checksum_sha256 = Column(String(64), nullable=True)
    status = Column(String(24), nullable=False, default="AVAILABLE")
    metadata_json = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class WorkflowEventRecord(Base):
    __tablename__ = "workflow_events"
    __table_args__ = (
        Index("ix_workflow_events_job_time", "job_id", "occurred_at"),
        Index("ix_workflow_events_stage_time", "stage_id", "occurred_at"),
    )

    id = Column(String(36), primary_key=True)
    job_id = Column(
        String(36), ForeignKey("workflow_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    workflow_id = Column(
        String(36), ForeignKey("workflow_workflows.id", ondelete="CASCADE"),
        nullable=False,
    )
    stage_id = Column(
        String(36), ForeignKey("workflow_stages.id", ondelete="SET NULL"),
        nullable=True,
    )
    attempt_id = Column(
        String(36), ForeignKey("workflow_attempts.id", ondelete="SET NULL"),
        nullable=True,
    )
    event_type = Column(String(80), nullable=False)
    from_state = Column(String(24), nullable=True)
    to_state = Column(String(24), nullable=True)
    occurred_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    payload_json = Column(JSON, nullable=False, default=dict)


class WorkflowTenantDispatchCursorRecord(Base):
    """Durable round-robin cursor that prevents cross-batch tenant starvation."""

    __tablename__ = "workflow_tenant_dispatch_cursors"

    tenant_id = Column(String(255), primary_key=True)
    last_claimed_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class OutboxRecord(Base):
    """Durable, leased reference to an immutable workflow execution plan."""

    __tablename__ = "workflow_outbox"
    __table_args__ = (
        UniqueConstraint("dedupe_key", name="uq_workflow_outbox_dedupe_key"),
        CheckConstraint(
            "state IN ('PENDING', 'PROCESSING', 'PUBLISHED', 'DEAD', 'CANCELLED')",
            name="ck_workflow_outbox_state",
        ),
        CheckConstraint(
            "schema_version >= 1",
            name="ck_workflow_outbox_schema_version",
        ),
        CheckConstraint(
            "(state = 'PROCESSING' AND locked_by IS NOT NULL AND "
            "lock_token_hash IS NOT NULL AND lease_expires_at IS NOT NULL) OR "
            "(state <> 'PROCESSING' AND locked_by IS NULL AND "
            "lock_token_hash IS NULL AND lease_expires_at IS NULL)",
            name="ck_workflow_outbox_lease_complete",
        ),
        CheckConstraint("attempts >= 0", name="ck_workflow_outbox_attempts"),
        Index(
            "ix_workflow_outbox_ready",
            "state", "available_at", "lease_expires_at",
        ),
        Index("ix_workflow_outbox_job_created", "job_id", "created_at"),
        Index(
            "ix_workflow_outbox_tenant_head",
            "tenant_id", "state", "available_at", "created_at", "id",
        ),
        Index(
            "ix_workflow_outbox_tenant_expired_lease",
            "tenant_id", "lease_expires_at", "available_at", "created_at", "id",
            postgresql_where=text(
                "state = 'PROCESSING' AND lease_expires_at IS NOT NULL"
            ),
        ),
    )

    id = Column(String(36), primary_key=True)
    job_id = Column(
        String(36), ForeignKey("workflow_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    workflow_id = Column(
        String(36), ForeignKey("workflow_workflows.id", ondelete="CASCADE"),
        nullable=False,
    )
    tenant_id = Column(
        String(255), nullable=False, default="system",
        server_default=text("'system'"),
    )
    event_type = Column(String(80), nullable=False)
    schema_version = Column(Integer, nullable=False, default=1)
    plan_version = Column(String(64), nullable=False)
    plan_fingerprint = Column(String(64), nullable=False)
    dedupe_key = Column(String(255), nullable=False)
    payload_json = Column(JSON, nullable=False)
    state = Column(String(16), nullable=False, default="PENDING")
    attempts = Column(Integer, nullable=False, default=0)
    available_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    locked_by = Column(String(255), nullable=True)
    lock_token_hash = Column(String(64), nullable=True)
    lease_expires_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    published_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(String(128), nullable=True)


@event.listens_for(OutboxRecord, "before_insert")
def _populate_outbox_tenant_id(mapper, connection, target):
    """Derive default Outbox tenancy from its authoritative Job row."""
    if target.tenant_id not in (None, "system"):
        return
    owner_tenant_id = connection.execute(
        select(JobRecord.owner_tenant_id).where(JobRecord.id == target.job_id)
    ).scalar_one_or_none()
    target.tenant_id = owner_tenant_id or "system"


class PlaybackSessionRecord(Base):
    __tablename__ = "playback_sessions"
    __table_args__ = (
        Index("ix_playback_sessions_stage_started", "stage_id", "started_at"),
        Index("ix_playback_sessions_job_started", "job_id", "started_at"),
    )

    id = Column(String(36), primary_key=True)
    job_id = Column(
        String(36), ForeignKey("workflow_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    stage_id = Column(
        String(36), ForeignKey("workflow_stages.id", ondelete="CASCADE"),
        nullable=False,
    )
    manifest_artifact_id = Column(
        String(36), ForeignKey("workflow_artifacts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    token_hash = Column(String(64), nullable=False)
    client_version = Column(String(64), nullable=False, default="")
    status = Column(String(16), nullable=False, default="ACTIVE")
    started_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    last_event_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    playback_started_at = Column(DateTime(timezone=True), nullable=True)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    startup_ms = Column(BigInteger, nullable=True)
    buffering_started_at = Column(DateTime(timezone=True), nullable=True)
    rebuffer_count = Column(Integer, nullable=False, default=0)
    total_buffering_ms = Column(BigInteger, nullable=False, default=0)
    decoder_error_count = Column(Integer, nullable=False, default=0)


class PlaybackEventRecord(Base):
    __tablename__ = "playback_events"
    __table_args__ = (
        UniqueConstraint(
            "session_id", "event_id", name="uq_playback_session_event_id"
        ),
        Index("ix_playback_events_session_time", "session_id", "received_at"),
    )

    id = Column(String(36), primary_key=True)
    session_id = Column(
        String(36), ForeignKey("playback_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    event_id = Column(String(128), nullable=False)
    event_type = Column(String(32), nullable=False)
    payload_hash = Column(String(64), nullable=False)
    received_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    duration_ms = Column(BigInteger, nullable=True)
    startup_ms = Column(BigInteger, nullable=True)
    error_code = Column(String(128), nullable=True)
    metadata_json = Column(JSON, nullable=False, default=dict)


class AttemptTerminationReceiptRecord(Base):
    """Append-only authenticated supervisor evidence for one exact Attempt."""

    __tablename__ = "workflow_attempt_termination_receipts"
    __table_args__ = (
        UniqueConstraint(
            "attempt_id",
            name="uq_workflow_attempt_termination_receipt_attempt",
        ),
        UniqueConstraint(
            "receipt_sha256",
            name="uq_workflow_attempt_termination_receipt_hash",
        ),
        ForeignKeyConstraint(
            ["attempt_id", "stage_id"],
            ["workflow_attempts.id", "workflow_attempts.stage_id"],
            ondelete="RESTRICT",
            name="fk_workflow_attempt_termination_receipt_attempt_stage",
        ),
        ForeignKeyConstraint(
            ["stage_id", "workflow_id"],
            ["workflow_stages.id", "workflow_stages.workflow_id"],
            ondelete="RESTRICT",
            name="fk_workflow_attempt_termination_receipt_stage_workflow",
        ),
        ForeignKeyConstraint(
            ["workflow_id", "job_id"],
            ["workflow_workflows.id", "workflow_workflows.job_id"],
            ondelete="RESTRICT",
            name="fk_workflow_attempt_termination_receipt_workflow_job",
        ),
        CheckConstraint(
            "length(lease_identity_sha256) = 64",
            name="ck_workflow_attempt_termination_receipt_lease_hash",
        ),
        CheckConstraint(
            "length(receipt_sha256) = 64",
            name="ck_workflow_attempt_termination_receipt_hash",
        ),
        CheckConstraint(
            "length(signature_sha256) = 64",
            name="ck_workflow_attempt_termination_receipt_signature_hash",
        ),
        CheckConstraint(
            "length(worker_id) > 0 AND length(key_id) > 0",
            name="ck_workflow_attempt_termination_receipt_identity",
        ),
        CheckConstraint(
            "scope_device > 0 AND scope_inode > 0 AND monotonic_ns > 0",
            name="ck_workflow_attempt_termination_receipt_scope_identity",
        ),
        CheckConstraint(
            "outcome IN ('NATURAL_EXIT', 'CGROUP_KILL', 'SUPERVISOR_RESTART')",
            name="ck_workflow_attempt_termination_receipt_outcome",
        ),
        Index(
            "ix_workflow_attempt_termination_receipts_job_time",
            "job_id", "created_at",
        ),
    )

    id = Column(String(36), primary_key=True)
    attempt_id = Column(String(36), nullable=False)
    stage_id = Column(String(36), nullable=False)
    workflow_id = Column(String(36), nullable=False)
    job_id = Column(String(36), nullable=False)
    lease_identity_sha256 = Column(String(64), nullable=False)
    worker_id = Column(String(255), nullable=False)
    scope_id = Column(String(255), nullable=False)
    scope_device = Column(BigInteger, nullable=False)
    scope_inode = Column(BigInteger, nullable=False)
    boot_id = Column(String(64), nullable=False)
    monotonic_ns = Column(BigInteger, nullable=False)
    observed_at = Column(DateTime(timezone=True), nullable=False)
    outcome = Column(String(32), nullable=False)
    process_exit_codes_json = Column(JSON, nullable=False)
    key_id = Column(String(128), nullable=False)
    signature_sha256 = Column(String(64), nullable=False)
    receipt_sha256 = Column(String(64), nullable=False)
    payload_json = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class AttemptScopeOwnershipRecord(Base):
    """Durable host-local cgroup identity independent of worker leases."""

    __tablename__ = "workflow_attempt_scope_ownership"
    __table_args__ = (
        UniqueConstraint(
            "attempt_id",
            name="uq_workflow_attempt_scope_ownership_attempt",
        ),
        UniqueConstraint(
            "worker_id", "boot_id", "scope_id",
            name="uq_workflow_attempt_scope_ownership_name",
        ),
        ForeignKeyConstraint(
            ["attempt_id", "stage_id"],
            ["workflow_attempts.id", "workflow_attempts.stage_id"],
            ondelete="RESTRICT",
            name="fk_workflow_attempt_scope_ownership_attempt_stage",
        ),
        ForeignKeyConstraint(
            ["stage_id", "workflow_id"],
            ["workflow_stages.id", "workflow_stages.workflow_id"],
            ondelete="RESTRICT",
            name="fk_workflow_attempt_scope_ownership_stage_workflow",
        ),
        ForeignKeyConstraint(
            ["workflow_id", "job_id"],
            ["workflow_workflows.id", "workflow_workflows.job_id"],
            ondelete="RESTRICT",
            name="fk_workflow_attempt_scope_ownership_workflow_job",
        ),
        CheckConstraint(
            "length(lease_identity_sha256) = 64",
            name="ck_workflow_attempt_scope_ownership_lease_hash",
        ),
        CheckConstraint(
            "length(worker_id) > 0 AND length(scope_id) > 0",
            name="ck_workflow_attempt_scope_ownership_identity",
        ),
        CheckConstraint(
            "scope_device > 0 AND scope_inode > 0",
            name="ck_workflow_attempt_scope_ownership_inode",
        ),
        CheckConstraint(
            "state IN ('REGISTERED', 'TERMINATION_PENDING', "
            "'RECEIPT_PERSISTED', 'CLEANUP_PENDING', 'CLEANED', 'MISSING')",
            name="ck_workflow_attempt_scope_ownership_state",
        ),
        Index(
            "ix_workflow_attempt_scope_ownership_scan",
            "worker_id", "state", "scan_retry_after", "scan_attempted_at",
        ),
    )

    id = Column(String(36), primary_key=True)
    attempt_id = Column(String(36), nullable=False)
    stage_id = Column(String(36), nullable=False)
    workflow_id = Column(String(36), nullable=False)
    job_id = Column(String(36), nullable=False)
    worker_id = Column(String(255), nullable=False)
    lease_identity_sha256 = Column(String(64), nullable=False)
    scope_id = Column(String(255), nullable=False)
    scope_device = Column(BigInteger, nullable=False)
    scope_inode = Column(BigInteger, nullable=False)
    boot_id = Column(String(64), nullable=False)
    state = Column(String(24), nullable=False, default="REGISTERED")
    scan_attempted_at = Column(DateTime(timezone=True), nullable=True)
    scan_retry_after = Column(DateTime(timezone=True), nullable=True)
    last_error_code = Column(String(128), nullable=True)
    registered_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    cleanup_completed_at = Column(DateTime(timezone=True), nullable=True)



class WorkflowScratchOwnershipRecord(Base):
    """Durable identity for one Attempt-, Ingestion-, or LegacyTask-owned directory."""

    __tablename__ = "workflow_scratch_ownership"
    __table_args__ = (
        UniqueConstraint(
            "owner_kind", "owner_id", "purpose", "child_name",
            name="uq_workflow_scratch_owner_purpose",
        ),
        CheckConstraint(
            "owner_kind IN ('ATTEMPT', 'INGESTION', 'LEGACY_TASK')",
            name="ck_workflow_scratch_owner_kind",
        ),
        CheckConstraint(
            "(owner_kind = 'ATTEMPT' AND owner_id = attempt_id "
            "AND attempt_id IS NOT NULL AND stage_id IS NOT NULL "
            "AND ingestion_id IS NULL AND legacy_task_execution_id IS NULL) OR "
            "(owner_kind = 'INGESTION' AND owner_id = ingestion_id "
            "AND attempt_id IS NULL AND stage_id IS NULL "
            "AND ingestion_id IS NOT NULL AND legacy_task_execution_id IS NULL) OR "
            "(owner_kind = 'LEGACY_TASK' AND owner_id = legacy_task_execution_id "
            "AND attempt_id IS NULL AND stage_id IS NULL "
            "AND ingestion_id IS NULL AND legacy_task_execution_id IS NOT NULL)",
            name="ck_workflow_scratch_owner_identity",
        ),
        CheckConstraint(
            "length(purpose) BETWEEN 1 AND 32",
            name="ck_workflow_scratch_purpose",
        ),
        CheckConstraint(
            "state IN ('ALLOCATING', 'ACTIVE', 'CLEANUP_PENDING', "
            "'CLEANED', 'QUARANTINED', 'MISSING')",
            name="ck_workflow_scratch_state",
        ),
        CheckConstraint(
            "(state IN ('ALLOCATING', 'QUARANTINED', 'MISSING') "
            "AND child_device IS NULL AND child_inode IS NULL) OR "
            "(state IN ('ACTIVE', 'CLEANUP_PENDING', 'CLEANED', "
            "'QUARANTINED', 'MISSING') AND child_device IS NOT NULL "
            "AND child_inode IS NOT NULL)",
            name="ck_workflow_scratch_child_identity",
        ),
        CheckConstraint(
            "root_device > 0 AND root_inode > 0",
            name="ck_workflow_scratch_root_identity",
        ),
        CheckConstraint(
            "length(lease_identity_sha256) = 64",
            name="ck_workflow_scratch_lease_hash",
        ),
        CheckConstraint(
            "(process_pid IS NULL AND process_start_ticks IS NULL "
            "AND pid_namespace_inode IS NULL) OR "
            "(process_pid > 0 AND process_start_ticks > 0 "
            "AND pid_namespace_inode > 0)",
            name="ck_workflow_scratch_process_identity",
        ),
        CheckConstraint(
            "(claim_token_sha256 IS NULL AND claim_expires_at IS NULL) OR "
            "(claim_token_sha256 IS NOT NULL AND "
            "length(claim_token_sha256) = 64 AND claim_expires_at IS NOT NULL)",
            name="ck_workflow_scratch_claim_identity",
        ),
        CheckConstraint(
            "(current_allocated_bytes IS NULL OR current_allocated_bytes >= 0) "
            "AND (sampled_high_water_allocated_bytes IS NULL OR "
            "sampled_high_water_allocated_bytes >= 0)",
            name="ck_workflow_scratch_accounting_bytes",
        ),
        CheckConstraint(
            "accounting_interval_ms IS NULL OR "
            "accounting_interval_ms BETWEEN 100 AND 300000",
            name="ck_workflow_scratch_accounting_interval",
        ),
        CheckConstraint(
            "accounting_status IS NULL OR accounting_status IN "
            "('AVAILABLE', 'UNAVAILABLE')",
            name="ck_workflow_scratch_accounting_status",
        ),
        CheckConstraint(
            "accounting_error_code IS NULL OR "
            "length(accounting_error_code) BETWEEN 1 AND 128",
            name="ck_workflow_scratch_accounting_error_code",
        ),
        CheckConstraint(
            "(accounting_status IS NULL AND current_allocated_bytes IS NULL "
            "AND sampled_high_water_allocated_bytes IS NULL "
            "AND accounting_sampled_at IS NULL AND accounting_interval_ms IS NULL "
            "AND accounting_error_code IS NULL) OR "
            "(accounting_status = 'AVAILABLE' AND current_allocated_bytes IS NOT NULL "
            "AND accounting_sampled_at IS NOT NULL AND accounting_interval_ms IS NOT NULL "
            "AND accounting_error_code IS NULL AND "
            "(sampled_high_water_allocated_bytes IS NULL OR "
            "current_allocated_bytes <= sampled_high_water_allocated_bytes)) OR "
            "(accounting_status = 'UNAVAILABLE' AND current_allocated_bytes IS NULL "
            "AND accounting_sampled_at IS NOT NULL AND accounting_interval_ms IS NOT NULL "
            "AND accounting_error_code IS NOT NULL)",
            name="ck_workflow_scratch_accounting_observation",
        ),
        Index(
            "ix_workflow_scratch_reaper",
            "worker_id", "boot_id", "state", "next_retry_at",
            "claim_expires_at", "updated_at",
        ),
        Index(
            "ix_workflow_ingestion_scratch_reaper",
            "owner_kind", "state", "next_retry_at", "claim_expires_at",
            "updated_at",
        ),
        Index(
            "ix_workflow_legacy_task_scratch",
            "owner_kind", "legacy_task_execution_id", "state", "updated_at",
        ),
        ForeignKeyConstraint(
            ["legacy_task_execution_id"],
            ["workflow_legacy_task_executions.id"],
            ondelete="RESTRICT",
            name="fk_workflow_scratch_legacy_task_execution",
        ),
        ForeignKeyConstraint(
            ["attempt_id", "stage_id"],
            ["workflow_attempts.id", "workflow_attempts.stage_id"],
            ondelete="RESTRICT",
            name="fk_workflow_scratch_attempt_stage",
        ),
    )

    id = Column(String(36), primary_key=True)
    owner_kind = Column(String(16), nullable=False)
    owner_id = Column(String(36), nullable=False)
    attempt_id = Column(String(36), nullable=True)
    stage_id = Column(String(36), nullable=True)
    ingestion_id = Column(String(36), nullable=True)
    legacy_task_execution_id = Column(String(36), nullable=True)
    purpose = Column(String(32), nullable=False)
    root_path = Column(Text, nullable=False)
    root_device = Column(BigInteger, nullable=False)
    root_inode = Column(BigInteger, nullable=False)
    child_name = Column(String(256), nullable=False)
    child_device = Column(BigInteger, nullable=True)
    child_inode = Column(BigInteger, nullable=True)
    worker_id = Column(String(255), nullable=False)
    boot_id = Column(String(64), nullable=False)
    lease_identity_sha256 = Column(String(64), nullable=False)
    process_pid = Column(BigInteger, nullable=True)
    process_start_ticks = Column(BigInteger, nullable=True)
    pid_namespace_inode = Column(BigInteger, nullable=True)
    state = Column(String(24), nullable=False, default="ALLOCATING")
    cleanup_attempts = Column(Integer, nullable=False, default=0)
    last_error_code = Column(String(128), nullable=True)
    next_retry_at = Column(DateTime(timezone=True), nullable=True)
    claim_token_sha256 = Column(String(64), nullable=True)
    claim_expires_at = Column(DateTime(timezone=True), nullable=True)
    registered_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    cleanup_completed_at = Column(DateTime(timezone=True), nullable=True)
    current_allocated_bytes = Column(BigInteger, nullable=True)
    sampled_high_water_allocated_bytes = Column(BigInteger, nullable=True)
    accounting_sampled_at = Column(DateTime(timezone=True), nullable=True)
    accounting_interval_ms = Column(Integer, nullable=True)
    accounting_status = Column(String(16), nullable=True)
    accounting_error_code = Column(String(128), nullable=True)


# Compatibility name for existing Attempt scratch call sites and tests.
AttemptScratchOwnershipRecord = WorkflowScratchOwnershipRecord



def _record_event(
        session,
        job_id,
        workflow_id,
        event_type,
        from_state=None,
        to_state=None,
        stage_id=None,
        attempt_id=None,
        payload=None):
    """Append a small immutable event inside the caller's state transaction."""
    session.add(WorkflowEventRecord(
        id=new_id(),
        job_id=job_id,
        workflow_id=workflow_id,
        stage_id=stage_id,
        attempt_id=attempt_id,
        event_type=event_type,
        from_state=from_state,
        to_state=to_state,
        occurred_at=utcnow(),
        payload_json=payload or {},
    ))



def _durable_retry_delay(workflow, stage_key, attempt_number):
    """Return the persisted node policy delay for the next retry."""
    plan = workflow.execution_plan_json if workflow is not None else None
    if not isinstance(plan, dict):
        return 0.0
    node = next((
        item for item in plan.get("nodes", [])
        if item.get("stage_key") == stage_key
    ), None)
    policy = node.get("retry_policy", {}) if node else {}
    try:
        initial = float(policy["initial_delay_seconds"])
        maximum = float(policy["max_delay_seconds"])
        backoff = policy["backoff"]
    except (KeyError, TypeError, ValueError):
        return 0.0
    if backoff == "fixed":
        return min(initial, maximum)
    if backoff == "exponential":
        return min(maximum, initial * (2 ** max(0, attempt_number - 1)))
    return 0.0


def _durable_retry_not_before(workflow, stage_key, attempt):
    if (
            workflow is None
            or workflow.execution_backend != "durable_vod_v1"
            or attempt is None
            or attempt.finished_at is None):
        return None
    finished_at = attempt.finished_at
    if finished_at.tzinfo is None or finished_at.utcoffset() is None:
        finished_at = finished_at.replace(tzinfo=timezone.utc)
    delay = _durable_retry_delay(workflow, stage_key, attempt.attempt_number)
    return finished_at + timedelta(seconds=delay)


def _lock_capacity_activation_gate(session, shared):
    """Serialize CPU-pool activation against Attempt admission in PostgreSQL.

    Shared locks let normal Attempt claims proceed concurrently. Pool
    activation takes the exclusive form, so it observes all claims that began
    before activation or forces later claims to observe the enabled pool.
    """
    if session.bind.dialect.name != "postgresql":
        return
    lock_function = (
        "pg_advisory_xact_lock_shared"
        if shared else "pg_advisory_xact_lock"
    )
    session.execute(text(
        "SELECT {}(hashtext('video-service.capacity-activation'))".format(
            lock_function
        )
    ))


def _cpu_capacity_pool_enabled(session):
    """Return whether authoritative CPU admission is active in this transaction."""
    return session.query(CapacityPoolRecord.pool_id).filter(
        CapacityPoolRecord.pool_kind == "CPU",
        CapacityPoolRecord.enabled.is_(True),
    ).first() is not None


def _ensure_tenant_dispatch_cursor(session, job_id, now=None):
    """Register a tenant cursor atomically when its first outbox row is pending."""
    tenant_id = session.execute(
        select(JobRecord.owner_tenant_id).where(JobRecord.id == job_id)
    ).scalar_one_or_none() or "system"
    now = now or utcnow()
    values = {
        "tenant_id": tenant_id,
        "last_claimed_at": None,
        "updated_at": now,
    }
    dialect = session.bind.dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
        statement = insert(WorkflowTenantDispatchCursorRecord).values(
            **values
        ).on_conflict_do_nothing(index_elements=["tenant_id"])
        session.execute(statement)
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
        statement = insert(WorkflowTenantDispatchCursorRecord).values(
            **values
        ).on_conflict_do_nothing(index_elements=["tenant_id"])
        session.execute(statement)
    elif session.get(WorkflowTenantDispatchCursorRecord, tenant_id) is None:
        session.add(WorkflowTenantDispatchCursorRecord(**values))
    return tenant_id


def _enqueue_durable_dispatch(
        session, workflow, job_id, attempt_id, stage_id, available_at,
        reason, event_type, dedupe_identity=None):
    """Persist a retry/continuation wake-up with the state transition."""
    if not workflow.dispatch_enabled:
        return None
    if workflow.execution_backend != "durable_vod_v1":
        return None
    if not (
            workflow.workflow_version
            and workflow.execution_plan_fingerprint
            and workflow.execution_plan_schema_version):
        raise InvalidStateTransition(
            "Durable dispatch requires an immutable execution-plan identity"
        )
    job_metadata = session.execute(
        select(JobRecord.owner_tenant_id, JobRecord.metadata_json).where(
            JobRecord.id == job_id
        )
    ).one_or_none()
    tenant_id = (
        job_metadata.owner_tenant_id if job_metadata else None
    ) or "system"
    from video_streaming.workflows.tracing import validate_trace_context
    trace_context = validate_trace_context(
        (job_metadata.metadata_json or {}).get("trace_context")
        if job_metadata else None
    )
    payload = {
        "schema_version": workflow.execution_plan_schema_version,
        "job_id": job_id,
        "workflow_version": workflow.workflow_version,
        "plan_fingerprint": workflow.execution_plan_fingerprint,
    }
    if trace_context:
        payload["trace_context"] = trace_context
    outbox_id = new_id()
    session.add(OutboxRecord(
        id=outbox_id,
        job_id=job_id,
        workflow_id=workflow.id,
        tenant_id=tenant_id,
        event_type="WORKFLOW_PLAN_DISPATCH",
        schema_version=workflow.execution_plan_schema_version,
        plan_version=workflow.workflow_version,
        plan_fingerprint=workflow.execution_plan_fingerprint,
        dedupe_key="workflow.{}:{}:{}".format(
            reason,
            workflow.id,
            attempt_id if dedupe_identity is None else dedupe_identity,
        ),
        payload_json=payload,
        state="PENDING",
        attempts=0,
        available_at=available_at,
        created_at=utcnow(),
        updated_at=utcnow(),
    ))
    _ensure_tenant_dispatch_cursor(session, job_id)
    _record_event(
        session,
        job_id,
        workflow.id,
        event_type,
        stage_id=stage_id,
        attempt_id=attempt_id,
        payload={"outbox_id": outbox_id, "available_at": available_at.isoformat()},
    )
    return outbox_id


class WorkflowRepository:
    """Persistent repository; Celery IDs are optional execution metadata only."""

    def __init__(
            self,
            database_url,
            create_schema=False,
            engine=None,
            pool_size=5,
            max_overflow=5):
        if engine is None and not database_url:
            raise ValueError("WORKFLOW_DATABASE_URL is required")
        if engine is None:
            options = {
                "pool_pre_ping": True,
                "future": True,
                "pool_size": pool_size,
                "max_overflow": max_overflow,
            }
            if database_url.startswith("sqlite:"):
                options["connect_args"] = {"check_same_thread": False}
                options.pop("pool_size", None)
                options.pop("max_overflow", None)
            engine = create_engine(database_url, **options)
        self.engine = engine
        self._session = sessionmaker(
            bind=self.engine, expire_on_commit=False, future=True
        )
        if create_schema:
            Base.metadata.create_all(self.engine)

    def close(self):
        self.engine.dispose()

    def fence_upload_admission_worker(
        self,
        worker_id,
        boot_id,
        operator_id,
        reason,
        evidence_ref,
        expected_fence_epoch,
    ):
        """Record an explicit, audited fence for one exact worker boot epoch."""
        from .upload_admission import fence_worker

        return fence_worker(
            self._session,
            worker_id=worker_id,
            boot_id=boot_id,
            operator_id=operator_id,
            reason=reason,
            evidence_ref=evidence_ref,
            expected_fence_epoch=expected_fence_epoch,
        )

    def get_upload_admission_worker_fence_state(self, worker_id, limit=100):
        """Inspect fence epochs and last-heartbeat observations without inferring death."""
        from .upload_admission import get_worker_fence_state

        return get_worker_fence_state(
            self._session,
            worker_id=worker_id,
            limit=limit,
        )

    def provision_tenant_job_quota_policy(
            self, tenant_id, max_active_jobs, operator_principal, reason,
            max_submissions_per_minute=60):
        """Atomically change a tenant quota and append its operator audit event.

        Authorization to invoke this administrative repository operation must
        be enforced by the authenticated admin service boundary. The audit
        identity is always derived from a trusted RequestPrincipal.
        """
        from video_streaming.security import require_scope

        require_scope(operator_principal, "video.tenant.quota.admin")
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ValueError("tenant_id must be a non-empty string")
        tenant_id = tenant_id.strip()
        if len(tenant_id) > 255:
            raise ValueError("tenant_id must contain at most 255 characters")
        if (
                isinstance(max_active_jobs, bool)
                or not isinstance(max_active_jobs, int)
                or max_active_jobs < 0):
            raise ValueError("max_active_jobs must be a nonnegative integer")
        if (
                isinstance(max_submissions_per_minute, bool)
                or not isinstance(max_submissions_per_minute, int)
                or not 1 <= max_submissions_per_minute <= 100000):
            raise ValueError(
                "max_submissions_per_minute must be between 1 and 100000"
            )
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("an operator reason is required")
        reason = reason.strip()
        if len(reason) > 1000:
            raise ValueError("reason must contain at most 1000 characters")

        updated_at = utcnow()
        with self._session.begin() as session:
            policy = session.execute(
                select(TenantJobQuotaPolicyRecord)
                .where(TenantJobQuotaPolicyRecord.tenant_id == tenant_id)
                .with_for_update()
            ).scalar_one_or_none()
            previous_limit = None if policy is None else policy.max_active_jobs
            previous_rate_limit = (
                None if policy is None
                else policy.max_submissions_per_minute
            )
            next_version = 1 if policy is None else policy.policy_version + 1
            if policy is None:
                session.add(TenantJobQuotaPolicyRecord(
                    tenant_id=tenant_id,
                    max_active_jobs=max_active_jobs,
                    max_submissions_per_minute=max_submissions_per_minute,
                    policy_version=next_version,
                    updated_at=updated_at,
                ))
            else:
                policy.max_active_jobs = max_active_jobs
                policy.max_submissions_per_minute = max_submissions_per_minute
                policy.policy_version = next_version
                policy.updated_at = updated_at
            session.add(TenantJobQuotaAuditRecord(
                id=new_id(),
                tenant_id=tenant_id,
                operator_issuer=operator_principal.issuer,
                operator_subject=operator_principal.subject,
                reason=reason,
                previous_max_active_jobs=previous_limit,
                max_active_jobs=max_active_jobs,
                previous_max_submissions_per_minute=previous_rate_limit,
                max_submissions_per_minute=max_submissions_per_minute,
                policy_version=next_version,
                created_at=utcnow(),
            ))
        return {
            "tenant_id": tenant_id,
            "max_active_jobs": max_active_jobs,
            "max_submissions_per_minute": max_submissions_per_minute,
            "policy_version": next_version,
            "updated_at": updated_at,
        }

    @staticmethod
    def _apply_supervisor_termination_receipt(
            session, attempt, reservation, receipt, now):
        """Release only an expired lease whose exact worker/cgroup receipt verifies."""
        if (
            not reservation.termination_evidence_required
            or reservation.state not in ("RESERVED", "RECONCILE_REQUIRED")
        ):
            return False
        reservation_expiry = reservation.lease_expires_at
        if reservation_expiry is not None and (
                reservation_expiry.tzinfo is None
                or reservation_expiry.utcoffset() is None):
            reservation_expiry = reservation_expiry.replace(tzinfo=timezone.utc)
        if reservation_expiry is None or reservation_expiry > now:
            return False
        if (
            not hmac.compare_digest(
                reservation.lease_token_hash,
                receipt.lease_identity_sha256,
            )
            or reservation.lease_owner != receipt.worker_id
        ):
            return False
        if attempt.state == AttemptState.RUNNING.value:
            attempt_expiry = attempt.lease_expires_at
            if attempt_expiry is not None and (
                    attempt_expiry.tzinfo is None
                    or attempt_expiry.utcoffset() is None):
                attempt_expiry = attempt_expiry.replace(tzinfo=timezone.utc)
            if attempt_expiry is None or attempt_expiry > now:
                return False
        elif attempt.lease_token_hash is not None:
            return False
        reservation.state = "EXPIRED"
        reservation.released_at = now
        reservation.updated_at = now
        decision = dict(reservation.decision_json or {})
        decision.update({
            "release_reason": "authenticated_supervisor_termination_receipt",
            "termination_receipt_sha256": receipt.receipt_sha256,
            "termination_receipt_key_id": receipt.key_id,
            "termination_receipt_outcome": receipt.outcome,
            "termination_receipt_boot_id": receipt.boot_id,
            # Keep an already-completed cleanup idempotent when expiry recovery
            # reapplies the same persisted receipt.
            "supervisor_scope_cleanup_pending": not bool(
                decision.get("supervisor_scope_cleanup_completed_at")
            ),
        })
        reservation.decision_json = decision
        _record_event(
            session,
            reservation.job_id,
            reservation.workflow_id,
            "CAPACITY_RECONCILED_BY_RECEIPT",
            stage_id=reservation.stage_id,
            attempt_id=reservation.attempt_id,
            payload={
                "reservation_id": reservation.id,
                "pool_id": reservation.pool_id,
                "cpu_units": reservation.cpu_units,
                "termination_receipt_sha256": receipt.receipt_sha256,
                "key_id": receipt.key_id,
            },
        )
        return True

    def register_attempt_scope(self, attempt_id, receipt_context, scope_identity):
        """Persist the exact host cgroup identity before admitting any child."""
        required_context = {
            "job_id", "workflow_id", "stage_id",
            "lease_identity_sha256", "worker_id",
        }
        required_scope = {
            "scope_id", "scope_device", "scope_inode", "boot_id",
        }
        if not isinstance(receipt_context, dict) or set(receipt_context) != required_context:
            raise ValueError("Attempt scope ownership context is incomplete")
        if not isinstance(scope_identity, dict) or set(scope_identity) != required_scope:
            raise ValueError("Attempt scope identity is incomplete")
        worker_id = receipt_context["worker_id"]
        lease_hash = receipt_context["lease_identity_sha256"]
        scope_id = scope_identity["scope_id"]
        boot_id = scope_identity["boot_id"]
        device = scope_identity["scope_device"]
        inode = scope_identity["scope_inode"]
        if (
            not isinstance(worker_id, str) or not worker_id.strip()
            or len(worker_id) > 255
            or any(
                not ((char.isascii() and char.isalnum()) or char in "._:-")
                for char in worker_id
            )
            or not isinstance(lease_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", lease_hash)
            or not isinstance(scope_id, str)
            or len(scope_id) > 255
            or scope_id != "attempt-" + str(attempt_id)
            or not isinstance(boot_id, str) or not boot_id.strip()
            or len(boot_id) > 64
            or any(
                isinstance(value, bool) or not isinstance(value, int) or value <= 0
                for value in (device, inode)
            )
        ):
            raise ValueError("Attempt scope ownership identity is invalid")
        with self._session.begin() as session:
            stage = session.execute(
                select(StageRecord)
                .join(WorkflowRecord, StageRecord.workflow_id == WorkflowRecord.id)
                .where(
                    WorkflowRecord.job_id == receipt_context["job_id"],
                    WorkflowRecord.id == receipt_context["workflow_id"],
                    StageRecord.id == receipt_context["stage_id"],
                )
                .with_for_update(of=StageRecord)
            ).scalar_one_or_none()
            if stage is None:
                raise InvalidStateTransition("Attempt scope Stage was not found")
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id,
                    AttemptRecord.stage_id == stage.id,
                ).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                raise InvalidStateTransition("Attempt scope owner was not found")
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            if (
                workflow is None
                or workflow.id != receipt_context["workflow_id"]
                or workflow.job_id != receipt_context["job_id"]
            ):
                raise InvalidStateTransition("Attempt scope Workflow identity changed")
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == workflow.job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                raise InvalidStateTransition("Attempt scope Job was not found")
            reservation = session.execute(
                select(CapacityReservationRecord).where(
                    CapacityReservationRecord.attempt_id == attempt_id
                ).with_for_update()
            ).scalar_one_or_none()
            stored_hash = attempt.lease_token_hash or (
                reservation.lease_token_hash if reservation is not None else None
            )
            stored_owner = attempt.lease_owner or (
                reservation.lease_owner if reservation is not None else None
            )
            expiry = attempt.lease_expires_at or (
                reservation.lease_expires_at if reservation is not None else None
            )
            if (
                attempt.state != AttemptState.RUNNING.value
                or stored_hash is None
                or stored_owner != worker_id
                or not hmac.compare_digest(stored_hash, lease_hash)
                or expiry is None
            ):
                raise AttemptLeaseLost("Attempt scope lease identity is no longer current")
            if expiry.tzinfo is None or expiry.utcoffset() is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            if reservation is not None and (
                not reservation.termination_evidence_required
                or reservation.state != "RESERVED"
                or reservation.lease_owner != worker_id
                or not hmac.compare_digest(reservation.lease_token_hash, lease_hash)
            ):
                raise InvalidStateTransition(
                    "capacity reservation does not require this Attempt scope evidence"
                )
            if not _operation_requires_termination_evidence(
                    stage.operation, cgroup_enabled=True):
                raise InvalidStateTransition(
                    "Stage operation does not require cgroup termination evidence"
                )
            existing = session.execute(
                select(AttemptScopeOwnershipRecord).where(
                    AttemptScopeOwnershipRecord.attempt_id == attempt_id
                ).with_for_update()
            ).scalar_one_or_none()
            # Lease validity must use a fresh timestamp after every blocking
            # row lock, including the optional scope-ownership row.
            now = utcnow()
            if expiry <= now:
                raise AttemptLeaseLost("Attempt scope lease expired before registration")
            identity = (
                stage.id, workflow.id, workflow.job_id, worker_id, lease_hash,
                scope_id, device, inode, boot_id,
            )
            if existing is not None:
                current = (
                    existing.stage_id, existing.workflow_id, existing.job_id,
                    existing.worker_id, existing.lease_identity_sha256,
                    existing.scope_id, existing.scope_device, existing.scope_inode,
                    existing.boot_id,
                )
                if current != identity or existing.state != "REGISTERED":
                    raise InvalidStateTransition(
                        "Attempt already owns a different, fenced, or completed cgroup scope"
                    )
                return True
            session.add(AttemptScopeOwnershipRecord(
                id=new_id(),
                attempt_id=attempt_id,
                stage_id=stage.id,
                workflow_id=workflow.id,
                job_id=workflow.job_id,
                worker_id=worker_id,
                lease_identity_sha256=lease_hash,
                scope_id=scope_id,
                scope_device=device,
                scope_inode=inode,
                boot_id=boot_id,
                state="REGISTERED",
                registered_at=now,
                updated_at=now,
            ))
            _record_event(
                session,
                workflow.job_id,
                workflow.id,
                "ATTEMPT_SCOPE_REGISTERED",
                stage_id=stage.id,
                attempt_id=attempt.id,
                payload={
                    "worker_id": worker_id,
                    "scope_id": scope_id,
                    "scope_device": device,
                    "scope_inode": inode,
                    "boot_id": boot_id,
                },
            )
            return True


    def register_attempt_scratch(self, attempt_id, receipt_context, identity):
        """Persist intended scratch ownership before creating its directory."""
        required_context = {
            "job_id", "workflow_id", "stage_id",
            "lease_identity_sha256", "worker_id",
        }
        required_identity = {
            "purpose", "root_path", "root_device", "root_inode",
            "child_name", "boot_id",
        }
        if not isinstance(receipt_context, dict) or set(receipt_context) != required_context:
            raise ValueError("Attempt scratch lease context is incomplete")
        if not isinstance(identity, dict) or set(identity) != required_identity:
            raise ValueError("Attempt scratch identity is incomplete")
        purpose = identity["purpose"]
        root_path = identity["root_path"]
        child_name = identity["child_name"]
        worker_id = receipt_context["worker_id"]
        lease_hash = receipt_context["lease_identity_sha256"]
        boot_id = identity["boot_id"]
        root_device = identity["root_device"]
        root_inode = identity["root_inode"]
        if (
            not isinstance(purpose, str)
            or not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", purpose)
            or not isinstance(root_path, str)
            or not os.path.isabs(root_path)
            or os.path.normpath(root_path) != root_path
            or not isinstance(child_name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,255}", child_name)
            or child_name in (".", "..")
            or not isinstance(worker_id, str)
            or not worker_id.strip()
            or len(worker_id) > 255
            or any(
                not ((char.isascii() and char.isalnum()) or char in "._:-")
                for char in worker_id
            )
            or not isinstance(boot_id, str)
            or not boot_id.strip()
            or len(boot_id) > 64
            or not isinstance(lease_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", lease_hash)
            or any(
                isinstance(value, bool) or not isinstance(value, int) or value <= 0
                for value in (root_device, root_inode)
            )
        ):
            raise ValueError("Attempt scratch identity is invalid")

        with self._session.begin() as session:
            stage = session.execute(
                select(StageRecord)
                .join(WorkflowRecord, StageRecord.workflow_id == WorkflowRecord.id)
                .where(
                    WorkflowRecord.job_id == receipt_context["job_id"],
                    WorkflowRecord.id == receipt_context["workflow_id"],
                    StageRecord.id == receipt_context["stage_id"],
                )
                .with_for_update(of=StageRecord)
            ).scalar_one_or_none()
            if stage is None:
                raise InvalidStateTransition("Attempt scratch Stage was not found")
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id,
                    AttemptRecord.stage_id == stage.id,
                ).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                raise InvalidStateTransition("Attempt scratch owner was not found")
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            if workflow is None or workflow.job_id != receipt_context["job_id"]:
                raise InvalidStateTransition("Attempt scratch Workflow identity changed")
            job = session.execute(
                select(JobRecord).where(JobRecord.id == workflow.job_id).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                raise InvalidStateTransition("Attempt scratch Job was not found")
            expiry = attempt.lease_expires_at
            if expiry is not None and (expiry.tzinfo is None or expiry.utcoffset() is None):
                expiry = expiry.replace(tzinfo=timezone.utc)
            if (
                attempt.state != AttemptState.RUNNING.value
                or attempt.lease_owner != worker_id
                or attempt.lease_token_hash is None
                or not hmac.compare_digest(attempt.lease_token_hash, lease_hash)
                or expiry is None
                or expiry <= utcnow()
            ):
                raise AttemptLeaseLost("Attempt scratch lease identity is no longer current")
            existing = session.execute(
                select(WorkflowScratchOwnershipRecord).where(
                    WorkflowScratchOwnershipRecord.owner_kind == "ATTEMPT",
                    WorkflowScratchOwnershipRecord.owner_id == attempt_id,
                    WorkflowScratchOwnershipRecord.purpose == purpose,
                    WorkflowScratchOwnershipRecord.child_name == child_name,
                ).with_for_update()
            ).scalar_one_or_none()
            if existing is not None:
                expected = (
                    existing.child_name,
                    existing.root_path, existing.root_device, existing.root_inode,
                    existing.worker_id, existing.boot_id, existing.lease_identity_sha256,
                )
                supplied = (
                    child_name,
                    root_path, root_device, root_inode,
                    worker_id, boot_id, lease_hash,
                )
                if expected != supplied or existing.state not in ("ALLOCATING", "ACTIVE"):
                    raise InvalidStateTransition(
                        "Attempt scratch purpose already has a different ownership record"
                    )
                return existing.id
            record_id = new_id()
            now = utcnow()
            session.add(WorkflowScratchOwnershipRecord(
                id=record_id,
                owner_kind="ATTEMPT",
                owner_id=attempt_id,
                attempt_id=attempt_id,
                stage_id=stage.id,
                ingestion_id=None,
                purpose=purpose,
                root_path=root_path,
                root_device=root_device,
                root_inode=root_inode,
                child_name=child_name,
                worker_id=worker_id,
                boot_id=boot_id,
                lease_identity_sha256=lease_hash,
                state="ALLOCATING",
                registered_at=now,
                updated_at=now,
            ))
            _record_event(
                session, workflow.job_id, workflow.id,
                "ATTEMPT_SCRATCH_ALLOCATING",
                stage_id=stage.id, attempt_id=attempt.id,
                payload={"purpose": purpose, "worker_id": worker_id, "boot_id": boot_id},
            )
            return record_id

    def activate_attempt_scratch(
            self, attempt_id, record_id, lease_identity_sha256, child_device, child_inode):
        """Finalize the created directory identity before payload writes begin."""
        if (
            not isinstance(lease_identity_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", lease_identity_sha256)
            or any(
                isinstance(value, bool) or not isinstance(value, int) or value <= 0
                for value in (child_device, child_inode)
            )
        ):
            raise ValueError("Attempt scratch child identity is invalid")
        with self._session.begin() as session:
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id
                ).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                raise InvalidStateTransition("Attempt scratch owner was not found")
            record = session.execute(
                select(AttemptScratchOwnershipRecord).where(
                    AttemptScratchOwnershipRecord.id == record_id,
                    AttemptScratchOwnershipRecord.attempt_id == attempt_id,
                ).with_for_update()
            ).scalar_one_or_none()
            if record is None:
                raise InvalidStateTransition("Attempt scratch registration was not found")
            expiry = attempt.lease_expires_at
            if expiry is not None and (expiry.tzinfo is None or expiry.utcoffset() is None):
                expiry = expiry.replace(tzinfo=timezone.utc)
            if (
                not hmac.compare_digest(record.lease_identity_sha256, lease_identity_sha256)
                or attempt.state != AttemptState.RUNNING.value
                or attempt.lease_owner != record.worker_id
                or attempt.lease_token_hash is None
                or not hmac.compare_digest(attempt.lease_token_hash, lease_identity_sha256)
                or expiry is None
                or expiry <= utcnow()
            ):
                raise AttemptLeaseLost("Attempt scratch registration is fenced or expired")
            if record.state == "ACTIVE":
                if (record.child_device, record.child_inode) == (child_device, child_inode):
                    return True
                raise InvalidStateTransition("Attempt scratch child identity changed")
            if record.state != "ALLOCATING":
                raise InvalidStateTransition("Attempt scratch registration is not allocatable")
            record.child_device = child_device
            record.child_inode = child_inode
            record.state = "ACTIVE"
            record.updated_at = utcnow()
            stage = session.get(StageRecord, attempt.stage_id)
            workflow = session.get(WorkflowRecord, stage.workflow_id) if stage else None
            if workflow is not None:
                _record_event(
                    session, workflow.job_id, workflow.id,
                    "ATTEMPT_SCRATCH_ACTIVE",
                    stage_id=attempt.stage_id, attempt_id=attempt.id,
                    payload={
                        "purpose": record.purpose,
                        "worker_id": record.worker_id,
                        "child_device": child_device,
                        "child_inode": child_inode,
                    },
                )
            return True

    def record_attempt_scratch_usage(
            self, attempt_id, record_id, lease_identity_sha256,
            allocated_bytes, sampled_at, interval_ms, error_code=None,
            now=None):
        """Persist one lease-fenced sampled allocation observation.

        This records best-effort telemetry only. It never enforces a disk limit.
        """
        if (
            allocated_bytes is not None
            and (
                isinstance(allocated_bytes, bool)
                or not isinstance(allocated_bytes, int)
                or allocated_bytes < 0
            )
        ):
            raise ValueError("scratch allocated bytes must be a nonnegative integer")
        if (
            isinstance(interval_ms, bool)
            or not isinstance(interval_ms, int)
            or not 100 <= interval_ms <= 300000
        ):
            raise ValueError("scratch accounting interval must be between 100 and 300000 ms")
        if (
            not isinstance(lease_identity_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", lease_identity_sha256)
        ):
            raise ValueError("Attempt scratch lease identity is invalid")
        if (
            not isinstance(sampled_at, datetime)
            or sampled_at.tzinfo is None
            or sampled_at.utcoffset() is None
        ):
            raise ValueError("scratch accounting sample time must be timezone-aware")
        if allocated_bytes is None:
            if (
                not isinstance(error_code, str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", error_code)
            ):
                raise ValueError("unavailable scratch accounting requires a safe error code")
        elif error_code is not None:
            raise ValueError("successful scratch accounting cannot include an error code")

        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            now = now.replace(tzinfo=timezone.utc)
        with self._session.begin() as session:
            # Preserve the established Stage -> Attempt -> scratch lock order.
            stage_id = session.execute(
                select(AttemptRecord.stage_id).where(
                    AttemptRecord.id == attempt_id
                )
            ).scalar_one_or_none()
            if stage_id is None:
                return False
            stage = session.execute(
                select(StageRecord).where(
                    StageRecord.id == stage_id
                ).with_for_update()
            ).scalar_one_or_none()
            if stage is None:
                return False
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id,
                    AttemptRecord.stage_id == stage.id,
                ).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                return False
            record = session.execute(
                select(AttemptScratchOwnershipRecord).where(
                    AttemptScratchOwnershipRecord.id == record_id,
                    AttemptScratchOwnershipRecord.attempt_id == attempt_id,
                ).with_for_update().execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if record is None or record.state != "ACTIVE":
                return False

            expiry = attempt.lease_expires_at
            if expiry is not None and (expiry.tzinfo is None or expiry.utcoffset() is None):
                expiry = expiry.replace(tzinfo=timezone.utc)
            if (
                record.owner_kind != "ATTEMPT"
                or not hmac.compare_digest(
                    record.lease_identity_sha256, lease_identity_sha256
                )
                or attempt.state != AttemptState.RUNNING.value
                or attempt.lease_owner != record.worker_id
                or attempt.lease_token_hash is None
                or not hmac.compare_digest(
                    attempt.lease_token_hash, lease_identity_sha256
                )
                or expiry is None
                or expiry <= now
            ):
                raise AttemptLeaseLost(
                    "Attempt scratch accounting lease is fenced or expired"
                )

            previous_sample = record.accounting_sampled_at
            if previous_sample is not None:
                if previous_sample.tzinfo is None or previous_sample.utcoffset() is None:
                    previous_sample = previous_sample.replace(tzinfo=timezone.utc)
                if sampled_at < previous_sample:
                    return True

            if allocated_bytes is None:
                record.current_allocated_bytes = None
                record.accounting_status = "UNAVAILABLE"
                record.accounting_error_code = error_code
            else:
                previous_high_water = record.sampled_high_water_allocated_bytes
                record.current_allocated_bytes = allocated_bytes
                record.sampled_high_water_allocated_bytes = max(
                    allocated_bytes,
                    previous_high_water if previous_high_water is not None else 0,
                )
                record.accounting_status = "AVAILABLE"
                record.accounting_error_code = None
            record.accounting_sampled_at = sampled_at
            record.accounting_interval_ms = interval_ms
            return True


    def mark_attempt_scratch_cleanup(
            self, attempt_id, record_id, lease_identity_sha256,
            state, reason=None, now=None):
        """Record cleanup completion or defer deletion without losing ownership."""
        if state not in ("CLEANUP_PENDING", "CLEANED", "MISSING", "QUARANTINED"):
            raise ValueError("Attempt scratch cleanup state is invalid")
        if (
            not isinstance(lease_identity_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", lease_identity_sha256)
        ):
            raise ValueError("Attempt scratch lease identity is invalid")
        now = now or utcnow()
        with self._session.begin() as session:
            # Match Job cancellation's Stage -> Attempt -> scratch lock order.
            stage_id = session.execute(
                select(AttemptRecord.stage_id).where(
                    AttemptRecord.id == attempt_id
                )
            ).scalar_one_or_none()
            if stage_id is None:
                return False
            stage = session.execute(
                select(StageRecord).where(
                    StageRecord.id == stage_id
                ).with_for_update()
            ).scalar_one_or_none()
            if stage is None:
                return False
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id,
                    AttemptRecord.stage_id == stage.id,
                ).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                return False
            record = session.execute(
                select(AttemptScratchOwnershipRecord).where(
                    AttemptScratchOwnershipRecord.id == record_id,
                    AttemptScratchOwnershipRecord.attempt_id == attempt_id,
                ).with_for_update().execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if record is None:
                return False
            expiry = attempt.lease_expires_at
            if expiry is not None and (expiry.tzinfo is None or expiry.utcoffset() is None):
                expiry = expiry.replace(tzinfo=timezone.utc)
            if (
                not hmac.compare_digest(record.lease_identity_sha256, lease_identity_sha256)
                or attempt.state != AttemptState.RUNNING.value
                or attempt.lease_owner != record.worker_id
                or attempt.lease_token_hash is None
                or not hmac.compare_digest(attempt.lease_token_hash, lease_identity_sha256)
                or expiry is None
                or expiry <= now
            ):
                raise AttemptLeaseLost("Attempt scratch cleanup is fenced or expired")
            if record.state in ("CLEANED", "MISSING", "QUARANTINED"):
                return record.state == state
            allowed_sources = (
                ("ALLOCATING", "ACTIVE", "CLEANUP_PENDING")
                if state in ("MISSING", "QUARANTINED")
                else ("ACTIVE", "CLEANUP_PENDING")
            )
            if record.state not in allowed_sources:
                return False
            if state in ("CLEANED", "MISSING"):
                record.cleanup_completed_at = now
                record.last_error_code = (
                    None if state == "CLEANED"
                    else re.sub(r"[^A-Za-z0-9_.-]", "_", str(reason or "scratch_missing"))[:128]
                )
                if record.accounting_interval_ms is not None:
                    record.current_allocated_bytes = 0
                    record.accounting_status = "AVAILABLE"
                    record.accounting_error_code = None
                    record.accounting_sampled_at = now
            elif state == "CLEANUP_PENDING":
                record.cleanup_attempts += 1
                record.last_error_code = re.sub(
                    r"[^A-Za-z0-9_.-]", "_", str(reason or "cleanup_pending")
                )[:128]
                if record.accounting_interval_ms is not None:
                    record.current_allocated_bytes = None
                    record.accounting_status = "UNAVAILABLE"
                    record.accounting_error_code = record.last_error_code
                    record.accounting_sampled_at = now
            else:
                record.last_error_code = re.sub(
                    r"[^A-Za-z0-9_.-]", "_", str(reason or "scratch_identity_unverified")
                )[:128]
                if record.accounting_interval_ms is not None:
                    record.current_allocated_bytes = None
                    record.accounting_status = "UNAVAILABLE"
                    record.accounting_error_code = record.last_error_code
                    record.accounting_sampled_at = now
            record.state = state
            record.claim_token_sha256 = None
            record.claim_expires_at = None
            record.next_retry_at = None
            record.updated_at = now
            stage = session.get(StageRecord, attempt.stage_id)
            workflow = session.get(WorkflowRecord, stage.workflow_id) if stage else None
            if workflow is not None:
                _record_event(
                    session, workflow.job_id, workflow.id,
                    "ATTEMPT_SCRATCH_" + state,
                    stage_id=attempt.stage_id, attempt_id=attempt.id,
                    payload={
                        "purpose": record.purpose,
                        "worker_id": record.worker_id,
                        "cleanup_attempts": record.cleanup_attempts,
                        "reason": record.last_error_code,
                    },
                )
            return True


    @staticmethod
    def _legacy_task_execution_snapshot(record, created=False):
        return {
            "id": record.id,
            "job_id": record.job_id,
            "stage_key": record.stage_key,
            "task_family": record.task_family,
            "state": record.state,
            "attempt_generation": record.attempt_generation,
            "worker_id": record.worker_id,
            "boot_id": record.boot_id,
            "process_pid": record.process_pid,
            "process_start_ticks": record.process_start_ticks,
            "pid_namespace_inode": record.pid_namespace_inode,
            "lease_expires_at": record.lease_expires_at,
            "source_ref_sha256": record.source_ref_sha256,
            "handoff_sha256": record.handoff_sha256,
            "handoff_size_bytes": record.handoff_size_bytes,
            "last_error_code": record.last_error_code,
            "terminal_at": record.terminal_at,
            "created": created,
        }

    @staticmethod
    def _normalize_legacy_task_source_reference(
            source_reference, expected_source_digest):
        if source_reference is None:
            return None
        if not isinstance(source_reference, dict):
            raise ValueError("source_reference must be an object")
        bucket_name = str(source_reference.get("bucket_name") or "")
        object_key = str(source_reference.get("object_key") or "")
        file_name = str(source_reference.get("file_name") or "")
        input_type = str(source_reference.get("input_type") or "").strip().lower()
        if (
                not bucket_name or len(bucket_name) > 255
                or bucket_name != bucket_name.strip()
                or not object_key
                or len(object_key.encode("utf-8")) > 1024
                or not file_name or len(file_name) > 255
                or len(file_name.encode("utf-8")) > 255
                or file_name in (".", "..")
                or file_name != object_key.rpartition("/")[2]
                or "/" in file_name or "\\" in file_name
                or "\x00" in bucket_name + object_key + file_name
                or input_type not in ("video", "watermark")):
            raise ValueError("invalid legacy task source reference")
        digest = hashlib.sha256(
            "\0".join((input_type, bucket_name, object_key)).encode("utf-8")
        ).hexdigest()
        if not hmac.compare_digest(digest, expected_source_digest):
            raise ValueError(
                "source_reference does not match source_ref_sha256"
            )
        return {
            "source_bucket": bucket_name,
            "source_object_key": object_key,
            "source_file_name": file_name,
            "source_input_type": input_type,
        }

    def create_legacy_task_execution(
            self, job_id, stage_key, task_family, source_ref_sha256,
            now=None, source_reference=None, consumer_parent_id=None,
            consumer_key=None):
        """Create or retrieve the durable idempotency record for one legacy task stage."""
        job_id = str(job_id or "").strip()
        stage_key = str(stage_key or "").strip()
        task_family = str(task_family or "").strip().upper()
        source_ref_sha256 = str(source_ref_sha256 or "").strip().lower()
        if (
                not job_id
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", stage_key)):
            raise ValueError("job_id and a safe bounded stage_key are required")
        if task_family not in ("DOWNLOAD_INPUT", "PROCESS_OUTPUT"):
            raise ValueError("unsupported legacy task family")
        if not re.fullmatch(r"[a-f0-9]{64}", source_ref_sha256):
            raise ValueError("source_ref_sha256 must be a SHA-256 digest")

        source_fields = self._normalize_legacy_task_source_reference(
            source_reference, source_ref_sha256
        )
        if source_fields is not None and task_family != "DOWNLOAD_INPUT":
            raise ValueError(
                "only DOWNLOAD_INPUT executions may own source locators"
            )
        now = now or utcnow()
        with self._session.begin() as session:
            job = session.execute(
                select(JobRecord).where(JobRecord.id == job_id).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                raise InvalidStateTransition(
                    "legacy task execution requires an existing durable Job"
                )
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if workflow is None:
                raise InvalidStateTransition(
                    "legacy task execution requires an existing Workflow"
                )

            consumer_prefix = None
            consumer_attempt_generation = 0
            if consumer_parent_id is not None or consumer_key is not None:
                if (
                        consumer_parent_id is None
                        or consumer_key is None
                        or task_family != "PROCESS_OUTPUT"):
                    raise ValueError(
                        "consumer parent and key are required for output claims"
                    )
                consumer_key = str(consumer_key or "").strip()
                if not re.fullmatch(
                        r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", consumer_key):
                    raise ValueError("consumer_key is invalid")
                parent = session.execute(
                    select(LegacyTaskExecutionRecord).where(
                        LegacyTaskExecutionRecord.id == str(consumer_parent_id)
                    ).with_for_update()
                ).scalar_one_or_none()
                consumer = session.execute(
                    select(LegacyTaskConsumerRecord).where(
                        LegacyTaskConsumerRecord.execution_id
                        == str(consumer_parent_id),
                        LegacyTaskConsumerRecord.consumer_key == consumer_key,
                    ).with_for_update()
                ).scalar_one_or_none()
                if (
                        parent is None
                        or parent.job_id != job_id
                        or parent.task_family != "DOWNLOAD_INPUT"
                        or parent.state != "HANDED_OFF"
                        or parent.lease_token_sha256 is not None
                        or parent.lease_expires_at is not None
                        or consumer is None
                        or consumer.state != "PENDING"):
                    raise InvalidStateTransition(
                        "consumer child requires a pending handed-off parent"
                    )
                consumer_digest = hashlib.sha256(
                    consumer_key.encode("utf-8")
                ).hexdigest()[:36]
                consumer_prefix = "legacy-consumer:{}:{}:".format(
                    parent.id, consumer_digest
                )
                if not stage_key.startswith(consumer_prefix):
                    raise ValueError(
                        "consumer child stage key is not bound to its parent"
                    )
                generation_parts = stage_key[len(consumer_prefix):].split(":")
                if (
                        len(generation_parts) not in (1, 2)
                        or not re.fullmatch(
                            r"(?:0|[1-9][0-9]{0,9})", generation_parts[0]
                        )
                        or (
                            len(generation_parts) == 2
                            and not re.fullmatch(
                                r"[a-f0-9]{24}", generation_parts[1]
                            )
                        )):
                    raise ValueError(
                        "consumer child stage key must include a generation "
                        "and optional Celery task identity digest"
                    )
                consumer_attempt_generation = int(generation_parts[0])
                if consumer_attempt_generation > 2147483647:
                    raise ValueError("consumer attempt generation is out of range")

            record = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.job_id == job_id,
                    LegacyTaskExecutionRecord.stage_key == stage_key,
                ).with_for_update()
            ).scalar_one_or_none()
            if record is not None:
                if (
                        record.task_family != task_family
                        or record.source_ref_sha256 != source_ref_sha256):
                    raise IdempotencyConflict(
                        "legacy task stage was reused with a different task or source"
                    )
                if source_fields is not None:
                    existing_source_fields = (
                        record.source_bucket,
                        record.source_object_key,
                        record.source_file_name,
                        record.source_input_type,
                    )
                    requested_source_fields = (
                        source_fields["source_bucket"],
                        source_fields["source_object_key"],
                        source_fields["source_file_name"],
                        source_fields["source_input_type"],
                    )
                    if any(value is not None for value in existing_source_fields):
                        if existing_source_fields != requested_source_fields:
                            raise IdempotencyConflict(
                                "legacy task stage source reference is immutable"
                            )
                    elif record.state in ("PENDING", "ACTIVE", "HANDED_OFF"):
                        for field, value in source_fields.items():
                            setattr(record, field, value)
                        record.updated_at = now
                return self._legacy_task_execution_snapshot(record, created=False)

            if consumer_prefix is not None:
                active_generation = session.execute(
                    select(LegacyTaskExecutionRecord).where(
                        LegacyTaskExecutionRecord.job_id == job_id,
                        LegacyTaskExecutionRecord.task_family == "PROCESS_OUTPUT",
                        LegacyTaskExecutionRecord.stage_key.like(
                            consumer_prefix + "%"
                        ),
                        LegacyTaskExecutionRecord.state.in_(
                            ("PENDING", "ACTIVE", "HANDED_OFF")
                        ),
                    ).with_for_update()
                ).scalars().first()
                if active_generation is not None:
                    raise StageAlreadyRunning(
                        "another generation already owns this consumer"
                    )

            record = LegacyTaskExecutionRecord(
                id=new_id(),
                job_id=job_id,
                stage_key=stage_key,
                task_family=task_family,
                state="PENDING",
                attempt_generation=consumer_attempt_generation,
                source_ref_sha256=source_ref_sha256,
                created_at=now,
                updated_at=now,
                **(source_fields or {}),
            )
            session.add(record)
            session.flush()
            _record_event(
                session,
                job_id,
                workflow.id,
                "LEGACY_TASK_EXECUTION_CREATED",
                payload={
                    "execution_id": record.id,
                    "stage_key": stage_key,
                    "task_family": task_family,
                    "source_ref_sha256": source_ref_sha256,
                },
            )
            return self._legacy_task_execution_snapshot(record, created=True)

    def create_legacy_task_executions(self, job_id, specifications, now=None):
        """Atomically create the initial source-backed input executions for a Job."""
        job_id = str(job_id or "").strip()
        specifications = list(specifications or [])
        if not job_id:
            raise ValueError("job_id is required")
        if len(specifications) > 256:
            raise ValueError("too many legacy task execution specifications")
        normalized = []
        seen_stage_keys = set()
        for specification in specifications:
            if not isinstance(specification, dict):
                raise ValueError("legacy task execution specification must be an object")
            stage_key = str(specification.get("stage_key") or "").strip()
            task_family = str(
                specification.get("task_family") or ""
            ).strip().upper()
            source_digest = str(
                specification.get("source_ref_sha256") or ""
            ).strip().lower()
            if (
                    not re.fullmatch(
                        r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", stage_key
                    )
                    or stage_key in seen_stage_keys
                    or task_family != "DOWNLOAD_INPUT"
                    or not re.fullmatch(r"[a-f0-9]{64}", source_digest)):
                raise ValueError("invalid legacy input execution specification")
            seen_stage_keys.add(stage_key)
            source_fields = self._normalize_legacy_task_source_reference(
                specification.get("source_reference"), source_digest
            )
            if source_fields is None:
                raise ValueError("initial input execution requires a source reference")
            normalized.append((
                stage_key, task_family, source_digest, source_fields
            ))

        now = now or utcnow()
        created_any = False
        snapshots = []
        with self._session.begin() as session:
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                raise InvalidStateTransition(
                    "legacy task executions require an existing durable Job"
                )
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if workflow is None:
                raise InvalidStateTransition(
                    "legacy task executions require an existing Workflow"
                )

            for stage_key, task_family, source_digest, source_fields in normalized:
                record = session.execute(
                    select(LegacyTaskExecutionRecord).where(
                        LegacyTaskExecutionRecord.job_id == job_id,
                        LegacyTaskExecutionRecord.stage_key == stage_key,
                    ).with_for_update()
                ).scalar_one_or_none()
                requested_source = (
                    source_fields["source_bucket"],
                    source_fields["source_object_key"],
                    source_fields["source_file_name"],
                    source_fields["source_input_type"],
                )
                created_record = False
                if record is None:
                    record = LegacyTaskExecutionRecord(
                        id=new_id(),
                        job_id=job_id,
                        stage_key=stage_key,
                        task_family=task_family,
                        state="PENDING",
                        attempt_generation=0,
                        source_ref_sha256=source_digest,
                        created_at=now,
                        updated_at=now,
                        **source_fields,
                    )
                    session.add(record)
                    session.flush()
                    created_any = True
                    created_record = True
                    _record_event(
                        session,
                        job_id,
                        workflow.id,
                        "LEGACY_TASK_EXECUTION_CREATED",
                        payload={
                            "execution_id": record.id,
                            "stage_key": stage_key,
                            "task_family": task_family,
                            "source_ref_sha256": source_digest,
                        },
                    )
                else:
                    existing_source = (
                        record.source_bucket,
                        record.source_object_key,
                        record.source_file_name,
                        record.source_input_type,
                    )
                    if (
                            record.task_family != task_family
                            or record.source_ref_sha256 != source_digest):
                        raise IdempotencyConflict(
                            "legacy input execution source identity changed"
                        )
                    if any(value is not None for value in existing_source):
                        if existing_source != requested_source:
                            raise IdempotencyConflict(
                                "legacy input execution source identity changed"
                            )
                    elif record.state in ("PENDING", "ACTIVE", "HANDED_OFF"):
                        for field, value in source_fields.items():
                            setattr(record, field, value)
                        record.updated_at = now
                        created_any = True
                snapshots.append(
                    self._legacy_task_execution_snapshot(
                        record, created=created_record
                    )
                )
        return {
            "executions": snapshots,
            "created_any": created_any,
        }

    def set_legacy_task_source_reference(
            self, execution_id, lease_token, bucket_name, object_key,
            file_name, input_type, now=None):
        """Persist the private source locator under the current download lease.

        The raw locator is kept in the internal execution row only. It is
        excluded from execution snapshots, events, task results and cache
        metadata; workers resolve it in-process by opaque execution ID.
        """
        bucket_name = str(bucket_name or "")
        object_key = str(object_key or "")
        file_name = str(file_name or "")
        input_type = str(input_type or "").strip().lower()
        if (
                not bucket_name or len(bucket_name) > 255
                or bucket_name != bucket_name.strip()
                or not object_key
                or len(object_key.encode("utf-8")) > 1024
                or not file_name or len(file_name) > 255
                or file_name in (".", "..")
                or file_name != object_key.rpartition("/")[2]
                or "/" in file_name or "\\" in file_name
                or "\x00" in bucket_name + object_key + file_name
                or input_type not in ("video", "watermark")):
            raise ValueError("invalid legacy task source reference")
        source_digest = hashlib.sha256(
            "\0".join((input_type, bucket_name, object_key)).encode("utf-8")
        ).hexdigest()
        if not isinstance(lease_token, str) or not lease_token:
            raise ValueError("lease_token is required")
        now = now or utcnow()
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            record = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            if (
                    record is None
                    or record.task_family != "DOWNLOAD_INPUT"
                    or record.state != "ACTIVE"
                    or record.source_ref_sha256 != source_digest
                    or not record.lease_token_sha256
                    or not hmac.compare_digest(
                        record.lease_token_sha256, lease_hash
                    )
                    or record.lease_expires_at is None
                    or record.lease_expires_at <= now):
                raise AttemptLeaseLost(
                    "legacy input source reference requires the current download lease"
                )
            existing = (
                record.source_bucket,
                record.source_object_key,
                record.source_file_name,
                record.source_input_type,
            )
            requested = (bucket_name, object_key, file_name, input_type)
            if any(value is not None for value in existing) and existing != requested:
                raise IdempotencyConflict(
                    "legacy task execution source reference is immutable"
                )
            record.source_bucket = bucket_name
            record.source_object_key = object_key
            record.source_file_name = file_name
            record.source_input_type = input_type
            record.updated_at = now
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == record.job_id
                )
            ).scalar_one()
            _record_event(
                session,
                record.job_id,
                workflow.id,
                "LEGACY_TASK_SOURCE_REFERENCE_REGISTERED",
                payload={
                    "execution_id": record.id,
                    "stage_key": record.stage_key,
                    "source_ref_sha256": record.source_ref_sha256,
                    "input_type": input_type,
                },
            )
            return self._legacy_task_execution_snapshot(record)

    def clear_legacy_task_source_reference(self, execution_id, now=None):
        """Erase a terminal input locator once no consumer still owns it."""
        now = now or utcnow()
        with self._session.begin() as session:
            record = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            if record is None or record.task_family != "DOWNLOAD_INPUT":
                raise InvalidStateTransition(
                    "source reference cleanup requires a download execution"
                )
            if record.state not in (
                    "FAILED", "CANCELLED", "COMPLETE", "QUARANTINED"):
                raise InvalidStateTransition(
                    "source reference can be erased only after terminal execution"
                )
            pending = session.execute(
                select(LegacyTaskConsumerRecord.id).where(
                    LegacyTaskConsumerRecord.execution_id == record.id,
                    LegacyTaskConsumerRecord.state == "PENDING",
                ).limit(1)
            ).scalar_one_or_none()
            if pending is not None:
                raise InvalidStateTransition(
                    "source reference is still owned by pending consumers"
                )
            record.source_bucket = None
            record.source_object_key = None
            record.source_file_name = None
            record.source_input_type = None
            record.updated_at = now
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == record.job_id
                )
            ).scalar_one()
            _record_event(
                session,
                record.job_id,
                workflow.id,
                "LEGACY_TASK_SOURCE_REFERENCE_CLEARED",
                payload={
                    "execution_id": record.id,
                    "stage_key": record.stage_key,
                    "source_ref_sha256": record.source_ref_sha256,
                },
            )
            return self._legacy_task_execution_snapshot(record)

    def get_legacy_task_source_reference(
            self, execution_id, allow_pending=False, allow_failed=False):
        """Resolve a private source locator for an authorized worker stage."""
        with self._session() as session:
            record = session.get(
                LegacyTaskExecutionRecord, str(execution_id)
            )
            allowed_states = {"HANDED_OFF"}
            if allow_pending:
                allowed_states.add("PENDING")
            if allow_failed:
                allowed_states.add("FAILED")
            if (
                    record is None
                    or record.task_family != "DOWNLOAD_INPUT"
                    or record.state not in allowed_states
                    or not record.source_bucket
                    or not record.source_object_key
                    or not record.source_file_name
                    or not record.source_input_type):
                return None
            expected = hashlib.sha256(
                "\0".join((
                    record.source_input_type,
                    record.source_bucket,
                    record.source_object_key,
                )).encode("utf-8")
            ).hexdigest()
            if (
                    not hmac.compare_digest(expected, record.source_ref_sha256)
                    or record.source_file_name
                    != record.source_object_key.rpartition("/")[2]):
                raise InvalidStateTransition(
                    "legacy task source reference no longer matches its immutable identity"
                )
            return {
                "bucket_name": record.source_bucket,
                "object_key": record.source_object_key,
                "file_name": record.source_file_name,
                "input_type": record.source_input_type,
                "source_ref_sha256": record.source_ref_sha256,
            }

    def fail_legacy_task_execution_if_pending(
            self, execution_id, error_code="source_object_missing", now=None):
        """Fail a missing-source execution only while it is still PENDING."""
        now = now or utcnow()
        error_code = str(error_code or "source_object_missing").strip().lower()
        if not re.fullmatch(r"[a-z0-9._-]{1,128}", error_code):
            raise ValueError("error_code is invalid")
        with self._session.begin() as session:
            record = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            if record is None or record.task_family != "DOWNLOAD_INPUT":
                raise InvalidStateTransition(
                    "missing-source transition requires a download execution"
                )
            if record.state == "PENDING":
                pending = session.execute(
                    select(LegacyTaskConsumerRecord.id).where(
                        LegacyTaskConsumerRecord.execution_id == record.id,
                        LegacyTaskConsumerRecord.state == "PENDING",
                    ).limit(1)
                ).scalar_one_or_none()
                if pending is not None:
                    raise InvalidStateTransition(
                        "pending consumers still own the source reference"
                    )
                record.state = "FAILED"
                record.terminal_at = now
                record.last_error_code = error_code
                record.lease_token_sha256 = None
                record.lease_expires_at = None
                record.source_bucket = None
                record.source_object_key = None
                record.source_file_name = None
                record.source_input_type = None
                record.updated_at = now
                workflow = session.execute(
                    select(WorkflowRecord).where(
                        WorkflowRecord.job_id == record.job_id
                    )
                ).scalar_one()
                _record_event(
                    session,
                    record.job_id,
                    workflow.id,
                    "LEGACY_TASK_EXECUTION_FAILED",
                    payload={
                        "execution_id": record.id,
                        "stage_key": record.stage_key,
                        "error_code": error_code,
                    },
                )
            return self._legacy_task_execution_snapshot(record)

    def get_legacy_task_consumer_attempt(
            self, parent_execution_id, consumer_key):
        """Return the latest durable child attempt for one registered consumer."""
        consumer_key = str(consumer_key or "").strip()
        digest = hashlib.sha256(consumer_key.encode("utf-8")).hexdigest()[:36]
        prefix = "legacy-consumer:{}:{}:".format(
            str(parent_execution_id), digest
        )
        with self._session() as session:
            parent = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(parent_execution_id)
                )
            ).scalar_one_or_none()
            if parent is None:
                return None
            record = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.job_id == parent.job_id,
                    LegacyTaskExecutionRecord.task_family == "PROCESS_OUTPUT",
                    LegacyTaskExecutionRecord.stage_key.like(prefix + "%"),
                ).order_by(
                    LegacyTaskExecutionRecord.attempt_generation.desc(),
                    LegacyTaskExecutionRecord.created_at.desc(),
                ).limit(1)
            ).scalar_one_or_none()
            if record is None:
                return None
            return self._legacy_task_execution_snapshot(record)

    def get_legacy_task_execution_by_stage(self, job_id, stage_key):
        """Look up a deterministic legacy task stage without creating it."""
        with self._session() as session:
            record = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.job_id == str(job_id),
                    LegacyTaskExecutionRecord.stage_key == str(stage_key),
                )
            ).scalar_one_or_none()
            if record is None:
                return None
            return self._legacy_task_execution_snapshot(record)

    def get_legacy_task_execution(self, execution_id):
        with self._session() as session:
            record = session.get(LegacyTaskExecutionRecord, str(execution_id))
            if record is None:
                return None
            return self._legacy_task_execution_snapshot(record)

    def get_legacy_task_handoff(self, execution_id):
        """Return verified active scratch owners for a completed input handoff.

        A single execution may accumulate scratch records on different hosts as
        it moves between Celery stages. Each record keeps its own host/boot and
        inode identity; callers must select only a record local to their worker
        and verify its file digest before reuse.
        """
        with self._session() as session:
            execution = session.get(
                LegacyTaskExecutionRecord, str(execution_id)
            )
            if (
                    execution is None
                    or execution.state != "HANDED_OFF"
                    or execution.handoff_sha256 is None
                    or execution.handoff_size_bytes is None):
                return None

            expected_purposes = (
                ("output-processing",)
                if execution.task_family == "PROCESS_OUTPUT"
                else ("input-download", "input-analysis")
            )
            required_purpose = (
                "output-processing"
                if execution.task_family == "PROCESS_OUTPUT"
                else "input-download"
            )
            records = session.execute(
                select(WorkflowScratchOwnershipRecord).where(
                    WorkflowScratchOwnershipRecord.owner_kind == "LEGACY_TASK",
                    WorkflowScratchOwnershipRecord.legacy_task_execution_id
                    == execution.id,
                    WorkflowScratchOwnershipRecord.purpose.in_(
                        expected_purposes
                    ),
                    WorkflowScratchOwnershipRecord.state == "ACTIVE",
                ).order_by(
                    WorkflowScratchOwnershipRecord.registered_at.desc(),
                    WorkflowScratchOwnershipRecord.id.desc(),
                )
            ).scalars().all()
            if not records or not any(
                    record.purpose == required_purpose for record in records):
                raise InvalidStateTransition(
                    "legacy task handoff has no active scratch record for its purpose"
                )

            scratch_records = []
            for record in records:
                if (
                        not record.worker_id
                        or not record.boot_id
                        or record.process_pid is None
                        or record.process_start_ticks is None
                        or record.pid_namespace_inode is None
                        or record.root_device is None
                        or record.root_inode is None
                        or record.child_device is None
                        or record.child_inode is None):
                    raise InvalidStateTransition(
                        "legacy task handoff scratch identity is incomplete"
                    )
                scratch_records.append({
                    "record_id": record.id,
                    "purpose": record.purpose,
                    "root_path": record.root_path,
                    "root_device": record.root_device,
                    "root_inode": record.root_inode,
                    "child_name": record.child_name,
                    "child_device": record.child_device,
                    "child_inode": record.child_inode,
                    "worker_id": record.worker_id,
                    "boot_id": record.boot_id,
                    "process_pid": record.process_pid,
                    "process_start_ticks": record.process_start_ticks,
                    "pid_namespace_inode": record.pid_namespace_inode,
                    "state": record.state,
                    "registered_at": record.registered_at,
                })

            return {
                "execution": self._legacy_task_execution_snapshot(execution),
                "scratch": scratch_records[0],
                "scratch_records": scratch_records,
            }

    @staticmethod
    def _legacy_task_consumer_summary(execution, records):
        states = [record.state for record in records]
        return {
            "execution_id": execution.id,
            "execution_state": execution.state,
            "expected_count": len(records),
            "pending_count": states.count("PENDING"),
            "completed_count": states.count("COMPLETE"),
            "failed_count": states.count("FAILED"),
            "cancelled_count": states.count("CANCELLED"),
            "terminal": bool(records) and all(
                state in ("COMPLETE", "FAILED", "CANCELLED")
                for state in states
            ),
        }

    @staticmethod
    def _validate_legacy_task_consumer_keys(consumer_keys):
        if not isinstance(consumer_keys, (list, tuple)) or not consumer_keys:
            raise ValueError("at least one legacy task consumer key is required")
        keys = [str(value or "").strip() for value in consumer_keys]
        if (
                len(keys) > 256
                or len(set(keys)) != len(keys)
                or any(
                    not re.fullmatch(
                        r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value
                    )
                    for value in keys
                )):
            raise ValueError("legacy task consumer keys must be unique safe identifiers")
        return sorted(keys)

    def register_legacy_task_consumers(
            self, execution_id, consumer_keys, now=None):
        """Freeze the complete output-consumer set before any consumer can finish."""
        keys = self._validate_legacy_task_consumer_keys(consumer_keys)
        now = now or utcnow()
        with self._session.begin() as session:
            execution = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            if (
                    execution is None
                    or execution.task_family != "DOWNLOAD_INPUT"
                    or execution.state != "HANDED_OFF"):
                raise InvalidStateTransition(
                    "legacy input consumers require a handed-off download execution"
                )

            records = session.execute(
                select(LegacyTaskConsumerRecord).where(
                    LegacyTaskConsumerRecord.execution_id == execution.id
                ).order_by(LegacyTaskConsumerRecord.consumer_key)
                .with_for_update()
            ).scalars().all()
            if records:
                existing = [record.consumer_key for record in records]
                if existing != keys:
                    raise IdempotencyConflict(
                        "legacy task consumer set is immutable after registration"
                    )
                return self._legacy_task_consumer_summary(execution, records)

            records = [
                LegacyTaskConsumerRecord(
                    id=new_id(),
                    execution_id=execution.id,
                    consumer_key=key,
                    state="PENDING",
                    created_at=now,
                    updated_at=now,
                )
                for key in keys
            ]
            session.add_all(records)
            session.flush()
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == execution.job_id
                )
            ).scalar_one()
            _record_event(
                session,
                execution.job_id,
                workflow.id,
                "LEGACY_TASK_CONSUMERS_REGISTERED",
                payload={
                    "execution_id": execution.id,
                    "expected_count": len(records),
                    "consumer_keys_sha256": hashlib.sha256(
                        "\n".join(keys).encode("utf-8")
                    ).hexdigest(),
                },
            )
            return self._legacy_task_consumer_summary(execution, records)

    def get_legacy_task_consumer_summary(self, execution_id):
        with self._session() as session:
            execution = session.get(
                LegacyTaskExecutionRecord, str(execution_id)
            )
            if execution is None:
                return None
            records = session.execute(
                select(LegacyTaskConsumerRecord).where(
                    LegacyTaskConsumerRecord.execution_id == execution.id
                ).order_by(LegacyTaskConsumerRecord.consumer_key)
            ).scalars().all()
            return self._legacy_task_consumer_summary(execution, records)

    def assert_legacy_task_consumer_attempt_available(
            self, parent_execution_id, consumer_key):
        """Fence new retry generations while any prior consumer worker is active."""
        consumer_key = str(consumer_key or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", consumer_key):
            raise ValueError("legacy task consumer key is invalid")
        consumer_digest = hashlib.sha256(
            consumer_key.encode("utf-8")
        ).hexdigest()[:36]
        with self._session() as session:
            parent = session.get(
                LegacyTaskExecutionRecord, str(parent_execution_id)
            )
            if (
                    parent is None
                    or parent.task_family != "DOWNLOAD_INPUT"
                    or parent.state != "HANDED_OFF"):
                raise InvalidStateTransition(
                    "consumer attempts require a handed-off input execution"
                )
            consumer = session.execute(
                select(LegacyTaskConsumerRecord).where(
                    LegacyTaskConsumerRecord.execution_id == parent.id,
                    LegacyTaskConsumerRecord.consumer_key == consumer_key,
                )
            ).scalar_one_or_none()
            if consumer is None or consumer.state != "PENDING":
                raise InvalidStateTransition(
                    "consumer is not pending for a new worker attempt"
                )
            stage_prefix = "legacy-consumer:{}:{}:".format(
                parent.id, consumer_digest
            )
            active = session.execute(
                select(LegacyTaskExecutionRecord.id).where(
                    LegacyTaskExecutionRecord.job_id == parent.job_id,
                    LegacyTaskExecutionRecord.task_family == "PROCESS_OUTPUT",
                    LegacyTaskExecutionRecord.stage_key.like(
                        stage_prefix + "%"
                    ),
                    LegacyTaskExecutionRecord.state == "ACTIVE",
                ).limit(1)
            ).scalar_one_or_none()
            if active is not None:
                raise StageAlreadyRunning(
                    "legacy input consumer already has an active worker attempt"
                )
            return True

    def _legacy_task_consumer_result_has_pending_bindings(
            self, session, record):
        """Keep replay proof while any exact parent consumer is still pending."""
        for binding in record.consumer_bindings or ():
            if not isinstance(binding, dict):
                return True
            parent_id = str(binding.get("parent_execution_id") or "")
            consumer_key = str(binding.get("consumer_key") or "")
            if not parent_id or not consumer_key:
                return True
            consumer = session.execute(
                select(LegacyTaskConsumerRecord).where(
                    LegacyTaskConsumerRecord.execution_id == parent_id,
                    LegacyTaskConsumerRecord.consumer_key == consumer_key,
                )
            ).scalar_one_or_none()
            if consumer is None or consumer.state not in (
                    "COMPLETE", "FAILED", "CANCELLED"):
                return True
        return False

    def store_legacy_task_consumer_result(
            self, task_id, result, now=None, ttl_seconds=604800,
            consumer_bindings=None):
        """Persist a bounded JSON result before committing its consumers."""
        task_id = str(task_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,255}", task_id):
            raise ValueError("legacy consumer task ID is invalid")
        if (
                not isinstance(ttl_seconds, int)
                or isinstance(ttl_seconds, bool)
                or not 60 <= ttl_seconds <= 604800):
            raise ValueError("legacy consumer result TTL is invalid")
        try:
            canonical = json.dumps(
                result,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
            if len(canonical.encode("utf-8")) > 1024 * 1024:
                raise ValueError("legacy consumer result exceeds the 1 MiB limit")
            result_json = json.loads(canonical)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "legacy consumer result must be JSON serializable"
            ) from exc
        normalized_bindings = []
        seen_bindings = set()
        if consumer_bindings is None:
            consumer_bindings = []
        if not isinstance(consumer_bindings, (list, tuple)) or len(consumer_bindings) > 16:
            raise ValueError("legacy consumer result bindings are invalid")
        for binding in consumer_bindings:
            if not isinstance(binding, dict):
                raise ValueError("legacy consumer result binding must be an object")
            parent_id = str(binding.get("parent_execution_id") or "").strip()
            consumer_key = str(binding.get("consumer_key") or "").strip()
            child_id = str(binding.get("child_execution_id") or "").strip()
            if (
                    not re.fullmatch(
                        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                        parent_id,
                    )
                    or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", consumer_key)
                    or not re.fullmatch(
                        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                        child_id,
                    )):
                raise ValueError("legacy consumer result binding identity is invalid")
            identity = (parent_id, consumer_key)
            if identity in seen_bindings:
                raise ValueError("legacy consumer result contains duplicate bindings")
            seen_bindings.add(identity)
            normalized_bindings.append({
                "parent_execution_id": parent_id,
                "consumer_key": consumer_key,
                "child_execution_id": child_id,
            })
        task_digest = hashlib.sha256(
            task_id.encode("utf-8")
        ).hexdigest()
        result_digest = hashlib.sha256(
            canonical.encode("utf-8")
        ).hexdigest()
        now = now or utcnow()
        expires_at = now + timedelta(seconds=ttl_seconds)

        with self._session() as session:
            with session.begin():
                record = session.execute(
                    select(LegacyTaskConsumerResultRecord)
                    .where(
                        LegacyTaskConsumerResultRecord.task_id_sha256
                        == task_digest
                    )
                    .with_for_update()
                ).scalar_one_or_none()
                if record is not None and (
                        _normalize_utc_datetime(record.expires_at) > now
                        or self._legacy_task_consumer_result_has_pending_bindings(
                            session, record
                        )):
                    if (
                            record.result_sha256 != result_digest
                            or record.consumer_bindings != normalized_bindings):
                        raise IdempotencyConflict(
                            "Celery task identity already has another durable result or binding"
                        )
                    return {
                        "task_id_sha256": record.task_id_sha256,
                        "result": record.result_json,
                        "consumer_bindings": record.consumer_bindings,
                        "result_sha256": record.result_sha256,
                        "created_at": record.created_at,
                        "expires_at": record.expires_at,
                    }
                if record is None:
                    record = LegacyTaskConsumerResultRecord(
                        task_id_sha256=task_digest,
                        result_json=result_json,
                        consumer_bindings=normalized_bindings,
                        result_sha256=result_digest,
                        created_at=now,
                        expires_at=expires_at,
                    )
                    session.add(record)
                else:
                    record.result_json = result_json
                    record.consumer_bindings = normalized_bindings
                    record.result_sha256 = result_digest
                    record.created_at = now
                    record.expires_at = expires_at
                session.flush()
                return {
                    "task_id_sha256": record.task_id_sha256,
                    "result": record.result_json,
                    "consumer_bindings": record.consumer_bindings,
                    "result_sha256": record.result_sha256,
                    "created_at": record.created_at,
                    "expires_at": record.expires_at,
                }

    def get_legacy_task_consumer_result(self, task_id, now=None):
        """Return a non-expired prepared result for one Celery task identity."""
        task_id = str(task_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,255}", task_id):
            raise ValueError("legacy consumer task ID is invalid")
        task_digest = hashlib.sha256(
            task_id.encode("utf-8")
        ).hexdigest()
        now = now or utcnow()
        with self._session() as session:
            record = session.get(
                LegacyTaskConsumerResultRecord, task_digest
            )
            if record is None:
                return None
            if (
                    _normalize_utc_datetime(record.expires_at) <= now
                    and not self._legacy_task_consumer_result_has_pending_bindings(
                        session, record
                    )):
                return None
            return {
                "task_id_sha256": record.task_id_sha256,
                "result": record.result_json,
                "consumer_bindings": record.consumer_bindings,
                "result_sha256": record.result_sha256,
                "created_at": record.created_at,
                "expires_at": record.expires_at,
            }

    def delete_legacy_task_consumer_result(
            self, task_id, result_sha256=None, now=None):
        """Delete a prepared result only after its Celery SUCCESS is durable."""
        task_id = str(task_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,255}", task_id):
            raise ValueError("legacy consumer task ID is invalid")
        if result_sha256 is not None and not re.fullmatch(
                r"[a-f0-9]{64}", str(result_sha256)):
            raise ValueError("legacy consumer result digest is invalid")
        task_digest = hashlib.sha256(
            task_id.encode("utf-8")
        ).hexdigest()
        with self._session() as session:
            with session.begin():
                record = session.execute(
                    select(LegacyTaskConsumerResultRecord)
                    .where(
                        LegacyTaskConsumerResultRecord.task_id_sha256
                        == task_digest
                    )
                    .with_for_update()
                ).scalar_one_or_none()
                if record is None:
                    return False
                if (
                        result_sha256 is not None
                        and record.result_sha256 != result_sha256):
                    return False
                session.delete(record)
                return True

    def delete_expired_legacy_task_consumer_results(
            self, now=None, limit=500):
        """Bounded cleanup for prepared results whose replay window elapsed."""
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 5000:
            raise ValueError("legacy consumer result cleanup limit is invalid")
        now = now or utcnow()
        with self._session() as session:
            with session.begin():
                records = session.execute(
                    select(LegacyTaskConsumerResultRecord)
                    .where(LegacyTaskConsumerResultRecord.expires_at <= now)
                    .order_by(LegacyTaskConsumerResultRecord.expires_at)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                ).scalars().all()
                deleted = 0
                for record in records:
                    if self._legacy_task_consumer_result_has_pending_bindings(
                            session, record):
                        # A pending consumer still needs this proof for safe
                        # replay. Extend retention by one day; do not discard it.
                        record.expires_at = now + timedelta(days=1)
                        continue
                    session.delete(record)
                    deleted += 1
                return deleted

    def get_legacy_task_consumer(self, execution_id, consumer_key):
        """Read one registered consumer without exposing source or lease material."""
        consumer_key = str(consumer_key or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", consumer_key):
            raise ValueError("legacy task consumer key is invalid")
        with self._session() as session:
            execution = session.get(
                LegacyTaskExecutionRecord, str(execution_id)
            )
            if execution is None:
                return None
            record = session.execute(
                select(LegacyTaskConsumerRecord).where(
                    LegacyTaskConsumerRecord.execution_id == execution.id,
                    LegacyTaskConsumerRecord.consumer_key == consumer_key,
                )
            ).scalar_one_or_none()
            if record is None:
                return None
            return {
                "execution_id": execution.id,
                "consumer_key": record.consumer_key,
                "state": record.state,
                "last_error_code": record.last_error_code,
                "created_at": record.created_at,
                "updated_at": record.updated_at,
                "terminal_at": record.terminal_at,
                "execution_state": execution.state,
            }

    def complete_legacy_task_consumer(
            self, execution_id, consumer_key, outcome="COMPLETE",
            error_code=None, now=None):
        """Idempotently complete one output consumer and fence cleanup until all terminate."""
        consumer_key = str(consumer_key or "").strip()
        outcome = str(outcome or "").strip().upper()
        if (
                not re.fullmatch(
                    r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", consumer_key
                )
                or outcome not in ("COMPLETE", "FAILED", "CANCELLED")):
            raise ValueError("legacy task consumer identity or outcome is invalid")
        if error_code is not None:
            error_code = str(error_code).strip().lower()
            if (
                    outcome != "FAILED"
                    or not re.fullmatch(r"[a-z0-9_.-]{1,128}", error_code)):
                raise ValueError(
                    "error_code is allowed only for a failed consumer and must be a bounded machine code"
                )

        now = now or utcnow()
        with self._session.begin() as session:
            execution = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            if execution is None:
                raise InvalidStateTransition("legacy task execution does not exist")
            record = session.execute(
                select(LegacyTaskConsumerRecord).where(
                    LegacyTaskConsumerRecord.execution_id == execution.id,
                    LegacyTaskConsumerRecord.consumer_key == consumer_key,
                ).with_for_update()
            ).scalar_one_or_none()
            if record is None:
                raise InvalidStateTransition(
                    "legacy task consumer was not registered for this execution"
                )
            if record.state in ("COMPLETE", "FAILED", "CANCELLED"):
                if record.state != outcome:
                    raise IdempotencyConflict(
                        "legacy task consumer already has a different terminal outcome"
                    )
                records = session.execute(
                    select(LegacyTaskConsumerRecord).where(
                        LegacyTaskConsumerRecord.execution_id == execution.id
                    ).order_by(LegacyTaskConsumerRecord.consumer_key)
                ).scalars().all()
                return self._legacy_task_consumer_summary(execution, records)

            if (
                    execution.task_family != "DOWNLOAD_INPUT"
                    or execution.state != "HANDED_OFF"):
                raise InvalidStateTransition(
                    "legacy task consumers can finish only after input handoff"
                )
            if (
                    execution.lease_token_sha256 is not None
                    or execution.lease_expires_at is not None):
                raise InvalidStateTransition(
                    "legacy task consumer cannot finish while an execution lease is active"
                )

            record.state = outcome
            record.last_error_code = error_code
            record.terminal_at = now
            record.updated_at = now
            session.flush()
            records = session.execute(
                select(LegacyTaskConsumerRecord).where(
                    LegacyTaskConsumerRecord.execution_id == execution.id
                ).order_by(LegacyTaskConsumerRecord.consumer_key)
                .with_for_update()
            ).scalars().all()
            summary = self._legacy_task_consumer_summary(execution, records)
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == execution.job_id
                )
            ).scalar_one()

            if summary["terminal"]:
                if summary["failed_count"]:
                    execution_outcome = "FAILED"
                elif summary["cancelled_count"]:
                    execution_outcome = "CANCELLED"
                else:
                    execution_outcome = "COMPLETE"
                execution.state = execution_outcome
                execution.terminal_at = now
                execution.last_error_code = (
                    next((
                        item.last_error_code
                        for item in records
                        if item.state == "FAILED" and item.last_error_code
                    ), "consumer_failed")
                    if execution_outcome == "FAILED" else None
                )
                execution.updated_at = now
                execution.source_bucket = None
                execution.source_object_key = None
                execution.source_file_name = None
                execution.source_input_type = None
                scratch_records = session.execute(
                    select(WorkflowScratchOwnershipRecord).where(
                        WorkflowScratchOwnershipRecord.owner_kind == "LEGACY_TASK",
                        WorkflowScratchOwnershipRecord.legacy_task_execution_id
                        == execution.id,
                        WorkflowScratchOwnershipRecord.state.in_(
                            ("ALLOCATING", "ACTIVE")
                        ),
                    ).with_for_update()
                ).scalars().all()
                for scratch in scratch_records:
                    if scratch.state == "ALLOCATING":
                        scratch.state = "QUARANTINED"
                        scratch.last_error_code = "child_identity_missing"
                        scratch.next_retry_at = None
                    else:
                        scratch.state = "CLEANUP_PENDING"
                        scratch.next_retry_at = now
                    scratch.updated_at = now
                event_name = "LEGACY_TASK_EXECUTION_CONSUMERS_TERMINAL"
            else:
                event_name = "LEGACY_TASK_CONSUMER_" + outcome

            _record_event(
                session,
                execution.job_id,
                workflow.id,
                event_name,
                payload={
                    "execution_id": execution.id,
                    "consumer_key": consumer_key,
                    "consumer_outcome": outcome,
                    "expected_count": summary["expected_count"],
                    "pending_count": summary["pending_count"],
                    "completed_count": summary["completed_count"],
                    "failed_count": summary["failed_count"],
                    "cancelled_count": summary["cancelled_count"],
                    "execution_outcome": execution.state,
                    "error_code": (
                        execution.last_error_code
                        if execution.state == "FAILED" else error_code
                    ),
                },
            )
            return self._legacy_task_consumer_summary(execution, records)

    def finish_legacy_task_consumer_attempt(
            self, parent_execution_id, consumer_key, consumer_execution_id,
            lease_token, outcome, error_code=None, now=None, task_id=None,
            result_sha256=None):
        """Finish processing or publication while preserving the parent consumer fence."""
        consumer_key = str(consumer_key or "").strip()
        outcome = str(outcome or "").strip().upper()
        if (
                not re.fullmatch(
                    r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", consumer_key
                )
                or outcome not in (
                    "COMPLETE", "PROCESSING_COMPLETE", "FAILED",
                    "CANCELLED", "RETRYABLE"
                )
                or (
                    lease_token is None
                    and (
                        outcome not in (
                            "COMPLETE", "PROCESSING_COMPLETE", "FAILED", "CANCELLED"
                        )
                        or not isinstance(task_id, str)
                        or not re.fullmatch(r"[A-Za-z0-9._:-]{1,255}", task_id)
                        or not isinstance(result_sha256, str)
                        or not re.fullmatch(r"[a-f0-9]{64}", result_sha256)
                    )
                )
                or (
                    lease_token is not None
                    and (not isinstance(lease_token, str) or not lease_token)
                )
                or (
                    task_id is not None
                    and (
                        not isinstance(task_id, str)
                        or not re.fullmatch(r"[A-Za-z0-9._:-]{1,255}", task_id)
                    )
                )
                or (
                    outcome in ("COMPLETE", "PROCESSING_COMPLETE")
                    and task_id is not None
                    and (
                        not isinstance(task_id, str)
                        or not re.fullmatch(r"[A-Za-z0-9._:-]{1,255}", task_id)
                        or not isinstance(result_sha256, str)
                        or not re.fullmatch(r"[a-f0-9]{64}", result_sha256)
                    )
                )
                or (outcome == "PROCESSING_COMPLETE" and task_id is None)):
            raise ValueError(
                "consumer attempt identity, outcome and lease or task-result proof are required"
            )
        if error_code is not None:
            error_code = str(error_code).strip().lower()
            if (
                    outcome not in ("FAILED", "RETRYABLE")
                    or not re.fullmatch(r"[a-z0-9_.-]{1,128}", error_code)):
                raise ValueError("consumer attempt error_code is invalid")
        if outcome == "FAILED" and error_code is None:
            error_code = "consumer_task_failed"
        if outcome == "RETRYABLE" and error_code is None:
            error_code = "consumer_task_retryable"
        now = now or utcnow()
        task_id_digest = (
            hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:24]
            if task_id is not None else None
        )
        task_id_sha256 = (
            hashlib.sha256(task_id.encode("utf-8")).hexdigest()
            if task_id is not None else None
        )
        lease_hash = (
            hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
            if lease_token is not None else None
        )
        child_outcome = (
            "FAILED" if outcome == "RETRYABLE"
            else "COMPLETE" if outcome == "PROCESSING_COMPLETE"
            else outcome
        )
        parent_outcome = (
            None if outcome in ("RETRYABLE", "PROCESSING_COMPLETE")
            else outcome
        )
        with self._session.begin() as session:
            parent = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(parent_execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            child = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(consumer_execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            if parent is None or child is None:
                raise InvalidStateTransition(
                    "parent or consumer execution does not exist"
                )
            consumer = session.execute(
                select(LegacyTaskConsumerRecord).where(
                    LegacyTaskConsumerRecord.execution_id == parent.id,
                    LegacyTaskConsumerRecord.consumer_key == consumer_key,
                ).with_for_update()
            ).scalar_one_or_none()
            if consumer is None:
                raise InvalidStateTransition(
                    "legacy task consumer was not registered"
                )
            consumer_digest = hashlib.sha256(
                consumer_key.encode("utf-8")
            ).hexdigest()[:36]
            expected_stage_prefix = "legacy-consumer:{}:{}:".format(
                parent.id, consumer_digest
            )
            if (
                    parent.task_family != "DOWNLOAD_INPUT"
                    or child.task_family != "PROCESS_OUTPUT"
                    or child.job_id != parent.job_id
                    or child.source_ref_sha256 != parent.source_ref_sha256
                    or not child.stage_key.startswith(expected_stage_prefix)):
                raise InvalidStateTransition(
                    "consumer attempt is not bound to a handed-off parent input"
                )

            if (
                    outcome in ("COMPLETE", "PROCESSING_COMPLETE")
                    and task_id is not None
                    and not child.stage_key.endswith(
                        ":" + task_id_digest
                    )):
                raise IdempotencyConflict(
                    "consumer child attempt belongs to another Celery task identity"
                )
            result_record = None
            if (
                    task_id is not None
                    and (
                        outcome in ("COMPLETE", "PROCESSING_COMPLETE")
                        or (
                            lease_token is None
                            and outcome in ("FAILED", "CANCELLED")
                        )
                    )):

                result_record = session.execute(
                    select(LegacyTaskConsumerResultRecord)
                    .where(
                        LegacyTaskConsumerResultRecord.task_id_sha256
                        == task_id_sha256
                    )
                    .with_for_update()
                ).scalar_one_or_none()
                if (
                        result_record is None
                        or result_record.result_sha256 != result_sha256):
                    raise IdempotencyConflict(
                        "consumer completion requires its durable prepared result"
                    )
            recovered_terminal = (
                lease_token is None
                and consumer.state == "PENDING"
                and result_record is not None
                and child.state in ("FAILED", "COMPLETE")
                and child.stage_key.endswith(":" + task_id_digest)
                and outcome in (
                    "COMPLETE", "PROCESSING_COMPLETE", "FAILED", "CANCELLED"
                )
            )
            if (
                    child.state in ("COMPLETE", "FAILED", "CANCELLED")
                    and not recovered_terminal):
                if child.state != child_outcome:
                    raise IdempotencyConflict(
                        "consumer execution already has a different terminal outcome"
                    )
                if (
                        outcome == "RETRYABLE"
                        and child.last_error_code == error_code):
                    records = session.execute(
                        select(LegacyTaskConsumerRecord).where(
                            LegacyTaskConsumerRecord.execution_id == parent.id
                        ).order_by(LegacyTaskConsumerRecord.consumer_key)
                    ).scalars().all()
                    return self._legacy_task_consumer_summary(parent, records)
                if outcome == "RETRYABLE" and consumer.state == "PENDING":
                    if parent.state != "HANDED_OFF":
                        raise InvalidStateTransition(
                            "retryable consumer attempts require a pending parent handoff"
                        )
                    return self._legacy_task_consumer_summary(
                        parent,
                        session.execute(
                            select(LegacyTaskConsumerRecord).where(
                                LegacyTaskConsumerRecord.execution_id == parent.id
                            ).order_by(LegacyTaskConsumerRecord.consumer_key)
                        ).scalars().all(),
                    )
                if consumer.state == parent_outcome:
                    records = session.execute(
                        select(LegacyTaskConsumerRecord).where(
                            LegacyTaskConsumerRecord.execution_id == parent.id
                        ).order_by(LegacyTaskConsumerRecord.consumer_key)
                    ).scalars().all()
                    return self._legacy_task_consumer_summary(parent, records)
                raise InvalidStateTransition(
                    "consumer execution is terminal but parent consumer is pending"
                )

            if (
                    parent.state != "HANDED_OFF"
                    or parent.lease_token_sha256 is not None
                    or parent.lease_expires_at is not None):
                raise InvalidStateTransition(
                    "parent input must remain handed off while consumers are pending"
                )
            if consumer.state != "PENDING":
                raise IdempotencyConflict(
                    "legacy task consumer already has a different terminal outcome"
                )
            lease_ownership_valid = (
                lease_token is not None
                and child.state == "ACTIVE"
                and bool(child.lease_token_sha256)
                and hmac.compare_digest(child.lease_token_sha256, lease_hash)
                and child.lease_expires_at is not None
                and child.lease_expires_at > now
            )
            task_result_recovery_valid = (
                lease_token is None
                and result_record is not None
                and child.stage_key.endswith(":" + task_id_digest)
                and (
                    (
                        outcome in ("COMPLETE", "PROCESSING_COMPLETE")
                        and child.state in ("FAILED", "COMPLETE")
                    )
                    or (
                        outcome in ("FAILED", "CANCELLED")
                        and child.state in ("FAILED", "COMPLETE")
                    )
                )
            )
            verified_handoff = (
                child.handoff_sha256 is not None
                and child.handoff_size_bytes is not None
                and child.handoff_sha256 == parent.handoff_sha256
                and child.handoff_size_bytes == parent.handoff_size_bytes
            )
            if (
                    not (lease_ownership_valid or task_result_recovery_valid)
                    or (
                        (
                            outcome in ("COMPLETE", "PROCESSING_COMPLETE")
                            or lease_token is None
                        )
                        and not verified_handoff
                    )):
                raise AttemptLeaseLost(
                    "consumer attempt no longer owns the verified input handoff"
                )

            if (
                    lease_token is None
                    and outcome in ("FAILED", "CANCELLED")
                    and child.state == "COMPLETE"):
                child_outcome = "COMPLETE"
            child.state = child_outcome
            child.terminal_at = now
            child.last_error_code = (
                error_code if child_outcome == "FAILED" else None
            )
            child.lease_token_sha256 = None
            child.lease_expires_at = None
            child.updated_at = now
            child_scratch = session.execute(
                select(WorkflowScratchOwnershipRecord).where(
                    WorkflowScratchOwnershipRecord.owner_kind == "LEGACY_TASK",
                    WorkflowScratchOwnershipRecord.legacy_task_execution_id
                    == child.id,
                    WorkflowScratchOwnershipRecord.state.in_(
                        ("ALLOCATING", "ACTIVE")
                    ),
                ).with_for_update()
            ).scalars().all()
            for scratch in child_scratch:
                if scratch.state == "ALLOCATING":
                    scratch.state = "QUARANTINED"
                    scratch.last_error_code = "child_identity_missing"
                    scratch.next_retry_at = None
                else:
                    scratch.state = "CLEANUP_PENDING"
                    scratch.next_retry_at = now
                scratch.updated_at = now

            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == parent.job_id
                )
            ).scalar_one()
            if parent_outcome is not None:
                consumer.state = parent_outcome
                consumer.last_error_code = (
                    error_code if parent_outcome == "FAILED" else None
                )
                consumer.terminal_at = now
                consumer.updated_at = now
                session.flush()

            records = session.execute(
                select(LegacyTaskConsumerRecord).where(
                    LegacyTaskConsumerRecord.execution_id == parent.id
                ).order_by(LegacyTaskConsumerRecord.consumer_key)
                .with_for_update()
            ).scalars().all()
            summary = self._legacy_task_consumer_summary(parent, records)
            if summary["terminal"]:
                if summary["failed_count"]:
                    parent_outcome_final = "FAILED"
                elif summary["cancelled_count"]:
                    parent_outcome_final = "CANCELLED"
                else:
                    parent_outcome_final = "COMPLETE"
                parent.state = parent_outcome_final
                parent.terminal_at = now
                parent.last_error_code = (
                    next((
                        item.last_error_code
                        for item in records
                        if item.state == "FAILED" and item.last_error_code
                    ), "consumer_failed")
                    if parent_outcome_final == "FAILED" else None
                )
                parent.updated_at = now
                parent.source_bucket = None
                parent.source_object_key = None
                parent.source_file_name = None
                parent.source_input_type = None
                parent_scratch = session.execute(
                    select(WorkflowScratchOwnershipRecord).where(
                        WorkflowScratchOwnershipRecord.owner_kind == "LEGACY_TASK",
                        WorkflowScratchOwnershipRecord.legacy_task_execution_id
                        == parent.id,
                        WorkflowScratchOwnershipRecord.state.in_(
                            ("ALLOCATING", "ACTIVE")
                        ),
                    ).with_for_update()
                ).scalars().all()
                for scratch in parent_scratch:
                    if scratch.state == "ALLOCATING":
                        scratch.state = "QUARANTINED"
                        scratch.last_error_code = "child_identity_missing"
                        scratch.next_retry_at = None
                    else:
                        scratch.state = "CLEANUP_PENDING"
                        scratch.next_retry_at = now
                    scratch.updated_at = now

            _record_event(
                session,
                parent.job_id,
                workflow.id,
                (
                    "LEGACY_TASK_CONSUMER_ATTEMPT_RETRYABLE"
                    if outcome == "RETRYABLE"
                    else "LEGACY_TASK_CONSUMER_" + outcome
                ),
                payload={
                    "parent_execution_id": parent.id,
                    "consumer_execution_id": child.id,
                    "consumer_key": consumer_key,
                    "consumer_outcome": outcome,
                    "consumer_execution_outcome": child_outcome,
                    "expected_count": summary["expected_count"],
                    "pending_count": summary["pending_count"],
                    "completed_count": summary["completed_count"],
                    "failed_count": summary["failed_count"],
                    "cancelled_count": summary["cancelled_count"],
                    "parent_execution_outcome": parent.state,
                    "error_code": error_code,
                    "result_recovered_from_prepared_record": lease_token is None,
                    "result_sha256": (
                        result_record.result_sha256
                        if result_record is not None else None
                    ),
                },
            )
            return self._legacy_task_consumer_summary(parent, records)

    def claim_legacy_task_execution(
            self, execution_id, worker_id, boot_id, process_identity,
            lease_ttl_seconds=300, now=None):
        """Claim a pending or handed-off task stage; expired ACTIVE leases fail closed."""
        worker_id = str(worker_id or "").strip()
        boot_id = str(boot_id or "").strip()
        process_identity = process_identity or {}
        try:
            process_pid = int(process_identity.get("pid"))
            process_start_ticks = int(process_identity.get("start_ticks"))
            pid_namespace_inode = int(process_identity.get("pid_namespace_inode"))
            lease_ttl_seconds = int(lease_ttl_seconds)
        except (TypeError, ValueError):
            raise ValueError("complete process identity and integer lease TTL are required")
        if (
                not worker_id or len(worker_id) > 255
                or not boot_id or len(boot_id) > 64
                or min(process_pid, process_start_ticks, pid_namespace_inode) <= 0
                or not 10 <= lease_ttl_seconds <= 3600):
            raise ValueError("invalid legacy task host, process or lease identity")

        now = now or utcnow()
        lease_token = secrets.token_urlsafe(32)
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            record = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            if record is None:
                raise InvalidStateTransition("legacy task execution does not exist")
            if record.state == "ACTIVE":
                if record.lease_expires_at and record.lease_expires_at > now:
                    raise StageAlreadyRunning(
                        "legacy task execution already has a live lease"
                    )
                raise InvalidStateTransition(
                    "expired legacy task lease requires host-local process-terminal proof"
                )
            if record.state not in ("PENDING", "HANDED_OFF"):
                raise InvalidStateTransition(
                    "legacy task execution is not claimable from {}".format(record.state)
                )

            record.attempt_generation += 1
            record.state = "ACTIVE"
            record.worker_id = worker_id
            record.boot_id = boot_id
            record.process_pid = process_pid
            record.process_start_ticks = process_start_ticks
            record.pid_namespace_inode = pid_namespace_inode
            record.lease_token_sha256 = lease_hash
            record.lease_expires_at = now + timedelta(seconds=lease_ttl_seconds)
            record.updated_at = now
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == record.job_id
                )
            ).scalar_one()
            _record_event(
                session,
                record.job_id,
                workflow.id,
                "LEGACY_TASK_EXECUTION_CLAIMED",
                payload={
                    "execution_id": record.id,
                    "stage_key": record.stage_key,
                    "attempt_generation": record.attempt_generation,
                    "worker_id": worker_id,
                    "boot_id": boot_id,
                },
            )
            result = self._legacy_task_execution_snapshot(record)
            result.update({
                "lease_token": lease_token,
                "lease_expires_at": record.lease_expires_at,
            })
            return result

    def renew_legacy_task_execution(
            self, execution_id, lease_token, lease_ttl_seconds=300, now=None):
        if not isinstance(lease_token, str) or not lease_token:
            raise ValueError("lease_token is required")
        try:
            lease_ttl_seconds = int(lease_ttl_seconds)
        except (TypeError, ValueError):
            raise ValueError("lease TTL must be an integer")
        if not 10 <= lease_ttl_seconds <= 3600:
            raise ValueError("lease TTL must be between 10 and 3600 seconds")
        now = now or utcnow()
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            record = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            if (
                    record is None
                    or record.state != "ACTIVE"
                    or not record.lease_token_sha256
                    or not hmac.compare_digest(
                        record.lease_token_sha256, lease_hash
                    )
                    or record.lease_expires_at is None
                    or record.lease_expires_at <= now):
                raise AttemptLeaseLost("legacy task execution lease is no longer current")
            record.lease_expires_at = now + timedelta(seconds=lease_ttl_seconds)
            record.updated_at = now
            return record.lease_expires_at

    def complete_legacy_task_handoff(
            self, execution_id, lease_token, handoff_sha256,
            handoff_size_bytes, now=None):
        """Commit a verified immutable input handoff and release the download lease."""
        handoff_sha256 = str(handoff_sha256 or "").strip().lower()
        try:
            handoff_size_bytes = int(handoff_size_bytes)
        except (TypeError, ValueError):
            raise ValueError("handoff_size_bytes must be a non-negative integer")
        if (
                not isinstance(lease_token, str) or not lease_token
                or not re.fullmatch(r"[a-f0-9]{64}", handoff_sha256)
                or handoff_size_bytes < 0):
            raise ValueError("valid lease, SHA-256 and file size are required")
        now = now or utcnow()
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            record = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            if (
                    record is None
                    or record.state != "ACTIVE"
                    or not record.lease_token_sha256
                    or not hmac.compare_digest(
                        record.lease_token_sha256, lease_hash
                    )
                    or record.lease_expires_at is None
                    or record.lease_expires_at <= now):
                raise AttemptLeaseLost("legacy task execution lease is no longer current")
            record.handoff_sha256 = handoff_sha256
            record.handoff_size_bytes = handoff_size_bytes
            record.state = "HANDED_OFF"
            record.lease_token_sha256 = None
            record.lease_expires_at = None
            record.updated_at = now
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == record.job_id
                )
            ).scalar_one()
            _record_event(
                session,
                record.job_id,
                workflow.id,
                "LEGACY_TASK_EXECUTION_HANDED_OFF",
                payload={
                    "execution_id": record.id,
                    "stage_key": record.stage_key,
                    "attempt_generation": record.attempt_generation,
                    "handoff_sha256": handoff_sha256,
                    "handoff_size_bytes": handoff_size_bytes,
                },
            )
            return self._legacy_task_execution_snapshot(record)

    def record_legacy_task_handoff_content(
            self, execution_id, lease_token, handoff_sha256,
            handoff_size_bytes, now=None):
        """Persist verified consumer bytes without releasing the reader lease."""
        handoff_sha256 = str(handoff_sha256 or "").strip().lower()
        try:
            handoff_size_bytes = int(handoff_size_bytes)
        except (TypeError, ValueError):
            raise ValueError("handoff_size_bytes must be a non-negative integer")
        if (
                not isinstance(lease_token, str) or not lease_token
                or not re.fullmatch(r"[a-f0-9]{64}", handoff_sha256)
                or handoff_size_bytes < 0):
            raise ValueError("valid lease, SHA-256 and file size are required")
        now = now or utcnow()
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            record = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            if (
                    record is None
                    or record.task_family != "PROCESS_OUTPUT"
                    or record.state != "ACTIVE"
                    or not record.lease_token_sha256
                    or not hmac.compare_digest(
                        record.lease_token_sha256, lease_hash
                    )
                    or record.lease_expires_at is None
                    or record.lease_expires_at <= now):
                raise AttemptLeaseLost(
                    "consumer handoff content requires the current PROCESS_OUTPUT lease"
                )
            if (
                    record.handoff_sha256 is not None
                    and (
                        record.handoff_sha256 != handoff_sha256
                        or record.handoff_size_bytes != handoff_size_bytes
                    )):
                raise IdempotencyConflict(
                    "consumer execution handoff content is immutable"
                )
            record.handoff_sha256 = handoff_sha256
            record.handoff_size_bytes = handoff_size_bytes
            record.updated_at = now
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == record.job_id
                )
            ).scalar_one()
            _record_event(
                session,
                record.job_id,
                workflow.id,
                "LEGACY_TASK_CONSUMER_HANDOFF_VERIFIED",
                payload={
                    "execution_id": record.id,
                    "stage_key": record.stage_key,
                    "attempt_generation": record.attempt_generation,
                    "handoff_sha256": handoff_sha256,
                    "handoff_size_bytes": handoff_size_bytes,
                },
            )
            return self._legacy_task_execution_snapshot(record)

    def release_legacy_task_execution(
            self, execution_id, lease_token, now=None):
        """Release a verified handoff for retry after its current reader has stopped.

        This is deliberately not a terminal transition: registered parent
        consumers remain PENDING, and their source scratch stays ACTIVE. A
        worker-loss/expired-lease case must use host-local process proof rather
        than this cooperative release operation.
        """
        if not isinstance(lease_token, str) or not lease_token:
            raise ValueError("lease_token is required")
        now = now or utcnow()
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            record = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            if (
                    record is None
                    or record.state != "ACTIVE"
                    or not record.lease_token_sha256
                    or not hmac.compare_digest(
                        record.lease_token_sha256, lease_hash
                    )
                    or record.lease_expires_at is None
                    or record.lease_expires_at <= now):
                raise AttemptLeaseLost(
                    "legacy task execution lease is no longer current"
                )
            if (
                    record.task_family not in ("DOWNLOAD_INPUT", "PROCESS_OUTPUT")
                    or record.handoff_sha256 is None
                    or record.handoff_size_bytes is None):
                raise InvalidStateTransition(
                    "only an input/output execution with a verified handoff can release for retry"
                )
            record.state = "HANDED_OFF"
            record.lease_token_sha256 = None
            record.lease_expires_at = None
            record.updated_at = now
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == record.job_id
                )
            ).scalar_one()
            _record_event(
                session,
                record.job_id,
                workflow.id,
                "LEGACY_TASK_EXECUTION_LEASE_RELEASED",
                payload={
                    "execution_id": record.id,
                    "stage_key": record.stage_key,
                    "attempt_generation": record.attempt_generation,
                    "state": record.state,
                },
            )
            return self._legacy_task_execution_snapshot(record)

    def finish_legacy_task_execution(
            self, execution_id, lease_token, outcome="COMPLETE",
            error_code=None, now=None):
        """Finish a claimed task stage without exposing its raw lease token."""
        outcome = str(outcome or "").strip().upper()
        if outcome not in ("COMPLETE", "FAILED", "CANCELLED", "QUARANTINED"):
            raise ValueError("unsupported legacy task terminal outcome")
        if error_code is not None:
            error_code = str(error_code).strip().lower()
            if not re.fullmatch(r"[a-z0-9_.-]{1,128}", error_code):
                raise ValueError("error_code must be a bounded machine code")
        if not isinstance(lease_token, str) or not lease_token:
            raise ValueError("lease_token is required")
        now = now or utcnow()
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            record = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            if (
                    record is None
                    or record.state != "ACTIVE"
                    or not record.lease_token_sha256
                    or not hmac.compare_digest(
                        record.lease_token_sha256, lease_hash
                    )
                    or record.lease_expires_at is None
                    or record.lease_expires_at <= now):
                raise AttemptLeaseLost("legacy task execution lease is no longer current")
            record.state = outcome
            record.terminal_at = now
            record.last_error_code = (
                str(error_code)[:128] if error_code else None
            )
            if record.task_family == "DOWNLOAD_INPUT" and outcome != "FAILED":
                record.source_bucket = None
                record.source_object_key = None
                record.source_file_name = None
                record.source_input_type = None
            record.lease_token_sha256 = None
            record.lease_expires_at = None
            record.updated_at = now
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == record.job_id
                )
            ).scalar_one()
            _record_event(
                session,
                record.job_id,
                workflow.id,
                "LEGACY_TASK_EXECUTION_FINISHED",
                payload={
                    "execution_id": record.id,
                    "stage_key": record.stage_key,
                    "attempt_generation": record.attempt_generation,
                    "outcome": outcome,
                    "error_code": record.last_error_code,
                },
            )
            return self._legacy_task_execution_snapshot(record)


    def register_legacy_task_scratch(
            self, execution_id, lease_token, purpose, root_path,
            root_device, root_inode, child_name, worker_id, boot_id,
            process_identity, now=None):
        """Persist intended root/child ownership before creating the child directory."""
        import ntpath

        purpose = str(purpose or "").strip()
        raw_root_path = str(root_path or "")
        root_path = os.path.normpath(raw_root_path)
        child_name = str(child_name or "")
        worker_id = str(worker_id or "").strip()
        boot_id = str(boot_id or "").strip()
        process_identity = process_identity or {}
        try:
            root_device = int(root_device)
            root_inode = int(root_inode)
            process_pid = int(process_identity.get("pid"))
            process_start_ticks = int(process_identity.get("start_ticks"))
            pid_namespace_inode = int(process_identity.get("pid_namespace_inode"))
        except (TypeError, ValueError):
            raise ValueError("root and complete process identity are required")
        drive, _ = ntpath.splitdrive(child_name)
        if (
                purpose not in ("input-download", "input-analysis", "output-processing")
                or not raw_root_path or raw_root_path != root_path
                or not os.path.isabs(root_path)
                or root_device <= 0 or root_inode <= 0
                or not child_name or child_name in (".", "..")
                or drive or "/" in child_name or "\\" in child_name
                or "\x00" in child_name
                or not worker_id or len(worker_id) > 255
                or not boot_id or len(boot_id) > 64
                or min(process_pid, process_start_ticks, pid_namespace_inode) <= 0):
            raise ValueError("invalid legacy task scratch root, child or owner identity")
        if not isinstance(lease_token, str) or not lease_token:
            raise ValueError("lease_token is required")
        now = now or utcnow()
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            execution = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            if (
                    execution is None
                    or execution.state != "ACTIVE"
                    or not execution.lease_token_sha256
                    or not hmac.compare_digest(
                        execution.lease_token_sha256, lease_hash
                    )
                    or execution.lease_expires_at is None
                    or execution.lease_expires_at <= now):
                raise AttemptLeaseLost("legacy task execution lease is no longer current")
            if (
                    execution.worker_id != worker_id
                    or execution.boot_id != boot_id
                    or execution.process_pid != process_pid
                    or execution.process_start_ticks != process_start_ticks
                    or execution.pid_namespace_inode != pid_namespace_inode):
                raise InvalidStateTransition(
                    "legacy task scratch owner differs from the claimed execution identity"
                )

            existing = session.execute(
                select(WorkflowScratchOwnershipRecord).where(
                    WorkflowScratchOwnershipRecord.owner_kind == "LEGACY_TASK",
                    WorkflowScratchOwnershipRecord.owner_id == execution.id,
                    WorkflowScratchOwnershipRecord.purpose == purpose,
                    WorkflowScratchOwnershipRecord.child_name == child_name,
                ).with_for_update()
            ).scalar_one_or_none()
            if existing is not None:
                if (
                        existing.root_path != root_path
                        or existing.root_device != root_device
                        or existing.root_inode != root_inode
                        or existing.lease_identity_sha256 != lease_hash):
                    raise IdempotencyConflict(
                        "legacy task scratch child was registered with different identity"
                    )
                return existing.id

            record = WorkflowScratchOwnershipRecord(
                id=new_id(),
                owner_kind="LEGACY_TASK",
                owner_id=execution.id,
                attempt_id=None,
                stage_id=None,
                ingestion_id=None,
                legacy_task_execution_id=execution.id,
                purpose=purpose,
                root_path=root_path,
                root_device=root_device,
                root_inode=root_inode,
                child_name=child_name,
                child_device=None,
                child_inode=None,
                worker_id=worker_id,
                boot_id=boot_id,
                lease_identity_sha256=lease_hash,
                process_pid=process_pid,
                process_start_ticks=process_start_ticks,
                pid_namespace_inode=pid_namespace_inode,
                state="ALLOCATING",
                cleanup_attempts=0,
                registered_at=now,
                updated_at=now,
            )
            session.add(record)
            session.flush()
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == execution.job_id
                )
            ).scalar_one()
            _record_event(
                session,
                execution.job_id,
                workflow.id,
                "LEGACY_TASK_SCRATCH_REGISTERED",
                payload={
                    "execution_id": execution.id,
                    "record_id": record.id,
                    "purpose": purpose,
                    "child_name": child_name,
                    "root_device": root_device,
                    "root_inode": root_inode,
                },
            )
            return record.id

    def activate_legacy_task_scratch(
            self, record_id, execution_id, lease_token,
            root_device, root_inode, child_device, child_inode, now=None):
        """Commit child inode identity after no-follow creation and before payload writes."""
        try:
            root_device = int(root_device)
            root_inode = int(root_inode)
            child_device = int(child_device)
            child_inode = int(child_inode)
        except (TypeError, ValueError):
            raise ValueError("positive child device and inode are required")
        if min(root_device, root_inode, child_device, child_inode) <= 0:
            raise ValueError("positive root and child device/inode identities are required")
        if not isinstance(lease_token, str) or not lease_token:
            raise ValueError("lease_token is required")
        now = now or utcnow()
        lease_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            execution = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            record = session.execute(
                select(WorkflowScratchOwnershipRecord).where(
                    WorkflowScratchOwnershipRecord.id == str(record_id),
                    WorkflowScratchOwnershipRecord.owner_kind == "LEGACY_TASK",
                    WorkflowScratchOwnershipRecord.legacy_task_execution_id == str(execution_id),
                ).with_for_update()
            ).scalar_one_or_none()
            if (
                    execution is None or record is None
                    or execution.state != "ACTIVE"
                    or not execution.lease_token_sha256
                    or not hmac.compare_digest(execution.lease_token_sha256, lease_hash)
                    or execution.lease_expires_at is None
                    or execution.lease_expires_at <= now):
                raise AttemptLeaseLost("legacy task scratch activation lost its execution lease")
            if (
                    record.worker_id != execution.worker_id
                    or record.boot_id != execution.boot_id
                    or record.process_pid != execution.process_pid
                    or record.process_start_ticks != execution.process_start_ticks
                    or record.pid_namespace_inode != execution.pid_namespace_inode
                    or not hmac.compare_digest(record.lease_identity_sha256, lease_hash)):
                raise InvalidStateTransition(
                    "legacy task scratch activation identity does not match its execution"
                )
            quarantine_reason = None
            if (
                    record.root_device != root_device
                    or record.root_inode != root_inode):
                quarantine_reason = "root_identity_mismatch"
            elif record.state == "ACTIVE":
                if (
                        record.child_device == child_device
                        and record.child_inode == child_inode):
                    return "ACTIVE"
                quarantine_reason = "child_identity_mismatch"
            if quarantine_reason:
                record.state = "QUARANTINED"
                record.last_error_code = quarantine_reason
                record.updated_at = now
                execution.state = "QUARANTINED"
                execution.terminal_at = now
                execution.last_error_code = quarantine_reason
                execution.lease_token_sha256 = None
                execution.lease_expires_at = None
                execution.updated_at = now
                if execution.task_family == "DOWNLOAD_INPUT":
                    pending_consumer = session.execute(
                        select(LegacyTaskConsumerRecord.id).where(
                            LegacyTaskConsumerRecord.execution_id == execution.id,
                            LegacyTaskConsumerRecord.state == "PENDING",
                        ).limit(1)
                    ).scalar_one_or_none()
                    if pending_consumer is None:
                        execution.source_bucket = None
                        execution.source_object_key = None
                        execution.source_file_name = None
                        execution.source_input_type = None
                workflow = session.execute(
                    select(WorkflowRecord).where(
                        WorkflowRecord.job_id == execution.job_id
                    )
                ).scalar_one()
                _record_event(
                    session,
                    execution.job_id,
                    workflow.id,
                    "LEGACY_TASK_SCRATCH_QUARANTINED",
                    payload={
                        "execution_id": execution.id,
                        "record_id": record.id,
                        "reason": quarantine_reason,
                    },
                )
                return record.state
            if record.state != "ALLOCATING":
                raise InvalidStateTransition(
                    "legacy task scratch cannot activate from {}".format(record.state)
                )
            record.child_device = child_device
            record.child_inode = child_inode
            record.state = "ACTIVE"
            record.updated_at = now
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == execution.job_id
                )
            ).scalar_one()
            _record_event(
                session,
                execution.job_id,
                workflow.id,
                "LEGACY_TASK_SCRATCH_ACTIVATED",
                payload={
                    "execution_id": execution.id,
                    "record_id": record.id,
                    "child_device": child_device,
                    "child_inode": child_inode,
                },
            )
            return record.state

    def mark_legacy_task_scratch_cleanup_pending(self, execution_id, now=None):
        """Make scratch eligible for the future host-local reaper only after terminal execution."""
        now = now or utcnow()
        with self._session.begin() as session:
            execution = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == str(execution_id)
                ).with_for_update()
            ).scalar_one_or_none()
            if execution is None:
                raise InvalidStateTransition("legacy task execution does not exist")
            if execution.state not in (
                    "COMPLETE", "FAILED", "CANCELLED", "QUARANTINED"):
                raise InvalidStateTransition(
                    "legacy task scratch cannot be queued before terminal execution"
                )
            records = session.execute(
                select(WorkflowScratchOwnershipRecord).where(
                    WorkflowScratchOwnershipRecord.owner_kind == "LEGACY_TASK",
                    WorkflowScratchOwnershipRecord.legacy_task_execution_id == execution.id,
                    WorkflowScratchOwnershipRecord.state.in_(("ALLOCATING", "ACTIVE")),
                ).with_for_update()
            ).scalars().all()
            for record in records:
                if record.state == "ALLOCATING":
                    record.state = "QUARANTINED"
                    record.last_error_code = "child_identity_missing"
                    record.next_retry_at = None
                else:
                    record.state = "CLEANUP_PENDING"
                    record.next_retry_at = now
                record.updated_at = now
            return len(records)


    def claim_legacy_task_scratch_cleanup(
            self, root_path, root_device, root_inode, worker_id, boot_id,
            pid_namespace_inode, limit=25, claim_ttl_seconds=600, now=None):
        """Claim only terminal LegacyTask scratch with matching host/root identity."""
        if (
            not isinstance(root_path, str)
            or not os.path.isabs(root_path)
            or os.path.normpath(root_path) != root_path
            or any(
                isinstance(value, bool) or not isinstance(value, int) or value <= 0
                for value in (root_device, root_inode, pid_namespace_inode)
            )
            or not isinstance(worker_id, str)
            or not worker_id.strip()
            or not isinstance(boot_id, str)
            or not boot_id.strip()
            or not 1 <= int(limit) <= 100
            or not 10 <= int(claim_ttl_seconds) <= 600
        ):
            raise ValueError("LegacyTask scratch reaper claim identity is invalid")

        now = now or utcnow()
        claims = []
        quarantined_count = 0
        with self._session.begin() as session:
            records = session.execute(
                select(WorkflowScratchOwnershipRecord)
                .join(
                    LegacyTaskExecutionRecord,
                    WorkflowScratchOwnershipRecord.legacy_task_execution_id
                    == LegacyTaskExecutionRecord.id,
                )
                .where(
                    WorkflowScratchOwnershipRecord.owner_kind == "LEGACY_TASK",
                    WorkflowScratchOwnershipRecord.root_path == root_path,
                    WorkflowScratchOwnershipRecord.worker_id == worker_id.strip(),
                    WorkflowScratchOwnershipRecord.state.in_(
                        ("ALLOCATING", "ACTIVE", "CLEANUP_PENDING")
                    ),
                    LegacyTaskExecutionRecord.state.in_(
                        ("COMPLETE", "FAILED", "CANCELLED", "QUARANTINED")
                    ),
                    LegacyTaskExecutionRecord.lease_token_sha256.is_(None),
                    LegacyTaskExecutionRecord.lease_expires_at.is_(None),
                    or_(
                        WorkflowScratchOwnershipRecord.next_retry_at.is_(None),
                        WorkflowScratchOwnershipRecord.next_retry_at <= now,
                    ),
                    or_(
                        WorkflowScratchOwnershipRecord.claim_expires_at.is_(None),
                        WorkflowScratchOwnershipRecord.claim_expires_at <= now,
                    ),
                )
                .order_by(
                    WorkflowScratchOwnershipRecord.registered_at,
                    WorkflowScratchOwnershipRecord.updated_at,
                    WorkflowScratchOwnershipRecord.id,
                )
                .limit(int(limit))
                .with_for_update(skip_locked=True, of=LegacyTaskExecutionRecord)
            ).scalars().all()

            for candidate in records:
                execution = session.execute(
                    select(LegacyTaskExecutionRecord).where(
                        LegacyTaskExecutionRecord.id
                        == candidate.legacy_task_execution_id
                    ).with_for_update(skip_locked=True)
                    .execution_options(populate_existing=True)
                ).scalar_one_or_none()
                if execution is None:
                    continue
                record = session.execute(
                    select(WorkflowScratchOwnershipRecord).where(
                        WorkflowScratchOwnershipRecord.id == candidate.id,
                        WorkflowScratchOwnershipRecord.owner_kind == "LEGACY_TASK",
                        WorkflowScratchOwnershipRecord.legacy_task_execution_id
                        == execution.id,
                    ).with_for_update(skip_locked=True)
                    .execution_options(populate_existing=True)
                ).scalar_one_or_none()
                if record is None:
                    continue
                if (
                    execution.state not in (
                        "COMPLETE", "FAILED", "CANCELLED", "QUARANTINED"
                    )
                    or execution.lease_token_sha256 is not None
                    or execution.lease_expires_at is not None
                    or record.state not in ("ALLOCATING", "ACTIVE", "CLEANUP_PENDING")
                    or (
                        record.next_retry_at is not None
                        and record.next_retry_at > now
                    )
                    or (
                        record.claim_expires_at is not None
                        and record.claim_expires_at > now
                    )
                ):
                    continue

                def quarantine(code):
                    nonlocal quarantined_count
                    record.state = "QUARANTINED"
                    record.last_error_code = code
                    record.claim_token_sha256 = None
                    record.claim_expires_at = None
                    record.next_retry_at = None
                    record.updated_at = now
                    quarantined_count += 1
                    workflow = session.execute(
                        select(WorkflowRecord).where(
                            WorkflowRecord.job_id == execution.job_id
                        )
                    ).scalar_one_or_none()
                    if workflow is not None:
                        _record_event(
                            session,
                            execution.job_id,
                            workflow.id,
                            "LEGACY_TASK_SCRATCH_QUARANTINED",
                            payload={
                                "execution_id": execution.id,
                                "purpose": record.purpose,
                                "worker_id": record.worker_id,
                                "boot_id": record.boot_id,
                                "reason": code,
                            },
                        )

                if (
                    record.owner_id != execution.id
                    or record.root_path != root_path
                    or record.root_device != root_device
                    or record.root_inode != root_inode
                ):
                    quarantine("root_or_owner_identity_mismatch")
                    continue
                if record.worker_id != worker_id.strip() or record.boot_id != boot_id:
                    quarantine("worker_or_boot_identity_mismatch")
                    continue
                if (
                    record.process_pid is None
                    or record.process_start_ticks is None
                    or record.pid_namespace_inode is None
                ):
                    quarantine("process_identity_missing")
                    continue
                if record.pid_namespace_inode != pid_namespace_inode:
                    quarantine("pid_namespace_identity_mismatch")
                    continue
                if record.state in ("ACTIVE", "CLEANUP_PENDING") and (
                    record.child_device is None or record.child_inode is None
                ):
                    quarantine("child_identity_missing")
                    continue

                claim_token = secrets.token_urlsafe(32)
                record.claim_token_sha256 = hashlib.sha256(
                    claim_token.encode("utf-8")
                ).hexdigest()
                record.claim_expires_at = now + timedelta(
                    seconds=int(claim_ttl_seconds)
                )
                record.updated_at = now
                workflow = session.execute(
                    select(WorkflowRecord).where(
                        WorkflowRecord.job_id == execution.job_id
                    )
                ).scalar_one_or_none()
                if workflow is not None:
                    _record_event(
                        session,
                        execution.job_id,
                        workflow.id,
                        "LEGACY_TASK_SCRATCH_REAPER_CLAIMED",
                        payload={
                            "execution_id": execution.id,
                            "purpose": record.purpose,
                            "worker_id": record.worker_id,
                            "boot_id": record.boot_id,
                            "cleanup_attempts": record.cleanup_attempts,
                        },
                    )
                claims.append({
                    "record_id": record.id,
                    "execution_id": execution.id,
                    "owner_state": execution.state,
                    "purpose": record.purpose,
                    "root_path": record.root_path,
                    "root_device": record.root_device,
                    "root_inode": record.root_inode,
                    "child_name": record.child_name,
                    "child_device": record.child_device,
                    "child_inode": record.child_inode,
                    "worker_id": record.worker_id,
                    "boot_id": record.boot_id,
                    "process_pid": record.process_pid,
                    "process_start_ticks": record.process_start_ticks,
                    "pid_namespace_inode": record.pid_namespace_inode,
                    "state": record.state,
                    "claim_token": claim_token,
                })
        return {"claims": claims, "quarantined": quarantined_count}

    def release_legacy_task_scratch_cleanup_claim(
            self, record_id, execution_id, claim_token,
            retry_delay_seconds=30, now=None):
        """Release a live-owner claim without consuming a cleanup attempt."""
        if (
            not isinstance(claim_token, str)
            or len(claim_token) < 32
            or not 1 <= int(retry_delay_seconds) <= 3600
        ):
            raise ValueError("LegacyTask scratch cleanup release is invalid")
        now = now or utcnow()
        claim_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            execution = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == execution_id
                ).with_for_update()
            ).scalar_one_or_none()
            if execution is None:
                return False
            record = session.execute(
                select(WorkflowScratchOwnershipRecord).where(
                    WorkflowScratchOwnershipRecord.id == record_id,
                    WorkflowScratchOwnershipRecord.owner_kind == "LEGACY_TASK",
                    WorkflowScratchOwnershipRecord.legacy_task_execution_id
                    == execution.id,
                ).with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if record is None:
                return False
            expiry = record.claim_expires_at
            if expiry is not None and (
                expiry.tzinfo is None or expiry.utcoffset() is None
            ):
                expiry = expiry.replace(tzinfo=timezone.utc)
            if (
                execution.state not in (
                    "COMPLETE", "FAILED", "CANCELLED", "QUARANTINED"
                )
                or execution.lease_token_sha256 is not None
                or execution.lease_expires_at is not None
                or record.claim_token_sha256 is None
                or not hmac.compare_digest(record.claim_token_sha256, claim_hash)
                or expiry is None
                or expiry <= now
            ):
                raise InvalidStateTransition(
                    "LegacyTask scratch cleanup claim is fenced or expired"
                )
            record.claim_token_sha256 = None
            record.claim_expires_at = None
            record.next_retry_at = now + timedelta(seconds=int(retry_delay_seconds))
            record.updated_at = now
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == execution.job_id
                )
            ).scalar_one_or_none()
            if workflow is not None:
                _record_event(
                    session,
                    execution.job_id,
                    workflow.id,
                    "LEGACY_TASK_SCRATCH_REAPER_DEFERRED",
                    payload={
                        "execution_id": execution.id,
                        "purpose": record.purpose,
                        "worker_id": record.worker_id,
                        "boot_id": record.boot_id,
                        "reason": "owner_process_still_live",
                    },
                )
            return record.state

    def complete_legacy_task_scratch_cleanup(
            self, record_id, execution_id, claim_token, outcome, reason=None,
            retry_delay_seconds=30, max_attempts=3, now=None):
        """Complete, quarantine, or bounded-retry one claimed LegacyTask scratch cleanup."""
        if outcome not in ("CLEANED", "MISSING", "QUARANTINED", "RETRY"):
            raise ValueError("LegacyTask scratch reaper outcome is invalid")
        if (
            not isinstance(claim_token, str)
            or len(claim_token) < 32
            or not 1 <= int(max_attempts) <= 10
            or not 1 <= int(retry_delay_seconds) <= 3600
        ):
            raise ValueError("LegacyTask scratch cleanup completion is invalid")

        now = now or utcnow()
        claim_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            execution = session.execute(
                select(LegacyTaskExecutionRecord).where(
                    LegacyTaskExecutionRecord.id == execution_id
                ).with_for_update()
            ).scalar_one_or_none()
            if execution is None:
                return False
            record = session.execute(
                select(WorkflowScratchOwnershipRecord).where(
                    WorkflowScratchOwnershipRecord.id == record_id,
                    WorkflowScratchOwnershipRecord.owner_kind == "LEGACY_TASK",
                    WorkflowScratchOwnershipRecord.legacy_task_execution_id
                    == execution.id,
                ).with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if record is None:
                return False
            expiry = record.claim_expires_at
            if expiry is not None and (
                expiry.tzinfo is None or expiry.utcoffset() is None
            ):
                expiry = expiry.replace(tzinfo=timezone.utc)
            if (
                execution.state not in (
                    "COMPLETE", "FAILED", "CANCELLED", "QUARANTINED"
                )
                or execution.lease_token_sha256 is not None
                or execution.lease_expires_at is not None
                or record.claim_token_sha256 is None
                or not hmac.compare_digest(record.claim_token_sha256, claim_hash)
                or expiry is None
                or expiry <= now
            ):
                raise InvalidStateTransition(
                    "LegacyTask scratch cleanup claim is fenced or expired"
                )

            safe_reason = re.sub(
                r"[^A-Za-z0-9_.-]", "_", str(reason or outcome.lower())
            )[:128]
            if outcome in ("CLEANED", "MISSING"):
                record.state = outcome
                record.cleanup_completed_at = now
                record.last_error_code = None if outcome == "CLEANED" else safe_reason
                record.next_retry_at = None
            elif outcome == "QUARANTINED":
                record.state = "QUARANTINED"
                record.last_error_code = safe_reason
                record.next_retry_at = None
            else:
                record.cleanup_attempts += 1
                record.last_error_code = safe_reason
                if record.cleanup_attempts >= int(max_attempts):
                    record.state = "QUARANTINED"
                    record.last_error_code = "cleanup_retry_exhausted"
                    record.next_retry_at = None
                else:
                    record.state = (
                        "ALLOCATING"
                        if record.state == "ALLOCATING"
                        else "CLEANUP_PENDING"
                    )
                    record.next_retry_at = now + timedelta(
                        seconds=int(retry_delay_seconds)
                    )

            if outcome in ("CLEANED", "MISSING"):
                if record.accounting_status == "AVAILABLE":
                    record.current_allocated_bytes = 0
                    record.accounting_sampled_at = now
            elif record.accounting_interval_ms is not None:
                record.current_allocated_bytes = None
                record.accounting_status = "UNAVAILABLE"
                record.accounting_error_code = (
                    "cleanup_retry_exhausted"
                    if record.state == "QUARANTINED" and outcome == "RETRY"
                    else safe_reason
                )
                record.accounting_sampled_at = now

            record.claim_token_sha256 = None
            record.claim_expires_at = None
            record.updated_at = now
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == execution.job_id
                )
            ).scalar_one_or_none()
            if workflow is not None:
                _record_event(
                    session,
                    execution.job_id,
                    workflow.id,
                    "LEGACY_TASK_SCRATCH_REAPER_" + record.state,
                    payload={
                        "execution_id": execution.id,
                        "purpose": record.purpose,
                        "worker_id": record.worker_id,
                        "boot_id": record.boot_id,
                        "cleanup_attempts": record.cleanup_attempts,
                        "reason": record.last_error_code,
                    },
                )
            return record.state

    def claim_ingestion_scratch_cleanup(
            self, root_path, root_device, root_inode, worker_id, boot_id,
            pid_namespace_inode, limit=25, claim_ttl_seconds=600, now=None):
        """Claim only terminal Ingestion scratch with matching host/root identity.

        Process liveness is checked by the host-local reaper after this fenced
        claim. A live owner releases the claim without consuming a cleanup
        attempt; unknown or foreign identity is quarantined before deletion.
        """
        from .incremental_ingestion import IngestionSessionRecord

        if (
            not isinstance(root_path, str)
            or not os.path.isabs(root_path)
            or os.path.normpath(root_path) != root_path
            or any(
                isinstance(value, bool) or not isinstance(value, int) or value <= 0
                for value in (root_device, root_inode, pid_namespace_inode)
            )
            or not isinstance(worker_id, str)
            or not worker_id.strip()
            or not isinstance(boot_id, str)
            or not boot_id.strip()
            or not 1 <= int(limit) <= 100
            or not 10 <= int(claim_ttl_seconds) <= 600
        ):
            raise ValueError("Ingestion scratch reaper claim identity is invalid")

        now = now or utcnow()
        claims = []
        quarantined_count = 0
        with self._session.begin() as session:
            records = session.execute(
                select(WorkflowScratchOwnershipRecord)
                .join(
                    IngestionSessionRecord,
                    WorkflowScratchOwnershipRecord.ingestion_id
                    == IngestionSessionRecord.id,
                )
                .where(
                    WorkflowScratchOwnershipRecord.owner_kind == "INGESTION",
                    WorkflowScratchOwnershipRecord.root_path == root_path,
                    WorkflowScratchOwnershipRecord.state.in_(
                        ("ALLOCATING", "ACTIVE", "CLEANUP_PENDING")
                    ),
                    IngestionSessionRecord.state.in_(
                        ("COMPLETE", "CANCELLED", "FAILED")
                    ),
                    or_(
                        IngestionSessionRecord.finalization_lease_expires_at.is_(None),
                        IngestionSessionRecord.finalization_lease_expires_at <= now,
                    ),
                    or_(
                        WorkflowScratchOwnershipRecord.next_retry_at.is_(None),
                        WorkflowScratchOwnershipRecord.next_retry_at <= now,
                    ),
                    or_(
                        WorkflowScratchOwnershipRecord.claim_expires_at.is_(None),
                        WorkflowScratchOwnershipRecord.claim_expires_at <= now,
                    ),
                )
                .order_by(
                    WorkflowScratchOwnershipRecord.registered_at,
                    WorkflowScratchOwnershipRecord.updated_at,
                    WorkflowScratchOwnershipRecord.id,
                )
                .limit(int(limit))
                .with_for_update(skip_locked=True, of=IngestionSessionRecord)
            ).scalars().all()

            for candidate in records:
                owner = session.execute(
                    select(IngestionSessionRecord).where(
                        IngestionSessionRecord.id == candidate.ingestion_id
                    ).with_for_update(skip_locked=True)
                    .execution_options(populate_existing=True)
                ).scalar_one_or_none()
                if owner is None:
                    continue
                record = session.execute(
                    select(WorkflowScratchOwnershipRecord).where(
                        WorkflowScratchOwnershipRecord.id == candidate.id,
                        WorkflowScratchOwnershipRecord.owner_kind == "INGESTION",
                        WorkflowScratchOwnershipRecord.ingestion_id == owner.id,
                    ).with_for_update(skip_locked=True)
                    .execution_options(populate_existing=True)
                ).scalar_one_or_none()
                if record is None:
                    continue
                if (
                    owner.state not in ("COMPLETE", "CANCELLED", "FAILED")
                    or (
                        owner.finalization_lease_expires_at is not None
                        and (
                            owner.finalization_lease_expires_at.replace(tzinfo=timezone.utc)
                            if owner.finalization_lease_expires_at.tzinfo is None
                            else owner.finalization_lease_expires_at
                        ) > now
                    )
                    or record.state not in ("ALLOCATING", "ACTIVE", "CLEANUP_PENDING")
                    or (
                        record.next_retry_at is not None
                        and record.next_retry_at > now
                    )
                    or (
                        record.claim_expires_at is not None
                        and record.claim_expires_at > now
                    )
                ):
                    continue

                def quarantine(code):
                    nonlocal quarantined_count
                    record.state = "QUARANTINED"
                    record.last_error_code = code
                    record.claim_token_sha256 = None
                    record.claim_expires_at = None
                    record.next_retry_at = None
                    record.updated_at = now
                    owner.cleanup_pending = True
                    quarantined_count += 1
                    workflow = session.execute(
                        select(WorkflowRecord).where(
                            WorkflowRecord.job_id == owner.job_id
                        )
                    ).scalar_one_or_none()
                    if workflow is not None:
                        _record_event(
                            session,
                            owner.job_id,
                            workflow.id,
                            "INGESTION_SCRATCH_QUARANTINED",
                            payload={
                                "ingestion_id": owner.id,
                                "purpose": record.purpose,
                                "worker_id": record.worker_id,
                                "boot_id": record.boot_id,
                                "reason": code,
                            },
                        )

                if (
                    record.root_path != root_path
                    or record.root_device != root_device
                    or record.root_inode != root_inode
                ):
                    quarantine("root_identity_mismatch")
                    continue
                if record.worker_id != worker_id.strip() or record.boot_id != boot_id:
                    quarantine("worker_or_boot_identity_mismatch")
                    continue
                if (
                    record.process_pid is None
                    or record.process_start_ticks is None
                    or record.pid_namespace_inode is None
                ):
                    quarantine("process_identity_missing")
                    continue
                if record.pid_namespace_inode != pid_namespace_inode:
                    quarantine("pid_namespace_identity_mismatch")
                    continue
                if record.state in ("ACTIVE", "CLEANUP_PENDING") and (
                    record.child_device is None or record.child_inode is None
                ):
                    quarantine("child_identity_missing")
                    continue

                owner.cleanup_pending = True
                claim_token = secrets.token_urlsafe(32)
                record.claim_token_sha256 = hashlib.sha256(
                    claim_token.encode("utf-8")
                ).hexdigest()
                record.claim_expires_at = now + timedelta(
                    seconds=int(claim_ttl_seconds)
                )
                record.updated_at = now
                workflow = session.execute(
                    select(WorkflowRecord).where(
                        WorkflowRecord.job_id == owner.job_id
                    )
                ).scalar_one_or_none()
                if workflow is not None:
                    _record_event(
                        session,
                        owner.job_id,
                        workflow.id,
                        "INGESTION_SCRATCH_REAPER_CLAIMED",
                        payload={
                            "ingestion_id": owner.id,
                            "purpose": record.purpose,
                            "worker_id": record.worker_id,
                            "boot_id": record.boot_id,
                            "cleanup_attempts": record.cleanup_attempts,
                        },
                    )
                claims.append({
                    "record_id": record.id,
                    "ingestion_id": owner.id,
                    "owner_state": owner.state,
                    "purpose": record.purpose,
                    "root_path": record.root_path,
                    "root_device": record.root_device,
                    "root_inode": record.root_inode,
                    "child_name": record.child_name,
                    "child_device": record.child_device,
                    "child_inode": record.child_inode,
                    "worker_id": record.worker_id,
                    "boot_id": record.boot_id,
                    "process_pid": record.process_pid,
                    "process_start_ticks": record.process_start_ticks,
                    "pid_namespace_inode": record.pid_namespace_inode,
                    "state": record.state,
                    "claim_token": claim_token,
                })
        return {"claims": claims, "quarantined": quarantined_count}

    def release_ingestion_scratch_cleanup_claim(
            self, record_id, ingestion_id, claim_token,
            retry_delay_seconds=30, now=None):
        """Release a live-owner claim without consuming a cleanup attempt."""
        from .incremental_ingestion import IngestionSessionRecord

        if (
            not isinstance(claim_token, str)
            or len(claim_token) < 32
            or not 1 <= int(retry_delay_seconds) <= 3600
        ):
            raise ValueError("Ingestion scratch cleanup release is invalid")
        now = now or utcnow()
        claim_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            owner = session.execute(
                select(IngestionSessionRecord).where(
                    IngestionSessionRecord.id == ingestion_id
                ).with_for_update()
            ).scalar_one_or_none()
            if owner is None:
                return False
            record = session.execute(
                select(WorkflowScratchOwnershipRecord).where(
                    WorkflowScratchOwnershipRecord.id == record_id,
                    WorkflowScratchOwnershipRecord.owner_kind == "INGESTION",
                    WorkflowScratchOwnershipRecord.ingestion_id == owner.id,
                ).with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if record is None:
                return False
            expiry = record.claim_expires_at
            if expiry is not None and (expiry.tzinfo is None or expiry.utcoffset() is None):
                expiry = expiry.replace(tzinfo=timezone.utc)
            lease_expiry = owner.finalization_lease_expires_at
            if lease_expiry is not None and (
                lease_expiry.tzinfo is None or lease_expiry.utcoffset() is None
            ):
                lease_expiry = lease_expiry.replace(tzinfo=timezone.utc)
            if (
                owner.state not in ("COMPLETE", "CANCELLED", "FAILED")
                or (lease_expiry is not None and lease_expiry > now)
                or record.claim_token_sha256 is None
                or not hmac.compare_digest(record.claim_token_sha256, claim_hash)
                or expiry is None
                or expiry <= now
            ):
                raise InvalidStateTransition(
                    "Ingestion scratch cleanup claim is fenced or expired"
                )
            record.claim_token_sha256 = None
            record.claim_expires_at = None
            record.next_retry_at = now + timedelta(seconds=int(retry_delay_seconds))
            record.updated_at = now
            owner.cleanup_pending = True
            workflow = session.execute(
                select(WorkflowRecord).where(WorkflowRecord.job_id == owner.job_id)
            ).scalar_one_or_none()
            if workflow is not None:
                _record_event(
                    session,
                    owner.job_id,
                    workflow.id,
                    "INGESTION_SCRATCH_REAPER_DEFERRED",
                    payload={
                        "ingestion_id": owner.id,
                        "purpose": record.purpose,
                        "worker_id": record.worker_id,
                        "boot_id": record.boot_id,
                        "reason": "owner_process_still_live",
                    },
                )
            return record.state

    def complete_ingestion_scratch_cleanup(
            self, record_id, ingestion_id, claim_token, outcome, reason=None,
            retry_delay_seconds=30, max_attempts=3, now=None):
        """Complete, quarantine, or bounded-retry one claimed Ingestion scratch cleanup."""
        from .incremental_ingestion import IngestionSessionRecord

        if outcome not in ("CLEANED", "MISSING", "QUARANTINED", "RETRY"):
            raise ValueError("Ingestion scratch reaper outcome is invalid")
        if (
            not isinstance(claim_token, str)
            or len(claim_token) < 32
            or not 1 <= int(max_attempts) <= 10
            or not 1 <= int(retry_delay_seconds) <= 3600
        ):
            raise ValueError("Ingestion scratch cleanup completion is invalid")

        now = now or utcnow()
        claim_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            owner = session.execute(
                select(IngestionSessionRecord).where(
                    IngestionSessionRecord.id == ingestion_id
                ).with_for_update()
            ).scalar_one_or_none()
            if owner is None:
                return False
            record = session.execute(
                select(WorkflowScratchOwnershipRecord).where(
                    WorkflowScratchOwnershipRecord.id == record_id,
                    WorkflowScratchOwnershipRecord.owner_kind == "INGESTION",
                    WorkflowScratchOwnershipRecord.ingestion_id == owner.id,
                ).with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if record is None:
                return False
            expiry = record.claim_expires_at
            if expiry is not None and (expiry.tzinfo is None or expiry.utcoffset() is None):
                expiry = expiry.replace(tzinfo=timezone.utc)
            lease_expiry = owner.finalization_lease_expires_at
            if lease_expiry is not None and (
                lease_expiry.tzinfo is None or lease_expiry.utcoffset() is None
            ):
                lease_expiry = lease_expiry.replace(tzinfo=timezone.utc)
            if (
                owner.state not in ("COMPLETE", "CANCELLED", "FAILED")
                or (lease_expiry is not None and lease_expiry > now)
                or record.claim_token_sha256 is None
                or not hmac.compare_digest(record.claim_token_sha256, claim_hash)
                or expiry is None
                or expiry <= now
            ):
                raise InvalidStateTransition(
                    "Ingestion scratch cleanup claim is fenced or expired"
                )

            safe_reason = re.sub(
                r"[^A-Za-z0-9_.-]", "_", str(reason or outcome.lower())
            )[:128]
            if outcome in ("CLEANED", "MISSING"):
                record.state = outcome
                record.cleanup_completed_at = now
                record.last_error_code = None if outcome == "CLEANED" else safe_reason
                record.next_retry_at = None
            elif outcome == "QUARANTINED":
                record.state = "QUARANTINED"
                record.last_error_code = safe_reason
                record.next_retry_at = None
            else:
                record.cleanup_attempts += 1
                record.last_error_code = safe_reason
                if record.cleanup_attempts >= int(max_attempts):
                    record.state = "QUARANTINED"
                    record.last_error_code = "cleanup_retry_exhausted"
                    record.next_retry_at = None
                else:
                    record.state = (
                        "ALLOCATING"
                        if record.state == "ALLOCATING"
                        else "CLEANUP_PENDING"
                    )
                    record.next_retry_at = now + timedelta(
                        seconds=int(retry_delay_seconds)
                    )
            record.claim_token_sha256 = None
            record.claim_expires_at = None
            record.updated_at = now
            unresolved = session.query(WorkflowScratchOwnershipRecord).filter(
                WorkflowScratchOwnershipRecord.owner_kind == "INGESTION",
                WorkflowScratchOwnershipRecord.ingestion_id == owner.id,
                WorkflowScratchOwnershipRecord.state.notin_(("CLEANED", "MISSING")),
            ).count()
            owner.cleanup_pending = unresolved > 0
            workflow = session.execute(
                select(WorkflowRecord).where(WorkflowRecord.job_id == owner.job_id)
            ).scalar_one_or_none()
            if workflow is not None:
                _record_event(
                    session,
                    owner.job_id,
                    workflow.id,
                    "INGESTION_SCRATCH_REAPER_" + record.state,
                    payload={
                        "ingestion_id": owner.id,
                        "purpose": record.purpose,
                        "worker_id": record.worker_id,
                        "boot_id": record.boot_id,
                        "cleanup_attempts": record.cleanup_attempts,
                        "reason": record.last_error_code,
                    },
                )
            return record.state

    def claim_attempt_scratch_cleanup(
            self, root_path, root_device, root_inode, worker_id, boot_id,
            limit=100, claim_ttl_seconds=60, now=None):
        """Claim only terminal Attempt scratch with matching empty-scope evidence."""
        if (
            not isinstance(root_path, str)
            or not os.path.isabs(root_path)
            or os.path.normpath(root_path) != root_path
            or any(
                isinstance(value, bool) or not isinstance(value, int) or value <= 0
                for value in (root_device, root_inode)
            )
            or not isinstance(worker_id, str)
            or not worker_id.strip()
            or not isinstance(boot_id, str)
            or not boot_id.strip()
            or not 1 <= int(limit) <= 500
            or not 10 <= int(claim_ttl_seconds) <= 600
        ):
            raise ValueError("Attempt scratch reaper claim identity is invalid")

        now = now or utcnow()
        claims = []
        quarantined_count = 0
        with self._session.begin() as session:
            # Cancellation locks Stage rows before Attempt rows. Lock only the
            # Stage rows here, then acquire Attempt and scratch locks explicitly
            # in that same order below.
            records = session.execute(
                select(WorkflowScratchOwnershipRecord)
                .join(
                    AttemptRecord,
                    WorkflowScratchOwnershipRecord.attempt_id == AttemptRecord.id,
                )
                .join(
                    StageRecord,
                    WorkflowScratchOwnershipRecord.stage_id == StageRecord.id,
                )
                .where(
                    AttemptRecord.state.in_(
                        (
                            AttemptState.SUCCEEDED.value,
                            AttemptState.RETRYABLE.value,
                            AttemptState.FAILED.value,
                            AttemptState.CANCELLED.value,
                        )
                    ),
                    AttemptRecord.finished_at.is_not(None),
                    AttemptRecord.lease_owner.is_(None),
                    AttemptRecord.lease_token_hash.is_(None),
                    AttemptRecord.lease_expires_at.is_(None),
                    AttemptRecord.heartbeat_at.is_(None),
                    ~select(AttemptScopeOwnershipRecord.id).where(
                        and_(
                            AttemptScopeOwnershipRecord.attempt_id == WorkflowScratchOwnershipRecord.attempt_id,
                            AttemptScopeOwnershipRecord.worker_id == WorkflowScratchOwnershipRecord.worker_id,
                            AttemptScopeOwnershipRecord.boot_id == WorkflowScratchOwnershipRecord.boot_id,
                            AttemptScopeOwnershipRecord.lease_identity_sha256 == WorkflowScratchOwnershipRecord.lease_identity_sha256,
                            AttemptScopeOwnershipRecord.state != "CLEANED",
                        )
                    ).exists(),
                    WorkflowScratchOwnershipRecord.owner_kind == "ATTEMPT",
                    WorkflowScratchOwnershipRecord.worker_id == worker_id,
                    WorkflowScratchOwnershipRecord.state.in_(
                        ("ALLOCATING", "ACTIVE", "CLEANUP_PENDING")
                    ),
                    or_(
                        WorkflowScratchOwnershipRecord.next_retry_at.is_(None),
                        WorkflowScratchOwnershipRecord.next_retry_at <= now,
                    ),
                    or_(
                        WorkflowScratchOwnershipRecord.claim_expires_at.is_(None),
                        WorkflowScratchOwnershipRecord.claim_expires_at <= now,
                    ),
                )
                .order_by(
                    StageRecord.ordinal,
                    StageRecord.id,
                    AttemptRecord.attempt_number,
                    AttemptRecord.id,
                    WorkflowScratchOwnershipRecord.registered_at,
                    WorkflowScratchOwnershipRecord.updated_at,
                )
                .limit(int(limit))
                .with_for_update(skip_locked=True, of=StageRecord)
            ).scalars().all()

            for candidate in records:
                attempt = session.execute(
                    select(AttemptRecord).where(
                        AttemptRecord.id == candidate.attempt_id,
                        AttemptRecord.stage_id == candidate.stage_id,
                    ).with_for_update(skip_locked=True)
                    .execution_options(populate_existing=True)
                ).scalar_one_or_none()
                if attempt is None:
                    continue
                record = session.execute(
                    select(WorkflowScratchOwnershipRecord).where(
                        WorkflowScratchOwnershipRecord.id == candidate.id,
                        WorkflowScratchOwnershipRecord.attempt_id == candidate.attempt_id,
                        WorkflowScratchOwnershipRecord.stage_id == candidate.stage_id,
                    ).with_for_update(skip_locked=True)
                    .execution_options(populate_existing=True)
                ).scalar_one_or_none()
                if record is None:
                    continue
                if record.state not in ("ALLOCATING", "ACTIVE", "CLEANUP_PENDING"):
                    continue
                if (
                    record.next_retry_at is not None
                    and record.next_retry_at > now
                ):
                    continue
                if (
                    record.claim_expires_at is not None
                    and record.claim_expires_at > now
                ):
                    continue

                def quarantine(code):
                    nonlocal quarantined_count
                    record.state = "QUARANTINED"
                    record.last_error_code = code
                    record.claim_token_sha256 = None
                    record.claim_expires_at = None
                    record.next_retry_at = None
                    record.updated_at = now
                    quarantined_count += 1
                    stage = session.get(StageRecord, record.stage_id)
                    workflow = session.get(WorkflowRecord, stage.workflow_id) if stage else None
                    if workflow is not None:
                        _record_event(
                            session, workflow.job_id, workflow.id,
                            "ATTEMPT_SCRATCH_QUARANTINED",
                            stage_id=record.stage_id,
                            attempt_id=record.attempt_id,
                            payload={
                                "purpose": record.purpose,
                                "worker_id": record.worker_id,
                                "boot_id": record.boot_id,
                                "reason": code,
                            },
                        )

                if (
                    record.root_path != root_path
                    or record.root_device != root_device
                    or record.root_inode != root_inode
                ):
                    quarantine("root_identity_mismatch")
                    continue
                if record.worker_id != worker_id or record.boot_id != boot_id:
                    quarantine("worker_or_boot_identity_mismatch")
                    continue

                if attempt.state == AttemptState.RUNNING.value:
                    continue
                if attempt.state not in {
                    AttemptState.SUCCEEDED.value,
                    AttemptState.RETRYABLE.value,
                    AttemptState.FAILED.value,
                    AttemptState.CANCELLED.value,
                }:
                    continue
                if (
                    attempt.finished_at is None
                    or attempt.lease_owner is not None
                    or attempt.lease_token_hash is not None
                    or attempt.lease_expires_at is not None
                    or attempt.heartbeat_at is not None
                ):
                    continue

                scope = session.execute(
                    select(AttemptScopeOwnershipRecord).where(
                        AttemptScopeOwnershipRecord.attempt_id == attempt.id,
                        AttemptScopeOwnershipRecord.worker_id == record.worker_id,
                        AttemptScopeOwnershipRecord.boot_id == record.boot_id,
                        AttemptScopeOwnershipRecord.lease_identity_sha256
                        == record.lease_identity_sha256,
                    )
                ).scalar_one_or_none()
                if scope is None:
                    quarantine("termination_scope_missing")
                    continue
                if scope.state != "CLEANED":
                    continue

                receipt = session.execute(
                    select(AttemptTerminationReceiptRecord).where(
                        AttemptTerminationReceiptRecord.attempt_id == attempt.id,
                        AttemptTerminationReceiptRecord.worker_id == record.worker_id,
                        AttemptTerminationReceiptRecord.boot_id == record.boot_id,
                        AttemptTerminationReceiptRecord.lease_identity_sha256
                        == record.lease_identity_sha256,
                    )
                ).scalar_one_or_none()
                if receipt is None:
                    quarantine("termination_receipt_missing")
                    continue
                if (
                    receipt.scope_id != scope.scope_id
                    or receipt.scope_device != scope.scope_device
                    or receipt.scope_inode != scope.scope_inode
                    or receipt.outcome not in {
                        "NATURAL_EXIT", "CGROUP_KILL", "SUPERVISOR_RESTART"
                    }
                ):
                    quarantine("termination_receipt_identity_mismatch")
                    continue

                if record.state in ("ACTIVE", "CLEANUP_PENDING") and (
                    record.child_device is None or record.child_inode is None
                ):
                    quarantine("child_identity_missing")
                    continue

                claim_token = secrets.token_urlsafe(32)
                record.claim_token_sha256 = hashlib.sha256(
                    claim_token.encode("utf-8")
                ).hexdigest()
                record.claim_expires_at = now + timedelta(
                    seconds=int(claim_ttl_seconds)
                )
                record.updated_at = now
                stage = session.get(StageRecord, record.stage_id)
                workflow = session.get(WorkflowRecord, stage.workflow_id) if stage else None
                if workflow is not None:
                    _record_event(
                        session, workflow.job_id, workflow.id,
                        "ATTEMPT_SCRATCH_REAPER_CLAIMED",
                        stage_id=record.stage_id,
                        attempt_id=record.attempt_id,
                        payload={
                            "purpose": record.purpose,
                            "worker_id": record.worker_id,
                            "boot_id": record.boot_id,
                            "cleanup_attempts": record.cleanup_attempts,
                        },
                    )
                claims.append({
                    "record_id": record.id,
                    "attempt_id": record.attempt_id,
                    "purpose": record.purpose,
                    "root_path": record.root_path,
                    "root_device": record.root_device,
                    "root_inode": record.root_inode,
                    "child_name": record.child_name,
                    "child_device": record.child_device,
                    "child_inode": record.child_inode,
                    "worker_id": record.worker_id,
                    "boot_id": record.boot_id,
                    "lease_identity_sha256": record.lease_identity_sha256,
                    "state": record.state,
                    "claim_token": claim_token,
                })
        return {"claims": claims, "quarantined": quarantined_count}

    def complete_attempt_scratch_cleanup(
            self, record_id, claim_token, outcome, reason=None,
            retry_delay_seconds=30, max_attempts=3, now=None):
        """Complete, quarantine, or bounded-retry one claimed scratch cleanup."""
        if outcome not in ("CLEANED", "MISSING", "QUARANTINED", "RETRY"):
            raise ValueError("Attempt scratch reaper outcome is invalid")
        if not isinstance(claim_token, str) or len(claim_token) < 32:
            raise ValueError("Attempt scratch reaper claim token is invalid")
        if not 1 <= int(max_attempts) <= 10 or not 1 <= int(retry_delay_seconds) <= 3600:
            raise ValueError("Attempt scratch reaper retry policy is invalid")

        now = now or utcnow()
        claim_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            owner = session.execute(
                select(
                    WorkflowScratchOwnershipRecord.attempt_id,
                    WorkflowScratchOwnershipRecord.stage_id,
                ).where(WorkflowScratchOwnershipRecord.id == record_id)
            ).first()
            if owner is None:
                return False
            attempt_id, stage_id = owner
            stage = session.execute(
                select(StageRecord).where(
                    StageRecord.id == stage_id
                ).with_for_update()
            ).scalar_one_or_none()
            if stage is None:
                return False
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id,
                    AttemptRecord.stage_id == stage.id,
                ).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                return False
            record = session.execute(
                select(WorkflowScratchOwnershipRecord).where(
                    WorkflowScratchOwnershipRecord.id == record_id,
                    WorkflowScratchOwnershipRecord.attempt_id == attempt.id,
                    WorkflowScratchOwnershipRecord.stage_id == stage.id,
                ).with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if record is None:
                return False
            expiry = record.claim_expires_at
            if expiry is not None and (expiry.tzinfo is None or expiry.utcoffset() is None):
                expiry = expiry.replace(tzinfo=timezone.utc)
            if (
                record.claim_token_sha256 is None
                or not hmac.compare_digest(record.claim_token_sha256, claim_hash)
                or expiry is None
                or expiry <= now
            ):
                raise InvalidStateTransition("Attempt scratch cleanup claim is fenced or expired")

            safe_reason = re.sub(
                r"[^A-Za-z0-9_.-]", "_", str(reason or outcome.lower())
            )[:128]
            if outcome in ("CLEANED", "MISSING"):
                record.state = outcome
                record.cleanup_completed_at = now
                record.last_error_code = None if outcome == "CLEANED" else safe_reason
                record.next_retry_at = None
            elif outcome == "QUARANTINED":
                record.state = "QUARANTINED"
                record.last_error_code = safe_reason
                record.next_retry_at = None
            else:
                record.cleanup_attempts += 1
                record.last_error_code = safe_reason
                if record.cleanup_attempts >= int(max_attempts):
                    record.state = "QUARANTINED"
                    record.last_error_code = "cleanup_retry_exhausted"
                    record.next_retry_at = None
                else:
                    record.state = (
                        "ALLOCATING"
                        if record.state == "ALLOCATING"
                        else "CLEANUP_PENDING"
                    )
                    record.next_retry_at = now + timedelta(
                        seconds=int(retry_delay_seconds)
                    )
            record.claim_token_sha256 = None
            record.claim_expires_at = None
            record.updated_at = now
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            if workflow is not None:
                _record_event(
                    session, workflow.job_id, workflow.id,
                    "ATTEMPT_SCRATCH_REAPER_" + record.state,
                    stage_id=record.stage_id,
                    attempt_id=record.attempt_id,
                    payload={
                        "purpose": record.purpose,
                        "worker_id": record.worker_id,
                        "boot_id": record.boot_id,
                        "cleanup_attempts": record.cleanup_attempts,
                        "reason": record.last_error_code,
                    },
                )
            return record.state

    def mark_attempt_scope_cleanup_pending(self, attempt_id, reason=None, now=None):
        """Retain durable ownership when worker-side receipt or cleanup fails."""
        now = now or utcnow()
        with self._session.begin() as session:
            stage_id = session.execute(
                select(AttemptRecord.stage_id).where(
                    AttemptRecord.id == attempt_id
                )
            ).scalar_one_or_none()
            if stage_id is None:
                return False
            stage = session.execute(
                select(StageRecord).where(
                    StageRecord.id == stage_id
                ).with_for_update()
            ).scalar_one_or_none()
            if stage is None:
                return False
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id,
                    AttemptRecord.stage_id == stage.id,
                ).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                return False
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            if workflow is None:
                return False
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == workflow.job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                return False
            reservation = session.execute(
                select(CapacityReservationRecord).where(
                    CapacityReservationRecord.attempt_id == attempt_id
                ).with_for_update()
            ).scalar_one_or_none()
            scope = session.execute(
                select(AttemptScopeOwnershipRecord).where(
                    AttemptScopeOwnershipRecord.attempt_id == attempt_id
                ).with_for_update()
            ).scalar_one_or_none()
            if scope is None or scope.state in ("CLEANED", "MISSING"):
                return False
            receipt = session.execute(
                select(AttemptTerminationReceiptRecord.id).where(
                    AttemptTerminationReceiptRecord.attempt_id == attempt_id
                )
            ).scalar_one_or_none()
            scope.state = "RECEIPT_PERSISTED" if receipt is not None else "CLEANUP_PENDING"
            scope.last_error_code = re.sub(
                r"[^A-Za-z0-9_.-]", "_", str(reason or "cleanup_pending")
            )[:128]
            scope.scan_retry_after = None
            scope.updated_at = now
            _record_event(
                session,
                workflow.job_id,
                workflow.id,
                "ATTEMPT_SCOPE_CLEANUP_PENDING",
                stage_id=stage.id,
                attempt_id=attempt.id,
                payload={
                    "reservation_id": reservation.id if reservation is not None else None,
                    "scope_id": scope.scope_id,
                    "receipt_persisted": receipt is not None,
                    "reason": scope.last_error_code,
                },
            )
            return True

    def fence_supervisor_scope_for_termination(
            self, attempt_id, worker_id, lease_identity_sha256, seal_scope):
        """Fence the exact registered scope even after Attempt lease recovery."""
        with self._session.begin() as session:
            stage_id = session.execute(
                select(AttemptRecord.stage_id).where(
                    AttemptRecord.id == attempt_id
                )
            ).scalar_one_or_none()
            if stage_id is None:
                return None
            stage = session.execute(
                select(StageRecord).where(
                    StageRecord.id == stage_id
                ).with_for_update()
            ).scalar_one_or_none()
            if stage is None:
                return None
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id,
                    AttemptRecord.stage_id == stage.id,
                ).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                return None
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            if workflow is None:
                return None
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == workflow.job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                return None
            reservation = session.execute(
                select(CapacityReservationRecord).where(
                    CapacityReservationRecord.attempt_id == attempt.id
                ).with_for_update()
            ).scalar_one_or_none()
            scope = session.execute(
                select(AttemptScopeOwnershipRecord).where(
                    AttemptScopeOwnershipRecord.attempt_id == attempt.id
                ).with_for_update()
            ).scalar_one_or_none()
            if (
                not isinstance(lease_identity_sha256, str)
                or len(lease_identity_sha256) != 64
            ):
                return False
            if scope is not None:
                if (
                    scope.state in ("CLEANED", "MISSING")
                    or scope.worker_id != worker_id
                    or not hmac.compare_digest(
                        scope.lease_identity_sha256, lease_identity_sha256
                    )
                ):
                    return False
                if reservation is not None and (
                    not reservation.termination_evidence_required
                    or reservation.state not in (
                        "RESERVED", "RECONCILE_REQUIRED", "EXPIRED"
                    )
                    or reservation.lease_owner != worker_id
                ):
                    return None
                if reservation is None and not _operation_requires_termination_evidence(
                        stage.operation, cgroup_enabled=True):
                    return None
                expiry = (
                    reservation.lease_expires_at if reservation is not None
                    else attempt.lease_expires_at
                )
                if attempt.state == AttemptState.RUNNING.value:
                    if expiry is None:
                        return None
                    if expiry.tzinfo is None or expiry.utcoffset() is None:
                        expiry = expiry.replace(tzinfo=timezone.utc)
                    if expiry > utcnow():
                        return None
                elif expiry is not None:
                    if expiry.tzinfo is None or expiry.utcoffset() is None:
                        expiry = expiry.replace(tzinfo=timezone.utc)
                    if expiry > utcnow():
                        return None
                if attempt.state not in (
                    AttemptState.RUNNING.value,
                    AttemptState.RETRYABLE.value,
                    AttemptState.SUCCEEDED.value,
                    AttemptState.FAILED.value,
                    AttemptState.CANCELLED.value,
                ):
                    return False
                if any(
                    value is not None and (
                        not hmac.compare_digest(value, scope.lease_identity_sha256)
                    )
                    for value in (
                        attempt.lease_token_hash,
                        reservation.lease_token_hash if reservation is not None else None,
                    )
                ):
                    return False
                if any(
                    value is not None and value != scope.worker_id
                    for value in (
                        attempt.lease_owner,
                        reservation.lease_owner if reservation is not None else None,
                    )
                ):
                    return False
                existing_receipt = session.execute(
                    select(AttemptTerminationReceiptRecord.id).where(
                        AttemptTerminationReceiptRecord.attempt_id == attempt.id
                    ).with_for_update()
                ).scalar_one_or_none()
                if existing_receipt is not None:
                    return None
                seal_scope()
                scope.state = "TERMINATION_PENDING"
                scope.scan_attempted_at = utcnow()
                scope.scan_retry_after = None
                scope.updated_at = utcnow()
                if reservation is not None:
                    decision = dict(reservation.decision_json or {})
                    decision["supervisor_scope_fenced_at"] = utcnow().isoformat()
                    decision["supervisor_scope_fenced_worker_id"] = worker_id
                    reservation.decision_json = decision
                    reservation.supervisor_scan_attempted_at = utcnow()
                _record_event(
                    session,
                    workflow.job_id,
                    workflow.id,
                    "ATTEMPT_SCOPE_FENCED_FOR_TERMINATION",
                    stage_id=stage.id,
                    attempt_id=attempt.id,
                    payload={
                        "worker_id": worker_id,
                        "lease_identity_sha256": scope.lease_identity_sha256,
                        "scope_id": scope.scope_id,
                        "capacity_reserved": reservation is not None,
                        "reservation_id": reservation.id if reservation is not None else None,
                    },
                )
                return scope.lease_identity_sha256

            # Backward compatibility for scopes created before ownership records
            # were introduced. New worker executions must register before spawn.
            if reservation is None:
                if (
                    not _operation_requires_termination_evidence(
                        stage.operation, cgroup_enabled=True
                    )
                    or attempt.lease_owner != worker_id
                    or attempt.lease_token_hash is None
                    or attempt.lease_expires_at is None
                ):
                    return None
                reservation_expiry = attempt.lease_expires_at
            else:
                if (
                    not reservation.termination_evidence_required
                    or reservation.state not in ("RESERVED", "RECONCILE_REQUIRED")
                    or reservation.lease_owner != worker_id
                    or reservation.lease_expires_at is None
                ):
                    return None
                reservation_expiry = reservation.lease_expires_at
            now = utcnow()
            if reservation_expiry.tzinfo is None or reservation_expiry.utcoffset() is None:
                reservation_expiry = reservation_expiry.replace(tzinfo=timezone.utc)
            if reservation_expiry > now:
                return None
            attempt_expiry = attempt.lease_expires_at
            if attempt.state == AttemptState.RUNNING.value:
                if attempt_expiry is None:
                    return None
                if attempt_expiry.tzinfo is None or attempt_expiry.utcoffset() is None:
                    attempt_expiry = attempt_expiry.replace(tzinfo=timezone.utc)
                if attempt_expiry > now:
                    return None
            reservation_lease_hash = (
                reservation.lease_token_hash if reservation is not None else None
            )
            reservation_lease_owner = (
                reservation.lease_owner if reservation is not None else None
            )
            stored_lease_hashes = [
                value for value in (
                    attempt.lease_token_hash, reservation_lease_hash
                ) if value is not None
            ]
            stored_lease_owners = [
                value for value in (
                    attempt.lease_owner, reservation_lease_owner
                ) if value is not None
            ]
            stored_lease_hash = attempt.lease_token_hash or reservation_lease_hash
            if (
                not isinstance(lease_identity_sha256, str)
                or not stored_lease_hashes
                or any(
                    not hmac.compare_digest(value, lease_identity_sha256)
                    for value in stored_lease_hashes
                )
                or not stored_lease_owners
                or any(value != worker_id for value in stored_lease_owners)
                or attempt.state not in (
                    AttemptState.RUNNING.value,
                    AttemptState.RETRYABLE.value,
                    AttemptState.SUCCEEDED.value,
                    AttemptState.FAILED.value,
                    AttemptState.CANCELLED.value,
                )
            ):
                return False
            existing_receipt = session.execute(
                select(AttemptTerminationReceiptRecord.id).where(
                    AttemptTerminationReceiptRecord.attempt_id == attempt.id
                ).with_for_update()
            ).scalar_one_or_none()
            if existing_receipt is not None:
                return None
            seal_scope()
            if reservation is not None:
                decision = dict(reservation.decision_json or {})
                decision["supervisor_scope_fenced_at"] = now.isoformat()
                decision["supervisor_scope_fenced_worker_id"] = worker_id
                reservation.decision_json = decision
                reservation.supervisor_scan_attempted_at = now
            _record_event(
                session,
                workflow.job_id,
                workflow.id,
                "ATTEMPT_SCOPE_FENCED_FOR_TERMINATION",
                stage_id=stage.id,
                attempt_id=attempt.id,
                payload={
                    "worker_id": worker_id,
                    "lease_identity_sha256": lease_identity_sha256,
                    "capacity_reserved": reservation is not None,
                    "reservation_id": reservation.id if reservation is not None else None,
                },
            )
            return stored_lease_hash

    def mark_supervisor_scope_missing(self, attempt_id, now=None):
        """Quarantine a missing host scope without relying on mutable lease rows."""
        with self._session.begin() as session:
            stage_id = session.execute(
                select(AttemptRecord.stage_id).where(
                    AttemptRecord.id == attempt_id
                )
            ).scalar_one_or_none()
            if stage_id is None:
                return False
            stage = session.execute(
                select(StageRecord).where(
                    StageRecord.id == stage_id
                ).with_for_update()
            ).scalar_one_or_none()
            if stage is None:
                return False
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id,
                    AttemptRecord.stage_id == stage.id,
                ).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                return False
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            if workflow is None:
                return False
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == workflow.job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                return False
            reservation = session.execute(
                select(CapacityReservationRecord).where(
                    CapacityReservationRecord.attempt_id == attempt_id
                ).with_for_update()
            ).scalar_one_or_none()
            scope = session.execute(
                select(AttemptScopeOwnershipRecord).where(
                    AttemptScopeOwnershipRecord.attempt_id == attempt_id
                ).with_for_update()
            ).scalar_one_or_none()
            legacy_unreserved = (
                scope is None
                and reservation is None
                and attempt.lease_owner is not None
            )
            if scope is None and not legacy_unreserved and (
                reservation is None or not reservation.termination_evidence_required
            ):
                return False
            now = now or utcnow()
            if scope is not None and scope.state == "CLEANED":
                return False
            cleanup_pending = False
            decision = {}
            if reservation is not None:
                if not reservation.termination_evidence_required:
                    return False
                lease_expiry = reservation.lease_expires_at
                if lease_expiry is None:
                    return False
                if lease_expiry.tzinfo is None or lease_expiry.utcoffset() is None:
                    lease_expiry = lease_expiry.replace(tzinfo=timezone.utc)
                if lease_expiry > now:
                    return False
                decision = dict(reservation.decision_json or {})
                cleanup_pending = (
                    reservation.state == "EXPIRED"
                    and decision.get("supervisor_scope_cleanup_pending") is True
                )
                if (
                    reservation.state not in ("RESERVED", "RECONCILE_REQUIRED")
                    and not cleanup_pending
                ):
                    return False
                if decision.get("supervisor_scope_missing"):
                    return False
                if not cleanup_pending:
                    reservation.state = "RECONCILE_REQUIRED"
                    reservation.released_at = None
                reservation.supervisor_scan_attempted_at = now
                reservation.updated_at = now
                decision["supervisor_scope_missing"] = True
                decision["supervisor_scope_missing_at"] = now.isoformat()
                reservation.decision_json = decision
            if scope is not None:
                scope.state = "MISSING"
                scope.scan_attempted_at = now
                scope.scan_retry_after = now + timedelta(seconds=60)
                scope.last_error_code = "local_cgroup_scope_not_found"
                scope.updated_at = now
            elif legacy_unreserved:
                attempt.supervisor_scan_attempted_at = now
            _record_event(
                session,
                workflow.job_id,
                workflow.id,
                "ATTEMPT_SUPERVISOR_SCOPE_MISSING",
                stage_id=stage.id,
                attempt_id=attempt.id,
                payload={
                    "reservation_id": reservation.id if reservation is not None else None,
                    "scope_id": scope.scope_id if scope is not None else None,
                    "pool_id": reservation.pool_id if reservation is not None else None,
                    "cpu_units": reservation.cpu_units if reservation is not None else None,
                    "reason": "local_cgroup_scope_not_found",
                },
            )
            return True

    def mark_supervisor_scope_cleanup_complete(self, attempt_id, now=None):
        """Mark the durable scope clean only after its exact directory is removed."""
        now = now or utcnow()
        with self._session.begin() as session:
            stage_id = session.execute(
                select(AttemptRecord.stage_id).where(
                    AttemptRecord.id == attempt_id
                )
            ).scalar_one_or_none()
            if stage_id is None:
                return False
            stage = session.execute(
                select(StageRecord).where(
                    StageRecord.id == stage_id
                ).with_for_update()
            ).scalar_one_or_none()
            if stage is None:
                return False
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id,
                    AttemptRecord.stage_id == stage.id,
                ).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                return False
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            if workflow is None:
                return False
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == workflow.job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                return False
            reservation = session.execute(
                select(CapacityReservationRecord).where(
                    CapacityReservationRecord.attempt_id == attempt_id
                ).with_for_update()
            ).scalar_one_or_none()
            scope = session.execute(
                select(AttemptScopeOwnershipRecord).where(
                    AttemptScopeOwnershipRecord.attempt_id == attempt_id
                ).with_for_update()
            ).scalar_one_or_none()
            receipt = session.execute(
                select(AttemptTerminationReceiptRecord.id).where(
                    AttemptTerminationReceiptRecord.attempt_id == attempt_id
                ).with_for_update()
            ).scalar_one_or_none()
            if receipt is None:
                return False
            if scope is None and (
                reservation is None
                or reservation.state != "EXPIRED"
                or not (reservation.decision_json or {}).get(
                    "supervisor_scope_cleanup_pending"
                )
            ):
                return False
            if scope is not None:
                if scope.state == "CLEANED":
                    return True
                scope.state = "CLEANED"
                scope.cleanup_completed_at = now
                scope.updated_at = now
                scope.last_error_code = None
                scope.scan_retry_after = None
            if reservation is not None:
                decision = dict(reservation.decision_json or {})
                if decision.get("supervisor_scope_cleanup_pending") is True:
                    decision["supervisor_scope_cleanup_pending"] = False
                    decision["supervisor_scope_cleanup_completed_at"] = now.isoformat()
                    reservation.decision_json = decision
                    reservation.updated_at = now
            _record_event(
                session,
                workflow.job_id,
                workflow.id,
                "ATTEMPT_SCOPE_CLEANUP_COMPLETED",
                stage_id=stage.id,
                attempt_id=attempt.id,
                payload={
                    "reservation_id": reservation.id if reservation is not None else None,
                    "termination_receipt_id": receipt,
                    "scope_id": scope.scope_id if scope is not None else None,
                },
            )
            return True

    def mark_supervisor_scan_failed(self, attempt_id, reason, now=None):
        """Persist a fair retry cooldown for both reserved and unreserved scopes."""
        with self._session.begin() as session:
            stage_id = session.execute(
                select(AttemptRecord.stage_id).where(
                    AttemptRecord.id == attempt_id
                )
            ).scalar_one_or_none()
            if stage_id is None:
                return False
            stage = session.execute(
                select(StageRecord).where(
                    StageRecord.id == stage_id
                ).with_for_update()
            ).scalar_one_or_none()
            if stage is None:
                return False
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id,
                    AttemptRecord.stage_id == stage.id,
                ).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                return False
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            if workflow is None:
                return False
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == workflow.job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                return False
            reservation = session.execute(
                select(CapacityReservationRecord).where(
                    CapacityReservationRecord.attempt_id == attempt_id
                ).with_for_update()
            ).scalar_one_or_none()
            scope = session.execute(
                select(AttemptScopeOwnershipRecord).where(
                    AttemptScopeOwnershipRecord.attempt_id == attempt_id
                ).with_for_update()
            ).scalar_one_or_none()
            legacy_unreserved = (
                scope is None
                and reservation is None
                and attempt.lease_owner is not None
            )
            if scope is None and not legacy_unreserved and (
                reservation is None or not reservation.termination_evidence_required
            ):
                return False
            decision = dict(reservation.decision_json or {}) if reservation else {}
            cleanup_pending = (
                reservation is not None
                and reservation.state == "EXPIRED"
                and decision.get("supervisor_scope_cleanup_pending") is True
            )
            if reservation is not None and reservation.termination_evidence_required:
                if (
                    reservation.state not in ("RESERVED", "RECONCILE_REQUIRED")
                    and not cleanup_pending
                ):
                    return False
            now = now or utcnow()
            retry_after = now + timedelta(seconds=60)
            reason = re.sub(
                r"[^A-Za-z0-9_.-]", "_", str(reason or "scan_failed")
            )[:128]
            if scope is not None and scope.state != "CLEANED":
                scope.scan_attempted_at = now
                scope.scan_retry_after = retry_after
                scope.last_error_code = reason
                scope.updated_at = now
            elif legacy_unreserved:
                attempt.supervisor_scan_attempted_at = now
            if reservation is not None and reservation.termination_evidence_required:
                existing_receipt = session.execute(
                    select(AttemptTerminationReceiptRecord.id).where(
                        AttemptTerminationReceiptRecord.attempt_id == attempt_id
                    ).with_for_update()
                ).scalar_one_or_none()
                if decision.get("supervisor_scope_missing") and existing_receipt is None:
                    return False
                if reservation.state == "RESERVED":
                    reservation.state = "RECONCILE_REQUIRED"
                    reservation.released_at = None
                reservation.supervisor_scan_attempted_at = now
                reservation.updated_at = now
                decision["supervisor_scan_last_error"] = reason
                decision["supervisor_scan_retry_after"] = retry_after.isoformat()
                reservation.decision_json = decision
            _record_event(
                session,
                workflow.job_id,
                workflow.id,
                "ATTEMPT_SUPERVISOR_SCAN_RETRY_SCHEDULED",
                stage_id=stage.id,
                attempt_id=attempt.id,
                payload={
                    "reservation_id": reservation.id if reservation is not None else None,
                    "scope_id": scope.scope_id if scope is not None else None,
                    "reason": reason,
                    "retry_after": retry_after.isoformat(),
                },
            )
            return True

    def reconcile_recorded_supervisor_termination_receipt(self, attempt_id):
        """Re-apply an already authenticated receipt when an Attempt lease expires."""
        with self._session.begin() as session:
            stage_id = session.execute(
                select(AttemptRecord.stage_id).where(
                    AttemptRecord.id == attempt_id
                )
            ).scalar_one_or_none()
            if stage_id is None:
                return None
            stage = session.execute(
                select(StageRecord).where(
                    StageRecord.id == stage_id
                ).with_for_update()
            ).scalar_one_or_none()
            if stage is None:
                return None
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id,
                    AttemptRecord.stage_id == stage.id,
                ).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                return None
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            if workflow is None:
                return None
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == workflow.job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                return None
            reservation = session.execute(
                select(CapacityReservationRecord).where(
                    CapacityReservationRecord.attempt_id == attempt.id
                ).with_for_update()
            ).scalar_one_or_none()
            receipt = session.execute(
                select(AttemptTerminationReceiptRecord).where(
                    AttemptTerminationReceiptRecord.attempt_id == attempt.id
                ).with_for_update()
            ).scalar_one_or_none()
            if receipt is None:
                return None
            if (
                receipt.job_id != workflow.job_id
                or receipt.workflow_id != workflow.id
                or receipt.stage_id != stage.id
                or receipt.lease_identity_sha256 is None
            ):
                raise InvalidStateTransition(
                    "stored termination receipt no longer matches its Attempt"
                )
            if reservation is None:
                return {
                    "found": True, "reconciled": False,
                    "reservation_state": None,
                    "receipt_sha256": receipt.receipt_sha256,
                }
            now = utcnow()
            reconciled = self._apply_supervisor_termination_receipt(
                session, attempt, reservation, receipt, now
            )
            return {
                "found": True,
                "reconciled": reconciled,
                "reservation_state": (
                    "EXPIRED" if reconciled else reservation.state
                ),
                "receipt_sha256": receipt.receipt_sha256,
            }

    def record_supervisor_termination_receipt(
            self, envelope, trusted_public_keys):
        """Verify and persist one append-only receipt for the exact Attempt lease."""
        from video_streaming.execution.termination_receipts import (
            verify_termination_receipt,
        )

        verified = verify_termination_receipt(envelope, trusted_public_keys)
        payload = verified["payload"]
        observed_at = datetime.fromisoformat(payload["observed_at"])
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise InvalidStateTransition(
                "supervisor termination receipt timestamp must be timezone-aware"
            )
        now = utcnow()
        if observed_at > now + timedelta(seconds=30):
            raise InvalidStateTransition(
                "supervisor termination receipt timestamp is in the future"
            )
        with self._session.begin() as session:
            # Match expired-Attempt recovery's global row-lock order:
            # Stage -> Attempt -> Job -> Reservation -> Receipt. In particular,
            # lock Stage before Attempt so receipt insertion cannot deadlock
            # with a recovery transaction that already owns the Stage row.
            stage = session.execute(
                select(StageRecord).where(
                    StageRecord.id == payload["stage_id"]
                ).with_for_update()
            ).scalar_one_or_none()
            if stage is None:
                raise InvalidStateTransition(
                    "termination receipt Stage was not found"
                )
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == payload["attempt_id"],
                    AttemptRecord.stage_id == stage.id,
                ).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                raise InvalidStateTransition(
                    "termination receipt Attempt was not found"
                )
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            if workflow is None:
                raise InvalidStateTransition(
                    "termination receipt Workflow was not found"
                )
            if (
                payload["job_id"] != workflow.job_id
                or payload["workflow_id"] != workflow.id
                or payload["stage_id"] != stage.id
                or attempt.stage_id != stage.id
            ):
                raise InvalidStateTransition(
                    "termination receipt does not match the Attempt workflow identity"
                )
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == workflow.job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                raise InvalidStateTransition(
                    "termination receipt Job was not found"
                )
            reservation = session.execute(
                select(CapacityReservationRecord)
                .where(CapacityReservationRecord.attempt_id == attempt.id)
                .with_for_update()
            ).scalar_one_or_none()
            scope = session.execute(
                select(AttemptScopeOwnershipRecord)
                .where(AttemptScopeOwnershipRecord.attempt_id == attempt.id)
                .with_for_update()
            ).scalar_one_or_none()
            if reservation is not None and not reservation.termination_evidence_required:
                raise InvalidStateTransition(
                    "this Attempt's operation contract does not require cgroup termination evidence"
                )
            existing = session.execute(
                select(AttemptTerminationReceiptRecord).where(
                    AttemptTerminationReceiptRecord.attempt_id == attempt.id
                ).with_for_update()
            ).scalar_one_or_none()
            started_at = attempt.started_at
            if started_at is not None and (
                    started_at.tzinfo is None or started_at.utcoffset() is None):
                started_at = started_at.replace(tzinfo=timezone.utc)
            if started_at is not None and observed_at < started_at - timedelta(seconds=30):
                raise InvalidStateTransition(
                    "termination receipt predates the Attempt start"
                )
            if existing is not None:
                if existing.receipt_sha256 == verified["receipt_sha256"]:
                    # Exact signed replay remains idempotent after recovery has
                    # cleared the Attempt and reservation lease identities.
                    reconciled = False
                    if scope is not None and scope.state != "CLEANED":
                        scope.state = "RECEIPT_PERSISTED"
                        scope.updated_at = now
                    if reservation is not None and reservation.state in (
                            "RESERVED", "RECONCILE_REQUIRED"):
                        reconciled = self._apply_supervisor_termination_receipt(
                            session, attempt, reservation, existing, now
                        )
                    return {
                        "attempt_id": attempt.id,
                        "receipt_sha256": existing.receipt_sha256,
                        "replayed": True,
                        "reservation_state": (
                            "EXPIRED" if reconciled
                            else reservation.state if reservation is not None else None
                        ),
                    }
                raise InvalidStateTransition(
                    "a different termination receipt is already recorded for this Attempt"
                )
            stored_lease_hash = (
                attempt.lease_token_hash
                or (reservation.lease_token_hash if reservation is not None else None)
                or (scope.lease_identity_sha256 if scope is not None else None)
            )
            stored_lease_owner = (
                attempt.lease_owner
                or (reservation.lease_owner if reservation is not None else None)
                or (scope.worker_id if scope is not None else None)
            )
            if scope is not None and (
                scope.worker_id != payload["worker_id"]
                or not hmac.compare_digest(
                    scope.lease_identity_sha256,
                    payload["lease_identity_sha256"],
                )
                or scope.scope_id != payload["scope_id"]
                or scope.scope_device != payload["scope_device"]
                or scope.scope_inode != payload["scope_inode"]
                or scope.boot_id != payload["boot_id"]
                or scope.state == "CLEANED"
            ):
                raise InvalidStateTransition(
                    "termination receipt does not match registered Attempt scope ownership"
                )
            if (
                stored_lease_hash is None
                or not hmac.compare_digest(
                    stored_lease_hash,
                    payload["lease_identity_sha256"],
                )
                or stored_lease_owner != payload["worker_id"]
                or (
                    attempt.lease_token_hash is None
                    and attempt.state not in (
                        AttemptState.SUCCEEDED.value,
                        AttemptState.FAILED.value,
                        AttemptState.CANCELLED.value,
                        AttemptState.RETRYABLE.value,
                    )
                )
            ):
                raise InvalidStateTransition(
                    "termination receipt lease identity does not match the Attempt"
                )
            receipt = AttemptTerminationReceiptRecord(
                id=new_id(),
                attempt_id=attempt.id,
                stage_id=stage.id,
                workflow_id=workflow.id,
                job_id=workflow.job_id,
                lease_identity_sha256=payload["lease_identity_sha256"],
                worker_id=payload["worker_id"],
                scope_id=payload["scope_id"],
                scope_device=payload["scope_device"],
                scope_inode=payload["scope_inode"],
                boot_id=payload["boot_id"],
                monotonic_ns=payload["monotonic_ns"],
                observed_at=observed_at,
                outcome=payload["outcome"],
                process_exit_codes_json=payload["process_exit_codes"],
                key_id=verified["key_id"],
                signature_sha256=verified["signature_sha256"],
                receipt_sha256=verified["receipt_sha256"],
                payload_json=payload,
                created_at=now,
            )
            session.add(receipt)
            if scope is not None:
                scope.state = "RECEIPT_PERSISTED"
                scope.updated_at = now
                scope.last_error_code = None
                scope.scan_retry_after = None
            _record_event(
                session,
                workflow.job_id,
                workflow.id,
                "TERMINATION_RECEIPT_RECORDED",
                stage_id=stage.id,
                attempt_id=attempt.id,
                payload={
                    "receipt_sha256": receipt.receipt_sha256,
                    "key_id": receipt.key_id,
                    "outcome": receipt.outcome,
                    "boot_id": receipt.boot_id,
                    "monotonic_ns": receipt.monotonic_ns,
                },
            )
            reconciled = False
            if reservation is not None:
                reconciled = self._apply_supervisor_termination_receipt(
                    session, attempt, reservation, receipt, now
                )
            return {
                "attempt_id": attempt.id,
                "receipt_sha256": receipt.receipt_sha256,
                "replayed": False,
                "reservation_state": (
                    "EXPIRED" if reconciled
                    else reservation.state if reservation is not None else None
                ),
            }

    @staticmethod
    def _mark_capacity_reservation_reconciliation_required_in_session(
            session, reservation, attempt, now, reason,
            decision_field="reconciliation_reason"):
        """Atomically quarantine a reservation and append its transition event."""
        if reservation.state != "RESERVED":
            return False
        lease_matches = (
            attempt is not None
            and attempt.lease_token_hash is not None
            and hmac.compare_digest(
                reservation.lease_token_hash, attempt.lease_token_hash
            )
            and reservation.lease_expires_at == attempt.lease_expires_at
        )
        decision = dict(reservation.decision_json or {})
        decision[decision_field] = reason
        decision["reservation_lease_matches_attempt"] = lease_matches
        reservation.decision_json = decision
        reservation.state = "RECONCILE_REQUIRED"
        reservation.released_at = None
        reservation.updated_at = now
        _record_event(
            session,
            reservation.job_id,
            reservation.workflow_id,
            "ATTEMPT_CAPACITY_RECONCILIATION_REQUIRED",
            stage_id=reservation.stage_id,
            attempt_id=reservation.attempt_id,
            payload={
                "reservation_id": reservation.id,
                "pool_id": reservation.pool_id,
                "cpu_units": reservation.cpu_units,
                "lease_identity_matches": lease_matches,
                "reason": reason,
            },
        )
        return True

    def mark_expired_capacity_reservations_for_reconciliation(self, limit=100):
        """Quarantine expired reservations without freeing their CPU capacity."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        now = utcnow()
        marked = 0
        with self._session.begin() as session:
            # Serialize with expired-Attempt recovery so a worker-loss sweep
            # cannot skip the same Stage while the recovery transaction holds
            # its lock and then leave an expired reservation unquarantined.
            if session.bind.dialect.name == "postgresql":
                session.execute(
                    text("SELECT pg_advisory_xact_lock(:lock_id)"),
                    {"lock_id": 0x56535245},
                )
            candidates = session.execute(
                select(
                    CapacityReservationRecord.id,
                    CapacityReservationRecord.job_id,
                    CapacityReservationRecord.stage_id,
                    CapacityReservationRecord.attempt_id,
                )
                .where(
                    CapacityReservationRecord.state == "RESERVED",
                    CapacityReservationRecord.lease_expires_at <= now,
                )
                .order_by(
                    CapacityReservationRecord.lease_expires_at,
                    CapacityReservationRecord.id,
                )
                .limit(limit)
            ).all()
            for reservation_id, job_id, stage_id, attempt_id in candidates:
                # Match expired-Attempt recovery's exact lock order:
                # Stage -> Attempt -> Job -> reservation. Event inserts take
                # key-share locks on these referenced rows as well.
                stage = session.execute(
                    select(StageRecord)
                    .where(StageRecord.id == stage_id)
                    .with_for_update(skip_locked=True)
                ).scalar_one_or_none()
                if stage is None:
                    continue
                attempt = session.execute(
                    select(AttemptRecord)
                    .where(AttemptRecord.id == attempt_id)
                    .with_for_update()
                ).scalar_one_or_none()
                if attempt is None:
                    continue
                job = session.execute(
                    select(JobRecord)
                    .where(JobRecord.id == job_id)
                    .with_for_update()
                ).scalar_one_or_none()
                if job is None:
                    continue
                reservation = session.execute(
                    select(CapacityReservationRecord)
                    .where(
                        CapacityReservationRecord.id == reservation_id,
                        CapacityReservationRecord.state == "RESERVED",
                        CapacityReservationRecord.lease_expires_at <= now,
                    )
                    .with_for_update(skip_locked=True)
                ).scalar_one_or_none()
                if reservation is None:
                    continue
                if self._mark_capacity_reservation_reconciliation_required_in_session(
                    session,
                    reservation,
                    attempt,
                    now,
                    "lease_expired_pending_process_reconciliation",
                    decision_field="release_reason",
                ):
                    marked += 1
        return marked

    def reconcile_capacity_reservation(
            self, attempt_id, operator_principal, termination_evidence, reason):
        """Free quarantined capacity only after operator-attested termination evidence."""
        from video_streaming.security import require_scope

        require_scope(operator_principal, "video.capacity.admin")
        if not isinstance(attempt_id, str) or not attempt_id.strip():
            raise ValueError("attempt_id is required")
        if (
                not isinstance(termination_evidence, str)
                or len(termination_evidence.strip()) < 8
                or len(termination_evidence) > 2048
                or attempt_id not in termination_evidence):
            raise ValueError(
                "termination evidence reference must be bound to the Attempt id"
            )
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("a reconciliation reason is required")
        reason = reason.strip()
        if len(reason) > 1000:
            raise ValueError("reason must contain at most 1000 characters")

        now = utcnow()
        evidence_hash = hashlib.sha256(
            termination_evidence.encode("utf-8")
        ).hexdigest()
        with self._session.begin() as session:
            # Follow the global order used by claims, receipts and recovery:
            # Stage -> Attempt -> Job -> CapacityReservation -> Receipt.
            stage_id = session.execute(
                select(AttemptRecord.stage_id).where(
                    AttemptRecord.id == attempt_id
                )
            ).scalar_one_or_none()
            if stage_id is None:
                raise InvalidStateTransition("capacity reservation Attempt is missing")
            stage = session.execute(
                select(StageRecord).where(
                    StageRecord.id == stage_id
                ).with_for_update()
            ).scalar_one_or_none()
            if stage is None:
                raise InvalidStateTransition("capacity reservation Stage is missing")
            attempt = session.execute(
                select(AttemptRecord)
                .where(
                    AttemptRecord.id == attempt_id,
                    AttemptRecord.stage_id == stage.id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if attempt is None:
                raise InvalidStateTransition("capacity reservation Attempt is missing")
            workflow = (
                session.get(WorkflowRecord, stage.workflow_id)
                if stage is not None else None
            )
            if workflow is None:
                raise InvalidStateTransition("capacity reservation Workflow is missing")
            job = session.execute(
                select(JobRecord)
                .where(JobRecord.id == workflow.job_id)
                .with_for_update()
            ).scalar_one_or_none()
            if job is None:
                raise InvalidStateTransition("capacity reservation Job is missing")
            reservation = session.execute(
                select(CapacityReservationRecord)
                .where(CapacityReservationRecord.attempt_id == attempt_id)
                .with_for_update()
            ).scalar_one_or_none()
            if reservation is None:
                raise InvalidStateTransition("capacity reservation not found")
            receipt = session.execute(
                select(AttemptTerminationReceiptRecord)
                .where(AttemptTerminationReceiptRecord.attempt_id == attempt_id)
                .with_for_update()
            ).scalar_one_or_none()
            if receipt is not None:
                raise InvalidStateTransition(
                    "an authenticated supervisor receipt must be applied by recovery"
                )
            if reservation.state != "RECONCILE_REQUIRED":
                raise InvalidStateTransition(
                    "capacity reservation is not awaiting reconciliation"
                )
            attempt_lease_expires_at = attempt.lease_expires_at
            if (
                    attempt_lease_expires_at is not None
                    and (
                        attempt_lease_expires_at.tzinfo is None
                        or attempt_lease_expires_at.utcoffset() is None
                    )):
                attempt_lease_expires_at = attempt_lease_expires_at.replace(
                    tzinfo=timezone.utc
                )
            if attempt.state == AttemptState.RUNNING.value:
                if (
                        attempt_lease_expires_at is None
                        or attempt_lease_expires_at > now):
                    raise InvalidStateTransition(
                        "running Attempt lease has not expired"
                    )
            elif attempt.lease_token_hash is not None:
                raise InvalidStateTransition(
                    "terminal Attempt still carries a live lease identity"
                )
            lease_expires_at = reservation.lease_expires_at
            if (
                    lease_expires_at.tzinfo is None
                    or lease_expires_at.utcoffset() is None):
                lease_expires_at = lease_expires_at.replace(tzinfo=timezone.utc)
            if lease_expires_at > now:
                raise InvalidStateTransition(
                    "capacity reservation lease has not expired"
                )
            reservation.state = "EXPIRED"
            reservation.released_at = now
            reservation.updated_at = now
            decision = dict(reservation.decision_json or {})
            decision.update({
                "reconciliation_reason": reason,
                "termination_evidence_sha256": evidence_hash,
                "reconciled_by_issuer": operator_principal.issuer,
                "reconciled_by_subject": operator_principal.subject,
            })
            reservation.decision_json = decision
            _record_event(
                session,
                reservation.job_id,
                reservation.workflow_id,
                "ATTEMPT_CAPACITY_RECONCILED",
                stage_id=reservation.stage_id,
                attempt_id=reservation.attempt_id,
                payload={
                    "reservation_id": reservation.id,
                    "pool_id": reservation.pool_id,
                    "cpu_units": reservation.cpu_units,
                    "termination_evidence_sha256": evidence_hash,
                    "operator_issuer": operator_principal.issuer,
                    "operator_subject": operator_principal.subject,
                    "reason": reason,
                },
            )
        return {
            "attempt_id": attempt_id,
            "state": "EXPIRED",
            "released_at": now,
            "termination_evidence_sha256": evidence_hash,
        }

    def provision_capacity_pool(
            self, pool_id, cpu_capacity_units, operator_principal, reason,
            enabled=True, pool_kind="CPU"):
        """Version and audit a CPU pool; GPU/Spot activation remains forbidden."""
        from video_streaming.security import require_scope

        require_scope(operator_principal, "video.capacity.admin")
        if not isinstance(pool_id, str) or not pool_id.strip():
            raise ValueError("pool_id must be a non-empty string")
        pool_id = pool_id.strip()
        if len(pool_id) > 128:
            raise ValueError("pool_id must contain at most 128 characters")
        if pool_kind not in ("CPU", "GPU", "SPOT"):
            raise ValueError("pool_kind must be CPU, GPU or SPOT")
        if pool_kind != "CPU" and enabled:
            raise ValueError("GPU and Spot capacity must remain disabled")
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean")
        if (
                isinstance(cpu_capacity_units, bool)
                or not isinstance(cpu_capacity_units, int)
                or not 1 <= cpu_capacity_units <= 1000000):
            raise ValueError("cpu_capacity_units must be between 1 and 1000000")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("an operator reason is required")
        reason = reason.strip()
        if len(reason) > 1000:
            raise ValueError("reason must contain at most 1000 characters")

        now = utcnow()
        with self._session.begin() as session:
            _lock_capacity_activation_gate(session, shared=False)
            enabled_cpu_pool_exists = session.query(
                CapacityPoolRecord.pool_id
            ).filter(
                CapacityPoolRecord.pool_kind == "CPU",
                CapacityPoolRecord.enabled.is_(True),
            ).first() is not None
            first_cpu_pool_activation = (
                enabled and pool_kind == "CPU" and not enabled_cpu_pool_exists
            )
            if first_cpu_pool_activation:
                unowned_nonterminal_job = session.query(JobRecord.id).filter(
                    JobRecord.owner_tenant_id.is_(None),
                    JobRecord.state.notin_((
                        JobState.CANCELLED.value,
                        JobState.FAILED.value,
                        JobState.FINISHED.value,
                    )),
                ).first()
                if unowned_nonterminal_job is not None:
                    raise InvalidStateTransition(
                        "first CPU pool activation requires ownership "
                        "reconciliation for every non-terminal unowned Job"
                    )
                legacy_nonterminal_job = session.execute(
                    select(JobRecord.id)
                    .outerjoin(
                        WorkflowRecord,
                        WorkflowRecord.job_id == JobRecord.id,
                    )
                    .where(
                        JobRecord.state.notin_((
                            JobState.CANCELLED.value,
                            JobState.FAILED.value,
                            JobState.FINISHED.value,
                        )),
                        or_(
                            WorkflowRecord.id.is_(None),
                            WorkflowRecord.execution_backend.is_(None),
                            WorkflowRecord.execution_backend != "durable_vod_v1",
                        ),
                    )
                    .limit(1)
                ).scalar_one_or_none()
                if legacy_nonterminal_job is not None:
                    raise InvalidStateTransition(
                        "first CPU pool activation requires every non-terminal legacy Job to be drained"
                    )
            pool = session.execute(
                select(CapacityPoolRecord)
                .where(CapacityPoolRecord.pool_id == pool_id)
                .with_for_update()
            ).scalar_one_or_none()
            reserved_cpu = session.execute(
                select(func.coalesce(func.sum(CapacityReservationRecord.cpu_units), 0))
                .where(
                    CapacityReservationRecord.pool_id == pool_id,
                    CapacityReservationRecord.state.in_(
                        ("RESERVED", "RECONCILE_REQUIRED")
                    ),
                )
            ).scalar_one()
            if reserved_cpu and (
                    not enabled
                    or pool_kind != "CPU"
                    or cpu_capacity_units < reserved_cpu):
                raise InvalidStateTransition(
                    "CPU pool cannot be disabled or shrunk below reserved capacity"
                )
            if enabled:
                unreserved_running_attempts = session.query(
                    AttemptRecord.id
                ).outerjoin(
                    CapacityReservationRecord,
                    CapacityReservationRecord.attempt_id == AttemptRecord.id,
                ).filter(
                    AttemptRecord.state == AttemptState.RUNNING.value,
                    or_(
                        CapacityReservationRecord.id.is_(None),
                        ~CapacityReservationRecord.state.in_(
                            ("RESERVED", "RECONCILE_REQUIRED")
                        ),
                    ),
                ).count()
                if unreserved_running_attempts:
                    raise InvalidStateTransition(
                        "CPU pool activation requires draining running Attempts "
                        "without an active capacity reservation"
                    )
            previous_cpu = None if pool is None else pool.cpu_capacity_units
            previous_enabled = None if pool is None else pool.enabled
            version = 1 if pool is None else pool.policy_version + 1
            if pool is None:
                session.add(CapacityPoolRecord(
                    pool_id=pool_id,
                    pool_kind=pool_kind,
                    cpu_capacity_units=cpu_capacity_units,
                    enabled=enabled,
                    policy_version=version,
                    created_at=now,
                    updated_at=now,
                ))
            else:
                pool.pool_kind = pool_kind
                pool.cpu_capacity_units = cpu_capacity_units
                pool.enabled = enabled
                pool.policy_version = version
                pool.updated_at = now
            session.add(CapacityPoolAuditRecord(
                id=new_id(),
                pool_id=pool_id,
                pool_kind=pool_kind,
                operator_issuer=operator_principal.issuer,
                operator_subject=operator_principal.subject,
                reason=reason,
                previous_cpu_capacity_units=previous_cpu,
                previous_enabled=previous_enabled,
                cpu_capacity_units=cpu_capacity_units,
                enabled=enabled,
                policy_version=version,
                created_at=now,
            ))
        return {
            "pool_id": pool_id,
            "pool_kind": pool_kind,
            "cpu_capacity_units": cpu_capacity_units,
            "enabled": enabled,
            "policy_version": version,
            "updated_at": now,
        }

    def provision_tenant_capacity_policy(
            self, tenant_id, max_active_attempts, max_cpu_units,
            operator_principal, reason):
        """Version and audit the tenant's active-Attempt/CPU reservation budget."""
        from video_streaming.security import require_scope

        require_scope(operator_principal, "video.capacity.admin")
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ValueError("tenant_id must be a non-empty string")
        tenant_id = tenant_id.strip()
        if len(tenant_id) > 255:
            raise ValueError("tenant_id must contain at most 255 characters")
        for value, name in (
                (max_active_attempts, "max_active_attempts"),
                (max_cpu_units, "max_cpu_units")):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("{} must be a nonnegative integer".format(name))
            if value > 2147483647:
                raise ValueError(
                    "{} must not exceed PostgreSQL INTEGER maximum 2147483647"
                    .format(name)
                )
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("an operator reason is required")
        reason = reason.strip()
        if len(reason) > 1000:
            raise ValueError("reason must contain at most 1000 characters")

        now = utcnow()
        with self._session.begin() as session:
            policy = session.execute(
                select(TenantCapacityPolicyRecord)
                .where(TenantCapacityPolicyRecord.tenant_id == tenant_id)
                .with_for_update()
            ).scalar_one_or_none()
            active_attempts, active_cpu = session.execute(
                select(
                    func.count(CapacityReservationRecord.id),
                    func.coalesce(func.sum(CapacityReservationRecord.cpu_units), 0),
                ).where(
                    CapacityReservationRecord.tenant_id == tenant_id,
                    CapacityReservationRecord.state.in_(
                        ("RESERVED", "RECONCILE_REQUIRED")
                    ),
                )
            ).one()
            if (
                    active_attempts > max_active_attempts
                    or active_cpu > max_cpu_units):
                raise InvalidStateTransition(
                    "tenant capacity policy cannot be reduced below reserved usage"
                )
            previous_attempts = (
                None if policy is None else policy.max_active_attempts
            )
            previous_cpu = None if policy is None else policy.max_cpu_units
            version = 1 if policy is None else policy.policy_version + 1
            if policy is None:
                session.add(TenantCapacityPolicyRecord(
                    tenant_id=tenant_id,
                    max_active_attempts=max_active_attempts,
                    max_cpu_units=max_cpu_units,
                    policy_version=version,
                    updated_at=now,
                ))
            else:
                policy.max_active_attempts = max_active_attempts
                policy.max_cpu_units = max_cpu_units
                policy.policy_version = version
                policy.updated_at = now
            session.add(TenantCapacityPolicyAuditRecord(
                id=new_id(),
                tenant_id=tenant_id,
                operator_issuer=operator_principal.issuer,
                operator_subject=operator_principal.subject,
                reason=reason,
                previous_max_active_attempts=previous_attempts,
                previous_max_cpu_units=previous_cpu,
                max_active_attempts=max_active_attempts,
                max_cpu_units=max_cpu_units,
                policy_version=version,
                created_at=now,
            ))
        return {
            "tenant_id": tenant_id,
            "max_active_attempts": max_active_attempts,
            "max_cpu_units": max_cpu_units,
            "policy_version": version,
            "updated_at": now,
        }

    @staticmethod
    def _validate_capacity_admin_limit(limit):
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")

    def list_capacity_pools(self, operator_principal, limit=100):
        from video_streaming.security import require_scope

        require_scope(operator_principal, "video.capacity.admin")
        self._validate_capacity_admin_limit(limit)
        with self._session() as session:
            rows = session.execute(
                select(CapacityPoolRecord)
                .order_by(CapacityPoolRecord.pool_id)
                .limit(limit)
            ).scalars().all()
        return [{
            "pool_id": row.pool_id,
            "pool_kind": row.pool_kind,
            "cpu_capacity_units": row.cpu_capacity_units,
            "enabled": row.enabled,
            "policy_version": row.policy_version,
            "updated_at": row.updated_at,
        } for row in rows]

    def list_capacity_pool_audit_events(
            self, operator_principal, pool_id=None, limit=100):
        from video_streaming.security import require_scope

        require_scope(operator_principal, "video.capacity.admin")
        self._validate_capacity_admin_limit(limit)
        statement = select(CapacityPoolAuditRecord)
        if pool_id:
            statement = statement.where(CapacityPoolAuditRecord.pool_id == pool_id)
        ordering = (
            (CapacityPoolAuditRecord.policy_version.desc(),
             CapacityPoolAuditRecord.created_at.desc(),
             CapacityPoolAuditRecord.id.desc())
            if pool_id else
            (CapacityPoolAuditRecord.created_at.desc(),
             CapacityPoolAuditRecord.id.desc())
        )
        with self._session() as session:
            rows = session.execute(
                statement.order_by(*ordering).limit(limit)
            ).scalars().all()
        return [{
            "pool_id": row.pool_id,
            "pool_kind": row.pool_kind,
            "operator_issuer": row.operator_issuer,
            "operator_subject": row.operator_subject,
            "reason": row.reason,
            "previous_cpu_capacity_units": row.previous_cpu_capacity_units,
            "previous_enabled": row.previous_enabled,
            "cpu_capacity_units": row.cpu_capacity_units,
            "enabled": row.enabled,
            "policy_version": row.policy_version,
            "created_at": row.created_at,
        } for row in rows]

    def list_tenant_capacity_policies(self, operator_principal, limit=100):
        from video_streaming.security import require_scope

        require_scope(operator_principal, "video.capacity.admin")
        self._validate_capacity_admin_limit(limit)
        with self._session() as session:
            rows = session.execute(
                select(TenantCapacityPolicyRecord)
                .order_by(TenantCapacityPolicyRecord.tenant_id)
                .limit(limit)
            ).scalars().all()
        return [{
            "tenant_id": row.tenant_id,
            "max_active_attempts": row.max_active_attempts,
            "max_cpu_units": row.max_cpu_units,
            "policy_version": row.policy_version,
            "updated_at": row.updated_at,
        } for row in rows]

    def list_tenant_capacity_policy_audit_events(
            self, operator_principal, tenant_id=None, limit=100):
        from video_streaming.security import require_scope

        require_scope(operator_principal, "video.capacity.admin")
        self._validate_capacity_admin_limit(limit)
        statement = select(TenantCapacityPolicyAuditRecord)
        if tenant_id:
            statement = statement.where(
                TenantCapacityPolicyAuditRecord.tenant_id == tenant_id
            )
        ordering = (
            (TenantCapacityPolicyAuditRecord.policy_version.desc(),
             TenantCapacityPolicyAuditRecord.created_at.desc(),
             TenantCapacityPolicyAuditRecord.id.desc())
            if tenant_id else
            (TenantCapacityPolicyAuditRecord.created_at.desc(),
             TenantCapacityPolicyAuditRecord.id.desc())
        )
        with self._session() as session:
            rows = session.execute(
                statement.order_by(*ordering).limit(limit)
            ).scalars().all()
        return [{
            "tenant_id": row.tenant_id,
            "operator_issuer": row.operator_issuer,
            "operator_subject": row.operator_subject,
            "reason": row.reason,
            "previous_max_active_attempts": row.previous_max_active_attempts,
            "previous_max_cpu_units": row.previous_max_cpu_units,
            "max_active_attempts": row.max_active_attempts,
            "max_cpu_units": row.max_cpu_units,
            "policy_version": row.policy_version,
            "created_at": row.created_at,
        } for row in rows]

    def list_capacity_reservations_requiring_reconciliation(
            self, operator_principal, limit=100):
        from video_streaming.security import require_scope

        require_scope(operator_principal, "video.capacity.admin")
        self._validate_capacity_admin_limit(limit)
        with self._session() as session:
            rows = session.execute(
                select(CapacityReservationRecord)
                .where(CapacityReservationRecord.state == "RECONCILE_REQUIRED")
                .order_by(
                    CapacityReservationRecord.lease_expires_at,
                    CapacityReservationRecord.id,
                )
                .limit(limit)
            ).scalars().all()
        # Never expose lease-token hashes or raw termination evidence.
        return [{
            "job_id": row.job_id,
            "workflow_id": row.workflow_id,
            "stage_id": row.stage_id,
            "attempt_id": row.attempt_id,
            "tenant_id": row.tenant_id,
            "pool_id": row.pool_id,
            "cpu_units": row.cpu_units,
            "lease_owner": row.lease_owner,
            "lease_expires_at": row.lease_expires_at,
            "state": row.state,
        } for row in rows]

    @staticmethod
    def _canonical_project_content(content):
        """Return a detached JSON value and its deterministic SHA-256 digest."""
        if not isinstance(content, dict):
            raise ValueError("project revision content must be a JSON object")

        def validate_string_keys(value):
            if isinstance(value, dict):
                for key, nested in value.items():
                    if not isinstance(key, str):
                        raise ValueError("project revision object keys must be strings")
                    validate_string_keys(nested)
            elif isinstance(value, list):
                for nested in value:
                    validate_string_keys(nested)

        validate_string_keys(content)
        try:
            canonical = json.dumps(
                content, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            )
            detached = json.loads(canonical)
        except (TypeError, ValueError) as exc:
            raise ValueError("project revision content must be finite JSON data") from exc
        return detached, hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def create_creative_project(self, name, principal, project_id=None):
        """Create a tenant-owned project from a verified authenticated principal."""
        from video_streaming.security import require_scope

        require_scope(principal, "video.projects:create")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("project name is required")
        name = name.strip()
        if len(name) > 255:
            raise ValueError("project name must contain at most 255 characters")
        if project_id is not None and (
                not isinstance(project_id, str)
                or not project_id.strip()
                or len(project_id) > 36):
            raise ValueError("project_id must be a non-empty opaque identifier of at most 36 characters")
        project_id = project_id or new_id()
        now = utcnow()
        with self._session.begin() as session:
            session.add(CreativeProjectRecord(
                id=project_id,
                tenant_id=principal.tenant_id,
                name=name,
                created_by_issuer=principal.issuer,
                created_by_subject=principal.subject,
                created_at=now,
                updated_at=now,
            ))
        return {
            "id": project_id, "tenant_id": principal.tenant_id,
            "name": name, "created_at": now,
        }

    def get_creative_project(self, project_id, principal):
        """Read a tenant-owned Project without revealing foreign identifiers."""
        from video_streaming.security import AuthorizationError, require_scope

        require_scope(principal, "video.projects:read")
        with self._session() as session:
            project = session.execute(
                select(CreativeProjectRecord).where(
                    CreativeProjectRecord.id == project_id,
                    CreativeProjectRecord.tenant_id == principal.tenant_id,
                )
            ).scalar_one_or_none()
            if project is None:
                raise AuthorizationError("Resource not found or access denied")
            latest_revision = session.execute(
                select(func.max(CreativeProjectRevisionRecord.revision_number))
                .where(
                    CreativeProjectRevisionRecord.project_id == project_id,
                    CreativeProjectRevisionRecord.tenant_id == principal.tenant_id,
                )
            ).scalar_one()
            return {
                "id": project.id,
                "tenant_id": project.tenant_id,
                "name": project.name,
                "created_at": project.created_at,
                "updated_at": project.updated_at,
                "latest_revision_number": latest_revision or 0,
            }

    def list_creative_projects(self, principal, limit=100):
        """Return a bounded list of Projects owned by the authenticated tenant."""
        from video_streaming.security import require_scope

        require_scope(principal, "video.projects:read")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("project limit must be between 1 and 1000")
        with self._session() as session:
            rows = session.execute(
                select(CreativeProjectRecord)
                .where(CreativeProjectRecord.tenant_id == principal.tenant_id)
                .order_by(CreativeProjectRecord.updated_at.desc(), CreativeProjectRecord.id)
                .limit(limit)
            ).scalars().all()
            return [{
                "id": row.id,
                "tenant_id": row.tenant_id,
                "name": row.name,
                "created_at": row.created_at,
                "updated_at": row.updated_at,
            } for row in rows]

    def list_creative_project_revisions(self, project_id, principal, limit=100):
        """Return a bounded revision history for one owned Project."""
        from video_streaming.security import AuthorizationError, require_scope

        require_scope(principal, "video.projects:read")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("revision limit must be between 1 and 1000")
        with self._session() as session:
            project = session.execute(
                select(CreativeProjectRecord).where(
                    CreativeProjectRecord.id == project_id,
                    CreativeProjectRecord.tenant_id == principal.tenant_id,
                )
            ).scalar_one_or_none()
            if project is None:
                raise AuthorizationError("Resource not found or access denied")
            rows = session.execute(
                select(CreativeProjectRevisionRecord)
                .where(
                    CreativeProjectRevisionRecord.project_id == project_id,
                    CreativeProjectRevisionRecord.tenant_id == principal.tenant_id,
                )
                .order_by(CreativeProjectRevisionRecord.revision_number.desc())
                .limit(limit)
            ).scalars().all()
            return [{
                "id": row.id,
                "project_id": row.project_id,
                "tenant_id": row.tenant_id,
                "revision_number": row.revision_number,
                "content_sha256": row.content_sha256,
                "created_at": row.created_at,
            } for row in rows]

    @staticmethod
    def _parse_creative_project_revision_references(snapshot):
        if "references" not in snapshot:
            return {}
        references = snapshot["references"]
        allowed = {"scenes", "shots", "characters", "assets"}
        if not isinstance(references, dict) or set(references) - allowed:
            raise ValueError("project revision references must use typed entity lists")
        parsed = {}
        for entity_type, entity_ids in references.items():
            if not isinstance(entity_ids, list) or len(entity_ids) > 500:
                raise ValueError(
                    "project revision {} references must be a list of at most 500 IDs".format(
                        entity_type
                    )
                )
            if any(
                    not isinstance(entity_id, str)
                    or not entity_id.strip()
                    or len(entity_id) > 36
                    for entity_id in entity_ids):
                raise ValueError(
                    "project revision {} references contain an invalid ID".format(
                        entity_type
                    )
                )
            if len(set(entity_ids)) != len(entity_ids):
                raise ValueError(
                    "project revision {} references must be unique".format(
                        entity_type
                    )
                )
            parsed[entity_type] = list(entity_ids)
        return parsed

    def create_creative_project_revision(self, project_id, content, principal):
        """Append the next immutable project snapshot for its authenticated tenant."""
        from video_streaming.security import AuthorizationError, require_scope

        require_scope(principal, "video.projects:write")
        snapshot, digest = self._canonical_project_content(content)
        references = self._parse_creative_project_revision_references(snapshot)
        revision_id = new_id()
        now = utcnow()
        with self._session.begin() as session:
            project = session.execute(
                select(CreativeProjectRecord)
                .where(
                    CreativeProjectRecord.id == project_id,
                    CreativeProjectRecord.tenant_id == principal.tenant_id,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if project is None:
                raise AuthorizationError("Resource not found or access denied")
            latest = session.execute(
                select(func.max(CreativeProjectRevisionRecord.revision_number))
                .where(
                    CreativeProjectRevisionRecord.project_id == project_id,
                    CreativeProjectRevisionRecord.tenant_id == principal.tenant_id,
                )
            ).scalar_one()
            revision_number = (latest or 0) + 1
            session.add(CreativeProjectRevisionRecord(
                id=revision_id,
                project_id=project_id,
                tenant_id=principal.tenant_id,
                revision_number=revision_number,
                content_json=snapshot,
                content_sha256=digest,
                created_by_issuer=principal.issuer,
                created_by_subject=principal.subject,
                created_at=now,
            ))

            entity_models = {
                "scenes": CreativeSceneRecord,
                "shots": CreativeShotRecord,
                "characters": CreativeCharacterRecord,
                "assets": CreativeAssetRecord,
            }
            resolved = {}
            for entity_type, entity_ids in references.items():
                model = entity_models[entity_type]
                rows = session.execute(
                    select(model).where(
                        model.id.in_(entity_ids),
                        model.project_id == project_id,
                        model.tenant_id == principal.tenant_id,
                    )
                ).scalars().all() if entity_ids else []
                if len(rows) != len(entity_ids):
                    raise AuthorizationError(
                        "Resource not found or access denied"
                    )
                resolved[entity_type] = rows

            scene_ids = set(references.get("scenes", []))
            for shot in resolved.get("shots", []):
                if shot.scene_id not in scene_ids:
                    raise AuthorizationError(
                        "Resource not found or access denied"
                    )

            reference_columns = {
                "scenes": "scene_id",
                "shots": "shot_id",
                "characters": "character_id",
                "assets": "asset_id",
            }
            for entity_type, entity_ids in references.items():
                column = reference_columns[entity_type]
                for entity_id in entity_ids:
                    session.add(CreativeProjectRevisionReferenceRecord(
                        id=new_id(),
                        revision_id=revision_id,
                        project_id=project_id,
                        tenant_id=principal.tenant_id,
                        **{column: entity_id},
                        created_at=now,
                    ))
            project.updated_at = now
        return {
            "id": revision_id, "project_id": project_id,
            "tenant_id": principal.tenant_id,
            "revision_number": revision_number,
            "content": snapshot, "content_sha256": digest,
            "created_at": now,
        }

    def get_creative_project_revision(
            self, project_id, revision_number, principal):
        """Read one exact project snapshot without revealing foreign projects."""
        from video_streaming.security import AuthorizationError, require_scope

        require_scope(principal, "video.projects:read")
        if (
                isinstance(revision_number, bool)
                or not isinstance(revision_number, int)
                or revision_number < 1):
            raise ValueError("revision_number must be a positive integer")
        with self._session() as session:
            row = session.execute(
                select(CreativeProjectRevisionRecord)
                .where(
                    CreativeProjectRevisionRecord.project_id == project_id,
                    CreativeProjectRevisionRecord.tenant_id == principal.tenant_id,
                    CreativeProjectRevisionRecord.revision_number == revision_number,
                )
            ).scalar_one_or_none()
            if row is None:
                raise AuthorizationError("Resource not found or access denied")
            return {
                "id": row.id, "project_id": row.project_id,
                "tenant_id": row.tenant_id,
                "revision_number": row.revision_number,
                "content": deepcopy(row.content_json),
                "content_sha256": row.content_sha256,
                "created_by_issuer": row.created_by_issuer,
                "created_by_subject": row.created_by_subject,
                "created_at": row.created_at,
            }

    @staticmethod
    def _validate_creative_entity_fields(name, sort_order):
        if not isinstance(name, str) or not name.strip():
            raise ValueError("creative entity name is required")
        name = name.strip()
        if len(name) > 255:
            raise ValueError("creative entity name must contain at most 255 characters")
        if (
                isinstance(sort_order, bool)
                or not isinstance(sort_order, int)
                or sort_order < 0):
            raise ValueError("sort_order must be a nonnegative integer")
        return name

    def _create_creative_project_entity(
            self, model, project_id, name, principal, sort_order=0,
            entity_id=None, extra=None):
        from video_streaming.security import AuthorizationError, require_scope

        require_scope(principal, "video.projects:write")
        name = self._validate_creative_entity_fields(name, sort_order)
        if entity_id is not None and (
                not isinstance(entity_id, str)
                or not entity_id.strip()
                or len(entity_id) > 36):
            raise ValueError("entity ID must be a non-empty opaque identifier of at most 36 characters")
        entity_id = entity_id or new_id()
        now = utcnow()
        with self._session.begin() as session:
            project = session.execute(
                select(CreativeProjectRecord).where(
                    CreativeProjectRecord.id == project_id,
                    CreativeProjectRecord.tenant_id == principal.tenant_id,
                )
            ).scalar_one_or_none()
            if project is None:
                raise AuthorizationError("Resource not found or access denied")
            values = {
                "id": entity_id,
                "project_id": project_id,
                "tenant_id": principal.tenant_id,
                "name": name,
                "sort_order": sort_order,
                "created_by_issuer": principal.issuer,
                "created_by_subject": principal.subject,
                "created_at": now,
                "updated_at": now,
            }
            values.update(extra or {})
            session.add(model(**values))
            project.updated_at = now
        return {
            "id": entity_id, "project_id": project_id,
            "tenant_id": principal.tenant_id, "name": name,
            "sort_order": sort_order, "created_at": now,
        }

    def create_creative_scene(
            self, project_id, name, principal, sort_order=0, scene_id=None):
        return self._create_creative_project_entity(
            CreativeSceneRecord, project_id, name, principal,
            sort_order=sort_order, entity_id=scene_id,
        )

    def create_creative_shot(
            self, project_id, scene_id, name, principal,
            sort_order=0, shot_id=None):
        from video_streaming.security import AuthorizationError, require_scope

        require_scope(principal, "video.projects:write")
        with self._session() as session:
            scene = session.execute(
                select(CreativeSceneRecord).where(
                    CreativeSceneRecord.id == scene_id,
                    CreativeSceneRecord.project_id == project_id,
                    CreativeSceneRecord.tenant_id == principal.tenant_id,
                )
            ).scalar_one_or_none()
        if scene is None:
            raise AuthorizationError("Resource not found or access denied")
        return self._create_creative_project_entity(
            CreativeShotRecord, project_id, name, principal,
            sort_order=sort_order, entity_id=shot_id,
            extra={"scene_id": scene_id},
        )

    def create_creative_character(
            self, project_id, name, principal,
            sort_order=0, character_id=None):
        return self._create_creative_project_entity(
            CreativeCharacterRecord, project_id, name, principal,
            sort_order=sort_order, entity_id=character_id,
        )

    def create_creative_asset(
            self, project_id, artifact_id, name, asset_type, principal,
            sort_order=0, asset_id=None):
        from video_streaming.security import AuthorizationError, require_scope

        require_scope(principal, "video.projects:write")
        name = self._validate_creative_entity_fields(name, sort_order)
        if not isinstance(asset_type, str) or not asset_type.strip():
            raise ValueError("asset_type is required")
        asset_type = asset_type.strip()
        if len(asset_type) > 64:
            raise ValueError("asset_type must contain at most 64 characters")
        if not isinstance(artifact_id, str) or not artifact_id.strip():
            raise ValueError("artifact_id is required")
        if asset_id is not None and (
                not isinstance(asset_id, str)
                or not asset_id.strip()
                or len(asset_id) > 36):
            raise ValueError("asset_id must be a non-empty opaque identifier of at most 36 characters")
        asset_id = asset_id or new_id()
        now = utcnow()
        with self._session.begin() as session:
            project = session.execute(
                select(CreativeProjectRecord).where(
                    CreativeProjectRecord.id == project_id,
                    CreativeProjectRecord.tenant_id == principal.tenant_id,
                )
            ).scalar_one_or_none()
            artifact = session.execute(
                select(ArtifactRecord)
                .join(JobRecord, JobRecord.id == ArtifactRecord.job_id)
                .where(
                    ArtifactRecord.id == artifact_id,
                    JobRecord.owner_tenant_id == principal.tenant_id,
                )
            ).scalar_one_or_none()
            if project is None or artifact is None:
                raise AuthorizationError("Resource not found or access denied")
            if artifact.status != "AVAILABLE" or not artifact.checksum_sha256:
                raise ValueError(
                    "creative assets require an available content-addressed artifact"
                )
            artifact_values = {
                "artifact_id": artifact.id,
                "source_job_id": artifact.job_id,
                "content_sha256": artifact.checksum_sha256,
                "media_type": artifact.media_type,
                "size_bytes": artifact.size_bytes,
            }
            if (
                    not isinstance(artifact.checksum_sha256, str)
                    or len(artifact.checksum_sha256) != 64
                    or any(
                        char not in "0123456789abcdef"
                        for char in artifact.checksum_sha256.lower()
                    )):
                raise ValueError("source artifact must have a valid SHA-256 checksum")
            session.add(CreativeAssetRecord(
                id=asset_id,
                project_id=project_id,
                tenant_id=principal.tenant_id,
                **artifact_values,
                name=name,
                asset_type=asset_type,
                sort_order=sort_order,
                created_by_issuer=principal.issuer,
                created_by_subject=principal.subject,
                created_at=now,
                updated_at=now,
            ))
            project.updated_at = now
        return {
            "id": asset_id, "project_id": project_id,
            "tenant_id": principal.tenant_id, **artifact_values,
            "name": name, "asset_type": asset_type,
            "sort_order": sort_order, "created_at": now,
        }

    def list_creative_project_entities(self, project_id, principal, limit=500):
        from video_streaming.security import AuthorizationError, require_scope

        require_scope(principal, "video.projects:read")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("entity limit must be between 1 and 1000")
        models = {
            "scenes": CreativeSceneRecord,
            "shots": CreativeShotRecord,
            "characters": CreativeCharacterRecord,
            "assets": CreativeAssetRecord,
        }
        with self._session() as session:
            project = session.execute(
                select(CreativeProjectRecord).where(
                    CreativeProjectRecord.id == project_id,
                    CreativeProjectRecord.tenant_id == principal.tenant_id,
                )
            ).scalar_one_or_none()
            if project is None:
                raise AuthorizationError("Resource not found or access denied")
            result = {}
            for key, model in models.items():
                rows = session.execute(
                    select(model).where(
                        model.project_id == project_id,
                        model.tenant_id == principal.tenant_id,
                    ).order_by(model.sort_order, model.created_at, model.id)
                    .limit(limit)
                ).scalars().all()
                result[key] = [{
                    "id": row.id,
                    "project_id": row.project_id,
                    "tenant_id": row.tenant_id,
                    "name": row.name,
                    "sort_order": row.sort_order,
                    **({
                        "scene_id": row.scene_id,
                    } if key == "shots" else {}),
                    **({
                        "artifact_id": row.artifact_id,
                        "source_job_id": row.source_job_id,
                        "asset_type": row.asset_type,
                        "content_sha256": row.content_sha256,
                        "media_type": row.media_type,
                        "size_bytes": row.size_bytes,
                    } if key == "assets" else {}),
                    "created_at": row.created_at,
                    "updated_at": row.updated_at,
                } for row in rows]
            return result

    @staticmethod
    def _canonical_provenance_validation_evidence(evidence):
        allowed = {
            "validator_id", "validator_version", "status",
            "evidence_ids", "metrics",
        }
        if not isinstance(evidence, dict) or set(evidence) - allowed:
            raise ValueError("validation evidence contains unsupported fields")
        validator_id = evidence.get("validator_id")
        validator_version = evidence.get("validator_version")
        if (
                not isinstance(validator_id, str)
                or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", validator_id)):
            raise ValueError("validation evidence validator_id is invalid")
        if (
                not isinstance(validator_version, str)
                or not re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", validator_version)):
            raise ValueError("validation evidence validator_version is invalid")
        if evidence.get("status") != "PASSED":
            raise ValueError("only passed validation evidence can be committed")

        evidence_ids = evidence.get("evidence_ids", [])
        if not isinstance(evidence_ids, list) or len(evidence_ids) > 50:
            raise ValueError("validation evidence_ids must contain at most 50 IDs")
        if any(
                not isinstance(value, str)
                or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value)
                for value in evidence_ids):
            raise ValueError("validation evidence contains an invalid evidence ID")
        if len(set(evidence_ids)) != len(evidence_ids):
            raise ValueError("validation evidence IDs must be unique")

        metrics = evidence.get("metrics", {})
        if not isinstance(metrics, dict) or len(metrics) > 50:
            raise ValueError("validation metrics must be a bounded object")
        normalized_metrics = {}
        for key, value in metrics.items():
            if (
                    not isinstance(key, str)
                    or not re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", key)):
                raise ValueError("validation metric name is invalid")
            if isinstance(value, bool):
                normalized_metrics[key] = value
            elif isinstance(value, int) and abs(value) <= 9223372036854775807:
                normalized_metrics[key] = value
            elif isinstance(value, float) and math.isfinite(value):
                normalized_metrics[key] = value
            else:
                raise ValueError("validation metrics must be finite numbers or booleans")

        normalized = {
            "validator_id": validator_id,
            "validator_version": validator_version,
            "status": "PASSED",
            "evidence_ids": list(evidence_ids),
            "metrics": normalized_metrics,
        }
        return WorkflowRepository._canonical_project_content(normalized)

    def create_creative_asset_provenance(
            self, asset_id, project_revision_id, prompt_config_revision_id,
            parent_asset_ids, validation_evidence, principal):
        from video_streaming.security import AuthorizationError, require_scope

        require_scope(principal, "video.projects:write")
        if (
                not isinstance(prompt_config_revision_id, str)
                or not re.fullmatch(
                    r"[A-Za-z0-9._:-]{1,128}", prompt_config_revision_id
                )):
            raise ValueError("prompt_config_revision_id must be an opaque identifier")
        if not isinstance(parent_asset_ids, list) or len(parent_asset_ids) > 100:
            raise ValueError("parent_asset_ids must contain at most 100 IDs")
        if any(
                not isinstance(parent_id, str)
                or not parent_id.strip()
                or len(parent_id) > 36
                for parent_id in parent_asset_ids):
            raise ValueError("parent_asset_ids contains an invalid ID")
        if len(set(parent_asset_ids)) != len(parent_asset_ids):
            raise ValueError("parent_asset_ids must be unique")
        evidence, evidence_digest = (
            self._canonical_provenance_validation_evidence(validation_evidence)
        )
        now = utcnow()
        provenance_id = new_id()

        with self._session.begin() as session:
            asset = session.execute(
                select(CreativeAssetRecord).where(
                    CreativeAssetRecord.id == asset_id,
                    CreativeAssetRecord.tenant_id == principal.tenant_id,
                )
            ).scalar_one_or_none()
            if asset is None:
                raise AuthorizationError("Resource not found or access denied")
            revision = session.execute(
                select(CreativeProjectRevisionRecord).where(
                    CreativeProjectRevisionRecord.id == project_revision_id,
                    CreativeProjectRevisionRecord.project_id == asset.project_id,
                    CreativeProjectRevisionRecord.tenant_id == principal.tenant_id,
                )
            ).scalar_one_or_none()
            if revision is None:
                raise AuthorizationError("Resource not found or access denied")
            existing = session.execute(
                select(CreativeAssetProvenanceRecord.id).where(
                    CreativeAssetProvenanceRecord.asset_id == asset_id,
                    CreativeAssetProvenanceRecord.project_id == asset.project_id,
                    CreativeAssetProvenanceRecord.tenant_id == principal.tenant_id,
                )
            ).scalar_one_or_none()
            if existing is not None:
                raise ValueError("asset provenance is immutable and already exists")

            artifact = session.get(ArtifactRecord, asset.artifact_id)
            job = session.get(JobRecord, asset.source_job_id)
            if (
                    artifact is None or job is None
                    or artifact.job_id != asset.source_job_id
                    or job.owner_tenant_id != principal.tenant_id
                    or job.project_id != asset.project_id
                    or job.project_revision_id != revision.id
                    or artifact.status != "AVAILABLE"
                    or artifact.checksum_sha256 != asset.content_sha256):
                raise AuthorizationError("Resource not found or access denied")
            if not artifact.stage_id or not artifact.attempt_id:
                raise ValueError(
                    "derived asset provenance requires an Attempt-bound Artifact"
                )

            stage = session.get(StageRecord, artifact.stage_id)
            attempt = session.get(AttemptRecord, artifact.attempt_id)
            workflow = (
                session.get(WorkflowRecord, stage.workflow_id)
                if stage is not None else None
            )
            if (
                    stage is None or attempt is None or workflow is None
                    or attempt.stage_id != stage.id
                    or attempt.state != "SUCCEEDED"
                    or workflow.job_id != job.id
                    or stage.workflow_id != workflow.id):
                raise AuthorizationError("Resource not found or access denied")
            if workflow.execution_plan_json is None:
                raise ValueError(
                    "provenance requires a persisted execution plan snapshot"
                )
            self._verify_execution_plan_snapshot(workflow, job.id)
            if (
                    not workflow.workflow_version
                    or not workflow.execution_plan_schema_version
                    or not workflow.execution_plan_fingerprint
                    or not re.fullmatch(
                        r"[0-9a-fA-F]{64}", workflow.execution_plan_fingerprint
                    )
                    or isinstance(stage.operation_contract_version, bool)
                    or stage.operation_contract_version < 1):
                raise ValueError(
                    "provenance requires a pinned workflow and operation contract"
                )

            revision_references = (
                revision.content_json.get("references", {})
                if isinstance(revision.content_json, dict) else {}
            )
            revision_asset_ids = (
                revision_references.get("assets", [])
                if isinstance(revision_references, dict) else []
            )
            if not isinstance(revision_asset_ids, list):
                raise ValueError("ProjectRevision asset references are invalid")
            if any(
                    parent_id not in revision_asset_ids
                    for parent_id in parent_asset_ids):
                raise ValueError(
                    "every parent Asset must be included in the pinned ProjectRevision"
                )
            if asset_id in parent_asset_ids:
                raise ValueError("an Asset cannot be its own provenance parent")

            parent_rows = session.execute(
                select(CreativeAssetRecord).where(
                    CreativeAssetRecord.id.in_(parent_asset_ids),
                    CreativeAssetRecord.project_id == asset.project_id,
                    CreativeAssetRecord.tenant_id == principal.tenant_id,
                )
            ).scalars().all() if parent_asset_ids else []
            if len(parent_rows) != len(parent_asset_ids):
                raise AuthorizationError("Resource not found or access denied")

            provenance = CreativeAssetProvenanceRecord(
                id=provenance_id,
                asset_id=asset.id,
                project_id=asset.project_id,
                tenant_id=principal.tenant_id,
                artifact_id=artifact.id,
                job_id=job.id,
                workflow_id=workflow.id,
                stage_id=stage.id,
                attempt_id=attempt.id,
                project_revision_id=revision.id,
                operation_id=stage.operation,
                operation_contract_version=stage.operation_contract_version,
                workflow_version=workflow.workflow_version,
                execution_plan_schema_version=workflow.execution_plan_schema_version,
                execution_plan_fingerprint=workflow.execution_plan_fingerprint,
                prompt_config_revision_id=prompt_config_revision_id,
                validation_evidence_json=evidence,
                validation_evidence_sha256=evidence_digest,
                created_at=now,
                is_sealed=False,
            )
            session.add(provenance)
            # The parent table has an immediate composite FK to this header.
            # Flush the header explicitly before inserting its parent rows;
            # ORM unit-of-work ordering is not a dependency guarantee here.
            session.flush()
            for parent in parent_rows:
                session.add(CreativeAssetProvenanceParentRecord(
                    provenance_id=provenance_id,
                    project_id=asset.project_id,
                    tenant_id=principal.tenant_id,
                    parent_asset_id=parent.id,
                    parent_content_sha256=parent.content_sha256,
                    created_at=now,
                ))
            session.flush()
            provenance.is_sealed = True

            result = {
                "id": provenance_id,
                "asset_id": asset_id,
                "project_id": asset.project_id,
                "tenant_id": principal.tenant_id,
                "artifact_id": artifact.id,
                "job_id": job.id,
                "workflow_id": workflow.id,
                "stage_id": stage.id,
                "attempt_id": attempt.id,
                "project_revision_id": revision.id,
                "operation_id": stage.operation,
                "operation_contract_version": stage.operation_contract_version,
                "workflow_version": workflow.workflow_version,
                "execution_plan_schema_version": workflow.execution_plan_schema_version,
                "execution_plan_fingerprint": workflow.execution_plan_fingerprint,
                "prompt_config_revision_id": prompt_config_revision_id,
                "validation_evidence": evidence,
                "validation_evidence_sha256": evidence_digest,
                "parents": [{
                    "asset_id": parent.id,
                    "content_sha256": parent.content_sha256,
                } for parent in parent_rows],
                "created_at": now,
            }
        return result

    def get_creative_asset_provenance(self, asset_id, project_id, principal):
        from video_streaming.security import AuthorizationError, require_scope

        require_scope(principal, "video.projects:read")
        with self._session() as session:
            asset = session.execute(
                select(CreativeAssetRecord).where(
                    CreativeAssetRecord.id == asset_id,
                    CreativeAssetRecord.project_id == project_id,
                    CreativeAssetRecord.tenant_id == principal.tenant_id,
                )
            ).scalar_one_or_none()
            if asset is None:
                raise AuthorizationError("Resource not found or access denied")
            row = session.execute(
                select(CreativeAssetProvenanceRecord).where(
                    CreativeAssetProvenanceRecord.asset_id == asset_id,
                    CreativeAssetProvenanceRecord.project_id == project_id,
                    CreativeAssetProvenanceRecord.tenant_id == principal.tenant_id,
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            parents = session.execute(
                select(CreativeAssetProvenanceParentRecord).where(
                    CreativeAssetProvenanceParentRecord.provenance_id == row.id,
                    CreativeAssetProvenanceParentRecord.project_id == project_id,
                    CreativeAssetProvenanceParentRecord.tenant_id == principal.tenant_id,
                ).order_by(CreativeAssetProvenanceParentRecord.parent_asset_id)
            ).scalars().all()
            return {
                "id": row.id,
                "asset_id": row.asset_id,
                "project_id": row.project_id,
                "tenant_id": row.tenant_id,
                "artifact_id": row.artifact_id,
                "job_id": row.job_id,
                "workflow_id": row.workflow_id,
                "stage_id": row.stage_id,
                "attempt_id": row.attempt_id,
                "project_revision_id": row.project_revision_id,
                "operation_id": row.operation_id,
                "operation_contract_version": row.operation_contract_version,
                "workflow_version": row.workflow_version,
                "execution_plan_schema_version": row.execution_plan_schema_version,
                "execution_plan_fingerprint": row.execution_plan_fingerprint,
                "prompt_config_revision_id": row.prompt_config_revision_id,
                "validation_evidence": deepcopy(row.validation_evidence_json),
                "validation_evidence_sha256": row.validation_evidence_sha256,
                "parents": [{
                    "asset_id": parent.parent_asset_id,
                    "content_sha256": parent.parent_content_sha256,
                } for parent in parents],
                "created_at": row.created_at,
            }

    def update_creative_project_entity(
            self, entity_type, project_id, entity_id, principal,
            name=None, sort_order=None):
        from video_streaming.security import AuthorizationError, require_scope

        require_scope(principal, "video.projects:write")
        models = {
            "scene": CreativeSceneRecord,
            "shot": CreativeShotRecord,
            "character": CreativeCharacterRecord,
            "asset": CreativeAssetRecord,
        }
        model = models.get(entity_type)
        if model is None:
            raise ValueError("creative entity type is invalid")
        if name is None and sort_order is None:
            raise ValueError("at least one mutable presentation field is required")
        if name is not None:
            if not isinstance(name, str) or not name.strip():
                raise ValueError("creative entity name is required")
            name = name.strip()
            if len(name) > 255:
                raise ValueError("creative entity name must contain at most 255 characters")
        if sort_order is not None and (
                isinstance(sort_order, bool)
                or not isinstance(sort_order, int)
                or sort_order < 0):
            raise ValueError("sort_order must be a nonnegative integer")
        now = utcnow()
        with self._session.begin() as session:
            project = session.execute(
                select(CreativeProjectRecord).where(
                    CreativeProjectRecord.id == project_id,
                    CreativeProjectRecord.tenant_id == principal.tenant_id,
                )
            ).scalar_one_or_none()
            row = session.execute(
                select(model).where(
                    model.id == entity_id,
                    model.project_id == project_id,
                    model.tenant_id == principal.tenant_id,
                )
            ).scalar_one_or_none()
            if project is None or row is None:
                raise AuthorizationError("Resource not found or access denied")
            if name is not None:
                row.name = name
            if sort_order is not None:
                row.sort_order = sort_order
            row.updated_at = now
            project.updated_at = now
            result = {
                "id": entity_id, "project_id": project_id,
                "tenant_id": principal.tenant_id, "name": row.name,
                "sort_order": row.sort_order, "updated_at": now,
            }
        return result

    def record_webhook_delivery_event(
            self, job_id, attempt_id, event_type, payload):
        """Append a redacted sender-side webhook attempt event.

        The attempt, stage and workflow are resolved from persisted IDs rather
        than trusting caller-supplied relationships. Only a strict payload
        allowlist is persisted; destinations, headers, bodies and secrets are
        never accepted.
        """
        allowed_types = {
            "WEBHOOK_DELIVERY_ATTEMPT_STARTED",
            "WEBHOOK_DELIVERY_ATTEMPT_SUCCEEDED",
            "WEBHOOK_DELIVERY_ATTEMPT_FAILED",
        }
        if not isinstance(event_type, str) or event_type not in allowed_types:
            raise ValueError("webhook delivery event type is invalid")
        if not isinstance(payload, dict) or set(payload) - {
                "delivery_id", "http_status", "failure_code"}:
            raise ValueError("webhook delivery event payload is invalid")
        delivery_id = payload.get("delivery_id")
        if (
                not isinstance(delivery_id, str)
                or not delivery_id.strip()
                or len(delivery_id) > 128):
            raise ValueError("webhook delivery ID is invalid")
        safe_payload = {"delivery_id": delivery_id}
        if event_type == "WEBHOOK_DELIVERY_ATTEMPT_SUCCEEDED":
            status = payload.get("http_status")
            if (
                    isinstance(status, bool)
                    or not isinstance(status, int)
                    or not 200 <= status <= 299):
                raise ValueError(
                    "successful webhook event requires a 2xx HTTP status"
                )
            safe_payload["http_status"] = status
        elif event_type == "WEBHOOK_DELIVERY_ATTEMPT_FAILED":
            code = payload.get("failure_code")
            if not isinstance(code, str) or code not in {
                    "DESTINATION_REJECTED", "TRANSPORT_ERROR",
                    "HTTP_3XX", "HTTP_4XX", "HTTP_5XX"}:
                raise ValueError("webhook failure code is invalid")
            safe_payload["failure_code"] = code
            status = payload.get("http_status")
            if status is not None:
                if (
                        isinstance(status, bool)
                        or not isinstance(status, int)
                        or not 300 <= status <= 599):
                    raise ValueError("failed webhook HTTP status is invalid")
                safe_payload["http_status"] = status
        elif set(payload) != {"delivery_id"}:
            raise ValueError("started webhook event accepts only a delivery ID")

        from video_streaming.security import AuthorizationError
        with self._session.begin() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            stage = (
                session.get(StageRecord, attempt.stage_id)
                if attempt is not None else None
            )
            workflow = (
                session.get(WorkflowRecord, stage.workflow_id)
                if stage is not None else None
            )
            if (
                    attempt is None or stage is None or workflow is None
                    or workflow.job_id != job_id):
                raise AuthorizationError("Resource not found or access denied")
            _record_event(
                session, job_id, workflow.id, event_type,
                stage_id=stage.id, attempt_id=attempt.id,
                payload=safe_payload,
            )
        return {"recorded": True, "event_type": event_type}

    def list_webhook_delivery_history(
            self, job_id, principal, limit=50):
        """List a bounded, tenant-authorized webhook delivery event window."""
        from video_streaming.security import require_scope

        require_scope(principal, "video.jobs:read")
        if (
                isinstance(limit, bool)
                or not isinstance(limit, int)
                or not 1 <= limit <= 100):
            raise ValueError("limit must be between 1 and 100")
        self.authorize_job_access(job_id, principal, "video.jobs:read")
        event_types = (
            "WEBHOOK_DELIVERY_ATTEMPT_STARTED",
            "WEBHOOK_DELIVERY_ATTEMPT_SUCCEEDED",
            "WEBHOOK_DELIVERY_ATTEMPT_FAILED",
        )
        with self._session() as session:
            rows = session.execute(
                select(WorkflowEventRecord)
                .where(
                    WorkflowEventRecord.job_id == job_id,
                    WorkflowEventRecord.event_type.in_(event_types),
                )
                .order_by(
                    WorkflowEventRecord.occurred_at.desc(),
                    WorkflowEventRecord.id.desc(),
                )
                .limit(limit)
            ).scalars().all()
            return [{
                "event_type": row.event_type,
                "occurred_at": row.occurred_at,
                "stage_id": row.stage_id,
                "attempt_id": row.attempt_id,
                "payload": deepcopy(row.payload_json),
            } for row in rows]

    def get_tenant_job_quota_policy(
            self, tenant_id, owner_principal, required_scope="video.jobs:read"):
        """Return the authenticated tenant's own admission limits."""
        from video_streaming.security import AuthorizationError, require_scope
        from video_streaming.workflows.domain import TenantQuotaPolicyMissing

        require_scope(owner_principal, required_scope)
        if (
            not isinstance(tenant_id, str)
            or not tenant_id
            or owner_principal is None
            or getattr(owner_principal, "tenant_id", None) != tenant_id
        ):
            raise AuthorizationError("Resource not found or access denied")
        with self._session() as session:
            row = session.execute(
                select(TenantJobQuotaPolicyRecord).where(
                    TenantJobQuotaPolicyRecord.tenant_id == tenant_id
                )
            ).scalar_one_or_none()
            if row is None:
                raise TenantQuotaPolicyMissing(
                    "Tenant quota policy is not provisioned"
                )
            return {
                "tenant_id": row.tenant_id,
                "max_active_jobs": row.max_active_jobs,
                "max_submissions_per_minute": row.max_submissions_per_minute,
                "policy_version": row.policy_version,
                "updated_at": row.updated_at,
            }

    def list_tenant_job_quota_policies(self, operator_principal, limit=1000):
        """Return a bounded policy inventory to an explicitly scoped operator."""
        from video_streaming.security import require_scope
        require_scope(operator_principal, "video.tenant.quota.admin")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        with self._session() as session:
            rows = session.execute(
                select(TenantJobQuotaPolicyRecord)
                .order_by(TenantJobQuotaPolicyRecord.tenant_id)
                .limit(limit)
            ).scalars().all()
            return [
                {
                    "tenant_id": row.tenant_id,
                    "max_active_jobs": row.max_active_jobs,
                    "max_submissions_per_minute": row.max_submissions_per_minute,
                    "policy_version": row.policy_version,
                    "updated_at": row.updated_at,
                }
                for row in rows
            ]

    def list_tenant_job_quota_audit_events(
            self, operator_principal, tenant_id=None, limit=100):
        """Return a bounded, explicitly scoped quota-policy audit history."""
        from video_streaming.security import require_scope

        require_scope(operator_principal, "video.tenant.quota.admin")
        if (
                isinstance(limit, bool)
                or not isinstance(limit, int)
                or not 1 <= limit <= 1000):
            raise ValueError("limit must be between 1 and 1000")
        if tenant_id is not None:
            if not isinstance(tenant_id, str) or not tenant_id.strip():
                raise ValueError("tenant_id must be a non-empty string")
            tenant_id = tenant_id.strip()
            if len(tenant_id) > 255:
                raise ValueError("tenant_id must contain at most 255 characters")

        statement = select(TenantJobQuotaAuditRecord)
        if tenant_id is not None:
            statement = statement.where(
                TenantJobQuotaAuditRecord.tenant_id == tenant_id
            )
        statement = statement.order_by(
            TenantJobQuotaAuditRecord.created_at.desc(),
            TenantJobQuotaAuditRecord.id.desc(),
        ).limit(limit)
        with self._session() as session:
            rows = session.execute(statement).scalars().all()
            return [{
                "tenant_id": row.tenant_id,
                "operator_issuer": row.operator_issuer,
                "operator_subject": row.operator_subject,
                "reason": row.reason,
                "previous_max_active_jobs": row.previous_max_active_jobs,
                "max_active_jobs": row.max_active_jobs,
                "previous_max_submissions_per_minute": row.previous_max_submissions_per_minute,
                "max_submissions_per_minute": row.max_submissions_per_minute,
                "policy_version": row.policy_version,
                "created_at": row.created_at,
            } for row in rows]

    def find_idempotent_job(
            self, idempotency_key, request_hash, owner_principal=None):
        """Return an existing accepted Job after enforcing idempotency ownership.

        CreateJob uses this read before generating a new random secret envelope,
        so a legitimate retry reuses the original Job and never rotates its
        encrypted callback secret or changes its plan fingerprint.
        """
        with self._session() as session:
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.idempotency_key == idempotency_key
                )
            ).scalar_one_or_none()
            if job is None:
                return None
            if job.request_hash != request_hash:
                raise IdempotencyConflict(
                    "Idempotency key was already used with a different request"
                )
            if job.owner_tenant_id is not None and owner_principal is None:
                from video_streaming.security import AuthorizationError
                raise AuthorizationError("Resource not found or access denied")
            if owner_principal is not None and (
                    job.owner_tenant_id != owner_principal.tenant_id
                    or job.owner_issuer != owner_principal.issuer
                    or job.owner_subject != owner_principal.subject):
                from video_streaming.security import AuthorizationError
                raise AuthorizationError("Resource not found or access denied")
            return job.id

    @staticmethod
    def _rebind_webhook_secret_references(session, job_id, plan):
        """Rebind plan references to accepted Job secrets without rotating them."""
        if plan is None:
            return
        accepted_by_purpose = {}
        now = utcnow()
        for node in plan["nodes"]:
            parameters = node["parameters"]
            for parameter, purpose in (
                ("webhook_secret_ref", "webhook.callback"),
                ("webhook_signing_secret_ref", "webhook.signing"),
            ):
                if parameter not in parameters:
                    continue
                if purpose not in accepted_by_purpose:
                    accepted_by_purpose[purpose] = session.execute(
                        select(JobSecretRecord).where(
                            JobSecretRecord.job_id == job_id,
                            JobSecretRecord.purpose == purpose,
                            JobSecretRecord.status == "ACTIVE",
                            JobSecretRecord.deleted_at.is_(None),
                            (JobSecretRecord.expires_at.is_(None)
                             | (JobSecretRecord.expires_at > now)),
                        )
                    ).scalar_one_or_none()
                accepted_secret = accepted_by_purpose[purpose]
                if accepted_secret is None:
                    raise IdempotencyConflict(
                        "Idempotent plan references a missing active {} secret".format(
                            purpose
                        )
                    )
                parameters[parameter] = accepted_secret.secret_id

    def create_job(
            self,
            job_id,
            idempotency_key,
            request_hash,
            reference_id="",
            workflow_name="video.vod",
            stage_specs=None,
            metadata=None,
            execution_plan=None,
            owner_principal=None,
            secret_envelopes=None,
            enqueue_dispatch=False,
            outbox_dedupe_key=None,
            execution_backend=None,
            quota_enforcement_enabled=False,
            project_id=None,
            project_revision_id=None,
            global_active_job_limit=None,
            plan_outputs=None,
            plan_outputs_v3_id=None,
            selected_plan_id=None,
            selected_plan_digest=None):
        """Atomically create job, workflow, stages and optional owner/plan.

        owner_principal must be a trusted RequestPrincipal established by the
        authentication boundary. Secret envelopes require that owner and are
        inserted in this same transaction as the Job, workflow and stages.
        Omitting owner_principal preserves legacy-unowned compatibility.
        """
        if owner_principal is not None:
            from video_streaming.security import RequestPrincipal, AuthorizationError

            if not isinstance(owner_principal, RequestPrincipal):
                raise TypeError("owner_principal must be a RequestPrincipal")
            if owner_principal.is_expired():
                raise AuthorizationError("Resource not found or access denied")

        if (project_id is None) != (project_revision_id is None):
            raise ValueError(
                "project_id and project_revision_id must be supplied together"
            )
        if global_active_job_limit is not None:
            if (
                    isinstance(global_active_job_limit, bool)
                    or not isinstance(global_active_job_limit, int)
                    or not 1 <= global_active_job_limit <= 1000000):
                raise ValueError(
                    "global_active_job_limit must be between 1 and 1000000"
                )
            if (metadata or {}).get("provider_contract_version") != "v1":
                raise ValueError(
                    "global provider admission limit requires provider v1 metadata"
                )
        if project_revision_id is not None:
            if owner_principal is None:
                raise ValueError("ProjectRevision pinning requires an authenticated Job owner")
            from video_streaming.security import require_scope
            require_scope(owner_principal, "video.projects:read")

        from video_streaming.security.secret_store import SecretEnvelope

        secret_envelopes = list(secret_envelopes or [])
        if secret_envelopes and owner_principal is None:
            raise ValueError("secret envelopes require an authenticated Job owner")
        seen_purposes = set()
        seen_secret_ids = set()
        for envelope in secret_envelopes:
            if not isinstance(envelope, SecretEnvelope):
                raise TypeError("secret_envelopes must contain SecretEnvelope values")
            context = envelope.context
            if (
                    context.tenant_id != owner_principal.tenant_id
                    or context.issuer != owner_principal.issuer
                    or context.subject != owner_principal.subject):
                raise ValueError("secret envelope scope must match the Job owner")
            if context.purpose not in ("webhook.callback", "webhook.signing"):
                raise ValueError("unsupported Job secret purpose")
            if context.purpose in seen_purposes:
                raise ValueError("only one initial secret per purpose is allowed")
            if envelope.secret_id in seen_secret_ids:
                raise ValueError("secret_id values must be unique within a Job")
            seen_secret_ids.add(envelope.secret_id)
            if envelope.expires_at is not None:
                expiry = datetime.fromisoformat(envelope.expires_at)
                if expiry.tzinfo is None or expiry.utcoffset() is None:
                    raise ValueError("secret expiry must be timezone-aware")
                if expiry <= utcnow():
                    raise ValueError("expired secret envelopes cannot be persisted")
            seen_purposes.add(context.purpose)

        selection_values = (
            plan_outputs_v3_id, selected_plan_id, selected_plan_digest
        )
        if any(value is not None for value in selection_values):
            if not all(value is not None for value in selection_values):
                raise ValueError(
                    "PlanOutputs v3 ID, selected plan ID and digest must be supplied together"
                )
            if owner_principal is None:
                raise ValueError(
                    "PlanOutputs v3 Job admission requires an authenticated tenant owner"
                )
            if execution_plan is None:
                raise ValueError(
                    "PlanOutputs v3 Job admission requires an immutable ExecutionPlan"
                )
            plan_selection = {
                "plan_outputs_v3_id": plan_outputs_v3_id,
                "plan_id": selected_plan_id,
                "plan_digest": selected_plan_digest,
            }
        else:
            plan_selection = None
        job_metadata = deepcopy(metadata or {})
        if not isinstance(job_metadata, dict):
            raise ValueError("Job metadata must be an object")
        if plan_selection is None and "plan_selection" in job_metadata:
            raise ValueError(
                "plan_selection cannot be supplied without a persisted PlanOutputs v3 reference"
            )
        if plan_selection is not None:
            if (
                "plan_selection" in job_metadata
                and job_metadata["plan_selection"] != plan_selection
            ):
                raise ValueError("Job metadata plan_selection does not match admission arguments")
            job_metadata["plan_selection"] = deepcopy(plan_selection)

        plan = None
        plan_fingerprint = None
        if execution_plan is not None:
            plan = validate_execution_plan(execution_plan)
            if plan_selection is not None:
                if (
                    "plan_selection" in plan
                    and plan["plan_selection"] != plan_selection
                ):
                    raise ValueError("ExecutionPlan plan_selection does not match admission arguments")
                plan["plan_selection"] = deepcopy(plan_selection)
                plan = validate_execution_plan(plan)
            elif "plan_selection" in plan:
                raise ValueError(
                    "ExecutionPlan plan_selection requires a persisted PlanOutputs v3 reference"
                )
            if plan["workflow_name"] != workflow_name:
                raise ValueError("execution plan workflow_name must match workflow_name")
            plan_fingerprint = execution_plan_sha256(plan)
            plan_stage_keys = [node["stage_key"] for node in plan["nodes"]]
            if len(plan_stage_keys) != len(set(plan_stage_keys)):
                raise ValueError("execution plan stage_key values must be unique")
            plan_stage_specs = [{
                "stage_key": node["stage_key"],
                "operation": node["operation"],
                "ordinal": index,
                # The immutable plan is the only parameter source. Stage rows
                # are intentionally thin projections to avoid duplicating
                # secret references or request payloads into status snapshots.
                "input": (
                    {"provisional_input": node["input_contract"]}
                    if "input_contract" in node else {}
                ),
                "output": {},
            } for index, node in enumerate(plan["nodes"])]
            if stage_specs is None:
                stage_specs = plan_stage_specs
            else:
                supplied = list(stage_specs)
                expected = [
                    (item["stage_key"], item["operation"])
                    for item in plan_stage_specs
                ]
                actual = [
                    (item["stage_key"], item["operation"])
                    for item in supplied
                ]
                if actual != expected:
                    raise ValueError(
                        "stage_specs must match execution plan node order, keys and operations"
                    )
                # Discard caller-supplied projection payloads; persist only
                # the validated plan-derived stage identity and operation.
                stage_specs = plan_stage_specs
        stage_specs = list(stage_specs or [])
        accepted_plan_outputs = None
        plan_outputs_fingerprint = None
        if plan_outputs is not None and plan_selection is not None:
            raise ValueError("PlanOutputs v2 and v3 cannot be bound to the same Job")
        if plan_outputs is not None:
            # Keep JSON Schema as an optional submission-time dependency; the
            # migration environment imports this module without the test extras.
            from .plan_outputs import (
                plan_outputs_sha256,
                validate_plan_outputs_match_execution_plan,
                validate_provider_plan_outputs,
            )
            accepted_plan_outputs = validate_provider_plan_outputs(plan_outputs)
            if accepted_plan_outputs["job_id"] != job_id:
                raise ValueError("PlanOutputs job_id must match the accepted Job")
            if accepted_plan_outputs["workflow_name"] != workflow_name:
                raise ValueError("PlanOutputs workflow_name must match workflow_name")
            if plan is None or accepted_plan_outputs["workflow_version"] != plan["workflow_version"]:
                raise ValueError("PlanOutputs workflow_version must match the immutable execution plan")
            accepted_plan_outputs = validate_plan_outputs_match_execution_plan(
                accepted_plan_outputs, plan
            )
            plan_outputs_fingerprint = plan_outputs_sha256(accepted_plan_outputs)
        if execution_backend is not None and (
                not isinstance(execution_backend, str)
                or not execution_backend.strip()
                or len(execution_backend) > 64):
            raise ValueError("execution_backend must contain 1 to 64 characters")
        if not isinstance(enqueue_dispatch, bool):
            raise TypeError("enqueue_dispatch must be a boolean")
        if not isinstance(quota_enforcement_enabled, bool):
            raise TypeError("quota_enforcement_enabled must be a boolean")
        if quota_enforcement_enabled and owner_principal is None:
            raise ValueError(
                "quota enforcement requires an authenticated Job owner"
            )
        if enqueue_dispatch and plan is None:
            raise ValueError(
                "dispatch outbox requires a persisted immutable execution plan"
            )
        if enqueue_dispatch:
            if outbox_dedupe_key is None:
                outbox_dedupe_key = "workflow.dispatch:{}".format(job_id)
            if (
                    not isinstance(outbox_dedupe_key, str)
                    or not outbox_dedupe_key.strip()
                    or len(outbox_dedupe_key) > 255):
                raise ValueError(
                    "outbox_dedupe_key must contain 1 to 255 characters"
                )
        try:
            with self._session.begin() as session:
                # Serialize Job creation with first pool activation. Before
                # activation, an unowned Job is visible to the exclusive
                # activation drain check; after activation, it is rejected.
                _lock_capacity_activation_gate(session, shared=True)
                if global_active_job_limit is not None:
                    _lock_provider_global_admission(session)
                plan_record = None
                if plan_selection is not None:
                    plan_record = session.execute(
                        select(PlanOutputsV3Record).where(
                            PlanOutputsV3Record.id == plan_selection["plan_outputs_v3_id"],
                            PlanOutputsV3Record.tenant_id == owner_principal.tenant_id,
                        ).with_for_update()
                    ).scalar_one_or_none()
                    if plan_record is None:
                        from video_streaming.security import AuthorizationError
                        raise AuthorizationError("Resource not found or access denied")
                existing = session.execute(
                    select(JobRecord).where(
                        JobRecord.idempotency_key == idempotency_key
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    if existing.request_hash != request_hash:
                        raise IdempotencyConflict(
                            "Idempotency key was already used with a different request"
                        )
                    if _plan_selection_from_job(existing) != plan_selection:
                        raise IdempotencyConflict(
                            "Idempotency key resolves to a different selected PlanOutputs v3 plan"
                        )
                    if existing.owner_tenant_id is not None and owner_principal is None:
                        from video_streaming.security import AuthorizationError
                        raise AuthorizationError(
                            "Resource not found or access denied"
                        )
                    if owner_principal is not None and (
                            existing.owner_tenant_id != owner_principal.tenant_id
                            or existing.owner_issuer != owner_principal.issuer
                            or existing.owner_subject != owner_principal.subject):
                        from video_streaming.security import AuthorizationError
                        raise AuthorizationError(
                            "Resource not found or access denied"
                        )
                    if (
                            existing.project_id != project_id
                            or existing.project_revision_id != project_revision_id):
                        raise IdempotencyConflict(
                            "Idempotency key resolves to a different ProjectRevision pin"
                        )
                    existing_workflow = session.execute(
                        select(WorkflowRecord).where(
                            WorkflowRecord.job_id == existing.id
                        )
                    ).scalar_one()
                    replay_plan = None
                    if plan is not None:
                        replay_plan = deepcopy(plan)
                        replay_plan["job_id"] = existing.id
                        # Concurrent idempotent CreateJob requests may have
                        # generated different random envelope IDs before one
                        # transaction wins. Rebind the candidate plan to the
                        # already-accepted active envelope before comparing
                        # fingerprints; never rotate the persisted secret.
                        self._rebind_webhook_secret_references(
                            session, existing.id, replay_plan
                        )
                    replay_fingerprint = (
                        execution_plan_sha256(replay_plan)
                        if replay_plan is not None else None
                    )
                    existing_plan_outputs = session.get(
                        PlanOutputsRecord, existing_workflow.id
                    )
                    if (
                        accepted_plan_outputs is not None
                        and existing_plan_outputs is not None
                    ):
                        replay_plan_outputs = deepcopy(accepted_plan_outputs)
                        replay_plan_outputs["job_id"] = existing.id
                        replay_plan_outputs_fingerprint = plan_outputs_sha256(
                            replay_plan_outputs
                        )
                        if existing_plan_outputs.sha256 != replay_plan_outputs_fingerprint:
                            raise IdempotencyConflict(
                                "Idempotency key resolves to a different PlanOutputs document"
                            )
                    # A replay of a pre-PlanOutputs Job must not backfill or
                    # invent an immutable document. Likewise, an older ingress
                    # version may replay a new Job without knowing this additive
                    # field; the request and ExecutionPlan fingerprints below
                    # still have to match before the existing Job is returned.
                    if (
                            replay_fingerprint is not None
                            and existing_workflow.execution_plan_fingerprint
                            is not None
                            and existing_workflow.execution_plan_fingerprint
                            != replay_fingerprint):
                        raise IdempotencyConflict(
                            "Idempotency key resolves to a different execution plan"
                        )
                    # A replay must not rotate or replace accepted secrets.
                    # It may only refer back to an already-persisted purpose.
                    for envelope in secret_envelopes:
                        existing_secret = session.execute(
                            select(JobSecretRecord).where(
                                JobSecretRecord.job_id == existing.id,
                                JobSecretRecord.purpose == envelope.context.purpose,
                                JobSecretRecord.status == "ACTIVE",
                                JobSecretRecord.deleted_at.is_(None),
                                (JobSecretRecord.expires_at.is_(None)
                                 | (JobSecretRecord.expires_at > utcnow())),
                            )
                        ).scalar_one_or_none()
                        if existing_secret is None:
                            raise IdempotencyConflict(
                                "Idempotent replay cannot add or replace a Job secret"
                            )
                    # A legacy workflow without a plan remains legacy on replay;
                    # never mutate already-accepted work during a deployment.
                    return existing.id, False

                if plan_selection is not None:
                    persisted_selection = self._plan_outputs_v3_snapshot(
                        plan_record,
                        now_unix=int(datetime.now(timezone.utc).timestamp()),
                    )
                    if persisted_selection["plan_digest"] != plan_selection["plan_digest"]:
                        raise IdempotencyConflict(
                            "selected PlanOutputs v3 digest does not match the persisted document"
                        )
                    if not any(
                        item.get("plan_id") == plan_selection["plan_id"]
                        for item in persisted_selection["document"]["plans"]
                    ):
                        raise IdempotencyConflict(
                            "selected plan ID is not present in the persisted PlanOutputs v3 document"
                        )

                # Apply ownership only to new Jobs. Replaying an already
                # accepted legacy Job remains idempotent after pool activation.
                # The shared activation gate still serializes new Job creation.
                if _cpu_capacity_pool_enabled(session):
                    if owner_principal is None:
                        raise InvalidStateTransition(
                            "new Jobs require tenant ownership while a CPU capacity pool is enabled"
                        )
                    if execution_backend != "durable_vod_v1" or not enqueue_dispatch:
                        raise InvalidStateTransition(
                            "new Jobs must use durable workflow dispatch while a CPU capacity pool is enabled"
                        )

                # A policy-row lock serializes admissions for this tenant.
                # Re-check idempotency after acquiring the lock: another
                # identical request may have committed while this transaction
                # waited, and a replay must not consume a second quota slot.
                if owner_principal is not None and quota_enforcement_enabled:
                    quota_policy = session.execute(
                        select(TenantJobQuotaPolicyRecord).where(
                            TenantJobQuotaPolicyRecord.tenant_id
                            == owner_principal.tenant_id
                        ).with_for_update()
                    ).scalar_one_or_none()
                    if quota_policy is None:
                        from video_streaming.workflows.domain import (
                            TenantQuotaPolicyMissing,
                        )
                        raise TenantQuotaPolicyMissing(
                            "Tenant quota policy is not provisioned"
                        )

                    concurrent_existing = session.execute(
                        select(JobRecord).where(
                            JobRecord.idempotency_key == idempotency_key
                        )
                    ).scalar_one_or_none()
                    if concurrent_existing is not None:
                        if concurrent_existing.request_hash != request_hash:
                            raise IdempotencyConflict(
                                "Idempotency key was already used with a different request"
                            )
                        if _plan_selection_from_job(concurrent_existing) != plan_selection:
                            raise IdempotencyConflict(
                                "Idempotency key resolves to a different selected PlanOutputs v3 plan"
                            )
                        if (
                                concurrent_existing.project_id != project_id
                                or concurrent_existing.project_revision_id
                                != project_revision_id):
                            raise IdempotencyConflict(
                                "Idempotency key resolves to a different ProjectRevision pin"
                            )
                        if (
                                concurrent_existing.owner_tenant_id
                                != owner_principal.tenant_id
                                or concurrent_existing.owner_issuer
                                != owner_principal.issuer
                                or concurrent_existing.owner_subject
                                != owner_principal.subject):
                            from video_streaming.security import AuthorizationError
                            raise AuthorizationError(
                                "Resource not found or access denied"
                            )
                        concurrent_workflow = session.execute(
                            select(WorkflowRecord).where(
                                WorkflowRecord.job_id == concurrent_existing.id
                            )
                        ).scalar_one()
                        replay_plan = None
                        if plan is not None:
                            replay_plan = deepcopy(plan)
                            replay_plan["job_id"] = concurrent_existing.id
                            self._rebind_webhook_secret_references(
                                session, concurrent_existing.id, replay_plan
                            )
                        replay_fingerprint = (
                            execution_plan_sha256(replay_plan)
                            if replay_plan is not None else None
                        )
                        if (
                                replay_fingerprint is not None
                                and concurrent_workflow.execution_plan_fingerprint
                                is not None
                                and concurrent_workflow.execution_plan_fingerprint
                                != replay_fingerprint):
                            raise IdempotencyConflict(
                                "Idempotency key resolves to a different execution plan"
                            )
                        for envelope in secret_envelopes:
                            active_secret = session.execute(
                                select(JobSecretRecord).where(
                                    JobSecretRecord.job_id == concurrent_existing.id,
                                    JobSecretRecord.purpose == envelope.context.purpose,
                                    JobSecretRecord.status == "ACTIVE",
                                    JobSecretRecord.deleted_at.is_(None),
                                    (JobSecretRecord.expires_at.is_(None)
                                     | (JobSecretRecord.expires_at > utcnow())),
                                )
                            ).scalar_one_or_none()
                            if active_secret is None:
                                raise IdempotencyConflict(
                                    "Idempotent replay cannot add or replace a Job secret"
                                )
                        return concurrent_existing.id, False

                    # Count accepted new Job submissions in a rolling 60-second
                    # window. The tenant policy row is already locked, so
                    # concurrent admissions serialize. Plan requests use their
                    # own rate counter and never reserve active Job capacity.
                    rate_window_start = utcnow() - timedelta(seconds=60)
                    recent_submissions = session.execute(
                        select(func.count()).select_from(JobRecord).where(
                            JobRecord.owner_tenant_id == owner_principal.tenant_id,
                            JobRecord.created_at >= rate_window_start,
                        )
                    ).scalar_one()
                    if recent_submissions >= quota_policy.max_submissions_per_minute:
                        from video_streaming.workflows.domain import (
                            TenantQuotaExceeded,
                            TenantSubmissionRateExceeded,
                        )
                        raise TenantSubmissionRateExceeded(
                            "Tenant submission rate limit has been reached"
                        )

                    # The Job row inserted below is also the durable active-job
                    # reservation. It is committed with the workflow and
                    # outbox; any later failure rolls it all back. Terminal
                    # Job states release only the active-job slot, not the
                    # rolling-window submission count.
                    active_jobs = session.execute(
                        select(func.count()).select_from(JobRecord).where(
                            JobRecord.owner_tenant_id == owner_principal.tenant_id,
                            JobRecord.state.in_([
                                JobState.QUEUED.value,
                                JobState.RUNNING.value,
                                JobState.CANCEL_REQUESTED.value,
                            ]),
                        )
                    ).scalar_one()
                    if active_jobs >= quota_policy.max_active_jobs:
                        from video_streaming.workflows.domain import (
                            TenantQuotaExceeded,
                        )
                        raise TenantQuotaExceeded(
                            "Tenant active Job quota has been reached"
                        )

                if global_active_job_limit is not None:
                    active_provider_jobs = session.execute(
                        select(func.count()).select_from(JobRecord).where(
                            JobRecord.metadata_json[
                                "provider_contract_version"
                            ].as_string() == "v1",
                            JobRecord.state.in_([
                                JobState.QUEUED.value,
                                JobState.RUNNING.value,
                                JobState.CANCEL_REQUESTED.value,
                            ]),
                        )
                    ).scalar_one()
                    if active_provider_jobs >= global_active_job_limit:
                        raise ProviderAdmissionCapacityExceeded(
                            "Provider active Job capacity is saturated"
                        )

                # Validate the candidate identity only after idempotency
                # lookup. Replays may carry a newly generated candidate Job ID;
                # the immutable plan is compared after rebinding it to the
                # already accepted Job ID above, while new Jobs must match.
                if plan is not None and plan["job_id"] != job_id:
                    raise ValueError("execution plan job_id must match job_id")
                if any(
                        envelope.context.job_id != job_id
                        for envelope in secret_envelopes):
                    raise ValueError("secret envelope job_id must match job_id")

                if project_revision_id is not None:
                    project = session.execute(
                        select(CreativeProjectRecord).where(
                            CreativeProjectRecord.id == project_id,
                            CreativeProjectRecord.tenant_id
                            == owner_principal.tenant_id,
                        )
                    ).scalar_one_or_none()
                    revision = session.execute(
                        select(CreativeProjectRevisionRecord).where(
                            CreativeProjectRevisionRecord.id
                            == project_revision_id,
                            CreativeProjectRevisionRecord.project_id == project_id,
                            CreativeProjectRevisionRecord.tenant_id
                            == owner_principal.tenant_id,
                        )
                    ).scalar_one_or_none()
                    if project is None or revision is None:
                        from video_streaming.security import AuthorizationError
                        raise AuthorizationError(
                            "Resource not found or access denied"
                        )

                job = JobRecord(
                    id=job_id,
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    reference_id=reference_id or "",
                    owner_tenant_id=(
                        owner_principal.tenant_id if owner_principal else None
                    ),
                    project_id=project_id,
                    project_revision_id=project_revision_id,
                    owner_issuer=(
                        owner_principal.issuer if owner_principal else None
                    ),
                    owner_subject=(
                        owner_principal.subject if owner_principal else None
                    ),
                    state=JobState.QUEUED.value,
                    metadata_json=job_metadata,
                )
                workflow_id = new_id()
                workflow = WorkflowRecord(
                    id=workflow_id,
                    job_id=job_id,
                    name=workflow_name,
                    state=WorkflowState.QUEUED.value,
                    execution_backend=execution_backend,
                    dispatch_enabled=enqueue_dispatch,
                    workflow_version=(plan["workflow_version"] if plan else None),
                    execution_plan_schema_version=(plan["schema_version"] if plan else None),
                    execution_plan_fingerprint=plan_fingerprint,
                    execution_plan_json=plan,
                )
                session.add_all([job, workflow])
                if accepted_plan_outputs is not None:
                    session.add(PlanOutputsRecord(
                        workflow_id=workflow_id,
                        schema_version=2,
                        sha256=plan_outputs_fingerprint,
                        document_json=accepted_plan_outputs,
                    ))
                # Tenant cursor membership is created only in the same
                # transaction that inserts the first pending Outbox row below.
                # Parent rows, immutable plan and all stage projections commit
                # together; no accepted plan can exist without its stages.
                session.flush()
                _record_event(
                    session,
                    job_id,
                    workflow_id,
                    "JOB_CREATED",
                    from_state=None,
                    to_state=JobState.QUEUED.value,
                    payload={
                        "workflow_name": workflow_name,
                        "execution_plan_schema_version": (
                            plan["schema_version"] if plan else None
                        ),
                        "execution_plan_fingerprint": plan_fingerprint,
                        "plan_outputs_sha256": plan_outputs_fingerprint,
                        "plan_selection": plan_selection,
                    },
                )
                from video_streaming.workflows.operation_contracts import (
                    OPERATION_CONTRACTS,
                )

                stage_records = {}
                for index, spec in enumerate(stage_specs):
                    operation_contract = OPERATION_CONTRACTS.get(
                        spec["operation"]
                    )
                    stage_record = StageRecord(
                        id=new_id(),
                        workflow_id=workflow_id,
                        stage_key=spec["stage_key"],
                        operation=spec["operation"],
                        operation_contract_version=(
                            operation_contract.version if operation_contract else 1
                        ),
                        ordinal=spec.get("ordinal", index),
                        input_contract_json=spec.get("input", {}),
                        output_contract_json=spec.get("output", {}),
                    )
                    stage_records[stage_record.stage_key] = stage_record
                    session.add(stage_record)
                session.flush()

                if plan is not None:
                    plan_nodes = {
                        node["node_id"]: node for node in plan["nodes"]
                    }
                    for node in plan["nodes"]:
                        stage_record = stage_records[node["stage_key"]]
                        for dependency_node_id in node["depends_on"]:
                            dependency_node = plan_nodes[dependency_node_id]
                            dependency_stage = stage_records[
                                dependency_node["stage_key"]
                            ]
                            session.add(StageDependencyRecord(
                                workflow_id=workflow_id,
                                stage_id=stage_record.id,
                                depends_on_stage_id=dependency_stage.id,
                            ))

                for envelope in secret_envelopes:
                    context = envelope.context
                    session.add(JobSecretRecord(
                        secret_id=envelope.secret_id,
                        job_id=context.job_id,
                        tenant_id=context.tenant_id,
                        issuer=context.issuer,
                        subject=context.subject,
                        purpose=context.purpose,
                        version=1,
                        algorithm=envelope.algorithm,
                        nonce=envelope.nonce,
                        ciphertext=envelope.ciphertext,
                        wrapped_dek=envelope.wrapped_dek,
                        kms_key_id=envelope.kms_key_id,
                        status="ACTIVE",
                        created_at=datetime.fromisoformat(envelope.created_at),
                        expires_at=(
                            datetime.fromisoformat(envelope.expires_at)
                            if envelope.expires_at else None
                        ),
                    ))
                    _record_event(
                        session,
                        job_id,
                        workflow_id,
                        "JOB_SECRET_CREATED",
                        payload={
                            "secret_id": envelope.secret_id,
                            "purpose": context.purpose,
                            "version": 1,
                            "algorithm": envelope.algorithm,
                            "kms_key_id": envelope.kms_key_id,
                        },
                    )
                plan_nodes = plan["nodes"] if plan else []
                has_ungated_root = any(
                    not node["depends_on"] and "input_contract" not in node
                    for node in plan_nodes
                )
                if enqueue_dispatch and has_ungated_root:
                    from video_streaming.workflows.tracing import (
                        validate_trace_context,
                    )
                    trace_context = validate_trace_context(
                        (metadata or {}).get("trace_context")
                    )
                    session.add(OutboxRecord(
                        id=new_id(),
                        job_id=job_id,
                        workflow_id=workflow_id,
                        tenant_id=(
                            owner_principal.tenant_id
                            if owner_principal else "system"
                        ),
                        event_type="WORKFLOW_PLAN_DISPATCH",
                        schema_version=1,
                        plan_version=plan["workflow_version"],
                        plan_fingerprint=plan_fingerprint,
                        dedupe_key=outbox_dedupe_key,
                        payload_json={
                            "schema_version": 1,
                            "job_id": job_id,
                            "workflow_version": plan["workflow_version"],
                            "plan_fingerprint": plan_fingerprint,
                            **({"trace_context": trace_context} if trace_context else {}),
                        },
                        state="PENDING",
                        attempts=0,
                        available_at=utcnow(),
                    ))
                    _ensure_tenant_dispatch_cursor(session, job_id)
            return job_id, True
        except IntegrityError:
            # Concurrent duplicate submission: resolve through the unique
            # idempotency key, then compare the canonical request fingerprint.
            with self._session() as session:
                existing = session.execute(
                    select(JobRecord).where(
                        JobRecord.idempotency_key == idempotency_key
                    )
                ).scalar_one_or_none()
                if existing is None:
                    raise
                if existing.request_hash != request_hash:
                    raise IdempotencyConflict(
                        "Idempotency key was already used with a different request"
                    )
                if _plan_selection_from_job(existing) != plan_selection:
                    raise IdempotencyConflict(
                        "Idempotency key resolves to a different selected PlanOutputs v3 plan"
                    )
                if existing.owner_tenant_id is not None and owner_principal is None:
                    from video_streaming.security import AuthorizationError
                    raise AuthorizationError(
                        "Resource not found or access denied"
                    )
                if owner_principal is not None and (
                        existing.owner_tenant_id != owner_principal.tenant_id
                        or existing.owner_issuer != owner_principal.issuer
                        or existing.owner_subject != owner_principal.subject):
                    from video_streaming.security import AuthorizationError
                    raise AuthorizationError(
                        "Resource not found or access denied"
                    )
                if (
                        existing.project_id != project_id
                        or existing.project_revision_id != project_revision_id):
                    raise IdempotencyConflict(
                        "Idempotency key resolves to a different ProjectRevision pin"
                    )
                existing_workflow = session.execute(
                    select(WorkflowRecord).where(
                        WorkflowRecord.job_id == existing.id
                    )
                ).scalar_one()
                replay_plan = None
                if plan is not None:
                    replay_plan = deepcopy(plan)
                    replay_plan["job_id"] = existing.id
                    self._rebind_webhook_secret_references(
                        session, existing.id, replay_plan
                    )
                replay_fingerprint = (
                    execution_plan_sha256(replay_plan)
                    if replay_plan is not None else None
                )
                if (
                        replay_fingerprint is not None
                        and existing_workflow.execution_plan_fingerprint is not None
                        and existing_workflow.execution_plan_fingerprint != replay_fingerprint):
                    raise IdempotencyConflict(
                        "Idempotency key resolves to a different execution plan"
                    )
                for envelope in secret_envelopes:
                    existing_secret = session.execute(
                        select(JobSecretRecord).where(
                            JobSecretRecord.job_id == existing.id,
                            JobSecretRecord.purpose == envelope.context.purpose,
                            JobSecretRecord.status == "ACTIVE",
                            JobSecretRecord.deleted_at.is_(None),
                            (JobSecretRecord.expires_at.is_(None)
                             | (JobSecretRecord.expires_at > utcnow())),
                        )
                    ).scalar_one_or_none()
                    if existing_secret is None:
                        raise IdempotencyConflict(
                            "Concurrent replay did not persist the expected Job secret"
                        )
                return existing.id, False

    def backfill_tenant_dispatch_cursors(self, limit=1000):
        """Register active legacy tenants before switching to head-only claims.

        This is a bounded maintenance page. Repeat until it returns zero before
        enabling the head-only relay on a database with pre-existing Outbox rows.
        New Jobs register their tenant cursor atomically during create_job.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10000:
            raise ValueError("limit must be between 1 and 10000")
        now = utcnow()
        tenant_expr = func.coalesce(JobRecord.owner_tenant_id, "system")
        with self._session.begin() as session:
            missing = session.execute(
                select(tenant_expr)
                .select_from(OutboxRecord)
                .join(JobRecord, JobRecord.id == OutboxRecord.job_id)
                .outerjoin(
                    WorkflowTenantDispatchCursorRecord,
                    WorkflowTenantDispatchCursorRecord.tenant_id == tenant_expr,
                )
                .where(
                    WorkflowTenantDispatchCursorRecord.tenant_id.is_(None),
                    OutboxRecord.state.in_(("PENDING", "PROCESSING")),
                )
                .group_by(tenant_expr)
                .order_by(tenant_expr)
                .limit(limit)
            ).scalars().all()
            if not missing:
                return 0
            if session.bind.dialect.name == "postgresql":
                from sqlalchemy.dialects.postgresql import insert
            elif session.bind.dialect.name == "sqlite":
                from sqlalchemy.dialects.sqlite import insert
            else:
                raise RuntimeError(
                    "tenant-fair dispatch requires PostgreSQL or SQLite"
                )
            session.execute(
                insert(WorkflowTenantDispatchCursorRecord)
                .values([
                    {
                        "tenant_id": tenant_id,
                        "last_claimed_at": None,
                        "updated_at": now,
                    }
                    for tenant_id in missing
                ])
                .on_conflict_do_nothing(index_elements=["tenant_id"])
            )
            return len(missing)

    def claim_outbox_batch(
            self, owner, lease_ttl_seconds=30, limit=25, now=None,
            max_attempts=20):
        """Claim due Outbox rows with SKIP LOCKED and a one-time lease token.

        Tenant cursors are locked in one global tenant-ID order before any
        Outbox row lock. This deliberately serializes overlapping cursor
        windows, but prevents cross-window deadlocks and ensures no delivery
        lease starts before the final cursor-lock wait.
        """
        if not isinstance(owner, str) or not owner.strip() or len(owner) > 255:
            raise ValueError("owner must contain 1 to 255 characters")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        if (
                isinstance(max_attempts, bool)
                or not isinstance(max_attempts, int)
                or not 1 <= max_attempts <= 100):
            raise ValueError("max_attempts must be between 1 and 100")
        if (
                isinstance(lease_ttl_seconds, bool)
                or not isinstance(lease_ttl_seconds, (int, float))
                or not math.isfinite(float(lease_ttl_seconds))
                or not 1 <= lease_ttl_seconds <= 3600):
            raise ValueError("lease_ttl_seconds must be between 1 and 3600")
        explicit_now = now is not None
        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        claimed = []
        with self._session.begin() as session:
            active_due = select(OutboxRecord.id).where(
                OutboxRecord.tenant_id == WorkflowTenantDispatchCursorRecord.tenant_id,
                OutboxRecord.available_at <= now,
                or_(
                    OutboxRecord.state == "PENDING",
                    and_(
                        OutboxRecord.state == "PROCESSING",
                        OutboxRecord.lease_expires_at <= now,
                    ),
                ),
            ).exists()

            # Discover a bounded LRU cursor window without taking Outbox locks.
            candidate_tenant_ids = session.execute(
                select(WorkflowTenantDispatchCursorRecord.tenant_id)
                .where(active_due)
                .order_by(
                    WorkflowTenantDispatchCursorRecord.last_claimed_at.asc().nullsfirst(),
                    WorkflowTenantDispatchCursorRecord.tenant_id,
                )
                .limit(256)
            ).scalars().all()
            if not candidate_tenant_ids:
                return []

            # Discover exhausted leases independently of the bounded delivery
            # window. They are never delivery candidates, but must be retired
            # even when their tenant cursor is outside the current LRU window.
            # Seek directly to exhausted rows. A DISTINCT tenant query with a
            # LIMIT still scans an unbounded below-cap expired prefix.
            retirement_tenant_rows = session.execute(
                select(OutboxRecord.tenant_id)
                .where(
                    OutboxRecord.state == "PROCESSING",
                    OutboxRecord.lease_expires_at <= now,
                    OutboxRecord.attempts >= max_attempts,
                )
                .order_by(
                    OutboxRecord.attempts.desc(),
                    OutboxRecord.lease_expires_at,
                    OutboxRecord.created_at,
                    OutboxRecord.id,
                )
                .limit(1024)
            ).scalars().all()
            retirement_tenant_ids = sorted(set(retirement_tenant_rows))
            lock_tenant_ids = sorted(
                set(candidate_tenant_ids) | set(retirement_tenant_ids)
            )

            # Every relay takes the union of delivery and retirement cursor
            # locks in one global tenant-ID order before locking any Outbox
            # row. A waiting relay owns no Outbox locks, so overlapping
            # batches cannot form a cursor/Outbox cycle.
            locked_cursor_ids = session.execute(
                select(WorkflowTenantDispatchCursorRecord.tenant_id)
                .where(
                    WorkflowTenantDispatchCursorRecord.tenant_id.in_(
                        lock_tenant_ids
                    )
                )
                .order_by(WorkflowTenantDispatchCursorRecord.tenant_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalars().all()
            if set(retirement_tenant_ids) - set(locked_cursor_ids):
                raise InvalidStateTransition(
                    "exhausted Outbox lease has no registered tenant cursor"
                )

            # Refresh the cursor window after any lock wait. A preceding relay
            # may have advanced cursors and consumed the former tenant heads.
            claim_now = now if explicit_now else utcnow()
            active_due_after_lock = select(OutboxRecord.id).where(
                OutboxRecord.tenant_id == WorkflowTenantDispatchCursorRecord.tenant_id,
                OutboxRecord.available_at <= claim_now,
                or_(
                    OutboxRecord.state == "PENDING",
                    and_(
                        OutboxRecord.state == "PROCESSING",
                        OutboxRecord.lease_expires_at <= claim_now,
                    ),
                ),
            ).exists()
            active_cursor_rows = session.execute(
                select(WorkflowTenantDispatchCursorRecord)
                .where(
                    WorkflowTenantDispatchCursorRecord.tenant_id.in_(
                        candidate_tenant_ids
                    ),
                    active_due_after_lock,
                )
                .order_by(
                    WorkflowTenantDispatchCursorRecord.last_claimed_at.asc().nullsfirst(),
                    WorkflowTenantDispatchCursorRecord.tenant_id,
                )
                .execution_options(populate_existing=True)
            ).scalars().all()
            tenant_ids = [row.tenant_id for row in active_cursor_rows]
            if not tenant_ids:
                return []

            # Retire exhausted expired leases only after their tenant cursors
            # are locked, preserving the cursor-before-Outbox lock order.
            exhausted_rows = session.execute(
                select(OutboxRecord)
                .where(
                    OutboxRecord.tenant_id.in_(retirement_tenant_ids),
                    OutboxRecord.state == "PROCESSING",
                    OutboxRecord.lease_expires_at <= claim_now,
                    OutboxRecord.attempts >= max_attempts,
                )
                .order_by(
                    OutboxRecord.attempts.desc(),
                    OutboxRecord.lease_expires_at,
                    OutboxRecord.created_at,
                    OutboxRecord.id,
                )
                .limit(1024)
                .with_for_update(skip_locked=True)
            ).scalars().all()
            for exhausted in exhausted_rows:
                _record_event(
                    session,
                    exhausted.job_id,
                    exhausted.workflow_id,
                    "OUTBOX_LEASE_LOST",
                    payload={
                        "outbox_id": exhausted.id,
                        "attempt": exhausted.attempts,
                        "reason": "lease_expired",
                    },
                )
                exhausted.state = "DEAD"
                exhausted.locked_by = None
                exhausted.lock_token_hash = None
                exhausted.lease_expires_at = None
                exhausted.last_error = "lease_expired_retry_limit"
                exhausted.updated_at = claim_now
                self._mark_capacity_wakeup_dead_in_session(
                    session, exhausted, claim_now
                )
                _record_event(
                    session,
                    exhausted.job_id,
                    exhausted.workflow_id,
                    "OUTBOX_DEAD_LETTERED",
                    payload={
                        "outbox_id": exhausted.id,
                        "attempt": exhausted.attempts,
                        "error_code": exhausted.last_error,
                        "reason": "lease_expired",
                    },
                )

            def _queue_timestamp(value):
                # SQLite drops timezone metadata even when the application
                # wrote UTC-aware timestamps. PostgreSQL returns aware values;
                # restore UTC only for the SQLite test/runtime representation.
                if value is None:
                    return claim_now
                if value.tzinfo is None or value.utcoffset() is None:
                    return value.replace(tzinfo=timezone.utc)
                return value

            queued = []
            if session.bind.dialect.name == "postgresql":
                cursor_alias = aliased(WorkflowTenantDispatchCursorRecord)
                # Each state-specific top-four probe aligns with
                # ix_workflow_outbox_tenant_head; the UNION is bounded to eight
                # rows per tenant before the global top-four-per-tenant filter.
                pending_heads = (
                    select(
                        OutboxRecord.id.label("outbox_id"),
                        OutboxRecord.tenant_id.label("tenant_id"),
                        OutboxRecord.created_at.label("created_at"),
                        OutboxRecord.available_at.label("available_at"),
                    )
                    .where(
                        OutboxRecord.tenant_id == cursor_alias.tenant_id,
                        OutboxRecord.state == "PENDING",
                        OutboxRecord.available_at <= claim_now,
                    )
                    .order_by(
                        OutboxRecord.available_at,
                        OutboxRecord.created_at,
                        OutboxRecord.id,
                    )
                    .limit(4)
                    .lateral()
                )
                expired_heads = (
                    select(
                        OutboxRecord.id.label("outbox_id"),
                        OutboxRecord.tenant_id.label("tenant_id"),
                        OutboxRecord.created_at.label("created_at"),
                        OutboxRecord.available_at.label("available_at"),
                    )
                    .where(
                        OutboxRecord.tenant_id == cursor_alias.tenant_id,
                        OutboxRecord.state == "PROCESSING",
                        OutboxRecord.available_at <= claim_now,
                        OutboxRecord.lease_expires_at <= claim_now,
                    )
                    .where(OutboxRecord.attempts < max_attempts)
                    .order_by(
                        OutboxRecord.available_at,
                        OutboxRecord.created_at,
                        OutboxRecord.id,
                    )
                    .limit(4)
                    .lateral()
                )
                pending_rows = (
                    select(
                        pending_heads.c.outbox_id,
                        pending_heads.c.tenant_id,
                        pending_heads.c.created_at,
                        pending_heads.c.available_at,
                    )
                    .select_from(cursor_alias)
                    .join(pending_heads, true())
                    .where(cursor_alias.tenant_id.in_(tenant_ids))
                )
                expired_rows = (
                    select(
                        expired_heads.c.outbox_id,
                        expired_heads.c.tenant_id,
                        expired_heads.c.created_at,
                        expired_heads.c.available_at,
                    )
                    .select_from(cursor_alias)
                    .join(expired_heads, true())
                    .where(cursor_alias.tenant_id.in_(tenant_ids))
                )
                bounded_heads = union_all(
                    pending_rows, expired_rows
                ).subquery()
                ranked_heads = (
                    select(
                        bounded_heads.c.outbox_id,
                        bounded_heads.c.tenant_id,
                        bounded_heads.c.created_at,
                        bounded_heads.c.available_at,
                        func.row_number().over(
                            partition_by=bounded_heads.c.tenant_id,
                            order_by=(
                                bounded_heads.c.available_at,
                                bounded_heads.c.created_at,
                                bounded_heads.c.outbox_id,
                            ),
                        ).label("head_rank"),
                    )
                    .subquery()
                )
                head_rows = session.execute(
                    select(
                        ranked_heads.c.outbox_id,
                        ranked_heads.c.tenant_id,
                        ranked_heads.c.created_at,
                    )
                    .where(ranked_heads.c.head_rank <= 4)
                    .order_by(
                        ranked_heads.c.tenant_id,
                        ranked_heads.c.created_at,
                        ranked_heads.c.outbox_id,
                    )
                ).all()
                queued = [
                    SimpleNamespace(
                        tenant_id=row.tenant_id,
                        job_id=row.outbox_id,
                        enqueued_at=_queue_timestamp(row.created_at),
                        deadline_at=None,
                    )
                    for row in head_rows
                ]
            else:
                # SQLite fallback for unit tests; production PostgreSQL uses
                # the bounded state-specific LATERAL probes above.
                for tenant_id in tenant_ids:
                    tenant_heads = session.execute(
                        select(OutboxRecord)
                        .where(
                            OutboxRecord.tenant_id == tenant_id,
                            OutboxRecord.available_at <= claim_now,
                            or_(
                                OutboxRecord.state == "PENDING",
                                and_(
                                    OutboxRecord.state == "PROCESSING",
                                    OutboxRecord.lease_expires_at <= claim_now,
                                    OutboxRecord.attempts < max_attempts,
                                ),
                            ),
                        )
                        .order_by(
                            OutboxRecord.available_at,
                            OutboxRecord.created_at,
                            OutboxRecord.id,
                        )
                        .limit(4)
                    ).scalars().all()
                    queued.extend(
                        SimpleNamespace(
                            tenant_id=tenant_id,
                            job_id=row.id,
                            enqueued_at=_queue_timestamp(row.created_at),
                            deadline_at=None,
                        )
                        for row in tenant_heads
                    )

            tenant_by_job_id = {
                item.job_id: item.tenant_id for item in queued
            }
            cursor_by_tenant = {
                row.tenant_id: row for row in active_cursor_rows
            }
            tenant_priority = {
                row.tenant_id: index
                for index, row in enumerate(active_cursor_rows)
            }
            cursor_times = [
                _queue_timestamp(row.last_claimed_at)
                for row in active_cursor_rows
                if row.last_claimed_at is not None
            ]
            cursor_tick = claim_now
            if len(active_cursor_rows) > 1 and cursor_times:
                cursor_tick = max(
                    cursor_tick,
                    max(cursor_times) + timedelta(microseconds=1),
                )
            ordered_ids = [
                item.job_id
                for item in fair_queue_order(
                    queued, tenant_priority=tenant_priority
                )
            ]
            if not ordered_ids:
                return []

            # The CASE expression preserves fair delivery order while letting
            # PostgreSQL lock at most the caller's limit in one ordered query.
            order_rank = case(
                {outbox_id: index for index, outbox_id in enumerate(ordered_ids)},
                value=OutboxRecord.id,
                else_=len(ordered_ids),
            )
            locked = session.execute(
                select(OutboxRecord)
                .where(
                    OutboxRecord.id.in_(ordered_ids),
                    OutboxRecord.available_at <= claim_now,
                    or_(
                        OutboxRecord.state == "PENDING",
                        and_(
                            OutboxRecord.state == "PROCESSING",
                            OutboxRecord.lease_expires_at <= claim_now,
                            OutboxRecord.attempts < max_attempts,
                        ),
                    ),
                )
                .order_by(order_rank, OutboxRecord.id)
                .limit(limit)
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            ).scalars().all()

            for row in locked:
                if row.state == "PROCESSING":
                    _record_event(
                        session,
                        row.job_id,
                        row.workflow_id,
                        "OUTBOX_LEASE_LOST",
                        payload={
                            "outbox_id": row.id,
                            "attempt": row.attempts,
                            "reason": "lease_expired",
                        },
                    )
                if (
                        row.state == "PROCESSING"
                        and row.attempts >= max_attempts):
                    row.state = "DEAD"
                    row.locked_by = None
                    row.lock_token_hash = None
                    row.lease_expires_at = None
                    row.last_error = "lease_expired_retry_limit"
                    row.updated_at = claim_now
                    self._mark_capacity_wakeup_dead_in_session(
                        session, row, claim_now
                    )
                    _record_event(
                        session,
                        row.job_id,
                        row.workflow_id,
                        "OUTBOX_DEAD_LETTERED",
                        payload={
                            "outbox_id": row.id,
                            "attempt": row.attempts,
                            "error_code": row.last_error,
                            "reason": "lease_expired",
                        },
                    )
                    continue

                tenant_cursor = cursor_by_tenant.get(row.tenant_id)
                lease_now = now if explicit_now else utcnow()
                if tenant_cursor is not None:
                    previous_claimed_at = (
                        _queue_timestamp(tenant_cursor.last_claimed_at)
                        if tenant_cursor.last_claimed_at is not None
                        else None
                    )
                    increment = (
                        timedelta(microseconds=1)
                        if len(active_cursor_rows) > 1 else timedelta(0)
                    )
                    cursor_tick = max(
                        lease_now,
                        cursor_tick,
                        (
                            previous_claimed_at + increment
                            if previous_claimed_at is not None
                            else cursor_tick
                        ),
                    )
                    tenant_cursor.last_claimed_at = cursor_tick
                    tenant_cursor.updated_at = cursor_tick
                    if len(active_cursor_rows) > 1:
                        cursor_tick += timedelta(microseconds=1)

                token = secrets.token_urlsafe(32)
                row.state = "PROCESSING"
                row.locked_by = owner.strip()
                row.lock_token_hash = hashlib.sha256(
                    token.encode("utf-8")
                ).hexdigest()
                row.lease_expires_at = lease_now + timedelta(
                    seconds=float(lease_ttl_seconds)
                )
                row.attempts += 1
                row.updated_at = lease_now
                _record_event(
                    session,
                    row.job_id,
                    row.workflow_id,
                    "OUTBOX_CLAIMED",
                    payload={
                        "outbox_id": row.id,
                        "attempt": row.attempts,
                        "lease_expires_at": row.lease_expires_at.isoformat(),
                    },
                )
                claimed.append({
                    "id": row.id,
                    "job_id": row.job_id,
                    "workflow_id": row.workflow_id,
                    "event_type": row.event_type,
                    "schema_version": row.schema_version,
                    "plan_version": row.plan_version,
                    "plan_fingerprint": row.plan_fingerprint,
                    "payload": row.payload_json,
                    "attempts": row.attempts,
                    "lease_token": token,
                    "lease_expires_at": row.lease_expires_at.isoformat(),
                })
        return claimed

    def mark_outbox_published(self, outbox_id, lease_token, now=None):
        """Acknowledge only while the caller still owns an unexpired lease."""
        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        digest = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            row = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.id == outbox_id
                ).with_for_update()
            ).scalar_one_or_none()
            lease_expires_at = (
                row.lease_expires_at if row is not None else None
            )
            if (
                    lease_expires_at is not None
                    and (
                        lease_expires_at.tzinfo is None
                        or lease_expires_at.utcoffset() is None
                    )):
                lease_expires_at = lease_expires_at.replace(tzinfo=timezone.utc)
            if (
                    row is None
                    or row.state != "PROCESSING"
                    or lease_expires_at is None
                    or lease_expires_at <= now
                    or not hmac.compare_digest(row.lock_token_hash or "", digest)):
                return False
            row.state = "PUBLISHED"
            row.published_at = now
            row.updated_at = now
            row.locked_by = None
            row.lock_token_hash = None
            row.lease_expires_at = None
            row.last_error = None
            _record_event(
                session,
                row.job_id,
                row.workflow_id,
                "OUTBOX_PUBLISHED",
                payload={"outbox_id": row.id, "attempt": row.attempts},
            )
            return True

    def record_outbox_lease_lost(self, outbox_id, reason, now=None):
        """Append a bounded audit event when a relay observes a stale claim.

        This records the observation without changing the row: a different
        relay may already own the current lease. Raw lease tokens and exception
        text are never persisted.
        """
        allowed_reasons = {
            "cancellation_claim_lost",
            "publish_ack_claim_lost",
            "retry_claim_lost",
        }
        if reason not in allowed_reasons:
            raise ValueError("unsupported outbox lease-loss reason")
        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        with self._session.begin() as session:
            row = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.id == outbox_id
                ).with_for_update()
            ).scalar_one_or_none()
            if row is None:
                return False
            _record_event(
                session,
                row.job_id,
                row.workflow_id,
                "OUTBOX_LEASE_LOST",
                payload={
                    "outbox_id": row.id,
                    "attempt": row.attempts,
                    "reason": reason,
                    "observed_state": row.state,
                },
            )
            return True

    def get_outbox_telemetry(self, now=None, statement_timeout_ms=2000):
        """Return one bounded-cardinality snapshot for Prometheus exposition."""
        if (
                isinstance(statement_timeout_ms, bool)
                or not isinstance(statement_timeout_ms, int)
                or not 1 <= statement_timeout_ms <= 30000):
            raise ValueError("statement_timeout_ms must be between 1 and 30000")
        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        state_names = ("PENDING", "PROCESSING", "PUBLISHED", "DEAD", "CANCELLED")
        outcome_events = {
            "publish": "OUTBOX_PUBLISHED",
            "retry": "OUTBOX_RETRY_SCHEDULED",
            "dead_letter": "OUTBOX_DEAD_LETTERED",
            "cancel": "OUTBOX_CANCELLED_BEFORE_DISPATCH",
            "lease_loss": "OUTBOX_LEASE_LOST",
            "manual_replay": "OUTBOX_MANUAL_REPLAY_REQUESTED",
        }
        with self._session.begin() as session:
            if session.bind.dialect.name == "postgresql":
                session.execute(
                    text("SELECT set_config('statement_timeout', :timeout, true)"),
                    {"timeout": "{}ms".format(statement_timeout_ms)},
                )
            state_rows = session.execute(
                select(OutboxRecord.state, func.count(OutboxRecord.id))
                .group_by(OutboxRecord.state)
            ).all()
            state_counts = {state: int(count) for state, count in state_rows}
            oldest = session.execute(
                select(func.min(OutboxRecord.created_at)).where(
                    OutboxRecord.state == "PENDING"
                )
            ).scalar_one_or_none()
            if oldest is not None and (
                    oldest.tzinfo is None or oldest.utcoffset() is None):
                oldest = oldest.replace(tzinfo=timezone.utc)
            event_rows = session.execute(
                select(
                    WorkflowEventRecord.event_type,
                    func.count(WorkflowEventRecord.id),
                ).where(
                    WorkflowEventRecord.event_type.in_(
                        tuple(outcome_events.values())
                    )
                ).group_by(WorkflowEventRecord.event_type)
            ).all()
            event_counts = {event_type: int(count) for event_type, count in event_rows}
            receipt_rows = session.execute(
                select(
                    AttemptTerminationReceiptRecord.outcome,
                    func.count(AttemptTerminationReceiptRecord.id),
                ).group_by(AttemptTerminationReceiptRecord.outcome)
            ).all()
            receipt_counts = {
                outcome: int(count) for outcome, count in receipt_rows
            }
            supervisor_reconciliations = session.execute(
                select(func.count(WorkflowEventRecord.id)).where(
                    WorkflowEventRecord.event_type
                    == "CAPACITY_RECONCILED_BY_RECEIPT"
                )
            ).scalar_one()
        return {
            "states": {
                name.lower(): state_counts.get(name, 0)
                for name in state_names
            },
            "oldest_pending_age_seconds": (
                max(0.0, (now - oldest).total_seconds())
                if oldest is not None else None
            ),
            "outcomes": {
                label: event_counts.get(event_type, 0)
                for label, event_type in outcome_events.items()
            },
            "termination_receipts": {
                outcome: receipt_counts.get(outcome, 0)
                for outcome in ("NATURAL_EXIT", "CGROUP_KILL", "SUPERVISOR_RESTART")
            },
            "supervisor_reconciliations_total": int(supervisor_reconciliations or 0),
            "last_success_timestamp_seconds": now.timestamp(),
        }

    def get_upload_admission_telemetry(self, now=None, statement_timeout_ms=2000):
        """Return bounded-cardinality upload admission metrics and recent waits."""
        if (
            isinstance(statement_timeout_ms, bool)
            or not isinstance(statement_timeout_ms, int)
            or not 1 <= statement_timeout_ms <= 30000
        ):
            raise ValueError("statement_timeout_ms must be between 1 and 30000")
        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")

        # Import lazily to avoid the repository/ingestion service import cycle.
        from video_streaming.workflows.incremental_ingestion import (
            UploadAdmissionRequestRecord,
        )

        state_names = (
            "QUEUED", "RESERVED", "RECONCILE_REQUIRED",
            "RELEASED", "EXPIRED", "CANCELLED",
        )
        rejection_reasons = (
            "global_queue_full",
            "tenant_queue_full",
            "queue_deadline_expired",
            "admission_wait_deadline_expired",
        )
        with self._session.begin() as session:
            if session.bind.dialect.name == "postgresql":
                session.execute(
                    text("SELECT set_config('statement_timeout', :timeout, true)"),
                    {"timeout": "{}ms".format(statement_timeout_ms)},
                )
            state_rows = session.execute(
                select(
                    UploadAdmissionRequestRecord.state,
                    func.count(UploadAdmissionRequestRecord.id),
                ).group_by(UploadAdmissionRequestRecord.state)
            ).all()
            state_counts = {
                state: int(count) for state, count in state_rows
            }
            oldest = session.execute(
                select(func.min(UploadAdmissionRequestRecord.created_at)).where(
                    UploadAdmissionRequestRecord.state == "QUEUED"
                )
            ).scalar_one_or_none()
            if oldest is not None and (
                oldest.tzinfo is None or oldest.utcoffset() is None
            ):
                oldest = oldest.replace(tzinfo=timezone.utc)

            rejection_rows = session.execute(
                select(
                    UploadAdmissionRequestRecord.last_error,
                    func.count(UploadAdmissionRequestRecord.id),
                )
                .where(
                    UploadAdmissionRequestRecord.last_error.in_(rejection_reasons)
                )
                .group_by(UploadAdmissionRequestRecord.last_error)
            ).all()
            rejection_counts = {
                reason: int(count) for reason, count in rejection_rows
            }

            total_requests = session.execute(
                select(func.count(UploadAdmissionRequestRecord.id))
            ).scalar_one()
            reserved_requests = session.execute(
                select(func.count(UploadAdmissionRequestRecord.id)).where(
                    UploadAdmissionRequestRecord.reserved_at.isnot(None)
                )
            ).scalar_one()
            outcome_rows = session.execute(
                select(
                    UploadAdmissionRequestRecord.state,
                    func.count(UploadAdmissionRequestRecord.id),
                )
                .where(
                    UploadAdmissionRequestRecord.state.in_(
                        ("RELEASED", "EXPIRED", "CANCELLED", "RECONCILE_REQUIRED")
                    )
                )
                .group_by(UploadAdmissionRequestRecord.state)
            ).all()
            outcome_counts = {
                state: int(count) for state, count in outcome_rows
            }

            recent_rows = session.execute(
                select(
                    UploadAdmissionRequestRecord.created_at,
                    UploadAdmissionRequestRecord.reserved_at,
                    UploadAdmissionRequestRecord.upload_started_at,
                )
                .where(
                    or_(
                        UploadAdmissionRequestRecord.reserved_at.isnot(None),
                        UploadAdmissionRequestRecord.upload_started_at.isnot(None),
                    )
                )
                .order_by(UploadAdmissionRequestRecord.updated_at.desc())
                .limit(1000)
            ).all()

        def _as_utc(value):
            if value is not None and (
                value.tzinfo is None or value.utcoffset() is None
            ):
                return value.replace(tzinfo=timezone.utc)
            return value

        queue_wait_samples = []
        admission_wait_samples = []
        for created_at, reserved_at, upload_started_at in recent_rows:
            created_at = _as_utc(created_at)
            reserved_at = _as_utc(reserved_at)
            upload_started_at = _as_utc(upload_started_at)
            if reserved_at is not None:
                queue_wait_samples.append(
                    max(0.0, (reserved_at - created_at).total_seconds())
                )
            if upload_started_at is not None:
                admission_wait_samples.append(
                    max(0.0, (upload_started_at - created_at).total_seconds())
                )

        def _sample_quantile(samples, quantile):
            if not samples:
                return None
            ordered = sorted(samples)
            index = max(0, min(len(ordered) - 1, int(
                (len(ordered) * quantile) + 0.999999
            ) - 1))
            return ordered[index]

        states = {
            name.lower(): state_counts.get(name, 0)
            for name in state_names
        }
        return {
            "states": states,
            "queue_depth": states["queued"],
            "active_reservations": (
                states["reserved"] + states["reconcile_required"]
            ),
            "oldest_queue_age_seconds": (
                max(0.0, (now - oldest).total_seconds())
                if oldest is not None else None
            ),
            "queue_wait_p50_seconds": _sample_quantile(queue_wait_samples, 0.50),
            "queue_wait_p95_seconds": _sample_quantile(queue_wait_samples, 0.95),
            "queue_wait_sample_count": len(queue_wait_samples),
            "admission_wait_p50_seconds": _sample_quantile(admission_wait_samples, 0.50),
            "admission_wait_p95_seconds": _sample_quantile(admission_wait_samples, 0.95),
            "admission_wait_sample_count": len(admission_wait_samples),
            "rejections": {
                reason: rejection_counts.get(reason, 0)
                for reason in rejection_reasons
            },
            "outcomes": {
                "enqueued": int(total_requests or 0),
                "reserved": int(reserved_requests or 0),
                "released": outcome_counts.get("RELEASED", 0),
                "expired": outcome_counts.get("EXPIRED", 0),
                "cancelled": outcome_counts.get("CANCELLED", 0),
                "reconcile_required": outcome_counts.get(
                    "RECONCILE_REQUIRED", 0
                ),
            },
            "last_success_timestamp_seconds": now.timestamp(),
        }

    def get_upload_admission_tenant_stats(
        self, tenant_key=None, limit=100, statement_timeout_ms=2000
    ):
        """Return durable per-tenant state/reason counts; never used as metric labels."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        if (
            isinstance(statement_timeout_ms, bool)
            or not isinstance(statement_timeout_ms, int)
            or not 1 <= statement_timeout_ms <= 30000
        ):
            raise ValueError("statement_timeout_ms must be between 1 and 30000")
        if tenant_key is not None and (
            not isinstance(tenant_key, str)
            or not tenant_key.strip()
            or len(tenant_key) > 264
        ):
            raise ValueError("tenant_key must be a non-empty bounded string")

        from video_streaming.workflows.incremental_ingestion import (
            UploadAdmissionRequestRecord,
        )

        query = select(
            UploadAdmissionRequestRecord.tenant_key,
            UploadAdmissionRequestRecord.state,
            UploadAdmissionRequestRecord.last_error,
            func.count(UploadAdmissionRequestRecord.id),
        )
        if tenant_key is not None:
            selected_tenants = select(
                UploadAdmissionRequestRecord.tenant_key
            ).where(
                UploadAdmissionRequestRecord.tenant_key == tenant_key
            ).distinct()
        else:
            selected_tenants = (
                select(UploadAdmissionRequestRecord.tenant_key)
                .distinct()
                .order_by(UploadAdmissionRequestRecord.tenant_key.asc())
                .limit(limit)
            )
        query = (
            query.where(
                UploadAdmissionRequestRecord.tenant_key.in_(
                    selected_tenants
                )
            )
            .group_by(
                UploadAdmissionRequestRecord.tenant_key,
                UploadAdmissionRequestRecord.state,
                UploadAdmissionRequestRecord.last_error,
            )
            .order_by(
                UploadAdmissionRequestRecord.tenant_key.asc(),
                UploadAdmissionRequestRecord.state.asc(),
                UploadAdmissionRequestRecord.last_error.asc(),
            )
        )
        with self._session.begin() as session:
            if session.bind.dialect.name == "postgresql":
                session.execute(
                    text("SELECT set_config('statement_timeout', :timeout, true)"),
                    {"timeout": "{}ms".format(statement_timeout_ms)},
                )
            rows = session.execute(query).all()

        tenants = {}
        for key, state, reason, count in rows:
            item = tenants.setdefault(
                key, {"tenant_key": key, "states": {}, "rejections": {}}
            )
            state_name = state.lower()
            item["states"][state_name] = (
                item["states"].get(state_name, 0) + int(count)
            )
            if reason:
                item["rejections"][reason] = (
                    item["rejections"].get(reason, 0) + int(count)
                )
        return list(tenants.values())

    def cancel_outbox_if_job_cancelled(self, outbox_id, lease_token, now=None):
        """Suppress dispatch when durable Job cancellation won before publish.

        Return CANCELLED, NOT_CANCELLED, or LEASE_LOST so the relay never
        publishes after losing its fenced claim. The Job row is read under
        lock; the consumer still rechecks Job state to cover a cancellation
        racing after this transaction commits.
        """
        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        digest = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            row = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.id == outbox_id
                ).with_for_update()
            ).scalar_one_or_none()
            lease_expires_at = row.lease_expires_at if row is not None else None
            if lease_expires_at is not None and (
                    lease_expires_at.tzinfo is None
                    or lease_expires_at.utcoffset() is None):
                lease_expires_at = lease_expires_at.replace(tzinfo=timezone.utc)
            if (
                    row is None
                    or row.state != "PROCESSING"
                    or lease_expires_at is None
                    or lease_expires_at <= now
                    or not hmac.compare_digest(row.lock_token_hash or "", digest)):
                return "LEASE_LOST"

            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == row.job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None or job.state != JobState.CANCELLED.value:
                return "NOT_CANCELLED"

            row.state = "CANCELLED"
            row.updated_at = now
            row.last_error = "job_cancelled_before_dispatch"
            row.locked_by = None
            row.lock_token_hash = None
            row.lease_expires_at = None
            _record_event(
                session,
                row.job_id,
                row.workflow_id,
                "OUTBOX_CANCELLED_BEFORE_DISPATCH",
                payload={"outbox_id": row.id, "attempt": row.attempts},
            )
            return "CANCELLED"

    @staticmethod
    def _mark_capacity_wakeup_dead_in_session(session, row, now):
        """Fence the matching Stage generation as soon as its wake-up dies."""
        dedupe_key = getattr(row, "dedupe_key", None)
        if not isinstance(dedupe_key, str) or not dedupe_key.startswith(
                "workflow.capacity_retry:"):
            return False
        key_parts = dedupe_key.split(":")
        if len(key_parts) != 6:
            return False
        try:
            wakeup_version = int(key_parts[3])
            wakeup_deferrals = int(key_parts[4])
        except (TypeError, ValueError):
            return False
        stage = session.execute(
            select(StageRecord)
            .where(
                StageRecord.id == key_parts[2],
                StageRecord.workflow_id == row.workflow_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if (
            stage is None
            or stage.version != wakeup_version
            or int(stage.capacity_deferral_count or 0) != wakeup_deferrals
            or stage.capacity_deferral_stage_version != wakeup_version
        ):
            return False
        if stage.capacity_wakeup_dead_at is None:
            stage.capacity_wakeup_dead_at = now
            stage.updated_at = now
        return True

    def retry_outbox(
            self, outbox_id, lease_token, error_code,
            delay_seconds, max_attempts=20, now=None, return_status=False):
        """Release a failed delivery for bounded exponential retry or dead-letter."""
        if (
                isinstance(delay_seconds, bool)
                or not isinstance(delay_seconds, (int, float))
                or not math.isfinite(float(delay_seconds))
                or delay_seconds < 0
                or delay_seconds > 86400):
            raise ValueError("delay_seconds must be between 0 and 86400")
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        digest = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        with self._session.begin() as session:
            row = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.id == outbox_id
                ).with_for_update()
            ).scalar_one_or_none()
            lease_expires_at = (
                row.lease_expires_at if row is not None else None
            )
            if (
                    lease_expires_at is not None
                    and (
                        lease_expires_at.tzinfo is None
                        or lease_expires_at.utcoffset() is None
                    )):
                lease_expires_at = lease_expires_at.replace(tzinfo=timezone.utc)
            if (
                    row is None
                    or row.state != "PROCESSING"
                    or lease_expires_at is None
                    or lease_expires_at <= now
                    or not hmac.compare_digest(row.lock_token_hash or "", digest)):
                return "LEASE_LOST" if return_status else False
            row.state = "DEAD" if row.attempts >= max_attempts else "PENDING"
            row.available_at = now + timedelta(seconds=float(delay_seconds))
            row.updated_at = now
            row.last_error = re.sub(
                r"[^A-Za-z0-9_.-]", "_", str(error_code or "dispatch_error")
            )[:128]
            row.locked_by = None
            row.lock_token_hash = None
            row.lease_expires_at = None
            if row.state == "DEAD":
                self._mark_capacity_wakeup_dead_in_session(session, row, now)
            _record_event(
                session,
                row.job_id,
                row.workflow_id,
                (
                    "OUTBOX_RETRY_SCHEDULED"
                    if row.state == "PENDING"
                    else "OUTBOX_DEAD_LETTERED"
                ),
                payload={
                    "outbox_id": row.id,
                    "attempt": row.attempts,
                    "error_code": row.last_error,
                    "available_at": row.available_at.isoformat(),
                },
            )
            status = row.state
            return status if return_status else status == "PENDING"

    def list_outbox(self, state="DEAD", limit=100):
        """List bounded non-secret relay records for operator inspection."""
        if state not in ("PENDING", "PROCESSING", "PUBLISHED", "DEAD", "CANCELLED"):
            raise ValueError("unsupported outbox state")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self._session() as session:
            rows = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.state == state
                ).order_by(
                    OutboxRecord.updated_at,
                    OutboxRecord.created_at,
                    OutboxRecord.id,
                ).limit(limit)
            ).scalars().all()
            return [{
                "id": row.id,
                "job_id": row.job_id,
                "workflow_id": row.workflow_id,
                "state": row.state,
                "attempts": row.attempts,
                "available_at": row.available_at.isoformat(),
                "last_error": row.last_error,
            } for row in rows]

    def count_active_provider_jobs(self):
        """Return the bounded-admission usage count for provider-v1 Jobs."""
        with self._session() as session:
            count = session.execute(
                select(func.count()).select_from(JobRecord).where(
                    JobRecord.metadata_json[
                        "provider_contract_version"
                    ].as_string() == "v1",
                    JobRecord.state.in_([
                        JobState.QUEUED.value,
                        JobState.RUNNING.value,
                        JobState.CANCEL_REQUESTED.value,
                    ]),
                )
            ).scalar_one()
        return int(count)

    def get_outbox_metrics(self, now=None):
        """Return bounded-cardinality relay health counters and pending age."""
        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        with self._session() as session:
            grouped = session.execute(
                select(OutboxRecord.state, func.count(OutboxRecord.id))
                .group_by(OutboxRecord.state)
            ).all()
            counts = {state: int(count) for state, count in grouped}
            oldest = session.execute(
                select(func.min(OutboxRecord.created_at)).where(
                    OutboxRecord.state == "PENDING"
                )
            ).scalar_one_or_none()
            if oldest is not None and (
                    oldest.tzinfo is None or oldest.utcoffset() is None):
                oldest = oldest.replace(tzinfo=timezone.utc)
            return {
                "pending": counts.get("PENDING", 0),
                "processing": counts.get("PROCESSING", 0),
                "published": counts.get("PUBLISHED", 0),
                "dead": counts.get("DEAD", 0),
                "cancelled": counts.get("CANCELLED", 0),
                "oldest_pending_age_seconds": (
                    max(0, int((now - oldest).total_seconds()))
                    if oldest is not None else None
                ),
            }

    def replay_dead_outbox(self, outbox_id, operator_id, reason, now=None):
        """Audited manual replay of one dead row; authorization is caller-owned.

        This low-level method must only be exposed through an authenticated,
        permission-checked operator action. The operator identity and reason
        are persisted as a durable event.
        """
        if not isinstance(operator_id, str) or not operator_id.strip() or len(operator_id) > 255:
            raise ValueError("operator_id must contain 1 to 255 characters")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1024:
            raise ValueError("reason must contain 1 to 1024 characters")
        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        with self._session.begin() as session:
            row = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.id == outbox_id
                ).with_for_update()
            ).scalar_one_or_none()
            if row is None or row.state != "DEAD":
                return False
            replayed_stage = None
            if row.dedupe_key.startswith("workflow.capacity_retry:"):
                key_parts = row.dedupe_key.split(":")
                if len(key_parts) == 6:
                    replayed_stage = session.execute(
                        select(StageRecord)
                        .where(
                            StageRecord.id == key_parts[2],
                            StageRecord.workflow_id == row.workflow_id,
                        )
                        .with_for_update()
                    ).scalar_one_or_none()
                    if replayed_stage is None:
                        raise InvalidStateTransition(
                            "capacity retry wake-up Stage no longer exists"
                        )
                    try:
                        wakeup_version = int(key_parts[3])
                        wakeup_deferrals = int(key_parts[4])
                    except (TypeError, ValueError):
                        raise InvalidStateTransition(
                            "capacity retry wake-up identity is invalid"
                        )
                    if (
                            replayed_stage.version != wakeup_version
                            or int(replayed_stage.capacity_deferral_count or 0)
                            != wakeup_deferrals
                            or replayed_stage.capacity_deferral_stage_version
                            != replayed_stage.version):
                        raise InvalidStateTransition(
                            "capacity retry wake-up belongs to a stale Stage generation"
                        )
            row.state = "PENDING"
            row.attempts = 0
            row.available_at = now
            row.updated_at = now
            row.last_error = None
            row.locked_by = None
            row.lock_token_hash = None
            row.lease_expires_at = None
            if replayed_stage is not None:
                replayed_stage.capacity_wakeup_dead_at = None
                replayed_stage.capacity_retry_scan_after = None
                replayed_stage.updated_at = now
            _ensure_tenant_dispatch_cursor(session, row.job_id, now=now)
            _record_event(
                session,
                row.job_id,
                row.workflow_id,
                "OUTBOX_MANUAL_REPLAY_REQUESTED",
                stage_id=replayed_stage.id if replayed_stage is not None else None,
                payload={
                    "outbox_id": row.id,
                    "operator_id": operator_id.strip(),
                    "reason": reason.strip(),
                    "capacity_retry_wakeup": replayed_stage is not None,
                },
            )
            return True

    def get_outbox_snapshot(self, outbox_id):
        """Return non-secret operational metadata for one outbox delivery."""
        with self._session() as session:
            row = session.get(OutboxRecord, outbox_id)
            if row is None:
                return None
            return {
                "id": row.id,
                "job_id": row.job_id,
                "workflow_id": row.workflow_id,
                "event_type": row.event_type,
                "schema_version": row.schema_version,
                "plan_version": row.plan_version,
                "plan_fingerprint": row.plan_fingerprint,
                "dedupe_key": row.dedupe_key,
                "state": row.state,
                "attempts": row.attempts,
                "available_at": row.available_at.isoformat(),
                "published_at": (
                    row.published_at.isoformat() if row.published_at else None
                ),
                "last_error": row.last_error,
            }

    def get_job_secret_envelope(
            self, job_id, principal, purpose, now=None):
        """Return encrypted material only after exact Job-owner authorization.

        Plaintext decryption remains the responsibility of the internal
        delivery adapter. This method never returns or logs secret contents.
        """
        from video_streaming.security import AuthorizationError
        from video_streaming.security.secret_store import (
            SecretContext,
            SecretEnvelope,
        )

        if purpose != "webhook.callback":
            raise ValueError("unsupported Job secret purpose")
        self.authorize_job_access(
            job_id, principal, "video.jobs:callback:resolve"
        )
        current = now or utcnow()
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("now must be timezone-aware")

        with self._session() as session:
            record = session.execute(
                select(JobSecretRecord).where(
                    JobSecretRecord.job_id == job_id,
                    JobSecretRecord.tenant_id == principal.tenant_id,
                    JobSecretRecord.issuer == principal.issuer,
                    JobSecretRecord.subject == principal.subject,
                    JobSecretRecord.purpose == purpose,
                    JobSecretRecord.status == "ACTIVE",
                    JobSecretRecord.deleted_at.is_(None),
                )
            ).scalar_one_or_none()
            if record is None:
                raise AuthorizationError("Resource not found or access denied")
            expires_at = record.expires_at
            # SQLite drops timezone metadata for DateTime(timezone=True);
            # PostgreSQL preserves it. Stored values are normalized to UTC.
            if expires_at is not None and (
                    expires_at.tzinfo is None or expires_at.utcoffset() is None):
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at is not None and current >= expires_at:
                raise AuthorizationError("Resource not found or access denied")

            context = SecretContext(
                job_id=record.job_id,
                tenant_id=record.tenant_id,
                issuer=record.issuer,
                subject=record.subject,
                purpose=record.purpose,
            )
            return SecretEnvelope(
                secret_id=record.secret_id,
                context=context,
                nonce=record.nonce,
                ciphertext=record.ciphertext,
                wrapped_dek=record.wrapped_dek,
                kms_key_id=record.kms_key_id,
                created_at=record.created_at.isoformat(),
                expires_at=(
                    expires_at.isoformat()
                    if expires_at is not None else None
                ),
                algorithm=record.algorithm,
            )

    def get_job_secret_envelope_for_worker(
            self, job_id, worker_identity, purpose, secret_id, now=None):
        """Fetch encrypted callback material for an STS-verified worker only.

        This internal API is deliberately separate from the owner-facing
        get_job_secret_envelope method. The worker identity must have been
        produced by the STS verifier; it is never accepted from task arguments.
        KMS Decrypt permissions must independently be restricted to this
        workload role and the configured encryption context.
        """
        from video_streaming.workflows.worker_identity import (
            WorkflowWorkerIdentity,
        )
        from video_streaming.security import AuthorizationError
        from video_streaming.security.secret_store import (
            SecretContext,
            SecretEnvelope,
        )

        if not isinstance(worker_identity, WorkflowWorkerIdentity):
            raise AuthorizationError("Workflow worker identity is required")
        if purpose not in ("webhook.callback", "webhook.signing"):
            raise ValueError("unsupported Job secret purpose")
        if (
                not isinstance(secret_id, str)
                or not secret_id
                or len(secret_id) > 64):
            raise ValueError("an exact opaque secret_id is required")
        current = now or utcnow()
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("now must be timezone-aware")

        with self._session.begin() as session:
            record = session.execute(
                select(JobSecretRecord)
                .join(JobRecord, JobRecord.id == JobSecretRecord.job_id)
                .where(
                    JobSecretRecord.job_id == job_id,
                    JobSecretRecord.secret_id == secret_id,
                    JobSecretRecord.purpose == purpose,
                    JobSecretRecord.status == "ACTIVE",
                    JobSecretRecord.deleted_at.is_(None),
                    JobRecord.owner_tenant_id == JobSecretRecord.tenant_id,
                    JobRecord.owner_issuer == JobSecretRecord.issuer,
                    JobRecord.owner_subject == JobSecretRecord.subject,
                )
            ).scalar_one_or_none()
            if record is None:
                raise AuthorizationError("Resource not found or access denied")
            expires_at = record.expires_at
            if expires_at is not None and (
                    expires_at.tzinfo is None or expires_at.utcoffset() is None):
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at is not None and current >= expires_at:
                raise AuthorizationError("Resource not found or access denied")
            context = SecretContext(
                job_id=record.job_id,
                tenant_id=record.tenant_id,
                issuer=record.issuer,
                subject=record.subject,
                purpose=record.purpose,
            )
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == job_id
                )
            ).scalar_one()
            _record_event(
                session,
                job_id,
                workflow.id,
                "JOB_SECRET_RESOLVE_AUTHORIZED",
                payload={
                    "secret_id": record.secret_id,
                    "purpose": purpose,
                    "worker_arn": worker_identity.arn,
                },
            )
            return SecretEnvelope(
                secret_id=record.secret_id,
                context=context,
                nonce=record.nonce,
                ciphertext=record.ciphertext,
                wrapped_dek=record.wrapped_dek,
                kms_key_id=record.kms_key_id,
                created_at=record.created_at.isoformat(),
                expires_at=expires_at.isoformat() if expires_at else None,
                algorithm=record.algorithm,
            )

    def authorize_job_access(self, job_id, principal, required_scope):
        """Authorize one durable Job without exposing cross-tenant existence."""
        from video_streaming.security import authorize_tenant_resource

        if principal is None:
            from video_streaming.security import AuthorizationError
            raise AuthorizationError("Resource not found or access denied")

        with self._session() as session:
            job = session.execute(
                select(JobRecord).where(JobRecord.id == job_id)
            ).scalar_one_or_none()
            if job is None:
                from video_streaming.security import AuthorizationError
                raise AuthorizationError("Resource not found or access denied")
            authorize_tenant_resource(
                principal,
                job.owner_tenant_id,
                required_scope,
            )
            if (
                    job.owner_issuer != principal.issuer
                    or job.owner_subject != principal.subject):
                from video_streaming.security import AuthorizationError
                raise AuthorizationError("Resource not found or access denied")
        return True

    def authorize_playback_session_access(
            self, session_id, principal, required_scope):
        """Authorize a playback session through its owning durable Job.

        The session token remains a separate capability checked when events
        are recorded; this guard additionally requires the authenticated Job
        owner and the requested tenant scope. Unknown and foreign sessions
        deliberately share the same denial response.
        """
        from video_streaming.security import (
            AuthorizationError,
            authorize_tenant_resource,
        )

        if principal is None:
            raise AuthorizationError("Resource not found or access denied")

        with self._session() as session:
            job = session.execute(
                select(JobRecord)
                .join(
                    PlaybackSessionRecord,
                    PlaybackSessionRecord.job_id == JobRecord.id,
                )
                .where(PlaybackSessionRecord.id == session_id)
            ).scalar_one_or_none()
            if job is None:
                raise AuthorizationError("Resource not found or access denied")
            authorize_tenant_resource(
                principal, job.owner_tenant_id, required_scope
            )
            if (
                    job.owner_issuer != principal.issuer
                    or job.owner_subject != principal.subject):
                raise AuthorizationError("Resource not found or access denied")
        return True

    @staticmethod
    def _verify_execution_plan_snapshot(workflow, job_id):
        """Verify plan bytes and their denormalized version/identity columns."""
        plan = workflow.execution_plan_json
        if plan is None:
            return
        actual_fingerprint = execution_plan_sha256(plan)
        if not hmac.compare_digest(
                actual_fingerprint,
                workflow.execution_plan_fingerprint or ""):
            raise RuntimeError("Persisted execution plan fingerprint mismatch")
        if (
                plan.get("job_id") != job_id
                or plan.get("workflow_name") != workflow.name
                or plan.get("schema_version")
                != workflow.execution_plan_schema_version
                or plan.get("workflow_version") != workflow.workflow_version):
            raise RuntimeError("Persisted execution plan metadata mismatch")

    def get_execution_plan(self, job_id):
        """Return a detached immutable plan snapshot and its verification metadata."""
        with self._session() as session:
            workflow = session.execute(
                select(WorkflowRecord).where(WorkflowRecord.job_id == job_id)
            ).scalar_one_or_none()
            if workflow is None:
                return None
            if workflow.execution_plan_json is None:
                return None
            self._verify_execution_plan_snapshot(workflow, job_id)
            return {
                "workflow_id": workflow.id,
                "workflow_version": workflow.workflow_version,
                "schema_version": workflow.execution_plan_schema_version,
                "fingerprint": workflow.execution_plan_fingerprint,
                "plan": workflow.execution_plan_json,
            }

    def _find_stage(self, session, job_id, stage_key, lock=False):
        query = (
            select(StageRecord)
            .join(WorkflowRecord, StageRecord.workflow_id == WorkflowRecord.id)
            .where(
                WorkflowRecord.job_id == job_id,
                StageRecord.stage_key == stage_key,
            )
        )
        if lock:
            # The joined Workflow row participates in Job/Workflow updates
            # with a different lock order. Lock only the Stage row here;
            # callers that mutate Job state must then lock Job before Workflow.
            query = query.with_for_update(of=StageRecord)
        stage = session.execute(query).scalar_one_or_none()
        if stage is None:
            raise KeyError("Unknown workflow stage: {} / {}".format(
                job_id, stage_key
            ))
        return stage

    @staticmethod
    def _validated_lease_ttl(lease_ttl_seconds):
        if isinstance(lease_ttl_seconds, bool):
            raise ValueError("lease_ttl_seconds must be a positive finite number")
        try:
            ttl = float(lease_ttl_seconds)
        except (TypeError, ValueError):
            raise ValueError("lease_ttl_seconds must be a positive finite number")
        if not math.isfinite(ttl) or ttl <= 0 or ttl > 86400:
            raise ValueError("lease_ttl_seconds must be between 0 and 86400")
        return ttl

    @staticmethod
    def _assert_attempt_lease(attempt, lease_token, now=None):
        """Fence worker writes by the current, unexpired attempt capability."""
        if attempt.lease_token_hash is None:
            if lease_token is not None:
                raise AttemptLeaseLost("Attempt does not have a worker lease")
            return
        now = now or utcnow()
        lease_expires_at = attempt.lease_expires_at
        if lease_expires_at is not None and (
                lease_expires_at.tzinfo is None
                or lease_expires_at.utcoffset() is None):
            lease_expires_at = lease_expires_at.replace(tzinfo=timezone.utc)
        if (
                not isinstance(lease_token, str)
                or not hmac.compare_digest(
                    attempt.lease_token_hash,
                    hashlib.sha256(lease_token.encode("utf-8")).hexdigest(),
                )
                or attempt.state != AttemptState.RUNNING.value
                or lease_expires_at is None
                or lease_expires_at <= now):
            raise AttemptLeaseLost("Attempt lease is no longer valid")

    def _recover_expired_attempt_in_session(
            self, session, stage, attempt, now, pricing=None,
            require_termination_evidence=True):
        lease_expires_at = attempt.lease_expires_at
        if lease_expires_at is not None and (
                lease_expires_at.tzinfo is None
                or lease_expires_at.utcoffset() is None):
            lease_expires_at = lease_expires_at.replace(tzinfo=timezone.utc)
        if (
                attempt.state != AttemptState.RUNNING.value
                or attempt.lease_token_hash is None
                or lease_expires_at is None
                or lease_expires_at > now
                or stage.status not in (
                    StageState.PROCESSING.value,
                    StageState.VALIDATED.value,
                    StageState.PUBLISHING.value)):
            return False

        workflow = session.get(WorkflowRecord, stage.workflow_id)
        job = session.execute(
            select(JobRecord).where(
                JobRecord.id == workflow.job_id
            ).with_for_update()
        ).scalar_one_or_none()

        # Stage is already locked by the caller. Keep the global order:
        # Stage -> Attempt -> Job -> CapacityReservation -> Scope -> Receipt.
        # Lease expiry is not proof that the worker's child processes stopped.
        manual_reservation = session.execute(
            select(CapacityReservationRecord)
            .where(CapacityReservationRecord.attempt_id == attempt.id)
            .with_for_update()
        ).scalar_one_or_none()
        scope_record = session.execute(
            select(AttemptScopeOwnershipRecord).where(
                AttemptScopeOwnershipRecord.attempt_id == attempt.id
            ).with_for_update()
        ).scalar_one_or_none()
        scope_state = scope_record.state if scope_record is not None else None
        # Keep scope cleanup fenced. A locally confirmed MISSING scope can
        # recover an unreserved Attempt; reserved capacity still needs a
        # receipt or an operator-attested reconciliation record.
        if scope_record is not None and scope_state not in ("CLEANED", "MISSING"):
            return False
        receipt = session.execute(
            select(AttemptTerminationReceiptRecord).where(
                AttemptTerminationReceiptRecord.attempt_id == attempt.id
            ).with_for_update()
        ).scalar_one_or_none()
        decision = (
            dict(manual_reservation.decision_json or {})
            if manual_reservation is not None else {}
        )
        evidence_hash = decision.get("termination_evidence_sha256")
        # The reservation captures the admission-time policy. Do not
        # reclassify an existing Attempt if the live cgroup setting changes.
        scope_registration_required = (
            manual_reservation.termination_evidence_required
            if manual_reservation is not None
            else _operation_requires_termination_evidence(stage.operation)
        )
        evidence_required = bool(
            scope_record is not None
            or scope_registration_required
            or (
                manual_reservation is not None
                and manual_reservation.termination_evidence_required
            )
        )
        expected_worker = (
            scope_record.worker_id if scope_record is not None
            else attempt.lease_owner
        )
        expected_lease_hash = (
            scope_record.lease_identity_sha256 if scope_record is not None
            else attempt.lease_token_hash
        )
        expected_scope_id = (
            scope_record.scope_id if scope_record is not None
            else "attempt-" + attempt.id
        )
        receipt_matches_attempt = bool(
            receipt is not None
            and receipt.job_id == workflow.job_id
            and receipt.workflow_id == workflow.id
            and receipt.stage_id == stage.id
            and receipt.worker_id == expected_worker
            and expected_lease_hash is not None
            and hmac.compare_digest(
                receipt.lease_identity_sha256, expected_lease_hash
            )
            and receipt.scope_id == expected_scope_id
            and (
                scope_record is None
                or (
                    receipt.scope_device == scope_record.scope_device
                    and receipt.scope_inode == scope_record.scope_inode
                    and receipt.boot_id == scope_record.boot_id
                )
            )
        )
        receipt_applied = bool(
            scope_record is not None
            and receipt_matches_attempt
            and scope_state in ("RECEIPT_PERSISTED", "CLEANED")
        )
        if (
            manual_reservation is not None
            and manual_reservation.termination_evidence_required
            and receipt is not None
        ):
            if manual_reservation.state in ("RESERVED", "RECONCILE_REQUIRED"):
                receipt_applied = self._apply_supervisor_termination_receipt(
                    session, attempt, manual_reservation, receipt, now
                )
            elif manual_reservation.state == "EXPIRED":
                receipt_applied = receipt_applied or (
                    (manual_reservation.decision_json or {}).get(
                        "termination_receipt_sha256"
                    ) == receipt.receipt_sha256
                )
            decision = dict(manual_reservation.decision_json or {})
        elif (
            scope_record is None
            and manual_reservation is None
            and scope_registration_required
        ):
            # A worker may die after creating the deterministic cgroup but
            # before its ownership-row transaction commits. The supervisor can
            # still inspect attempt-{id} and persist a signed receipt against
            # the live Attempt lease; never recover this Attempt without it.
            receipt_applied = receipt_matches_attempt
        manual_evidence = (
            manual_reservation is not None
            and manual_reservation.state == "EXPIRED"
            and manual_reservation.released_at is not None
            and isinstance(evidence_hash, str)
            and len(evidence_hash) == 64
            and all(character in "0123456789abcdef" for character in evidence_hash)
            and bool(decision.get("reconciled_by_issuer"))
            and bool(decision.get("reconciled_by_subject"))
        )
        scope_missing_unreserved = (
            scope_record is not None
            and scope_state == "MISSING"
            and manual_reservation is None
        )
        evidence_pending = (
            evidence_required
            and not receipt_applied
            and not manual_evidence
            and not scope_missing_unreserved
        )
        if evidence_pending and manual_reservation is None:
            # There is no durable reservation/attestation record to reconcile;
            # leave the Attempt and Stage untouched rather than recovering it.
            return False

        terminal_job = job is None or job.state in (
            JobState.CANCEL_REQUESTED.value,
            JobState.CANCELLED.value,
            JobState.FAILED.value,
            JobState.FINISHED.value,
        )
        if terminal_job:
            evidence_pending = evidence_required and not receipt_applied and not manual_evidence
            if (
                evidence_pending
                and manual_reservation is not None
                and manual_reservation.state == "RESERVED"
            ):
                self._mark_capacity_reservation_reconciliation_required_in_session(
                    session,
                    manual_reservation,
                    attempt,
                    now,
                    "TERMINAL_JOB_AWAITING_TERMINATION_EVIDENCE",
                )

            if stage.status in (
                    StageState.PROCESSING.value,
                    StageState.VALIDATED.value):
                reports = session.execute(
                    select(ArtifactRecord).where(
                        ArtifactRecord.stage_id == stage.id,
                        ArtifactRecord.attempt_id == attempt.id,
                        ArtifactRecord.artifact_type == "validation_report",
                        ArtifactRecord.logical_name == "validation-report",
                        ArtifactRecord.status == "AVAILABLE",
                    )
                ).scalars().all()
                for report in reports:
                    report.status = "INVALIDATED"

            previous_status = stage.status
            self._transition(stage, StageState.CANCELLED)
            attempt.state = AttemptState.CANCELLED.value
            attempt.finished_at = now
            started = attempt.started_at or now
            if started.tzinfo is None or started.utcoffset() is None:
                started = started.replace(tzinfo=timezone.utc)
            attempt.duration_ms = max(
                0, int((now - started).total_seconds() * 1000)
            )
            self._apply_attempt_accounting(
                attempt,
                {
                    "duration_ms": attempt.duration_ms,
                    "usage_capture": "incomplete_worker_lost",
                },
                pricing,
            )
            if not evidence_pending:
                self._release_capacity_reservation_in_session(
                    session, attempt, now=now, expired=True,
                    reason="worker_lease_expired_terminal_job",
                    require_termination_evidence=require_termination_evidence,
                )
            self._clear_attempt_lease(attempt)
            attempt.error_code = "JOB_TERMINAL"
            attempt.error_message = (
                "Expired worker lease recovered after terminal Job state"
            )
            _record_event(
                session,
                workflow.job_id,
                workflow.id,
                "ATTEMPT_LEASE_EXPIRED_TERMINAL_JOB",
                from_state=previous_status,
                to_state=StageState.CANCELLED.value,
                stage_id=stage.id,
                attempt_id=attempt.id,
                payload={
                    "job_state": job.state if job is not None else "MISSING",
                    "termination_evidence_pending": evidence_pending,
                    "capacity_reservation_state": (
                        manual_reservation.state
                        if manual_reservation is not None else None
                    ),
                },
            )
            if job is not None:
                self._finalize_job_cancellation_if_idle(
                    session, job, workflow, now,
                    "expired worker lease acknowledged cancellation",
                )
            return True

        if evidence_pending:
            if (
                manual_reservation is not None
                and manual_reservation.state == "RESERVED"
            ):
                self._mark_capacity_reservation_reconciliation_required_in_session(
                    session,
                    manual_reservation,
                    attempt,
                    now,
                    "WORKER_TERMINATION_UNVERIFIED",
                )
            # Evidence-required Attempts remain fenced until their reservation
            # or operator reconciliation record is available. Legacy Attempts
            # without an evidence requirement continue through normal recovery.
            return False
        if stage.status in (
                StageState.PROCESSING.value,
                StageState.VALIDATED.value):
            # A validation report from an unfinished processing Attempt is
            # not a valid hand-off. Publication recovery retains the prior
            # successful processing report.
            reports = session.execute(
                select(ArtifactRecord).where(
                    ArtifactRecord.stage_id == stage.id,
                    ArtifactRecord.attempt_id == attempt.id,
                    ArtifactRecord.artifact_type == "validation_report",
                    ArtifactRecord.logical_name == "validation-report",
                    ArtifactRecord.status == "AVAILABLE",
                )
            ).scalars().all()
            for report in reports:
                report.status = "INVALIDATED"

        retry_limit = None
        if (
                workflow is not None
                and workflow.execution_backend == "durable_vod_v1"
                and isinstance(workflow.execution_plan_json, dict)):
            node = next((
                item for item in workflow.execution_plan_json.get("nodes", [])
                if item.get("stage_key") == stage.stage_key
            ), None)
            retry_policy = node.get("retry_policy", {}) if node else {}
            retry_limit = retry_policy.get("max_attempts")
        exhausted = (
            isinstance(retry_limit, int)
            and not isinstance(retry_limit, bool)
            and attempt.attempt_number >= retry_limit
        )
        target_stage = (
            StageState.FAILED if exhausted else StageState.RETRY_WAIT
        )
        previous_status = stage.status
        self._transition(stage, target_stage)
        attempt.state = (
            AttemptState.FAILED.value
            if exhausted else AttemptState.RETRYABLE.value
        )
        attempt.finished_at = now
        started = attempt.started_at or now
        if started.tzinfo is None or started.utcoffset() is None:
            started = started.replace(tzinfo=timezone.utc)
        attempt.duration_ms = max(
            0, int((now - started).total_seconds() * 1000)
        )
        metrics = {
            "duration_ms": attempt.duration_ms,
            "usage_capture": "incomplete_worker_lost",
        }
        self._apply_attempt_accounting(attempt, metrics, pricing)
        self._release_capacity_reservation_in_session(
            session, attempt, now=now, expired=True, reason="worker_lease_expired",
            require_termination_evidence=require_termination_evidence,
        )
        self._clear_attempt_lease(attempt)
        attempt.error_code = "WORKER_LEASE_EXPIRED"
        attempt.error_message = "Recovered expired worker lease"
        if not exhausted:
            retry_not_before = _durable_retry_not_before(
                workflow, stage.stage_key, attempt
            )
            _enqueue_durable_dispatch(
                session,
                workflow,
                workflow.job_id,
                attempt.id,
                stage.id,
                retry_not_before or now,
                reason="retry",
                event_type="WORKFLOW_RETRY_ENQUEUED",
            )
        if exhausted:
            workflow.state = WorkflowState.FAILED.value
            workflow.updated_at = now
            job = session.get(JobRecord, workflow.job_id)
            if job is not None:
                job.state = JobState.FAILED.value
                job.updated_at = now
                job.version += 1
                _record_event(
                    session,
                    workflow.job_id,
                    workflow.id,
                    "JOB_FAILED",
                    from_state=JobState.RUNNING.value,
                    to_state=JobState.FAILED.value,
                    stage_id=stage.id,
                    attempt_id=attempt.id,
                    payload={
                        "error_code": "WORKER_LEASE_RETRY_LIMIT_EXHAUSTED",
                    },
                )
        _record_event(
            session,
            workflow.job_id,
            workflow.id,
            (
                "ATTEMPT_LEASE_RETRY_LIMIT_EXHAUSTED"
                if exhausted else "ATTEMPT_LEASE_EXPIRED"
            ),
            from_state=previous_status,
            to_state=target_stage.value,
            stage_id=stage.id,
            attempt_id=attempt.id,
            payload={
                "reason": (
                    "WORKER_LEASE_RETRY_LIMIT_EXHAUSTED"
                    if exhausted else "WORKER_LEASE_EXPIRED"
                ),
                "attempt_number": attempt.attempt_number,
                "max_attempts": retry_limit,
            },
        )
        return True

    def _recover_expired_attempt_for_stage(
            self, job_id, stage_key, pricing=None):
        """Commit recovery independently of a later claim's eligibility checks.

        A claim can legitimately be rejected after recovery (for example while
        a retry delay or dependency is pending). Keeping recovery in that claim
        transaction would roll it back with the rejection.
        """
        with self._session.begin() as session:
            stage = self._find_stage(
                session, job_id, stage_key, lock=True
            )
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.stage_id == stage.id,
                    AttemptRecord.state == AttemptState.RUNNING.value,
                ).order_by(AttemptRecord.attempt_number.desc())
                .limit(1).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                return False
            return self._recover_expired_attempt_in_session(
                session, stage, attempt, utcnow(), pricing
            )

    @staticmethod
    def _validated_capacity_cpu_units(cpu_units):
        if (
                isinstance(cpu_units, bool)
                or not isinstance(cpu_units, int)
                or cpu_units < 1
                or cpu_units > 1000000):
            raise ValueError("cpu_units must be an integer between 1 and 1000000")
        return cpu_units

    def _lock_capacity_admission_rows_in_session(self, session, job):
        """Acquire admission locks before starting the Attempt lease clock."""
        pools = session.execute(
            select(CapacityPoolRecord)
            .where(
                CapacityPoolRecord.pool_kind == "CPU",
                CapacityPoolRecord.enabled.is_(True),
            )
            .order_by(CapacityPoolRecord.pool_id)
            .with_for_update()
        ).scalars().all()
        if not pools:
            return
        tenant_id = job.owner_tenant_id
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise CapacityUnavailable(("TENANT_OWNERSHIP_REQUIRED",), 30)
        policy = session.execute(
            select(TenantCapacityPolicyRecord)
            .where(TenantCapacityPolicyRecord.tenant_id == tenant_id)
            .with_for_update()
        ).scalar_one_or_none()
        if policy is None:
            raise CapacityUnavailable(("TENANT_CAPACITY_POLICY_MISSING",), 30)

    def _reserve_capacity_for_attempt_in_session(
            self, session, job, workflow, stage, attempt_id, lease_owner,
            lease_token_hash, lease_expires_at, cpu_units, now):
        """Reserve CPU and tenant budget under pool/policy row locks.

        No enabled CPU pool means capacity enforcement is not activated.
        Once a pool is enabled, tenant policy and capacity are fail-closed.
        Expired reservations continue to consume capacity until reconciled.
        """
        from video_streaming.workflows.execution_plan import (
            RESOURCE_PROFILE_CPU_UNITS_VERSION,
        )
        from video_streaming.workflows.scheduling import (
            AdmissionStatus,
            CapacityKind,
            CapacityPool,
            TenantConcurrencyBudget,
            TenantConcurrencyUsage,
            WorkloadRequirements,
            select_capacity,
        )
        from video_streaming.workflows.workload import WorkloadClass, classify_operation

        termination_evidence_required = _operation_requires_termination_evidence(
            stage.operation
        )

        pools = session.execute(
            select(CapacityPoolRecord)
            .where(
                CapacityPoolRecord.pool_kind == "CPU",
                CapacityPoolRecord.enabled.is_(True),
            )
            .order_by(CapacityPoolRecord.pool_id)
            .with_for_update()
        ).scalars().all()
        if not pools:
            return None
        tenant_id = job.owner_tenant_id
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise CapacityUnavailable(("TENANT_OWNERSHIP_REQUIRED",), 30)
        policy = session.execute(
            select(TenantCapacityPolicyRecord)
            .where(TenantCapacityPolicyRecord.tenant_id == tenant_id)
            .with_for_update()
        ).scalar_one_or_none()
        if policy is None:
            raise CapacityUnavailable(("TENANT_CAPACITY_POLICY_MISSING",), 30)

        tenant_count, tenant_cpu = session.execute(
            select(
                func.count(CapacityReservationRecord.id),
                func.coalesce(func.sum(CapacityReservationRecord.cpu_units), 0),
            ).where(
                CapacityReservationRecord.tenant_id == tenant_id,
                CapacityReservationRecord.state.in_(("RESERVED", "RECONCILE_REQUIRED")),
            )
        ).one()
        pool_usage = dict(session.execute(
            select(
                CapacityReservationRecord.pool_id,
                func.coalesce(func.sum(CapacityReservationRecord.cpu_units), 0),
            ).where(
                CapacityReservationRecord.state.in_(("RESERVED", "RECONCILE_REQUIRED")),
            ).group_by(CapacityReservationRecord.pool_id)
        ).all())

        requirements = WorkloadRequirements(
            workload_class=classify_operation(stage.operation).value,
            cpu_units=cpu_units,
            privacy_level="standard",
        )
        policy_budget = TenantConcurrencyBudget(
            policy.max_active_attempts, policy.max_cpu_units
        )
        tenant_usage = TenantConcurrencyUsage(
            active_attempts=tenant_count,
            reserved_cpu_units=tenant_cpu,
        )
        policy_pools = [
            CapacityPool(
                pool_id=pool.pool_id,
                kind=CapacityKind.CPU,
                workload_classes=frozenset(item.value for item in WorkloadClass),
                capabilities=frozenset(),
                locality="global",
                privacy_levels=frozenset(["standard"]),
                cpu_capacity_units=pool.cpu_capacity_units,
                available_cpu_units=max(
                    0, pool.cpu_capacity_units - pool_usage.get(pool.pool_id, 0)
                ),
                adapter_enabled=True,
            )
            for pool in pools
        ]
        global_available = sum(
            item.available_cpu_units for item in policy_pools
        )
        decision = select_capacity(
            requirements,
            policy_pools,
            policy_budget,
            tenant_usage,
            global_available,
            now=now,
        )
        if (
                decision.status != AdmissionStatus.ADMITTED
                or decision.pool_id is None):
            raise CapacityUnavailable(
                decision.reason_codes,
                15 if decision.status == AdmissionStatus.DEFERRED else 30,
            )
        selected_pool = next(
            pool for pool in pools
            if pool.pool_id == decision.pool_id
        )

        reservation_id = new_id()
        session.add(CapacityReservationRecord(
            id=reservation_id,
            job_id=job.id,
            workflow_id=workflow.id,
            stage_id=stage.id,
            attempt_id=attempt_id,
            tenant_id=tenant_id,
            pool_id=selected_pool.pool_id,
            cpu_units=cpu_units,
            policy_version=policy.policy_version,
            lease_owner=lease_owner,
            lease_token_hash=lease_token_hash,
            lease_expires_at=lease_expires_at,
            termination_evidence_required=termination_evidence_required,
            state="RESERVED",
            decision_json={
                "reason_codes": list(decision.reason_codes),
                "pool_policy_version": selected_pool.policy_version,
                "tenant_policy_version": policy.policy_version,
                "resource_profile_mapping_version": RESOURCE_PROFILE_CPU_UNITS_VERSION,
            },
            created_at=now,
            updated_at=now,
        ))
        _record_event(
            session,
            job.id,
            workflow.id,
            "ATTEMPT_CAPACITY_RESERVED",
            stage_id=stage.id,
            attempt_id=attempt_id,
            payload={
                "reservation_id": reservation_id,
                "pool_id": selected_pool.pool_id,
                "cpu_units": cpu_units,
                "tenant_policy_version": policy.policy_version,
                "resource_profile_mapping_version": RESOURCE_PROFILE_CPU_UNITS_VERSION,
                "reason_codes": list(decision.reason_codes),
            },
        )
        return reservation_id

    @staticmethod
    def _renew_capacity_reservation_in_session(
            session, attempt, now):
        reservation = session.execute(
            select(CapacityReservationRecord)
            .where(CapacityReservationRecord.attempt_id == attempt.id)
            .with_for_update()
        ).scalar_one_or_none()
        if reservation is None:
            return False
        if reservation.state != "RESERVED":
            raise AttemptLeaseLost(
                "Capacity reservation is quarantined and cannot be renewed"
            )
        decision = dict(reservation.decision_json or {})
        if decision.get("supervisor_scope_fenced_at") is not None:
            raise AttemptLeaseLost(
                "Attempt lease was fenced for supervisor termination"
            )
        if (
                attempt.lease_token_hash is None
                or not hmac.compare_digest(
                    reservation.lease_token_hash, attempt.lease_token_hash
                )
                or reservation.lease_owner != attempt.lease_owner):
            raise AttemptLeaseLost("Capacity reservation lease no longer matches Attempt")
        reservation.lease_expires_at = attempt.lease_expires_at
        reservation.updated_at = now
        return True

    @staticmethod
    def _release_capacity_reservation_in_session(
            session, attempt, lease_token=None, lease_token_hash=None,
            now=None, expired=False, reason="attempt_terminal",
            require_termination_evidence=True):
        scope_state = session.execute(
            select(AttemptScopeOwnershipRecord.state).where(
                AttemptScopeOwnershipRecord.attempt_id == attempt.id
            )
        ).scalar_one_or_none()
        if scope_state is not None and scope_state not in ("CLEANED", "MISSING"):
            raise InvalidStateTransition(
                "Attempt cgroup scope must be reconciled before lease or capacity release"
            )
        reservation = session.execute(
            select(CapacityReservationRecord)
            .where(
                CapacityReservationRecord.attempt_id == attempt.id,
                CapacityReservationRecord.state == "RESERVED",
            )
            .with_for_update()
        ).scalar_one_or_none()
        if reservation is None:
            return False
        now = now or utcnow()
        if expired:
            lease_expires_at = reservation.lease_expires_at
            if lease_expires_at.tzinfo is None or lease_expires_at.utcoffset() is None:
                lease_expires_at = lease_expires_at.replace(tzinfo=timezone.utc)
            if lease_expires_at > now:
                return False
            lease_identity_matches = (
                attempt.lease_token_hash is not None
                and hmac.compare_digest(
                    reservation.lease_token_hash, attempt.lease_token_hash
                )
            )
            # Lease expiry is not termination evidence. Keep capacity
            # quarantined even when this operation has no cgroup receipt
            # producer; the Attempt may recover, but the reservation cannot
            # be freed without a receipt or operator attestation.
            next_state = "RECONCILE_REQUIRED"
        else:
            lease_expires_at = reservation.lease_expires_at
            if lease_expires_at.tzinfo is None or lease_expires_at.utcoffset() is None:
                lease_expires_at = lease_expires_at.replace(tzinfo=timezone.utc)
            if lease_expires_at <= now:
                raise AttemptLeaseLost(
                    "Capacity reservation lease expired before release"
                )
            expected_hash = lease_token_hash
            if expected_hash is None and isinstance(lease_token, str):
                expected_hash = hashlib.sha256(
                    lease_token.encode("utf-8")
                ).hexdigest()
            if (
                    not isinstance(expected_hash, str)
                    or attempt.lease_token_hash is None
                    or not hmac.compare_digest(
                        reservation.lease_token_hash, expected_hash
                    )
                    or not hmac.compare_digest(
                        reservation.lease_token_hash, attempt.lease_token_hash
                    )):
                raise AttemptLeaseLost("Capacity reservation lease is no longer valid")
            next_state = "RELEASED"
        reservation.state = next_state
        reservation.released_at = None if expired else now
        reservation.updated_at = now
        decision = dict(reservation.decision_json or {})
        decision["release_reason"] = (
            "lease_expired_pending_process_reconciliation"
            if expired and reservation.termination_evidence_required
            else "lease_expired_capacity_quarantined"
            if expired else reason[:128]
        )
        if expired:
            decision["reservation_lease_matches_attempt"] = lease_identity_matches
        reservation.decision_json = decision
        return True

    def claim_attempt(
            self,
            job_id,
            stage_key,
            lease_owner,
            lease_ttl_seconds=60,
            execution_backend="celery",
            execution_ref=None,
            pricing=None,
            require_dependencies=False,
            cpu_units=1):
        """Atomically claim a stage and return a one-time worker lease token.

        The raw token is returned only to the claiming process. Only its SHA-256
        digest is persisted; it must never be copied into Redis or broker args.
        """
        if (
                not isinstance(lease_owner, str)
                or not lease_owner.strip()
                or len(lease_owner) > 255):
            raise ValueError("lease_owner must contain 1 to 255 characters")
        ttl = self._validated_lease_ttl(lease_ttl_seconds)
        cpu_units = self._validated_capacity_cpu_units(cpu_units)
        self._recover_expired_attempt_for_stage(
            job_id, stage_key, pricing=pricing
        )
        lease_token = secrets.token_urlsafe(32)
        lease_token_hash = hashlib.sha256(
            lease_token.encode("utf-8")
        ).hexdigest()

        with self._session.begin() as session:
            _lock_capacity_activation_gate(session, shared=True)
            if (
                    execution_backend != "workflow_node"
                    and _cpu_capacity_pool_enabled(session)):
                raise InvalidStateTransition(
                    "legacy Attempt claims are disabled while a CPU capacity pool is enabled"
                )
            stage = self._find_stage(session, job_id, stage_key, lock=True)
            pending_scope_attempt = session.execute(
                select(AttemptScopeOwnershipRecord.attempt_id)
                .join(
                    AttemptRecord,
                    AttemptRecord.id == AttemptScopeOwnershipRecord.attempt_id,
                )
                .where(
                    AttemptRecord.stage_id == stage.id,
                    AttemptScopeOwnershipRecord.state.notin_(("CLEANED", "MISSING")),
                )
                .order_by(AttemptScopeOwnershipRecord.registered_at)
                .limit(1)
                .with_for_update(of=AttemptScopeOwnershipRecord)
            ).scalar_one_or_none()
            if pending_scope_attempt is not None:
                raise InvalidStateTransition(
                    "previous Attempt cgroup scope requires supervisor reconciliation"
                )
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            if (
                    execution_backend == "workflow_node"
                    and stage.capacity_deferral_stage_version == stage.version
                    and int(stage.capacity_deferral_count or 0) > 0
                    and stage.capacity_wakeup_dead_at is not None):
                raise InvalidStateTransition(
                    "capacity retry wake-up is dead; audited manual replay is required"
                )
            if (
                    execution_backend == "workflow_node"
                    and stage.capacity_retry_not_before is not None
                    and stage.capacity_deferral_stage_version == stage.version
                    and int(stage.capacity_deferral_count or 0) > 0):
                retry_not_before = stage.capacity_retry_not_before
                if (
                        retry_not_before.tzinfo is None
                        or retry_not_before.utcoffset() is None):
                    retry_not_before = retry_not_before.replace(
                        tzinfo=timezone.utc
                    )
                if utcnow() < retry_not_before:
                    raise InvalidStateTransition(
                        "capacity retry eligibility time has not elapsed"
                    )
            ingestion_revision = None
            provisional_contract = (
                (stage.input_contract_json or {}).get("provisional_input")
            )
            if provisional_contract is not None:
                from video_streaming.workflows.incremental_ingestion import (
                    IngestionChunkRecord, IngestionSessionRecord,
                    IncrementalIngestionService,
                )
                ingestion = session.execute(
                    select(IngestionSessionRecord).where(
                        IngestionSessionRecord.id
                        == provisional_contract["ingestion_id"],
                        IngestionSessionRecord.job_id == job_id,
                    ).with_for_update()
                ).scalar_one_or_none()
                if ingestion is None:
                    raise InvalidStateTransition(
                        "Stage input ingestion is missing or belongs to another Job"
                    )
                ingestion_revision = ingestion.revision
                if ingestion.state in ("CANCELLED", "FAILED"):
                    raise InvalidStateTransition(
                        "Stage input ingestion is cancelled or failed"
                    )
                chunks = session.execute(
                    select(IngestionChunkRecord).where(
                        IngestionChunkRecord.ingestion_id == ingestion.id
                    ).order_by(IngestionChunkRecord.chunk_index)
                ).scalars().all()
                contiguous_bytes = 0
                expected_index = 0
                expected_offset = 0
                for chunk in chunks:
                    if (
                        chunk.chunk_index != expected_index
                        or chunk.byte_offset != expected_offset
                    ):
                        break
                    contiguous_bytes += chunk.size_bytes
                    expected_offset += chunk.size_bytes
                    expected_index += 1
                duration_seconds = (
                    IncrementalIngestionService._contiguous_duration_seconds(chunks)
                )
                if provisional_contract["mode"] == "COMPLETE_SOURCE":
                    if (
                        ingestion.state != "COMPLETE"
                        or ingestion.final_artifact_id is None
                        or ingestion.final_artifact_uri is None
                    ):
                        raise InvalidStateTransition(
                            "Stage requires a COMPLETE immutable source Artifact"
                        )
                elif provisional_contract["mode"] != "PROVISIONAL_PREFIX":
                    raise InvalidStateTransition(
                        "Stage input contract mode is unsupported"
                    )
                if contiguous_bytes < provisional_contract["min_bytes"]:
                    raise InvalidStateTransition(
                        "Stage provisional input byte threshold is not satisfied"
                    )
                minimum_duration = provisional_contract["min_duration_seconds"]
                if minimum_duration and (
                    duration_seconds is None
                    or duration_seconds < minimum_duration
                ):
                    raise InvalidStateTransition(
                        "Stage provisional input duration threshold is not satisfied"
                    )
            if (
                    workflow.execution_backend == "durable_vod_v1"
                    and execution_backend != "workflow_node"):
                raise InvalidStateTransition(
                    "Legacy task cannot claim an Attempt owned by the durable workflow executor"
                )
            if require_dependencies:
                job = session.get(JobRecord, job_id)
                if job is None or job.state in (
                        JobState.CANCEL_REQUESTED.value,
                        JobState.CANCELLED.value,
                        JobState.FAILED.value,
                        JobState.FINISHED.value):
                    raise InvalidStateTransition(
                        "A terminal or missing Job cannot claim a workflow node"
                    )
                # Do not lock dependency Stages after locking the target
                # Stage: cancellation locks all Stages in ordinal order, and
                # this reverse acquisition can deadlock with a child claim.
                # A snapshot read is safe here: unfinished dependencies reject
                # the claim, while the target Stage and final Job fence still
                # serialize ownership and cancellation.
                dependency_rows = session.execute(
                    select(StageRecord)
                    .join(
                        StageDependencyRecord,
                        StageDependencyRecord.depends_on_stage_id == StageRecord.id,
                    )
                    .where(
                        StageDependencyRecord.stage_id == stage.id,
                        StageDependencyRecord.workflow_id == stage.workflow_id,
                    )
                ).scalars().all()
                if any(
                        dependency.status != StageState.FINISHED.value
                        for dependency in dependency_rows):
                    raise InvalidStateTransition(
                        "Workflow node dependencies are not all finished"
                    )
            if stage.status in (
                    StageState.PROCESSING.value,
                    StageState.VALIDATED.value,
                    StageState.PUBLISHING.value):
                running = session.execute(
                    select(AttemptRecord).where(
                        AttemptRecord.stage_id == stage.id,
                        AttemptRecord.state == AttemptState.RUNNING.value,
                    ).order_by(AttemptRecord.attempt_number.desc())
                    .with_for_update()
                ).scalar_one_or_none()
                if running is None:
                    raise StageAlreadyRunning(
                        "Stage {} has an active state without a claimable attempt"
                        .format(stage_key)
                    )
                # Expired leases were recovered and committed in a
                # separate transaction before this claim. If a lease expires
                # while this transaction waits, reject now; the next delivery
                # will recover it without rolling back unrelated state.
                raise StageAlreadyRunning(
                    "Stage {} already has an active attempt lease".format(stage_key)
                )

            if (
                    stage.status == StageState.RETRY_WAIT.value
                    and require_dependencies
                    and workflow.execution_backend == "durable_vod_v1"):
                latest_attempt = session.execute(
                    select(AttemptRecord).where(
                        AttemptRecord.stage_id == stage.id,
                    ).order_by(AttemptRecord.attempt_number.desc())
                    .limit(1)
                ).scalar_one_or_none()
                retry_not_before = _durable_retry_not_before(
                    workflow, stage.stage_key, latest_attempt
                )
                if retry_not_before is not None and utcnow() < retry_not_before:
                    raise InvalidStateTransition(
                        "Workflow node retry delay has not elapsed"
                    )

            if stage.status == StageState.RETRY_WAIT.value:
                validated_artifact = session.execute(
                    select(ArtifactRecord).where(
                        ArtifactRecord.stage_id == stage.id,
                        ArtifactRecord.artifact_type == "validation_report",
                        ArtifactRecord.logical_name == "validation-report",
                        ArtifactRecord.status == "AVAILABLE",
                    ).order_by(ArtifactRecord.created_at.desc())
                ).scalars().first()
                validated_report = (
                    validated_artifact.metadata_json
                    if validated_artifact is not None else None
                )
                if (
                        isinstance(validated_report, dict)
                        and validated_report.get("valid") is True
                        and validated_report.get("errors") == []):
                    raise InvalidStateTransition(
                        "A validated output must be retried through "
                        "claim_publication_attempt"
                    )

            if stage.status == StageState.RETRY_WAIT.value:
                validated_artifact = session.execute(
                    select(ArtifactRecord).where(
                        ArtifactRecord.stage_id == stage.id,
                        ArtifactRecord.artifact_type == "validation_report",
                        ArtifactRecord.logical_name == "validation-report",
                        ArtifactRecord.status == "AVAILABLE",
                    ).order_by(ArtifactRecord.created_at.desc())
                ).scalars().first()
                validated_report = (
                    validated_artifact.metadata_json
                    if validated_artifact is not None else None
                )
                if (
                        isinstance(validated_report, dict)
                        and validated_report.get("valid") is True
                        and validated_report.get("errors") == []):
                    raise InvalidStateTransition(
                        "A validated output must be retried through "
                        "claim_publication_attempt"
                    )

            current = StageState(stage.status)
            if StageState.PROCESSING not in ALLOWED_STAGE_TRANSITIONS[current]:
                raise InvalidStateTransition(
                    "Cannot claim stage {} from {}".format(
                        stage_key, current.value
                    )
                )

            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == job_id
                ).with_for_update().execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if job is None or job.state in (
                    JobState.CANCEL_REQUESTED.value,
                    JobState.CANCELLED.value,
                    JobState.FAILED.value,
                    JobState.FINISHED.value):
                raise InvalidStateTransition(
                    "A terminal or missing Job cannot claim an Attempt"
                )

            # Acquire capacity admission locks before starting the lease clock;
            # otherwise pool/policy lock contention can consume the new lease.
            if execution_backend == "workflow_node":
                try:
                    self._lock_capacity_admission_rows_in_session(session, job)
                except CapacityUnavailable as exc:
                    exc.stage_version = stage.version
                    exc.admission_window_marker = "{}:{}".format(
                        stage.version, int(stage.capacity_deferral_count or 0)
                    )
                    raise

            # The Job row is the final blocking lock in this claim path.
            # Start the lease only after all admission locks are acquired.
            now = utcnow()
            lease_expires_at = now + timedelta(seconds=ttl)
            previous_status = stage.status
            next_number = session.execute(
                select(func.coalesce(func.max(AttemptRecord.attempt_number), 0))
                .where(AttemptRecord.stage_id == stage.id)
            ).scalar_one() + 1
            attempt_id = new_id()
            session.add(AttemptRecord(
                id=attempt_id,
                stage_id=stage.id,
                attempt_number=next_number,
                state=AttemptState.RUNNING.value,
                execution_backend=execution_backend,
                execution_ref=execution_ref,
                lease_owner=lease_owner.strip(),
                lease_token_hash=lease_token_hash,
                lease_expires_at=lease_expires_at,
                heartbeat_at=now,
                started_at=now,
                metrics_json=_attempt_metrics_with_plan_selection({}, job),
            ))
            if execution_backend == "workflow_node":
                try:
                    self._reserve_capacity_for_attempt_in_session(
                        session,
                        job,
                        workflow,
                        stage,
                        attempt_id,
                        lease_owner.strip(),
                        lease_token_hash,
                        lease_expires_at,
                        cpu_units,
                        now,
                    )
                except CapacityUnavailable as exc:
                    # The transaction rolls back the provisional Attempt. Carry
                    # the observed Stage generation to the task so a delayed
                    # refusal cannot fail a Stage claimed by a newer delivery.
                    exc.stage_version = stage.version
                    exc.admission_window_marker = "{}:{}".format(
                        stage.version, int(stage.capacity_deferral_count or 0)
                    )
                    raise
            stage.status = StageState.PROCESSING.value
            stage.capacity_retry_not_before = None
            stage.capacity_retry_reason_codes = None
            stage.capacity_deferral_stage_version = None
            stage.capacity_wakeup_sequence = 0
            stage.capacity_retry_scan_after = None
            stage.capacity_wakeup_dead_at = None
            stage.updated_at = now
            stage.version += 1
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            workflow.state = WorkflowState.RUNNING.value
            workflow.updated_at = now
            job.state = JobState.RUNNING.value
            job.updated_at = now
            job.version += 1
            _record_event(
                session,
                job_id,
                workflow.id,
                "STAGE_ATTEMPT_CLAIMED",
                from_state=previous_status,
                to_state=StageState.PROCESSING.value,
                stage_id=stage.id,
                attempt_id=attempt_id,
                payload={
                    "stage_key": stage_key,
                    "attempt_number": next_number,
                    "execution_backend": execution_backend,
                    "execution_ref": execution_ref,
                    "lease_owner": lease_owner.strip(),
                    "lease_expires_at": lease_expires_at.isoformat(),
                    "ingestion_revision": ingestion_revision,
                },
            )
            return attempt_id, next_number, lease_token, lease_expires_at

    def record_capacity_admission_outcome(
            self, job_id, stage_key, reason_codes, retryable,
            max_deferrals=20, expected_stage_version=None, dry_run=False,
            retry_after_seconds=15, now=None, admission_window_marker=None):
        """Persist capacity outcomes only for the Stage generation that refused.

        Pending Outbox rows are locked before Stage/Job/Workflow rows, matching
        cancellation's lock order. A newer claim makes this refusal stale and
        must never terminalize the newer Attempt.
        """
        if not isinstance(reason_codes, (list, tuple)) or not reason_codes:
            raise ValueError("reason_codes must be a non-empty sequence")
        normalized = []
        for code in reason_codes:
            if (
                    not isinstance(code, str)
                    or not re.fullmatch(r"[A-Z0-9_]{1,80}", code)):
                raise ValueError("reason_codes contains an invalid code")
            normalized.append(code)
        if not isinstance(retryable, bool):
            raise ValueError("retryable must be a boolean")
        if (
                isinstance(max_deferrals, bool)
                or not isinstance(max_deferrals, int)
                or not 1 <= max_deferrals <= 100):
            raise ValueError("max_deferrals must be between 1 and 100")
        if (
                isinstance(expected_stage_version, bool)
                or not isinstance(expected_stage_version, int)
                or expected_stage_version < 0):
            raise ValueError("expected_stage_version must be a non-negative integer")
        if not isinstance(dry_run, bool):
            raise ValueError("dry_run must be a boolean")
        retryable_codes = {
            "GLOBAL_CPU_CAPACITY_EXHAUSTED",
            "POOL_CPU_CAPACITY_EXHAUSTED",
        }
        if retryable and not set(normalized).issubset(retryable_codes):
            raise ValueError("only temporary CPU exhaustion may be retried")

        now_override = now
        if (
                now_override is not None
                and (
                    now_override.tzinfo is None
                    or now_override.utcoffset() is None
                )):
            raise ValueError("now must be timezone-aware")
        if (
                isinstance(retry_after_seconds, bool)
                or not isinstance(retry_after_seconds, int)
                or not 1 <= retry_after_seconds <= 3600):
            raise ValueError("retry_after_seconds must be between 1 and 3600")
        with self._session.begin() as session:
            # Cancellation also locks pending Outbox rows before Stage/Job
            # state. Keep one global order to avoid a cancellation/refusal cycle.
            pending_outbox_rows = session.execute(
                select(OutboxRecord)
                .where(
                    OutboxRecord.job_id == job_id,
                    OutboxRecord.state == "PENDING",
                )
                .order_by(OutboxRecord.id)
                .with_for_update()
            ).scalars().all()
            stage = self._find_stage(session, job_id, stage_key, lock=True)
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                raise InvalidStateTransition("Workflow Job no longer exists")
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.id == stage.workflow_id
                ).with_for_update()
            ).scalar_one_or_none()
            if workflow is None:
                raise InvalidStateTransition("Workflow no longer exists")

            # The refusal belongs to the exact Stage generation observed by
            # claim_attempt. A later successful claim increments the version;
            # terminal or non-claimable states also make this outcome stale.
            if (
                    stage.version != expected_stage_version
                    or stage.status not in (
                        StageState.PENDING.value,
                        StageState.RETRY_WAIT.value,
                    )
                    or job.state in (
                        JobState.CANCEL_REQUESTED.value,
                        JobState.CANCELLED.value,
                        JobState.FAILED.value,
                        JobState.FINISHED.value,
                    )
                    or workflow.state in (
                        WorkflowState.CANCEL_REQUESTED.value,
                        WorkflowState.CANCELLED.value,
                        WorkflowState.FAILED.value,
                        WorkflowState.FINISHED.value,
                    )):
                return None
            now = now_override or utcnow()
            if now.tzinfo is None or now.utcoffset() is None:
                raise ValueError("now must be timezone-aware")
            running_attempt = session.execute(
                select(AttemptRecord.id)
                .where(
                    AttemptRecord.stage_id == stage.id,
                    AttemptRecord.state == AttemptState.RUNNING.value,
                )
                .limit(1)
            ).scalar_one_or_none()
            if running_attempt is not None:
                return None

            event_deferrals = session.query(WorkflowEventRecord).filter_by(
                job_id=job_id,
                stage_id=stage.id,
                event_type="ATTEMPT_CAPACITY_DEFERRED",
            ).count()
            prior_deferrals = max(
                int(stage.capacity_deferral_count or 0),
                int(event_deferrals or 0),
            )
            existing_retry_at = stage.capacity_retry_not_before
            if (
                    existing_retry_at is not None
                    and (
                        existing_retry_at.tzinfo is None
                        or existing_retry_at.utcoffset() is None
                    )):
                existing_retry_at = existing_retry_at.replace(
                    tzinfo=timezone.utc
                )
            # The marker is captured while the Stage row is locked during
            # claim_attempt. It binds a refusal to the admission window that
            # observed capacity, not to the later time at which this task runs.
            if retryable:
                if admission_window_marker is None:
                    marker_version = expected_stage_version
                    marker_deferrals = prior_deferrals
                else:
                    if (
                            not isinstance(admission_window_marker, str)
                            or not re.fullmatch(
                                r"[0-9]{1,12}:[0-9]{1,12}",
                                admission_window_marker,
                            )):
                        raise ValueError("admission_window_marker is invalid")
                    marker_version_text, marker_deferrals_text = (
                        admission_window_marker.split(":", 1)
                    )
                    marker_version = int(marker_version_text)
                    marker_deferrals = int(marker_deferrals_text)
                if marker_version != expected_stage_version:
                    return None
                if marker_deferrals < prior_deferrals:
                    # A duplicate or delayed delivery from an already-consumed
                    # admission window must not consume budget or create a new
                    # wake-up, even after the prior retry deadline has elapsed.
                    return True
                if marker_deferrals > prior_deferrals:
                    return None

            # A fresh admission window cannot bypass a still-active retry delay.
            if (
                    retryable
                    and stage.capacity_deferral_stage_version == stage.version
                    and existing_retry_at is not None
                    and existing_retry_at > now):
                return True
            exhausted = retryable and prior_deferrals >= max_deferrals
            if retryable and not exhausted:
                if dry_run:
                    return True
                deferral_number = prior_deferrals + 1
                retry_not_before = now + timedelta(
                    seconds=retry_after_seconds
                )
                stage.capacity_deferral_count = deferral_number
                stage.capacity_retry_not_before = retry_not_before
                stage.capacity_retry_reason_codes = list(normalized)
                stage.capacity_deferral_stage_version = stage.version
                stage.capacity_wakeup_sequence = 0
                stage.capacity_retry_scan_after = None
                stage.capacity_wakeup_dead_at = None
                wakeup_outbox_id = _enqueue_durable_dispatch(
                    session,
                    workflow,
                    job_id,
                    None,
                    stage.id,
                    retry_not_before,
                    "capacity_retry",
                    "CAPACITY_RETRY_WAKEUP_ENQUEUED",
                    dedupe_identity="{}:{}:{}:0".format(
                        stage.id, stage.version, deferral_number
                    ),
                )
                _record_event(
                    session, job_id, stage.workflow_id,
                    "ATTEMPT_CAPACITY_DEFERRED",
                    stage_id=stage.id,
                    payload={
                        "reason_codes": normalized,
                        "deferral_number": deferral_number,
                        "max_deferrals": max_deferrals,
                        "stage_version": expected_stage_version,
                        "admission_window_marker": (
                            "{}:{}".format(marker_version, marker_deferrals)
                        ),
                        "retry_not_before": retry_not_before.isoformat(),
                        "wakeup_outbox_id": wakeup_outbox_id,
                    },
                )
                return True
            if dry_run:
                return False

            previous_stage = stage.status
            previous_job = job.state
            previous_workflow = workflow.state
            self._transition(stage, StageState.FAILED)
            for outbox_row in pending_outbox_rows:
                outbox_row.state = "CANCELLED"
                outbox_row.updated_at = now
            job.state = JobState.FAILED.value
            job.updated_at = now
            job.version += 1
            workflow.state = WorkflowState.FAILED.value
            workflow.updated_at = now
            _record_event(
                session, job_id, stage.workflow_id,
                "ATTEMPT_CAPACITY_BLOCKED",
                stage_id=stage.id,
                from_state=previous_job,
                to_state=JobState.FAILED.value,
                payload={
                    "reason_codes": normalized,
                    "previous_stage_state": previous_stage,
                    "previous_workflow_state": previous_workflow,
                    "deferral_count": prior_deferrals,
                    "max_deferrals": max_deferrals,
                    "stage_version": expected_stage_version,
                    "redrive": "resubmit_after_capacity_policy_or_pool_change",
                },
            )
            return False

    def claim_node_attempt(
            self, job_id, stage_key, lease_owner, lease_ttl_seconds=60,
            execution_ref=None, cpu_units=1):
        """Claim a DAG node only after every durable dependency is FINISHED."""
        return self.claim_attempt(
            job_id,
            stage_key,
            lease_owner=lease_owner,
            lease_ttl_seconds=lease_ttl_seconds,
            execution_backend="workflow_node",
            execution_ref=execution_ref,
            require_dependencies=True,
            cpu_units=cpu_units,
        )

    def complete_node_attempt(
            self, job_id, stage_key, attempt_id, validation_report,
            lease_token, metrics=None, pricing=None, artifacts=None):
        """Finish an internal DAG node under its current fenced lease."""
        if not isinstance(validation_report, dict):
            raise ValueError("validation_report must be a dictionary")
        if (
                validation_report.get("valid") is not True
                or not isinstance(validation_report.get("errors"), list)
                or validation_report.get("errors")):
            raise ValueError("A workflow node requires a successful validation report")
        artifacts = list(artifacts or [])
        if len(artifacts) > 1000:
            raise ValueError("a workflow node cannot publish more than 1000 artifacts")
        normalized_artifacts = []
        logical_names = set()
        from video_streaming.workflows.artifact_store import parse_artifact_uri
        for item in artifacts:
            if not isinstance(item, dict):
                raise ValueError("node artifacts must be dictionaries")
            logical_name = item.get("logical_name")
            artifact_type = item.get("artifact_type")
            output_id = item.get("output_id")
            if output_id is not None and (
                    not isinstance(output_id, str) or not output_id.strip()
                    or len(output_id) > 128):
                raise ValueError("artifact output_id must contain 1 to 128 characters")
            uri = item.get("uri")
            media_type = item.get("media_type")
            size_bytes = item.get("size_bytes")
            checksum = item.get("checksum_sha256")
            if not isinstance(logical_name, str) or not logical_name.strip() or len(logical_name) > 255:
                raise ValueError("artifact logical_name must contain 1 to 255 characters")
            if not isinstance(artifact_type, str) or not artifact_type.strip() or len(artifact_type) > 64:
                raise ValueError("artifact_type must contain 1 to 64 characters")
            parse_artifact_uri(uri)
            if logical_name in logical_names:
                raise ValueError("artifact logical_name values must be unique per Attempt")
            logical_names.add(logical_name)
            if media_type is not None and (
                    not isinstance(media_type, str) or len(media_type) > 128):
                raise ValueError("artifact media_type is invalid")
            if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes < 0:
                raise ValueError("artifact size_bytes must be a non-negative integer")
            if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum):
                raise ValueError("artifact checksum_sha256 must be a lowercase SHA-256 digest")
            normalized_artifacts.append({
                "logical_name": logical_name,
                "artifact_type": artifact_type,
                "output_id": output_id,
                "uri": uri,
                "media_type": media_type,
                "size_bytes": size_bytes,
                "checksum_sha256": checksum,
            })
        with self._session.begin() as session:
            stage = self._find_stage(session, job_id, stage_key, lock=True)
            if stage.operation in (
                    "video.output.upload_file",
                    "video.output.upload_directory"):
                plan_outputs_record = session.get(
                    PlanOutputsRecord, stage.workflow_id
                )
                if plan_outputs_record is not None:
                    if not normalized_artifacts:
                        raise ValueError(
                            "PlanOutputs v2 upload completion requires at least one Artifact"
                        )
                    declared_ids = {
                        item["output_id"]
                        for item in plan_outputs_record.document_json["outputs"]
                    }
                    if any(item["output_id"] not in declared_ids for item in normalized_artifacts):
                        raise ValueError("published artifact output_id is not declared by PlanOutputs v2")
                    if any(item["output_id"] is None for item in normalized_artifacts):
                        raise ValueError("PlanOutputs v2 published artifacts require output_id")
            attempt = session.get(AttemptRecord, attempt_id)
            if attempt is None or attempt.stage_id != stage.id:
                raise ValueError("Attempt does not belong to workflow stage")
            self._assert_attempt_lease(attempt, lease_token)
            if stage.status != StageState.PROCESSING.value:
                raise InvalidStateTransition(
                    "Only a processing workflow node can be completed"
                )
            if attempt.state != AttemptState.RUNNING.value:
                raise InvalidStateTransition("Workflow node Attempt is not running")
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                raise InvalidStateTransition("Workflow Job no longer exists")
            if job.state in (
                    JobState.CANCEL_REQUESTED.value,
                    JobState.CANCELLED.value,
                    JobState.FAILED.value,
                    JobState.FINISHED.value):
                # Fence a live worker after any terminal Job transition.
                now = utcnow()
                terminal_reason = "JOB_{}_BEFORE_NODE_COMPLETION".format(
                    job.state
                )
                previous_status = stage.status
                self._transition(stage, StageState.CANCELLED)
                started = attempt.started_at
                if started.tzinfo is None or started.utcoffset() is None:
                    started = started.replace(tzinfo=timezone.utc)
                attempt.state = AttemptState.CANCELLED.value
                attempt.finished_at = now
                attempt.duration_ms = max(0, int((now - started).total_seconds() * 1000))
                usage = dict(metrics or {})
                usage["duration_ms"] = attempt.duration_ms
                attempt.cpu_seconds = usage.get("cpu_seconds")
                attempt.peak_memory_bytes = usage.get("peak_memory_bytes")
                attempt.input_bytes = usage.get("input_bytes")
                attempt.output_bytes = usage.get("output_bytes")
                self._apply_attempt_accounting(attempt, usage, pricing)
                self._release_capacity_reservation_in_session(
                    session, attempt, lease_token=lease_token, now=now, reason="node_cancelled_terminal_job",
                )
                self._clear_attempt_lease(attempt)
                attempt.error_code = "JOB_TERMINAL"
                attempt.error_message = terminal_reason
                _record_event(
                    session, job_id, stage.workflow_id, "STAGE_CANCELLED",
                    from_state=previous_status, to_state=StageState.CANCELLED.value,
                    stage_id=stage.id, attempt_id=attempt_id,
                    payload={"reason": terminal_reason},
                )
                workflow = session.get(WorkflowRecord, stage.workflow_id)
                self._finalize_job_cancellation_if_idle(
                    session, job, workflow, now, terminal_reason
                )
                return False
            now = utcnow()
            previous_status = stage.status
            self._release_capacity_reservation_in_session(
                session, attempt, lease_token=lease_token, now=now,
                reason="node_completed",
            )
            self._complete_processing_attempt_in_session(
                attempt, metrics or {}, pricing
            )
            attempt.artifact_count = len(normalized_artifacts) + 1
            stage.status = StageState.FINISHED.value
            stage.updated_at = now
            stage.version += 1
            # Persist only bounded, non-sensitive validation metadata. Handler
            # payloads and arbitrary output values remain outside the control DB.
            artifact_id = new_id()
            safe_report = _metadata_with_plan_selection({
                "valid": True,
                "errors": [],
                "operation": stage.operation,
            }, job)
            session.add(ArtifactRecord(
                id=artifact_id,
                job_id=job_id,
                stage_id=stage.id,
                attempt_id=attempt_id,
                artifact_type="node_result",
                logical_name="node-result",
                uri="workflow://jobs/{}/stages/{}/attempts/{}/result".format(
                    job_id, stage_key, attempt_id
                ),
                media_type="application/json",
                status="AVAILABLE",
                metadata_json=safe_report,
            ))
            for published in normalized_artifacts:
                session.add(ArtifactRecord(
                    id=new_id(),
                    job_id=job_id,
                    stage_id=stage.id,
                    attempt_id=attempt_id,
                    artifact_type=published["artifact_type"],
                    output_id=published["output_id"],
                    logical_name=published["logical_name"],
                    uri=published["uri"],
                    media_type=published["media_type"],
                    size_bytes=published["size_bytes"],
                    checksum_sha256=published["checksum_sha256"],
                    status="AVAILABLE",
                    metadata_json=_metadata_with_plan_selection({}, job),
                ))
            _record_event(
                session,
                job_id,
                stage.workflow_id,
                "WORKFLOW_NODE_COMPLETED",
                from_state=previous_status,
                to_state=StageState.FINISHED.value,
                stage_id=stage.id,
                attempt_id=attempt_id,
                payload={"operation": stage.operation, "artifact_id": artifact_id},
            )
            unfinished = session.execute(
                select(func.count(StageRecord.id)).where(
                    StageRecord.workflow_id == stage.workflow_id,
                    StageRecord.status != StageState.FINISHED.value,
                )
            ).scalar_one()
            if unfinished == 0:
                workflow = session.get(WorkflowRecord, stage.workflow_id)
                job = session.get(JobRecord, job_id)
                workflow.state = WorkflowState.FINISHED.value
                workflow.updated_at = now
                job.state = JobState.FINISHED.value
                job.updated_at = now
                job.version += 1
                _record_event(
                    session,
                    job_id,
                    workflow.id,
                    "JOB_FINISHED",
                    from_state=JobState.RUNNING.value,
                    to_state=JobState.FINISHED.value,
                )
            else:
                workflow = session.get(WorkflowRecord, stage.workflow_id)
                if workflow.execution_backend == "durable_vod_v1":
                    if not (
                            workflow.workflow_version
                            and workflow.execution_plan_fingerprint
                            and workflow.execution_plan_schema_version):
                        raise InvalidStateTransition(
                            "Durable workflow continuation requires an immutable plan identity"
                        )
                    # Completion and continuation intent commit together.
                    _enqueue_durable_dispatch(
                        session,
                        workflow,
                        job_id,
                        attempt_id,
                        stage.id,
                        now,
                        reason="continue",
                        event_type="WORKFLOW_CONTINUATION_ENQUEUED",
                    )
            return True

    def list_jobs_with_expired_attempts(self, limit=100, now=None):
        """List bounded durable Jobs whose worker lease has expired.

        This is a recovery scan, not a claim. The subsequent node claim remains
        the concurrency fence; duplicate scheduler deliveries are harmless.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        statement = (
            select(JobRecord.id)
            .join(WorkflowRecord, WorkflowRecord.job_id == JobRecord.id)
            .join(StageRecord, StageRecord.workflow_id == WorkflowRecord.id)
            .join(AttemptRecord, AttemptRecord.stage_id == StageRecord.id)
            .where(
                WorkflowRecord.execution_backend == "durable_vod_v1",
                WorkflowRecord.execution_plan_json.is_not(None),
                JobRecord.state.in_(
                    (JobState.QUEUED.value, JobState.RUNNING.value)
                ),
                AttemptRecord.state == AttemptState.RUNNING.value,
                AttemptRecord.lease_token_hash.is_not(None),
                AttemptRecord.lease_expires_at.is_not(None),
                AttemptRecord.lease_expires_at <= now,
            )
            .distinct()
            .order_by(JobRecord.id)
            .limit(limit)
        )
        with self._session() as session:
            return list(session.execute(statement).scalars().all())

    def _stage_input_contract_satisfied(self, session, job_id, stage):
        """Read the current committed ingestion prefix for a Stage gate."""
        contract = (stage.input_contract_json or {}).get("provisional_input")
        if contract is None:
            return True
        if (
                not isinstance(contract, dict)
                or contract.get("version") != 1
                or contract.get("mode") not in (
                    "PROVISIONAL_PREFIX", "COMPLETE_SOURCE"
                )
        ):
            return False
        min_bytes = contract.get("min_bytes", 1)
        min_duration = contract.get("min_duration_seconds", 0)
        if (
                isinstance(min_bytes, bool) or not isinstance(min_bytes, int)
                or min_bytes < 1
                or isinstance(min_duration, bool)
                or not isinstance(min_duration, (int, float))
                or min_duration < 0
        ):
            return False
        from .incremental_ingestion import (
            IngestionChunkRecord, IngestionSessionRecord,
            IncrementalIngestionService,
        )
        ingestion = session.execute(
            select(IngestionSessionRecord).where(
                IngestionSessionRecord.id == contract.get("ingestion_id"),
                IngestionSessionRecord.job_id == job_id,
            )
        ).scalar_one_or_none()
        if ingestion is None or ingestion.state in ("CANCELLED", "FAILED"):
            return False
        if contract["mode"] == "COMPLETE_SOURCE" and (
                ingestion.state != "COMPLETE"
                or ingestion.final_artifact_id is None
                or ingestion.final_artifact_uri is None
        ):
            return False
        chunks = session.execute(
            select(IngestionChunkRecord)
            .where(IngestionChunkRecord.ingestion_id == ingestion.id)
            .order_by(IngestionChunkRecord.chunk_index)
        ).scalars().all()
        contiguous_bytes = 0
        expected_index = 0
        expected_offset = 0
        for chunk in chunks:
            if (
                    chunk.chunk_index != expected_index
                    or chunk.byte_offset != expected_offset
            ):
                break
            contiguous_bytes += chunk.size_bytes
            expected_offset += chunk.size_bytes
            expected_index += 1
        duration_seconds = (
            IncrementalIngestionService._contiguous_duration_seconds(chunks)
        )
        if contiguous_bytes < min_bytes:
            return False
        if min_duration and (
                duration_seconds is None or duration_seconds < min_duration
        ):
            return False
        return True

    def reconcile_capacity_deferred_stages(
            self, limit=100, publish_loss_grace_seconds=60, now=None):
        """Recreate lost capacity wake-ups with bounded, fair per-stage scans.

        Candidate discovery excludes terminal Jobs/Workflows and recently
        published wake-ups before applying the limit. A persisted scan cooldown
        moves rows blocked by a live Attempt, dependency, or in-flight Outbox
        row behind later candidates.
        Outbox rows for this wake-up are locked before Stage/Job/Workflow.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        if (
                isinstance(publish_loss_grace_seconds, bool)
                or not isinstance(publish_loss_grace_seconds, int)
                or not 1 <= publish_loss_grace_seconds <= 3600):
            raise ValueError("publish_loss_grace_seconds must be between 1 and 3600")
        now_override = now
        if (
                now_override is not None
                and (
                    now_override.tzinfo is None
                    or now_override.utcoffset() is None
                )):
            raise ValueError("now must be timezone-aware")
        candidate_now = now_override or utcnow()
        terminal_jobs = (
            JobState.CANCEL_REQUESTED.value,
            JobState.CANCELLED.value,
            JobState.FAILED.value,
            JobState.FINISHED.value,
        )
        terminal_workflows = (
            WorkflowState.CANCEL_REQUESTED.value,
            WorkflowState.CANCELLED.value,
            WorkflowState.FAILED.value,
            WorkflowState.FINISHED.value,
        )
        # Exclude a recently published wake-up before LIMIT. The locked
        # recheck below remains authoritative for concurrent outbox changes.
        wakeup_prefix = (
            literal("workflow.capacity_retry:")
            + cast(WorkflowRecord.id, String)
            + literal(":")
            + cast(StageRecord.id, String)
            + literal(":")
            + cast(StageRecord.version, String)
            + literal(":")
            + cast(StageRecord.capacity_deferral_count, String)
            + literal(":")
        )
        wakeup_pattern = wakeup_prefix + literal("%")
        latest_wakeup_state = (
            select(OutboxRecord.state)
            .where(
                OutboxRecord.job_id == WorkflowRecord.job_id,
                OutboxRecord.dedupe_key.like(wakeup_pattern),
            )
            .order_by(
                cast(func.split_part(OutboxRecord.dedupe_key, ":", 6), Integer).desc()
            )
            .limit(1)
            .correlate(WorkflowRecord, StageRecord)
            .scalar_subquery()
        )
        latest_wakeup_published_at = (
            select(OutboxRecord.published_at)
            .where(
                OutboxRecord.job_id == WorkflowRecord.job_id,
                OutboxRecord.dedupe_key.like(wakeup_pattern),
            )
            .order_by(
                cast(func.split_part(OutboxRecord.dedupe_key, ":", 6), Integer).desc()
            )
            .limit(1)
            .correlate(WorkflowRecord, StageRecord)
            .scalar_subquery()
        )
        publish_grace_cutoff = candidate_now - timedelta(
            seconds=publish_loss_grace_seconds
        )
        publish_grace_eligible = or_(
            latest_wakeup_state.is_(None),
            latest_wakeup_state != "PUBLISHED",
            latest_wakeup_published_at.is_(None),
            latest_wakeup_published_at <= publish_grace_cutoff,
        )
        with self._session() as session:
            candidates = session.execute(
                select(
                    StageRecord.id,
                    WorkflowRecord.id,
                    WorkflowRecord.job_id,
                    StageRecord.version,
                    StageRecord.capacity_deferral_count,
                )
                .join(
                    WorkflowRecord,
                    WorkflowRecord.id == StageRecord.workflow_id,
                )
                .join(JobRecord, JobRecord.id == WorkflowRecord.job_id)
                .where(
                    WorkflowRecord.execution_backend == "durable_vod_v1",
                    WorkflowRecord.dispatch_enabled.is_(True),
                    WorkflowRecord.state.notin_(terminal_workflows),
                    JobRecord.state.notin_(terminal_jobs),
                    StageRecord.status.in_(
                        (StageState.PENDING.value, StageState.RETRY_WAIT.value)
                    ),
                    StageRecord.capacity_retry_not_before.is_not(None),
                    StageRecord.capacity_retry_not_before <= candidate_now,
                    StageRecord.capacity_deferral_stage_version
                    == StageRecord.version,
                    StageRecord.capacity_deferral_count > 0,
                    or_(
                        StageRecord.capacity_retry_scan_after.is_(None),
                        StageRecord.capacity_retry_scan_after <= candidate_now,
                    ),
                    StageRecord.capacity_wakeup_dead_at.is_(None),
                    publish_grace_eligible,
                )
                .order_by(
                    StageRecord.capacity_retry_scan_after.asc().nulls_first(),
                    StageRecord.capacity_retry_not_before,
                    StageRecord.id,
                )
                .limit(limit)
            ).all()

        reconciled = 0
        for candidate in candidates:
            stage_id, workflow_id, job_id, candidate_version, candidate_deferrals = candidate
            prefix = "workflow.capacity_retry:{}:{}:{}:{}:".format(
                workflow_id, stage_id, candidate_version, candidate_deferrals
            )
            with self._session.begin() as session:
                # Match cancel_attempt exactly: lock every PENDING and
                # PROCESSING Outbox row for this Job in id order before Stage.
                session.execute(
                    select(OutboxRecord)
                    .where(
                        OutboxRecord.job_id == job_id,
                        OutboxRecord.state.in_(("PENDING", "PROCESSING")),
                    )
                    .order_by(OutboxRecord.id)
                    .with_for_update()
                ).scalars().all()
                # DEAD/PUBLISHED rows for this wake-up also precede Stage so
                # manual replay cannot race the dead-letter decision.
                session.execute(
                    select(OutboxRecord)
                    .where(
                        OutboxRecord.job_id == job_id,
                        OutboxRecord.dedupe_key.like(prefix + "%"),
                        OutboxRecord.state.in_(("PUBLISHED", "DEAD")),
                    )
                    .order_by(OutboxRecord.id)
                    .with_for_update()
                ).scalars().all()
                stage = session.execute(
                    select(StageRecord)
                    .where(StageRecord.id == stage_id)
                    .with_for_update()
                ).scalar_one_or_none()
                if stage is None:
                    continue
                job = session.execute(
                    select(JobRecord)
                    .where(JobRecord.id == job_id)
                    .with_for_update()
                ).scalar_one_or_none()
                workflow = session.execute(
                    select(WorkflowRecord)
                    .where(WorkflowRecord.id == workflow_id)
                    .with_for_update()
                ).scalar_one_or_none()
                if job is None or workflow is None:
                    continue

                now = now_override or utcnow()
                if now.tzinfo is None or now.utcoffset() is None:
                    raise ValueError("now must be timezone-aware")
                retry_not_before = stage.capacity_retry_not_before
                scan_after = stage.capacity_retry_scan_after
                if retry_not_before is not None and (
                        retry_not_before.tzinfo is None
                        or retry_not_before.utcoffset() is None):
                    retry_not_before = retry_not_before.replace(
                        tzinfo=timezone.utc
                    )
                if scan_after is not None and (
                        scan_after.tzinfo is None
                        or scan_after.utcoffset() is None):
                    scan_after = scan_after.replace(tzinfo=timezone.utc)

                if (
                        workflow.execution_backend != "durable_vod_v1"
                        or not workflow.dispatch_enabled
                        or job.state in terminal_jobs
                        or workflow.state in terminal_workflows
                        or stage.status not in (
                            StageState.PENDING.value,
                            StageState.RETRY_WAIT.value,
                        )
                        or stage.version != candidate_version
                        or stage.capacity_deferral_stage_version != stage.version
                        or int(stage.capacity_deferral_count or 0) != int(candidate_deferrals or 0)
                        or retry_not_before is None
                        or retry_not_before > now
                        or stage.capacity_wakeup_dead_at is not None
                        or (scan_after is not None and scan_after > now)):
                    continue

                def defer_scan():
                    stage.capacity_retry_scan_after = now + timedelta(
                        seconds=publish_loss_grace_seconds
                    )
                    stage.updated_at = now

                running_attempt = session.execute(
                    select(AttemptRecord.id)
                    .where(
                        AttemptRecord.stage_id == stage.id,
                        AttemptRecord.state == AttemptState.RUNNING.value,
                    )
                    .limit(1)
                ).scalar_one_or_none()
                if running_attempt is not None:
                    defer_scan()
                    continue
                if not self._stage_input_contract_satisfied(
                        session, job_id, stage):
                    defer_scan()
                    continue
                dependency_statuses = session.execute(
                    select(StageRecord.status)
                    .join(
                        StageDependencyRecord,
                        StageDependencyRecord.depends_on_stage_id
                        == StageRecord.id,
                    )
                    .where(
                        StageDependencyRecord.stage_id == stage.id,
                        StageDependencyRecord.workflow_id == stage.workflow_id,
                    )
                ).scalars().all()
                if any(
                        status != StageState.FINISHED.value
                        for status in dependency_statuses):
                    defer_scan()
                    continue

                # Re-read without acquiring a new Outbox lock after Stage. The
                # relevant pre-existing rows were locked above; a concurrent
                # insertion is visible after its Stage transaction commits.
                matching_outbox = session.execute(
                    select(OutboxRecord)
                    .where(
                        OutboxRecord.job_id == job_id,
                        OutboxRecord.dedupe_key.like(prefix + "%"),
                    )
                    .order_by(OutboxRecord.id)
                ).scalars().all()
                latest_outbox = max(
                    matching_outbox,
                    key=lambda row: int(row.dedupe_key.rsplit(":", 1)[-1]),
                    default=None,
                )
                if latest_outbox is not None:
                    if latest_outbox.state == "DEAD":
                        stage.capacity_wakeup_dead_at = now
                        stage.capacity_retry_scan_after = None
                        stage.updated_at = now
                        _record_event(
                            session,
                            job_id,
                            workflow.id,
                            "CAPACITY_RETRY_WAKEUP_DEAD",
                            stage_id=stage.id,
                            payload={
                                "outbox_id": latest_outbox.id,
                                "attempts": int(latest_outbox.attempts or 0),
                                "wakeup_sequence": int(
                                    latest_outbox.dedupe_key.rsplit(":", 1)[-1]
                                ),
                                "operator_action": "replay_dead_outbox",
                            },
                        )
                        continue
                    if latest_outbox.state in (
                            "PENDING", "PROCESSING", "CANCELLED"):
                        defer_scan()
                        continue
                    if latest_outbox.state == "PUBLISHED":
                        published_at = latest_outbox.published_at
                        if published_at is not None and (
                                published_at.tzinfo is None
                                or published_at.utcoffset() is None):
                            published_at = published_at.replace(
                                tzinfo=timezone.utc
                            )
                        if (
                                published_at is not None
                                and published_at > now - timedelta(
                                    seconds=publish_loss_grace_seconds
                                )):
                            stage.capacity_retry_scan_after = (
                                published_at + timedelta(
                                    seconds=publish_loss_grace_seconds
                                )
                            )
                            stage.updated_at = now
                            continue

                next_sequence = int(stage.capacity_wakeup_sequence or 0) + 1
                stage.capacity_wakeup_sequence = next_sequence
                stage.capacity_retry_scan_after = None
                outbox_id = _enqueue_durable_dispatch(
                    session,
                    workflow,
                    job_id,
                    None,
                    stage.id,
                    now,
                    "capacity_retry",
                    "CAPACITY_RETRY_WAKEUP_RECONCILED",
                    dedupe_identity="{}:{}:{}:{}".format(
                        stage.id,
                        stage.version,
                        stage.capacity_deferral_count,
                        next_sequence,
                    ),
                )
                if outbox_id is not None:
                    reconciled += 1
        return {"reconciled": reconciled, "candidates": len(candidates)}

    def get_ready_node_ids(self, job_id, now=None):
        """Return only nodes whose dependencies are FINISHED and stage is claimable.

        Expired PROCESSING leases are included so a replay can fence and recover
        a worker that died after broker delivery. Live attempts are never
        fanned out repeatedly.
        """
        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        snapshot = self.get_execution_plan(job_id)
        if snapshot is None:
            return []
        nodes = snapshot["plan"]["nodes"]
        node_by_id = {node["node_id"]: node for node in nodes}
        with self._session() as session:
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == job_id
                )
            ).scalar_one_or_none()
            job = session.get(JobRecord, job_id)
            if workflow is None or job is None or job.state in (
                    JobState.CANCEL_REQUESTED.value, JobState.CANCELLED.value, JobState.FAILED.value,
                    JobState.FINISHED.value):
                return []
            stages = session.execute(
                select(StageRecord).where(
                    StageRecord.workflow_id == workflow.id
                )
            ).scalars().all()
            by_key = {stage.stage_key: stage for stage in stages}
            claimable = set()
            for stage in stages:
                capacity_generation_matches = (
                    stage.capacity_deferral_stage_version == stage.version
                )
                capacity_retry_not_before = (
                    stage.capacity_retry_not_before
                    if capacity_generation_matches else None
                )
                if (
                        capacity_retry_not_before is not None
                        and (
                            capacity_retry_not_before.tzinfo is None
                            or capacity_retry_not_before.utcoffset() is None
                        )):
                    capacity_retry_not_before = (
                        capacity_retry_not_before.replace(tzinfo=timezone.utc)
                    )
                if (
                        capacity_retry_not_before is not None
                        and capacity_retry_not_before > now):
                    continue
                if (
                        capacity_generation_matches
                        and stage.capacity_wakeup_dead_at is not None):
                    continue
                # Scan cooldown throttles reconciliation candidate discovery only.
                # It must not hide a wake-up that has already reached the outbox.
                if stage.status == StageState.PENDING.value:
                    if self._stage_input_contract_satisfied(
                            session, job_id, stage):
                        claimable.add(stage.stage_key)
                elif stage.status == StageState.RETRY_WAIT.value:
                    if workflow.execution_backend != "durable_vod_v1":
                        if self._stage_input_contract_satisfied(
                                session, job_id, stage):
                            claimable.add(stage.stage_key)
                    else:
                        latest_attempt = session.execute(
                            select(AttemptRecord).where(
                                AttemptRecord.stage_id == stage.id,
                            ).order_by(AttemptRecord.attempt_number.desc())
                            .limit(1)
                        ).scalar_one_or_none()
                        retry_not_before = _durable_retry_not_before(
                            workflow, stage.stage_key, latest_attempt
                        )
                        if (
                                (retry_not_before is None or retry_not_before <= now)
                                and self._stage_input_contract_satisfied(
                                    session, job_id, stage
                                )
                        ):
                            claimable.add(stage.stage_key)
                elif stage.status == StageState.PROCESSING.value:
                    running = session.execute(
                        select(AttemptRecord).where(
                            AttemptRecord.stage_id == stage.id,
                            AttemptRecord.state == AttemptState.RUNNING.value,
                        ).order_by(AttemptRecord.attempt_number.desc())
                        .limit(1)
                    ).scalar_one_or_none()
                    expiry = running.lease_expires_at if running else None
                    if expiry is not None and (
                            expiry.tzinfo is None or expiry.utcoffset() is None):
                        expiry = expiry.replace(tzinfo=timezone.utc)
                    # Claim logic can recover only a concrete RUNNING
                    # Attempt with a hashed token and an expired lease. A
                    # missing Attempt or lease-free RUNNING row is corrupt/
                    # operator-owned state, not scheduler-ready work.
                    if (
                            running is not None
                            and running.lease_token_hash is not None
                            and expiry is not None
                            and expiry <= now
                            and self._stage_input_contract_satisfied(
                                session, job_id, stage
                            )):
                        claimable.add(stage.stage_key)

            ready = []
            for node in nodes:
                stage_key = node["stage_key"]
                if stage_key not in claimable:
                    continue
                dependency_keys = [
                    node_by_id[dependency]["stage_key"]
                    for dependency in node["depends_on"]
                ]
                if all(
                    dependency_key in by_key
                    and by_key[dependency_key].status == StageState.FINISHED.value
                    for dependency_key in dependency_keys
                ):
                    ready.append(node["node_id"])
            return ready

    def get_dependency_artifacts(self, job_id, node_id):
        """Return durable Artifact references from a node's completed parents."""
        snapshot = self.get_execution_plan(job_id)
        if snapshot is None:
            raise KeyError("workflow execution plan not found")
        nodes = {item["node_id"]: item for item in snapshot["plan"]["nodes"]}
        node = nodes.get(node_id)
        if node is None:
            raise KeyError("workflow node not found")
        dependency_keys = [
            nodes[parent]["stage_key"] for parent in node["depends_on"]
        ]
        if not dependency_keys:
            return {}
        with self._session() as session:
            rows = session.execute(
                select(ArtifactRecord, StageRecord.stage_key)
                .join(StageRecord, StageRecord.id == ArtifactRecord.stage_id)
                .where(
                    ArtifactRecord.job_id == job_id,
                    StageRecord.stage_key.in_(dependency_keys),
                    ArtifactRecord.status == "AVAILABLE",
                    ArtifactRecord.uri.like("s3://%"),
                ).order_by(ArtifactRecord.created_at, ArtifactRecord.id)
            ).all()
            result = {key: [] for key in dependency_keys}
            for artifact, stage_key in rows:
                result[stage_key].append({
                    "artifact_id": artifact.id,
                    "artifact_type": artifact.artifact_type,
                    "logical_name": artifact.logical_name,
                    "uri": artifact.uri,
                    "media_type": artifact.media_type,
                    "size_bytes": artifact.size_bytes,
                    "checksum_sha256": artifact.checksum_sha256,
                })
            return result

    def renew_attempt_lease(
            self,
            job_id,
            stage_key,
            attempt_id,
            lease_token,
            lease_ttl_seconds=60):
        """Extend a live lease; an expired or stale worker cannot resurrect it."""
        ttl = self._validated_lease_ttl(lease_ttl_seconds)
        with self._session.begin() as session:
            stage = self._find_stage(session, job_id, stage_key, lock=True)
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id,
                    AttemptRecord.stage_id == stage.id,
                ).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                raise AttemptLeaseLost("Attempt lease is no longer valid")
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                raise AttemptLeaseLost("Attempt Job is no longer available")
            # Lock order is Stage -> Attempt -> Job -> Reservation -> Scope.
            # A supervisor fence therefore cannot race a renewal, even when
            # the renewing worker's wall clock has stepped backwards.
            now = utcnow()
            self._assert_attempt_lease(attempt, lease_token, now=now)
            attempt.heartbeat_at = now
            attempt.lease_expires_at = now + timedelta(seconds=ttl)
            self._renew_capacity_reservation_in_session(session, attempt, now)
            scope = session.execute(
                select(AttemptScopeOwnershipRecord).where(
                    AttemptScopeOwnershipRecord.attempt_id == attempt.id
                ).with_for_update()
            ).scalar_one_or_none()
            if scope is not None and scope.state != "REGISTERED":
                raise AttemptLeaseLost(
                    "Attempt scope has been fenced or requires supervisor reconciliation"
                )
            return attempt.lease_expires_at

    def claim_publication_attempt(
            self,
            job_id,
            stage_key,
            lease_owner,
            lease_ttl_seconds=60,
            execution_backend="celery",
            execution_ref=None,
            processing_attempt_id=None,
            pricing=None,
            package_output_key=None,
            package_output_bucket=None,
            package_output_kind="package"):
        """Claim a fresh publication attempt for an already validated artifact.

        Processing and publication are separate attempts. The validation report
        is the durable hand-off; no processing lease token is reused or sent
        through Celery.
        """
        if (
                not isinstance(lease_owner, str)
                or not lease_owner.strip()
                or len(lease_owner) > 255):
            raise ValueError("lease_owner must contain 1 to 255 characters")
        if (package_output_key is None) != (package_output_bucket is None):
            raise ValueError(
                "package_output_key and package_output_bucket must be supplied together"
            )
        if package_output_key is not None:
            if not isinstance(package_output_bucket, str) or not package_output_bucket:
                raise ValueError("package_output_bucket is required")
            if package_output_kind not in ("package", "single_file"):
                raise ValueError("unsupported package_output_kind")
            # Validate the logical key before creating a durable Attempt.
            attempt_scoped_object_key(package_output_key, "validation-id")

        ttl = self._validated_lease_ttl(lease_ttl_seconds)
        self._recover_expired_attempt_for_stage(
            job_id, stage_key, pricing=pricing
        )
        lease_token = secrets.token_urlsafe(32)
        lease_token_hash = hashlib.sha256(
            lease_token.encode("utf-8")
        ).hexdigest()

        with self._session.begin() as session:
            _lock_capacity_activation_gate(session, shared=True)
            if _cpu_capacity_pool_enabled(session):
                raise InvalidStateTransition(
                    "publication Attempt claims are disabled while a CPU capacity pool is enabled "
                    "because this legacy path does not reserve CPU capacity"
                )
            stage = self._find_stage(session, job_id, stage_key, lock=True)
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            if workflow.execution_backend == "durable_vod_v1":
                raise InvalidStateTransition(
                    "Legacy publication task cannot claim an Attempt owned by the durable workflow executor"
                )
            if stage.status in (
                    StageState.VALIDATED.value,
                    StageState.PUBLISHING.value):
                running = session.execute(
                    select(AttemptRecord).where(
                        AttemptRecord.stage_id == stage.id,
                        AttemptRecord.state == AttemptState.RUNNING.value,
                    ).order_by(AttemptRecord.attempt_number.desc())
                    .with_for_update()
                ).scalar_one_or_none()
                if running is not None:
                    raise StageAlreadyRunning(
                        "Stage {} already has an active publication attempt"
                        .format(stage_key)
                    )
                elif stage.status == StageState.PUBLISHING.value:
                    raise StageAlreadyRunning(
                        "Stage {} is publishing without an active Attempt".format(
                            stage_key
                        )
                    )

            if stage.status not in (
                    StageState.VALIDATED.value,
                    StageState.RETRY_WAIT.value):
                raise InvalidStateTransition(
                    "Cannot claim publication for stage {} from {}".format(
                        stage_key, stage.status
                    )
                )

            validation_artifact = session.execute(
                select(ArtifactRecord).where(
                    ArtifactRecord.stage_id == stage.id,
                    ArtifactRecord.artifact_type == "validation_report",
                    ArtifactRecord.logical_name == "validation-report",
                    ArtifactRecord.status == "AVAILABLE",
                ).order_by(ArtifactRecord.created_at.desc())
            ).scalars().first()
            report = (
                validation_artifact.metadata_json
                if validation_artifact is not None else None
            )
            if (
                    not isinstance(report, dict)
                    or report.get("valid") is not True
                    or not isinstance(report.get("errors"), list)
                    or report.get("errors")):
                raise InvalidStateTransition(
                    "Publication requires a persisted successful validation report"
                )
            processing_attempt = (
                session.get(AttemptRecord, validation_artifact.attempt_id)
                if validation_artifact is not None else None
            )
            if (
                    processing_attempt is None
                    or processing_attempt.state != AttemptState.SUCCEEDED.value
                    or (
                        processing_attempt_id is not None
                        and validation_artifact.attempt_id != processing_attempt_id
                    )):
                raise InvalidStateTransition(
                    "Publication requires the requested terminal successful "
                    "processing Attempt"
                )

            active = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.stage_id == stage.id,
                    AttemptRecord.state == AttemptState.RUNNING.value,
                ).with_for_update()
            ).scalars().first()
            if active is not None:
                raise StageAlreadyRunning(
                    "Stage {} already has an active attempt".format(stage_key)
                )

            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None or job.state in (
                    JobState.CANCEL_REQUESTED.value,
                    JobState.CANCELLED.value,
                    JobState.FAILED.value,
                    JobState.FINISHED.value):
                raise InvalidStateTransition(
                    "A terminal or missing Job cannot claim publication"
                )

            # Publication lease timing starts after all row locks and
            # eligibility checks, not before a potentially blocking Job lock.
            now = utcnow()
            lease_expires_at = now + timedelta(seconds=ttl)
            previous_status = stage.status
            if stage.status == StageState.RETRY_WAIT.value:
                self._transition(stage, StageState.VALIDATED)
            else:
                stage.updated_at = now
                stage.version += 1

            next_number = session.execute(
                select(func.coalesce(func.max(AttemptRecord.attempt_number), 0))
                .where(AttemptRecord.stage_id == stage.id)
            ).scalar_one() + 1
            attempt_id = new_id()
            attempt_metrics = {}
            if package_output_key is not None:
                attempt_manifest_key = attempt_scoped_object_key(
                    package_output_key, attempt_id
                )
                attempt_prefix = attempt_manifest_key.rsplit("/", 1)[0]
                namespace = {
                    "kind": package_output_kind,
                    "bucket": package_output_bucket,
                    "logical_key": package_output_key,
                    "prefix": attempt_prefix,
                }
                if package_output_kind == "package":
                    namespace["inventory_key"] = (
                        "{}/.{}.artifacts.json".format(
                            attempt_prefix,
                            package_output_key.rsplit("/", 1)[-1],
                        )
                    )
                else:
                    namespace["object_key"] = attempt_manifest_key
                attempt_metrics["package_publication"] = namespace
            attempt_metrics = _attempt_metrics_with_plan_selection(
                attempt_metrics, job
            )
            session.add(AttemptRecord(
                id=attempt_id,
                stage_id=stage.id,
                attempt_number=next_number,
                state=AttemptState.RUNNING.value,
                execution_backend=execution_backend,
                execution_ref=execution_ref,
                lease_owner=lease_owner.strip(),
                lease_token_hash=lease_token_hash,
                lease_expires_at=lease_expires_at,
                heartbeat_at=now,
                started_at=now,
                metrics_json=attempt_metrics,
            ))
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            workflow.state = WorkflowState.RUNNING.value
            workflow.updated_at = now
            job.state = JobState.RUNNING.value
            job.updated_at = now
            job.version += 1
            _record_event(
                session,
                job_id,
                workflow.id,
                "STAGE_PUBLICATION_ATTEMPT_CLAIMED",
                from_state=previous_status,
                to_state=stage.status,
                stage_id=stage.id,
                attempt_id=attempt_id,
                payload={
                    "stage_key": stage_key,
                    "attempt_number": next_number,
                    "execution_backend": execution_backend,
                    "execution_ref": execution_ref,
                    "lease_owner": lease_owner.strip(),
                    "lease_expires_at": lease_expires_at.isoformat(),
                    "validation_artifact_id": validation_artifact.id,
                },
            )
            return attempt_id, next_number, lease_token, lease_expires_at

    def start_attempt(
            self,
            job_id,
            stage_key,
            execution_backend="celery",
            execution_ref=None):
        """Start or idempotently recover the currently-running stage attempt."""
        with self._session.begin() as session:
            _lock_capacity_activation_gate(session, shared=True)
            if _cpu_capacity_pool_enabled(session):
                raise InvalidStateTransition(
                    "legacy start_attempt is disabled while a CPU capacity pool is enabled "
                    "because it does not reserve CPU capacity"
                )
            stage = self._find_stage(session, job_id, stage_key, lock=True)
            # Match cancellation's Stage -> Job lock order. A retry or
            # idempotent execution_ref replay must never reopen a cancelled
            # or terminal Job.
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None or job.state not in (
                    JobState.QUEUED.value,
                    JobState.RUNNING.value):
                raise InvalidStateTransition(
                    "Cannot start an Attempt for a missing or terminal Job"
                )
            if stage.status in (
                    StageState.PROCESSING.value,
                    StageState.VALIDATED.value,
                    StageState.PUBLISHING.value):
                running = session.execute(
                    select(AttemptRecord).where(
                        AttemptRecord.stage_id == stage.id,
                        AttemptRecord.state == AttemptState.RUNNING.value,
                    ).order_by(AttemptRecord.attempt_number.desc())
                ).scalar_one_or_none()
                if (
                        stage.status == StageState.PROCESSING.value
                        and running is not None
                        and running.execution_ref == execution_ref):
                    return running.id, running.attempt_number
                raise StageAlreadyRunning(
                    "Stage {} already has an active attempt or publication"
                    .format(stage_key)
                )

            current = StageState(stage.status)
            if StageState.PROCESSING not in ALLOWED_STAGE_TRANSITIONS[current]:
                raise InvalidStateTransition(
                    "Cannot start stage {} from {}".format(stage_key, current.value)
                )

            previous_status = stage.status
            next_number = session.execute(
                select(func.coalesce(func.max(AttemptRecord.attempt_number), 0))
                .where(AttemptRecord.stage_id == stage.id)
            ).scalar_one() + 1
            attempt_id = new_id()
            session.add(AttemptRecord(
                id=attempt_id,
                stage_id=stage.id,
                attempt_number=next_number,
                state=AttemptState.RUNNING.value,
                execution_backend=execution_backend,
                execution_ref=execution_ref,
                started_at=utcnow(),
                metrics_json=_attempt_metrics_with_plan_selection({}, job),
            ))
            stage.status = StageState.PROCESSING.value
            stage.updated_at = utcnow()
            stage.version += 1
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            workflow.state = WorkflowState.RUNNING.value
            workflow.updated_at = utcnow()
            job.state = JobState.RUNNING.value
            job.updated_at = utcnow()
            job.version += 1
            _record_event(
                session,
                job_id,
                workflow.id,
                "STAGE_ATTEMPT_STARTED",
                from_state=previous_status,
                to_state=StageState.PROCESSING.value,
                stage_id=stage.id,
                attempt_id=attempt_id,
                payload={
                    "stage_key": stage_key,
                    "attempt_number": next_number,
                    "execution_backend": execution_backend,
                    "execution_ref": execution_ref,
                },
            )
            return attempt_id, next_number

    def _transition(self, stage, target):
        current = StageState(stage.status)
        if target not in ALLOWED_STAGE_TRANSITIONS[current]:
            raise InvalidStateTransition(
                "Illegal workflow stage transition: {} -> {}".format(
                    current.value, target.value
                )
            )
        stage.status = target.value
        stage.updated_at = utcnow()
        stage.version += 1

    def mark_validated(
            self,
            job_id,
            stage_key,
            attempt_id,
            validation_report,
            lease_token=None,
            complete_attempt=False,
            metrics=None,
            pricing=None):
        """Persist a validation report; optionally close the processing attempt."""
        if not isinstance(validation_report, dict):
            raise ValueError("validation_report must be a dictionary")
        if validation_report.get("valid") is not True:
            raise ValueError("Only a valid report can validate a workflow stage")
        errors = validation_report.get("errors")
        if not isinstance(errors, list) or errors:
            raise ValueError("A valid report must contain an empty errors list")
        with self._session.begin() as session:
            stage = self._find_stage(session, job_id, stage_key, lock=True)
            attempt = session.get(AttemptRecord, attempt_id)
            if attempt is None or attempt.stage_id != stage.id:
                raise ValueError("Attempt does not belong to workflow stage")
            self._assert_attempt_lease(attempt, lease_token)
            if attempt.state == AttemptState.RUNNING.value:
                job = session.execute(
                    select(JobRecord).where(
                        JobRecord.id == job_id
                    ).with_for_update()
                ).scalar_one_or_none()
                if job is None:
                    raise InvalidStateTransition("Workflow Job no longer exists")
                # Validation may have waited behind a sibling's Job lock.
                # Recheck ownership after that wait so an expired lease cannot
                # publish a validation report or acknowledge stale success.
                self._assert_attempt_lease(attempt, lease_token)
                if job.state in (
                        JobState.CANCEL_REQUESTED.value,
                        JobState.CANCELLED.value,
                        JobState.FAILED.value,
                        JobState.FINISHED.value):
                    workflow = session.get(WorkflowRecord, stage.workflow_id)
                    return self._acknowledge_attempt_cancellation(
                        session, job, workflow, stage, attempt,
                        "JOB_{}_BEFORE_STAGE_VALIDATION".format(job.state),
                        metrics=metrics, pricing=pricing,
                    )
            if stage.status == StageState.VALIDATED.value:
                existing = session.execute(
                    select(ArtifactRecord).where(
                        ArtifactRecord.stage_id == stage.id,
                        ArtifactRecord.attempt_id == attempt_id,
                        ArtifactRecord.logical_name == "validation-report",
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    if complete_attempt and attempt.state == AttemptState.RUNNING.value:
                        self._release_capacity_reservation_in_session(
                            session, attempt, lease_token=lease_token,
                            reason="validation_replay_completed",
                        )
                        self._complete_processing_attempt_in_session(
                            attempt, metrics, pricing
                        )
                        _record_event(
                            session,
                            job_id,
                            stage.workflow_id,
                            "STAGE_PROCESSING_ATTEMPT_COMPLETED",
                            from_state=AttemptState.RUNNING.value,
                            to_state=AttemptState.SUCCEEDED.value,
                            stage_id=stage.id,
                            attempt_id=attempt_id,
                            payload={
                                "validation_artifact_id": existing.id,
                                "idempotent_validation_replay": True,
                            },
                        )
                    return False
            if attempt.state != AttemptState.RUNNING.value:
                raise InvalidStateTransition(
                    "Only a running attempt can validate a workflow stage"
                )
            previous_status = stage.status
            self._transition(stage, StageState.VALIDATED)
            stage.output_contract_json = {
                "validation": validation_report,
            }
            validation_artifact_id = new_id()
            session.add(ArtifactRecord(
                id=validation_artifact_id,
                job_id=job_id,
                stage_id=stage.id,
                attempt_id=attempt_id,
                artifact_type="validation_report",
                logical_name="validation-report",
                uri="workflow://jobs/{}/stages/{}/attempts/{}/validation-report".format(
                    job_id, stage_key, attempt_id
                ),
                media_type="application/json",
                status="AVAILABLE",
                metadata_json=_metadata_with_plan_selection(validation_report, job),
            ))
            _record_event(
                session,
                job_id,
                stage.workflow_id,
                "STAGE_VALIDATED",
                from_state=previous_status,
                to_state=StageState.VALIDATED.value,
                stage_id=stage.id,
                attempt_id=attempt_id,
                payload={
                    "report_valid": validation_report.get("valid"),
                    "error_count": len(validation_report.get("errors", [])),
                },
            )
            if complete_attempt:
                self._release_capacity_reservation_in_session(
                    session, attempt, lease_token=lease_token,
                    reason="validation_completed",
                )
                self._complete_processing_attempt_in_session(
                    attempt, metrics, pricing
                )
                _record_event(
                    session,
                    job_id,
                    stage.workflow_id,
                    "STAGE_PROCESSING_ATTEMPT_COMPLETED",
                    from_state=AttemptState.RUNNING.value,
                    to_state=AttemptState.SUCCEEDED.value,
                    stage_id=stage.id,
                    attempt_id=attempt_id,
                    payload={"validation_artifact_id": validation_artifact_id},
                )
            return True

    @staticmethod
    def _complete_processing_attempt_in_session(attempt, metrics, pricing):
        """Close the processing attempt while leaving the Stage VALIDATED."""
        if attempt.state != AttemptState.RUNNING.value:
            raise InvalidStateTransition("Processing attempt is not running")
        now = utcnow()
        attempt.state = AttemptState.SUCCEEDED.value
        attempt.finished_at = now
        started = attempt.started_at
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        attempt.duration_ms = max(
            0, int((now - started).total_seconds() * 1000)
        )
        usage = dict(metrics or {})
        usage["duration_ms"] = attempt.duration_ms
        attempt.cpu_seconds = usage.get("cpu_seconds")
        attempt.peak_memory_bytes = usage.get("peak_memory_bytes")
        attempt.input_bytes = usage.get("input_bytes")
        attempt.output_bytes = usage.get("output_bytes")
        # The validation report is the processing Attempt's durable artifact.
        # Publication artifacts are counted later on the separate Attempt.
        attempt.artifact_count = max(1, int(attempt.artifact_count or 0))
        WorkflowRepository._apply_attempt_accounting(attempt, usage, pricing)
        # The process-local token is no longer useful after the processing
        # attempt is terminal. Clear the complete lease tuple atomically.
        WorkflowRepository._clear_attempt_lease(attempt)

    @staticmethod
    def _clear_attempt_lease(attempt):
        attempt.lease_owner = None
        attempt.lease_token_hash = None
        attempt.lease_expires_at = None
        attempt.heartbeat_at = None

    def complete_processing_attempt(
            self, job_id, stage_key, attempt_id, validation_report,
            lease_token, metrics=None, pricing=None):
        """Validate output and close its processing attempt in one transaction."""
        return self.mark_validated(
            job_id,
            stage_key,
            attempt_id,
            validation_report,
            lease_token=lease_token,
            complete_attempt=True,
            metrics=metrics,
            pricing=pricing,
        )

    def start_publishing(
            self, job_id, stage_key, attempt_id, lease_token=None):
        with self._session.begin() as session:
            stage = self._find_stage(session, job_id, stage_key, lock=True)
            attempt = session.get(AttemptRecord, attempt_id)
            if attempt is None or attempt.stage_id != stage.id:
                raise ValueError("Attempt does not belong to workflow stage")
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                raise InvalidStateTransition("Workflow Job no longer exists")
            # The Job lock can block behind cancellation/terminal-state
            # transitions. Check the lease immediately after obtaining it,
            # before interpreting the Attempt's state, so an expired/replaced
            # lease is consistently reported as AttemptLeaseLost.
            self._assert_attempt_lease(attempt, lease_token)
            if (
                    stage.status == StageState.PUBLISHING.value
                    and attempt.state != AttemptState.RUNNING.value):
                raise StageAlreadyRunning(
                    "Stage {} is already being published by another attempt"
                    .format(stage_key)
                )
            if attempt.state != AttemptState.RUNNING.value:
                raise InvalidStateTransition("Attempt is not running")
            if job.state in (
                    JobState.CANCEL_REQUESTED.value,
                    JobState.CANCELLED.value,
                    JobState.FAILED.value,
                    JobState.FINISHED.value):
                workflow = session.get(WorkflowRecord, stage.workflow_id)
                return self._acknowledge_attempt_cancellation(
                    session, job, workflow, stage, attempt,
                    "JOB_{}_BEFORE_PUBLICATION".format(job.state),
                )
            if stage.status == StageState.PUBLISHING.value:
                return False
            previous_status = stage.status
            self._transition(stage, StageState.PUBLISHING)
            _record_event(
                session,
                job_id,
                stage.workflow_id,
                "STAGE_PUBLISHING",
                from_state=previous_status,
                to_state=StageState.PUBLISHING.value,
                stage_id=stage.id,
                attempt_id=attempt_id,
            )

    @staticmethod
    def _build_cost_accounting(metrics, pricing):
        """Build an immutable price-card snapshot and coverage-aware estimate."""
        if not pricing:
            return None

        model_id = str(pricing.get("model_id") or "").strip()
        if not model_id:
            raise ValueError("A priced attempt requires a non-empty model_id")

        model_version = str(
            pricing.get("model_version") or pricing.get("version") or ""
        ).strip()
        if not model_version:
            match = re.search(r"-v([0-9]+)$", model_id)
            if match:
                model_version = match.group(1)
            else:
                raise ValueError(
                    "A price card requires model_version; use immutable versions"
                )

        currency = str(pricing.get("currency") or "").strip().upper()
        if not re.fullmatch(r"[A-Z]{3}|RUNIT", currency):
            raise ValueError("Pricing currency must be a three-letter code or RUNIT")

        rates = {}
        for key in ("cpu_per_second", "memory_gb_second", "storage_gb"):
            try:
                value = float(pricing.get(key, 0.0))
            except (TypeError, ValueError):
                raise ValueError("Invalid price-card rate: {}".format(key))
            if not math.isfinite(value) or value < 0:
                raise ValueError(
                    "Price-card rates must be finite and non-negative: {}".format(key)
                )
            rates[key] = value
        if not any(value > 0 for value in rates.values()):
            raise ValueError("At least one price-card rate must be greater than zero")

        snapshot = {
            "schema_version": 1,
            "model_id": model_id,
            "model_version": model_version,
            "currency": currency,
            "rates": rates,
            "rate_basis": {
                "cpu_per_second": "CPU-second",
                "memory_gb_second": (
                    "GiB-second estimated as measured peak RSS multiplied by "
                    "encoder processing duration; full attempt duration is a "
                    "conservative fallback when encoder duration is unavailable"
                ),
                "storage_gb": "GiB of published output bytes",
            },
            "excluded_dimensions": [
                "gpu_compute",
                "network_ingress",
                "network_egress",
                "provider_invoice_reconciliation",
                "worker_idle_and_control_plane",
                "power_and_cooling",
            ],
        }

        components = {}
        missing_dimensions = []
        required_dimensions = []
        measured_dimensions = []

        cpu_rate = rates["cpu_per_second"]
        if cpu_rate > 0:
            required_dimensions.append("cpu_compute")
            cpu_seconds = metrics.get("cpu_seconds")
            if cpu_seconds is None:
                missing_dimensions.append("cpu_compute")
                quantity = None
            else:
                quantity = float(cpu_seconds)
                if not math.isfinite(quantity) or quantity < 0:
                    raise ValueError("cpu_seconds must be finite and non-negative")
                measured_dimensions.append("cpu_compute")
            components["cpu_compute"] = {
                "quantity": quantity,
                "unit": "CPU-second",
                "rate": cpu_rate,
                "amount": (
                    round(quantity * cpu_rate, 8)
                    if quantity is not None else None
                ),
            }

        memory_rate = rates["memory_gb_second"]
        if memory_rate > 0:
            required_dimensions.append("memory")
            peak_memory = metrics.get("peak_memory_bytes")
            # Prefer measured encoder wall time; fall back to full attempt
            # duration as a conservative upper-bound approximation.
            duration_ms = metrics.get(
                "memory_duration_ms", metrics.get("duration_ms")
            )
            if peak_memory is None or duration_ms is None:
                missing_dimensions.append("memory")
                quantity = None
            else:
                peak_memory = float(peak_memory)
                duration_ms = float(duration_ms)
                if (
                    not math.isfinite(peak_memory)
                    or peak_memory < 0
                    or not math.isfinite(duration_ms)
                    or duration_ms < 0
                ):
                    raise ValueError(
                        "Memory and duration metrics must be finite and non-negative"
                    )
                quantity = (peak_memory / (1024.0 ** 3)) * (duration_ms / 1000.0)
                measured_dimensions.append("memory")
            components["memory"] = {
                "quantity": quantity,
                "unit": "GiB-second",
                "rate": memory_rate,
                "amount": (
                    round(quantity * memory_rate, 8)
                    if quantity is not None else None
                ),
            }

        storage_rate = rates["storage_gb"]
        if storage_rate > 0:
            required_dimensions.append("storage")
            output_bytes = metrics.get("output_bytes")
            if output_bytes is None:
                missing_dimensions.append("storage")
                quantity = None
            else:
                output_bytes = float(output_bytes)
                if not math.isfinite(output_bytes) or output_bytes < 0:
                    raise ValueError("output_bytes must be finite and non-negative")
                quantity = output_bytes / (1024.0 ** 3)
                measured_dimensions.append("storage")
            components["storage"] = {
                "quantity": quantity,
                "unit": "GiB",
                "rate": storage_rate,
                "amount": (
                    round(quantity * storage_rate, 8)
                    if quantity is not None else None
                ),
            }

        known_amounts = [
            item["amount"] for item in components.values()
            if item["amount"] is not None
        ]
        estimated_cost = (
            round(sum(known_amounts), 8) if known_amounts else None
        )
        coverage = {
            "complete": not missing_dimensions,
            "required_dimensions": required_dimensions,
            "measured_dimensions": measured_dimensions,
            "missing_dimensions": missing_dimensions,
            "excluded_dimensions": list(snapshot["excluded_dimensions"]),
            "not_priced_dimensions": [
                key for key, value in rates.items() if value == 0
            ],
        }
        return {
            "snapshot": snapshot,
            "breakdown": {
                "schema_version": 1,
                "components": components,
                "coverage": coverage,
                "partial_estimated_cost": estimated_cost,
            },
            "estimated_cost": estimated_cost,
            "complete": coverage["complete"],
        }

    @staticmethod
    def _apply_attempt_accounting(attempt, metrics, pricing):
        """Persist usage, a frozen price-card snapshot and explicit coverage."""
        # Preserve non-sensitive lifecycle metadata (for example the package
        # inventory namespace) while replacing the measured usage projection.
        merged_metrics = dict(attempt.metrics_json or {})
        merged_metrics.update(dict(metrics or {}))
        metrics = merged_metrics
        accounting = WorkflowRepository._build_cost_accounting(
            metrics, pricing
        )
        if accounting is None:
            attempt.metrics_json = metrics
            return metrics

        attempt.estimated_cost = accounting["estimated_cost"]
        attempt.cost_currency = accounting["snapshot"]["currency"]
        attempt.pricing_model_id = accounting["snapshot"]["model_id"]
        attempt.pricing_model_version = accounting["snapshot"]["model_version"]
        attempt.pricing_snapshot_json = accounting["snapshot"]
        metrics["cost_accounting"] = accounting["breakdown"]
        attempt.metrics_json = metrics
        return metrics

    def finish_stage(
            self,
            job_id,
            stage_key,
            attempt_id,
            artifacts=None,
            metrics=None,
            pricing=None,
            lease_token=None):
        """Complete the durable stage after publication has been verified."""
        artifacts = list(artifacts or [])
        metrics = dict(metrics or {})
        with self._session.begin() as session:
            stage = self._find_stage(session, job_id, stage_key, lock=True)
            attempt = session.get(AttemptRecord, attempt_id)
            if attempt is None or attempt.stage_id != stage.id:
                raise ValueError("Attempt does not belong to workflow stage")
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                raise InvalidStateTransition("Workflow Job no longer exists")
            if attempt.state != AttemptState.RUNNING.value:
                if attempt.state == AttemptState.SUCCEEDED.value and \
                        stage.status == StageState.FINISHED.value:
                    return False
                self._assert_attempt_lease(attempt, lease_token)
                raise InvalidStateTransition("Attempt is not running")
            self._assert_attempt_lease(attempt, lease_token)
            if job.state in (
                    JobState.CANCEL_REQUESTED.value,
                    JobState.CANCELLED.value,
                    JobState.FAILED.value,
                    JobState.FINISHED.value):
                workflow = session.get(WorkflowRecord, stage.workflow_id)
                return self._acknowledge_attempt_cancellation(
                    session, job, workflow, stage, attempt,
                    "JOB_{}_BEFORE_STAGE_FINISH".format(job.state),
                    metrics=metrics, pricing=pricing,
                )
            previous_status = stage.status
            self._transition(stage, StageState.FINISHED)
            finished_at = utcnow()
            attempt.state = AttemptState.SUCCEEDED.value
            attempt.finished_at = finished_at
            started = attempt.started_at
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            attempt.duration_ms = max(
                0, int((finished_at - started).total_seconds() * 1000)
            )
            metrics["duration_ms"] = attempt.duration_ms
            attempt.cpu_seconds = metrics.get("cpu_seconds")
            attempt.peak_memory_bytes = metrics.get("peak_memory_bytes")
            attempt.input_bytes = metrics.get("input_bytes")
            attempt.output_bytes = metrics.get("output_bytes")
            self._apply_attempt_accounting(attempt, metrics, pricing)
            self._release_capacity_reservation_in_session(
                session, attempt, lease_token=lease_token, now=finished_at, reason="stage_finished",
            )
            self._clear_attempt_lease(attempt)
            prior_artifact_count = session.execute(
                select(func.count()).select_from(ArtifactRecord).where(
                    ArtifactRecord.stage_id == stage.id,
                    ArtifactRecord.attempt_id == attempt_id,
                )
            ).scalar_one()
            attempt.artifact_count = prior_artifact_count + len(artifacts)
            for item in artifacts:
                session.add(ArtifactRecord(
                    id=item.get("id") or new_id(),
                    job_id=job_id,
                    stage_id=stage.id,
                    attempt_id=attempt_id,
                    artifact_type=item["artifact_type"],
                    logical_name=item["logical_name"],
                    uri=item.get("uri"),
                    media_type=item.get("media_type"),
                    size_bytes=item.get("size_bytes"),
                    checksum_sha256=item.get("checksum_sha256"),
                    status=item.get("status", "AVAILABLE"),
                    metadata_json=_metadata_with_plan_selection(item.get("metadata", {}), job),
                ))

            workflow = session.get(WorkflowRecord, stage.workflow_id)
            stages = session.execute(
                select(StageRecord).where(
                    StageRecord.workflow_id == workflow.id
                )
            ).scalars().all()
            _record_event(
                session,
                job_id,
                workflow.id,
                "STAGE_FINISHED",
                from_state=previous_status,
                to_state=StageState.FINISHED.value,
                stage_id=stage.id,
                attempt_id=attempt_id,
                payload={
                    "artifact_count": len(artifacts),
                    "output_bytes": metrics.get("output_bytes"),
                },
            )
            completion_stages = stages
            if workflow.execution_backend == "legacy_celery":
                # The legacy Celery graph still executes output pipelines as
                # indivisible chains. Its full plan is durably recorded, but
                # internal plan nodes are not individually claimed yet.
                completion_stages = [
                    item for item in stages
                    if item.operation in (
                        "video.output.upload_directory",
                        "video.output.upload_file",
                    )
                ]
            if (
                    completion_stages
                    and all(
                        item.status in (
                            StageState.FINISHED.value,
                            StageState.CANCELLED.value,
                        )
                        for item in completion_stages
                    )
                    and any(
                        item.status == StageState.FINISHED.value
                        for item in completion_stages
                    )
            ):
                # An output-only revoke is terminal for that output, not for
                # its Job. Finish the Job when every sibling is terminal and
                # at least one output completed successfully.
                workflow.state = WorkflowState.FINISHED.value
                workflow.updated_at = finished_at
                job.state = JobState.FINISHED.value
                job.updated_at = finished_at
                job.version += 1
                _record_event(
                    session,
                    job_id,
                    workflow.id,
                    "JOB_FINISHED",
                    from_state=JobState.RUNNING.value,
                    to_state=JobState.FINISHED.value,
                )
        return True

    def fail_attempt(
            self,
            job_id,
            stage_key,
            attempt_id,
            retryable,
            error_code=None,
            error_message=None,
            metrics=None,
            pricing=None,
            lease_token=None,
            retry_after_seconds=None):
        if retry_after_seconds is not None and (
                isinstance(retry_after_seconds, bool)
                or not isinstance(retry_after_seconds, (int, float))
                or not math.isfinite(float(retry_after_seconds))
                or not 0 <= retry_after_seconds <= 86400):
            raise ValueError("retry_after_seconds must be between 0 and 86400")
        metrics = dict(metrics or {})
        target = StageState.RETRY_WAIT if retryable else StageState.FAILED
        attempt_state = (
            AttemptState.RETRYABLE if retryable else AttemptState.FAILED
        )
        with self._session.begin() as session:
            stage = self._find_stage(session, job_id, stage_key, lock=True)
            attempt = session.get(AttemptRecord, attempt_id)
            if attempt is None or attempt.stage_id != stage.id:
                raise ValueError("Attempt does not belong to workflow stage")
            self._assert_attempt_lease(attempt, lease_token)
            if attempt.state != AttemptState.RUNNING.value:
                return False
            if stage.status in (
                    StageState.FINISHED.value,
                    StageState.FAILED.value,
                    StageState.CANCELLED.value):
                return False
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None or job.state in (
                    JobState.CANCEL_REQUESTED.value,
                    JobState.CANCELLED.value,
                    JobState.FAILED.value,
                    JobState.FINISHED.value):
                # A sibling may have made the Job terminal while this worker
                # was still running. Fence it rather than scheduling a retry.
                now = utcnow()
                previous_status = stage.status
                self._transition(stage, StageState.CANCELLED)
                attempt.state = AttemptState.CANCELLED.value
                attempt.finished_at = now
                started = attempt.started_at
                if started.tzinfo is None or started.utcoffset() is None:
                    started = started.replace(tzinfo=timezone.utc)
                attempt.duration_ms = max(
                    0, int((now - started).total_seconds() * 1000)
                )
                metrics["duration_ms"] = attempt.duration_ms
                self._apply_attempt_accounting(attempt, metrics, pricing)
                self._release_capacity_reservation_in_session(
                    session, attempt, lease_token=lease_token, reason="attempt_cancelled_terminal_job",
                )
                self._clear_attempt_lease(attempt)
                attempt.error_code = "JOB_TERMINAL"
                attempt.error_message = "JOB_TERMINAL_BEFORE_ATTEMPT_FAILURE"
                _record_event(
                    session,
                    job_id,
                    stage.workflow_id,
                    "STAGE_CANCELLED",
                    from_state=previous_status,
                    to_state=StageState.CANCELLED.value,
                    stage_id=stage.id,
                    attempt_id=attempt_id,
                    payload={"reason": "JOB_TERMINAL_BEFORE_ATTEMPT_FAILURE"},
                )
                workflow = session.get(WorkflowRecord, stage.workflow_id)
                self._finalize_job_cancellation_if_idle(
                    session, job, workflow, now,
                    "JOB_TERMINAL_BEFORE_ATTEMPT_FAILURE",
                )
                return False
            previous_status = stage.status
            self._transition(stage, target)
            attempt.state = attempt_state.value
            attempt.finished_at = utcnow()
            started = attempt.started_at
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            attempt.duration_ms = max(
                0, int((attempt.finished_at - started).total_seconds() * 1000)
            )
            metrics["duration_ms"] = attempt.duration_ms
            attempt.cpu_seconds = metrics.get("cpu_seconds")
            attempt.peak_memory_bytes = metrics.get("peak_memory_bytes")
            attempt.input_bytes = metrics.get("input_bytes")
            attempt.output_bytes = metrics.get("output_bytes")
            self._apply_attempt_accounting(attempt, metrics, pricing)
            self._release_capacity_reservation_in_session(
                session, attempt, lease_token=lease_token, reason="attempt_failed",
            )
            self._clear_attempt_lease(attempt)
            attempt.error_code = error_code
            attempt.error_message = error_message
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            if retryable and workflow.execution_backend == "durable_vod_v1":
                plan_delay = _durable_retry_delay(
                    workflow, stage.stage_key, attempt.attempt_number
                )
                if (
                        retry_after_seconds is not None
                        and not math.isclose(
                            float(retry_after_seconds),
                            plan_delay,
                            rel_tol=0.0,
                            abs_tol=1e-9,
                        )):
                    raise ValueError(
                        "retry_after_seconds must match the immutable plan policy"
                    )
                retry_not_before = _durable_retry_not_before(
                    workflow, stage.stage_key, attempt
                )
                if retry_not_before is None:
                    raise InvalidStateTransition(
                        "Durable retry requires a persisted attempt completion time"
                    )
                _enqueue_durable_dispatch(
                    session,
                    workflow,
                    job_id,
                    attempt_id,
                    stage.id,
                    retry_not_before,
                    reason="retry",
                    event_type="WORKFLOW_RETRY_ENQUEUED",
                )
            if not retryable:
                workflow.state = WorkflowState.FAILED.value
                workflow.updated_at = utcnow()
                job = session.get(JobRecord, job_id)
                job.state = JobState.FAILED.value
                job.updated_at = utcnow()
                job.version += 1
                _record_event(
                    session,
                    job_id,
                    workflow.id,
                    "JOB_FAILED",
                    from_state=JobState.RUNNING.value,
                    to_state=JobState.FAILED.value,
                    stage_id=stage.id,
                    attempt_id=attempt_id,
                    payload={"error_code": error_code},
                )
            _record_event(
                session,
                job_id,
                workflow.id,
                "ATTEMPT_RETRYABLE" if retryable else "STAGE_FAILED",
                from_state=previous_status,
                to_state=target.value,
                stage_id=stage.id,
                attempt_id=attempt_id,
                payload={"error_code": error_code},
            )
        return True

    def mark_attempt_termination_unverified(
            self, job_id, stage_key, attempt_id, lease_token, reason=None):
        """Keep a media Attempt and its capacity fenced until termination is proven.

        This path deliberately does not transition the Attempt or Stage, clear
        the worker lease, release a reservation, or enqueue a retry. The host
        supervisor must authenticate a termination receipt before recovery can
        make the work eligible again.
        """
        now = utcnow()
        with self._session.begin() as session:
            stage = self._find_stage(session, job_id, stage_key, lock=True)
            attempt = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.id == attempt_id,
                    AttemptRecord.stage_id == stage.id,
                ).with_for_update()
            ).scalar_one_or_none()
            if attempt is None:
                raise ValueError("Attempt does not belong to workflow stage")
            self._assert_attempt_lease(attempt, lease_token)
            if attempt.state != AttemptState.RUNNING.value:
                return False
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            if workflow is None:
                return False
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                return False
            reservation = session.execute(
                select(CapacityReservationRecord).where(
                    CapacityReservationRecord.attempt_id == attempt_id
                ).with_for_update()
            ).scalar_one_or_none()
            if reservation is not None:
                if reservation.state == "RESERVED":
                    self._mark_capacity_reservation_reconciliation_required_in_session(
                        session,
                        reservation,
                        attempt,
                        now,
                        "WORKER_TERMINATION_UNVERIFIED",
                        decision_field="termination_unverified_reason",
                    )
                elif reservation.state != "RECONCILE_REQUIRED":
                    # A released reservation cannot be safely reacquired here.
                    return False
            scope = session.execute(
                select(AttemptScopeOwnershipRecord).where(
                    AttemptScopeOwnershipRecord.attempt_id == attempt_id
                ).with_for_update()
            ).scalar_one_or_none()
            if scope is not None and scope.state == "REGISTERED":
                scope.state = "CLEANUP_PENDING"
                scope.last_error_code = re.sub(
                    r"[^A-Za-z0-9_.-]", "_", str(reason or "cleanup_failure")
                )[:128]
                scope.scan_retry_after = None
                scope.updated_at = now
            attempt.error_code = "WORKER_TERMINATION_UNVERIFIED"
            attempt.error_message = (
                "Attempt termination is unverified; supervisor reconciliation is required"
            )
            _record_event(
                session,
                job_id,
                workflow.id,
                "ATTEMPT_TERMINATION_UNVERIFIED",
                stage_id=stage.id,
                attempt_id=attempt.id,
                payload={
                    "reservation_id": reservation.id if reservation is not None else None,
                    "capacity_reserved": reservation is not None,
                    "reason": re.sub(
                        r"[^A-Za-z0-9_.-]", "_", str(reason or "cleanup_failure")
                    )[:128],
                },
            )
            return True

    def _finalize_job_cancellation_if_idle(
            self, session, job, workflow, now, reason):
        """Make cancellation terminal only after every worker lease is closed."""
        if job.state != JobState.CANCEL_REQUESTED.value:
            return False
        active_attempts = session.execute(
            select(func.count(AttemptRecord.id))
            .join(StageRecord, AttemptRecord.stage_id == StageRecord.id)
            .where(
                StageRecord.workflow_id == workflow.id,
                AttemptRecord.state == AttemptState.RUNNING.value,
            )
        ).scalar_one()
        if active_attempts:
            return False
        job.state = JobState.CANCELLED.value
        job.updated_at = now
        job.version += 1
        workflow.state = WorkflowState.CANCELLED.value
        workflow.updated_at = now
        _record_event(
            session, job.id, workflow.id, "JOB_CANCELLED",
            from_state=JobState.CANCEL_REQUESTED.value,
            to_state=JobState.CANCELLED.value,
            payload={"reason": reason[:500]},
        )
        return True

    def _acknowledge_attempt_cancellation(
            self, session, job, workflow, stage, attempt, reason,
            metrics=None, pricing=None, now=None):
        """Close one active Attempt under its lease after a Job cancel request."""
        now = now or utcnow()
        if attempt.state != AttemptState.RUNNING.value:
            return False
        if StageState.CANCELLED not in ALLOWED_STAGE_TRANSITIONS[
                StageState(stage.status)]:
            raise InvalidStateTransition(
                "Cannot acknowledge cancellation from {}".format(stage.status)
            )
        previous_status = stage.status
        self._transition(stage, StageState.CANCELLED)
        started = attempt.started_at
        if started.tzinfo is None or started.utcoffset() is None:
            started = started.replace(tzinfo=timezone.utc)
        duration_ms = max(
            0, int((now - started).total_seconds() * 1000)
        )
        usage = dict(metrics or {})
        usage["duration_ms"] = duration_ms
        attempt.state = AttemptState.CANCELLED.value
        attempt.finished_at = now
        attempt.duration_ms = duration_ms
        attempt.cpu_seconds = usage.get("cpu_seconds")
        attempt.peak_memory_bytes = usage.get("peak_memory_bytes")
        attempt.input_bytes = usage.get("input_bytes")
        attempt.output_bytes = usage.get("output_bytes")
        self._apply_attempt_accounting(attempt, usage, pricing)
        self._release_capacity_reservation_in_session(
            session, attempt, lease_token_hash=attempt.lease_token_hash, now=now, reason="job_cancellation_acknowledged",
        )
        self._clear_attempt_lease(attempt)
        attempt.error_code = "CANCELLED"
        attempt.error_message = reason[:500]
        _record_event(
            session, job.id, workflow.id, "STAGE_CANCELLED",
            from_state=previous_status,
            to_state=StageState.CANCELLED.value,
            stage_id=stage.id,
            attempt_id=attempt.id,
            payload={"reason": reason[:500]},
        )
        self._finalize_job_cancellation_if_idle(
            session, job, workflow, now, reason
        )
        return False

    def request_job_cancellation(self, job_id, principal, reason="CANCELLED"):
        """Durably request cancellation and suppress not-yet-started work.

        Lock order is Outbox -> Stage -> Attempt -> Job. This matches the
        relay's outbox-before-Job cancellation check and prevents lock inversion.
        Active Attempts retain their lease and must acknowledge cancellation.
        """
        from video_streaming.security import (
            AuthorizationError,
            authorize_tenant_resource,
            require_scope,
        )

        if (
                not isinstance(reason, str)
                or not reason.strip()
                or len(reason) > 500
                or any(ord(char) < 32 for char in reason)):
            raise ValueError("reason must contain 1 to 500 safe characters")
        if principal is None:
            raise AuthorizationError("Resource not found or access denied")
        require_scope(principal, "video.jobs:cancel")
        with self._session.begin() as session:
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == job_id
                )
            ).scalar_one_or_none()
            if workflow is None:
                raise AuthorizationError("Resource not found or access denied")
            outbox_rows = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == job_id,
                    OutboxRecord.state.in_(("PENDING", "PROCESSING")),
                ).order_by(OutboxRecord.id).with_for_update()
            ).scalars().all()
            stages = session.execute(
                select(StageRecord).where(
                    StageRecord.workflow_id == workflow.id
                ).order_by(StageRecord.ordinal, StageRecord.id)
                .with_for_update()
            ).scalars().all()
            attempts = session.execute(
                select(AttemptRecord)
                .join(StageRecord, AttemptRecord.stage_id == StageRecord.id)
                .where(StageRecord.workflow_id == workflow.id)
                .order_by(
                    StageRecord.ordinal,
                    AttemptRecord.attempt_number,
                    AttemptRecord.id,
                )
                .with_for_update(of=AttemptRecord)
            ).scalars().all()
            active_stage_ids = {
                attempt.stage_id for attempt in attempts
                if attempt.state == AttemptState.RUNNING.value
            }
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                raise AuthorizationError("Resource not found or access denied")
            authorize_tenant_resource(
                principal, job.owner_tenant_id, "video.jobs:cancel"
            )
            if (
                    job.owner_issuer != principal.issuer
                    or job.owner_subject != principal.subject):
                raise AuthorizationError(
                    "Resource not found or access denied"
                )
            if job.state in (
                    JobState.FINISHED.value,
                    JobState.FAILED.value,
                    JobState.CANCELLED.value,
                    JobState.CANCEL_REQUESTED.value):
                return {
                    "job_id": job_id,
                    "status": job.state,
                    "requested": False,
                }

            now = utcnow()
            previous_job_state = job.state
            job.state = JobState.CANCEL_REQUESTED.value
            job.updated_at = now
            job.version += 1
            workflow.state = WorkflowState.CANCEL_REQUESTED.value
            workflow.updated_at = now
            _record_event(
                session, job_id, workflow.id, "JOB_CANCELLATION_REQUESTED",
                from_state=previous_job_state,
                to_state=JobState.CANCEL_REQUESTED.value,
                payload={
                    "reason": reason.strip(),
                    "requested_by_issuer": principal.issuer,
                    "requested_by_subject": principal.subject,
                },
            )

            for stage in stages:
                if stage.id in active_stage_ids:
                    # Only the lease owner may terminate and acknowledge it.
                    continue
                current = StageState(stage.status)
                if (
                        current in (
                            StageState.FINISHED,
                            StageState.FAILED,
                            StageState.CANCELLED,
                        )
                        or StageState.CANCELLED
                        not in ALLOWED_STAGE_TRANSITIONS[current]):
                    continue
                previous_stage_state = stage.status
                self._transition(stage, StageState.CANCELLED)
                _record_event(
                    session, job_id, workflow.id, "STAGE_CANCELLED",
                    from_state=previous_stage_state,
                    to_state=StageState.CANCELLED.value,
                    stage_id=stage.id,
                    payload={"reason": reason.strip()},
                )

            # Invalidate even in-flight relay leases. A relay that already
            # published may deliver a duplicate message, but the worker's
            # durable claim is fenced by CANCEL_REQUESTED and cannot start.
            for row in outbox_rows:
                row.state = "CANCELLED"
                row.locked_by = None
                row.lock_token_hash = None
                row.lease_expires_at = None
                row.last_error = "job_cancel_requested"
                row.updated_at = now
                _record_event(
                    session,
                    row.job_id,
                    row.workflow_id,
                    "OUTBOX_CANCELLED_BEFORE_DISPATCH",
                    payload={"outbox_id": row.id, "attempt": row.attempts},
                )

            self._finalize_job_cancellation_if_idle(
                session, job, workflow, now, reason.strip()
            )
            return {
                "job_id": job_id,
                "status": job.state,
                "requested": True,
            }

    def cancel_attempt(
            self,
            job_id,
            stage_key,
            attempt_id,
            reason="CANCELLED",
            metrics=None,
            pricing=None,
            lease_token=None,
            output_only=False):
        """Acknowledge cancellation under a live Attempt lease.

        Whole-Job cancellation suppresses sibling dispatch and transitions the
        Job. An output-only revoke closes only its own Stage/Attempt while the
        Job remains available for sibling outputs.
        """
        if not isinstance(output_only, bool):
            raise ValueError("output_only must be a boolean")
        if (
                not isinstance(reason, str)
                or not reason.strip()
                or len(reason) > 500
                or any(ord(char) < 32 for char in reason)):
            raise ValueError("reason must contain 1 to 500 safe characters")
        with self._session.begin() as session:
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == job_id
                )
            ).scalar_one_or_none()
            if workflow is None:
                raise InvalidStateTransition("Workflow Job no longer exists")
            outbox_rows = session.execute(
                select(OutboxRecord).where(
                    OutboxRecord.job_id == job_id,
                    OutboxRecord.state.in_(("PENDING", "PROCESSING")),
                ).order_by(OutboxRecord.id).with_for_update()
            ).scalars().all()
            stages = session.execute(
                select(StageRecord).where(
                    StageRecord.workflow_id == workflow.id
                ).order_by(StageRecord.ordinal, StageRecord.id)
                .with_for_update()
            ).scalars().all()
            stage = next(
                (item for item in stages if item.stage_key == stage_key),
                None,
            )
            if stage is None:
                raise InvalidStateTransition("Workflow stage does not exist")
            attempts = session.execute(
                select(AttemptRecord)
                .join(StageRecord, AttemptRecord.stage_id == StageRecord.id)
                .where(StageRecord.workflow_id == workflow.id)
                .order_by(
                    StageRecord.ordinal,
                    AttemptRecord.attempt_number,
                    AttemptRecord.id,
                )
                .with_for_update(of=AttemptRecord)
            ).scalars().all()
            attempt = next(
                (item for item in attempts if item.id == attempt_id),
                None,
            )
            if attempt is None or attempt.stage_id != stage.id:
                raise ValueError("Attempt does not belong to workflow stage")
            active_stage_ids = {
                item.stage_id for item in attempts
                if item.state == AttemptState.RUNNING.value
            }
            if attempt.state != AttemptState.RUNNING.value:
                # A duplicate cancellation is an idempotent no-op; the first
                # acknowledgement already cleared the lease tuple.
                return False
            self._assert_attempt_lease(attempt, lease_token)
            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                raise InvalidStateTransition("Workflow Job no longer exists")

            now = utcnow()
            output_only_cancel = output_only and job.state not in (
                JobState.CANCEL_REQUESTED.value,
                JobState.CANCELLED.value,
                JobState.FAILED.value,
                JobState.FINISHED.value,
            )
            if output_only_cancel:
                # The Job remains RUNNING, but its observable version and
                # workflow timestamp still advance with the output revocation.
                job.updated_at = now
                job.version += 1
                workflow.updated_at = now
            if not output_only_cancel and job.state not in (
                    JobState.CANCEL_REQUESTED.value,
                    JobState.CANCELLED.value,
                    JobState.FAILED.value,
                    JobState.FINISHED.value):
                previous_job_state = job.state
                job.state = JobState.CANCEL_REQUESTED.value
                job.updated_at = now
                job.version += 1
                workflow.state = WorkflowState.CANCEL_REQUESTED.value
                workflow.updated_at = now
                _record_event(
                    session, job_id, workflow.id,
                    "JOB_CANCELLATION_REQUESTED",
                    from_state=previous_job_state,
                    to_state=JobState.CANCEL_REQUESTED.value,
                    payload={
                        "reason": reason[:500],
                        "requested_by": "workflow_executor",
                    },
                )
                for candidate in stages:
                    if candidate.id == stage.id:
                        continue
                    if candidate.id in active_stage_ids:
                        continue
                    current = StageState(candidate.status)
                    if (
                            current not in (
                                StageState.FINISHED,
                                StageState.FAILED,
                                StageState.CANCELLED,
                            )
                            and StageState.CANCELLED
                            in ALLOWED_STAGE_TRANSITIONS[current]):
                        previous = candidate.status
                        self._transition(candidate, StageState.CANCELLED)
                        _record_event(
                            session, job_id, workflow.id,
                            "STAGE_CANCELLED",
                            from_state=previous,
                            to_state=StageState.CANCELLED.value,
                            stage_id=candidate.id,
                            payload={"reason": reason[:500]},
                        )
                for row in outbox_rows:
                    row.state = "CANCELLED"
                    row.locked_by = None
                    row.lock_token_hash = None
                    row.lease_expires_at = None
                    row.last_error = "job_cancel_requested"
                    row.updated_at = now
                    _record_event(
                        session,
                        row.job_id,
                        row.workflow_id,
                        "OUTBOX_CANCELLED_BEFORE_DISPATCH",
                        payload={"outbox_id": row.id, "attempt": row.attempts},
                    )

            if StageState.CANCELLED not in ALLOWED_STAGE_TRANSITIONS[
                    StageState(stage.status)
            ]:
                raise InvalidStateTransition(
                    "Cannot cancel stage {} from {}".format(
                        stage_key, stage.status
                    )
                )
            previous_status = stage.status
            self._transition(stage, StageState.CANCELLED)
            started = attempt.started_at
            if started.tzinfo is None or started.utcoffset() is None:
                started = started.replace(tzinfo=timezone.utc)
            attempt.state = AttemptState.CANCELLED.value
            attempt.finished_at = now
            attempt.duration_ms = max(
                0, int((now - started).total_seconds() * 1000)
            )
            metrics = dict(metrics or {})
            metrics["duration_ms"] = attempt.duration_ms
            attempt.cpu_seconds = metrics.get("cpu_seconds")
            attempt.peak_memory_bytes = metrics.get("peak_memory_bytes")
            attempt.input_bytes = metrics.get("input_bytes")
            attempt.output_bytes = metrics.get("output_bytes")
            self._apply_attempt_accounting(attempt, metrics, pricing)
            self._release_capacity_reservation_in_session(
                session, attempt, lease_token=lease_token, now=now, reason="attempt_cancelled",
            )
            self._clear_attempt_lease(attempt)
            attempt.error_code = "CANCELLED"
            attempt.error_message = reason[:500]
            _record_event(
                session, job_id, workflow.id, "STAGE_CANCELLED",
                from_state=previous_status,
                to_state=StageState.CANCELLED.value,
                stage_id=stage.id, attempt_id=attempt_id,
                payload={"reason": reason[:500]},
            )
            if not output_only_cancel:
                self._finalize_job_cancellation_if_idle(
                    session, job, workflow, now, reason
                )
        return True

    def recover_expired_attempts(
            self, now=None, pricing=None, limit=100, cancel_only=False,
            require_termination_evidence=True):
        """Recover expired Attempts using each reservation's admission policy.

        Reservations for process-group operations wait for a supervisor receipt
        or explicit operator attestation before retry or capacity release.
        Other expired reservations may allow Attempt retry, but remain
        quarantined until receipt or operator reconciliation. Attempts without
        a reservation retain legacy lease recovery.

        A bounded quarantine-only pass marks evidence-required reservations
        without receipts; it never transitions Attempts or consumes the
        eligible recovery limit. The following query applies receipt/manual
        evidence eligibility before its limit. Mutations lock Stage then
        Attempt, matching claim/heartbeat/completion order.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 1000:
            raise ValueError("limit must be between 1 and 1000")
        if not isinstance(cancel_only, bool):
            raise ValueError("cancel_only must be a boolean")
        if not isinstance(require_termination_evidence, bool):
            raise ValueError("require_termination_evidence must be a boolean")
        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        recovered = 0
        with self._session.begin() as session:
            # A bounded scan may touch several Stages and Jobs in one
            # transaction. Serialize sweepers before taking row locks so two
            # overlapping batches cannot hold different Job locks while each
            # waits for the other's next candidate.
            session.execute(
                text("SELECT pg_advisory_xact_lock(:lock_id)"),
                {"lock_id": 0x56535245},
            )
            candidate_query = (
                select(
                    AttemptRecord.id,
                    AttemptRecord.stage_id,
                    AttemptRecord.lease_expires_at,
                )
                .join(StageRecord, AttemptRecord.stage_id == StageRecord.id)
                .join(WorkflowRecord, StageRecord.workflow_id == WorkflowRecord.id)
                .join(JobRecord, WorkflowRecord.job_id == JobRecord.id)
                .where(
                    AttemptRecord.state == AttemptState.RUNNING.value,
                    AttemptRecord.lease_token_hash.is_not(None),
                    AttemptRecord.lease_expires_at <= now,
                    StageRecord.status.in_(
                        (
                            StageState.PROCESSING.value,
                            StageState.VALIDATED.value,
                            StageState.PUBLISHING.value,
                        )
                    ),
                )
            )
            evidence_hash = CapacityReservationRecord.decision_json[
                "termination_evidence_sha256"
            ].as_string()
            reconciled_issuer = CapacityReservationRecord.decision_json[
                "reconciled_by_issuer"
            ].as_string()
            reconciled_subject = CapacityReservationRecord.decision_json[
                "reconciled_by_subject"
            ].as_string()
            manual_evidence_sql = and_(
                CapacityReservationRecord.state == "EXPIRED",
                CapacityReservationRecord.released_at.is_not(None),
                func.length(evidence_hash) == 64,
                evidence_hash.op("~")(r"^[0-9a-f]{64}$"),
                func.length(reconciled_issuer) > 0,
                func.length(reconciled_subject) > 0,
            )
            terminal_job_states = (
                JobState.CANCEL_REQUESTED.value,
                JobState.CANCELLED.value,
                JobState.FAILED.value,
                JobState.FINISHED.value,
            )
            terminal_job_sql = JobRecord.state.in_(terminal_job_states)
            # Quarantine-only pass: recheck the receipt and both leases under
            # Stage -> Attempt -> Job -> Reservation -> Receipt locks. A receipt
            # arriving after this query is not applied here; the next eligible
            # pass applies it. This pass never changes Attempt/Stage state.
            blocked_query = (
                select(AttemptRecord.id, AttemptRecord.stage_id)
                .join(StageRecord, AttemptRecord.stage_id == StageRecord.id)
                .join(WorkflowRecord, StageRecord.workflow_id == WorkflowRecord.id)
                .join(JobRecord, WorkflowRecord.job_id == JobRecord.id)
                .join(
                    CapacityReservationRecord,
                    CapacityReservationRecord.attempt_id == AttemptRecord.id,
                )
                .outerjoin(
                    AttemptTerminationReceiptRecord,
                    AttemptTerminationReceiptRecord.attempt_id == AttemptRecord.id,
                )
                .where(
                    AttemptRecord.state == AttemptState.RUNNING.value,
                    AttemptRecord.lease_token_hash.is_not(None),
                    AttemptRecord.lease_expires_at <= now,
                    StageRecord.status.in_((
                        StageState.PROCESSING.value,
                        StageState.VALIDATED.value,
                        StageState.PUBLISHING.value,
                    )),
                    CapacityReservationRecord.termination_evidence_required.is_(True),
                    CapacityReservationRecord.state == "RESERVED",
                    CapacityReservationRecord.lease_expires_at <= now,
                    AttemptTerminationReceiptRecord.attempt_id.is_(None),
                    JobRecord.state.notin_((
                        JobState.CANCEL_REQUESTED.value,
                        JobState.CANCELLED.value,
                        JobState.FAILED.value,
                        JobState.FINISHED.value,
                    )),
                )
                .order_by(AttemptRecord.lease_expires_at, AttemptRecord.id)
                .limit(limit)
            )
            for blocked_attempt_id, blocked_stage_id in session.execute(
                    blocked_query).all():
                blocked_stage = session.execute(
                    select(StageRecord).where(
                        StageRecord.id == blocked_stage_id
                    ).with_for_update(skip_locked=True)
                ).scalar_one_or_none()
                if blocked_stage is None:
                    continue
                blocked_attempt = session.execute(
                    select(AttemptRecord).where(
                        AttemptRecord.id == blocked_attempt_id
                    ).with_for_update().execution_options(
                        populate_existing=True
                    )
                ).scalar_one_or_none()
                if blocked_attempt is None:
                    continue
                blocked_workflow = session.get(
                    WorkflowRecord, blocked_stage.workflow_id
                )
                if blocked_workflow is None:
                    continue
                blocked_job = session.execute(
                    select(JobRecord).where(
                        JobRecord.id == blocked_workflow.job_id
                    ).with_for_update()
                ).scalar_one_or_none()
                if blocked_job is None or blocked_job.state in (
                        JobState.CANCEL_REQUESTED.value,
                        JobState.CANCELLED.value,
                        JobState.FAILED.value,
                        JobState.FINISHED.value):
                    continue
                blocked_reservation = session.execute(
                    select(CapacityReservationRecord).where(
                        CapacityReservationRecord.attempt_id == blocked_attempt.id
                    ).with_for_update()
                ).scalar_one_or_none()
                if (
                    blocked_reservation is None
                    or not blocked_reservation.termination_evidence_required
                    or blocked_reservation.state != "RESERVED"
                ):
                    continue
                stored_receipt = session.execute(
                    select(AttemptTerminationReceiptRecord).where(
                        AttemptTerminationReceiptRecord.attempt_id == blocked_attempt.id
                    ).with_for_update()
                ).scalar_one_or_none()
                blocked_attempt_expiry = blocked_attempt.lease_expires_at
                if blocked_attempt_expiry is not None and (
                        blocked_attempt_expiry.tzinfo is None
                        or blocked_attempt_expiry.utcoffset() is None):
                    blocked_attempt_expiry = blocked_attempt_expiry.replace(
                        tzinfo=timezone.utc
                    )
                blocked_reservation_expiry = blocked_reservation.lease_expires_at
                if blocked_reservation_expiry is not None and (
                        blocked_reservation_expiry.tzinfo is None
                        or blocked_reservation_expiry.utcoffset() is None):
                    blocked_reservation_expiry = blocked_reservation_expiry.replace(
                        tzinfo=timezone.utc
                    )
                if (
                    stored_receipt is not None
                    or blocked_stage.status not in (
                        StageState.PROCESSING.value,
                        StageState.VALIDATED.value,
                        StageState.PUBLISHING.value,
                    )
                    or blocked_attempt.state != AttemptState.RUNNING.value
                    or blocked_attempt.lease_token_hash is None
                    or blocked_attempt_expiry is None
                    or blocked_attempt_expiry > now
                    or blocked_reservation_expiry is None
                    or blocked_reservation_expiry > now
                ):
                    continue
                self._mark_capacity_reservation_reconciliation_required_in_session(
                    session,
                    blocked_reservation,
                    blocked_attempt,
                    now,
                    "WORKER_TERMINATION_UNVERIFIED",
                )

            from video_streaming import settings
            from video_streaming.workflows.operation_contracts import OPERATION_CONTRACTS

            scope_required_operations = tuple(
                operation for operation, contract in OPERATION_CONTRACTS.items()
                if contract.cancellation == "process_group_termination"
            )
            scope_registration_required_without_reservation_sql = and_(
                CapacityReservationRecord.attempt_id.is_(None),
                settings.ATTEMPT_CGROUP_V2_ENABLED,
                StageRecord.operation.in_(scope_required_operations),
            )
            scope_eligible_query = (
                candidate_query
                .outerjoin(
                    AttemptScopeOwnershipRecord,
                    AttemptScopeOwnershipRecord.attempt_id == AttemptRecord.id,
                )
                .outerjoin(
                    CapacityReservationRecord,
                    CapacityReservationRecord.attempt_id == AttemptRecord.id,
                )
                .outerjoin(
                    AttemptTerminationReceiptRecord,
                    AttemptTerminationReceiptRecord.attempt_id == AttemptRecord.id,
                )
                .where(
                    or_(
                        AttemptScopeOwnershipRecord.state.in_(("CLEANED", "MISSING")),
                        and_(
                            AttemptScopeOwnershipRecord.attempt_id.is_(None),
                            or_(
                                ~scope_registration_required_without_reservation_sql,
                                CapacityReservationRecord.attempt_id.is_not(None),
                                AttemptTerminationReceiptRecord.attempt_id.is_not(None),
                            ),
                        ),
                    ),
                )
            )
            scope_safe_for_receipt = or_(
                AttemptScopeOwnershipRecord.attempt_id.is_(None),
                AttemptScopeOwnershipRecord.state == "CLEANED",
            )
            evidence_eligible_query = scope_eligible_query.where(
                or_(
                    CapacityReservationRecord.attempt_id.is_(None),
                    and_(
                        CapacityReservationRecord.termination_evidence_required.is_(False),
                        scope_safe_for_receipt,
                    ),
                    and_(
                        AttemptTerminationReceiptRecord.attempt_id.is_not(None),
                        scope_safe_for_receipt,
                    ),
                    manual_evidence_sql,
                ),
            )
            terminal_eligible_query = scope_eligible_query.where(
                terminal_job_sql,
                JobRecord.state != JobState.CANCEL_REQUESTED.value,
            )
            eligible_query = evidence_eligible_query.where(
                JobRecord.state.notin_(terminal_job_states)
            )

            if cancel_only:
                # When durable dispatch is disabled, still finish cancellation
                # for lost workers, but never move ordinary Jobs to RETRY_WAIT.
                candidates = session.execute(
                    scope_eligible_query.where(
                        JobRecord.state == JobState.CANCEL_REQUESTED.value
                    ).order_by(
                        AttemptRecord.lease_expires_at,
                        AttemptRecord.id,
                    ).limit(limit)
                ).all()
            else:
                # Reserve a bounded share of each batch for cancellation so
                # sustained active retries cannot starve lost-worker cleanup.
                cancellation_budget = max(1, limit // 10)
                cancellation_candidates = session.execute(
                    scope_eligible_query.where(
                        JobRecord.state == JobState.CANCEL_REQUESTED.value
                    ).order_by(
                        AttemptRecord.lease_expires_at,
                        AttemptRecord.id,
                    ).limit(cancellation_budget)
                ).all()
                remaining_after_cancellations = max(
                    0, limit - len(cancellation_candidates)
                )
                if remaining_after_cancellations == 1:
                    # A fixed terminal reservation would take the only slot on
                    # every sweep. Compare the oldest eligible terminal and
                    # active lease instead, so an older active Attempt is not
                    # starved by newer terminal work (and vice versa).
                    terminal_candidate = session.execute(
                        terminal_eligible_query.order_by(
                            AttemptRecord.lease_expires_at,
                            AttemptRecord.id,
                        ).limit(1)
                    ).first()
                    active_candidate = session.execute(
                        eligible_query.order_by(
                            AttemptRecord.lease_expires_at,
                            AttemptRecord.id,
                        ).limit(1)
                    ).first()
                    candidate_pool = [
                        candidate for candidate in (
                            terminal_candidate, active_candidate
                        ) if candidate is not None
                    ]
                    candidate_pool.sort(key=lambda candidate: (
                        candidate[2], candidate[0]
                    ))
                    candidates = cancellation_candidates + candidate_pool[:1]
                else:
                    # For larger batches reserve a bounded terminal share; the
                    # remainder stays available to eligible active recovery.
                    terminal_budget = min(
                        max(1, limit // 10),
                        remaining_after_cancellations,
                    )
                    terminal_candidates = (
                        session.execute(
                            terminal_eligible_query.order_by(
                                AttemptRecord.lease_expires_at,
                                AttemptRecord.id,
                            ).limit(terminal_budget)
                        ).all()
                        if terminal_budget else []
                    )
                    remaining_limit = max(
                        0, remaining_after_cancellations - len(terminal_candidates)
                    )
                    eligible_candidates = session.execute(
                        eligible_query.order_by(
                            AttemptRecord.lease_expires_at,
                            AttemptRecord.id,
                        ).limit(remaining_limit)
                    ).all()
                    candidates = (
                        cancellation_candidates + terminal_candidates + eligible_candidates
                    )

            for attempt_id, stage_id, _lease_expires_at in candidates:
                stage = session.execute(
                    select(StageRecord).where(
                        StageRecord.id == stage_id
                    ).with_for_update(skip_locked=True)
                ).scalar_one_or_none()
                if stage is None:
                    continue
                attempt = session.execute(
                    select(AttemptRecord).where(
                        AttemptRecord.id == attempt_id
                    ).with_for_update().execution_options(
                        populate_existing=True
                    )
                ).scalar_one_or_none()
                if attempt is None:
                    continue
                if self._recover_expired_attempt_in_session(
                        session, stage, attempt, now, pricing,
                        require_termination_evidence=require_termination_evidence):
                    recovered += 1
        return recovered

    def recover_stale_attempts(self, older_than, pricing=None, limit=100):
        """Recover legacy non-leased attempts by age without racing lease owners."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 1000:
            raise ValueError("limit must be between 1 and 1000")
        if older_than.tzinfo is None or older_than.utcoffset() is None:
            raise ValueError("older_than must be timezone-aware")
        recovered = 0
        now = utcnow()
        with self._session.begin() as session:
            candidates = session.execute(
                select(AttemptRecord.id, AttemptRecord.stage_id).where(
                    AttemptRecord.state == AttemptState.RUNNING.value,
                    AttemptRecord.started_at < older_than,
                    AttemptRecord.lease_token_hash.is_(None),
                ).order_by(
                    AttemptRecord.started_at,
                    AttemptRecord.id,
                ).limit(limit)
            ).all()

            for attempt_id, stage_id in candidates:
                stage = session.execute(
                    select(StageRecord).where(
                        StageRecord.id == stage_id
                    ).with_for_update(skip_locked=True)
                ).scalar_one_or_none()
                if stage is None:
                    continue
                attempt = session.execute(
                    select(AttemptRecord).where(
                        AttemptRecord.id == attempt_id
                    ).with_for_update().execution_options(
                        populate_existing=True
                    )
                ).scalar_one_or_none()
                if (
                        attempt is None
                        or attempt.state != AttemptState.RUNNING.value
                        or attempt.lease_token_hash is not None
                        or attempt.started_at >= older_than):
                    continue
                if stage.status not in (
                        StageState.PROCESSING.value,
                        StageState.VALIDATED.value,
                        StageState.PUBLISHING.value):
                    continue
                workflow = session.get(WorkflowRecord, stage.workflow_id)
                job = session.execute(
                    select(JobRecord).where(
                        JobRecord.id == workflow.job_id
                    ).with_for_update()
                ).scalar_one_or_none()
                if job is None:
                    continue
                if job.state == JobState.CANCEL_REQUESTED.value:
                    self._acknowledge_attempt_cancellation(
                        session,
                        job,
                        workflow,
                        stage,
                        attempt,
                        reason="Recovered expired worker after cancellation request",
                        metrics={"usage_capture": "incomplete_worker_lost"},
                        pricing=pricing,
                        now=now,
                    )
                    recovered += 1
                    continue
                previous_status = stage.status
                self._transition(stage, StageState.RETRY_WAIT)
                attempt.state = AttemptState.RETRYABLE.value
                attempt.finished_at = now
                started = attempt.started_at
                if started.tzinfo is None:
                    started = started.replace(tzinfo=timezone.utc)
                attempt.duration_ms = max(
                    0, int((now - started).total_seconds() * 1000)
                )
                metrics = {
                    "duration_ms": attempt.duration_ms,
                    "usage_capture": "incomplete_worker_lost",
                }
                self._apply_attempt_accounting(attempt, metrics, pricing)
                attempt.error_code = "WORKER_LOST"
                attempt.error_message = "Recovered stale running attempt"
                _record_event(
                    session,
                    workflow.job_id,
                    workflow.id,
                    "ATTEMPT_RECOVERED",
                    from_state=previous_status,
                    to_state=StageState.RETRY_WAIT.value,
                    stage_id=stage.id,
                    attempt_id=attempt.id,
                    payload={"reason": "WORKER_LOST"},
                )
                recovered += 1
        return recovered

    def is_stage_finished(self, job_id, stage_key):
        with self._session() as session:
            stage = self._find_stage(session, job_id, stage_key)
            return stage.status == StageState.FINISHED.value



    def start_playback_session(
            self,
            job_id,
            stage_key,
            client_version=""):
        """Create an opaque playback capability bound to a finished manifest."""
        session_id = new_id()
        session_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
        now = utcnow()
        with self._session.begin() as session:
            stage = self._find_stage(session, job_id, stage_key)
            if stage.status != StageState.FINISHED.value:
                raise ValueError("Playback can start only for a finished output")

            manifest = session.execute(
                select(ArtifactRecord).where(
                    ArtifactRecord.stage_id == stage.id,
                    ArtifactRecord.artifact_type == "streaming_manifest",
                    ArtifactRecord.status == "AVAILABLE",
                ).order_by(ArtifactRecord.created_at.desc())
            ).scalars().first()
            if manifest is None or not manifest.uri:
                raise ValueError(
                    "Finished output has no available streaming manifest artifact"
                )

            session.add(PlaybackSessionRecord(
                id=session_id,
                job_id=job_id,
                stage_id=stage.id,
                manifest_artifact_id=manifest.id,
                token_hash=token_hash,
                client_version=(client_version or "")[:64],
                status="ACTIVE",
                started_at=now,
                last_event_at=now,
            ))
        return {
            "session_id": session_id,
            "session_token": session_token,
            "manifest_artifact_id": manifest.id,
        }

    @staticmethod
    def _playback_session_summary(record):
        return {
            "session_id": record.id,
            "status": record.status,
            "startup_ms": record.startup_ms,
            "playback_started_at": (
                record.playback_started_at.isoformat()
                if record.playback_started_at else None
            ),
            "rebuffer_count": record.rebuffer_count,
            "total_buffering_ms": record.total_buffering_ms,
            "decoder_error_count": record.decoder_error_count,
            "started_at": record.started_at.isoformat(),
            "last_event_at": record.last_event_at.isoformat(),
            "ended_at": (
                record.ended_at.isoformat() if record.ended_at else None
            ),
        }

    def record_playback_event(
            self,
            session_id,
            session_token,
            event_id,
            event_type,
            startup_ms=None,
            error_code=None,
            decoder=None,
            client_version=None):
        """Append an idempotent event and update session aggregates atomically.

        Client clocks are deliberately not trusted: server receive time is the
        canonical clock for buffering intervals and ordering.
        """
        if not event_id or len(event_id) > 128:
            raise ValueError("event_id must contain 1 to 128 characters")
        if not session_token:
            raise PermissionError("A playback session token is required")
        event_type = str(event_type or "").upper()
        allowed = {
            "PLAYBACK_STARTED",
            "BUFFERING_STARTED",
            "BUFFERING_ENDED",
            "DECODER_ERROR",
            "PLAYBACK_ENDED",
        }
        if event_type not in allowed:
            raise ValueError("Unsupported playback event type")
        if startup_ms is not None and not 0 <= int(startup_ms) <= 86400000:
            raise ValueError("startup_ms must be between 0 and 86400000")
        if error_code and len(error_code) > 128:
            raise ValueError("error_code must be at most 128 characters")

        metadata = {}
        if decoder:
            metadata["decoder"] = str(decoder)[:128]
        if client_version:
            metadata["client_version"] = str(client_version)[:64]
        canonical_payload = {
            "event_type": event_type,
            "startup_ms": (
                int(startup_ms)
                if event_type == "PLAYBACK_STARTED" and startup_ms is not None
                else None
            ),
            "error_code": error_code or None,
            "metadata": metadata,
        }
        payload_hash = hashlib.sha256(
            json.dumps(
                canonical_payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("utf-8")
        ).hexdigest()

        now = utcnow()
        token_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
        expired = False
        result = None
        with self._session.begin() as session:
            playback = session.execute(
                select(PlaybackSessionRecord).where(
                    PlaybackSessionRecord.id == session_id
                ).with_for_update()
            ).scalar_one_or_none()
            if playback is None:
                raise KeyError("Playback session was not found")
            if not hmac.compare_digest(playback.token_hash, token_hash):
                raise PermissionError("Playback session token is invalid")

            duplicate = session.execute(
                select(PlaybackEventRecord).where(
                    PlaybackEventRecord.session_id == session_id,
                    PlaybackEventRecord.event_id == event_id,
                )
            ).scalar_one_or_none()
            if duplicate is not None:
                if duplicate.event_type != event_type:
                    raise ValueError(
                        "event_id was already used for a different event type"
                    )
                if not hmac.compare_digest(
                        duplicate.payload_hash, payload_hash):
                    raise ValueError(
                        "event_id was already used with a different payload"
                    )
                return {
                    **self._playback_session_summary(playback),
                    "duplicate": True,
                }

            if playback.status != "ACTIVE":
                raise ValueError("Playback session is already ended")
            if now - playback.started_at > timedelta(hours=24):
                playback.status = "EXPIRED"
                playback.ended_at = now
                playback.last_event_at = now
                expired = True
            else:
                duration_ms = None
                if client_version and not playback.client_version:
                    playback.client_version = metadata["client_version"]

                if event_type == "PLAYBACK_STARTED":
                    if playback.startup_ms is not None:
                        raise ValueError("PLAYBACK_STARTED was already recorded")
                    if startup_ms is None:
                        raise ValueError("PLAYBACK_STARTED requires startup_ms")
                    playback.startup_ms = int(startup_ms)
                    playback.playback_started_at = now

                elif event_type == "BUFFERING_STARTED":
                    if playback.startup_ms is None:
                        raise ValueError("Playback must start before buffering")
                    if playback.buffering_started_at is not None:
                        raise ValueError("A buffering interval is already active")
                    playback.buffering_started_at = now

                elif event_type == "BUFFERING_ENDED":
                    if playback.buffering_started_at is None:
                        raise ValueError("BUFFERING_ENDED has no matching start")
                    duration_ms = max(
                        0,
                        int(
                            (now - playback.buffering_started_at)
                            .total_seconds() * 1000
                        ),
                    )
                    playback.rebuffer_count += 1
                    playback.total_buffering_ms += duration_ms
                    playback.buffering_started_at = None

                elif event_type == "DECODER_ERROR":
                    if not error_code:
                        raise ValueError("DECODER_ERROR requires error_code")
                    playback.decoder_error_count += 1

                elif event_type == "PLAYBACK_ENDED":
                    if playback.startup_ms is None:
                        raise ValueError("Playback must start before it can end")
                    if playback.buffering_started_at is not None:
                        duration_ms = max(
                            0,
                            int(
                                (now - playback.buffering_started_at)
                                .total_seconds() * 1000
                            ),
                        )
                        playback.rebuffer_count += 1
                        playback.total_buffering_ms += duration_ms
                        playback.buffering_started_at = None
                    playback.status = "ENDED"
                    playback.ended_at = now

                playback.last_event_at = now
                session.add(PlaybackEventRecord(
                    id=new_id(),
                    session_id=session_id,
                    event_id=event_id,
                    event_type=event_type,
                    payload_hash=payload_hash,
                    received_at=now,
                    duration_ms=duration_ms,
                    startup_ms=(
                        int(startup_ms)
                        if event_type == "PLAYBACK_STARTED" else None
                    ),
                    error_code=(error_code or None),
                    metadata_json=metadata,
                ))
                result = {
                    **self._playback_session_summary(playback),
                    "duplicate": False,
                }

        if expired:
            raise ValueError("Playback session has expired")
        return result

    def get_playback_qoe_report(self, job_id, stage_key):
        """Aggregate playback QoE beside the same stage's resource/cost data."""
        now = utcnow()
        with self._session() as session:
            stage = self._find_stage(session, job_id, stage_key)
            sessions = session.execute(
                select(PlaybackSessionRecord).where(
                    PlaybackSessionRecord.stage_id == stage.id
                ).order_by(PlaybackSessionRecord.started_at)
            ).scalars().all()
            attempts = session.execute(
                select(AttemptRecord).where(
                    AttemptRecord.stage_id == stage.id
                ).order_by(AttemptRecord.attempt_number)
            ).scalars().all()

            startup_values = [
                int(item.startup_ms)
                for item in sessions if item.startup_ms is not None
            ]
            rebuffer_count = sum(
                item.rebuffer_count
                + (1 if item.buffering_started_at is not None else 0)
                for item in sessions
            )
            buffering_ms = sum(
                item.total_buffering_ms
                + (
                    max(
                        0,
                        int((now - item.buffering_started_at)
                            .total_seconds() * 1000),
                    )
                    if item.buffering_started_at is not None else 0
                )
                for item in sessions
            )
            decoder_errors = sum(
                item.decoder_error_count for item in sessions
            )
            wall_time_ms = 0
            for item in sessions:
                if item.playback_started_at is None:
                    continue
                end_time = item.ended_at or now
                wall_time_ms += max(
                    0, int(
                        (end_time - item.playback_started_at)
                        .total_seconds() * 1000
                    )
                )
            buffering_ratio = (
                (buffering_ms / wall_time_ms * 100.0)
                if wall_time_ms > 0 else None
            )

            cpu_seconds = sum(
                float(item.cpu_seconds or 0.0) for item in attempts
            )
            priced_attempts = [
                item for item in attempts if item.estimated_cost is not None
            ]
            cost_currencies = {item.cost_currency for item in priced_attempts}
            pricing_models = {item.pricing_model_id for item in priced_attempts}
            pricing_versions = {
                item.pricing_model_version for item in priced_attempts
            }
            complete_attempts = [
                item for item in attempts
                if item.estimated_cost is not None
                and item.pricing_snapshot_json is not None
                and item.metrics_json.get("cost_accounting", {})
                    .get("coverage", {}).get("complete") is True
            ]
            missing_dimension_counts = {}
            for item in attempts:
                coverage = item.metrics_json.get(
                    "cost_accounting", {}
                ).get("coverage", {})
                for dimension in coverage.get("missing_dimensions", []):
                    missing_dimension_counts[dimension] = (
                        missing_dimension_counts.get(dimension, 0) + 1
                    )
            excluded_dimensions = sorted({
                dimension
                for item in attempts
                for dimension in item.metrics_json.get(
                    "cost_accounting", {}
                ).get("coverage", {}).get("excluded_dimensions", [])
            })
            cost_estimate_complete = (
                bool(attempts)
                and len(priced_attempts) == len(attempts)
                and len(complete_attempts) == len(attempts)
                and len(cost_currencies) == 1
                and None not in cost_currencies
                and len(pricing_models) == 1
                and None not in pricing_models
                and len(pricing_versions) == 1
                and None not in pricing_versions
            )
            partial_estimated_cost = (
                sum(float(item.estimated_cost) for item in priced_attempts)
                if priced_attempts else None
            )
            cost_coverage = {
                "complete": cost_estimate_complete,
                "priced_attempt_count": len(priced_attempts),
                "complete_attempt_count": len(complete_attempts),
                "total_attempt_count": len(attempts),
                "missing_dimensions_by_attempt": missing_dimension_counts,
                "excluded_dimensions": excluded_dimensions,
                "pricing_model_versions": sorted(
                    str(value) for value in pricing_versions if value is not None
                ),
            }
            report = {
                "job_id": job_id,
                "stage_key": stage_key,
                "stage_status": stage.status,
                "session_count": len(sessions),
                "playback_started_count": len(startup_values),
                "average_startup_ms": (
                    sum(startup_values) / len(startup_values)
                    if startup_values else None
                ),
                "rebuffer_count": rebuffer_count,
                "total_buffering_ms": buffering_ms,
                "decoder_error_count": decoder_errors,
                "buffering_ratio_percent": buffering_ratio,
                "total_cpu_seconds": cpu_seconds,
                "total_estimated_cost": (
                    partial_estimated_cost if cost_estimate_complete else None
                ),
                "partial_estimated_cost": partial_estimated_cost,
                "cost_estimate_complete": cost_estimate_complete,
                "cost_coverage": cost_coverage,
                "priced_attempt_count": len(priced_attempts),
                "total_attempt_count": len(attempts),
                "cost_currency": (
                    next(iter(cost_currencies))
                    if cost_estimate_complete else None
                ),
                "pricing_model_id": (
                    next(iter(pricing_models))
                    if cost_estimate_complete else None
                ),
                "sessions": [
                    self._playback_session_summary(item)
                    for item in sessions
                ],
            }
            return report


    def mark_package_attempt_cleaned(
            self, attempt_id, bucket, attempt_prefix, now=None):
        """Persist successful cleanup so the janitor does not rescan it."""
        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        with self._session.begin() as session:
            attempt = session.get(
                AttemptRecord, attempt_id, with_for_update=True
            )
            if attempt is None:
                return False
            stored_metrics = dict(attempt.metrics_json or {})
            namespace = dict(
                stored_metrics.get("package_publication") or {}
            )
            if (
                    not namespace
                    or namespace.get("bucket") != bucket
                    or namespace.get("prefix") != attempt_prefix):
                raise InvalidStateTransition(
                    "Cleanup namespace does not match the recorded Attempt"
                )
            if attempt.state not in (
                    AttemptState.FAILED.value,
                    AttemptState.CANCELLED.value,
                    AttemptState.RETRYABLE.value):
                raise InvalidStateTransition(
                    "Only abandoned package Attempts can be marked cleaned"
                )
            if any((
                    attempt.lease_owner,
                    attempt.lease_token_hash,
                    attempt.lease_expires_at,
                    attempt.heartbeat_at)):
                raise AttemptLeaseLost(
                    "Cannot mark an Attempt cleaned while it has a lease"
                )
            namespace["cleanup_completed_at"] = now.isoformat()
            stored_metrics["package_publication"] = namespace
            attempt.metrics_json = stored_metrics
            return True


    def list_reclaimable_package_attempts(
            self, minimum_age_seconds=86400, limit=100, now=None,
            attempt_ids=None):
        """Return old package Attempts whose exact namespaces pass DB guards."""
        if (
                isinstance(limit, bool)
                or not isinstance(limit, int)
                or not 1 <= limit <= 1000):
            raise ValueError("limit must be between 1 and 1000")
        if (
                isinstance(minimum_age_seconds, bool)
                or not isinstance(minimum_age_seconds, (int, float))
                or not math.isfinite(float(minimum_age_seconds))
                or minimum_age_seconds <= 0):
            raise ValueError("minimum_age_seconds must be finite and positive")
        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        cutoff = now - timedelta(seconds=float(minimum_age_seconds))
        if attempt_ids is not None:
            attempt_ids = tuple(attempt_ids)
            if any(not isinstance(item, str) or not item for item in attempt_ids):
                raise ValueError("attempt_ids must contain non-empty strings")
            if not attempt_ids:
                return []

        with self._session() as session:
            query = select(AttemptRecord).where(
                    AttemptRecord.state.in_([
                        AttemptState.FAILED.value,
                        AttemptState.CANCELLED.value,
                        AttemptState.RETRYABLE.value,
                    ]),
                    AttemptRecord.finished_at <= cutoff,
                    AttemptRecord.metrics_json["package_publication"].is_not(None),
                    # Exclude completed cleanup before LIMIT. Filtering only
                    # after the SQL limit can permanently starve later rows.
                    AttemptRecord.metrics_json["package_publication"][
                        "cleanup_completed_at"
                    ].as_string().is_(None),
                )
            if attempt_ids is not None:
                query = query.where(AttemptRecord.id.in_(attempt_ids))
            candidates = session.execute(
                query.order_by(AttemptRecord.finished_at.asc()).limit(limit)
            ).scalars().all()
            metadata = []
            for attempt in candidates:
                namespace = (
                    (attempt.metrics_json or {}).get("package_publication")
                )
                if (
                        not isinstance(namespace, dict)
                        or namespace.get("cleanup_completed_at")):
                    continue
                required = ("bucket", "prefix", "logical_key", "kind")
                if not all(
                        isinstance(namespace.get(key), str)
                        and namespace.get(key)
                        for key in required):
                    continue
                if namespace["kind"] == "package":
                    if not namespace.get("inventory_key"):
                        continue
                elif namespace["kind"] == "single_file":
                    if not namespace.get("object_key"):
                        continue
                else:
                    continue
                metadata.append({
                    "attempt_id": attempt.id,
                    "bucket": namespace["bucket"],
                    "prefix": namespace["prefix"],
                    "kind": namespace["kind"],
                    "inventory_key": namespace.get("inventory_key"),
                    "object_key": namespace.get("object_key"),
                    "logical_key": namespace["logical_key"],
                })

        reclaimable = []
        for item in metadata:
            if self.is_attempt_reclaimable(
                    item["attempt_id"],
                    item["bucket"],
                    item["prefix"],
                    minimum_age_seconds=minimum_age_seconds,
                    now=now):
                reclaimable.append(item)
                if len(reclaimable) >= limit:
                    break
        return reclaimable


    def is_attempt_reclaimable(
            self, attempt_id, bucket, attempt_prefix,
            minimum_age_seconds=86400, now=None):
        """Return whether a failed package Attempt is safe for orphan cleanup.

        FAILED/CANCELLED attempts and superseded RETRYABLE attempts qualify
        only after the grace period. The exact bucket/prefix must match the
        namespace recorded on the Attempt, and any AVAILABLE Artifact under
        that prefix blocks deletion.
        """
        if (
                isinstance(minimum_age_seconds, bool)
                or not isinstance(minimum_age_seconds, (int, float))
                or not math.isfinite(float(minimum_age_seconds))
                or minimum_age_seconds <= 0):
            raise ValueError("minimum_age_seconds must be finite and positive")
        if not bucket or not isinstance(bucket, str):
            raise ValueError("bucket is required")
        if (
                not isinstance(attempt_prefix, str)
                or not attempt_prefix
                or attempt_prefix.startswith("/")
                or "\\" in attempt_prefix
                or any(part in ("", ".", "..")
                       for part in attempt_prefix.split("/"))):
            raise ValueError("attempt_prefix must be a safe relative key prefix")

        now = now or utcnow()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        prefix_parts = attempt_prefix.split("/")
        if (
                len(prefix_parts) < 2
                or prefix_parts[-2] != ".attempts"
                or prefix_parts[-1] != attempt_id):
            raise ValueError(
                "attempt_prefix must end with .attempts/<attempt_id>"
            )
        uri_prefix = "s3://{}/{}/".format(bucket, attempt_prefix.rstrip("/"))

        with self._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            if attempt is None:
                return False
            stage = session.get(StageRecord, attempt.stage_id)
            if stage is None:
                return False
            namespace = (
                (attempt.metrics_json or {}).get("package_publication")
            )
            if (
                    not isinstance(namespace, dict)
                    or namespace.get("bucket") != bucket
                    or namespace.get("prefix") != attempt_prefix):
                return False
            if attempt.state not in (
                    AttemptState.FAILED.value,
                    AttemptState.CANCELLED.value,
                    AttemptState.RETRYABLE.value):
                return False
            if attempt.state == AttemptState.RETRYABLE.value:
                newer_attempt = session.execute(
                    select(AttemptRecord.id).where(
                        AttemptRecord.stage_id == attempt.stage_id,
                        AttemptRecord.attempt_number > attempt.attempt_number,
                    ).limit(1)
                ).scalar_one_or_none()
                if (
                        newer_attempt is None
                        and stage.status not in (
                            StageState.FINISHED.value,
                            StageState.FAILED.value,
                            StageState.CANCELLED.value)):
                    return False
            if any((
                    attempt.lease_owner,
                    attempt.lease_token_hash,
                    attempt.lease_expires_at,
                    attempt.heartbeat_at)):
                return False
            finished_at = attempt.finished_at
            if finished_at is None:
                return False
            if finished_at.tzinfo is None:
                finished_at = finished_at.replace(tzinfo=timezone.utc)
            if now - finished_at < timedelta(
                    seconds=float(minimum_age_seconds)):
                return False

            referenced = session.execute(
                select(ArtifactRecord.id).where(
                    ArtifactRecord.status == "AVAILABLE",
                    func.substr(
                        ArtifactRecord.uri, 1, len(uri_prefix)
                    ) == uri_prefix,
                ).limit(1)
            ).scalar_one_or_none()
            return referenced is None


    def get_attempt_publication_namespace(self, attempt_id):
        with self._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            if attempt is None:
                return None
            namespace = (attempt.metrics_json or {}).get("package_publication")
            return dict(namespace) if isinstance(namespace, dict) else None


    def get_attempt_local_package(self, attempt_id):
        """Read internal shared-volume handoff metadata for a processing Attempt."""
        with self._session() as session:
            attempt = session.get(AttemptRecord, attempt_id)
            if attempt is None:
                return None
            package = (attempt.metrics_json or {}).get("local_package")
            return dict(package) if isinstance(package, dict) else None


    def requeue_processing_after_local_package_loss(
            self, job_id, stage_key, processing_attempt_id, reason):
        """Invalidate a local-only validation handoff and safely reprocess it."""
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason is required")
        now = utcnow()
        with self._session.begin() as session:
            stage = self._find_stage(session, job_id, stage_key, lock=True)
            if stage.status not in (
                    StageState.VALIDATED.value,
                    StageState.RETRY_WAIT.value):
                raise InvalidStateTransition(
                    "Local package loss can only requeue a validated stage"
                )
            processing_attempt = session.get(
                AttemptRecord, processing_attempt_id, with_for_update=True
            )
            if (
                    processing_attempt is None
                    or processing_attempt.stage_id != stage.id
                    or processing_attempt.state != AttemptState.SUCCEEDED.value):
                raise InvalidStateTransition(
                    "Requeue requires the successful processing Attempt"
                )
            active = session.execute(
                select(AttemptRecord.id).where(
                    AttemptRecord.stage_id == stage.id,
                    AttemptRecord.state == AttemptState.RUNNING.value,
                ).limit(1)
            ).scalar_one_or_none()
            if active is not None:
                raise StageAlreadyRunning(
                    "Cannot requeue while another Attempt is active"
                )

            previous_status = stage.status
            validation_artifact = session.execute(
                select(ArtifactRecord).where(
                    ArtifactRecord.stage_id == stage.id,
                    ArtifactRecord.attempt_id == processing_attempt_id,
                    ArtifactRecord.artifact_type == "validation_report",
                    ArtifactRecord.logical_name == "validation-report",
                    ArtifactRecord.status == "AVAILABLE",
                ).with_for_update()
            ).scalars().first()
            if validation_artifact is None:
                raise InvalidStateTransition(
                    "The successful processing Attempt has no available "
                    "validation proof to invalidate"
                )
            other_available = session.execute(
                select(ArtifactRecord.id).where(
                    ArtifactRecord.stage_id == stage.id,
                    ArtifactRecord.status == "AVAILABLE",
                    ArtifactRecord.id != validation_artifact.id,
                ).limit(1)
            ).scalar_one_or_none()
            if other_available is not None:
                raise InvalidStateTransition(
                    "Cannot reprocess after another Artifact was published"
                )

            metadata = dict(validation_artifact.metadata_json or {})
            metadata["invalidated_reason"] = reason.strip()[:500]
            metadata["invalidated_at"] = now.isoformat()
            validation_artifact.metadata_json = metadata
            validation_artifact.status = "UNAVAILABLE"
            if stage.status != StageState.RETRY_WAIT.value:
                self._transition(stage, StageState.RETRY_WAIT)
            else:
                stage.version += 1
                stage.updated_at = now

            job = session.execute(
                select(JobRecord).where(
                    JobRecord.id == job_id
                ).with_for_update()
            ).scalar_one_or_none()
            if job is None:
                raise InvalidStateTransition("Workflow Job no longer exists")
            if job.state in (
                    JobState.CANCEL_REQUESTED.value,
                    JobState.CANCELLED.value,
                    JobState.FAILED.value,
                    JobState.FINISHED.value):
                raise InvalidStateTransition(
                    "A terminal Job cannot recover a lost local package"
                )
            workflow = session.get(WorkflowRecord, stage.workflow_id)
            workflow.state = WorkflowState.RUNNING.value
            workflow.updated_at = now
            job.state = JobState.RUNNING.value
            job.updated_at = now
            job.version += 1
            _record_event(
                session,
                job_id,
                workflow.id,
                "PROCESSING_REQUEUED_AFTER_LOCAL_PACKAGE_LOSS",
                from_state=previous_status,
                to_state=StageState.RETRY_WAIT.value,
                stage_id=stage.id,
                attempt_id=processing_attempt_id,
                payload={"reason": reason.strip()[:500]},
            )
            return True


    def get_stage_snapshot(self, job_id, stage_key):
        """Return one durable stage, its attempts and artifacts."""
        snapshot = self.get_job_snapshot(job_id)
        if snapshot is None:
            return None
        for stage in snapshot["stages"]:
            if stage["key"] == stage_key:
                return stage
        return None


    def get_job_snapshot(self, job_id):
        with self._session() as session:
            job = session.get(JobRecord, job_id)
            if job is None:
                return None
            workflow = session.execute(
                select(WorkflowRecord).where(
                    WorkflowRecord.job_id == job_id
                )
            ).scalar_one()
            stages = session.execute(
                select(StageRecord).where(
                    StageRecord.workflow_id == workflow.id
                ).order_by(StageRecord.ordinal)
            ).scalars().all()
            events = session.execute(
                select(WorkflowEventRecord).where(
                    WorkflowEventRecord.job_id == job_id
                ).order_by(WorkflowEventRecord.occurred_at, WorkflowEventRecord.id)
            ).scalars().all()
            self._verify_execution_plan_snapshot(workflow, job_id)
            snapshot = {
                "id": job.id,
                "idempotency_key": job.idempotency_key,
                "request_hash": job.request_hash,
                "reference_id": job.reference_id,
                "project_id": job.project_id,
                "project_revision_id": job.project_revision_id,
                "metadata": job.metadata_json,
                "status": job.state,
                "workflow": {
                    "id": workflow.id,
                    "name": workflow.name,
                    "status": workflow.state,
                    "execution_backend": workflow.execution_backend,
                    "version": workflow.workflow_version,
                    "execution_plan_schema_version": workflow.execution_plan_schema_version,
                    "execution_plan_fingerprint": workflow.execution_plan_fingerprint,
                    "plan_selection": deepcopy(
                        (workflow.execution_plan_json or {}).get("plan_selection")
                    ),
                },
                "stages": [],
                "events": [{
                    "id": event.id,
                    "type": event.event_type,
                    "from_state": event.from_state,
                    "to_state": event.to_state,
                    "occurred_at": event.occurred_at.isoformat(),
                    "stage_id": event.stage_id,
                    "attempt_id": event.attempt_id,
                    "payload": event.payload_json,
                } for event in events],
            }
            for stage in stages:
                attempts = session.execute(
                    select(AttemptRecord).where(
                        AttemptRecord.stage_id == stage.id
                    ).order_by(AttemptRecord.attempt_number)
                ).scalars().all()
                artifacts = session.execute(
                    select(ArtifactRecord).where(
                        ArtifactRecord.stage_id == stage.id
                    ).order_by(ArtifactRecord.created_at)
                ).scalars().all()
                snapshot["stages"].append({
                    "id": stage.id,
                    "key": stage.stage_key,
                    "operation": stage.operation,
                    "operation_contract_version": stage.operation_contract_version,
                    "status": stage.status,
                    "version": stage.version,
                    "capacity_retry_not_before": (
                        stage.capacity_retry_not_before.isoformat()
                        if stage.capacity_retry_not_before is not None else None
                    ),
                    "capacity_deferral_count": int(
                        stage.capacity_deferral_count or 0
                    ),
                    "capacity_retry_reason_codes": (
                        stage.capacity_retry_reason_codes
                    ),
                    "capacity_deferral_stage_version": (
                        stage.capacity_deferral_stage_version
                    ),
                    "capacity_wakeup_sequence": int(
                        stage.capacity_wakeup_sequence or 0
                    ),
                    "capacity_retry_scan_after": (
                        stage.capacity_retry_scan_after.isoformat()
                        if stage.capacity_retry_scan_after is not None else None
                    ),
                    "capacity_wakeup_dead_at": (
                        stage.capacity_wakeup_dead_at.isoformat()
                        if stage.capacity_wakeup_dead_at is not None else None
                    ),
                    "input": stage.input_contract_json,
                    "output": stage.output_contract_json,
                    "attempts": [{
                        "id": item.id,
                        "number": item.attempt_number,
                        "status": item.state,
                        "backend": item.execution_backend,
                        "execution_ref": item.execution_ref,
                        "duration_ms": item.duration_ms,
                        "cpu_seconds": item.cpu_seconds,
                        "peak_memory_bytes": item.peak_memory_bytes,
                        "input_bytes": item.input_bytes,
                        "output_bytes": item.output_bytes,
                        "artifact_count": item.artifact_count,
                        "estimated_cost": (
                            float(item.estimated_cost)
                            if item.estimated_cost is not None else None
                        ),
                        "cost_currency": item.cost_currency,
                        "pricing_model_id": item.pricing_model_id,
                        "pricing_model_version": item.pricing_model_version,
                        "pricing_snapshot": item.pricing_snapshot_json,
                        "cost_accounting": item.metrics_json.get(
                            "cost_accounting"
                        ),
                        "metrics": item.metrics_json,
                        "error_code": item.error_code,
                    } for item in attempts],
                    "artifacts": [{
                        "id": item.id,
                        "attempt_id": item.attempt_id,
                        "output_id": item.output_id,
                        "type": item.artifact_type,
                        "logical_name": item.logical_name,
                        "uri": item.uri,
                        "media_type": item.media_type,
                        "size_bytes": item.size_bytes,
                        "checksum_sha256": item.checksum_sha256,
                        "status": item.status,
                        "metadata": item.metadata_json,
                    } for item in artifacts],
                })
            return snapshot


    @staticmethod
    def _plan_outputs_v3_snapshot(record, now_unix=None):
        from .pareto_planner import validate_plan_outputs_v3

        document = validate_plan_outputs_v3(
            record.document_json, now_unix=now_unix
        )
        expected_profile_evidence = [
            {
                "plan_id": plan["plan_id"],
                "profile_id": plan["profile_id"],
                "evidence": deepcopy(plan["profile_evidence"]),
            }
            for plan in document["plans"]
        ]
        expected_price_card_versions = sorted({
            value
            for plan in document["plans"]
            for key, value in (plan.get("tco") or {}).items()
            if key.endswith("_version") and isinstance(value, str) and value.strip()
        })
        if (
            record.schema_version != 3
            or record.plan_digest != document.get("plan_digest")
            or record.profile_evidence_json != expected_profile_evidence
            or record.price_card_versions_json != expected_price_card_versions
        ):
            raise IdempotencyConflict(
                "persisted PlanOutputs v3 digest or evidence snapshot does not match its document"
            )
        return {
            "id": record.id,
            "schema_version": record.schema_version,
            "tenant_id": record.tenant_id,
            "source_ref_sha256": record.source_ref_sha256,
            "request_key": record.request_key,
            "request_hash": record.request_hash,
            "plan_digest": record.plan_digest,
            "model_version": record.model_version,
            "profile_evidence": deepcopy(record.profile_evidence_json),
            "price_card_versions": deepcopy(record.price_card_versions_json),
            "document": document,
            "created_at": record.created_at.isoformat(),
        }

    def get_plan_outputs_v3(self, record_id, tenant_id):
        """Read one immutable PlanOutputs v3 record within its tenant boundary."""
        if not isinstance(record_id, str) or not record_id:
            raise ValueError("record_id is required")
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ValueError("tenant_id is required")
        with self._session() as session:
            record = session.execute(
                select(PlanOutputsV3Record).where(
                    PlanOutputsV3Record.id == record_id,
                    PlanOutputsV3Record.tenant_id == tenant_id,
                )
            ).scalar_one_or_none()
            if record is None:
                return None
            return self._plan_outputs_v3_snapshot(record)

    def get_plan_outputs_v3_by_request(
        self, tenant_id, source_ref_sha256, request_key
    ):
        """Read a plan by its tenant/source/request idempotency identity."""
        with self._session() as session:
            record = session.execute(
                select(PlanOutputsV3Record).where(
                    PlanOutputsV3Record.tenant_id == tenant_id,
                    PlanOutputsV3Record.source_ref_sha256 == source_ref_sha256,
                    PlanOutputsV3Record.request_key == request_key,
                )
            ).scalar_one_or_none()
            if record is None:
                return None
            return self._plan_outputs_v3_snapshot(record)

    def get_plan_outputs_v3_source_asset(self, project_id, asset_id, principal):
        """Resolve an opaque source Asset inside the caller's tenant/project boundary."""
        from video_streaming.security import AuthorizationError, require_scope

        require_scope(principal, "video.projects:read")
        tenant_id = getattr(principal, "tenant_id", None)
        if (
            not isinstance(project_id, str) or not project_id.strip()
            or not isinstance(asset_id, str) or not asset_id.strip()
            or not isinstance(tenant_id, str) or not tenant_id.strip()
        ):
            raise AuthorizationError("Resource not found or access denied")
        with self._session() as session:
            project = session.execute(
                select(CreativeProjectRecord).where(
                    CreativeProjectRecord.id == project_id,
                    CreativeProjectRecord.tenant_id == tenant_id,
                )
            ).scalar_one_or_none()
            asset = session.execute(
                select(CreativeAssetRecord).where(
                    CreativeAssetRecord.id == asset_id,
                    CreativeAssetRecord.project_id == project_id,
                    CreativeAssetRecord.tenant_id == tenant_id,
                )
            ).scalar_one_or_none()
            if project is None or asset is None:
                raise AuthorizationError("Resource not found or access denied")
            artifact = session.get(ArtifactRecord, asset.artifact_id)
            source_job = session.get(JobRecord, asset.source_job_id)
            if (
                artifact is None
                or source_job is None
                or artifact.job_id != asset.source_job_id
                or source_job.owner_tenant_id != tenant_id
                or artifact.status != "AVAILABLE"
                or not isinstance(artifact.uri, str)
                or not artifact.uri.startswith("s3://")
                or not isinstance(asset.content_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", asset.content_sha256)
                or artifact.checksum_sha256 != asset.content_sha256
                or isinstance(asset.size_bytes, bool)
                or not isinstance(asset.size_bytes, int)
                or asset.size_bytes <= 0
                or artifact.size_bytes != asset.size_bytes
                or not isinstance(asset.media_type, str)
                or not asset.media_type.lower().startswith("video/")
                or asset.asset_type not in ("video", "source_video", "video_source")
            ):
                raise AuthorizationError("Resource not found or access denied")
            return {
                "asset_id": asset.id,
                "project_id": asset.project_id,
                "tenant_id": tenant_id,
                "source_ref_sha256": asset.content_sha256,
                "artifact_id": artifact.id,
                "artifact_uri": artifact.uri,
                "media_type": asset.media_type,
                "size_bytes": asset.size_bytes,
                "source_job_id": asset.source_job_id,
            }

    def get_plan_outputs_v3_scene_analysis(self, project_id, asset_id, principal):
        """Read the latest same-tenant qualified scene-analysis artifact for an Asset."""
        from video_streaming.security import AuthorizationError, require_scope

        require_scope(principal, "video.projects:read")
        source = self.get_plan_outputs_v3_source_asset(project_id, asset_id, principal)
        with self._session() as session:
            artifact = session.execute(
                select(ArtifactRecord)
                .join(JobRecord, JobRecord.id == ArtifactRecord.job_id)
                .where(
                    JobRecord.owner_tenant_id == source["tenant_id"],
                    ArtifactRecord.artifact_type == "scene_analysis",
                    ArtifactRecord.status == "AVAILABLE",
                    ArtifactRecord.metadata_json["project_id"].as_string() == project_id,
                    ArtifactRecord.metadata_json["source_asset_id"].as_string() == asset_id,
                    ArtifactRecord.metadata_json["source_sha256"].as_string() == source["source_ref_sha256"],
                )
                .order_by(ArtifactRecord.created_at.desc(), ArtifactRecord.id.desc())
                .limit(1)
            ).scalar_one_or_none()
            if artifact is None:
                raise AuthorizationError("Resource not found or access denied")
            metadata = artifact.metadata_json if isinstance(artifact.metadata_json, dict) else {}
            scene_analysis = metadata.get("scene_analysis")
            if not isinstance(scene_analysis, dict):
                raise AuthorizationError("Resource not found or access denied")
            return {
                "artifact_id": artifact.id,
                "source_asset_id": asset_id,
                "source_ref_sha256": source["source_ref_sha256"],
                "scene_analysis": deepcopy(scene_analysis),
            }

    def record_scene_analysis_artifact(
        self, job_id, project_id, source_asset_id, scene_analysis,
        principal, image_identity, stage_id=None, attempt_id=None
    ):
        """Persist a qualified scene-analysis sidecar as immutable workflow metadata."""
        import hashlib
        import json
        from video_streaming.ffmpeg.scene_detection import validate_scene_analysis_result
        from video_streaming.security import AuthorizationError, require_scope

        require_scope(principal, "video.jobs:write")
        source = self.get_plan_outputs_v3_source_asset(
            project_id, source_asset_id, principal
        )
        validated = validate_scene_analysis_result(
            scene_analysis,
            expected_source_sha256=source["source_ref_sha256"],
            expected_image_identity=image_identity,
        )
        canonical = json.dumps(
            validated.to_dict(),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        checksum = hashlib.sha256(canonical).hexdigest()
        logical_name = f"scene-analysis-{source_asset_id}"
        with self._session.begin() as session:
            # Serialize all scene-analysis artifact identity checks and writes
            # for this Job. PostgreSQL treats NULLs as distinct in the composite
            # artifact uniqueness constraint, so the parent row is the lock key.
            analysis_job = session.execute(
                select(JobRecord)
                .where(JobRecord.id == job_id)
                .with_for_update()
            ).scalar_one_or_none()
            if (
                analysis_job is None
                or analysis_job.owner_tenant_id != source["tenant_id"]
            ):
                raise AuthorizationError("Resource not found or access denied")
            stage = None
            if stage_id is not None:
                stage = session.execute(
                    select(StageRecord)
                    .join(WorkflowRecord, StageRecord.workflow_id == WorkflowRecord.id)
                    .where(
                        StageRecord.id == stage_id,
                        WorkflowRecord.job_id == job_id,
                    )
                ).scalar_one_or_none()
                if stage is None:
                    raise AuthorizationError("Resource not found or access denied")
            if attempt_id is not None:
                attempt_query = (
                    select(AttemptRecord)
                    .join(StageRecord, AttemptRecord.stage_id == StageRecord.id)
                    .join(WorkflowRecord, StageRecord.workflow_id == WorkflowRecord.id)
                    .where(
                        AttemptRecord.id == attempt_id,
                        WorkflowRecord.job_id == job_id,
                    )
                )
                if stage_id is not None:
                    attempt_query = attempt_query.where(AttemptRecord.stage_id == stage.id)
                attempt = session.execute(attempt_query).scalar_one_or_none()
                if attempt is None:
                    raise AuthorizationError("Resource not found or access denied")
            existing = session.execute(
                select(ArtifactRecord).where(
                    ArtifactRecord.job_id == job_id,
                    ArtifactRecord.stage_id == stage_id,
                    ArtifactRecord.attempt_id == attempt_id,
                    ArtifactRecord.logical_name == logical_name,
                    ArtifactRecord.artifact_type == "scene_analysis",
                )
            ).scalar_one_or_none()
            if existing is not None:
                if existing.checksum_sha256 != checksum:
                    raise IdempotencyConflict(
                        "scene-analysis artifact identity was reused with different evidence"
                    )
                return {"artifact_id": existing.id, "created": False}
            artifact_id = str(uuid.uuid4())
            metadata = {
                "schema_version": 1,
                "project_id": project_id,
                "source_asset_id": source_asset_id,
                "source_sha256": source["source_ref_sha256"],
                "scene_analysis": validated.to_dict(),
            }
            session.add(ArtifactRecord(
                id=artifact_id,
                job_id=job_id,
                stage_id=stage_id,
                attempt_id=attempt_id,
                artifact_type="scene_analysis",
                output_id=None,
                logical_name=logical_name,
                uri=f"workflow://scene-analysis/{artifact_id}",
                media_type="application/json",
                size_bytes=len(canonical),
                checksum_sha256=checksum,
                status="AVAILABLE",
                metadata_json=metadata,
            ))
            session.flush()
            return {"artifact_id": artifact_id, "created": True}

    def persist_plan_outputs_v3(
        self, tenant_id, source_ref_sha256, request_key, request_hash,
        document, enforce_rate_limit=False
    ):
        from .pareto_planner import validate_plan_outputs_v3
        from .domain import TenantQuotaPolicyMissing, TenantSubmissionRateExceeded

        if (
            not isinstance(tenant_id, str) or not tenant_id.strip()
            or not isinstance(source_ref_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", source_ref_sha256)
            or not isinstance(request_key, str)
            or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", request_key)
            or not isinstance(request_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", request_hash)
            or not isinstance(enforce_rate_limit, bool)
        ):
            raise ValueError("PlanOutputs v3 persistence identity is invalid")

        def replay_snapshot(record):
            if record.request_hash != request_hash:
                raise IdempotencyConflict(
                    "PlanOutputs v3 request identity was reused with different inputs"
                )
            snapshot = self._plan_outputs_v3_snapshot(record)
            snapshot["created"] = False
            return snapshot

        try:
            with self._session.begin() as session:
                existing = session.execute(
                    select(PlanOutputsV3Record).where(
                        PlanOutputsV3Record.tenant_id == tenant_id,
                        PlanOutputsV3Record.source_ref_sha256 == source_ref_sha256,
                        PlanOutputsV3Record.request_key == request_key,
                    ).with_for_update()
                ).scalar_one_or_none()
                if existing is not None:
                    return replay_snapshot(existing)

                if enforce_rate_limit:
                    quota_policy = session.execute(
                        select(TenantJobQuotaPolicyRecord).where(
                            TenantJobQuotaPolicyRecord.tenant_id == tenant_id
                        ).with_for_update()
                    ).scalar_one_or_none()
                    if quota_policy is None:
                        raise TenantQuotaPolicyMissing(
                            "tenant submission quota policy is not configured"
                        )
                    # Recheck after acquiring the tenant quota lock and before
                    # counting submissions. A concurrent identical request must
                    # replay the winner even when that winner consumed the last slot.
                    existing = session.execute(
                        select(PlanOutputsV3Record).where(
                            PlanOutputsV3Record.tenant_id == tenant_id,
                            PlanOutputsV3Record.source_ref_sha256 == source_ref_sha256,
                            PlanOutputsV3Record.request_key == request_key,
                        ).with_for_update()
                    ).scalar_one_or_none()
                    if existing is not None:
                        return replay_snapshot(existing)
                    now = datetime.now(timezone.utc)
                    window_start = now - timedelta(seconds=60)
                    recent_plans = session.execute(
                        select(func.count()).select_from(PlanOutputsV3Record).where(
                            PlanOutputsV3Record.tenant_id == tenant_id,
                            PlanOutputsV3Record.created_at >= window_start,
                        )
                    ).scalar_one()
                    if recent_plans >= quota_policy.max_submissions_per_minute:
                        raise TenantSubmissionRateExceeded(
                            "tenant submission rate limit has been reached"
                        )

                now_unix = int(datetime.now(timezone.utc).timestamp())
                accepted = validate_plan_outputs_v3(document, now_unix=now_unix)
                plan_digest = accepted["plan_digest"]
                profile_evidence = [
                    {
                        "plan_id": plan["plan_id"],
                        "profile_id": plan["profile_id"],
                        "evidence": deepcopy(plan["profile_evidence"]),
                    }
                    for plan in accepted["plans"]
                ]
                price_card_versions = sorted({
                    value
                    for plan in accepted["plans"]
                    for key, value in (plan.get("tco") or {}).items()
                    if key.endswith("_version") and isinstance(value, str) and value.strip()
                })
                record = PlanOutputsV3Record(
                    id=str(uuid.uuid4()),
                    schema_version=3,
                    tenant_id=tenant_id,
                    source_ref_sha256=source_ref_sha256,
                    request_key=request_key,
                    request_hash=request_hash,
                    plan_digest=plan_digest,
                    model_version=accepted["model_version"],
                    profile_evidence_json=profile_evidence,
                    price_card_versions_json=price_card_versions,
                    document_json=accepted,
                )
                session.add(record)
                session.flush()
                snapshot = self._plan_outputs_v3_snapshot(record)
                snapshot["created"] = True
                return snapshot
        except IntegrityError:
            existing = self.get_plan_outputs_v3_by_request(
                tenant_id, source_ref_sha256, request_key
            )
            if existing is None:
                raise
            if existing["request_hash"] != request_hash:
                raise IdempotencyConflict(
                    "PlanOutputs v3 request identity was reused with different inputs"
                ) from None
            existing["created"] = False
            return existing
