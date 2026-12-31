package store

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
	temporalcontract "github.com/mojtaba-arvin/video-service/provider-runtime/internal/temporal"
)

var (
	ErrCapacityPolicyUnsupported = errors.New("Go Attempt admission is disabled while a CPU capacity pool is enabled")
	ErrCgroupAdmissionRequired   = errors.New("process-bearing Activities require the Attempt-scoped cgroup-v2 adapter")
	ErrAttemptNotAdmitted        = errors.New("Attempt is not eligible for admission")
	ErrAttemptAlreadyRunning     = errors.New("Stage already has a running Attempt")
	ErrAttemptLeaseLost          = errors.New("Attempt lease is expired or no longer owned")
	ErrDuplicateExecutionRef     = errors.New("Temporal Activity execution reference has already been claimed")
)

const (
	minAttemptLeaseTTL = 10 * time.Second
	maxAttemptLeaseTTL = 5 * time.Minute
)

type AttemptClaimRequest struct {
	Envelope     temporalcontract.WorkflowEnvelope
	Node         temporalcontract.ExecutionNode
	WorkerID     string
	ExecutionRef string
	LeaseTTL     time.Duration
}

type AttemptClaim struct {
	AttemptID       string
	JobID           string
	WorkflowID      string
	StageID         string
	StageKey        string
	AttemptNumber   int
	WorkerID        string
	ExecutionRef    string
	ResourceProfile string
	LeaseToken      string `json:"-"`
	LeaseExpiresAt  time.Time
}

// String deliberately redacts the bearer lease capability.
func (c AttemptClaim) String() string {
	return fmt.Sprintf("AttemptClaim{attempt_id:%s, stage_id:%s, attempt_number:%d, lease_token:<redacted>}",
		c.AttemptID, c.StageID, c.AttemptNumber)
}

func (c AttemptClaim) Format(state fmt.State, verb rune) {
	fmt.Fprint(state, c.String())
}

// ClaimControlAttempt admits only non-process control Activities.
func (s *PostgresStore) ClaimControlAttempt(ctx context.Context, request AttemptClaimRequest) (AttemptClaim, error) {
	if request.Node.ResourceProfile == "" {
		return AttemptClaim{}, ErrCgroupAdmissionRequired
	}
	return s.claimAttempt(ctx, request)
}

// ClaimProcessAttempt admits only process profiles. The caller must pass the
// returned lease to AttemptRunner; completion is fenced on its signed cgroup
// termination receipt and CLEANED scope state.
func (s *PostgresStore) ClaimProcessAttempt(ctx context.Context, request AttemptClaimRequest) (AttemptClaim, error) {
	if !isProcessResourceProfile(request.Node.ResourceProfile) {
		return AttemptClaim{}, ErrCgroupAdmissionRequired
	}
	return s.claimAttempt(ctx, request)
}

