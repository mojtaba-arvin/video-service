package temporal

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/config"
	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/temporal/queues"
	"go.temporal.io/sdk/activity"
	"go.temporal.io/sdk/client"
)

type integrationWorkflowLoader struct {
	snapshot WorkflowSnapshot
	mu       sync.Mutex
	calls    int
	queue    string
}

func (l *integrationWorkflowLoader) LoadWorkflow(ctx context.Context, envelope WorkflowEnvelope) (WorkflowSnapshot, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.calls++
	l.queue = activity.GetInfo(ctx).TaskQueue
	if l.snapshot.Envelope != envelope {
		return WorkflowSnapshot{}, fmt.Errorf("unexpected workflow envelope")
	}
	return l.snapshot, nil
}

type integrationNodeExecutor struct {
	mu     sync.Mutex
	nodes  []string
	queues []string
}

func (e *integrationNodeExecutor) Execute(ctx context.Context, request NodeRequest) (NodeResult, error) {
	e.mu.Lock()
	defer e.mu.Unlock()
	e.nodes = append(e.nodes, request.Node.NodeID)
	e.queues = append(e.queues, activity.GetInfo(ctx).TaskQueue)
	return NodeResult{Output: json.RawMessage(`{}`)}, nil
}

func TestProviderWorkerRoutesPlanNodesAcrossThreeQueues(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Minute)
	defer cancel()

	stack := startTemporalTestStack(t, ctx)
	if stack.ownsStack {
		waitForTemporal(t, ctx, stack.address)
	}
	ensureTemporalNamespace(t, ctx, stack)
	temporalClient, err := dialTemporalClient(ctx, client.Options{
		HostPort:  stack.address,
		Namespace: stack.namespace,
		Identity:  "video-service-provider-worker/" + stack.workflowID,
	})
	if err != nil {
		t.Fatalf("connect to Temporal service: %v", err)
	}
	defer temporalClient.Close()

	envelope := WorkflowEnvelope{
		SchemaVersion:            EnvelopeSchemaVersion,
		JobID:                    "00000000-0000-4000-8000-000000000011",
		WorkflowID:               "00000000-0000-4000-8000-000000000012",
		WorkflowName:             "vod",
		WorkflowVersion:          "1",
		ExecutionPlanFingerprint: strings.Repeat("c", 64),
		PlanOutputsSHA256:        strings.Repeat("d", 64),
	}
	plan := []byte(`{"schema_version":1,"workflow_name":"vod","workflow_version":"1","job_id":"00000000-0000-4000-8000-000000000011","nodes":[
		{"node_id":"probe","operation":"video.input.check","stage_key":"probe","depends_on":[],"parameters":{},"retry_policy":{"max_attempts":2,"backoff":"exponential","initial_delay_seconds":1,"max_delay_seconds":10},"resource_profile":"control"},
		{"node_id":"publish","operation":"video.output.upload_file","stage_key":"publish","depends_on":["probe"],"parameters":{},"retry_policy":{"max_attempts":2,"backoff":"fixed","initial_delay_seconds":1,"max_delay_seconds":5},"resource_profile":"upload"},
		{"node_id":"probe-standalone","operation":"video.input.analyze","stage_key":"probe-standalone","depends_on":[],"parameters":{},"retry_policy":{"max_attempts":2,"backoff":"exponential","initial_delay_seconds":1,"max_delay_seconds":10},"resource_profile":"control"},
		{"node_id":"thumbnail-standalone","operation":"video.thumbnail.generate","stage_key":"thumbnail-standalone","depends_on":[],"parameters":{},"retry_policy":{"max_attempts":2,"backoff":"exponential","initial_delay_seconds":1,"max_delay_seconds":10},"resource_profile":"control"}
	]}`)
	loader := &integrationWorkflowLoader{snapshot: WorkflowSnapshot{
		Envelope:      envelope,
		ExecutionPlan: plan,
	}}
	executor := &integrationNodeExecutor{}
	cfg := config.Config{
		Enabled:                         true,
		TemporalNamespace:               stack.namespace,
		ControlTaskQueue:                queues.WorkflowTaskQueue,
		HighPriorityActivityTaskQueue:   queues.HighPriorityActivityTaskQueue,
		StandardActivityTaskQueue:       queues.StandardActivityTaskQueue,
		WorkerIdentity:                  "video-service-ci-worker",
		ControlWorkflowConcurrency:      50,
		HighPriorityActivityConcurrency: 2,
		StandardActivityConcurrency:     10,
		ProcessActivityConcurrency:      12,
	}
	fleet, err := NewWorkerFleet(temporalClient, cfg, loader, executor)
	if err != nil {
		t.Fatalf("construct provider Worker fleet: %v", err)
	}
	if err := fleet.Start(); err != nil {
		t.Fatalf("start provider Worker fleet: %v", err)
	}
	defer fleet.Stop()

	execution, err := temporalClient.ExecuteWorkflow(ctx, client.StartWorkflowOptions{
		ID:                       stack.workflowID + "-provider-worker",
		TaskQueue:                queues.WorkflowTaskQueue,
		WorkflowExecutionTimeout: 2 * time.Minute,
	}, WorkflowName, envelope)
	if err != nil {
		t.Fatalf("start provider Workflow: %v", err)
	}
	if err := execution.Get(ctx, nil); err != nil {
		t.Fatalf("execute provider Workflow: %v", err)
	}

	for _, standalone := range []StandaloneMediaRequest{
		{Envelope: envelope, NodeID: "probe-standalone", Operation: "video.input.analyze"},
		{Envelope: envelope, NodeID: "thumbnail-standalone", Operation: "video.thumbnail.generate"},
	} {
		standaloneExecution, err := temporalClient.ExecuteWorkflow(ctx, client.StartWorkflowOptions{
			ID:                       stack.workflowID + "-standalone-" + standalone.NodeID,
			TaskQueue:                queues.WorkflowTaskQueue,
			WorkflowExecutionTimeout: 2 * time.Minute,
		}, StandaloneMediaWorkflowName, standalone)
		if err != nil {
			t.Fatalf("start standalone media Workflow %q: %v", standalone.NodeID, err)
		}
		if err := standaloneExecution.Get(ctx, nil); err != nil {
			t.Fatalf("execute standalone media Workflow %q: %v", standalone.NodeID, err)
		}
	}

	loader.mu.Lock()
	defer loader.mu.Unlock()
	if loader.calls != 3 || loader.queue != queues.HighPriorityActivityTaskQueue {
		t.Fatalf("snapshot loader did not run on the high-priority Activity queue: calls=%d queue=%q", loader.calls, loader.queue)
	}
	executor.mu.Lock()
	defer executor.mu.Unlock()
	if len(executor.nodes) != 6 {
		t.Fatalf("unexpected Activity execution count: %#v", executor.nodes)
	}
	if len(executor.queues) != 6 {
		t.Fatalf("unexpected Activity queue records: %#v", executor.queues)
	}
	for index, node := range executor.nodes {
		wantQueue := queues.HighPriorityActivityTaskQueue
		if node == "publish" {
			wantQueue = queues.StandardActivityTaskQueue
		}
		if executor.queues[index] != wantQueue {
			t.Fatalf("Activity %q routed to %q, want %q", node, executor.queues[index], wantQueue)
		}
	}
}
