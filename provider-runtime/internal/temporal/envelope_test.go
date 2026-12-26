package temporal

import "testing"

func validEnvelope() WorkflowEnvelope {
	return WorkflowEnvelope{
		SchemaVersion:            EnvelopeSchemaVersion,
		JobID:                    "00000000-0000-4000-8000-000000000001",
		WorkflowID:               "00000000-0000-4000-8000-000000000002",
		WorkflowName:             "video.vod",
		WorkflowVersion:          "1",
		ExecutionPlanFingerprint: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
		PlanOutputsSHA256:        "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
	}
}

func TestWorkflowEnvelopeAndIDsAreDeterministic(t *testing.T) {
	envelope := validEnvelope()
	if err := envelope.Validate(); err != nil {
		t.Fatal(err)
	}
	if got := TemporalWorkflowID(envelope.WorkflowID); got != "video-provider:"+envelope.WorkflowID {
		t.Fatalf("unexpected workflow ID %q", got)
	}
	if got := ActivityID("playlist-0-upload"); got != "video-node:playlist-0-upload" {
		t.Fatalf("unexpected activity ID %q", got)
	}
}

func TestWorkflowEnvelopeRejectsUnknownVersionAndMalformedDigests(t *testing.T) {
	envelope := validEnvelope()
	envelope.SchemaVersion++
	if err := envelope.Validate(); err == nil {
		t.Fatal("unknown envelope schema version must fail")
	}
	envelope = validEnvelope()
	envelope.PlanOutputsSHA256 = "not-a-digest"
	if err := envelope.Validate(); err == nil {
		t.Fatal("malformed PlanOutputs digest must fail")
	}
}
