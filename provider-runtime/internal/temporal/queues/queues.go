// Package queues defines the provider-owned Temporal queue topology.
// Queue names and activity routing are a versioned internal contract: do not
// replace the three physical queues with Temporal's experimental priority API.
package queues

import (
	"errors"
	"fmt"
)

const (
	DefaultHighPriorityActivityConcurrency = 2
	DefaultStandardActivityConcurrency     = 10
	DefaultProcessActivityConcurrency      = 12

	// WorkflowTaskQueue carries Workflow Tasks only.
	WorkflowTaskQueue = "video-control-queue"
	// HighPriorityActivityTaskQueue carries short, latency-sensitive Activities.
	HighPriorityActivityTaskQueue = "video-transcode-high-queue"
	// StandardActivityTaskQueue carries longer media-processing Activities.
	StandardActivityTaskQueue = "video-transcode-standard-queue"
)

type ActivityKind string

const (
	ActivityProbeVideo        ActivityKind = "probe_video"
	ActivityGenerateThumbnail ActivityKind = "generate_thumbnail"
	ActivityCallback          ActivityKind = "callback"
	ActivityCleanup           ActivityKind = "cleanup"
	ActivityLoadWorkflow      ActivityKind = "load_workflow"
	ActivityPlanOutputs       ActivityKind = "plan_outputs"
	ActivityTranscode         ActivityKind = "transcode"
	ActivityPackage           ActivityKind = "package"
	ActivityPublish           ActivityKind = "publish"
)

type ConcurrencyProfile struct {
	WorkflowTasks          int
	HighPriorityActivities int
	StandardActivities     int
}

// ReferenceProfile returns the initial 16-core sizing profile. These are
// bounded starting values, not universal host-capacity guarantees.
func ReferenceProfile() ConcurrencyProfile {
	return ConcurrencyProfile{
		WorkflowTasks:          50,
		HighPriorityActivities: 2,
		StandardActivities:     10,
	}
}

func QueueForWorkflow() string { return WorkflowTaskQueue }

// QueueForActivity fails closed for an unclassified Activity kind. Every
// process-bearing Activity must be assigned to exactly one independently
// bounded lane before it can be scheduled.
func QueueForActivity(kind ActivityKind) (string, error) {
	switch kind {
	case ActivityProbeVideo, ActivityGenerateThumbnail, ActivityCallback, ActivityCleanup, ActivityLoadWorkflow:
		return HighPriorityActivityTaskQueue, nil
	case ActivityPlanOutputs, ActivityTranscode, ActivityPackage, ActivityPublish:
		return StandardActivityTaskQueue, nil
	default:
		return "", fmt.Errorf("unknown provider Activity kind %q", kind)
	}
}

// ValidateActivityConcurrency keeps the two Activity lanes within the process budget.
// QueueForOperation maps the immutable ExecutionPlan operation vocabulary to
// the ADR 0030 physical Activity queues. Unknown operations fail closed.
func QueueForOperation(operation string) (string, error) {
	switch operation {
	case "video.input.check", "video.input.download", "video.input.analyze",
		"video.inputs.funnel", "video.output.bucket.check", "video.output.key.check",
		"video.thumbnail.generate", "video.webhook.deliver":
		return HighPriorityActivityTaskQueue, nil
	case "video.hls.package", "video.dash.package", "video.watermark.apply",
		"video.output.upload_file", "video.output.upload_directory":
		return StandardActivityTaskQueue, nil
	default:
		return "", fmt.Errorf("unknown provider ExecutionPlan operation %q", operation)
	}
}

func ValidateActivityConcurrency(high, standard, processLimit int) error {
	if high < 1 || standard < 1 || processLimit < 1 {
		return errors.New("Activity concurrency values must be positive")
	}
	if high+standard > processLimit {
		return errors.New("high and standard Activity concurrency exceed the process budget")
	}
	return nil
}
