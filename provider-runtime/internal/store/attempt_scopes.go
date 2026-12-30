package store

import (
	"context"
	"crypto/ed25519"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"

	"github.com/google/uuid"

	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/cgroup"
)

var (
	scopeLeaseHashPattern = regexp.MustCompile(`^[0-9a-f]{64}package store

import (
	"context"
	"crypto/ed25519"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"

	"github.com/google/uuid"

	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/cgroup"
)

)
	scopeWorkerIDPattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:-]{0,254}package store

import (
	"context"
	"crypto/ed25519"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"

	"github.com/google/uuid"

	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/cgroup"
)

)
	scopeErrorCodePattern = regexp.MustCompile(`^[a-z][a-z0-9_]{0,127}package store

import (
	"context"
	"crypto/ed25519"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"

	"github.com/google/uuid"

	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/cgroup"
)

)
	ErrScopeOwnershipConflict = errors.New("Attempt cgroup scope ownership conflicts with durable state")
	ErrTerminationReceiptConflict = errors.New("Attempt termination receipt conflicts with durable state")
	ErrScopeReceiptRequired = errors.New("a verified termination receipt is required before cgroup cleanup")
)

type AttemptScopeIdentity struct {
	AttemptID string
	StageID string
	WorkflowID string
	JobID string
	WorkerID string
	LeaseIdentitySHA256 string
	ScopeID string
	Device int64
	Inode int64
	BootID string
}

func AttemptScopeIdentityForClaim(claim AttemptClaim, device, inode int64, bootID string) (AttemptScopeIdentity, error) {
	if strings.TrimSpace(claim.LeaseToken) == "" {
		return AttemptScopeIdentity{}, ErrAttemptLeaseLost
	}
	identity := AttemptScopeIdentity{
		AttemptID: claim.AttemptID, StageID: claim.StageID, WorkflowID: claim.WorkflowID,
		JobID: claim.JobID, WorkerID: claim.WorkerID, LeaseIdentitySHA256: hashLeaseToken(claim.LeaseToken),
		ScopeID: "attempt-" + claim.AttemptID, Device: device, Inode: inode, BootID: bootID,
	}
	if err := validateAttemptScopeIdentity(identity); err != nil {
		return AttemptScopeIdentity{}, err
	}
	return identity, nil
}

func validateAttemptScopeIdentity(identity AttemptScopeIdentity) error {
	if strings.TrimSpace(identity.AttemptID) == "" || strings.TrimSpace(identity.StageID) == "" ||
		strings.TrimSpace(identity.WorkflowID) == "" || strings.TrimSpace(identity.JobID) == "" ||
		!scopeWorkerIDPattern.MatchString(identity.WorkerID) || strings.TrimSpace(identity.BootID) == "" ||
		identity.ScopeID != "attempt-"+identity.AttemptID ||
		!scopeLeaseHashPattern.MatchString(identity.LeaseIdentitySHA256) || identity.Device <= 0 || identity.Inode <= 0 {
		return ErrScopeOwnershipConflict
	}
	return nil
}

func sameAttemptScopeIdentity(left, right AttemptScopeIdentity) bool {
	return left.AttemptID == right.AttemptID && left.StageID == right.StageID &&
		left.WorkflowID == right.WorkflowID && left.JobID == right.JobID &&
		left.WorkerID == right.WorkerID && left.LeaseIdentitySHA256 == right.LeaseIdentitySHA256 &&
		left.ScopeID == right.ScopeID && left.Device == right.Device &&
		left.Inode == right.Inode && left.BootID == right.BootID
}

