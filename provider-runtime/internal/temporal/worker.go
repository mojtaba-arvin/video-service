package temporal

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"time"

	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/config"
	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/temporal/queues"
	"go.temporal.io/sdk/activity"
	"go.temporal.io/sdk/client"
	sdktemporal "go.temporal.io/sdk/temporal"
	"go.temporal.io/sdk/worker"
	"go.temporal.io/sdk/workflow"
)

const (
	LoadWorkflowActivityName = "LoadProviderWorkflow"
	ExecuteNodeActivityName  = "ExecuteProviderNode"
	CancelSignalName         = "provider-cancel"
	DefaultNodeTimeout       = 30 * time.Minute
)

type WorkflowLoader interface {
	LoadWorkflow(context.Context, WorkflowEnvelope) (WorkflowSnapshot, error)
}

type NodeRequest struct {
	Envelope WorkflowEnvelope `json:"envelope"`
	Node     ExecutionNode    `json:"node"`
}

type NodeResult struct {
	Output []byte `json:"output,omitempty"`
}

type NodeExecutor interface {
	Execute(context.Context, NodeRequest) (NodeResult, error)
}

type WorkflowActivities struct {
	loader   WorkflowLoader
	executor NodeExecutor
}

func NewWorkflowActivities(loader WorkflowLoader, executor NodeExecutor) (*WorkflowActivities, error) {
	if loader == nil || executor == nil {
		return nil, errors.New("Workflow loader and node executor are required")
	}
	return &WorkflowActivities{loader: loader, executor: executor}, nil
}

func (a *WorkflowActivities) LoadWorkflow(ctx context.Context, envelope WorkflowEnvelope) (WorkflowSnapshot, error) {
	if err := envelope.Validate(); err != nil {
		return WorkflowSnapshot{}, sdktemporal.NewNonRetryableApplicationError(
			"invalid provider Workflow envelope", "INVALID_ENVELOPE", err,
		)
	}
	snapshot, err := a.loader.LoadWorkflow(ctx, envelope)
	if err != nil {
		return WorkflowSnapshot{}, err
	}
	if snapshot.Envelope != envelope {
		return WorkflowSnapshot{}, sdktemporal.NewNonRetryableApplicationError(
			"persisted Workflow snapshot identity differs from the envelope",
			"WORKFLOW_SNAPSHOT_IDENTITY_MISMATCH", nil,
		)
	}
	if _, err := ParseExecutionPlan(snapshot.ExecutionPlan, envelope); err != nil {
		return WorkflowSnapshot{}, sdktemporal.NewNonRetryableApplicationError(
			"persisted ExecutionPlan is invalid", "INVALID_EXECUTION_PLAN", err,
		)
	}
	return snapshot, nil
}

func (a *WorkflowActivities) ExecuteNode(ctx context.Context, request NodeRequest) (NodeResult, error) {
	if err := request.Envelope.Validate(); err != nil {
		return NodeResult{}, sdktemporal.NewNonRetryableApplicationError(
			"invalid provider Workflow envelope", "INVALID_ENVELOPE", err,
		)
	}
	if request.Node.NodeID == "" {
		return NodeResult{}, sdktemporal.NewNonRetryableApplicationError(
			"provider Activity node identity is required", "INVALID_ACTIVITY_NODE", nil,
		)
	}
	if _, err := queues.QueueForOperation(request.Node.Operation); err != nil {
		return NodeResult{}, sdktemporal.NewNonRetryableApplicationError(
			"unsupported provider Activity operation", "UNSUPPORTED_EXECUTION_PLAN_OPERATION", err,
		)
	}
	return a.executor.Execute(ctx, request)
}

// WorkerFleet owns the three physical Temporal queues from ADR 0030. It is
// deliberately constructed only when the default-off dispatch gate is true.
type WorkerFleet struct {
	mu      sync.Mutex
	workers []worker.Worker
	started bool
}

