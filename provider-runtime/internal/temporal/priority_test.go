package temporal

import "testing"

func TestActivityRoutesUseThreeIsolatedProviderQueues(t *testing.T) {
	if WorkflowTaskQueue() != "video-control-queue" {
		t.Fatalf("unexpected Workflow queue: %q", WorkflowTaskQueue())
	}
	if HighActivityTaskQueue != "video-transcode-high-queue" || StandardActivityTaskQueue != "video-transcode-standard-queue" {
		t.Fatalf("unexpected Activity queues: high=%q standard=%q", HighActivityTaskQueue, StandardActivityTaskQueue)
	}
	if WorkflowTaskQueue() == HighActivityTaskQueue || WorkflowTaskQueue() == StandardActivityTaskQueue || HighActivityTaskQueue == StandardActivityTaskQueue {
		t.Fatal("Workflow, high Activity and standard Activity capacity must be isolated")
	}
}

func TestActivityKindRoutingIsDeterministic(t *testing.T) {
	cases := []struct {
		kind  ActivityKind
		class ActivityClass
		queue string
	}{
		{ActivityProbe, ActivityClassHigh, HighActivityTaskQueue},
		{ActivityThumbnail, ActivityClassHigh, HighActivityTaskQueue},
		{ActivityCallback, ActivityClassHigh, HighActivityTaskQueue},
		{ActivityCleanup, ActivityClassHigh, HighActivityTaskQueue},
		{ActivityPlanOutputs, ActivityClassStandard, StandardActivityTaskQueue},
		{ActivityTranscode, ActivityClassStandard, StandardActivityTaskQueue},
		{ActivityPackage, ActivityClassStandard, StandardActivityTaskQueue},
		{ActivityPublish, ActivityClassStandard, StandardActivityTaskQueue},
	}
	for _, tc := range cases {
		route, err := RouteActivity(tc.kind)
		if err != nil {
			t.Fatalf("%s: %v", tc.kind, err)
		}
		if route.TaskQueue != tc.queue || route.Class != tc.class {
			t.Fatalf("%s: unexpected route %#v", tc.kind, route)
		}
	}
}

func TestUnknownActivityAndClassFailClosed(t *testing.T) {
	if _, err := RouteActivity("shell"); err == nil {
		t.Fatal("unknown Activity kind must not be routed")
	}
	if _, err := ActivityQueueForClass("unknown"); err == nil {
		t.Fatal("unknown Activity class must not be routed")
	}
}

func TestActivityConcurrencyBudgetIsBounded(t *testing.T) {
	if err := ValidateActivityConcurrency(DefaultHighActivityConcurrency, DefaultStandardActivityConcurrency, DefaultProcessActivityConcurrency); err != nil {
		t.Fatalf("reference capacity is invalid: %v", err)
	}
	invalid := [][3]int{
		{0, 10, 12},
		{2, 0, 12},
		{2, 10, 0},
		{3, 10, 12},
		{2, 11, 12},
	}
	for _, values := range invalid {
		if err := ValidateActivityConcurrency(values[0], values[1], values[2]); err == nil {
			t.Fatalf("expected invalid Activity budget to fail: high=%d standard=%d limit=%d", values[0], values[1], values[2])
		}
	}
}
