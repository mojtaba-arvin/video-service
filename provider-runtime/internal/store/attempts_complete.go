package store

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net/url"
	"strings"
	"time"

	"github.com/google/uuid"
)

var ErrArtifactConflict = errors.New("validation artifact conflicts with the immutable Attempt output")

type ControlAttemptCompletion struct {
	Claim            AttemptClaim
	ValidationReport json.RawMessage
	Metrics          json.RawMessage
}

type ControlAttemptFailure struct {
	Claim     AttemptClaim
	Retryable bool
	Cancelled bool
	ErrorCode string
	Metrics   json.RawMessage
}

func (s *PostgresStore) CompleteControlAttempt(ctx context.Context, completion ControlAttemptCompletion) error {
	return s.completeAttempt(ctx, completion, false)
}

// CompleteProcessAttempt only succeeds after the Attempt's cgroup scope has
// reached CLEANED with a verified immutable termination receipt.
func (s *PostgresStore) CompleteProcessAttempt(ctx context.Context, completion ControlAttemptCompletion) error {
	return s.completeAttempt(ctx, completion, true)
}

func (s *PostgresStore) completeAttempt(ctx context.Context, completion ControlAttemptCompletion, process bool) error {
	if s == nil || s.db == nil {
		return errors.New("PostgreSQL store is required")
	}
	if process {
		if err := validateProcessClaim(completion.Claim); err != nil {
			return err
		}
	} else if err := validateControlClaim(completion.Claim); err != nil {
		return err
	}
	reportJSON, _, err := canonicalJSONObject(completion.ValidationReport)
	if err != nil {
		return fmt.Errorf("validation report: %w", err)
	}
	var reportStatus struct {
		Valid  bool              `json:"valid"`
		Errors []json.RawMessage `json:"errors"`
	}
	if err := json.Unmarshal(reportJSON, &reportStatus); err != nil {
		return fmt.Errorf("decode validation report: %w", err)
	}
	if !reportStatus.Valid || reportStatus.Errors == nil || len(reportStatus.Errors) != 0 {
		return errors.New("only a successful validation report with an empty errors array can complete a Stage")
	}
	metrics, err := canonicalMetrics(completion.Metrics)
	if err != nil {
		return fmt.Errorf("Attempt metrics: %w", err)
	}

	now := time.Now().UTC()
	tx, err := s.db.BeginTx(ctx, &sql.TxOptions{Isolation: sql.LevelReadCommitted})
	if err != nil {
		return fmt.Errorf("begin Attempt completion: %w", err)
	}
	defer tx.Rollback()

	var stageState string
	var stageVersion int64
	if err := tx.QueryRowContext(ctx, `
		SELECT status, version
		FROM workflow_stages
		WHERE id = $1 AND workflow_id = $2
		FOR UPDATE
	`, completion.Claim.StageID, completion.Claim.WorkflowID).Scan(&stageState, &stageVersion); err != nil {
		return fmt.Errorf("lock provider Stage: %w", err)
	}
	var attemptState, storedHash, leaseOwner, executionRef, storedProfile string
	var startedAt, leaseExpiresAt time.Time
	var artifactCount int
	if err := tx.QueryRowContext(ctx, `
		SELECT state, started_at, lease_token_hash, lease_expires_at,
		       lease_owner, execution_ref, artifact_count, resource_profile
		FROM workflow_attempts
		WHERE id = $1 AND stage_id = $2
		FOR UPDATE
	`, completion.Claim.AttemptID, completion.Claim.StageID).Scan(
		&attemptState, &startedAt, &storedHash, &leaseExpiresAt,
		&leaseOwner, &executionRef, &artifactCount, &storedProfile,
	); err != nil {
		return fmt.Errorf("lock provider Attempt: %w", err)
	}
	var jobState string
	if err := tx.QueryRowContext(ctx, `
		SELECT state FROM workflow_jobs WHERE id = $1 FOR UPDATE
	`, completion.Claim.JobID).Scan(&jobState); err != nil {
		return fmt.Errorf("lock provider Job: %w", err)
	}
	if attemptState == "SUCCEEDED" {
		return nil
	}
	if attemptState != "RUNNING" || jobState != "RUNNING" {
		return ErrAttemptNotAdmitted
	}
	if err := assertLiveAttemptLease(completion.Claim, storedHash, leaseOwner, executionRef, leaseExpiresAt, now); err != nil {
		return err
	}
	if storedProfile != completion.Claim.ResourceProfile {
		return ErrAttemptLeaseLost
	}
	if process {
		if err := requireProcessScopeCleaned(ctx, tx, completion.Claim); err != nil {
			return err
		}
	}
	if stageState != "PROCESSING" && stageState != "VALIDATED" {
		return ErrAttemptNotAdmitted
	}

	checksum := sha256Hex(reportJSON)
	artifactID := ""
	idempotent := stageState == "VALIDATED"
	if idempotent {
		artifactID, err = existingValidationArtifact(ctx, tx, completion.Claim, checksum, reportJSON)
		if err != nil {
			return err
		}
	} else {
		artifactID, err = insertValidationArtifact(ctx, tx, completion.Claim, reportJSON, checksum, now)
		if err != nil {
			return err
		}
		outputContract, _ := json.Marshal(map[string]json.RawMessage{"validation": reportJSON})
		result, err := tx.ExecContext(ctx, `
			UPDATE workflow_stages
			SET status = 'VALIDATED', output_contract_json = $1,
			    version = version + 1, updated_at = $2
			WHERE id = $3 AND workflow_id = $4 AND version = $5
			  AND status = 'PROCESSING'
		`, string(outputContract), now, completion.Claim.StageID,
			completion.Claim.WorkflowID, stageVersion)
		if err != nil {
			return fmt.Errorf("persist Stage validation: %w", err)
		}
		if rows, _ := result.RowsAffected(); rows != 1 {
			return ErrAttemptNotAdmitted
		}
	}

	durationMS := now.Sub(startedAt).Milliseconds()
	if durationMS < 0 {
		durationMS = 0
	}
	metrics["duration_ms"] = durationMS
	metricsJSON, err := json.Marshal(metrics)
	if err != nil {
		return fmt.Errorf("encode Attempt metrics: %w", err)
	}
	cpuSeconds, err := metricFloat(metrics, "cpu_seconds")
	if err != nil {
		return err
	}
	peakMemory, err := metricInt64(metrics, "peak_memory_bytes")
	if err != nil {
		return err
	}
	inputBytes, err := metricInt64(metrics, "input_bytes")
	if err != nil {
		return err
	}
	outputBytes, err := metricInt64(metrics, "output_bytes")
	if err != nil {
		return err
	}
	result, err := tx.ExecContext(ctx, `
		UPDATE workflow_attempts
		SET state = 'SUCCEEDED', finished_at = $1, duration_ms = $2,
		    artifact_count = GREATEST(artifact_count, 1), metrics_json = $3,
		    cpu_seconds = $4, peak_memory_bytes = $5, input_bytes = $6,
		    output_bytes = $7, error_code = NULL, error_message = NULL,
		    lease_owner = NULL, lease_token_hash = NULL,
		    lease_expires_at = NULL, heartbeat_at = NULL
		WHERE id = $8 AND stage_id = $9 AND state = 'RUNNING'
		  AND lease_owner = $10 AND lease_token_hash = $11
		  AND lease_expires_at > $1
	`, now, durationMS, string(metricsJSON), cpuSeconds, peakMemory,
		inputBytes, outputBytes, completion.Claim.AttemptID,
		completion.Claim.StageID, completion.Claim.WorkerID, storedHash)
	if err != nil {
		return fmt.Errorf("complete provider Attempt: %w", err)
	}
	if rows, _ := result.RowsAffected(); rows != 1 {
		return ErrAttemptLeaseLost
	}
	if !idempotent {
		if err := insertWorkflowEvent(ctx, tx, completion.Claim, "STAGE_VALIDATED",
			"PROCESSING", "VALIDATED", now, map[string]any{
				"report_valid": true, "error_count": 0,
			}); err != nil {
			return err
		}
	}
	if err := insertWorkflowEvent(ctx, tx, completion.Claim,
		"STAGE_PROCESSING_ATTEMPT_COMPLETED", "RUNNING", "SUCCEEDED", now,
		map[string]any{
			"validation_artifact_id":       artifactID,
			"idempotent_validation_replay": idempotent,
		}); err != nil {
		return err
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit provider Attempt completion: %w", err)
	}
	return nil
}

