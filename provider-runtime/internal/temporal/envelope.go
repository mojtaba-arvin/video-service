package temporal

import (
	"errors"
	"fmt"
	"strings"

	"github.com/google/uuid"
)

const (
	EnvelopeSchemaVersion = 1
	WorkflowName           = "ProviderWorkflow"
	ExecutionBackend       = "temporal_go_v1"
)

type WorkflowEnvelope struct {
	SchemaVersion               int    `json:"schema_version"`
	JobID                       string `json:"job_id"`
	WorkflowID                  string `json:"workflow_id"`
	WorkflowName                string `json:"workflow_name"`
	WorkflowVersion             string `json:"workflow_version"`
	ExecutionPlanFingerprint    string `json:"execution_plan_fingerprint"`
	PlanOutputsSHA256           string `json:"plan_outputs_sha256"`
}

func (e WorkflowEnvelope) Validate() error {
	if e.SchemaVersion != EnvelopeSchemaVersion {
		return fmt.Errorf("unsupported Temporal envelope schema version %d", e.SchemaVersion)
	}
	for name, value := range map[string]string{
		"job_id": e.JobID,
		"workflow_id": e.WorkflowID,
		"workflow_name": e.WorkflowName,
		"workflow_version": e.WorkflowVersion,
	} {
		if strings.TrimSpace(value) == "" {
			return fmt.Errorf("Temporal envelope %s is required", name)
		}
	}
	if _, err := uuid.Parse(e.JobID); err != nil {
		return fmt.Errorf("Temporal envelope job_id must be a UUID: %w", err)
	}
	if _, err := uuid.Parse(e.WorkflowID); err != nil {
		return fmt.Errorf("Temporal envelope workflow_id must be a UUID: %w", err)
	}
	if !isSHA256(e.ExecutionPlanFingerprint) || !isSHA256(e.PlanOutputsSHA256) {
		return errors.New("Temporal envelope requires lowercase SHA-256 plan fingerprints")
	}
	return nil
}

func TemporalWorkflowID(workflowID string) string {
	return "video-provider:" + workflowID
}

func ActivityID(nodeID string) string {
	return "video-node:" + nodeID
}

func isSHA256(value string) bool {
	if len(value) != 64 || strings.ToLower(value) != value {
		return false
	}
	for _, character := range value {
		if !(character >= '0' && character <= '9') &&
			!(character >= 'a' && character <= 'f') {
			return false
		}
	}
	return true
}