func (s *PostgresStore) claimAttempt(ctx context.Context, request AttemptClaimRequest) (AttemptClaim, error) {
	if s == nil || s.db == nil {
		return AttemptClaim{}, errors.New("PostgreSQL store is required")
	}
	if err := request.Envelope.Validate(); err != nil {
		return AttemptClaim{}, fmt.Errorf("validate Workflow envelope: %w", err)
	}
	if request.Node.NodeID == "" || request.Node.StageKey == "" || request.Node.Operation == "" {
		return AttemptClaim{}, errors.New("ExecutionPlan node identity, stage key and operation are required")
	}
	if request.Node.ResourceProfile != "control" {
		return AttemptClaim{}, ErrCgroupAdmissionRequired
	}
	if strings.TrimSpace(request.WorkerID) == "" || len(request.WorkerID) > 255 ||
		strings.TrimSpace(request.ExecutionRef) == "" || len(request.ExecutionRef) > 255 {
		return AttemptClaim{}, errors.New("Worker identity and execution reference are required")
	}
	if request.LeaseTTL < minAttemptLeaseTTL || request.LeaseTTL > maxAttemptLeaseTTL {
		return AttemptClaim{}, fmt.Errorf("Attempt lease TTL must be between %s and %s", minAttemptLeaseTTL, maxAttemptLeaseTTL)
	}

	now := time.Now().UTC()
	expiresAt := now.Add(request.LeaseTTL)
	leaseToken := uuid.NewString() + uuid.NewString()
	leaseTokenHash := hashLeaseToken(leaseToken)

	tx, err := s.db.BeginTx(ctx, &sql.TxOptions{Isolation: sql.LevelReadCommitted})
	if err != nil {
		return AttemptClaim{}, fmt.Errorf("begin Attempt admission transaction: %w", err)
	}
	defer tx.Rollback()

	// Serialize admission against capacity-policy changes. The Go adapter does
	// not reserve CPU capacity yet, so any enabled CPU pool is a hard stop.
	if _, err := tx.ExecContext(ctx, "LOCK TABLE workflow_capacity_pools IN SHARE MODE"); err != nil {
		return AttemptClaim{}, fmt.Errorf("lock capacity pool policy: %w", err)
	}
	if _, err := tx.ExecContext(ctx, "LOCK TABLE workflow_tenant_capacity_policies IN SHARE MODE"); err != nil {
		return AttemptClaim{}, fmt.Errorf("lock tenant capacity policy: %w", err)
	}
	var capacityEnabled bool
	if err := tx.QueryRowContext(ctx, `
		SELECT EXISTS (
			SELECT 1 FROM workflow_capacity_pools
			WHERE pool_kind = 'CPU' AND enabled IS TRUE
		)
	`).Scan(&capacityEnabled); err != nil {
		return AttemptClaim{}, fmt.Errorf("read CPU capacity policy: %w", err)
	}
	if capacityEnabled {
		return AttemptClaim{}, ErrCapacityPolicyUnsupported
	}

	var stageID, workflowID, stageState, operation, backend, workflowState, jobState string
	var stageVersion int64
	var dispatchEnabled bool
	err = tx.QueryRowContext(ctx, `
		SELECT s.id, s.workflow_id, s.status, s.version, s.operation,
		       w.execution_backend, w.dispatch_enabled, w.state, j.state
		FROM workflow_stages AS s
		JOIN workflow_workflows AS w ON w.id = s.workflow_id
		JOIN workflow_jobs AS j ON j.id = w.job_id
		WHERE j.id = $1 AND w.id = $2 AND s.stage_key = $3
		FOR UPDATE OF s
	`, request.Envelope.JobID, request.Envelope.WorkflowID, request.Node.StageKey).Scan(
		&stageID, &workflowID, &stageState, &stageVersion, &operation,
		&backend, &dispatchEnabled, &workflowState, &jobState,
	)
	if errors.Is(err, sql.ErrNoRows) {
		return AttemptClaim{}, ErrAttemptNotAdmitted
	}
	if err != nil {
		return AttemptClaim{}, fmt.Errorf("lock provider Stage: %w", err)
	}
	if workflowID != request.Envelope.WorkflowID || backend != temporalcontract.ExecutionBackend ||
		!dispatchEnabled || operation != request.Node.Operation {
		return AttemptClaim{}, ErrAttemptNotAdmitted
	}
	if (workflowState != "QUEUED" && workflowState != "RUNNING") ||
		(jobState != "QUEUED" && jobState != "RUNNING") {
		return AttemptClaim{}, ErrAttemptNotAdmitted
	}
	if stageState != "PENDING" && stageState != "RETRY_WAIT" {
		return AttemptClaim{}, ErrAttemptNotAdmitted
	}

	var unfinishedDependencies bool
	if err := tx.QueryRowContext(ctx, `
		SELECT EXISTS (
			SELECT 1
			FROM workflow_stage_dependencies AS d
			JOIN workflow_stages AS parent ON parent.id = d.depends_on_stage_id
			WHERE d.stage_id = $1 AND d.workflow_id = $2
			  AND parent.status <> 'FINISHED'
		)
	`, stageID, workflowID).Scan(&unfinishedDependencies); err != nil {
		return AttemptClaim{}, fmt.Errorf("verify Stage dependencies: %w", err)
	}
	if unfinishedDependencies {
		return AttemptClaim{}, ErrAttemptNotAdmitted
	}

	// Lock every prior scope-ownership row in the same order as the Python
	// repository. A cleanup supervisor must not change ownership evidence while
	// a new Attempt is being admitted.
	scopeRows, err := tx.QueryContext(ctx, `
		SELECT scope.id, scope.state
		FROM workflow_attempt_scope_ownership AS scope
		JOIN workflow_attempts AS attempt ON attempt.id = scope.attempt_id
		WHERE attempt.stage_id = $1
		ORDER BY scope.registered_at, scope.id
		FOR UPDATE OF scope
	`, stageID)
	if err != nil {
		return AttemptClaim{}, fmt.Errorf("lock prior Attempt scope ownership: %w", err)
	}
	for scopeRows.Next() {
		var scopeID, scopeState string
		if err := scopeRows.Scan(&scopeID, &scopeState); err != nil {
			scopeRows.Close()
			return AttemptClaim{}, fmt.Errorf("read prior Attempt scope ownership: %w", err)
		}
		if scopeState != "CLEANED" && scopeState != "MISSING" {
			scopeRows.Close()
			return AttemptClaim{}, ErrAttemptNotAdmitted
		}
	}
	if err := scopeRows.Err(); err != nil {
		scopeRows.Close()
		return AttemptClaim{}, fmt.Errorf("iterate prior Attempt scope ownership: %w", err)
	}
	if err := scopeRows.Close(); err != nil {
		return AttemptClaim{}, fmt.Errorf("close prior Attempt scope ownership rows: %w", err)
	}

	var unreconciledReservation, activeAttempt bool
	if err := tx.QueryRowContext(ctx, `
		SELECT EXISTS (
			SELECT 1 FROM workflow_capacity_reservations
			WHERE stage_id = $1 AND (state IN ('RESERVED', 'RECONCILE_REQUIRED') OR (termination_evidence_required IS TRUE AND state <> 'RELEASED'))
		)
	`, stageID).Scan(&unreconciledReservation); err != nil {
		return AttemptClaim{}, fmt.Errorf("verify prior capacity reservation reconciliation: %w", err)
	}
	if unreconciledReservation {
		return AttemptClaim{}, ErrAttemptNotAdmitted
	}
	if err := tx.QueryRowContext(ctx, `
		SELECT EXISTS (
			SELECT 1 FROM workflow_attempts
			WHERE stage_id = $1 AND state = 'RUNNING'
		)
	`, stageID).Scan(&activeAttempt); err != nil {
		return AttemptClaim{}, fmt.Errorf("check active Stage Attempt: %w", err)
	}
	if activeAttempt {
		return AttemptClaim{}, ErrAttemptAlreadyRunning
	}
	var duplicateExecutionRef bool
	if err := tx.QueryRowContext(ctx, `
		SELECT EXISTS (
			SELECT 1 FROM workflow_attempts
			WHERE execution_backend = $1 AND execution_ref = $2
		)
	`, temporalcontract.ExecutionBackend, request.ExecutionRef).Scan(&duplicateExecutionRef); err != nil {
		return AttemptClaim{}, fmt.Errorf("check duplicate Temporal Activity execution reference: %w", err)
	}
	if duplicateExecutionRef {
		return AttemptClaim{}, ErrDuplicateExecutionRef
	}

	// Lock the Job after the Stage, matching the repository's Stage -> Attempt
	// -> Job lock order, and re-check cancellation/terminal state under lock.
	var lockedJobState string
	var jobVersion int64
	if err := tx.QueryRowContext(ctx, `
		SELECT state, version FROM workflow_jobs WHERE id = $1 FOR UPDATE
	`, request.Envelope.JobID).Scan(&lockedJobState, &jobVersion); err != nil {
		return AttemptClaim{}, fmt.Errorf("lock provider Job: %w", err)
	}
	if lockedJobState != "QUEUED" && lockedJobState != "RUNNING" {
		return AttemptClaim{}, ErrAttemptNotAdmitted
	}

	var attemptNumber int
	if err := tx.QueryRowContext(ctx, `
		SELECT COALESCE(MAX(attempt_number), 0) + 1
		FROM workflow_attempts WHERE stage_id = $1
	`, stageID).Scan(&attemptNumber); err != nil {
		return AttemptClaim{}, fmt.Errorf("allocate durable Attempt number: %w", err)
	}

	attemptID := uuid.NewString()
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO workflow_attempts (
			id, stage_id, attempt_number, state, execution_backend,
			execution_ref, resource_profile, started_at, artifact_count, metrics_json,
			lease_owner, lease_token_hash, lease_expires_at, heartbeat_at
		) VALUES ($1, $2, $3, 'RUNNING', $4, $5, $6, $7, 0, '{}', $8, $9, $10, $7)
	`, attemptID, stageID, attemptNumber, temporalcontract.ExecutionBackend,
		request.ExecutionRef, request.Node.ResourceProfile, now, request.WorkerID, leaseTokenHash, expiresAt); err != nil {
		return AttemptClaim{}, fmt.Errorf("insert durable Attempt: %w", err)
	}

	result, err := tx.ExecContext(ctx, `
		UPDATE workflow_stages
		SET status = 'PROCESSING', version = version + 1, updated_at = $1
		WHERE id = $2 AND version = $3 AND status IN ('PENDING', 'RETRY_WAIT')
	`, now, stageID, stageVersion)
	if err != nil {
		return AttemptClaim{}, fmt.Errorf("transition Stage to PROCESSING: %w", err)
	}
	if rows, _ := result.RowsAffected(); rows != 1 {
		return AttemptClaim{}, ErrAttemptNotAdmitted
	}
	result, err = tx.ExecContext(ctx, `
		UPDATE workflow_workflows
		SET state = 'RUNNING', updated_at = $1
		WHERE id = $2 AND state IN ('QUEUED', 'RUNNING')
		  AND dispatch_enabled IS TRUE AND execution_backend = $3
	`, now, workflowID, temporalcontract.ExecutionBackend)
	if err != nil {
		return AttemptClaim{}, fmt.Errorf("transition Workflow to RUNNING: %w", err)
	}
	if rows, _ := result.RowsAffected(); rows != 1 {
		return AttemptClaim{}, ErrAttemptNotAdmitted
	}
	result, err = tx.ExecContext(ctx, `
		UPDATE workflow_jobs
		SET state = 'RUNNING', updated_at = $1, version = version + 1
		WHERE id = $2 AND version = $3 AND state IN ('QUEUED', 'RUNNING')
	`, now, request.Envelope.JobID, jobVersion)
	if err != nil {
		return AttemptClaim{}, fmt.Errorf("transition Job to RUNNING: %w", err)
	}
	if rows, _ := result.RowsAffected(); rows != 1 {
		return AttemptClaim{}, ErrAttemptNotAdmitted
	}

	payload, _ := json.Marshal(map[string]any{
		"attempt_number":    attemptNumber,
		"execution_backend": temporalcontract.ExecutionBackend,
		"execution_ref":     request.ExecutionRef,
		"resource_profile":  request.Node.ResourceProfile,
	})
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO workflow_events (
			id, job_id, workflow_id, stage_id, attempt_id,
			event_type, from_state, to_state, occurred_at, payload_json
		) VALUES ($1, $2, $3, $4, $5, 'STAGE_ATTEMPT_CLAIMED', $6, 'PROCESSING', $7, $8)
	`, uuid.NewString(), request.Envelope.JobID, workflowID, stageID,
		attemptID, stageState, now, string(payload)); err != nil {
		return AttemptClaim{}, fmt.Errorf("record Attempt admission event: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return AttemptClaim{}, fmt.Errorf("commit Attempt admission: %w", err)
	}

	return AttemptClaim{
		AttemptID:       attemptID,
		JobID:           request.Envelope.JobID,
		WorkflowID:      workflowID,
		StageID:         stageID,
		StageKey:        request.Node.StageKey,
		AttemptNumber:   attemptNumber,
		WorkerID:        request.WorkerID,
		ExecutionRef:    request.ExecutionRef,
		ResourceProfile: request.Node.ResourceProfile,
		LeaseToken:      leaseToken,
		LeaseExpiresAt:  expiresAt,
	}, nil
}

