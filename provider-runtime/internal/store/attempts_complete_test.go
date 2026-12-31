package store

import (
	"context"
	"encoding/json"
	"errors"
	"testing"
	"time"

	"github.com/DATA-DOG/go-sqlmock"
)

func completionClaim() AttemptClaim {
	return AttemptClaim{
		AttemptID:       "attempt-1",
		JobID:           "job-1",
		WorkflowID:      "workflow-1",
		StageID:         "stage-1",
		StageKey:        "input-check",
		WorkerID:        "control-worker",
		ExecutionRef:    "workflow/run/activity/1",
		ResourceProfile: "control",
		LeaseToken:      "opaque-lease-token",
	}
}

func expectCompletionRows(mock sqlmock.Sqlmock, claim AttemptClaim, stageState, storedHash string, startedAt, expiresAt time.Time) {
	mock.ExpectQuery("SELECT status, version FROM workflow_stages").WithArgs(claim.StageID, claim.WorkflowID).
		WillReturnRows(sqlmock.NewRows([]string{"status", "version"}).AddRow(stageState, int64(4)))
	mock.ExpectQuery("SELECT state, started_at, lease_token_hash, lease_expires_at").WithArgs(claim.AttemptID, claim.StageID).
		WillReturnRows(sqlmock.NewRows([]string{
			"state", "started_at", "lease_token_hash", "lease_expires_at",
			"lease_owner", "execution_ref", "artifact_count", "resource_profile",
		}).AddRow("RUNNING", startedAt, storedHash, expiresAt, claim.WorkerID, claim.ExecutionRef, 0, claim.ResourceProfile))
	mock.ExpectQuery("SELECT state FROM workflow_jobs").WithArgs(claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state"}).AddRow("RUNNING"))
}

func TestCompleteControlAttemptPersistsValidationArtifactAndFencesLease(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := completionClaim()
	now := time.Now().UTC()
	mock.ExpectBegin()
	expectCompletionRows(mock, claim, "PROCESSING", hashLeaseToken(claim.LeaseToken), now.Add(-30*time.Second), now.Add(time.Minute))
	mock.ExpectQuery("INSERT INTO workflow_artifacts").WithArgs(
		sqlmock.AnyArg(), claim.JobID, claim.StageID, claim.AttemptID,
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
	).WillReturnRows(sqlmock.NewRows([]string{"id"}).AddRow("artifact-1"))
	mock.ExpectExec("UPDATE workflow_stages").WithArgs(
		sqlmock.AnyArg(), sqlmock.AnyArg(), claim.StageID, claim.WorkflowID, int64(4),
	).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("UPDATE workflow_attempts").WithArgs(
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), claim.AttemptID,
		claim.StageID, claim.WorkerID, hashLeaseToken(claim.LeaseToken),
	).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("INSERT INTO workflow_events").WithArgs(
		sqlmock.AnyArg(), claim.JobID, claim.WorkflowID, claim.StageID, claim.AttemptID,
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
	).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectExec("INSERT INTO workflow_events").WithArgs(
		sqlmock.AnyArg(), claim.JobID, claim.WorkflowID, claim.StageID, claim.AttemptID,
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
	).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectCommit()

	err = (&PostgresStore{db: db}).CompleteControlAttempt(context.Background(), ControlAttemptCompletion{
		Claim:            claim,
		ValidationReport: json.RawMessage("{\"valid\":true,\"errors\":[]}"),
		Metrics:          json.RawMessage("{\"cpu_seconds\":1.5,\"peak_memory_bytes\":1024,\"input_bytes\":100,\"output_bytes\":50}"),
	})
	if err != nil {
		t.Fatalf("CompleteControlAttempt: %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func expectProcessScopeState(mock sqlmock.Sqlmock, claim AttemptClaim, state string, receipt bool) {
	mock.ExpectQuery("SELECT scope.state, EXISTS").WithArgs(
		claim.AttemptID, claim.WorkerID, hashLeaseToken(claim.LeaseToken),
	).WillReturnRows(sqlmock.NewRows([]string{"state", "receipt_exists"}).AddRow(state, receipt))
}

func TestCompleteProcessAttemptRequiresCleanedSignedScope(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := completionClaim()
	claim.ResourceProfile = "transcode"
	now := time.Now().UTC()
	mock.ExpectBegin()
	expectCompletionRows(mock, claim, "PROCESSING", hashLeaseToken(claim.LeaseToken), now.Add(-30*time.Second), now.Add(time.Minute))
	expectProcessScopeState(mock, claim, "CLEANED", true)
	mock.ExpectQuery("INSERT INTO workflow_artifacts").WithArgs(
		sqlmock.AnyArg(), claim.JobID, claim.StageID, claim.AttemptID,
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
	).WillReturnRows(sqlmock.NewRows([]string{"id"}).AddRow("process-validation-artifact"))
	mock.ExpectExec("UPDATE workflow_stages").WithArgs(
		sqlmock.AnyArg(), sqlmock.AnyArg(), claim.StageID, claim.WorkflowID, int64(4),
	).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("UPDATE workflow_attempts").WithArgs(
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), claim.AttemptID,
		claim.StageID, claim.WorkerID, hashLeaseToken(claim.LeaseToken),
	).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("INSERT INTO workflow_events").WithArgs(
		sqlmock.AnyArg(), claim.JobID, claim.WorkflowID, claim.StageID, claim.AttemptID,
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
	).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectExec("INSERT INTO workflow_events").WithArgs(
		sqlmock.AnyArg(), claim.JobID, claim.WorkflowID, claim.StageID, claim.AttemptID,
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
	).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectCommit()

	err = (&PostgresStore{db: db}).CompleteProcessAttempt(context.Background(), ControlAttemptCompletion{
		Claim: claim, ValidationReport: json.RawMessage("{\"valid\":true,\"errors\":[]}"),
	})
	if err != nil {
		t.Fatalf("CompleteProcessAttempt: %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestCompleteProcessAttemptRejectsCleanupPendingScope(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := completionClaim()
	claim.ResourceProfile = "transcode"
	now := time.Now().UTC()
	mock.ExpectBegin()
	expectCompletionRows(mock, claim, "PROCESSING", hashLeaseToken(claim.LeaseToken), now.Add(-30*time.Second), now.Add(time.Minute))
	expectProcessScopeState(mock, claim, "CLEANUP_PENDING", false)
	mock.ExpectRollback()

	err = (&PostgresStore{db: db}).CompleteProcessAttempt(context.Background(), ControlAttemptCompletion{
		Claim: claim, ValidationReport: json.RawMessage("{\"valid\":true,\"errors\":[]}"),
	})
	if !errors.Is(err, ErrScopeReceiptRequired) {
		t.Fatalf("expected cleanup-pending scope to block completion, got %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestFailProcessAttemptPersistsCancellationAfterTermination(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := completionClaim()
	claim.ResourceProfile = "transcode"
	now := time.Now().UTC()
	mock.ExpectBegin()
	mock.ExpectQuery("SELECT status, version FROM workflow_stages").WithArgs(claim.StageID, claim.WorkflowID).
		WillReturnRows(sqlmock.NewRows([]string{"status", "version"}).AddRow("PROCESSING", int64(4)))
	mock.ExpectQuery("SELECT state, started_at, lease_token_hash, lease_expires_at").WithArgs(claim.AttemptID, claim.StageID).
		WillReturnRows(sqlmock.NewRows([]string{
			"state", "started_at", "lease_token_hash", "lease_expires_at", "lease_owner", "execution_ref", "resource_profile",
		}).AddRow("RUNNING", now.Add(-20*time.Second), hashLeaseToken(claim.LeaseToken), now.Add(time.Minute),
			claim.WorkerID, claim.ExecutionRef, claim.ResourceProfile))
	mock.ExpectQuery("SELECT state FROM workflow_jobs").WithArgs(claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state"}).AddRow("CANCEL_REQUESTED"))
	expectProcessScopeState(mock, claim, "CLEANED", true)
	mock.ExpectExec("UPDATE workflow_attempts").WithArgs(
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
		sqlmock.AnyArg(), claim.AttemptID, claim.StageID, claim.WorkerID, hashLeaseToken(claim.LeaseToken),
	).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("UPDATE workflow_stages").WithArgs(
		sqlmock.AnyArg(), sqlmock.AnyArg(), claim.StageID, claim.WorkflowID, int64(4), "PROCESSING",
	).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("INSERT INTO workflow_events").WithArgs(
		sqlmock.AnyArg(), claim.JobID, claim.WorkflowID, claim.StageID, claim.AttemptID,
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
	).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectCommit()

	err = (&PostgresStore{db: db}).FailProcessAttempt(context.Background(), ControlAttemptFailure{
		Claim: claim, Cancelled: true, ErrorCode: "cancelled",
	})
	if err != nil {
		t.Fatalf("FailProcessAttempt: %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestCompleteControlAttemptRejectsInvalidReportBeforeDatabaseAccess(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	err = (&PostgresStore{db: db}).CompleteControlAttempt(context.Background(), ControlAttemptCompletion{
		Claim:            completionClaim(),
		ValidationReport: json.RawMessage("{\"valid\":false,\"errors\":[\"bad input\"]}"),
	})
	if err == nil {
		t.Fatal("expected invalid validation report to be rejected")
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestCompleteControlAttemptRejectsStaleLease(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := completionClaim()
	now := time.Now().UTC()
	mock.ExpectBegin()
	expectCompletionRows(mock, claim, "PROCESSING", hashLeaseToken("old-token"), now.Add(-time.Minute), now.Add(time.Minute))
	mock.ExpectRollback()

	err = (&PostgresStore{db: db}).CompleteControlAttempt(context.Background(), ControlAttemptCompletion{
		Claim:            claim,
		ValidationReport: json.RawMessage("{\"valid\":true,\"errors\":[]}"),
	})
	if !errors.Is(err, ErrAttemptLeaseLost) {
		t.Fatalf("expected stale lease rejection, got %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestFailControlAttemptPersistsRetryableTransition(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := completionClaim()
	now := time.Now().UTC()
	mock.ExpectBegin()
	mock.ExpectQuery("SELECT status, version FROM workflow_stages").WithArgs(claim.StageID, claim.WorkflowID).
		WillReturnRows(sqlmock.NewRows([]string{"status", "version"}).AddRow("PROCESSING", int64(4)))
	mock.ExpectQuery("SELECT state, started_at, lease_token_hash, lease_expires_at").WithArgs(claim.AttemptID, claim.StageID).
		WillReturnRows(sqlmock.NewRows([]string{
			"state", "started_at", "lease_token_hash", "lease_expires_at", "lease_owner", "execution_ref", "resource_profile",
		}).AddRow("RUNNING", now.Add(-20*time.Second), hashLeaseToken(claim.LeaseToken), now.Add(time.Minute), claim.WorkerID, claim.ExecutionRef, claim.ResourceProfile))
	mock.ExpectQuery("SELECT state FROM workflow_jobs").WithArgs(claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state"}).AddRow("RUNNING"))
	mock.ExpectExec("UPDATE workflow_attempts").WithArgs(
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
		sqlmock.AnyArg(), claim.AttemptID, claim.StageID, claim.WorkerID, hashLeaseToken(claim.LeaseToken),
	).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("UPDATE workflow_stages").WithArgs(
		sqlmock.AnyArg(), sqlmock.AnyArg(), claim.StageID, claim.WorkflowID, int64(4), "PROCESSING",
	).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("INSERT INTO workflow_events").WithArgs(
		sqlmock.AnyArg(), claim.JobID, claim.WorkflowID, claim.StageID, claim.AttemptID,
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
	).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectCommit()

	err = (&PostgresStore{db: db}).FailControlAttempt(context.Background(), ControlAttemptFailure{
		Claim: claim, Retryable: true, ErrorCode: "ffmpeg transient failure",
		Metrics: json.RawMessage("{\"cpu_seconds\":0.5}"),
	})
	if err != nil {
		t.Fatalf("FailControlAttempt: %v", err)
	}
	if got := safeErrorCode("ffmpeg transient failure"); got != "FFMPEG_TRANSIENT_FAILURE" {
		t.Fatalf("unexpected normalized error code: %s", got)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestFailControlAttemptPersistsTerminalFailure(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := completionClaim()
	now := time.Now().UTC()
	mock.ExpectBegin()
	mock.ExpectQuery("SELECT status, version FROM workflow_stages").WithArgs(claim.StageID, claim.WorkflowID).
		WillReturnRows(sqlmock.NewRows([]string{"status", "version"}).AddRow("PROCESSING", int64(4)))
	mock.ExpectQuery("SELECT state, started_at, lease_token_hash, lease_expires_at").WithArgs(claim.AttemptID, claim.StageID).
		WillReturnRows(sqlmock.NewRows([]string{
			"state", "started_at", "lease_token_hash", "lease_expires_at", "lease_owner", "execution_ref", "resource_profile",
		}).AddRow("RUNNING", now.Add(-20*time.Second), hashLeaseToken(claim.LeaseToken), now.Add(time.Minute), claim.WorkerID, claim.ExecutionRef, claim.ResourceProfile))
	mock.ExpectQuery("SELECT state FROM workflow_jobs").WithArgs(claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state"}).AddRow("RUNNING"))
	mock.ExpectExec("UPDATE workflow_attempts").WithArgs(
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
		sqlmock.AnyArg(), claim.AttemptID, claim.StageID, claim.WorkerID, hashLeaseToken(claim.LeaseToken),
	).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("UPDATE workflow_stages").WithArgs(
		sqlmock.AnyArg(), sqlmock.AnyArg(), claim.StageID, claim.WorkflowID, int64(4), "PROCESSING",
	).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("INSERT INTO workflow_events").WithArgs(
		sqlmock.AnyArg(), claim.JobID, claim.WorkflowID, claim.StageID, claim.AttemptID,
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
	).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectCommit()

	err = (&PostgresStore{db: db}).FailControlAttempt(context.Background(), ControlAttemptFailure{
		Claim: claim, Retryable: false, ErrorCode: "worker crashed",
	})
	if err != nil {
		t.Fatalf("FailControlAttempt: %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestCompleteControlAttemptAcceptsMatchingArtifactReplay(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := completionClaim()
	now := time.Now().UTC()
	report := json.RawMessage("{\"valid\":true,\"errors\":[]}")
	canonical, _, err := canonicalJSONObject(report)
	if err != nil {
		t.Fatal(err)
	}
	mock.ExpectBegin()
	expectCompletionRows(mock, claim, "VALIDATED", hashLeaseToken(claim.LeaseToken), now.Add(-30*time.Second), now.Add(time.Minute))
	mock.ExpectQuery("SELECT id, checksum_sha256, metadata_json").WithArgs(claim.StageID, claim.AttemptID).
		WillReturnRows(sqlmock.NewRows([]string{"id", "checksum_sha256", "metadata_json"}).
			AddRow("artifact-1", sha256Hex(canonical), []byte(canonical)))
	mock.ExpectExec("UPDATE workflow_attempts").WithArgs(
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), claim.AttemptID,
		claim.StageID, claim.WorkerID, hashLeaseToken(claim.LeaseToken),
	).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectExec("INSERT INTO workflow_events").WithArgs(
		sqlmock.AnyArg(), claim.JobID, claim.WorkflowID, claim.StageID, claim.AttemptID,
		sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(), sqlmock.AnyArg(),
	).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectCommit()

	err = (&PostgresStore{db: db}).CompleteControlAttempt(context.Background(), ControlAttemptCompletion{
		Claim: claim, ValidationReport: report,
	})
	if err != nil {
		t.Fatalf("matching validation artifact replay: %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestCompleteControlAttemptRejectsConflictingArtifactReplay(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := completionClaim()
	now := time.Now().UTC()
	report := json.RawMessage("{\"valid\":true,\"errors\":[]}")
	mock.ExpectBegin()
	expectCompletionRows(mock, claim, "VALIDATED", hashLeaseToken(claim.LeaseToken), now.Add(-30*time.Second), now.Add(time.Minute))
	mock.ExpectQuery("SELECT id, checksum_sha256, metadata_json").WithArgs(claim.StageID, claim.AttemptID).
		WillReturnRows(sqlmock.NewRows([]string{"id", "checksum_sha256", "metadata_json"}).
			AddRow("artifact-1", "different-checksum", []byte(`{"valid":true,"errors":[]}`)))
	mock.ExpectRollback()

	err = (&PostgresStore{db: db}).CompleteControlAttempt(context.Background(), ControlAttemptCompletion{
		Claim: claim, ValidationReport: report,
	})
	if !errors.Is(err, ErrArtifactConflict) {
		t.Fatalf("expected immutable artifact conflict, got %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestCompleteControlAttemptRejectsSensitiveReportBeforeDatabaseAccess(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	err = (&PostgresStore{db: db}).CompleteControlAttempt(context.Background(), ControlAttemptCompletion{
		Claim:            completionClaim(),
		ValidationReport: json.RawMessage(`{"valid":true,"errors":[],"api_token":"secret"}`),
	})
	if err == nil {
		t.Fatal("expected sensitive validation report field to be rejected")
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestFailControlAttemptDoesNotOverwriteCancellation(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := completionClaim()
	now := time.Now().UTC()
	mock.ExpectBegin()
	mock.ExpectQuery("SELECT status, version FROM workflow_stages").WithArgs(claim.StageID, claim.WorkflowID).
		WillReturnRows(sqlmock.NewRows([]string{"status", "version"}).AddRow("PROCESSING", int64(4)))
	mock.ExpectQuery("SELECT state, started_at, lease_token_hash, lease_expires_at").WithArgs(claim.AttemptID, claim.StageID).
		WillReturnRows(sqlmock.NewRows([]string{
			"state", "started_at", "lease_token_hash", "lease_expires_at", "lease_owner", "execution_ref", "resource_profile",
		}).AddRow("RUNNING", now.Add(-20*time.Second), hashLeaseToken(claim.LeaseToken), now.Add(time.Minute), claim.WorkerID, claim.ExecutionRef, claim.ResourceProfile))
	mock.ExpectQuery("SELECT state FROM workflow_jobs").WithArgs(claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state"}).AddRow("CANCELLED"))
	mock.ExpectRollback()

	err = (&PostgresStore{db: db}).FailControlAttempt(context.Background(), ControlAttemptFailure{
		Claim: claim, Retryable: false, ErrorCode: "worker crashed",
	})
	if !errors.Is(err, ErrAttemptNotAdmitted) {
		t.Fatalf("expected cancellation to fence failure transition, got %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestFailControlAttemptDoesNotOverwriteValidatedStage(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := completionClaim()
	now := time.Now().UTC()
	mock.ExpectBegin()
	mock.ExpectQuery("SELECT status, version FROM workflow_stages").WithArgs(claim.StageID, claim.WorkflowID).
		WillReturnRows(sqlmock.NewRows([]string{"status", "version"}).AddRow("VALIDATED", int64(4)))
	mock.ExpectQuery("SELECT state, started_at, lease_token_hash, lease_expires_at").WithArgs(claim.AttemptID, claim.StageID).
		WillReturnRows(sqlmock.NewRows([]string{
			"state", "started_at", "lease_token_hash", "lease_expires_at", "lease_owner", "execution_ref", "resource_profile",
		}).AddRow("RUNNING", now.Add(-20*time.Second), hashLeaseToken(claim.LeaseToken), now.Add(time.Minute), claim.WorkerID, claim.ExecutionRef, claim.ResourceProfile))
	mock.ExpectQuery("SELECT state FROM workflow_jobs").WithArgs(claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state"}).AddRow("RUNNING"))
	mock.ExpectRollback()

	err = (&PostgresStore{db: db}).FailControlAttempt(context.Background(), ControlAttemptFailure{
		Claim: claim, Retryable: false, ErrorCode: "late activity failure",
	})
	if !errors.Is(err, ErrAttemptNotAdmitted) {
		t.Fatalf("expected validated Stage to reject a late failure, got %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}
