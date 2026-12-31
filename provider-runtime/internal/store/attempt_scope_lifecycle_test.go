package store

import (
	"context"
	"crypto/ed25519"
	"database/sql"
	"errors"
	"testing"
	"time"

	"github.com/DATA-DOG/go-sqlmock"
	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/cgroup"
	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/temporal"
)

func processScopeClaim() (cgroup.ScopeClaim, cgroup.AttemptScopeIdentity) {
	claim := cgroup.ScopeClaim{
		AttemptID: "attempt-1", JobID: "job-1", WorkflowID: "workflow-1",
		StageID: "stage-1", WorkerID: "worker-1",
		ResourceProfile: "transcode", LeaseToken: "opaque-process-lease",
	}
	identity, _ := cgroup.AttemptScopeIdentityForClaim(claim, 1, 2, "boot-id")
	return claim, identity
}

func TestRegisterAttemptScopePersistsLeaseBoundIdentityBeforeAdmission(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	store := &PostgresStore{db: db}
	claim, identity := processScopeClaim()
	expiry := time.Now().UTC().Add(time.Minute)

	mock.ExpectBegin()
	mock.ExpectQuery("SELECT status FROM workflow_stages").WithArgs(identity.StageID, identity.WorkflowID).
		WillReturnRows(sqlmock.NewRows([]string{"status"}).AddRow("PROCESSING"))
	mock.ExpectQuery("SELECT state, execution_backend, resource_profile").WithArgs(identity.AttemptID, identity.StageID).
		WillReturnRows(sqlmock.NewRows([]string{
			"state", "execution_backend", "resource_profile", "lease_owner", "lease_token_hash", "lease_expires_at",
		}).AddRow("RUNNING", temporal.ExecutionBackend, claim.ResourceProfile, claim.WorkerID, hashLeaseToken(claim.LeaseToken), expiry))
	mock.ExpectQuery("SELECT state, execution_backend, dispatch_enabled").WithArgs(identity.WorkflowID, identity.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state", "execution_backend", "dispatch_enabled"}).
			AddRow("RUNNING", temporal.ExecutionBackend, true))
	mock.ExpectQuery("SELECT state FROM workflow_jobs").WithArgs(identity.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state"}).AddRow("RUNNING"))
	mock.ExpectExec("INSERT INTO workflow_attempt_scope_ownership").WithArgs(
		sqlmock.AnyArg(), identity.AttemptID, identity.StageID, identity.WorkflowID,
		identity.JobID, identity.WorkerID, identity.LeaseIdentitySHA256, identity.ScopeID,
		identity.Device, identity.Inode, identity.BootID, sqlmock.AnyArg(),
	).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectCommit()

	if err := store.RegisterAttemptScope(context.Background(), claim, identity); err != nil {
		t.Fatalf("RegisterAttemptScope: %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestRegisterAttemptScopeRejectsControlProfileBeforeDatabaseAccess(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim, identity := processScopeClaim()
	claim.ResourceProfile = "control"

	err = (&PostgresStore{db: db}).RegisterAttemptScope(context.Background(), claim, identity)
	if !errors.Is(err, ErrCgroupAdmissionRequired) {
		t.Fatalf("expected control profile to remain outside cgroup admission, got %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestPersistAttemptTerminationReceiptVerifiesAndAppendsOnce(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	store := &PostgresStore{db: db}
	claim, identity := processScopeClaim()
	publicKey, privateKey, err := ed25519.GenerateKey(nil)
	if err != nil {
		t.Fatal(err)
	}
	exitCode := 137
	payload := cgroup.TerminationReceiptPayload{
		SchemaVersion: 1, AttemptID: identity.AttemptID, JobID: identity.JobID,
		WorkflowID: identity.WorkflowID, StageID: identity.StageID,
		LeaseIdentitySHA256: identity.LeaseIdentitySHA256, WorkerID: identity.WorkerID,
		ScopeID: identity.ScopeID, ScopeDevice: identity.Device, ScopeInode: identity.Inode,
		BootID: identity.BootID, MonotonicNS: 100,
		ObservedAt: time.Now().UTC().Format(time.RFC3339Nano),
		Outcome:    "CGROUP_KILL", ProcessExitCodes: []*int{&exitCode},
	}
	envelope, err := cgroup.SignTerminationReceipt(payload, "worker-key", privateKey)
	if err != nil {
		t.Fatal(err)
	}
	mock.ExpectBegin()
	mock.ExpectQuery("SELECT state FROM workflow_attempt_scope_ownership").WithArgs(
		identity.AttemptID, identity.StageID, identity.WorkflowID, identity.JobID,
		identity.WorkerID, identity.LeaseIdentitySHA256, identity.ScopeID,
		identity.Device, identity.Inode, identity.BootID,
	).WillReturnRows(sqlmock.NewRows([]string{"state"}).AddRow("TERMINATION_PENDING"))
	mock.ExpectQuery("SELECT receipt_sha256 FROM workflow_attempt_termination_receipts").
		WithArgs(identity.AttemptID).WillReturnError(sql.ErrNoRows)
	mock.ExpectExec("INSERT INTO workflow_attempt_termination_receipts").WithArgs(
		sqlmock.AnyArg(), identity.AttemptID, identity.StageID, identity.WorkflowID, identity.JobID,
		identity.LeaseIdentitySHA256, identity.WorkerID, identity.ScopeID, identity.Device,
		identity.Inode, identity.BootID, payload.MonotonicNS, sqlmock.AnyArg(),
		payload.Outcome, sqlmock.AnyArg(), "worker-key", sqlmock.AnyArg(), sqlmock.AnyArg(),
		sqlmock.AnyArg(), sqlmock.AnyArg(),
	).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectExec("UPDATE workflow_attempt_scope_ownership").WithArgs(sqlmock.AnyArg(), identity.AttemptID).
		WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectCommit()

	verified, err := store.PersistAttemptTerminationReceipt(context.Background(), envelope,
		map[string]ed25519.PublicKey{"worker-key": publicKey})
	if err != nil {
		t.Fatalf("PersistAttemptTerminationReceipt: %v", err)
	}
	if verified.Payload.AttemptID != claim.AttemptID || verified.ReceiptSHA256 == "" {
		t.Fatalf("unexpected verified receipt: %#v", verified)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestPersistAttemptTerminationReceiptRejectsUntrustedKeyBeforeDatabaseAccess(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	_, identity := processScopeClaim()
	_, privateKey, err := ed25519.GenerateKey(nil)
	if err != nil {
		t.Fatal(err)
	}
	payload := cgroup.TerminationReceiptPayload{
		SchemaVersion: 1, AttemptID: identity.AttemptID, JobID: identity.JobID,
		WorkflowID: identity.WorkflowID, StageID: identity.StageID,
		LeaseIdentitySHA256: identity.LeaseIdentitySHA256, WorkerID: identity.WorkerID,
		ScopeID: identity.ScopeID, ScopeDevice: identity.Device, ScopeInode: identity.Inode,
		BootID: identity.BootID, MonotonicNS: 100,
		ObservedAt: time.Now().UTC().Format(time.RFC3339Nano),
		Outcome:    "CGROUP_KILL", ProcessExitCodes: []*int{},
	}
	envelope, err := cgroup.SignTerminationReceipt(payload, "worker-key", privateKey)
	if err != nil {
		t.Fatal(err)
	}
	_, err = (&PostgresStore{db: db}).PersistAttemptTerminationReceipt(context.Background(), envelope, nil)
	if !errors.Is(err, cgroup.ErrUntrustedReceiptKey) {
		t.Fatalf("expected untrusted receipt key to fail closed, got %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestAttemptScopeLifecycleTransitionsAreIdentityBound(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	store := &PostgresStore{db: db}
	_, identity := processScopeClaim()

	mock.ExpectExec("UPDATE workflow_attempt_scope_ownership").WithArgs(
		"TERMINATION_PENDING", sqlmock.AnyArg(), "", identity.AttemptID, identity.StageID,
		identity.WorkflowID, identity.JobID, identity.WorkerID, identity.LeaseIdentitySHA256,
		identity.ScopeID, identity.Device, identity.Inode, identity.BootID,
	).WillReturnResult(sqlmock.NewResult(0, 1))
	if err := store.MarkAttemptScopeTerminationPending(context.Background(), identity); err != nil {
		t.Fatalf("MarkAttemptScopeTerminationPending: %v", err)
	}

	mock.ExpectExec("UPDATE workflow_attempt_scope_ownership").WithArgs(
		"CLEANUP_PENDING", sqlmock.AnyArg(), "receipt_write_failed", identity.AttemptID,
		identity.StageID, identity.WorkflowID, identity.JobID, identity.WorkerID,
		identity.LeaseIdentitySHA256, identity.ScopeID, identity.Device, identity.Inode, identity.BootID,
	).WillReturnResult(sqlmock.NewResult(0, 1))
	if err := store.MarkAttemptScopeCleanupPending(context.Background(), identity, "receipt_write_failed"); err != nil {
		t.Fatalf("MarkAttemptScopeCleanupPending: %v", err)
	}

	mock.ExpectExec("UPDATE workflow_attempt_scope_ownership AS scope").WithArgs(
		sqlmock.AnyArg(), identity.AttemptID, identity.StageID, identity.WorkflowID,
		identity.JobID, identity.WorkerID, identity.LeaseIdentitySHA256, identity.ScopeID,
		identity.Device, identity.Inode, identity.BootID,
	).WillReturnResult(sqlmock.NewResult(0, 1))
	if err := store.MarkAttemptScopeCleanupComplete(context.Background(), identity); err != nil {
		t.Fatalf("MarkAttemptScopeCleanupComplete: %v", err)
	}

	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestMarkAttemptScopeMissingDoesNotRequireTerminationReceipt(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	store := &PostgresStore{db: db}
	_, identity := processScopeClaim()

	mock.ExpectExec("UPDATE workflow_attempt_scope_ownership AS scope").WithArgs(
		sqlmock.AnyArg(), identity.AttemptID, identity.StageID, identity.WorkflowID,
		identity.JobID, identity.WorkerID, identity.LeaseIdentitySHA256, identity.ScopeID,
		identity.Device, identity.Inode, identity.BootID,
	).WillReturnResult(sqlmock.NewResult(0, 1))
	if err := store.MarkAttemptScopeMissing(context.Background(), identity); err != nil {
		t.Fatalf("MarkAttemptScopeMissing: %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}