func (s *PostgresStore) FailControlAttempt(ctx context.Context, failure ControlAttemptFailure) error {
	return s.failAttempt(ctx, failure, false)
}

// FailProcessAttempt persists a process failure only after termination has
// been receipted and the cgroup removed, or after an unadmitted scope is
// durably marked MISSING.
func (s *PostgresStore) FailProcessAttempt(ctx context.Context, failure ControlAttemptFailure) error {
	return s.failAttempt(ctx, failure, true)
}

func (s *PostgresStore) failAttempt(ctx context.Context, failure ControlAttemptFailure, process bool) error {
	if s == nil || s.db == nil {
		return errors.New("PostgreSQL store is required")
	}
	if process {
		if err := validateProcessClaim(failure.Claim); err != nil {
			return err
		}
	} else if err := validateControlClaim(failure.Claim); err != nil {
		return err
	}
	if failure.Retryable && failure.Cancelled {
		return errors.New("an Attempt failure cannot be both retryable and cancelled")
	}
	metrics, err := canonicalMetrics(failure.Metrics)
	if err != nil {
		return fmt.Errorf("Attempt metrics: %w", err)
	}
	errorCode := safeErrorCode(failure.ErrorCode)
	now := time.Now().UTC()
	tx, err := s.db.BeginTx(ctx, &sql.TxOptions{Isolation: sql.LevelReadCommitted})
	if err != nil {
		return fmt.Errorf("begin Attempt failure transition: %w", err)
	}
	defer tx.Rollback()

	var stageState string
	var stageVersion int64
	if err := tx.QueryRowContext(ctx, `
		SELECT status, version
		FROM workflow_stages
		WHERE id = $1 AND workflow_id = $2
		FOR UPDATE
	`, failure.Claim.StageID, failure.Claim.WorkflowID).Scan(&stageState, &stageVersion); err != nil {
		return fmt.Errorf("lock provider Stage: %w", err)
	}
	var attemptState, storedHash, leaseOwner, executionRef, storedProfile string
	var startedAt, leaseExpiresAt time.Time
	if err := tx.QueryRowContext(ctx, `
		SELECT state, started_at, lease_token_hash, lease_expires_at,
		       lease_owner, execution_ref, resource_profile
		FROM workflow_attempts
		WHERE id = $1 AND stage_id = $2
		FOR UPDATE
	`, failure.Claim.AttemptID, failure.Claim.StageID).Scan(
		&attemptState, &startedAt, &storedHash, &leaseExpiresAt,
		&leaseOwner, &executionRef, &storedProfile,
	); err != nil {
		return fmt.Errorf("lock provider Attempt: %w", err)
	}
	var jobState string
	if err := tx.QueryRowContext(ctx, `
		SELECT state FROM workflow_jobs WHERE id = $1 FOR UPDATE
	`, failure.Claim.JobID).Scan(&jobState); err != nil {
		return fmt.Errorf("lock provider Job: %w", err)
	}
	switch attemptState {
	case "RETRYABLE", "FAILED", "CANCELLED", "SUCCEEDED":
		return nil
	case "RUNNING":
	default:
		return ErrAttemptNotAdmitted
	}
	if storedProfile != failure.Claim.ResourceProfile {
		return ErrAttemptLeaseLost
	}
	if failure.Cancelled {
		if (jobState != "CANCEL_REQUESTED" && jobState != "CANCELLED") ||
			(stageState != "PROCESSING" && stageState != "CANCEL_REQUESTED") {
			return ErrAttemptNotAdmitted
		}
	} else if jobState != "RUNNING" || stageState != "PROCESSING" {
		return ErrAttemptNotAdmitted
	}
	if err := assertLiveAttemptLease(failure.Claim, storedHash, leaseOwner, executionRef, leaseExpiresAt, now); err != nil {
		return err
	}
	if process {
		if err := requireProcessScopeTerminal(ctx, tx, failure.Claim); err != nil {
			return err
		}
	}

	durationMS := now.Sub(startedAt).Milliseconds()
	if durationMS < 0 {
		durationMS = 0
	}
	metrics["duration_ms"] = durationMS
	metricsJSON, err := json.Marshal(metrics)
	if err != nil {
		return fmt.Errorf("encode Attempt metrics: %w", err)
	}
	cpuSeconds, err := metricFloat(metrics, "cpu_seconds")
	if err != nil {
		return err
	}
	peakMemory, err := metricInt64(metrics, "peak_memory_bytes")
	if err != nil {
		return err
	}
	inputBytes, err := metricInt64(metrics, "input_bytes")
	if err != nil {
		return err
	}
	outputBytes, err := metricInt64(metrics, "output_bytes")
	if err != nil {
		return err
	}
	attemptTarget, stageTarget := "FAILED", "FAILED"
	eventType := "STAGE_FAILED"
	if failure.Cancelled {
		attemptTarget, stageTarget = "CANCELLED", "CANCELLED"
		eventType = "STAGE_CANCELLED"
	} else if failure.Retryable {
		attemptTarget, stageTarget = "RETRYABLE", "RETRY_WAIT"
		eventType = "ATTEMPT_RETRYABLE"
	}
	result, err := tx.ExecContext(ctx, `
		UPDATE workflow_attempts
		SET state = $1, finished_at = $2, duration_ms = $3,
		    metrics_json = $4, cpu_seconds = $5, peak_memory_bytes = $6,
		    input_bytes = $7, output_bytes = $8, error_code = $9,
		    error_message = 'provider Activity failed (details redacted)',
		    lease_owner = NULL, lease_token_hash = NULL,
		    lease_expires_at = NULL, heartbeat_at = NULL
		WHERE id = $10 AND stage_id = $11 AND state = 'RUNNING'
		  AND lease_owner = $12 AND lease_token_hash = $13
		  AND lease_expires_at > $2
	`, attemptTarget, now, durationMS, string(metricsJSON), cpuSeconds,
		peakMemory, inputBytes, outputBytes, errorCode, failure.Claim.AttemptID,
		failure.Claim.StageID, failure.Claim.WorkerID, storedHash)
	if err != nil {
		return fmt.Errorf("persist failed Attempt: %w", err)
	}
	if rows, _ := result.RowsAffected(); rows != 1 {
		return ErrAttemptLeaseLost
	}
	result, err = tx.ExecContext(ctx, `
		UPDATE workflow_stages
		SET status = $1, version = version + 1, updated_at = $2
		WHERE id = $3 AND workflow_id = $4 AND version = $5
		  AND status = $6
	`, stageTarget, now, failure.Claim.StageID, failure.Claim.WorkflowID,
		stageVersion, stageState)
	if err != nil {
		return fmt.Errorf("transition failed Stage: %w", err)
	}
	if rows, _ := result.RowsAffected(); rows != 1 {
		return ErrAttemptNotAdmitted
	}
	// Workflow/Job terminalization belongs to the Temporal Workflow reconciler.
	// A Stage failure must not mark the parent terminal while sibling Activities
	// may still own live Attempts; cancellation and terminal reconciliation are
	// handled by the parent runtime integration.
	if err := insertWorkflowEvent(ctx, tx, failure.Claim, eventType,
		stageState, stageTarget, now, map[string]any{"error_code": errorCode}); err != nil {
		return err
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit Attempt failure transition: %w", err)
	}
	return nil
}

