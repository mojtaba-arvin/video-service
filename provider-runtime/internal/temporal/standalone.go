package temporal

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/temporal/queues"
	sdktemporal "go.temporal.io/sdk/temporal"
	"go.temporal.io/sdk/workflow"
)

const (
	ProbeVideoActivityName        = "ProbeProviderVideo"
	GenerateThumbnailActivityName = "GenerateProviderThumbnail"
	StandaloneMediaWorkflowName   = "ProviderStandaloneMediaActivity"
	DefaultMediaHeartbeatTimeout = 30 * time.Second
)

// StandaloneMediaRequest selects exactly one persisted, independent media node.
// It contains identifiers only: commands, credentials and filesystem paths never
// cross the Temporal history boundary.
type StandaloneMediaRequest struct {
	Envelope  WorkflowEnvelope `json:"envelope"`
	NodeID    string           `json:"node_id"`
	Operation string           `json:"operation"`
}

func (r StandaloneMediaRequest) Validate() error {
	if err := r.Envelope.Validate(); err != nil {
		return fmt.Errorf("invalid standalone media Workflow envelope: %w", err)
	}
	if strings.TrimSpace(r.NodeID) == "" {
		return errors.New("standalone media node identity is required")
	}
	switch r.Operation {
	case "video.input.analyze", "video.thumbnail.generate":
		return nil
	default:
		return fmt.Errorf("unsupported standalone media operation %q", r.Operation)
	}
}

// StandaloneMediaWorkflowID is deterministic for one immutable job/workflow/node
// identity. Callers must use it as the Temporal Workflow ID to deduplicate starts.
func StandaloneMediaWorkflowID(request StandaloneMediaRequest) string {
	return fmt.Sprintf("provider-standalone:%s:%s:%s",
		request.Envelope.JobID, request.Envelope.WorkflowID, request.NodeID)
}

// IdempotencyKey is stable across Activity retries and changes whenever the
// immutable plan/output identity or selected node changes. Media handlers use it
// as the logical artifact publication key.
func (r NodeRequest) IdempotencyKey() string {
	identity := strings.Join([]string{
		r.Envelope.JobID,
		r.Envelope.WorkflowID,
		r.Envelope.ExecutionPlanFingerprint,
		r.Envelope.PlanOutputsSHA256,
		r.Node.NodeID,
		r.Node.Operation,
	}, "\x00")
	sum := sha256.Sum256([]byte(identity))
	return hex.EncodeToString(sum[:])
}

func (a *WorkflowActivities) ProbeVideo(ctx context.Context, request NodeRequest) (NodeResult, error) {
	return a.executeStandaloneNode(ctx, request, "video.input.analyze")
}

func (a *WorkflowActivities) GenerateThumbnail(ctx context.Context, request NodeRequest) (NodeResult, error) {
	return a.executeStandaloneNode(ctx, request, "video.thumbnail.generate")
}

func (a *WorkflowActivities) executeStandaloneNode(ctx context.Context, request NodeRequest, expectedOperation string) (NodeResult, error) {
	if request.Node.Operation != expectedOperation {
		return NodeResult{}, sdktemporal.NewNonRetryableApplicationError(
			"standalone media Activity operation does not match its registered handler",
			"STANDALONE_MEDIA_OPERATION_MISMATCH", nil,
		)
	}
	queue, err := queues.QueueForOperation(request.Node.Operation)
	if err != nil || queue != queues.HighPriorityActivityTaskQueue {
		return NodeResult{}, sdktemporal.NewNonRetryableApplicationError(
			"standalone media Activity is not assigned to the high-priority queue",
			"INVALID_STANDALONE_MEDIA_QUEUE", err,
		)
	}
	return a.ExecuteNode(ctx, request)
}