// RegisterAttemptScope persists ownership before the child process is admitted.
// It uses the same Stage -> Attempt -> Job lock order as the Attempt state adapter.
func (s *PostgresStore) RegisterAttemptScope(ctx context.Context, claim AttemptClaim, identity AttemptScopeIdentity) error {
	if s == nil || s.db == nil {
		return errors.New("PostgreSQL store is required")
	}
	if claim.ResourceProfile == "" || claim.ResourceProfile == "control" {
		return ErrCgroupAdmissionRequired
	}
	if err := validateAttemptScopeIdentity(identity); err != nil {
		return err
	}
	if identity.AttemptID != claim.AttemptID || identity.StageID != claim.StageID ||
		identity.WorkflowID != claim.WorkflowID || identity.JobID != claim.JobID ||
		identity.WorkerID != claim.WorkerID || identity.LeaseIdentitySHA256 != hashLeaseToken(claim.LeaseToken) {
		return ErrScopeOwnershipConflict
	}
	now := time.Now().UTC()
	tx, err := s.db.BeginTx(ctx, &sql.TxOptions{Isolation: sql.LevelReadCommitted})
	if err != nil {
		return fmt.Errorf("begin Attempt scope registration: %w", err)
	}
	defer tx.Rollback()

	var stageState string
	if err := tx.QueryRowContext(ctx, `
		SELECT status FROM workflow_stages WHERE id = $1 AND workflow_id = $2 FOR UPDATE
	`, claim.StageID, claim.WorkflowID).Scan(&stageState); err != nil {
		if errors.Is(err, sql.ErrNoRows) { return ErrAttemptNotAdmitted }
		return fmt.Errorf("lock Attempt Stage for scope registration: %w", err)
	}
	if stageState != "PROCESSING" { return ErrAttemptNotAdmitted }

	var attemptState, leaseHash, leaseOwner string
	var leaseExpiresAt time.Time
	if err := tx.QueryRowContext(ctx, `
		SELECT state, lease_token_hash, lease_expires_at, lease_owner
		FROM workflow_attempts WHERE id = $1 AND stage_id = $2 FOR UPDATE
	`, claim.AttemptID, claim.StageID).Scan(&attemptState, &leaseHash, &leaseExpiresAt, &leaseOwner); err != nil {
		if errors.Is(err, sql.ErrNoRows) { return ErrAttemptNotAdmitted }
		return fmt.Errorf("lock Attempt for scope registration: %w", err)
	}
	if attemptState != "RUNNING" || leaseHash != identity.LeaseIdentitySHA256 ||
		leaseOwner != identity.WorkerID || !leaseExpiresAt.After(now) {
		return ErrAttemptLeaseLost
	}

	var jobState string
	if err := tx.QueryRowContext(ctx, `
		SELECT state FROM workflow_jobs WHERE id = $1 FOR UPDATE
	`, claim.JobID).Scan(&jobState); err != nil {
		if errors.Is(err, sql.ErrNoRows) { return ErrAttemptNotAdmitted }
		return fmt.Errorf("lock Job for scope registration: %w", err)
	}
	if jobState != "RUNNING" { return ErrAttemptNotAdmitted }

	result, err := tx.ExecContext(ctx, `
		INSERT INTO workflow_attempt_scope_ownership (
			id, attempt_id, stage_id, workflow_id, job_id, worker_id,
			lease_identity_sha256, scope_id, scope_device, scope_inode, boot_id,
			state, registered_at, updated_at
		) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, 'REGISTERED', $12, $12)
		ON CONFLICT (attempt_id) DO NOTHING
	`, uuid.NewString(), identity.AttemptID, identity.StageID, identity.WorkflowID,
		identity.JobID, identity.WorkerID, identity.LeaseIdentitySHA256, identity.ScopeID,
		identity.Device, identity.Inode, identity.BootID, now)
	if err != nil { return fmt.Errorf("insert Attempt scope ownership: %w", err) }
	inserted, err := result.RowsAffected()
	if err != nil { return fmt.Errorf("read Attempt scope registration result: %w", err) }
	if inserted == 0 {
		existing, state, err := readAttemptScopeIdentity(ctx, tx, identity.AttemptID)
		if err != nil { return err }
		if !sameAttemptScopeIdentity(existing, identity) ||
			(state != "REGISTERED" && state != "TERMINATION_PENDING" &&
				state != "RECEIPT_PERSISTED" && state != "CLEANUP_PENDING") {
			return ErrScopeOwnershipConflict
		}
	}
	if err := tx.Commit(); err != nil { return fmt.Errorf("commit Attempt scope registration: %w", err) }
	return nil
}