func validateProcessClaim(claim AttemptClaim) error {
	if !isProcessResourceProfile(claim.ResourceProfile) || claim.AttemptID == "" ||
		claim.JobID == "" || claim.WorkflowID == "" || claim.StageID == "" ||
		claim.StageKey == "" || claim.WorkerID == "" || claim.ExecutionRef == "" ||
		claim.LeaseToken == "" {
		return ErrAttemptLeaseLost
	}
	return nil
}

func requireProcessScopeCleaned(ctx context.Context, tx *sql.Tx, claim AttemptClaim) error {
	var state string
	var receiptExists bool
	if err := tx.QueryRowContext(ctx, `
		SELECT scope.state, EXISTS (
			SELECT 1 FROM workflow_attempt_termination_receipts AS receipt
			WHERE receipt.attempt_id = scope.attempt_id
		)
		FROM workflow_attempt_scope_ownership AS scope
		WHERE scope.attempt_id = $1 AND scope.worker_id = $2
		  AND scope.lease_identity_sha256 = $3
		FOR UPDATE OF scope
	`, claim.AttemptID, claim.WorkerID, hashLeaseToken(claim.LeaseToken)).Scan(&state, &receiptExists); err != nil {
		return ErrScopeReceiptRequired
	}
	if state != "CLEANED" || !receiptExists {
		return ErrScopeReceiptRequired
	}
	return nil
}

