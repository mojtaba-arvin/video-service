package temporal

import (
	"context"
	"testing"

	"go.temporal.io/sdk/activity"
	"go.temporal.io/sdk/testsuite"
	"go.temporal.io/sdk/workflow"
)

func TestStandaloneMediaWorkflowExecutesPersistedProbeNode(t *testing.T) {
	var suite testsuite.WorkflowTestSuite
	env := suite.NewTestWorkflowEnvironment()

	envelope := testEnvelope()
	plan := testPlan("[" + validNode("probe", "video.input.analyze", "control") + "]")
	snapshot := WorkflowSnapshot{Envelope: envelope, ExecutionPlan: plan}
	env.RegisterWorkflowWithOptions(
		StandaloneMediaWorkflow,
		workflow.RegisterOptions{Name: StandaloneMediaWorkflowName},
	)
	env.RegisterActivityWithOptions(
		func(_ context.Context, got WorkflowEnvelope) (WorkflowSnapshot, error) {
			if got != envelope {
				t.Fatalf("unexpected envelope: %#v", got)
			}
			return snapshot, nil
		},
		activity.RegisterOptions{Name: LoadWorkflowActivityName},
	)
	env.RegisterActivityWithOptions(
		func(_ context.Context, request NodeRequest) (NodeResult, error) {
			if request.Node.NodeID != "probe" || request.Node.Operation != "video.input.analyze" {
				t.Fatalf("unexpected probe request: %#v", request.Node)
			}
			if request.IdempotencyKey() == "" {
				t.Fatal("standalone media Activity must expose a deterministic idempotency key")
			}
			return NodeResult{Output: []byte(`{"duration_ms":1200}`)}, nil
		},
		activity.RegisterOptions{Name: ProbeVideoActivityName},
	)

	env.ExecuteWorkflow(StandaloneMediaWorkflowName, StandaloneMediaRequest{
		Envelope: envelope,
		NodeID: "probe",
		Operation: "video.input.analyze",
	})
	if err := env.GetWorkflowError(); err != nil {
		t.Fatalf("standalone probe Workflow failed: %v", err)
	}
	var result NodeResult
	if err := env.GetWorkflowResult(&result); err != nil {
		t.Fatal(err)
	}
	if string(result.Output) != `{"duration_ms":1200}` {
		t.Fatalf("unexpected probe result: %s", result.Output)
	}
}

func TestStandaloneMediaWorkflowExecutesPersistedThumbnailNode(t *testing.T) {
	var suite testsuite.WorkflowTestSuite
	env := suite.NewTestWorkflowEnvironment()

	envelope := testEnvelope()
	plan := testPlan("[" + validNode("thumbnail", "video.thumbnail.generate", "control") + "]")
	snapshot := WorkflowSnapshot{Envelope: envelope, ExecutionPlan: plan}
	env.RegisterWorkflowWithOptions(
		StandaloneMediaWorkflow,
		workflow.RegisterOptions{Name: StandaloneMediaWorkflowName},
	)
	env.RegisterActivityWithOptions(
		func(context.Context, WorkflowEnvelope) (WorkflowSnapshot, error) {
			return snapshot, nil
		},
		activity.RegisterOptions{Name: LoadWorkflowActivityName},
	)
	env.RegisterActivityWithOptions(
		func(_ context.Context, request NodeRequest) (NodeResult, error) {
			if request.Node.NodeID != "thumbnail" || request.Node.Operation != "video.thumbnail.generate" {
				t.Fatalf("unexpected thumbnail request: %#v", request.Node)
			}
			return NodeResult{Output: []byte(`{"artifact_ref":"provider://tenant/output/thumb.jpg"}`)}, nil
		},
		activity.RegisterOptions{Name: GenerateThumbnailActivityName},
	)

	env.ExecuteWorkflow(StandaloneMediaWorkflowName, StandaloneMediaRequest{
		Envelope: envelope,
		NodeID: "thumbnail",
		Operation: "video.thumbnail.generate",
	})
	if err := env.GetWorkflowError(); err != nil {
		t.Fatalf("standalone thumbnail Workflow failed: %v", err)
	}
	var result NodeResult
	if err := env.GetWorkflowResult(&result); err != nil {
		t.Fatal(err)
	}
	if len(result.Output) == 0 {
		t.Fatal("thumbnail Activity returned no output metadata")
	}
}

func TestStandaloneMediaWorkflowRejectsUnsupportedAndDependentNodes(t *testing.T) {
	t.Run("unsupported operation", func(t *testing.T) {
		request := StandaloneMediaRequest{
			Envelope: testEnvelope(),
			NodeID: "probe",
			Operation: "video.shell.execute",
		}
		if err := request.Validate(); err == nil {
			t.Fatal("unsupported operation must fail closed")
		}
	})

	t.Run("dependent node", func(t *testing.T) {
		var suite testsuite.WorkflowTestSuite
		env := suite.NewTestWorkflowEnvironment()
		envelope := testEnvelope()
		plan := testPlan("[" + validNode("probe", "video.input.analyze", "control", "download") + "," + validNode("download", "video.input.download", "control") + "]")
		snapshot := WorkflowSnapshot{Envelope: envelope, ExecutionPlan: plan}
		env.RegisterWorkflowWithOptions(
			StandaloneMediaWorkflow,
			workflow.RegisterOptions{Name: StandaloneMediaWorkflowName},
		)
		env.RegisterActivityWithOptions(
			func(context.Context, WorkflowEnvelope) (WorkflowSnapshot, error) {
				return snapshot, nil
			},
			activity.RegisterOptions{Name: LoadWorkflowActivityName},
		)
		env.ExecuteWorkflow(StandaloneMediaWorkflowName, StandaloneMediaRequest{
			Envelope: envelope,
			NodeID: "probe",
			Operation: "video.input.analyze",
		})
		if err := env.GetWorkflowError(); err == nil {
			t.Fatal("standalone Activity must reject nodes that depend on the full Workflow DAG")
		}
	})
}

func TestStandaloneWorkflowIdentityAndArtifactIdempotencyAreStable(t *testing.T) {
	request := StandaloneMediaRequest{
		Envelope: testEnvelope(),
		NodeID: "thumbnail",
		Operation: "video.thumbnail.generate",
	}
	if StandaloneMediaWorkflowID(request) != StandaloneMediaWorkflowID(request) {
		t.Fatal("same standalone request must produce the same Temporal Workflow ID")
	}
	node := ExecutionNode{NodeID: request.NodeID, Operation: request.Operation}
	first := NodeRequest{Envelope: request.Envelope, Node: node}.IdempotencyKey()
	second := NodeRequest{Envelope: request.Envelope, Node: node}.IdempotencyKey()
	if first == "" || first != second {
		t.Fatalf("idempotency key is not deterministic: %q != %q", first, second)
	}
	changed := request.Envelope
	changed.PlanOutputsSHA256 = "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
	third := NodeRequest{Envelope: changed, Node: node}.IdempotencyKey()
	if first == third {
		t.Fatal("changing immutable output identity must change the artifact idempotency key")
	}
}
