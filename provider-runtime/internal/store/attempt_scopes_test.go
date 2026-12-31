package store

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"database/sql"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/DATA-DOG/go-sqlmock"
	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/cgroup"
	temporalcontract "github.com/mojtaba-arvin/video-service/provider-runtime/internal/temporal"
)

func scopeTestClaim() AttemptClaim {
	return AttemptClaim{
		AttemptID: "attempt-1", JobID: "job-1", WorkflowID: "workflow-1",
		StageID: "stage-1", StageKey: "encode", WorkerID: "worker-test-1",
		ExecutionRef: "workflow/run/activity/1", ResourceProfile: "transcode",
		LeaseToken: "opaque-lease-token",
	}
}

func scopeTestClaimContract(claim AttemptClaim) cgroup.ScopeClaim {
	return claim.CgroupScopeClaim()
}

func scopeTestIdentity(t *testing.T, claim AttemptClaim) AttemptScopeIdentity {
	t.Helper()
	identity, err := AttemptScopeIdentityForClaim(claim, 11, 22, "boot-test-1")
	if err != nil {
		t.Fatal(err)
	}
	return identity
}

func scopeTestReceipt(t *testing.T, identity AttemptScopeIdentity) (cgroup.TerminationReceiptEnvelope, map[string]ed25519.PublicKey) {
	t.Helper()
	exitCode := 0
	payload := cgroup.TerminationReceiptPayload{
		SchemaVersion: 1, AttemptID: identity.AttemptID, JobID: identity.JobID,
		WorkflowID: identity.WorkflowID, StageID: identity.StageID,
		LeaseIdentitySHA256: identity.LeaseIdentitySHA256, WorkerID: identity.WorkerID,
		ScopeID: identity.ScopeID, ScopeDevice: identity.Device, ScopeInode: identity.Inode,
		BootID: identity.BootID, MonotonicNS: 123456789,
		ObservedAt: time.Now().UTC().Format(time.RFC3339Nano),
		Outcome:    "NATURAL_EXIT", ProcessExitCodes: []*int{&exitCode},
	}
	privateKey := ed25519.NewKeyFromSeed(bytes.Repeat([]byte{7}, ed25519.SeedSize))
	envelope, err := cgroup.SignTerminationReceipt(payload, "worker-key-test", privateKey)
	if err != nil {
		t.Fatal(err)
	}
	return envelope, map[string]ed25519.PublicKey{
		"worker-key-test": privateKey.Public().(ed25519.PublicKey),
	}
}

func TestAttemptScopeIdentityForClaimBindsHashedLeaseAndInode(t *testing.T) {
	claim := scopeTestClaim()
	identity := scopeTestIdentity(t, claim)
	if identity.ScopeID != "attempt-"+claim.AttemptID || identity.Device != 11 || identity.Inode != 22 {
		t.Fatalf("scope identity mismatch: %#v", identity)
	}
	if identity.LeaseIdentitySHA256 == claim.LeaseToken || len(identity.LeaseIdentitySHA256) != 64 {
		t.Fatalf("scope identity must contain only the hashed lease identity: %#v", identity)
	}
	if _, err := AttemptScopeIdentityForClaim(AttemptClaim{AttemptID: claim.AttemptID}, 1, 2, "boot"); !errors.Is(err, cgroup.ErrInvalidScopeIdentity) {
		t.Fatalf("expected empty lease rejection, got %v", err)
	}
}

