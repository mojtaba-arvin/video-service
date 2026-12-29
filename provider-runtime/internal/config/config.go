package config

import (
	"errors"
	"fmt"
	"strings"
)

type Config struct {
	Enabled            bool
	DatabaseURL        string
	TemporalAddress    string
	TemporalNamespace  string
	ControlTaskQueue   string
	TranscodeTaskQueue string
	WorkerIdentity     string
}

func Load() (Config, error) {
	return LoadFrom(func(key string) string { return lookupEnv(key) })
}

// LoadFrom keeps environment parsing deterministic and directly testable.
func LoadFrom(getenv func(string) string) (Config, error) {
	var cfg Config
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