func (s *PostgresStore) MarkAttemptScopeTerminationPending(ctx context.Context, identity AttemptScopeIdentity) error {
	return s.updateAttemptScopeState(ctx, identity, "REGISTERED", "TERMINATION_PENDING", "")
}

func (s *PostgresStore) PersistAttemptTerminationReceipt(ctx context.Context, envelope cgroup.TerminationReceiptEnvelope, publicKeys map[string]ed25519.PublicKey) (cgroup.VerifiedTerminationReceipt, error) {
	var empty cgroup.VerifiedTerminationReceipt
	if s == nil || s.db == nil { return empty, errors.New("PostgreSQL store is required") }
	verified, err := cgroup.VerifyTerminationReceipt(envelope, publicKeys)
	if err != nil { return empty, fmt.Errorf("verify Attempt termination receipt: %w", err) }
	payload := verified.Payload
	identity := AttemptScopeIdentity{
		AttemptID: payload.AttemptID, StageID: payload.StageID, WorkflowID: payload.WorkflowID,
		JobID: payload.JobID, WorkerID: payload.WorkerID, LeaseIdentitySHA256: payload.LeaseIdentitySHA256,
		ScopeID: payload.ScopeID, Device: payload.ScopeDevice, Inode: payload.ScopeInode, BootID: payload.BootID,
	}
	if err := validateAttemptScopeIdentity(identity); err != nil { return empty, err }
	observedAt, err := time.Parse(time.RFC3339Nano, payload.ObservedAt)
	if err != nil { return empty, fmt.Errorf("parse termination receipt timestamp: %w", err) }
	payloadJSON, err := json.Marshal(payload)
	if err != nil { return empty, fmt.Errorf("encode termination receipt payload: %w", err) }
	exitCodesJSON, err := json.Marshal(payload.ProcessExitCodes)
	if err != nil { return empty, fmt.Errorf("encode termination receipt exit codes: %w", err) }

	now := time.Now().UTC()
	tx, err := s.db.BeginTx(ctx, &sql.TxOptions{Isolation: sql.LevelReadCommitted})
	if err != nil { return empty, fmt.Errorf("begin termination receipt transaction: %w", err) }
	defer tx.Rollback()

	existing, state, err := readAttemptScopeIdentity(ctx, tx, identity.AttemptID)
	if err != nil { return empty, err }
	if !sameAttemptScopeIdentity(existing, identity) { return empty, ErrScopeOwnershipConflict }
	if state == "RECEIPT_PERSISTED" || state == "CLEANUP_PENDING" || state == "CLEANED" {
		var storedHash string
		err := tx.QueryRowContext(ctx, `
			SELECT receipt_sha256 FROM workflow_attempt_termination_receipts WHERE attempt_id = $1
		`, identity.AttemptID).Scan(&storedHash)
		if err != nil || storedHash != verified.ReceiptSHA256 { return empty, ErrTerminationReceiptConflict }
		if err := tx.Commit(); err != nil { return empty, fmt.Errorf("commit idempotent receipt read: %w", err) }
		return verified, nil
	}
	if state != "TERMINATION_PENDING" { return empty, ErrScopeReceiptRequired }

	result, err := tx.ExecContext(ctx, `
		INSERT INTO workflow_attempt_termination_receipts (
			id, attempt_id, stage_id, workflow_id, job_id, lease_identity_sha256,
			worker_id, scope_id, scope_device, scope_inode, boot_id, monotonic_ns,
			observed_at, outcome, process_exit_codes_json, key_id, signature_sha256,
			receipt_sha256, payload_json, created_at
		) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20)
		ON CONFLICT (attempt_id) DO NOTHING
	`, uuid.NewString(), identity.AttemptID, identity.StageID, identity.WorkflowID,
		identity.JobID, identity.LeaseIdentitySHA256, identity.WorkerID, identity.ScopeID,
		identity.Device, identity.Inode, identity.BootID, payload.MonotonicNS, observedAt,
		payload.Outcome, exitCodesJSON, verified.KeyID, verified.SignatureSHA256,
		verified.ReceiptSHA256, payloadJSON, now)
	if err != nil { return empty, fmt.Errorf("insert append-only termination receipt: %w", err) }
	inserted, err := result.RowsAffected()
	if err != nil { return empty, fmt.Errorf("read termination receipt insert result: %w", err) }
	if inserted == 0 {
		var storedHash string
		if err := tx.QueryRowContext(ctx, `
			SELECT receipt_sha256 FROM workflow_attempt_termination_receipts WHERE attempt_id = $1
		`, identity.AttemptID).Scan(&storedHash); err != nil || storedHash != verified.ReceiptSHA256 {
			return empty, ErrTerminationReceiptConflict
		}
	}
	updated, err := tx.ExecContext(ctx, `
		UPDATE workflow_attempt_scope_ownership
		SET state = 'RECEIPT_PERSISTED', updated_at = $1
		WHERE attempt_id = $2 AND state = 'TERMINATION_PENDING'
		  AND worker_id = $3 AND lease_identity_sha256 = $4
		  AND scope_id = $5 AND scope_device = $6 AND scope_inode = $7 AND boot_id = $8
	`, now, identity.AttemptID, identity.WorkerID, identity.LeaseIdentitySHA256,
		identity.ScopeID, identity.Device, identity.Inode, identity.BootID)
	if err != nil { return empty, fmt.Errorf("advance scope ownership after receipt persistence: %w", err) }
	affected, err := updated.RowsAffected()
	if err != nil || affected != 1 { return empty, ErrScopeOwnershipConflict }
	if err := tx.Commit(); err != nil { return empty, fmt.Errorf("commit termination receipt: %w", err) }
	return verified, nil
}

