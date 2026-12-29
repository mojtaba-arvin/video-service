package temporal

import "errors"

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
	ControlTaskQueue          = "video-control-queue"
	HighActivityTaskQueue     = "video-transcode-high-queue"
	StandardActivityTaskQueue = "video-transcode-standard-queue"

	DefaultHighActivityConcurrency     = 2
	DefaultStandardActivityConcurrency = 10
	DefaultProcessActivityConcurrency  = 12
)

type ActivityRoute struct {
	TaskQueue string
	Class     ActivityClass
}

func RouteActivity(kind ActivityKind) (ActivityRoute, error) {
	class, err := ClassForActivity(kind)
	if err != nil {
		return ActivityRoute{}, err
	}
	queue, err := ActivityQueueForClass(class)
	if err != nil {
		return ActivityRoute{}, err
	}
	return ActivityRoute{TaskQueue: queue, Class: class}, nil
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

func ActivityQueueForClass(class ActivityClass) (string, error) {
	switch class {
	case ActivityClassHigh:
		return HighActivityTaskQueue, nil
	case ActivityClassStandard:
		return StandardActivityTaskQueue, nil
	default:
		return "", errors.New("unknown provider Activity class")
	}
}

func WorkflowTaskQueue() string {
	return ControlTaskQueue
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
