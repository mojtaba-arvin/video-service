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
	if cfg.ControlWorkflowConcurrency != 50 ||
		cfg.HighPriorityActivityConcurrency != 2 ||
		cfg.StandardActivityConcurrency != 10 ||
		cfg.ProcessActivityConcurrency != 12 {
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

func TestEnabledWorkerRequiresThreeDistinctTaskQueues(t *testing.T) {
	cases := []struct {
		name string
		key  string
	}{
		{"high equals control", "WORKFLOW_TEMPORAL_HIGH_ACTIVITY_TASK_QUEUE"},
		{"standard equals control", "WORKFLOW_TEMPORAL_STANDARD_ACTIVITY_TASK_QUEUE"},
		{"standard equals high", "WORKFLOW_TEMPORAL_STANDARD_ACTIVITY_TASK_QUEUE"},
	}
	for _, testCase := range cases {
		t.Run(testCase.name, func(t *testing.T) {
			values := validEnabledConfig()
			switch testCase.name {
			case "high equals control":
				values[testCase.key] = values["WORKFLOW_TEMPORAL_CONTROL_TASK_QUEUE"]
			case "standard equals control":
				values[testCase.key] = values["WORKFLOW_TEMPORAL_CONTROL_TASK_QUEUE"]
			case "standard equals high":
				values[testCase.key] = values["WORKFLOW_TEMPORAL_HIGH_ACTIVITY_TASK_QUEUE"]
			}
			if _, err := LoadFrom(func(key string) string { return values[key] }); err == nil {
				t.Fatal("expected duplicate Temporal task queues to be rejected")
			}
		})
	}
}

func TestEnabledWorkerRejectsQueueNamesOutsideFrozenTopology(t *testing.T) {
	values := validEnabledConfig()
	values["WORKFLOW_TEMPORAL_HIGH_ACTIVITY_TASK_QUEUE"] = "custom-high-queue"
	if _, err := LoadFrom(func(key string) string { return values[key] }); err == nil {
		t.Fatal("expected queue names outside ADR 0030 to be rejected")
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
		cfg.HighPriorityActivityTaskQueue != "video-transcode-high-queue" ||
		cfg.StandardActivityTaskQueue != "video-transcode-standard-queue" {
		t.Fatalf("unexpected worker config: %#v", cfg)
	}
}

func validEnabledConfig() map[string]string {
	return map[string]string{
		"WORKFLOW_TEMPORAL_DISPATCH_ENABLED":             "true",
		"DATABASE_URL":                                   "postgres://db/video",
		"WORKFLOW_TEMPORAL_ADDRESS":                      "temporal:7233",
		"WORKFLOW_TEMPORAL_NAMESPACE":                    "video",
		"WORKFLOW_TEMPORAL_CONTROL_TASK_QUEUE":           "video-control-queue",
		"WORKFLOW_TEMPORAL_HIGH_ACTIVITY_TASK_QUEUE":     "video-transcode-high-queue",
		"WORKFLOW_TEMPORAL_STANDARD_ACTIVITY_TASK_QUEUE": "video-transcode-standard-queue",
		"WORKFLOW_TEMPORAL_WORKER_IDENTITY":              "worker-test",
	}
}

func TestEnabledWorkerAcceptsIndependentConcurrencyOverrides(t *testing.T) {
	values := validEnabledConfig()
	values["WORKFLOW_TEMPORAL_CONTROL_WORKFLOW_CONCURRENCY"] = "40"
	values["WORKFLOW_TEMPORAL_HIGH_ACTIVITY_CONCURRENCY"] = "3"
	values["WORKFLOW_TEMPORAL_STANDARD_ACTIVITY_CONCURRENCY"] = "9"
	values["WORKFLOW_TEMPORAL_PROCESS_ACTIVITY_CONCURRENCY"] = "12"
	cfg, err := LoadFrom(func(key string) string { return values[key] })
	if err != nil {
		t.Fatal(err)
	}
	if cfg.ControlWorkflowConcurrency != 40 ||
		cfg.HighPriorityActivityConcurrency != 3 ||
		cfg.StandardActivityConcurrency != 9 ||
		cfg.ProcessActivityConcurrency != 12 {
		t.Fatalf("unexpected concurrency overrides: %#v", cfg)
	}
}

func TestEnabledWorkerRejectsInvalidConcurrency(t *testing.T) {
	cases := []struct {
		key   string
		value string
	}{
		{"WORKFLOW_TEMPORAL_CONTROL_WORKFLOW_CONCURRENCY", "0"},
		{"WORKFLOW_TEMPORAL_CONTROL_WORKFLOW_CONCURRENCY", "not-an-int"},
		{"WORKFLOW_TEMPORAL_HIGH_ACTIVITY_CONCURRENCY", "0"},
		{"WORKFLOW_TEMPORAL_STANDARD_ACTIVITY_CONCURRENCY", "129"},
		{"WORKFLOW_TEMPORAL_PROCESS_ACTIVITY_CONCURRENCY", "0"},
	}
	for _, testCase := range cases {
		values := validEnabledConfig()
		values[testCase.key] = testCase.value
		if _, err := LoadFrom(func(name string) string { return values[name] }); err == nil {
			t.Fatalf("expected invalid concurrency %s=%q to fail", testCase.key, testCase.value)
		}
	}
}

func TestEnabledWorkerRejectsActivityConcurrencyOverBudget(t *testing.T) {
	values := validEnabledConfig()
	values["WORKFLOW_TEMPORAL_HIGH_ACTIVITY_CONCURRENCY"] = "3"
	values["WORKFLOW_TEMPORAL_STANDARD_ACTIVITY_CONCURRENCY"] = "10"
	values["WORKFLOW_TEMPORAL_PROCESS_ACTIVITY_CONCURRENCY"] = "12"
	if _, err := LoadFrom(func(key string) string { return values[key] }); err == nil {
		t.Fatal("expected Activity concurrency above the process budget to fail")
	}
}
