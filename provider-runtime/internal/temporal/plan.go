package temporal

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"sort"
	"strings"

	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/temporal/queues"
)

const MaxExecutionPlanNodes = 500

type ExecutionPlan struct {
	SchemaVersion   int             `json:"schema_version"`
	WorkflowName    string          `json:"workflow_name"`
	WorkflowVersion string          `json:"workflow_version"`
	JobID           string          `json:"job_id"`
	Nodes           []ExecutionNode `json:"nodes"`
}

type ExecutionNode struct {
	NodeID          string                     `json:"node_id"`
	Operation       string                     `json:"operation"`
	StageKey        string                     `json:"stage_key"`
	DependsOn       []string                   `json:"depends_on"`
	Parameters      map[string]json.RawMessage `json:"parameters"`
	RetryPolicy     NodeRetryPolicy            `json:"retry_policy"`
	ResourceProfile string                     `json:"resource_profile"`
	InputContract   json.RawMessage            `json:"input_contract,omitempty"`
}

type NodeRetryPolicy struct {
	MaxAttempts         int     `json:"max_attempts"`
	Backoff             string  `json:"backoff"`
	InitialDelaySeconds float64 `json:"initial_delay_seconds"`
	MaxDelaySeconds     float64 `json:"max_delay_seconds"`
}

