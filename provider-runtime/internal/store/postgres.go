package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"

	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/contract"
	temporalcontract "github.com/mojtaba-arvin/video-service/provider-runtime/internal/temporal"
)

var ErrWorkflowNotFound = errors.New("Temporal workflow not found")

type PostgresStore struct {
	db *sql.DB
}

type LoadedWorkflow struct {
	Envelope          temporalcontract.WorkflowEnvelope
	ExecutionPlan     json.RawMessage
	PlanOutputs       contract.PlanOutputs
	PlanOutputsSHA256 string
}

func NewPostgresStore(db *sql.DB) (*PostgresStore, error) {
	if db == nil {
		return nil, errors.New("PostgreSQL database handle is required")
	}
	return &PostgresStore{db: db}, nil
}

// LoadWorkflow reads the immutable accepted snapshots. The Temporal worker
// never reconstructs a plan from request metadata or accepts a caller payload
// as an alternative source of truth.
func (s *PostgresStore) LoadWorkflow(
	ctx context.Context,
	envelope temporalcontract.WorkflowEnvelope,
) (LoadedWorkflow, error) {
	if err := envelope.Validate(); err != nil {
		return LoadedWorkflow{}, err
	}

	var workflowID string
	var jobID string
	var workflowName string
	var workflowVersion string
	var executionPlanSchemaVersion int
	var executionPlanFingerprint string
	var executionPlanJSON []byte
	var executionBackend string
	var dispatchEnabled bool
	var planOutputsSchemaVersion int
	var planOutputsSHA256 string
	var planOutputsJSON []byte

	err := s.db.QueryRowContext(ctx, `
		SELECT
			w.id,
			w.job_id,
			w.name,
			w.workflow_version,
			w.execution_plan_schema_version,
			w.execution_plan_fingerprint,
			w.execution_plan_json,
			w.execution_backend,
			w.dispatch_enabled,
			p.schema_version,
			p.sha256,
			p.document_json
		FROM workflow_workflows AS w
		JOIN workflow_plan_outputs AS p ON p.workflow_id = w.id
		WHERE w.id = $1
	`, envelope.WorkflowID).Scan(
		&workflowID,
		&jobID,
		&workflowName,
		&workflowVersion,
		&executionPlanSchemaVersion,
		&executionPlanFingerprint,
		&executionPlanJSON,
		&executionBackend,
		&dispatchEnabled,
		&planOutputsSchemaVersion,
		&planOutputsSHA256,
		&planOutputsJSON,
	)
	if errors.Is(err, sql.ErrNoRows) {
		return LoadedWorkflow{}, ErrWorkflowNotFound
	}
	if err != nil {
		return LoadedWorkflow{}, fmt.Errorf("load immutable Workflow snapshots: %w", err)
	}

	if executionBackend != temporalcontract.ExecutionBackend || !dispatchEnabled {
		return LoadedWorkflow{}, errors.New(
			"Workflow is not admitted to the Go Temporal execution backend",
		)
	}
	if workflowID != envelope.WorkflowID ||
		jobID != envelope.JobID ||
		workflowName != envelope.WorkflowName ||
		workflowVersion != envelope.WorkflowVersion {
		return LoadedWorkflow{}, errors.New(
			"Temporal envelope identity does not match the persisted Workflow",
		)
	}
	if executionPlanSchemaVersion != 1 || planOutputsSchemaVersion != 2 {
		return LoadedWorkflow{}, errors.New("unsupported persisted plan schema version")
	}
	if executionPlanFingerprint != envelope.ExecutionPlanFingerprint ||
		planOutputsSHA256 != envelope.PlanOutputsSHA256 {
		return LoadedWorkflow{}, errors.New(
			"Temporal envelope fingerprints do not match persisted plan records",
		)
	}

	var planIdentity struct {
		SchemaVersion   int    `json:"schema_version"`
		JobID           string `json:"job_id"`
		WorkflowName    string `json:"workflow_name"`
		WorkflowVersion string `json:"workflow_version"`
	}
	if err := json.Unmarshal(executionPlanJSON, &planIdentity); err != nil {
		return LoadedWorkflow{}, fmt.Errorf("decode persisted ExecutionPlan identity: %w", err)
	}
	if planIdentity.SchemaVersion != executionPlanSchemaVersion ||
		planIdentity.JobID != jobID ||
		planIdentity.WorkflowName != workflowName ||
		planIdentity.WorkflowVersion != workflowVersion {
		return LoadedWorkflow{}, errors.New(
			"persisted ExecutionPlan identity does not match the Workflow row",
		)
	}

	executionPlanDigest, err := contract.SHA256CanonicalExecutionPlan(executionPlanJSON)
	if err != nil {
		return LoadedWorkflow{}, fmt.Errorf("canonicalize persisted ExecutionPlan: %w", err)
	}
	if executionPlanDigest != executionPlanFingerprint {
		return LoadedWorkflow{}, errors.New("persisted ExecutionPlan fingerprint mismatch")
	}

	planOutputs, planOutputsDigest, err := contract.ValidatePlanOutputs(
		planOutputsJSON,
		jobID,
		workflowName,
		workflowVersion,
	)
	if err != nil {
		return LoadedWorkflow{}, fmt.Errorf("validate persisted PlanOutputs: %w", err)
	}
	if planOutputsDigest != planOutputsSHA256 {
		return LoadedWorkflow{}, errors.New("persisted PlanOutputs SHA-256 mismatch")
	}
	if err := contract.ValidatePlanOutputsAgainstExecutionPlan(
		planOutputs,
		executionPlanJSON,
	); err != nil {
		return LoadedWorkflow{}, fmt.Errorf("bind PlanOutputs to ExecutionPlan: %w", err)
	}

	return LoadedWorkflow{
		Envelope:          envelope,
		ExecutionPlan:     append(json.RawMessage(nil), executionPlanJSON...),
		PlanOutputs:       planOutputs,
		PlanOutputsSHA256: planOutputsDigest,
	}, nil
}

func (s *PostgresStore) CancellationRequested(
	ctx context.Context,
	jobID string,
) (bool, error) {
	var state string
	err := s.db.QueryRowContext(
		ctx,
		"SELECT state FROM workflow_jobs WHERE id = $1",
		jobID,
	).Scan(&state)
	if errors.Is(err, sql.ErrNoRows) {
		return false, ErrWorkflowNotFound
	}
	if err != nil {
		return false, fmt.Errorf("read Job cancellation state: %w", err)
	}
	return state == "CANCEL_REQUESTED" || state == "CANCELLED", nil
}