func TestRegisterAttemptScopePersistsBeforeProcessAdmission(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := scopeTestClaim()
	identity := scopeTestIdentity(t, claim)
	expires := time.Now().UTC().Add(time.Minute)

	mock.ExpectBegin()
	mock.ExpectQuery("SELECT status, job_id FROM workflow_stages").WithArgs(claim.StageID, claim.WorkflowID).
		WillReturnRows(sqlmock.NewRows([]string{"status", "job_id"}).AddRow("PROCESSING", claim.JobID))
	mock.ExpectQuery("SELECT state, resource_profile, execution_backend, lease_token_hash, lease_expires_at, lease_owner").WithArgs(claim.AttemptID, claim.StageID).
		WillReturnRows(sqlmock.NewRows([]string{"state", "resource_profile", "execution_backend", "lease_token_hash", "lease_expires_at", "lease_owner"}).
			AddRow("RUNNING", claim.ResourceProfile, temporalcontract.ExecutionBackend, identity.LeaseIdentitySHA256, expires, claim.WorkerID))
	mock.ExpectQuery("SELECT state, execution_backend, dispatch_enabled FROM workflow_workflows").WithArgs(claim.WorkflowID, claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state", "execution_backend", "dispatch_enabled"}).
			AddRow("RUNNING", temporalcontract.ExecutionBackend, true))
	mock.ExpectQuery("SELECT state, workflow_id FROM workflow_jobs").WithArgs(claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state", "workflow_id"}).AddRow("RUNNING", claim.WorkflowID))
	mock.ExpectExec("INSERT INTO workflow_attempt_scope_ownership").WithArgs(
		sqlmock.AnyArg(), identity.AttemptID, identity.StageID, identity.WorkflowID, identity.JobID,
		identity.WorkerID, identity.LeaseIdentitySHA256, identity.ScopeID, identity.Device,
		identity.Inode, identity.BootID, sqlmock.AnyArg(),
	).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectCommit()

	if err := (&PostgresStore{db: db}).RegisterAttemptScope(context.Background(), scopeTestClaimContract(claim), identity); err != nil {
		t.Fatalf("register Attempt scope: %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestRegisterAttemptScopeRejectsStaleLeaseAndControlProfile(t *testing.T) {
	claim := scopeTestClaim()
	identity := scopeTestIdentity(t, claim)
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	mock.ExpectBegin()
	mock.ExpectQuery("SELECT status, job_id FROM workflow_stages").WithArgs(claim.StageID, claim.WorkflowID).
		WillReturnRows(sqlmock.NewRows([]string{"status", "job_id"}).AddRow("PROCESSING", claim.JobID))
	mock.ExpectQuery("SELECT state, resource_profile, execution_backend, lease_token_hash, lease_expires_at, lease_owner").WithArgs(claim.AttemptID, claim.StageID).
		WillReturnRows(sqlmock.NewRows([]string{"state", "resource_profile", "execution_backend", "lease_token_hash", "lease_expires_at", "lease_owner"}).
			AddRow("RUNNING", claim.ResourceProfile, temporalcontract.ExecutionBackend, identity.LeaseIdentitySHA256, time.Now().UTC().Add(75*time.Millisecond), claim.WorkerID))
	mock.ExpectQuery("SELECT state, execution_backend, dispatch_enabled FROM workflow_workflows").WithArgs(claim.WorkflowID, claim.JobID).
		WillReturnRows(sqlmock.NewRows([]string{"state", "execution_backend", "dispatch_enabled"}).
			AddRow("RUNNING", temporalcontract.ExecutionBackend, true))
	mock.ExpectQuery("SELECT state, workflow_id FROM workflow_jobs").WithArgs(claim.JobID).
		WillDelayFor(150 * time.Millisecond).
		WillReturnRows(sqlmock.NewRows([]string{"state", "workflow_id"}).AddRow("RUNNING", claim.WorkflowID))
	mock.ExpectRollback()
	if err := (&PostgresStore{db: db}).RegisterAttemptScope(context.Background(), claim.CgroupScopeClaim(), identity); !errors.Is(err, ErrAttemptLeaseLost) {
		t.Fatalf("expected stale lease rejection, got %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}

	claim.ResourceProfile = "control"
	if err := (&PostgresStore{db: db}).RegisterAttemptScope(context.Background(), claim.CgroupScopeClaim(), identity); !errors.Is(err, ErrCgroupAdmissionRequired) {
		t.Fatalf("expected control-profile rejection, got %v", err)
	}
}

func TestPersistAttemptTerminationReceiptVerifiesAndStoresAtomically(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := scopeTestClaim()
	identity := scopeTestIdentity(t, claim)
	envelope, publicKeys := scopeTestReceipt(t, identity)
	observedAt, err := time.Parse(time.RFC3339Nano, envelope.Payload.ObservedAt)
	if err != nil {
		t.Fatal(err)
	}
	payloadJSON, _ := json.Marshal(envelope.Payload)
	exitCodesJSON, _ := json.Marshal(envelope.Payload.ProcessExitCodes)
	verified, err := cgroup.VerifyTerminationReceipt(envelope, publicKeys)
	if err != nil {
		t.Fatal(err)
	}

	mock.ExpectBegin()
	mock.ExpectQuery("SELECT attempt_id, stage_id, workflow_id, job_id, worker_id").WithArgs(identity.AttemptID).
		WillReturnRows(sqlmock.NewRows([]string{
			"attempt_id", "stage_id", "workflow_id", "job_id", "worker_id",
			"lease_identity_sha256", "scope_id", "scope_device", "scope_inode", "boot_id", "state",
		}).AddRow(identity.AttemptID, identity.StageID, identity.WorkflowID, identity.JobID,
			identity.WorkerID, identity.LeaseIdentitySHA256, identity.ScopeID, identity.Device,
			identity.Inode, identity.BootID, "TERMINATION_PENDING"))
	mock.ExpectExec("INSERT INTO workflow_attempt_termination_receipts").WithArgs(
		sqlmock.AnyArg(), identity.AttemptID, identity.StageID, identity.WorkflowID, identity.JobID,
		identity.LeaseIdentitySHA256, identity.WorkerID, identity.ScopeID, identity.Device,
		identity.Inode, identity.BootID, envelope.Payload.MonotonicNS, observedAt,
		envelope.Payload.Outcome, exitCodesJSON, verified.KeyID, verified.SignatureSHA256,
		verified.ReceiptSHA256, payloadJSON, sqlmock.AnyArg(),
	).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectExec("UPDATE workflow_attempt_scope_ownership").WithArgs(
		sqlmock.AnyArg(), identity.AttemptID, identity.WorkerID, identity.LeaseIdentitySHA256,
		identity.ScopeID, identity.Device, identity.Inode, identity.BootID,
	).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectCommit()

	got, err := (&PostgresStore{db: db}).PersistAttemptTerminationReceipt(context.Background(), envelope, publicKeys)
	if err != nil {
		t.Fatalf("persist termination receipt: %v", err)
	}
	if got.ReceiptSHA256 != verified.ReceiptSHA256 || len(got.ReceiptSHA256) != 64 {
		t.Fatalf("receipt hash mismatch: %#v", got)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestPersistAttemptTerminationReceiptRecoversCleanupPendingWithoutReceipt(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := scopeTestClaim()
	identity := scopeTestIdentity(t, claim)
	envelope, publicKeys := scopeTestReceipt(t, identity)
	observedAt, err := time.Parse(time.RFC3339Nano, envelope.Payload.ObservedAt)
	if err != nil {
		t.Fatal(err)
	}
	payloadJSON, err := json.Marshal(envelope.Payload)
	if err != nil {
		t.Fatal(err)
	}
	exitCodesJSON, err := json.Marshal(envelope.Payload.ProcessExitCodes)
	if err != nil {
		t.Fatal(err)
	}
	verified, err := cgroup.VerifyTerminationReceipt(envelope, publicKeys)
	if err != nil {
		t.Fatal(err)
	}

	mock.ExpectBegin()
	mock.ExpectQuery("SELECT attempt_id, stage_id, workflow_id, job_id, worker_id").WithArgs(identity.AttemptID).
		WillReturnRows(sqlmock.NewRows([]string{
			"attempt_id", "stage_id", "workflow_id", "job_id", "worker_id",
			"lease_identity_sha256", "scope_id", "scope_device", "scope_inode", "boot_id", "state",
		}).AddRow(identity.AttemptID, identity.StageID, identity.WorkflowID, identity.JobID,
			identity.WorkerID, identity.LeaseIdentitySHA256, identity.ScopeID, identity.Device,
			identity.Inode, identity.BootID, "CLEANUP_PENDING"))
	mock.ExpectQuery("SELECT receipt_sha256 FROM workflow_attempt_termination_receipts").WithArgs(identity.AttemptID).
		WillReturnError(sql.ErrNoRows)
	mock.ExpectExec("INSERT INTO workflow_attempt_termination_receipts").WithArgs(
		sqlmock.AnyArg(), identity.AttemptID, identity.StageID, identity.WorkflowID, identity.JobID,
		identity.LeaseIdentitySHA256, identity.WorkerID, identity.ScopeID, identity.Device,
		identity.Inode, identity.BootID, envelope.Payload.MonotonicNS, observedAt,
		envelope.Payload.Outcome, exitCodesJSON, verified.KeyID, verified.SignatureSHA256,
		verified.ReceiptSHA256, payloadJSON, sqlmock.AnyArg(),
	).WillReturnResult(sqlmock.NewResult(1, 1))
	mock.ExpectExec("UPDATE workflow_attempt_scope_ownership").WithArgs(
		sqlmock.AnyArg(), identity.AttemptID, identity.WorkerID, identity.LeaseIdentitySHA256,
		identity.ScopeID, identity.Device, identity.Inode, identity.BootID,
	).WillReturnResult(sqlmock.NewResult(0, 1))
	mock.ExpectCommit()

	got, err := (&PostgresStore{db: db}).PersistAttemptTerminationReceipt(context.Background(), envelope, publicKeys)
	if err != nil {
		t.Fatalf("persist first receipt from cleanup-pending state: %v", err)
	}
	if got.ReceiptSHA256 != verified.ReceiptSHA256 {
		t.Fatalf("recovered receipt hash mismatch: got=%s want=%s", got.ReceiptSHA256, verified.ReceiptSHA256)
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
	claim := scopeTestClaim()
	identity := scopeTestIdentity(t, claim)
	envelope, _ := scopeTestReceipt(t, identity)
	_, err = (&PostgresStore{db: db}).PersistAttemptTerminationReceipt(context.Background(), envelope, nil)
	if !errors.Is(err, cgroup.ErrUntrustedReceiptKey) {
		t.Fatalf("expected untrusted receipt key rejection, got %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestMarkAttemptScopeCleanupRequiresPersistedReceipt(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	claim := scopeTestClaim()
	identity := scopeTestIdentity(t, claim)
	mock.ExpectExec("UPDATE workflow_attempt_scope_ownership").WithArgs(
		sqlmock.AnyArg(), identity.AttemptID, identity.WorkerID, identity.LeaseIdentitySHA256,
		identity.ScopeID, identity.Device, identity.Inode, identity.BootID,
	).WillReturnResult(sqlmock.NewResult(0, 0))
	mock.ExpectQuery("SELECT attempt_id, stage_id, workflow_id, job_id, worker_id").WithArgs(identity.AttemptID).
		WillReturnRows(sqlmock.NewRows([]string{
			"attempt_id", "stage_id", "workflow_id", "job_id", "worker_id",
			"lease_identity_sha256", "scope_id", "scope_device", "scope_inode", "boot_id", "state",
		}).AddRow(identity.AttemptID, identity.StageID, identity.WorkflowID, identity.JobID,
			identity.WorkerID, identity.LeaseIdentitySHA256, identity.ScopeID, identity.Device,
			identity.Inode, identity.BootID, "REGISTERED"))
	if err := (&PostgresStore{db: db}).MarkAttemptScopeCleanupComplete(context.Background(), identity); !errors.Is(err, ErrScopeReceiptRequired) {
		t.Fatalf("expected receipt requirement, got %v", err)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestAttemptScopeIdentityRejectsMalformedWorkerAndLeaseHash(t *testing.T) {
	claim := scopeTestClaim()
	identity := scopeTestIdentity(t, claim)
	identity.WorkerID = "worker\nforged"
	if !errors.Is(validateAttemptScopeIdentity(identity), cgroup.ErrInvalidScopeIdentity) {
		t.Fatal("expected unsafe worker ID rejection")
	}
	identity = scopeTestIdentity(t, claim)
	identity.LeaseIdentitySHA256 = strings.Repeat("A", 64)
	if !errors.Is(validateAttemptScopeIdentity(identity), cgroup.ErrInvalidScopeIdentity) {
		t.Fatal("expected non-canonical lease hash rejection")
	}
}