// RenewControlAttemptLease extends only a live, matching lease. It refuses to
// renew if a CPU pool becomes enabled or the Job/Stage is no longer runnable.
func (s *PostgresStore) RenewControlAttemptLease(ctx context.Context, claim AttemptClaim, ttl time.Duration) (time.Time, error) {
	if err := validateControlClaim(claim); err != nil {
		return time.Time{}, err
	}
	return s.renewAttemptLease(ctx, claim, ttl, false)
}

// RenewProcessAttemptLease extends a process lease only while its registered
// cgroup scope remains in REGISTERED state.
func (s *PostgresStore) RenewProcessAttemptLease(ctx context.Context, claim AttemptClaim, ttl time.Duration) (time.Time, error) {
	if err := validateProcessClaim(claim); err != nil {
		return time.Time{}, err
	}
	return s.renewAttemptLease(ctx, claim, ttl, true)
}

func (s *PostgresStore) renewAttemptLease(ctx context.Context, claim AttemptClaim, ttl time.Duration, requireScope bool) (time.Time, error) {
	if s == nil || s.db == nil {
		return time.Time{}, errors.New("PostgreSQL store is required")
	}
	if ttl < minAttemptLeaseTTL || ttl > maxAttemptLeaseTTL {
		return time.Time{}, fmt.Errorf("Attempt lease TTL must be between %s and %s", minAttemptLeaseTTL, maxAttemptLeaseTTL)
	}
	now := time.Now().UTC()
	expiresAt := now.Add(ttl)
	tx, err := s.db.BeginTx(ctx, &sql.TxOptions{Isolation: sql.LevelReadCommitted})
	if err != nil {
		return time.Time{}, fmt.Errorf("begin Attempt lease renewal: %w", err)
	}
	defer tx.Rollback()

	if _, err := tx.ExecContext(ctx, "LOCK TABLE workflow_capacity_pools IN SHARE MODE"); err != nil {
		return time.Time{}, fmt.Errorf("lock capacity pool policy: %w", err)
	}
	var capacityEnabled bool
	if err := tx.QueryRowContext(ctx, `
		SELECT EXISTS (
			SELECT 1 FROM workflow_capacity_pools
			WHERE pool_kind = 'CPU' AND enabled IS TRUE
		)
	`).Scan(&capacityEnabled); err != nil {
		return time.Time{}, fmt.Errorf("read CPU capacity policy: %w", err)
	}
	if capacityEnabled {
		return time.Time{}, ErrCapacityPolicyUnsupported
	}

	var stageState, workflowState, jobState string
	if err := tx.QueryRowContext(ctx, `
		SELECT s.status, w.state, j.state
		FROM workflow_stages AS s
		JOIN workflow_workflows AS w ON w.id = s.workflow_id
		JOIN workflow_jobs AS j ON j.id = w.job_id
		WHERE s.id = $1 AND s.workflow_id = $2 AND j.id = $3
		FOR UPDATE OF s
	`, claim.StageID, claim.WorkflowID, claim.JobID).Scan(&stageState, &workflowState, &jobState); err != nil {
		return time.Time{}, ErrAttemptLeaseLost
	}
	var attemptState, storedHash, storedProfile string
	var storedExpiry time.Time
	if err := tx.QueryRowContext(ctx, `
		SELECT state, lease_token_hash, lease_expires_at, resource_profile
		FROM workflow_attempts
		WHERE id = $1 AND stage_id = $2
		FOR UPDATE
	`, claim.AttemptID, claim.StageID).Scan(&attemptState, &storedHash, &storedExpiry, &storedProfile); err != nil {
		return time.Time{}, ErrAttemptLeaseLost
	}
	var lockedJobState string
	if err := tx.QueryRowContext(ctx, `
		SELECT state FROM workflow_jobs WHERE id = $1 FOR UPDATE
	`, claim.JobID).Scan(&lockedJobState); err != nil {
		return time.Time{}, ErrAttemptLeaseLost
	}
	if requireScope {
		var scopeState string
		if err := tx.QueryRowContext(ctx, `
			SELECT state FROM workflow_attempt_scope_ownership
			WHERE attempt_id = $1 AND worker_id = $2 AND lease_identity_sha256 = $3
			FOR UPDATE
		`, claim.AttemptID, claim.WorkerID, hashLeaseToken(claim.LeaseToken)).Scan(&scopeState); err != nil || scopeState != "REGISTERED" {
			return time.Time{}, ErrAttemptLeaseLost
		}
	}
	if stageState != "PROCESSING" || workflowState != "RUNNING" ||
		jobState != "RUNNING" || lockedJobState != "RUNNING" ||
		attemptState != "RUNNING" || !storedExpiry.After(now) ||
		storedHash != hashLeaseToken(claim.LeaseToken) || storedProfile != claim.ResourceProfile {
		return time.Time{}, ErrAttemptLeaseLost
	}
	result, err := tx.ExecContext(ctx, `
		UPDATE workflow_attempts
		SET lease_expires_at = $1, heartbeat_at = $2
		WHERE id = $3 AND stage_id = $4 AND state = 'RUNNING'
		  AND lease_owner = $5 AND lease_token_hash = $6
		  AND lease_expires_at > $2
	`, expiresAt, now, claim.AttemptID, claim.StageID, claim.WorkerID, storedHash)
	if err != nil {
		return time.Time{}, fmt.Errorf("renew Attempt lease: %w", err)
	}
	if rows, _ := result.RowsAffected(); rows != 1 {
		return time.Time{}, ErrAttemptLeaseLost
	}
	if err := tx.Commit(); err != nil {
		return time.Time{}, fmt.Errorf("commit Attempt lease renewal: %w", err)
	}
	return expiresAt, nil
}

func hashLeaseToken(token string) string {
	sum := sha256.Sum256([]byte(token))
	return hex.EncodeToString(sum[:])
}

func isProcessResourceProfile(profile string) bool {
	switch profile {
	case "probe", "thumbnail", "package", "transcode", "upload":
		return true
	default:
		return false
	}
}