func (s *PostgresStore) MarkAttemptScopeCleanupPending(ctx context.Context, identity AttemptScopeIdentity, errorCode string) error {
	if !scopeErrorCodePattern.MatchString(errorCode) {
		return errors.New("scope cleanup error code is invalid")
	}
	return s.updateAttemptScopeState(ctx, identity, "RECEIPT_PERSISTED", "CLEANUP_PENDING", errorCode)
}

func (s *PostgresStore) MarkAttemptScopeCleanupComplete(ctx context.Context, identity AttemptScopeIdentity) error {
	if s == nil || s.db == nil { return errors.New("PostgreSQL store is required") }
	if err := validateAttemptScopeIdentity(identity); err != nil { return err }
	result, err := s.db.ExecContext(ctx, `
		UPDATE workflow_attempt_scope_ownership
		SET state = 'CLEANED', cleanup_completed_at = $1, updated_at = $1, last_error_code = NULL
		WHERE attempt_id = $2 AND worker_id = $3 AND lease_identity_sha256 = $4
		  AND scope_id = $5 AND scope_device = $6 AND scope_inode = $7 AND boot_id = $8
		  AND state IN ('RECEIPT_PERSISTED', 'CLEANUP_PENDING')
		  AND EXISTS (
			SELECT 1 FROM workflow_attempt_termination_receipts AS receipt
			WHERE receipt.attempt_id = workflow_attempt_scope_ownership.attempt_id
		  )
	`, time.Now().UTC(), identity.AttemptID, identity.WorkerID, identity.LeaseIdentitySHA256,
		identity.ScopeID, identity.Device, identity.Inode, identity.BootID)
	if err != nil { return fmt.Errorf("mark Attempt scope cleanup complete: %w", err) }
	affected, err := result.RowsAffected()
	if err != nil { return fmt.Errorf("read Attempt scope cleanup result: %w", err) }
	if affected == 0 {
		existing, state, readErr := readAttemptScopeIdentityDB(ctx, s.db, identity.AttemptID)
		if readErr == nil && sameAttemptScopeIdentity(existing, identity) && state == "CLEANED" { return nil }
		return ErrScopeReceiptRequired
	}
	return nil
}

