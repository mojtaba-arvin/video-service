package config

import "testing"

func TestWorkerIsDisabledByDefault(t *testing.T) {
	cfg, err := LoadFrom(func(string) string { return "" })
	if err != nil {
		t.Fatal(err)
	}
	if cfg.Enabled {
		t.Fatal("Temporal worker must remain disabled by default")
	}
}

func TestEnabledWorkerRequiresAllConnectionSettings(t *testing.T) {
	values := map[string]string{"WORKFLOW_TEMPORAL_DISPATCH_ENABLED": "true"}
	_, err := LoadFrom(func(key string) string { return values[key] })
	if err == nil {
		t.Fatal("expected missing connection settings to fail closed")
	}
}

func TestEnabledWorkerRejectsURLAddress(t *testing.T) {
	values := validEnabledConfig()
	values["WORKFLOW_TEMPORAL_ADDRESS"] = "http://temporal:7233"
	_, err := LoadFrom(func(key string) string { return values[key] })
	if err == nil {
		t.Fatal("expected a URL Temporal address to be rejected")
	}
}

func TestEnabledWorkerRequiresDistinctTaskQueues(t *testing.T) {
	values := validEnabledConfig()
	values["WORKFLOW_TEMPORAL_TRANSCODE_TASK_QUEUE"] = values["WORKFLOW_TEMPORAL_CONTROL_TASK_QUEUE"]
	_, err := LoadFrom(func(key string) string { return values[key] })
	if err == nil {
		t.Fatal("expected identical control and transcode task queues to be rejected")
	}
}

func TestEnabledWorkerAcceptsCompleteConfig(t *testing.T) {
	values := validEnabledConfig()
	cfg, err := LoadFrom(func(key string) string { return values[key] })
	if err != nil {
		t.Fatal(err)
	}
	if !cfg.Enabled ||
		cfg.TemporalNamespace != "video" ||
		cfg.ControlTaskQueue != "video-control-queue" ||
		cfg.TranscodeTaskQueue != "video-transcode-queue" {
		t.Fatalf("unexpected worker config: %#v", cfg)
	}
}

func validEnabledConfig() map[string]string {
	return map[string]string{
		"WORKFLOW_TEMPORAL_DISPATCH_ENABLED":     "true",
		"DATABASE_URL":                           "postgres://db/video",
		"WORKFLOW_TEMPORAL_ADDRESS":              "temporal:7233",
		"WORKFLOW_TEMPORAL_NAMESPACE":            "video",
		"WORKFLOW_TEMPORAL_CONTROL_TASK_QUEUE":   "video-control-queue",
		"WORKFLOW_TEMPORAL_TRANSCODE_TASK_QUEUE": "video-transcode-queue",
		"WORKFLOW_TEMPORAL_WORKER_IDENTITY":      "worker-test",
	}
}
