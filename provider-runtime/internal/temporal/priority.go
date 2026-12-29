package temporal

import (
	"errors"
	"math"
)

type ActivityKind string

const (
	ActivityProbe       ActivityKind = "probe"
	ActivityThumbnail   ActivityKind = "thumbnail"
	ActivityCallback    ActivityKind = "callback"
	ActivityCleanup     ActivityKind = "cleanup"
	ActivityPlanOutputs ActivityKind = "plan_outputs"
	ActivityTranscode   ActivityKind = "transcode"
	ActivityPackage     ActivityKind = "package"
	ActivityPublish     ActivityKind = "publish"
)

type ActivityClass string

const (
	ActivityClassHigh     ActivityClass = "high"
	ActivityClassStandard ActivityClass = "standard"
)

const (
	ControlTaskQueue       = "video-control-queue"
	TranscodeTaskQueue     = "video-transcode-queue"
	DefaultPriorityKey     = 3
	HighFairnessKey        = "transcode-high"
	StandardFairnessKey    = "transcode-standard"
	HighFairnessWeight     = float32(2.0)
	StandardFairnessWeight = float32(1.0)
)

type DispatchPriority struct {
	PriorityKey    int
	FairnessKey    string
	FairnessWeight float32
}

type ActivityRoute struct {
	TaskQueue string
	Class     ActivityClass
	Priority  DispatchPriority
}

func RouteActivity(kind ActivityKind) (ActivityRoute, error) {
	class, err := ClassForActivity(kind)
	if err != nil {
		return ActivityRoute{}, err
	}
	priority := DispatchPriority{PriorityKey: DefaultPriorityKey}
	switch class {
	case ActivityClassHigh:
		priority.FairnessKey = HighFairnessKey
		priority.FairnessWeight = HighFairnessWeight
	case ActivityClassStandard:
		priority.FairnessKey = StandardFairnessKey
		priority.FairnessWeight = StandardFairnessWeight
	default:
		return ActivityRoute{}, errors.New("unsupported provider Activity class")
	}
	if err := priority.Validate(); err != nil {
		return ActivityRoute{}, err
	}
	return ActivityRoute{TaskQueue: TranscodeTaskQueue, Class: class, Priority: priority}, nil
}

func ClassForActivity(kind ActivityKind) (ActivityClass, error) {
	switch kind {
	case ActivityProbe, ActivityThumbnail, ActivityCallback, ActivityCleanup:
		return ActivityClassHigh, nil
	case ActivityPlanOutputs, ActivityTranscode, ActivityPackage, ActivityPublish:
		return ActivityClassStandard, nil
	default:
		return "", errors.New("unknown provider Activity kind")
	}
}

func WorkflowTaskQueue() string {
	return ControlTaskQueue
}

func (p DispatchPriority) Validate() error {
	if p.PriorityKey < 1 || p.PriorityKey > 5 {
		return errors.New("Temporal priority key must be between 1 and 5")
	}
	if p.FairnessKey == "" || len(p.FairnessKey) > 64 {
		return errors.New("Temporal fairness key must contain 1 to 64 bytes")
	}
	if math.IsNaN(float64(p.FairnessWeight)) || math.IsInf(float64(p.FairnessWeight), 0) || p.FairnessWeight < 0.001 || p.FairnessWeight > 1000 {
		return errors.New("Temporal fairness weight must be between 0.001 and 1000")
	}
	return nil
}
