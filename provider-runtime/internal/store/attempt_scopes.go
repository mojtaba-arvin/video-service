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
	temporalcontract "github.com/mojtaba-arvin/video-service/provider-runtime/internal/temporal"
)

var (
	scopeLeaseHashPattern = regexp.MustCompile("^[0-9a-f]{64}$")
	scopeWorkerIDPattern  = regexp.MustCompile("^[A-Za-z0-9][A-Za-z0-9._:-]{0,254}$")
	scopeErrorCodePattern = regexp.MustCompile("^[a-z][a-z0-9_]{0,127}$")

	ErrScopeOwnershipConflict     = errors.New("attempt cgroup scope ownership conflicts with durable state")
	ErrTerminationReceiptConflict = errors.New("attempt termination receipt conflicts with durable state")
	ErrScopeReceiptRequired       = errors.New("a verified termination receipt is required before cgroup cleanup")
)

type AttemptScopeIdentity = cgroup.AttemptScopeIdentity

func (claim AttemptClaim) CgroupScopeClaim() cgroup.ScopeClaim {
	return cgroup.ScopeClaim{
		AttemptID: claim.AttemptID, JobID: claim.JobID, WorkflowID: claim.WorkflowID,
		StageID: claim.StageID, WorkerID: claim.WorkerID, ResourceProfile: claim.ResourceProfile,
		LeaseToken: claim.LeaseToken,
	}
}

func AttemptScopeIdentityForClaim(claim AttemptClaim, device, inode int64, bootID string) (AttemptScopeIdentity, error) {
	return cgroup.AttemptScopeIdentityForClaim(claim.CgroupScopeClaim(), device, inode, bootID)
}

func validateAttemptScopeIdentity(identity AttemptScopeIdentity) error {
	return cgroup.ValidateAttemptScopeIdentity(identity)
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
func (s *PostgresStore) RegisterAttemptScope(ctx context.Context, claim cgroup.ScopeClaim, identity AttemptScopeIdentity) error {
	if s == nil || s.db == nil {
		return errors.New("PostgreSQL store is required")
	}
	if !isProcessResourceProfile(claim.ResourceProfile) {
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
	tx, err := s.db.BeginTx(ctx, &sql.TxOptions{Isolation: sql.LevelReadCommitted})
	if err != nil {
		return fmt.Errorf("begin Attempt scope registration: %w", err)
	}
	defer tx.Rollback()

	var stageState, stageJobID string
	if err := tx.QueryRowContext(ctx, `
		SELECT status, job_id FROM workflow_stages WHERE id = $1 AND workflow_id = $2 FOR UPDATE
	`, claim.StageID, claim.WorkflowID).Scan(&stageState, &stageJobID); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ErrAttemptNotAdmitted
		}
		return fmt.Errorf("lock Attempt Stage for scope registration: %w", err)
	}
	if stageState != "PROCESSING" || stageJobID != identity.JobID {
		return ErrAttemptNotAdmitted
	}

	var attemptState, resourceProfile, backend, leaseHash, leaseOwner string
	var leaseExpiresAt time.Time
	if err := tx.QueryRowContext(ctx, `
		SELECT state, resource_profile, execution_backend, lease_token_hash, lease_expires_at, lease_owner
		FROM workflow_attempts WHERE id = $1 AND stage_id = $2 FOR UPDATE
	`, claim.AttemptID, claim.StageID).Scan(
		&attemptState, &resourceProfile, &backend, &leaseHash, &leaseExpiresAt, &leaseOwner,
	); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ErrAttemptNotAdmitted
		}
		return fmt.Errorf("lock Attempt for scope registration: %w", err)
	}
	if attemptState != "RUNNING" || resourceProfile != claim.ResourceProfile ||
		backend != temporalcontract.ExecutionBackend || leaseHash != identity.LeaseIdentitySHA256 ||
		leaseOwner != identity.WorkerID {
		return ErrAttemptLeaseLost
	}

	var workflowState, workflowBackend string
	var dispatchEnabled bool
	if err := tx.QueryRowContext(ctx, `
		SELECT state, execution_backend, dispatch_enabled
		FROM workflow_workflows WHERE id = $1 AND job_id = $2
	`, claim.WorkflowID, claim.JobID).Scan(&workflowState, &workflowBackend, &dispatchEnabled); err != nil {
		return ErrAttemptNotAdmitted
	}
	if workflowState != "RUNNING" || workflowBackend != temporalcontract.ExecutionBackend || !dispatchEnabled {
		return ErrAttemptNotAdmitted
	}

	var jobState, jobWorkflowID string
	if err := tx.QueryRowContext(ctx, `
		SELECT state, workflow_id FROM workflow_jobs WHERE id = $1 FOR UPDATE
	`, claim.JobID).Scan(&jobState, &jobWorkflowID); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ErrAttemptNotAdmitted
		}
		return fmt.Errorf("lock Job for scope registration: %w", err)
	}
	if jobState != "RUNNING" || jobWorkflowID != identity.WorkflowID {
		return ErrAttemptNotAdmitted
	}

	// Evaluate lease expiry only after all ownership rows are locked. A lease
	// that expires while this transaction waits for the Job lock must be rejected.
	now := time.Now().UTC()
	if !leaseExpiresAt.After(now) {
		return ErrAttemptLeaseLost
	}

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
	if err != nil {
		return fmt.Errorf("insert Attempt scope ownership: %w", err)
	}
	inserted, err := result.RowsAffected()
	if err != nil {
		return fmt.Errorf("read Attempt scope registration result: %w", err)
	}
	if inserted == 0 {
		existing, state, err := readAttemptScopeIdentity(ctx, tx, identity.AttemptID)
		if err != nil {
			return err
		}
		if !sameAttemptScopeIdentity(existing, identity) || state != "REGISTERED" {
			return ErrScopeOwnershipConflict
		}
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit Attempt scope registration: %w", err)
	}
	return nil
}