func requireProcessScopeTerminal(ctx context.Context, tx *sql.Tx, claim AttemptClaim) error {
	var state string
	var receiptExists bool
	if err := tx.QueryRowContext(ctx, `
		SELECT scope.state, EXISTS (
			SELECT 1 FROM workflow_attempt_termination_receipts AS receipt
			WHERE receipt.attempt_id = scope.attempt_id
		)
		FROM workflow_attempt_scope_ownership AS scope
		WHERE scope.attempt_id = $1 AND scope.worker_id = $2
		  AND scope.lease_identity_sha256 = $3
		FOR UPDATE OF scope
	`, claim.AttemptID, claim.WorkerID, hashLeaseToken(claim.LeaseToken)).Scan(&state, &receiptExists); err != nil {
		return ErrScopeReceiptRequired
	}
	if !((state == "CLEANED" && receiptExists) || (state == "MISSING" && !receiptExists)) {
		return ErrScopeReceiptRequired
	}
	return nil
}

func validateControlClaim(claim AttemptClaim) error {
	if claim.ResourceProfile != "control" || claim.AttemptID == "" ||
		claim.JobID == "" || claim.WorkflowID == "" || claim.StageID == "" ||
		claim.StageKey == "" || claim.WorkerID == "" || claim.ExecutionRef == "" ||
		claim.LeaseToken == "" {
		return ErrAttemptLeaseLost
	}
	return nil
}