func (s *PostgresStore) updateAttemptScopeState(ctx context.Context, identity AttemptScopeIdentity, fromState, toState, errorCode string) error {
	if s == nil || s.db == nil { return errors.New("PostgreSQL store is required") }
	if err := validateAttemptScopeIdentity(identity); err != nil { return err }
	result, err := s.db.ExecContext(ctx, `
		UPDATE workflow_attempt_scope_ownership
		SET state = $1, updated_at = $2, last_error_code = NULLIF($3, '')
		WHERE attempt_id = $4 AND worker_id = $5 AND lease_identity_sha256 = $6
		  AND scope_id = $7 AND scope_device = $8 AND scope_inode = $9 AND boot_id = $10
		  AND state = $11
	`, toState, time.Now().UTC(), errorCode, identity.AttemptID, identity.WorkerID,
		identity.LeaseIdentitySHA256, identity.ScopeID, identity.Device, identity.Inode,
		identity.BootID, fromState)
	if err != nil { return fmt.Errorf("update Attempt scope ownership state: %w", err) }
	affected, err := result.RowsAffected()
	if err != nil { return fmt.Errorf("read Attempt scope ownership result: %w", err) }
	if affected == 0 {
		existing, state, readErr := readAttemptScopeIdentityDB(ctx, s.db, identity.AttemptID)
		if readErr == nil && sameAttemptScopeIdentity(existing, identity) && state == toState { return nil }
		return ErrScopeOwnershipConflict
	}
	return nil
}

func readAttemptScopeIdentity(ctx context.Context, tx *sql.Tx, attemptID string) (AttemptScopeIdentity, string, error) {
	var identity AttemptScopeIdentity
	var state string
	err := tx.QueryRowContext(ctx, `
		SELECT attempt_id, stage_id, workflow_id, job_id, worker_id,
		       lease_identity_sha256, scope_id, scope_device, scope_inode, boot_id, state
		FROM workflow_attempt_scope_ownership WHERE attempt_id = $1 FOR UPDATE
	`, attemptID).Scan(
		&identity.AttemptID, &identity.StageID, &identity.WorkflowID, &identity.JobID,
		&identity.WorkerID, &identity.LeaseIdentitySHA256, &identity.ScopeID,
		&identity.Device, &identity.Inode, &identity.BootID, &state,
	)
	if errors.Is(err, sql.ErrNoRows) { return identity, "", ErrScopeOwnershipConflict }
	if err != nil { return identity, "", fmt.Errorf("read Attempt scope ownership: %w", err) }
	return identity, state, nil
}

func readAttemptScopeIdentityDB(ctx context.Context, db *sql.DB, attemptID string) (AttemptScopeIdentity, string, error) {
	var identity AttemptScopeIdentity
	var state string
	err := db.QueryRowContext(ctx, `
		SELECT attempt_id, stage_id, workflow_id, job_id, worker_id,
		       lease_identity_sha256, scope_id, scope_device, scope_inode, boot_id, state
		FROM workflow_attempt_scope_ownership WHERE attempt_id = $1
	`, attemptID).Scan(
		&identity.AttemptID, &identity.StageID, &identity.WorkflowID, &identity.JobID,
		&identity.WorkerID, &identity.LeaseIdentitySHA256, &identity.ScopeID,
		&identity.Device, &identity.Inode, &identity.BootID, &state,
	)
	if errors.Is(err, sql.ErrNoRows) { return identity, "", ErrScopeOwnershipConflict }
	if err != nil { return identity, "", fmt.Errorf("read Attempt scope ownership: %w", err) }
	return identity, state, nil
}
