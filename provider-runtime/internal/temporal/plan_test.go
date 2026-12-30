package temporal

import (
	"strings"
	"testing"

	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/temporal/queues"
)

func testEnvelope() WorkflowEnvelope {
	return WorkflowEnvelope{
		SchemaVersion: EnvelopeSchemaVersion,
		JobID: "00000000-0000-4000-8000-000000000001",
		WorkflowID: "00000000-0000-4000-8000-000000000002",
		WorkflowName: "vod",
		WorkflowVersion: "1",
		ExecutionPlanFingerprint: strings.Repeat("a", 64),
		PlanOutputsSHA256: strings.Repeat("b", 64),
	}
}

func testPlan(nodes string) []byte {
	return []byte(`{"schema_version":1,"workflow_name":"vod","workflow_version":"1","job_id":"00000000-0000-4000-8000-000000000001","nodes":` + nodes + `}`)
}

func validNode(id, operation, profile string, dependencies ...string) string {
	deps := "[]"
	if len(dependencies) > 0 {
		deps = "[\"" + strings.Join(dependencies, "\",\"") + "\"]"
	}
	return `{"node_id":"` + id + `","operation":"` + operation + `","stage_key":"stage-` + id + `","depends_on":` + deps + `,"parameters":{},"retry_policy":{"max_attempts":2,"backoff":"exponential","initial_delay_seconds":1,"max_delay_seconds":10},"resource_profile":"` + profile + `"}`
}

func TestParseExecutionPlanOrdersDependenciesDeterministically(t *testing.T) {
	raw := testPlan("[" + validNode("publish", "video.output.upload_file", "upload", "probe") + "," +
		validNode("probe", "video.input.check", "control") + "]")
	nodes, err := ParseExecutionPlan(raw, testEnvelope())
	if err != nil { t.Fatal(err) }
	if len(nodes) != 2 || nodes[0].NodeID != "probe" || nodes[1].NodeID != "publish" {
		t.Fatalf("unexpected topological order: %#v", nodes)
	}
	high, _ := queues.QueueForOperation(nodes[0].Operation)
	standard, _ := queues.QueueForOperation(nodes[1].Operation)
	if high != queues.HighPriorityActivityTaskQueue || standard != queues.StandardActivityTaskQueue {
		t.Fatalf("unexpected Activity routing: high=%q standard=%q", high, standard)
	}
}

func TestParseExecutionPlanRejectsCyclesAndUnknownOperations(t *testing.T) {
	cycle := testPlan("[" + validNode("a", "video.input.check", "control", "b") + "," +
		validNode("b", "video.output.upload_file", "upload", "a") + "]")
	if _, err := ParseExecutionPlan(cycle, testEnvelope()); err == nil {
		t.Fatal("expected dependency cycle to fail closed")
	}
	unknown := testPlan("[" + validNode("a", "video.admin.delete", "control") + "]")
	if _, err := ParseExecutionPlan(unknown, testEnvelope()); err == nil {
		t.Fatal("expected unknown operation to fail closed")
	}
}

func TestParseExecutionPlanRejectsIdentityAndRetryPolicyDrift(t *testing.T) {
	raw := testPlan("[" + validNode("probe", "video.input.check", "control") + "]")
	wrong := testEnvelope()
	wrong.WorkflowVersion = "2"
	if _, err := ParseExecutionPlan(raw, wrong); err == nil {
		t.Fatal("expected Workflow identity mismatch to fail")
	}
	invalid := strings.Replace(string(raw), `"max_attempts":2`, `"max_attempts":0`, 1)
	if _, err := ParseExecutionPlan([]byte(invalid), testEnvelope()); err == nil {
		t.Fatal("expected invalid retry policy to fail")
	}
}