func assertLiveAttemptLease(claim AttemptClaim, storedHash, leaseOwner, executionRef string, expiresAt, now time.Time) error {
	if storedHash != hashLeaseToken(claim.LeaseToken) ||
		leaseOwner != claim.WorkerID || executionRef != claim.ExecutionRef ||
		!expiresAt.After(now) {
		return ErrAttemptLeaseLost
	}
	return nil
}

func canonicalJSONObject(raw json.RawMessage) ([]byte, map[string]any, error) {
	if len(raw) == 0 {
		raw = json.RawMessage("{}")
	}
	var value map[string]any
	if err := json.Unmarshal(raw, &value); err != nil || value == nil {
		return nil, nil, errors.New("must be a JSON object")
	}
	if err := rejectSensitiveKeys(value); err != nil {
		return nil, nil, err
	}
	canonical, err := json.Marshal(value)
	return canonical, value, err
}

func canonicalMetrics(raw json.RawMessage) (map[string]any, error) {
	_, value, err := canonicalJSONObject(raw)
	return value, err
}

func rejectSensitiveKeys(value any) error {
	switch item := value.(type) {
	case map[string]any:
		for key, child := range item {
			lower := strings.ToLower(key)
			for _, marker := range []string{"secret", "token", "password", "credential", "authorization", "cookie", "api_key", "private_key"} {
				if strings.Contains(lower, marker) {
					return fmt.Errorf("sensitive metric/report field %q is not permitted", key)
				}
			}
			if err := rejectSensitiveKeys(child); err != nil {
				return err
			}
		}
	case []any:
		for _, child := range item {
			if err := rejectSensitiveKeys(child); err != nil {
				return err
			}
		}
	}
	return nil
}

func metricFloat(metrics map[string]any, key string) (any, error) {
	value, exists := metrics[key]
	if !exists || value == nil {
		return nil, nil
	}
	number, ok := value.(float64)
	if !ok || math.IsNaN(number) || math.IsInf(number, 0) || number < 0 {
		return nil, fmt.Errorf("metric %s must be a finite non-negative number", key)
	}
	return number, nil
}