// StandaloneMediaWorkflow loads the immutable persisted plan and executes only
// one independent probe/thumbnail node. It deliberately does not start the
// multi-stage ProviderWorkflow or dispatch a DAG.
func StandaloneMediaWorkflow(ctx workflow.Context, request StandaloneMediaRequest) (NodeResult, error) {
	if err := request.Validate(); err != nil {
		return NodeResult{}, sdktemporal.NewNonRetryableApplicationError(
			"invalid standalone media request", "INVALID_STANDALONE_MEDIA_REQUEST", err,
		)
	}

	executionCtx, cancel := workflow.WithCancel(ctx)
	defer cancel()
	cancelChannel := workflow.GetSignalChannel(ctx, CancelSignalName)
	workflow.Go(executionCtx, func(ctx workflow.Context) {
		var signal struct {
			Reason string `json:"reason"`
		}
		cancelChannel.Receive(ctx, &signal)
		cancel()
	})

	loadCtx := workflow.WithActivityOptions(executionCtx, workflow.ActivityOptions{
		TaskQueue:           queues.HighPriorityActivityTaskQueue,
		ActivityID:          "video-standalone-load:" + request.Envelope.WorkflowID,
		StartToCloseTimeout: 30 * time.Second,
		WaitForCancellation: true,
		RetryPolicy: &sdktemporal.RetryPolicy{
			InitialInterval:    time.Second,
			BackoffCoefficient: 2,
			MaximumInterval:    30 * time.Second,
			MaximumAttempts:    3,
		},
	})
	var snapshot WorkflowSnapshot
	if err := workflow.ExecuteActivity(
		loadCtx, LoadWorkflowActivityName, request.Envelope,
	).Get(loadCtx, &snapshot); err != nil {
		return NodeResult{}, fmt.Errorf("load immutable standalone media plan: %w", err)
	}
	if snapshot.Envelope != request.Envelope {
		return NodeResult{}, sdktemporal.NewNonRetryableApplicationError(
			"persisted Workflow snapshot identity differs from the standalone request",
			"WORKFLOW_SNAPSHOT_IDENTITY_MISMATCH", nil,
		)
	}
	nodes, err := ParseExecutionPlan(snapshot.ExecutionPlan, request.Envelope)
	if err != nil {
		return NodeResult{}, sdktemporal.NewNonRetryableApplicationError(
			"persisted ExecutionPlan is invalid", "INVALID_EXECUTION_PLAN", err,
		)
	}

	var selected *ExecutionNode
	for index := range nodes {
		if nodes[index].NodeID == request.NodeID {
			selected = &nodes[index]
			break
		}
	}
	if selected == nil || selected.Operation != request.Operation {
		return NodeResult{}, sdktemporal.NewNonRetryableApplicationError(
			"standalone media node is absent from the immutable ExecutionPlan or has changed operation",
			"STANDALONE_MEDIA_NODE_MISMATCH", nil,
		)
	}
	if len(selected.DependsOn) != 0 {
		return NodeResult{}, sdktemporal.NewNonRetryableApplicationError(
			"standalone media node must not depend on the multi-stage Workflow DAG",
			"STANDALONE_MEDIA_NODE_HAS_DEPENDENCIES", nil,
		)
	}

	activityName := ""
	switch selected.Operation {
	case "video.input.analyze":
		activityName = ProbeVideoActivityName
	case "video.thumbnail.generate":
		activityName = GenerateThumbnailActivityName
	default:
		return NodeResult{}, sdktemporal.NewNonRetryableApplicationError(
			"unsupported standalone media operation", "UNSUPPORTED_STANDALONE_MEDIA_OPERATION", nil,
		)
	}

	nodeCtx := workflow.WithActivityOptions(executionCtx, workflow.ActivityOptions{
		TaskQueue:           queues.HighPriorityActivityTaskQueue,
		ActivityID:          "video-standalone:" + request.Envelope.WorkflowID + ":" + selected.NodeID,
		StartToCloseTimeout: DefaultNodeTimeout,
		HeartbeatTimeout:    DefaultMediaHeartbeatTimeout,
		WaitForCancellation: true,
		RetryPolicy:         retryPolicy(selected.RetryPolicy),
	})
	var result NodeResult
	if err := workflow.ExecuteActivity(
		nodeCtx,
		activityName,
		NodeRequest{Envelope: request.Envelope, Node: *selected},
	).Get(nodeCtx, &result); err != nil {
		return NodeResult{}, fmt.Errorf("execute standalone media node %q (%s): %w",
			selected.NodeID, selected.Operation, err)
	}
	return result, nil
}
