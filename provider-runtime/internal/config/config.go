package config

import (
	"errors"
	"fmt"
	"strconv"
	"strings"
)

type Config struct {
	Enabled                      bool
	DatabaseURL                  string
	TemporalAddress              string
	TemporalNamespace            string
	ControlTaskQueue             string
	TranscodeTaskQueue           string
	WorkerIdentity               string
	ControlWorkflowConcurrency   int
	TranscodeActivityConcurrency int
}

func Load() (Config, error) {
	return LoadFrom(func(key string) string { return lookupEnv(key) })
}

// LoadFrom keeps environment parsing deterministic and directly testable.
func LoadFrom(getenv func(string) string) (Config, error) {
	cfg := Config{ControlWorkflowConcurrency: 50, TranscodeActivityConcurrency: 12}
	enabled := strings.TrimSpace(getenv("WORKFLOW_TEMPORAL_DISPATCH_ENABLED"))
	switch strings.ToLower(enabled) {
	case "", "0", "false", "no", "off":
		cfg.Enabled = false
		return cfg, nil
	case "1", "true", "yes", "on":
		cfg.Enabled = true
	default:
		return cfg, fmt.Errorf("WORKFLOW_TEMPORAL_DISPATCH_ENABLED must be a boolean")
	}

	cfg.DatabaseURL = strings.TrimSpace(getenv("DATABASE_URL"))
	cfg.TemporalAddress = strings.TrimSpace(getenv("WORKFLOW_TEMPORAL_ADDRESS"))
	cfg.TemporalNamespace = strings.TrimSpace(getenv("WORKFLOW_TEMPORAL_NAMESPACE"))
	cfg.ControlTaskQueue = strings.TrimSpace(getenv("WORKFLOW_TEMPORAL_CONTROL_TASK_QUEUE"))
	cfg.TranscodeTaskQueue = strings.TrimSpace(getenv("WORKFLOW_TEMPORAL_TRANSCODE_TASK_QUEUE"))
	cfg.WorkerIdentity = strings.TrimSpace(getenv("WORKFLOW_TEMPORAL_WORKER_IDENTITY"))
	var err error
	cfg.ControlWorkflowConcurrency, err = parseConcurrency(
		getenv("WORKFLOW_TEMPORAL_CONTROL_WORKFLOW_CONCURRENCY"),
		cfg.ControlWorkflowConcurrency, 1000,
	)
	if err != nil {
		return Config{}, fmt.Errorf("WORKFLOW_TEMPORAL_CONTROL_WORKFLOW_CONCURRENCY: %w", err)
	}
	cfg.TranscodeActivityConcurrency, err = parseConcurrency(
		getenv("WORKFLOW_TEMPORAL_TRANSCODE_ACTIVITY_CONCURRENCY"),
		cfg.TranscodeActivityConcurrency, 128,
	)
	if err != nil {
		return Config{}, fmt.Errorf("WORKFLOW_TEMPORAL_TRANSCODE_ACTIVITY_CONCURRENCY: %w", err)
	}

	required := map[string]string{
		"DATABASE_URL":                           cfg.DatabaseURL,
		"WORKFLOW_TEMPORAL_ADDRESS":              cfg.TemporalAddress,
		"WORKFLOW_TEMPORAL_NAMESPACE":            cfg.TemporalNamespace,
		"WORKFLOW_TEMPORAL_CONTROL_TASK_QUEUE":   cfg.ControlTaskQueue,
		"WORKFLOW_TEMPORAL_TRANSCODE_TASK_QUEUE": cfg.TranscodeTaskQueue,
		"WORKFLOW_TEMPORAL_WORKER_IDENTITY":      cfg.WorkerIdentity,
	}
	for name, value := range required {
		if value == "" {
			return Config{}, fmt.Errorf("%s is required when the Go Temporal worker is enabled", name)
		}
	}
	if strings.Contains(cfg.TemporalAddress, "://") {
		return Config{}, errors.New("WORKFLOW_TEMPORAL_ADDRESS must be host:port, not a URL")
	}
	if cfg.ControlTaskQueue == cfg.TranscodeTaskQueue {
		return Config{}, errors.New("Temporal control and transcode task queues must be distinct")
	}
	return cfg, nil
}

func parseConcurrency(raw string, fallback, maximum int) (int, error) {
	value := strings.TrimSpace(raw)
	if value == "" {
		return fallback, nil
	}
	parsed, err := strconv.Atoi(value)
	if err != nil || parsed < 1 || parsed > maximum {
		return 0, fmt.Errorf("must be an integer between 1 and %d", maximum)
	}
	return parsed, nil
}
