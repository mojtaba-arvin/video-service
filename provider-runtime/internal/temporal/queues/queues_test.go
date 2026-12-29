package queues

import "testing"

func TestCanonicalQueueNamesAreDistinct(t *testing.T) {
	if WorkflowTaskQueue == HighPriorityActivityTaskQueue ||
		WorkflowTaskQueue == StandardActivityTaskQueue ||
		HighPriorityActivityTaskQueue == StandardActivityTaskQueue {
		t.Fatal("Workflow, high-priority Activity and standard Activity queues must be distinct")
	}
	if WorkflowTaskQueue != "video-control-queue" ||
		HighPriorityActivityTaskQueue != "video-transcode-high-queue" ||
		StandardActivityTaskQueue != "video-transcode-standard-queue" {
		t.Fatalf("unexpected canonical queue names: %q, %q, %q", WorkflowTaskQueue, HighPriorityActivityTaskQueue, StandardActivityTaskQueue)
	}
}

func TestWorkflowTasksUseOnlyControlQueue(t *testing.T) {
	if got := QueueForWorkflow(); got != WorkflowTaskQueue {
		t.Fatalf("Workflow Tasks routed to %q, want %q", got, WorkflowTaskQueue)
	}
}

func TestActivityKindsRouteToReservedLanes(t *testing.T) {
	tests := []struct {
		kind ActivityKind
		want string
	}{
		{ActivityProbeVideo, HighPriorityActivityTaskQueue},
		{ActivityGenerateThumbnail, HighPriorityActivityTaskQueue},
		{ActivityCallback, HighPriorityActivityTaskQueue},
		{ActivityCleanup, HighPriorityActivityTaskQueue},
		{ActivityPlanOutputs, StandardActivityTaskQueue},
		{ActivityTranscode, StandardActivityTaskQueue},
		{ActivityPackage, StandardActivityTaskQueue},
		{ActivityPublish, StandardActivityTaskQueue},
	}
	for _, test := range tests {
		got, err := QueueForActivity(test.kind)
		if err != nil {
			t.Fatalf("route %q: %v", test.kind, err)
		}
		if got != test.want {
			t.Errorf("route %q = %q, want %q", test.kind, got, test.want)
		}
	}
}

func TestUnknownActivityKindFailsClosed(t *testing.T) {
	if got, err := QueueForActivity("unclassified_media_work"); err == nil || got != "" {
		t.Fatalf("unknown Activity kind must fail closed; got queue %q, error %v", got, err)
	}
}

func TestReferenceConcurrencyIsReservedPerQueue(t *testing.T) {
	profile := ReferenceProfile()
	if profile.WorkflowTasks != 50 || profile.HighPriorityActivities != 2 || profile.StandardActivities != 10 {
		t.Fatalf("unexpected 16-core reference profile: %#v", profile)
	}
	if profile.HighPriorityActivities+profile.StandardActivities != 12 {
		t.Fatalf("expected 12 process-bearing Activity slots, got %#v", profile)
	}
	if profile.HighPriorityActivities == 0 || profile.StandardActivities == 0 {
		t.Fatal("both Activity lanes must retain independent reserved capacity")
	}
}

func TestReferenceActivityConcurrencyIsBounded(t *testing.T) {
	if err := ValidateActivityConcurrency(DefaultHighPriorityActivityConcurrency, DefaultStandardActivityConcurrency, DefaultProcessActivityConcurrency); err != nil {
		t.Fatalf("reference Activity concurrency is invalid: %v", err)
	}
	invalid := [][3]int{{0, 10, 12}, {2, 0, 12}, {2, 10, 0}, {3, 10, 12}, {2, 11, 12}}
	for _, values := range invalid {
		if err := ValidateActivityConcurrency(values[0], values[1], values[2]); err == nil {
			t.Fatalf("expected invalid Activity budget to fail: high=%d standard=%d limit=%d", values[0], values[1], values[2])
		}
	}
}
