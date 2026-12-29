package temporal

import "testing"

func TestActivityRoutesUseExactlyTwoProviderQueues(t *testing.T) {
	if WorkflowTaskQueue() != "video-control-queue" || TranscodeTaskQueue != "video-transcode-queue" {
		t.Fatalf("unexpected provider queues: control=%q activity=%q", WorkflowTaskQueue(), TranscodeTaskQueue)
	}
	if WorkflowTaskQueue() == TranscodeTaskQueue {
		t.Fatal("Workflow and Activity capacity must remain isolated")
	}
}

func TestActivityKindRoutingIsDeterministic(t *testing.T) {
	cases := []struct {
		kind   ActivityKind
		class  ActivityClass
		key    string
		weight float32
	}{
		{ActivityProbe, ActivityClassHigh, HighFairnessKey, HighFairnessWeight},
		{ActivityThumbnail, ActivityClassHigh, HighFairnessKey, HighFairnessWeight},
		{ActivityCallback, ActivityClassHigh, HighFairnessKey, HighFairnessWeight},
		{ActivityCleanup, ActivityClassHigh, HighFairnessKey, HighFairnessWeight},
		{ActivityPlanOutputs, ActivityClassStandard, StandardFairnessKey, StandardFairnessWeight},
		{ActivityTranscode, ActivityClassStandard, StandardFairnessKey, StandardFairnessWeight},
		{ActivityPackage, ActivityClassStandard, StandardFairnessKey, StandardFairnessWeight},
		{ActivityPublish, ActivityClassStandard, StandardFairnessKey, StandardFairnessWeight},
	}
	for _, tc := range cases {
		route, err := RouteActivity(tc.kind)
		if err != nil {
			t.Fatalf("%s: %v", tc.kind, err)
		}
		if route.TaskQueue != TranscodeTaskQueue || route.Class != tc.class {
			t.Fatalf("%s: unexpected route %#v", tc.kind, route)
		}
		if route.Priority.PriorityKey != DefaultPriorityKey || route.Priority.FairnessKey != tc.key || route.Priority.FairnessWeight != tc.weight {
			t.Fatalf("%s: unexpected priority %#v", tc.kind, route.Priority)
		}
		if err := route.Priority.Validate(); err != nil {
			t.Fatalf("%s: invalid priority: %v", tc.kind, err)
		}
	}
}

func TestFairnessClassesSharePriorityAndKeepStandardShare(t *testing.T) {
	high, err := RouteActivity(ActivityProbe)
	if err != nil {
		t.Fatal(err)
	}
	standard, err := RouteActivity(ActivityTranscode)
	if err != nil {
		t.Fatal(err)
	}
	if high.Priority.PriorityKey != standard.Priority.PriorityKey {
		t.Fatal("class routing must use the same priority key so fairness can share dispatch")
	}
	if high.Priority.FairnessKey == standard.Priority.FairnessKey || high.Priority.FairnessWeight <= standard.Priority.FairnessWeight {
		t.Fatalf("high class must receive a larger weighted share without eliminating standard work: high=%#v standard=%#v", high.Priority, standard.Priority)
	}
	if standard.Priority.FairnessWeight <= 0 {
		t.Fatal("standard class must retain a positive dispatch share")
	}
}

func TestUnknownActivityAndInvalidPriorityFailClosed(t *testing.T) {
	if _, err := RouteActivity("shell"); err == nil {
		t.Fatal("unknown Activity kind must not be routed")
	}
	invalid := []DispatchPriority{
		{PriorityKey: 0, FairnessKey: HighFairnessKey, FairnessWeight: 1},
		{PriorityKey: 6, FairnessKey: HighFairnessKey, FairnessWeight: 1},
		{PriorityKey: 3, FairnessKey: "", FairnessWeight: 1},
		{PriorityKey: 3, FairnessKey: HighFairnessKey, FairnessWeight: 0},
		{PriorityKey: 3, FairnessKey: HighFairnessKey, FairnessWeight: 1001},
	}
	for _, priority := range invalid {
		if err := priority.Validate(); err == nil {
			t.Fatalf("expected invalid priority to fail: %#v", priority)
		}
	}
}