// ParseExecutionPlan validates persisted identity, supported operations,
// dependency references and DAG topology. The returned order is deterministic.
func ParseExecutionPlan(raw []byte, envelope WorkflowEnvelope) ([]ExecutionNode, error) {
	if err := envelope.Validate(); err != nil {
		return nil, fmt.Errorf("validate workflow envelope: %w", err)
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	var plan ExecutionPlan
	if err := decoder.Decode(&plan); err != nil {
		return nil, fmt.Errorf("decode persisted ExecutionPlan: %w", err)
	}
	var trailing any
	if err := decoder.Decode(&trailing); !errors.Is(err, io.EOF) {
		return nil, errors.New("ExecutionPlan contains trailing JSON values")
	}
	if plan.SchemaVersion != 1 || plan.JobID != envelope.JobID ||
		plan.WorkflowName != envelope.WorkflowName ||
		plan.WorkflowVersion != envelope.WorkflowVersion {
		return nil, errors.New("ExecutionPlan identity or schema version does not match the envelope")
	}
	if len(plan.Nodes) == 0 || len(plan.Nodes) > MaxExecutionPlanNodes {
		return nil, fmt.Errorf("ExecutionPlan must contain 1..%d nodes", MaxExecutionPlanNodes)
	}

	indices := make(map[string]int, len(plan.Nodes))
	stageKeys := make(map[string]struct{}, len(plan.Nodes))
	for index, node := range plan.Nodes {
		if node.NodeID == "" || len(node.NodeID) > 128 {
			return nil, fmt.Errorf("ExecutionPlan node %d has an invalid node_id", index)
		}
		if _, exists := indices[node.NodeID]; exists {
			return nil, fmt.Errorf("ExecutionPlan contains duplicate node_id %q", node.NodeID)
		}
		indices[node.NodeID] = index
		if node.StageKey == "" || len(node.StageKey) > 128 {
			return nil, fmt.Errorf("ExecutionPlan node %q has an invalid stage_key", node.NodeID)
		}
		if _, exists := stageKeys[node.StageKey]; exists {
			return nil, fmt.Errorf("ExecutionPlan contains duplicate stage_key %q", node.StageKey)
		}
		stageKeys[node.StageKey] = struct{}{}
		if node.Parameters == nil {
			return nil, fmt.Errorf("ExecutionPlan node %q parameters must be an object", node.NodeID)
		}
		if node.DependsOn == nil {
			return nil, fmt.Errorf("ExecutionPlan node %q depends_on must be an array", node.NodeID)
		}
		if err := validatePlanParameters(node.Parameters); err != nil {
			return nil, fmt.Errorf("ExecutionPlan node %q parameters: %w", node.NodeID, err)
		}
		if _, err := queues.QueueForOperation(node.Operation); err != nil {
			return nil, fmt.Errorf("ExecutionPlan node %q: %w", node.NodeID, err)
		}
		if !validResourceProfile(node.ResourceProfile) {
			return nil, fmt.Errorf("ExecutionPlan node %q has unsupported resource profile %q", node.NodeID, node.ResourceProfile)
		}
		if err := node.RetryPolicy.Validate(); err != nil {
			return nil, fmt.Errorf("ExecutionPlan node %q retry policy: %w", node.NodeID, err)
		}
		if len(node.DependsOn) > 100 {
			return nil, fmt.Errorf("ExecutionPlan node %q has too many dependencies", node.NodeID)
		}
	}

	indegree := make([]int, len(plan.Nodes))
	children := make([][]int, len(plan.Nodes))
	for index, node := range plan.Nodes {
		seen := make(map[string]struct{}, len(node.DependsOn))
		for _, dependency := range node.DependsOn {
			if dependency == node.NodeID {
				return nil, fmt.Errorf("ExecutionPlan node %q depends on itself", node.NodeID)
			}
			if _, duplicate := seen[dependency]; duplicate {
				return nil, fmt.Errorf("ExecutionPlan node %q repeats dependency %q", node.NodeID, dependency)
			}
			seen[dependency] = struct{}{}
			parentIndex, exists := indices[dependency]
			if !exists {
				return nil, fmt.Errorf("ExecutionPlan node %q references missing dependency %q", node.NodeID, dependency)
			}
			indegree[index]++
			children[parentIndex] = append(children[parentIndex], index)
		}
	}

	ready := make([]int, 0, len(plan.Nodes))
	for index, count := range indegree {
		if count == 0 {
			ready = append(ready, index)
		}
	}
	ordered := make([]ExecutionNode, 0, len(plan.Nodes))
	for len(ready) > 0 {
		sort.Ints(ready)
		index := ready[0]
		ready = ready[1:]
		ordered = append(ordered, plan.Nodes[index])
		for _, child := range children[index] {
			indegree[child]--
			if indegree[child] == 0 {
				ready = append(ready, child)
			}
		}
	}
	if len(ordered) != len(plan.Nodes) {
		return nil, errors.New("ExecutionPlan contains a dependency cycle")
	}
	return ordered, nil
}

func (p NodeRetryPolicy) Validate() error {
	if p.MaxAttempts < 1 || p.MaxAttempts > 20 {
		return errors.New("max_attempts must be between 1 and 20")
	}
	if p.Backoff != "fixed" && p.Backoff != "exponential" {
		return errors.New("backoff must be fixed or exponential")
	}
	if math.IsNaN(p.InitialDelaySeconds) || math.IsInf(p.InitialDelaySeconds, 0) ||
		math.IsNaN(p.MaxDelaySeconds) || math.IsInf(p.MaxDelaySeconds, 0) ||
		p.InitialDelaySeconds < 0 || p.MaxDelaySeconds < p.InitialDelaySeconds {
		return errors.New("retry delays must be finite, non-negative and ordered")
	}
	return nil
}

func validResourceProfile(value string) bool {
	switch value {
	case "control", "probe", "thumbnail", "package", "transcode", "upload":
		return true
	default:
		return false
	}
}

var sensitiveParameterKeys = map[string]struct{}{
	"webhook_url": {}, "callback_url": {}, "signed_url": {},
	"authorization": {}, "bearer_token": {}, "access_key": {},
	"access_key_id": {}, "secret": {}, "secret_key": {},
	"secret_access_key": {}, "password": {}, "credential": {},
	"credentials": {}, "token": {}, "api_key": {}, "private_key": {},
	"client_secret": {}, "access_token": {}, "refresh_token": {},
}

func validatePlanParameters(parameters map[string]json.RawMessage) error {
	for key, raw := range parameters {
		var value any
		if err := json.Unmarshal(raw, &value); err != nil {
			return fmt.Errorf("parameter %q is invalid JSON: %w", key, err)
		}
		if err := validateParameterValue(key, value); err != nil {
			return err
		}
	}
	return nil
}

func validateParameterValue(key string, value any) error {
	normalized := strings.ToLower(strings.TrimSpace(key))
	if strings.HasSuffix(normalized, "_secret_ref") {
		if reference, ok := value.(string); !ok || strings.TrimSpace(reference) == "" {
			return fmt.Errorf("%s must be a non-empty opaque secret reference", key)
		}
		return nil
	}
	if _, sensitive := sensitiveParameterKeys[normalized]; sensitive {
		return fmt.Errorf("%s contains secret material; store only an opaque *_secret_ref", key)
	}
	for _, suffix := range []string{
		"_webhook_url", "_callback_url", "_signed_url", "_authorization",
		"_bearer_token", "_access_key", "_access_key_id", "_secret",
		"_secret_key", "_secret_access_key", "_password", "_credential",
		"_credentials", "_token", "_api_key", "_private_key", "_client_secret",
	} {
		if strings.HasSuffix(normalized, suffix) {
			return fmt.Errorf("%s contains secret material; store only an opaque *_secret_ref", key)
		}
	}
	switch typed := value.(type) {
	case map[string]any:
		for childKey, childValue := range typed {
			if err := validateParameterValue(childKey, childValue); err != nil {
				return err
			}
		}
	case []any:
		for _, childValue := range typed {
			if err := validateParameterValue(key, childValue); err != nil {
				return err
			}
		}
	}
	return nil
}
