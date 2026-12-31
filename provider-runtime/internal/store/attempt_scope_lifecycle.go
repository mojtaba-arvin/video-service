package store

import (
	"context"
	"crypto/ed25519"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/google/uuid"
	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/cgroup"
	temporalcontract "github.com/mojtaba-arvin/video-service/provider-runtime/internal/temporal"
)

// RegisterAttemptScope persists the host identity before the native helper can
// admit a process. It accepts process profiles only; control Activities must
// never create cgroup ownership records.
func (s *PostgresStore) RegisterAttemptScope(
	ctx context.Context,
	claim cgroup.ScopeClaim,
	identity cgroup.AttemptScopeIdentity,
) error {
	if s == nil || s.db == nil {
		return errors.New("PostgreSQL store is required")
	}
	if err := validateScopeClaim(claim, identity); err != nil {
		return err
	}
	now := time.Now().UTC()
	tx, err := s.db.BeginTx(ctx, &sql.TxOptions{Isolation: sql.LevelReadCommitted})
	if err != nil {
		return fmt.Errorf("begin Attempt scope registration: %w", err)
	}
	defer tx.Rollback()

	var stageState string
	if err := tx.QueryRowContext(ctx, `
		SELECT status FROM workflow_stages
		WHERE id = $1 AND workflow_id = $2
		FOR UPDATE
	`, identity.StageID, identity.WorkflowID).Scan(&stageState); err != nil {
		return fmt.Errorf("lock Attempt scope Stage: %w", err)
	}
	var attemptState, backend, resourceProfile, leaseOwner, leaseHash string
	var leaseExpiry time.Time
	if err := tx.QueryRowContext(ctx, `
		SELECT state, execution_backend, resource_profile, lease_owner, lease_token_hash, lease_expires_at
		FROM workflow_attempts
		WHERE id = $1 AND stage_id = $2
		FOR UPDATE
	`, identity.AttemptID, identity.StageID).Scan(
		&attemptState, &backend, &resourceProfile, &leaseOwner, &leaseHash, &leaseExpiry,
	); err != nil {
		return fmt.Errorf("lock Attempt scope lease: %w", err)
	}
	var workflowState, workflowBackend string
	var dispatchEnabled bool
	if err := tx.QueryRowContext(ctx, `
		SELECT state, execution_backend, dispatch_enabled
		FROM workflow_workflows
		WHERE id = $1 AND job_id = $2
		FOR UPDATE
	`, identity.WorkflowID, identity.JobID).Scan(
		&workflowState, &workflowBackend, &dispatchEnabled,
	); err != nil {
		return fmt.Errorf("lock Attempt scope Workflow: %w", err)
	}
	var jobState string
	if err := tx.QueryRowContext(ctx, `
		SELECT state FROM workflow_jobs WHERE id = $1 FOR UPDATE
	`, identity.JobID).Scan(&jobState); err != nil {
		return fmt.Errorf("lock Attempt scope Job: %w", err)
	}
	if stageState != "PROCESSING" || attemptState != "RUNNING" ||
		backend != temporalcontract.ExecutionBackend || resourceProfile != claim.ResourceProfile ||
		workflowBackend != temporalcontract.ExecutionBackend || !dispatchEnabled ||
		workflowState != "RUNNING" || jobState != "RUNNING" ||
		leaseOwner != claim.WorkerID || leaseHash != identity.LeaseIdentitySHA256 ||
		!leaseExpiry.After(now) {
		return ErrAttemptLeaseLost
	}

	_, err = tx.ExecContext(ctx, `
		INSERT INTO workflow_attempt_scope_ownership (
			id, attempt_id, stage_id, workflow_id, job_id, worker_id,
			lease_identity_sha256, scope_id, scope_device, scope_inode,
			boot_id, state, registered_at, updated_at
		) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11,
		          'REGISTERED', $12, $12)
	`, uuid.NewString(), identity.AttemptID, identity.StageID,
		identity.WorkflowID, identity.JobID, identity.WorkerID,
		identity.LeaseIdentitySHA256, identity.ScopeID, identity.Device,
		identity.Inode, identity.BootID, now)
	if err != nil {
		return fmt.Errorf("persist Attempt scope ownership before admission: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit Attempt scope registration: %w", err)
	}
	return nil
}

