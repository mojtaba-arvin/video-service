package temporal

import (
	"encoding/json"

	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/contract"
)

// WorkflowSnapshot contains only immutable provider-owned snapshots loaded
// by an Activity. Workflow code never reconstructs plans from caller metadata.
type WorkflowSnapshot struct {
	Envelope          WorkflowEnvelope     `json:"envelope"`
	ExecutionPlan     json.RawMessage      `json:"execution_plan"`
	PlanOutputs       contract.PlanOutputs `json:"plan_outputs"`
	PlanOutputsSHA256 string               `json:"plan_outputs_sha256"`
}