func NewWorkerFleet(
	temporalClient client.Client,
	cfg config.Config,
	loader WorkflowLoader,
	executor NodeExecutor,
) (*WorkerFleet, error) {
	if !cfg.Enabled {
		return nil, errors.New("Go Temporal Worker fleet is disabled")
	}
	if temporalClient == nil {
		return nil, errors.New("Temporal client is required")
	}
	if cfg.ControlTaskQueue != queues.WorkflowTaskQueue ||
		cfg.HighPriorityActivityTaskQueue != queues.HighPriorityActivityTaskQueue ||
		cfg.StandardActivityTaskQueue != queues.StandardActivityTaskQueue {
		return nil, errors.New("Worker fleet queue names must match ADR 0030")
	}
	if cfg.WorkerIdentity == "" || cfg.TemporalNamespace == "" {
		return nil, errors.New("Worker identity and Temporal namespace are required")
	}
	if cfg.ControlWorkflowConcurrency < 1 {
		return nil, errors.New("Workflow Task concurrency must be positive")
	}
	if err := queues.ValidateActivityConcurrency(
		cfg.HighPriorityActivityConcurrency,
		cfg.StandardActivityConcurrency,
		cfg.ProcessActivityConcurrency,
	); err != nil {
		return nil, err
	}
	activities, err := NewWorkflowActivities(loader, executor)
	if err != nil {
		return nil, err
	}

	controlWorker := worker.New(temporalClient, cfg.ControlTaskQueue, worker.Options{
		Identity:                               cfg.WorkerIdentity + "/control",
		MaxConcurrentWorkflowTaskExecutionSize: cfg.ControlWorkflowConcurrency,
		WorkerStopTimeout:                      30 * time.Second,
	})
	controlWorker.RegisterWorkflowWithOptions(
		ProviderWorkflow,
		workflow.RegisterOptions{Name: WorkflowName},
	)
	controlWorker.RegisterWorkflowWithOptions(
		StandaloneMediaWorkflow,
		workflow.RegisterOptions{Name: StandaloneMediaWorkflowName},
	)

	highWorker := worker.New(temporalClient, cfg.HighPriorityActivityTaskQueue, worker.Options{
		Identity:                           cfg.WorkerIdentity + "/high",
		MaxConcurrentActivityExecutionSize: cfg.HighPriorityActivityConcurrency,
		WorkerStopTimeout:                  30 * time.Second,
	})
	highWorker.RegisterActivityWithOptions(
		activities.LoadWorkflow,
		activity.RegisterOptions{Name: LoadWorkflowActivityName},
	)
	highWorker.RegisterActivityWithOptions(
		activities.ExecuteNode,
		activity.RegisterOptions{Name: ExecuteNodeActivityName},
	)
	highWorker.RegisterActivityWithOptions(
		activities.ProbeVideo,
		activity.RegisterOptions{Name: ProbeVideoActivityName},
	)
	highWorker.RegisterActivityWithOptions(
		activities.GenerateThumbnail,
		activity.RegisterOptions{Name: GenerateThumbnailActivityName},
	)

	standardWorker := worker.New(temporalClient, cfg.StandardActivityTaskQueue, worker.Options{
		Identity:                           cfg.WorkerIdentity + "/standard",
		MaxConcurrentActivityExecutionSize: cfg.StandardActivityConcurrency,
		WorkerStopTimeout:                  30 * time.Second,
	})
	standardWorker.RegisterActivityWithOptions(
		activities.ExecuteNode,
		activity.RegisterOptions{Name: ExecuteNodeActivityName},
	)

	return &WorkerFleet{
		workers: []worker.Worker{controlWorker, highWorker, standardWorker},
	}, nil
}

func (f *WorkerFleet) Start() error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.started {
		return nil
	}
	started := make([]worker.Worker, 0, len(f.workers))
	for _, current := range f.workers {
		if err := current.Start(); err != nil {
			for index := len(started) - 1; index >= 0; index-- {
				started[index].Stop()
			}
			return fmt.Errorf("start Temporal Worker: %w", err)
		}
		started = append(started, current)
	}
	f.started = true
	return nil
}