// MarkAttemptScopeTerminationPending records the durable termination boundary
// before cgroup.kill or any other destructive cleanup operation.
func (s *PostgresStore) MarkAttemptScopeTerminationPending(
	ctx context.Context,
	identity cgroup.AttemptScopeIdentity,
) error {
	return s.transitionAttemptScope(ctx, identity, "TERMINATION_PENDING", "")
}

// PersistAttemptTerminationReceipt verifies the Ed25519 receipt and appends it
// exactly once. An existing receipt is immutable and must have the same hash.
func (s *PostgresStore) PersistAttemptTerminationReceipt(
	ctx context.Context,
	envelope cgroup.TerminationReceiptEnvelope,
	publicKeys map[string]ed25519.PublicKey,
) (cgroup.VerifiedTerminationReceipt, error) {
	var zero cgroup.VerifiedTerminationReceipt
	if s == nil || s.db == nil {
		return zero, errors.New("PostgreSQL store is required")
	}
	verified, err := cgroup.VerifyTerminationReceipt(envelope, publicKeys)
	if err != nil {
		return zero, err
	}
	payload := verified.Payload
	identity := cgroup.AttemptScopeIdentity{
		AttemptID: payload.AttemptID, StageID: payload.StageID,
		WorkflowID: payload.WorkflowID, JobID: payload.JobID,
		WorkerID: payload.WorkerID, LeaseIdentitySHA256: payload.LeaseIdentitySHA256,
		ScopeID: payload.ScopeID, Device: payload.ScopeDevice,
		Inode: payload.ScopeInode, BootID: payload.BootID,
	}
	if err := cgroup.ValidateAttemptScopeIdentity(identity); err != nil {
		return zero, err
	}
	observedAt, err := time.Parse(time.RFC3339Nano, payload.ObservedAt)
	if err != nil {
		return zero, fmt.Errorf("parse termination receipt observation time: %w", err)
	}
	exitCodesJSON, err := json.Marshal(payload.ProcessExitCodes)
	if err != nil {
		return zero, fmt.Errorf("encode termination receipt exit codes: %w", err)
	}
	payloadJSON, err := json.Marshal(payload)
	if err != nil {
		return zero, fmt.Errorf("encode termination receipt payload: %w", err)
	}

	now := time.Now().UTC()
	tx, err := s.db.BeginTx(ctx, &sql.TxOptions{Isolation: sql.LevelReadCommitted})
	if err != nil {
		return zero, fmt.Errorf("begin Attempt termination receipt: %w", err)
	}
	defer tx.Rollback()

	var state string
	if err := tx.QueryRowContext(ctx, `
		SELECT state FROM workflow_attempt_scope_ownership
		WHERE attempt_id = $1 AND stage_id = $2 AND workflow_id = $3
		  AND job_id = $4 AND worker_id = $5 AND lease_identity_sha256 = $6
		  AND scope_id = $7 AND scope_device = $8 AND scope_inode = $9
		  AND boot_id = $10
		FOR UPDATE
	`, identity.AttemptID, identity.StageID, identity.WorkflowID, identity.JobID,
		identity.WorkerID, identity.LeaseIdentitySHA256, identity.ScopeID,
		identity.Device, identity.Inode, identity.BootID).Scan(&state); err != nil {
		return zero, fmt.Errorf("lock Attempt scope for receipt: %w", err)
	}
	var existingHash string
	err = tx.QueryRowContext(ctx, `
		SELECT receipt_sha256 FROM workflow_attempt_termination_receipts
		WHERE attempt_id = $1 FOR UPDATE
	`, identity.AttemptID).Scan(&existingHash)
	if err == nil {
		if state == "MISSING" {
			return zero, errors.New("a missing unadmitted scope cannot own a termination receipt")
		}
		if existingHash != verified.ReceiptSHA256 {
			return zero, errors.New("Attempt termination receipt is immutable and conflicts with the persisted receipt")
		}
		if state != "CLEANED" && state != "MISSING" {
			if _, err := tx.ExecContext(ctx, `
				UPDATE workflow_attempt_scope_ownership
				SET state = 'RECEIPT_PERSISTED', updated_at = $1
				WHERE attempt_id = $2 AND state IN ('TERMINATION_PENDING', 'CLEANUP_PENDING', 'RECEIPT_PERSISTED')
			`, now, identity.AttemptID); err != nil {
				return zero, fmt.Errorf("restore persisted Attempt receipt state: %w", err)
			}
		}
		if err := tx.Commit(); err != nil {
			return zero, fmt.Errorf("commit idempotent Attempt termination receipt: %w", err)
		}
		return verified, nil
	}
	if !errors.Is(err, sql.ErrNoRows) {
		return zero, fmt.Errorf("read existing Attempt termination receipt: %w", err)
	}
	if state != "TERMINATION_PENDING" && state != "CLEANUP_PENDING" {
		return zero, fmt.Errorf("Attempt scope state %q cannot accept a termination receipt", state)
	}

	_, err = tx.ExecContext(ctx, `
		INSERT INTO workflow_attempt_termination_receipts (
			id, attempt_id, stage_id, workflow_id, job_id,
			lease_identity_sha256, worker_id, scope_id, scope_device,
			scope_inode, boot_id, monotonic_ns, observed_at, outcome,
			process_exit_codes_json, key_id, signature_sha256, receipt_sha256,
			payload_json, created_at
		) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10,
		          $11, $12, $13, $14, $15, $16, $17, $18, $19, $20)
	`, uuid.NewString(), identity.AttemptID, identity.StageID, identity.WorkflowID,
		identity.JobID, identity.LeaseIdentitySHA256, identity.WorkerID,
		identity.ScopeID, identity.Device, identity.Inode, identity.BootID,
		payload.MonotonicNS, observedAt, payload.Outcome, string(exitCodesJSON),
		verified.KeyID, verified.SignatureSHA256, verified.ReceiptSHA256,
		string(payloadJSON), now)
	if err != nil {
		return zero, fmt.Errorf("append verified Attempt termination receipt: %w", err)
	}
	if _, err := tx.ExecContext(ctx, `
		UPDATE workflow_attempt_scope_ownership
		SET state = 'RECEIPT_PERSISTED', updated_at = $1
		WHERE attempt_id = $2 AND state IN ('TERMINATION_PENDING', 'CLEANUP_PENDING')
	`, now, identity.AttemptID); err != nil {
		return zero, fmt.Errorf("mark Attempt receipt persisted: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return zero, fmt.Errorf("commit Attempt termination receipt: %w", err)
	}
	return verified, nil
}

func (s *PostgresStore) MarkAttemptScopeCleanupPending(
	ctx context.Context,
	identity cgroup.AttemptScopeIdentity,
	reason string,
) error {
	return s.transitionAttemptScope(ctx, identity, "CLEANUP_PENDING", safeErrorCode(reason))
}

func (s *PostgresStore) MarkAttemptScopeCleanupComplete(
	ctx context.Context,
	identity cgroup.AttemptScopeIdentity,
) error {
	if s == nil || s.db == nil {
		return errors.New("PostgreSQL store is required")
	}
	if err := cgroup.ValidateAttemptScopeIdentity(identity); err != nil {
		return err
	}
	now := time.Now().UTC()
	result, err := s.db.ExecContext(ctx, `
		UPDATE workflow_attempt_scope_ownership AS scope
		SET state = 'CLEANED', cleanup_completed_at = $1,
		    updated_at = $1, last_error_code = NULL
		WHERE scope.attempt_id = $2 AND scope.stage_id = $3
		  AND scope.workflow_id = $4 AND scope.job_id = $5
		  AND scope.worker_id = $6 AND scope.lease_identity_sha256 = $7
		  AND scope.scope_id = $8 AND scope.scope_device = $9
		  AND scope.scope_inode = $10 AND scope.boot_id = $11
		  AND scope.state IN ('RECEIPT_PERSISTED', 'CLEANUP_PENDING')
		  AND EXISTS (
		      SELECT 1 FROM workflow_attempt_termination_receipts AS receipt
		      WHERE receipt.attempt_id = scope.attempt_id
		        AND receipt.receipt_sha256 <> ''
		  )
	`, now, identity.AttemptID, identity.StageID, identity.WorkflowID,
		identity.JobID, identity.WorkerID, identity.LeaseIdentitySHA256,
		identity.ScopeID, identity.Device, identity.Inode, identity.BootID)
	if err != nil {
		return fmt.Errorf("mark Attempt scope cleanup complete: %w", err)
	}
	if rows, _ := result.RowsAffected(); rows == 1 {
		return nil
	}
	return s.verifyAttemptScopeTerminalState(ctx, identity, "CLEANED", true)
}

func (s *PostgresStore) MarkAttemptScopeMissing(
	ctx context.Context,
	identity cgroup.AttemptScopeIdentity,
) error {
	if s == nil || s.db == nil {
		return errors.New("PostgreSQL store is required")
	}
	if err := cgroup.ValidateAttemptScopeIdentity(identity); err != nil {
		return err
	}
	result, err := s.db.ExecContext(ctx, `
		UPDATE workflow_attempt_scope_ownership AS scope
		SET state = 'MISSING', updated_at = $1, last_error_code = NULL
		WHERE scope.attempt_id = $2 AND scope.stage_id = $3
		  AND scope.workflow_id = $4 AND scope.job_id = $5
		  AND scope.worker_id = $6 AND scope.lease_identity_sha256 = $7
		  AND scope.scope_id = $8 AND scope.scope_device = $9
		  AND scope.scope_inode = $10 AND scope.boot_id = $11
		  AND scope.state IN ('REGISTERED', 'TERMINATION_PENDING', 'CLEANUP_PENDING', 'MISSING')
		  AND NOT EXISTS (
		      SELECT 1 FROM workflow_attempt_termination_receipts AS receipt
		      WHERE receipt.attempt_id = scope.attempt_id
		  )
	`, time.Now().UTC(), identity.AttemptID, identity.StageID, identity.WorkflowID,
		identity.JobID, identity.WorkerID, identity.LeaseIdentitySHA256,
		identity.ScopeID, identity.Device, identity.Inode, identity.BootID)
	if err != nil {
		return fmt.Errorf("mark unadmitted Attempt scope missing: %w", err)
	}
	if rows, _ := result.RowsAffected(); rows == 1 {
		return nil
	}
	return s.verifyAttemptScopeTerminalState(ctx, identity, "MISSING", false)
}

func (s *PostgresStore) transitionAttemptScope(
	ctx context.Context,
	identity cgroup.AttemptScopeIdentity,
	target string,
	reason string,
) error {
	if s == nil || s.db == nil {
		return errors.New("PostgreSQL store is required")
	}
	if err := cgroup.ValidateAttemptScopeIdentity(identity); err != nil {
		return err
	}
	var allowedClause string
	switch target {
	case "TERMINATION_PENDING":
		allowedClause = "state IN ('REGISTERED', 'TERMINATION_PENDING')"
	case "CLEANUP_PENDING":
		allowedClause = "state IN ('REGISTERED', 'TERMINATION_PENDING', 'RECEIPT_PERSISTED', 'CLEANUP_PENDING')"
	default:
		return fmt.Errorf("unsupported Attempt scope transition target %q", target)
	}
	now := time.Now().UTC()
	query := fmt.Sprintf(`
		UPDATE workflow_attempt_scope_ownership
		SET state = $1, updated_at = $2, last_error_code = NULLIF($3, '')
		WHERE attempt_id = $4 AND stage_id = $5 AND workflow_id = $6
		  AND job_id = $7 AND worker_id = $8 AND lease_identity_sha256 = $9
		  AND scope_id = $10 AND scope_device = $11 AND scope_inode = $12
		  AND boot_id = $13 AND %s
	`, allowedClause)
	result, err := s.db.ExecContext(ctx, query, target, now, reason,
		identity.AttemptID, identity.StageID, identity.WorkflowID, identity.JobID,
		identity.WorkerID, identity.LeaseIdentitySHA256, identity.ScopeID,
		identity.Device, identity.Inode, identity.BootID)
	if err != nil {
		return fmt.Errorf("transition Attempt scope to %s: %w", target, err)
	}
	if rows, _ := result.RowsAffected(); rows == 1 {
		return nil
	}
	return s.verifyAttemptScopeTerminalState(ctx, identity, target, target == "CLEANED")
}

func (s *PostgresStore) verifyAttemptScopeTerminalState(
	ctx context.Context,
	identity cgroup.AttemptScopeIdentity,
	expected string,
	receiptRequired bool,
) error {
	var state string
	var receiptExists bool
	if err := s.db.QueryRowContext(ctx, `
		SELECT scope.state, EXISTS (
		    SELECT 1 FROM workflow_attempt_termination_receipts AS receipt
		    WHERE receipt.attempt_id = scope.attempt_id
		)
		FROM workflow_attempt_scope_ownership AS scope
		WHERE scope.attempt_id = $1 AND scope.stage_id = $2
		  AND scope.workflow_id = $3 AND scope.job_id = $4
		  AND scope.worker_id = $5 AND scope.lease_identity_sha256 = $6
		  AND scope.scope_id = $7 AND scope.scope_device = $8
		  AND scope.scope_inode = $9 AND scope.boot_id = $10
	`, identity.AttemptID, identity.StageID, identity.WorkflowID, identity.JobID,
		identity.WorkerID, identity.LeaseIdentitySHA256, identity.ScopeID,
		identity.Device, identity.Inode, identity.BootID).Scan(&state, &receiptExists); err != nil {
		return fmt.Errorf("verify Attempt scope state: %w", err)
	}
	if state != expected || (receiptRequired && !receiptExists) {
		return fmt.Errorf("Attempt scope is %s, expected %s", state, expected)
	}
	return nil
}

func validateScopeClaim(claim cgroup.ScopeClaim, identity cgroup.AttemptScopeIdentity) error {
	if err := cgroup.ValidateAttemptScopeIdentity(identity); err != nil {
		return err
	}
	if claim.ResourceProfile == "control" {
		return ErrCgroupAdmissionRequired
	}
	if claim.ResourceProfile == "" || claim.AttemptID != identity.AttemptID ||
		claim.StageID != identity.StageID || claim.WorkflowID != identity.WorkflowID ||
		claim.JobID != identity.JobID || claim.WorkerID != identity.WorkerID ||
		claim.LeaseToken == "" || hashLeaseToken(claim.LeaseToken) != identity.LeaseIdentitySHA256 {
		return ErrAttemptLeaseLost
	}
	switch claim.ResourceProfile {
	case "probe", "thumbnail", "package", "transcode", "upload":
		return nil
	default:
		return fmt.Errorf("unsupported process resource profile %q", claim.ResourceProfile)
	}
}

var _ cgroup.ScopeLifecycleStore = (*PostgresStore)(nil)