func metricInt64(metrics map[string]any, key string) (any, error) {
	value, exists := metrics[key]
	if !exists || value == nil {
		return nil, nil
	}
	number, ok := value.(float64)
	if !ok || math.IsNaN(number) || math.IsInf(number, 0) ||
		number < 0 || math.Trunc(number) != number || number > math.MaxInt64 {
		return nil, fmt.Errorf("metric %s must be a non-negative integer", key)
	}
	return int64(number), nil
}

func safeErrorCode(value string) string {
	value = strings.ToUpper(strings.TrimSpace(value))
	var builder strings.Builder
	underscore := false
	for _, character := range value {
		if (character >= 'A' && character <= 'Z') || (character >= '0' && character <= '9') {
			builder.WriteRune(character)
			underscore = false
		} else if !underscore && builder.Len() > 0 {
			builder.WriteByte('_')
			underscore = true
		}
	}
	result := strings.Trim(builder.String(), "_")
	if result == "" {
		return "ACTIVITY_FAILED"
	}
	if len(result) > 128 {
		return result[:128]
	}
	return result
}

func insertValidationArtifact(ctx context.Context, tx *sql.Tx, claim AttemptClaim, report []byte, checksum string, now time.Time) (string, error) {
	artifactID := uuid.NewString()
	uri := fmt.Sprintf("workflow://jobs/%s/stages/%s/attempts/%s/validation-report",
		claim.JobID, url.PathEscape(claim.StageKey), claim.AttemptID)
	err := tx.QueryRowContext(ctx, `
		INSERT INTO workflow_artifacts (
			id, job_id, stage_id, attempt_id, artifact_type, logical_name,
			uri, media_type, size_bytes, checksum_sha256, status,
			metadata_json, created_at
		) VALUES ($1, $2, $3, $4, 'validation_report', 'validation-report',
		          $5, 'application/json', $6, $7, 'AVAILABLE', $8, $9)
		ON CONFLICT (stage_id, attempt_id, logical_name) DO NOTHING
		RETURNING id
	`, artifactID, claim.JobID, claim.StageID, claim.AttemptID,
		uri, int64(len(report)), checksum, string(report), now).Scan(&artifactID)
	if err == nil {
		return artifactID, nil
	}
	if !errors.Is(err, sql.ErrNoRows) {
		return "", fmt.Errorf("insert validation artifact: %w", err)
	}
	return existingValidationArtifact(ctx, tx, claim, checksum, report)
}

func existingValidationArtifact(ctx context.Context, tx *sql.Tx, claim AttemptClaim, checksum string, report []byte) (string, error) {
	var artifactID string
	var storedChecksum sql.NullString
	var storedMetadata []byte
	if err := tx.QueryRowContext(ctx, `
		SELECT id, checksum_sha256, metadata_json
		FROM workflow_artifacts
		WHERE stage_id = $1 AND attempt_id = $2 AND logical_name = 'validation-report'
	`, claim.StageID, claim.AttemptID).Scan(&artifactID, &storedChecksum, &storedMetadata); err != nil {
		return "", ErrArtifactConflict
	}
	if storedChecksum.Valid && storedChecksum.String != checksum {
		return "", ErrArtifactConflict
	}
	if !storedChecksum.Valid {
		canonicalStored, _, err := canonicalJSONObject(storedMetadata)
		if err != nil || string(canonicalStored) != string(report) {
			return "", ErrArtifactConflict
		}
	}
	return artifactID, nil
}

func insertWorkflowEvent(ctx context.Context, tx *sql.Tx, claim AttemptClaim, eventType, fromState, toState string, now time.Time, payload map[string]any) error {
	payloadJSON, err := json.Marshal(payload)
	if err != nil {
		return fmt.Errorf("encode Workflow event: %w", err)
	}
	_, err = tx.ExecContext(ctx, `
		INSERT INTO workflow_events (
			id, job_id, workflow_id, stage_id, attempt_id,
			event_type, from_state, to_state, occurred_at, payload_json
		) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
	`, uuid.NewString(), claim.JobID, claim.WorkflowID, claim.StageID,
		claim.AttemptID, eventType, fromState, toState, now, string(payloadJSON))
	if err != nil {
		return fmt.Errorf("record Workflow event %s: %w", eventType, err)
	}
	return nil
}

func sha256Hex(value []byte) string {
	sum := sha256.Sum256(value)
	return hex.EncodeToString(sum[:])
}