func (f *WorkerFleet) Stop() {
	f.mu.Lock()
	defer f.mu.Unlock()
	if !f.started {
		return
	}
	for index := len(f.workers) - 1; index >= 0; index-- {
		f.workers[index].Stop()
	}
	f.started = false
}

func ProviderWorkflow(ctx workflow.Context, envelope WorkflowEnvelope) error {
	if err := envelope.Validate(); err != nil {
		return sdktemporal.NewNonRetryableApplicationError(
			"invalid provider Workflow envelope", "INVALID_ENVELOPE", err,
		)
	}
	executionCtx, cancel := workflow.WithCancel(ctx)
	cancelChannel := workflow.GetSignalChannel(ctx, CancelSignalName)
	workflow.Go(ctx, func(ctx workflow.Context) {
		var signal struct {
			Reason string `json:"reason"`
		}
		cancelChannel.Receive(ctx, &signal)
		cancel()
	})

	loadCtx := workflow.WithActivityOptions(executionCtx, workflow.ActivityOptions{
		TaskQueue:           queues.HighPriorityActivityTaskQueue,
		ActivityID:          "video-load:" + envelope.WorkflowID,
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
	if err := workflow.ExecuteActivity(loadCtx, LoadWorkflowActivityName, envelope).Get(loadCtx, &snapshot); err != nil {
		return fmt.Errorf("load immutable provider Workflow snapshot: %w", err)
	}
	if snapshot.Envelope != envelope {
		return sdktemporal.NewNonRetryableApplicationError(
			"persisted Workflow snapshot identity differs from the envelope",
			"WORKFLOW_SNAPSHOT_IDENTITY_MISMATCH", nil,
		)
	}
	nodes, err := ParseExecutionPlan(snapshot.ExecutionPlan, envelope)
	if err != nil {
		return sdktemporal.NewNonRetryableApplicationError(
			"persisted ExecutionPlan is invalid", "INVALID_EXECUTION_PLAN", err,
		)
	}
	for _, node := range nodes {
		queue, err := queues.QueueForOperation(node.Operation)
		if err != nil {
			return sdktemporal.NewNonRetryableApplicationError(
				"ExecutionPlan operation has no Activity queue",
				"UNSUPPORTED_EXECUTION_PLAN_OPERATION", err,
			)
		}
		nodeCtx := workflow.WithActivityOptions(executionCtx, workflow.ActivityOptions{
			TaskQueue:           queue,
			ActivityID:          ActivityID(node.NodeID),
			StartToCloseTimeout: DefaultNodeTimeout,
			WaitForCancellation: true,
			RetryPolicy:         retryPolicy(node.RetryPolicy),
		})
		if err := workflow.ExecuteActivity(
			nodeCtx,
			ExecuteNodeActivityName,
			NodeRequest{Envelope: envelope, Node: node},
		).Get(nodeCtx, nil); err != nil {
			return fmt.Errorf("execute provider node %q (%s): %w", node.NodeID, node.Operation, err)
		}
	}
	return nil
}

func retryPolicy(policy NodeRetryPolicy) *sdktemporal.RetryPolicy {
	coefficient := 2.0
	if policy.Backoff == "fixed" {
		coefficient = 1
	}
	initial := time.Duration(policy.InitialDelaySeconds * float64(time.Second))
	maximum := time.Duration(policy.MaxDelaySeconds * float64(time.Second))
	if initial <= 0 {
		initial = time.Second
	}
	if maximum < initial {
		maximum = initial
	}
	return &sdktemporal.RetryPolicy{
		InitialInterval:    initial,
		BackoffCoefficient: coefficient,
		MaximumInterval:    maximum,
		MaximumAttempts:    int32(policy.MaxAttempts),
	}
}
