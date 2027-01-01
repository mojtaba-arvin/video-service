package temporal

import (
	"context"
	"testing"
)

func testRegistryEnvelope() WorkflowEnvelope {
	return WorkflowEnvelope{
		SchemaVersion:            EnvelopeSchemaVersion,
		JobID:                    "11111111-1111-4111-8111-111111111111",
		WorkflowID:               "22222222-2222-4222-8222-222222222222",
		WorkflowName:             "video.vod",
		WorkflowVersion:          "1",
		ExecutionPlanFingerprint: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
		PlanOutputsSHA256:        "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
	}
}

func TestNewActivityRegistryRejectsUnknownOperation(t *testing.T) {
	_, err := NewActivityRegistry(map[string]NodeHandler{
		"video.shell.execute": func(context.Context, NodeRequest) (NodeResult, error) {
			return NodeResult{}, nil
		},
	})
	if err == nil {
		t.Fatal("expected unknown operation to be rejected")
	}
}

func TestNewActivityRegistryRejectsNilHandler(t *testing.T) {
	_, err := NewActivityRegistry(map[string]NodeHandler{
		"video.input.analyze": nil,
	})
	if err == nil {
		t.Fatal("expected nil handler to be rejected")
	}
}

func TestActivityRegistryExecutesRegisteredOperation(t *testing.T) {
	called := false
	registry, err := NewActivityRegistry(map[string]NodeHandler{
		"video.input.analyze": func(_ context.Context, request NodeRequest) (NodeResult, error) {
			called = true
			if request.Node.NodeID != "probe-1" {
				t.Fatalf("unexpected node identity %q", request.Node.NodeID)
			}
			return NodeResult{Output: []byte("probe-result")}, nil
		},
	})
	if err != nil {
		t.Fatal(err)
	}

	result, err := registry.Execute(context.Background(), NodeRequest{
		Envelope: testRegistryEnvelope(),
		Node: ExecutionNode{
			NodeID:    "probe-1",
			Operation: "video.input.analyze",
		},
	})
	if err != nil {
		t.Fatal(err)
	}
	if !called {
		t.Fatal("registered handler was not called")
	}
	if string(result.Output) != "probe-result" {
		t.Fatalf("unexpected handler output %q", result.Output)
	}
}

func TestActivityRegistryFailsClosedForUnregisteredOperation(t *testing.T) {
	registry, err := NewActivityRegistry(map[string]NodeHandler{
		"video.input.analyze": func(context.Context, NodeRequest) (NodeResult, error) {
			t.Fatal("unexpected fallback handler invocation")
			return NodeResult{}, nil
		},
	})
	if err != nil {
		t.Fatal(err)
	}

	_, err = registry.Execute(context.Background(), NodeRequest{
		Envelope: testRegistryEnvelope(),
		Node: ExecutionNode{
			NodeID:    "upload-1",
			Operation: "video.output.upload_file",
		},
	})
	if err == nil {
		t.Fatal("expected missing operation handler to fail closed")
	}
}


type testMediaActivityBoundary struct {
	probeCalls     int
	thumbnailCalls int
}

func (b *testMediaActivityBoundary) ProbeVideo(_ context.Context, request NodeRequest) (NodeResult, error) {
	b.probeCalls++
	return NodeResult{Output: []byte(request.IdempotencyKey())}, nil
}

func (b *testMediaActivityBoundary) GenerateThumbnail(_ context.Context, request NodeRequest) (NodeResult, error) {
	b.thumbnailCalls++
	return NodeResult{Output: []byte(request.IdempotencyKey())}, nil
}

func TestNewMediaActivityRegistryBindsOnlyProbeAndThumbnail(t *testing.T) {
	boundary := &testMediaActivityBoundary{}
	registry, err := NewMediaActivityRegistry(boundary)
	if err != nil {
		t.Fatal(err)
	}
	for _, operation := range []string{"video.input.analyze", "video.thumbnail.generate"} {
		_, err := registry.Execute(context.Background(), NodeRequest{
			Envelope: testRegistryEnvelope(),
			Node: ExecutionNode{NodeID: "media-node", Operation: operation},
		})
		if err != nil {
			t.Fatalf("execute standalone operation %q: %v", operation, err)
		}
	}
	if boundary.probeCalls != 1 || boundary.thumbnailCalls != 1 {
		t.Fatalf("unexpected standalone handler dispatch counts: %#v", boundary)
	}
	if _, err := registry.Execute(context.Background(), NodeRequest{
		Envelope: testRegistryEnvelope(),
		Node: ExecutionNode{NodeID: "upload", Operation: "video.output.upload_file"},
	}); err == nil {
		t.Fatal("standalone registry must fail closed for non-standalone operations")
	}
}

func TestNewMediaActivityRegistryRequiresBoundary(t *testing.T) {
	if _, err := NewMediaActivityRegistry(nil); err == nil {
		t.Fatal("missing standalone media boundary must fail closed")
	}
}
