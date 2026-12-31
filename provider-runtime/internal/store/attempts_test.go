package store

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/DATA-DOG/go-sqlmock"
	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/temporal"
)

func controlClaimRequest() AttemptClaimRequest {
	return AttemptClaimRequest{
		Envelope: temporal.WorkflowEnvelope{
			SchemaVersion:            temporal.EnvelopeSchemaVersion,
			JobID:                    "00000000-0000-4000-8000-000000000101",
			WorkflowID:               "00000000-0000-4000-8000-000000000102",
			WorkflowName:             "vod",
			WorkflowVersion:          "1",
			ExecutionPlanFingerprint: strings.Repeat("a", 64),
			PlanOutputsSHA256:        strings.Repeat("b", 64),
		},
		Node: temporal.ExecutionNode{
			NodeID:          "input-check",
			Operation:       "video.input.check",
			StageKey:        "input-check",
			DependsOn:       []string{},
			Parameters:      map[string]json.RawMessage{},
			ResourceProfile: "control",
		},
		WorkerID:     "video-service-control-worker",
		ExecutionRef: "workflow/run/activity/1",
		LeaseTTL:     time.Minute,
	}
}

func TestClaimControlAttemptCreatesFencedLeaseAndStateEvent(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	store := &PostgresStore{db: db}
	request := controlClaimRequest()

	mock.ExpectBegin()
	mock.ExpectExec("LOCK TABLE workflow_capacity_pools IN SHARE MODE").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("LOCK TABLE workflow_tenant_capacity_policies IN SHARE MODE").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("SELECT EXISTS").WillReturnRows(sqlmock.NewRows([]string{"exists"}).AddRow(false))
	mock.ExpectQuery("SELECT s.id, s.workflow_id").WithArgs(
		request.Envelope.JobID, request.Envelope.WorkflowID, request.Node.StageKey,
	).WillReturnRows(sqlmock.NewRows([]string{
		"id", "workflow_id", "status", "version", "operation",
		"execution_backend", "dispatch_enabled", "workflow_state", "job_state",
	}).AddRow(
		"stage-1", request.Envelope.WorkflowID, "PENDING", int64(4),
		request.Node.Operation, temporal.ExecutionBackend, true, "QUEUED", "QUEUED",
	))
	mock.ExpectQuery("SELECT EXISTS").WithArgs("stage-1", request.Envelope.WorkflowID).
		WillReturnRows(sqlmock.NewRows([]string{"exists"}).AddRow(false))
	mock.ExpectQuery("SELECT scope.id, scope.state").WithArgs("stage-1").
		WillReturnRows(sqlmock.NewRows([]string{"id", "state"}))
	mock.ExpectQuery("SELECT EXISTS").WithArgs("stage-1").
		WillReturnRows(sqlmock.NewRows([]string{"exists"}).AddRow(false))
	mock.ExpectQuery("SELECT EXISTS").WithArgs("stage-1").
		WillReturnRows(sqlmock.NewRows([]string{"exists"}).AddRow(false))
	mock.ExpectQuery("SELECT EXISTS").WithArgs(temporal.ExecutionBackend, request.ExecutionRef).
		WillReturnRows(sqlmock.NewRows([]string{"exists"}).AddRow(false))
	mock.ExpectQuery("SELECT state, version FROM workflow_jobs").WithArgs(request.Envelope.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state", "version"}).AddRow("QUEUED", int64(7)))
	mock.ExpectQuery("SELECT COALESCE\\(MAX\\(attempt_number\\)").WithArgs("stage-1").
		WillReturnRows(sqlmock.NewRows([]string{"attempt_number"}).AddRow(1))
	mock.ExpectExec("INSERT INTO workflow_attempts").WithArgs(sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), temporal.ExecutionBackend, request.ExecutionRef, request.Node.ResourceProfile, sqlmock.AnyArg(), request.WorkerID, sqlmock.AnyArg(), sqlmock.AnyArg()).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectExec("UPDATE workflow_stages").WithArgs(sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg()).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("UPDATE workflow_workflows").WithArgs(sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg()).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("UPDATE workflow_jobs").WithArgs(sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg()).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("INSERT INTO workflow_events").WithArgs(sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg()).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectCommit()

	claim, err := store.ClaimControlAttempt(context.Background(), request)
	if err != nil {
		t.Fatalf("ClaimControlAttempt: %v", err)
	}
	if claim.AttemptNumber != 1 || claim.AttemptID == "" || claim.LeaseToken == "" ||
		len(hashLeaseToken(claim.LeaseToken)) != 64 || !claim.LeaseExpiresAt.After(time.Now()) {
		t.Fatalf("incomplete durable lease claim: %#v", claim)
	}
	if strings.Contains(claim.String(), claim.LeaseToken) {
		t.Fatal("AttemptClaim.String exposed the bearer lease token")
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestClaimProcessAttemptCreatesFencedLeaseAndPersistsProfile(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	store := &PostgresStore{db: db}
	request := controlClaimRequest()
	request.Node.NodeID = "hls-package"
	request.Node.StageKey = "hls-package"
	request.Node.Operation = "video.hls.package"
	request.Node.ResourceProfile = "package"

	mock.ExpectBegin()
	mock.ExpectExec("LOCK TABLE workflow_capacity_pools IN SHARE MODE").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("LOCK TABLE workflow_tenant_capacity_policies IN SHARE MODE").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("SELECT EXISTS").WillReturnRows(sqlmock.NewRows([]string{"exists"}).AddRow(false))
	mock.ExpectQuery("SELECT s.id, s.workflow_id").WithArgs(
		request.Envelope.JobID, request.Envelope.WorkflowID, request.Node.StageKey,
	).WillReturnRows(sqlmock.NewRows([]string{
		"id", "workflow_id", "status", "version", "operation",
		"execution_backend", "dispatch_enabled", "workflow_state", "job_state",
	}).AddRow(
		"stage-1", request.Envelope.WorkflowID, "PENDING", int64(4),
		request.Node.Operation, temporal.ExecutionBackend, true, "QUEUED", "QUEUED",
	))
	mock.ExpectQuery("SELECT EXISTS").WithArgs("stage-1", request.Envelope.WorkflowID).
		WillReturnRows(sqlmock.NewRows([]string{"exists"}).AddRow(false))
	mock.ExpectQuery("SELECT scope.id, scope.state").WithArgs("stage-1").
		WillReturnRows(sqlmock.NewRows([]string{"id", "state"}))
	mock.ExpectQuery("SELECT EXISTS").WithArgs("stage-1").
		WillReturnRows(sqlmock.NewRows([]string{"exists"}).AddRow(false))
	mock.ExpectQuery("SELECT EXISTS").WithArgs("stage-1").
		WillReturnRows(sqlmock.NewRows([]string{"exists"}).AddRow(false))
	mock.ExpectQuery("SELECT EXISTS").WithArgs(temporal.ExecutionBackend, request.ExecutionRef).
		WillReturnRows(sqlmock.NewRows([]string{"exists"}).AddRow(false))
	mock.ExpectQuery("SELECT state, version FROM workflow_jobs").WithArgs(request.Envelope.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state", "version"}).AddRow("QUEUED", int64(7)))
	mock.ExpectQuery("SELECT COALESCE\\(MAX\\(attempt_number\\)").WithArgs("stage-1").
		WillReturnRows(sqlmock.NewRows([]string{"attempt_number"}).AddRow(1))
	mock.ExpectExec("INSERT INTO workflow_attempts").WithArgs(
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), temporal.ExecutionBackend,
		request.ExecutionRef, "package", sqlmock.AnyArg(), request.WorkerID,
		sqlmock.AnyArg(), sqlmock.AnyArg(),
	).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectExec("UPDATE workflow_stages").WithArgs(sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg()).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("UPDATE workflow_workflows").WithArgs(sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg()).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("UPDATE workflow_jobs").WithArgs(sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg()).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("INSERT INTO workflow_events").WithArgs(sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg()).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectCommit()

	claim, err := store.ClaimProcessAttempt(context.Background(), request)
	if err != nil {
		t.Fatalf("ClaimProcessAttempt: %v", err)
	}
	if claim.ResourceProfile != "package" || claim.AttemptID == "" || claim.LeaseToken == "" {
		t.Fatalf("incomplete process Attempt claim: %#v", claim)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestClaimControlAttemptRejectsProcessProfileBeforeDatabaseAccess(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	request := controlClaimRequest()
	request.Node.ResourceProfile = "transcode"

	_, err = (&PostgresStore{db: db}).ClaimControlAttempt(context.Background(), request)
	if !errors.Is(err, ErrCgroupAdmissionRequired) {
		t.Fatalf("expected cgroup admission fail-closed error, got %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestClaimControlAttemptRejectsEnabledCapacityPool(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	mock.ExpectBegin()
	mock.ExpectExec("LOCK TABLE workflow_capacity_pools IN SHARE MODE").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectExec("LOCK TABLE workflow_tenant_capacity_policies IN SHARE MODE").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("SELECT EXISTS").WillReturnRows(sqlmock.NewRows([]string{"exists"}).AddRow(true))
	mock.ExpectRollback()

	_, err = (&PostgresStore{db: db}).ClaimControlAttempt(context.Background(), controlClaimRequest())
	if !errors.Is(err, ErrCapacityPolicyUnsupported) {
		t.Fatalf("expected enabled capacity pool to fail closed, got %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestRenewControlAttemptLeaseRequiresLiveMatchingToken(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	store := &PostgresStore{db: db}
	claim := AttemptClaim{
		AttemptID:       "attempt-1",
		JobID:           "job-1",
		WorkflowID:      "workflow-1",
		StageID:         "stage-1",
		StageKey:        "input-check",
		WorkerID:        "worker-1",
		ExecutionRef:    "workflow/run/activity/1",
		ResourceProfile: "control",
		LeaseToken:      "opaque-token",
	}
	now := time.Now().UTC()
	expiry := now.Add(time.Minute)
	mock.ExpectBegin()
	mock.ExpectExec("LOCK TABLE workflow_capacity_pools IN SHARE MODE").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("SELECT EXISTS").WillReturnRows(sqlmock.NewRows([]string{"exists"}).AddRow(false))
	mock.ExpectQuery("SELECT s.status, w.state, j.state").WithArgs(claim.StageID, claim.WorkflowID, claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"stage_state", "workflow_state", "job_state"}).
			AddRow("PROCESSING", "RUNNING", "RUNNING"))
	mock.ExpectQuery("SELECT state, lease_token_hash, lease_expires_at, resource_profile").WithArgs(claim.AttemptID, claim.StageID).
		WillReturnRows(sqlmock.NewRows([]string{"state", "lease_token_hash", "lease_expires_at", "resource_profile"}).
			AddRow("RUNNING", hashLeaseToken(claim.LeaseToken), expiry, "control"))
	mock.ExpectQuery("SELECT state FROM workflow_jobs").WithArgs(claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state"}).AddRow("RUNNING"))
	mock.ExpectExec("UPDATE workflow_attempts").WithArgs(
		sqlmock.AnyArg(), sqlmock.AnyArg(), claim.AttemptID, claim.StageID,
		claim.WorkerID, hashLeaseToken(claim.LeaseToken),
	).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectCommit()

	renewed, err := store.RenewControlAttemptLease(context.Background(), claim, time.Minute)
	if err != nil {
		t.Fatalf("RenewControlAttemptLease: %v", err)
	}
	if !renewed.After(now) {
		t.Fatalf("lease expiry was not advanced: %s", renewed)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestRenewProcessAttemptLeaseRequiresRegisteredScope(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := AttemptClaim{
		AttemptID: "attempt-process-1", JobID: "job-process-1",
		WorkflowID: "workflow-process-1", StageID: "stage-process-1",
		StageKey: "hls-package", WorkerID: "worker-process-1",
		ExecutionRef:    "workflow/run/activity/process-1",
		ResourceProfile: "package", LeaseToken: "opaque-process-token",
	}
	now := time.Now().UTC()
	expiry := now.Add(time.Minute)
	mock.ExpectBegin()
	mock.ExpectExec("LOCK TABLE workflow_capacity_pools IN SHARE MODE").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("SELECT EXISTS").WillReturnRows(sqlmock.NewRows([]string{"exists"}).AddRow(false))
	mock.ExpectQuery("SELECT s.status, w.state, j.state").WithArgs(claim.StageID, claim.WorkflowID, claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"stage_state", "workflow_state", "job_state"}).
			AddRow("PROCESSING", "RUNNING", "RUNNING"))
	mock.ExpectQuery("SELECT state, lease_token_hash, lease_expires_at, resource_profile").WithArgs(claim.AttemptID, claim.StageID).
		WillReturnRows(sqlmock.NewRows([]string{"state", "lease_token_hash", "lease_expires_at", "resource_profile"}).
			AddRow("RUNNING", hashLeaseToken(claim.LeaseToken), expiry, claim.ResourceProfile))
	mock.ExpectQuery("SELECT state FROM workflow_jobs").WithArgs(claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state"}).AddRow("RUNNING"))
	mock.ExpectQuery("SELECT state FROM workflow_attempt_scope_ownership").WithArgs(
		claim.AttemptID, claim.WorkerID, hashLeaseToken(claim.LeaseToken),
	).WillReturnRows(sqlmock.NewRows([]string{"state"}).AddRow("REGISTERED"))
	mock.ExpectExec("UPDATE workflow_attempts").WithArgs(
		sqlmock.AnyArg(), sqlmock.AnyArg(), claim.AttemptID, claim.StageID,
		claim.WorkerID, hashLeaseToken(claim.LeaseToken),
	).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectCommit()

	renewed, err := (&PostgresStore{db: db}).RenewProcessAttemptLease(context.Background(), claim, time.Minute)
	if err != nil {
		t.Fatalf("RenewProcessAttemptLease: %v", err)
	}
	if !renewed.After(now) {
		t.Fatalf("process lease expiry was not advanced: %s", renewed)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestRenewProcessAttemptLeaseStopsAfterTerminationBegins(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := AttemptClaim{
		AttemptID: "attempt-process-2", JobID: "job-process-2",
		WorkflowID: "workflow-process-2", StageID: "stage-process-2",
		StageKey: "hls-package", WorkerID: "worker-process-2",
		ExecutionRef:    "workflow/run/activity/process-2",
		ResourceProfile: "package", LeaseToken: "opaque-process-token-2",
	}
	mock.ExpectBegin()
	mock.ExpectExec("LOCK TABLE workflow_capacity_pools IN SHARE MODE").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("SELECT EXISTS").WillReturnRows(sqlmock.NewRows([]string{"exists"}).AddRow(false))
	mock.ExpectQuery("SELECT s.status, w.state, j.state").WithArgs(claim.StageID, claim.WorkflowID, claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"stage_state", "workflow_state", "job_state"}).
			AddRow("PROCESSING", "RUNNING", "RUNNING"))
	mock.ExpectQuery("SELECT state, lease_token_hash, lease_expires_at, resource_profile").WithArgs(claim.AttemptID, claim.StageID).
		WillReturnRows(sqlmock.NewRows([]string{"state", "lease_token_hash", "lease_expires_at", "resource_profile"}).
			AddRow("RUNNING", hashLeaseToken(claim.LeaseToken), time.Now().Add(time.Minute), claim.ResourceProfile))
	mock.ExpectQuery("SELECT state FROM workflow_jobs").WithArgs(claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state"}).AddRow("RUNNING"))
	mock.ExpectQuery("SELECT state FROM workflow_attempt_scope_ownership").WithArgs(
		claim.AttemptID, claim.WorkerID, hashLeaseToken(claim.LeaseToken),
	).WillReturnRows(sqlmock.NewRows([]string{"state"}).AddRow("TERMINATION_PENDING"))
	mock.ExpectRollback()

	_, err = (&PostgresStore{db: db}).RenewProcessAttemptLease(context.Background(), claim, time.Minute)
	if !errors.Is(err, ErrAttemptLeaseLost) {
		t.Fatalf("expected lease renewal to stop at termination boundary, got %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestRenewControlAttemptLeaseRejectsStaleToken(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := AttemptClaim{
		AttemptID:       "attempt-2",
		JobID:           "job-2",
		WorkflowID:      "workflow-2",
		StageID:         "stage-2",
		StageKey:        "input-check",
		WorkerID:        "worker-2",
		ExecutionRef:    "workflow/run/activity/2",
		ResourceProfile: "control",
		LeaseToken:      "current-token",
	}
	mock.ExpectBegin()
	mock.ExpectExec("LOCK TABLE workflow_capacity_pools IN SHARE MODE").WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("SELECT EXISTS").WillReturnRows(sqlmock.NewRows([]string{"exists"}).AddRow(false))
	mock.ExpectQuery("SELECT s.status, w.state, j.state").WithArgs(claim.StageID, claim.WorkflowID, claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"stage_state", "workflow_state", "job_state"}).
			AddRow("PROCESSING", "RUNNING", "RUNNING"))
	mock.ExpectQuery("SELECT state, lease_token_hash, lease_expires_at, resource_profile").WithArgs(claim.AttemptID, claim.StageID).
		WillReturnRows(sqlmock.NewRows([]string{"state", "lease_token_hash", "lease_expires_at", "resource_profile"}).
			AddRow("RUNNING", hashLeaseToken("stale-token"), time.Now().Add(time.Minute), "control"))
	mock.ExpectQuery("SELECT state FROM workflow_jobs").WithArgs(claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state"}).AddRow("RUNNING"))
	mock.ExpectRollback()

	_, err = (&PostgresStore{db: db}).RenewControlAttemptLease(context.Background(), claim, time.Minute)
	if !errors.Is(err, ErrAttemptLeaseLost) {
		t.Fatalf("expected stale lease token to be rejected, got %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}