func (s *PostgresStore) MarkAttemptScopeTerminationPending(ctx context.Context, identity AttemptScopeIdentity) error {
	return s.updateAttemptScopeState(ctx, identity, "REGISTERED", "TERMINATION_PENDING", "")
}

func (s *PostgresStore) PersistAttemptTerminationReceipt(ctx context.Context, envelope cgroup.TerminationReceiptEnvelope, publicKeys map[string]ed25519.PublicKey) (cgroup.VerifiedTerminationReceipt, error) {
	var empty cgroup.VerifiedTerminationReceipt
	if s == nil || s.db == nil {
		return empty, errors.New("PostgreSQL store is required")
	}
	verified, err := cgroup.VerifyTerminationReceipt(envelope, publicKeys)
	if err != nil {
		return empty, fmt.Errorf("verify Attempt termination receipt: %w", err)
	}
	payload := verified.Payload
	identity := AttemptScopeIdentity{
		AttemptID: payload.AttemptID, StageID: payload.StageID, WorkflowID: payload.WorkflowID,
		JobID: payload.JobID, WorkerID: payload.WorkerID, LeaseIdentitySHA256: payload.LeaseIdentitySHA256,
		ScopeID: payload.ScopeID, Device: payload.ScopeDevice, Inode: payload.ScopeInode, BootID: payload.BootID,
	}
	if err := validateAttemptScopeIdentity(identity); err != nil {
		return empty, err
	}
	observedAt, err := time.Parse(time.RFC3339Nano, payload.ObservedAt)
	if err != nil {
		return empty, fmt.Errorf("parse termination receipt timestamp: %w", err)
	}
	payloadJSON, err := json.Marshal(payload)
	if err != nil {
		return empty, fmt.Errorf("encode termination receipt payload: %w", err)
	}
	exitCodesJSON, err := json.Marshal(payload.ProcessExitCodes)
	if err != nil {
		return empty, fmt.Errorf("encode termination receipt exit codes: %w", err)
	}

	now := time.Now().UTC()
	tx, err := s.db.BeginTx(ctx, &sql.TxOptions{Isolation: sql.LevelReadCommitted})
	if err != nil {
		return empty, fmt.Errorf("begin termination receipt transaction: %w", err)
	}
	defer tx.Rollback()

	existing, state, err := readAttemptScopeIdentity(ctx, tx, identity.AttemptID)
	if err != nil {
		return empty, err
	}
	if !sameAttemptScopeIdentity(existing, identity) {
		return empty, ErrScopeOwnershipConflict
	}
	if state == "RECEIPT_PERSISTED" || state == "CLEANED" {
		var storedHash string
		err := tx.QueryRowContext(ctx, `
			SELECT receipt_sha256 FROM workflow_attempt_termination_receipts WHERE attempt_id = $1
		`, identity.AttemptID).Scan(&storedHash)
		if err != nil || storedHash != verified.ReceiptSHA256 {
			return empty, ErrTerminationReceiptConflict
		}
		if err := tx.Commit(); err != nil {
			return empty, fmt.Errorf("commit idempotent receipt read: %w", err)
		}
		return verified, nil
	}
	if state == "CLEANUP_PENDING" {
		var storedHash string
		err := tx.QueryRowContext(ctx, `
			SELECT receipt_sha256 FROM workflow_attempt_termination_receipts WHERE attempt_id = $1
		`, identity.AttemptID).Scan(&storedHash)
		if err == nil {
			if storedHash != verified.ReceiptSHA256 {
				return empty, ErrTerminationReceiptConflict
			}
			if err := tx.Commit(); err != nil {
				return empty, fmt.Errorf("commit idempotent cleanup receipt read: %w", err)
			}
			return verified, nil
		}
		if !errors.Is(err, sql.ErrNoRows) {
			return empty, fmt.Errorf("read existing cleanup receipt: %w", err)
		}
	}
	if state != "TERMINATION_PENDING" && state != "CLEANUP_PENDING" {
		return empty, ErrScopeReceiptRequired
	}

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
	if err != nil {
		return empty, fmt.Errorf("insert append-only termination receipt: %w", err)
	}
	inserted, err := result.RowsAffected()
	if err != nil {
		return empty, fmt.Errorf("read termination receipt insert result: %w", err)
	}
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
		WHERE attempt_id = $2 AND state IN ('TERMINATION_PENDING', 'CLEANUP_PENDING')
		  AND worker_id = $3 AND lease_identity_sha256 = $4
		  AND scope_id = $5 AND scope_device = $6 AND scope_inode = $7 AND boot_id = $8
	`, now, identity.AttemptID, identity.WorkerID, identity.LeaseIdentitySHA256,
		identity.ScopeID, identity.Device, identity.Inode, identity.BootID)
	if err != nil {
		return empty, fmt.Errorf("advance scope ownership after receipt persistence: %w", err)
	}
	affected, err := updated.RowsAffected()
	if err != nil || affected != 1 {
		return empty, ErrScopeOwnershipConflict
	}
	if err := tx.Commit(); err != nil {
		return empty, fmt.Errorf("commit termination receipt: %w", err)
	}
	return verified, nil
}

func (s *PostgresStore) MarkAttemptScopeCleanupPending(ctx context.Context, identity AttemptScopeIdentity, errorCode string) error {
	if errorCode != "" && !scopeErrorCodePattern.MatchString(errorCode) {
		return errors.New("scope cleanup error code is invalid")
	}
	return s.updateAttemptScopeStateAny(ctx, identity, []string{"TERMINATION_PENDING", "RECEIPT_PERSISTED"}, "CLEANUP_PENDING", errorCode)
}

func (s *PostgresStore) MarkAttemptScopeMissing(ctx context.Context, identity AttemptScopeIdentity) error {
	if s == nil || s.db == nil {
		return errors.New("PostgreSQL store is required")
	}
	if err := validateAttemptScopeIdentity(identity); err != nil {
		return err
	}
	now := time.Now().UTC()
	result, err := s.db.ExecContext(ctx, `
		UPDATE workflow_attempt_scope_ownership
		SET state = 'MISSING', updated_at = $1, last_error_code = 'scope_missing'
		WHERE attempt_id = $2 AND worker_id = $3 AND lease_identity_sha256 = $4
		  AND scope_id = $5 AND scope_device = $6 AND scope_inode = $7 AND boot_id = $8
		  AND state IN ('REGISTERED', 'TERMINATION_PENDING', 'CLEANUP_PENDING')
		  AND NOT EXISTS (
			SELECT 1 FROM workflow_attempt_termination_receipts AS receipt
			WHERE receipt.attempt_id = workflow_attempt_scope_ownership.attempt_id
		  )
	`, now, identity.AttemptID, identity.WorkerID, identity.LeaseIdentitySHA256,
		identity.ScopeID, identity.Device, identity.Inode, identity.BootID)
	if err != nil {
		return fmt.Errorf("mark absent Attempt scope: %w", err)
	}
	affected, err := result.RowsAffected()
	if err != nil {
		return fmt.Errorf("read absent Attempt scope result: %w", err)
	}
	if affected == 0 {
		existing, state, readErr := readAttemptScopeIdentityDB(ctx, s.db, identity.AttemptID)
		if readErr == nil && sameAttemptScopeIdentity(existing, identity) && state == "MISSING" {
			return nil
		}
		return ErrScopeOwnershipConflict
	}
	return nil
}

func (s *PostgresStore) MarkAttemptScopeScanFailed(ctx context.Context, identity AttemptScopeIdentity, errorCode string, retryAfter time.Duration) error {
	if s == nil || s.db == nil {
		return errors.New("PostgreSQL store is required")
	}
	if !scopeErrorCodePattern.MatchString(errorCode) || retryAfter < time.Second || retryAfter > 24*time.Hour {
		return errors.New("scope scan retry parameters are invalid")
	}
	if err := validateAttemptScopeIdentity(identity); err != nil {
		return err
	}
	now := time.Now().UTC()
	_, err := s.db.ExecContext(ctx, `
		UPDATE workflow_attempt_scope_ownership
		SET scan_attempted_at = $1, scan_retry_after = $2, last_error_code = $3, updated_at = $1
		WHERE attempt_id = $4 AND worker_id = $5 AND lease_identity_sha256 = $6
		  AND scope_id = $7 AND scope_device = $8 AND scope_inode = $9 AND boot_id = $10
		  AND state NOT IN ('CLEANED', 'MISSING')
	`, now, now.Add(retryAfter), errorCode, identity.AttemptID, identity.WorkerID,
		identity.LeaseIdentitySHA256, identity.ScopeID, identity.Device, identity.Inode, identity.BootID)
	if err != nil {
		return fmt.Errorf("record Attempt scope scan failure: %w", err)
	}
	return nil
}

func (s *PostgresStore) ListAttemptScopes(ctx context.Context, workerID string, limit int) ([]AttemptScopeRecord, error) {
	if s == nil || s.db == nil {
		return nil, errors.New("PostgreSQL store is required")
	}
	if !scopeWorkerIDPattern.MatchString(workerID) || limit < 1 || limit > 1000 {
		return nil, errors.New("scope scan worker identity and bounded limit are required")
	}
	rows, err := s.db.QueryContext(ctx, `
		SELECT attempt_id, stage_id, workflow_id, job_id, worker_id,
		       lease_identity_sha256, scope_id, scope_device, scope_inode, boot_id,
		       state, scan_retry_after, last_error_code
		FROM workflow_attempt_scope_ownership
		WHERE worker_id = $1 AND state NOT IN ('CLEANED', 'MISSING')
		  AND (scan_retry_after IS NULL OR scan_retry_after <= $2)
		ORDER BY registered_at, id
		LIMIT $3
	`, workerID, time.Now().UTC(), limit)
	if err != nil {
		return nil, fmt.Errorf("list Attempt scope ownership: %w", err)
	}
	defer rows.Close()
	var records []AttemptScopeRecord
	for rows.Next() {
		var record AttemptScopeRecord
		if err := rows.Scan(
			&record.Identity.AttemptID, &record.Identity.StageID, &record.Identity.WorkflowID,
			&record.Identity.JobID, &record.Identity.WorkerID, &record.Identity.LeaseIdentitySHA256,
			&record.Identity.ScopeID, &record.Identity.Device, &record.Identity.Inode,
			&record.Identity.BootID, &record.State, &record.ScanRetryAfter, &record.LastErrorCode,
		); err != nil {
			return nil, fmt.Errorf("scan Attempt scope ownership: %w", err)
		}
		records = append(records, record)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate Attempt scope ownership: %w", err)
	}
	return records, nil
}

func (s *PostgresStore) MarkAttemptScopeCleanupComplete(ctx context.Context, identity AttemptScopeIdentity) error {
	if s == nil || s.db == nil {
		return errors.New("PostgreSQL store is required")
	}
	if err := validateAttemptScopeIdentity(identity); err != nil {
		return err
	}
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
	if err != nil {
		return fmt.Errorf("mark Attempt scope cleanup complete: %w", err)
	}
	affected, err := result.RowsAffected()
	if err != nil {
		return fmt.Errorf("read Attempt scope cleanup result: %w", err)
	}
	if affected == 0 {
		existing, state, readErr := readAttemptScopeIdentityDB(ctx, s.db, identity.AttemptID)
		if readErr == nil && sameAttemptScopeIdentity(existing, identity) && state == "CLEANED" {
			return nil
		}
		return ErrScopeReceiptRequired
	}
	return nil
}

func (s *PostgresStore) updateAttemptScopeState(ctx context.Context, identity AttemptScopeIdentity, fromState, toState, errorCode string) error {
	if s == nil || s.db == nil {
		return errors.New("PostgreSQL store is required")
	}
	if err := validateAttemptScopeIdentity(identity); err != nil {
		return err
	}
	result, err := s.db.ExecContext(ctx, `
		UPDATE workflow_attempt_scope_ownership
		SET state = $1, updated_at = $2, last_error_code = NULLIF($3, '')
		WHERE attempt_id = $4 AND worker_id = $5 AND lease_identity_sha256 = $6
		  AND scope_id = $7 AND scope_device = $8 AND scope_inode = $9 AND boot_id = $10
		  AND state = $11
	`, toState, time.Now().UTC(), errorCode, identity.AttemptID, identity.WorkerID,
		identity.LeaseIdentitySHA256, identity.ScopeID, identity.Device, identity.Inode,
		identity.BootID, fromState)
	if err != nil {
		return fmt.Errorf("update Attempt scope ownership state: %w", err)
	}
	affected, err := result.RowsAffected()
	if err != nil {
		return fmt.Errorf("read Attempt scope ownership result: %w", err)
	}
	if affected == 0 {
		existing, state, readErr := readAttemptScopeIdentityDB(ctx, s.db, identity.AttemptID)
		if readErr == nil && sameAttemptScopeIdentity(existing, identity) && state == toState {
			return nil
		}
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
	if errors.Is(err, sql.ErrNoRows) {
		return identity, "", ErrScopeOwnershipConflict
	}
	if err != nil {
		return identity, "", fmt.Errorf("read Attempt scope ownership: %w", err)
	}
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
	if errors.Is(err, sql.ErrNoRows) {
		return identity, "", ErrScopeOwnershipConflict
	}
	if err != nil {
		return identity, "", fmt.Errorf("read Attempt scope ownership: %w", err)
	}
	return identity, state, nil
}

func (s *PostgresStore) updateAttemptScopeStateAny(ctx context.Context, identity AttemptScopeIdentity, fromStates []string, toState, errorCode string) error {
	if s == nil || s.db == nil {
		return errors.New("PostgreSQL store is required")
	}
	if err := validateAttemptScopeIdentity(identity); err != nil {
		return err
	}
	if len(fromStates) == 0 {
		return ErrScopeOwnershipConflict
	}
	placeholders := make([]string, len(fromStates))
	args := []any{toState, time.Now().UTC(), errorCode, identity.AttemptID, identity.WorkerID,
		identity.LeaseIdentitySHA256, identity.ScopeID, identity.Device, identity.Inode, identity.BootID}
	for i, state := range fromStates {
		placeholders[i] = fmt.Sprintf("$%d", len(args)+1)
		args = append(args, state)
	}
	query := fmt.Sprintf(`
		UPDATE workflow_attempt_scope_ownership
		SET state = $1, updated_at = $2, last_error_code = NULLIF($3, '')
		WHERE attempt_id = $4 AND worker_id = $5 AND lease_identity_sha256 = $6
		  AND scope_id = $7 AND scope_device = $8 AND scope_inode = $9 AND boot_id = $10
		  AND state IN (%s)
	`, strings.Join(placeholders, ", "))
	result, err := s.db.ExecContext(ctx, query, args...)
	if err != nil {
		return fmt.Errorf("update Attempt scope ownership state: %w", err)
	}
	affected, err := result.RowsAffected()
	if err != nil {
		return fmt.Errorf("read Attempt scope ownership update result: %w", err)
	}
	if affected == 0 {
		existing, state, readErr := readAttemptScopeIdentityDB(ctx, s.db, identity.AttemptID)
		if readErr == nil && sameAttemptScopeIdentity(existing, identity) && state == toState {
			return nil
		}
		return ErrScopeOwnershipConflict
	}
	return nil
}

type AttemptScopeRecord struct {
	Identity       AttemptScopeIdentity
	State          string
	ScanRetryAfter sql.NullTime
	LastErrorCode  sql.NullString
}
