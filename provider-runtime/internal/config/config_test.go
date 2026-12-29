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
	if cfg.ControlWorkflowConcurrency != 50 || cfg.TranscodeActivityConcurrency != 12 {
		t.Fatalf("unexpected 16-core reference concurrency: %#v", cfg)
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

func TestEnabledWorkerAcceptsConcurrencyOverrides(t *testing.T) {
	values := validEnabledConfig()
	values["WORKFLOW_TEMPORAL_CONTROL_WORKFLOW_CONCURRENCY"] = "40"
	values["WORKFLOW_TEMPORAL_TRANSCODE_ACTIVITY_CONCURRENCY"] = "8"
	cfg, err := LoadFrom(func(key string) string { return values[key] })
	if err != nil {
		t.Fatal(err)
	}
	if cfg.ControlWorkflowConcurrency != 40 || cfg.TranscodeActivityConcurrency != 8 {
		t.Fatalf("unexpected concurrency overrides: %#v", cfg)
	}
}

func TestEnabledWorkerRejectsInvalidConcurrency(t *testing.T) {
	for key, value := range map[string]string{
		"WORKFLOW_TEMPORAL_CONTROL_WORKFLOW_CONCURRENCY": "0",
		"WORKFLOW_TEMPORAL_CONTROL_WORKFLOW_CONCURRENCY": "not-an-int",
		"WORKFLOW_TEMPORAL_TRANSCODE_ACTIVITY_CONCURRENCY": "129",
	} {
		values := validEnabledConfig()
		values[key] = value
		if _, err := LoadFrom(func(name string) string { return values[name] }); err == nil {
			t.Fatalf("expected invalid concurrency %s=%q to fail", key, value)
		}
	}
}
func TestEnabledWorkerRejectsInvalidConcurrency(t *testing.T) {
	cases := []struct {
		key   string
		value string
	}{
		{"WORKFLOW_TEMPORAL_CONTROL_WORKFLOW_CONCURRENCY", "0"},
		{"WORKFLOW_TEMPORAL_CONTROL_WORKFLOW_CONCURRENCY", "not-an-int"},
		{"WORKFLOW_TEMPORAL_TRANSCODE_ACTIVITY_CONCURRENCY", "129"},
	}
	for _, testCase := range cases {
		values := validEnabledConfig()
		values[testCase.key] = testCase.value
		if _, err := LoadFrom(func(name string) string { return values[name] }); err == nil {
			t.Fatalf("expected invalid concurrency %s=%q to fail", testCase.key, testCase.value)
		}
	}
}
