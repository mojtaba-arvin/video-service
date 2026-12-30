package temporal

import (
	"context"
	"errors"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	enumspb "go.temporal.io/api/enums/v1"
	"go.temporal.io/api/serviceerror"
	workflowservice "go.temporal.io/api/workflowservice/v1"
	"go.temporal.io/sdk/activity"
	"go.temporal.io/sdk/client"
	"go.temporal.io/sdk/worker"
	"go.temporal.io/sdk/workflow"
	"google.golang.org/protobuf/types/known/durationpb"

	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/temporal/queues"
)

const temporalSmokeQueue = "video-service-temporal-smoke-queue"

// TestTemporalServicePersistenceAfterRestartOrRestore is a separate exact-head
// acceptance check. It is intentionally run after the CI job has restarted and
// restored the Temporal databases, and fails if the durable Workflow history
// was not preserved.
func TestTemporalServicePersistenceAfterRestartOrRestore(t *testing.T) {
	if !temporalExternalStackRequested() {
		t.Skip("persistence verification requires an explicitly selected externally managed Temporal CI stack")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()

	cfg := startTemporalTestStack(t, ctx)
	if cfg.ownsStack {
		t.Fatal("explicit external-stack selection unexpectedly created a local stack")
	}
	verifyTemporalHistory(t, ctx, cfg, []string{
		cfg.workflowID,
		cfg.workflowID + "-worker-restart",
	})
}

func TestTemporalActivityQueuesRemainIndependentUnderSaturation(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Minute)
	defer cancel()

	cfg := startTemporalTestStack(t, ctx)
	if cfg.ownsStack {
		waitForTemporal(t, ctx, cfg.address)
	}
	ensureTemporalNamespace(t, ctx, cfg)
	temporalClient, err := dialTemporalClient(ctx, client.Options{
		HostPort:  cfg.address,
		Namespace: cfg.namespace,
		Identity:  "video-service-queue-saturation/" + cfg.workflowID,
	})
	if err != nil {
		t.Fatalf("connect to Temporal namespace %q: %v", cfg.namespace, err)
	}
	defer temporalClient.Close()

	standardStarted := make(chan struct{}, 1)
	releaseStandard := make(chan struct{})
	highCompleted := make(chan struct{}, 1)
	controlWorker := worker.New(temporalClient, queues.WorkflowTaskQueue, worker.Options{})
	highWorker := worker.New(temporalClient, queues.HighPriorityActivityTaskQueue, worker.Options{
		MaxConcurrentActivityExecutionSize: 1,
	})
	standardWorker := worker.New(temporalClient, queues.StandardActivityTaskQueue, worker.Options{
		MaxConcurrentActivityExecutionSize: 1,
	})
	controlWorker.RegisterWorkflow(queueSaturationWorkflow)
	standardWorker.RegisterActivityWithOptions(func(activityCtx context.Context) error {
		select {
		case standardStarted <- struct{}{}:
		default:
		}
		select {
		case <-releaseStandard:
			return nil
		case <-activityCtx.Done():
			return activityCtx.Err()
		}
	}, activity.RegisterOptions{Name: "standard-blocking"})
	highWorker.RegisterActivityWithOptions(func(context.Context) error {
		return nil
	}, activity.RegisterOptions{Name: "high-probe"})
	highWorker.RegisterActivityWithOptions(func(context.Context) error {
		select {
		case highCompleted <- struct{}{}:
		default:
		}
		return nil
	}, activity.RegisterOptions{Name: "high-completed"})

	workers := []worker.Worker{controlWorker, highWorker, standardWorker}
	startedWorkers := make([]worker.Worker, 0, len(workers))
	var releaseOnce sync.Once
	release := func() { releaseOnce.Do(func() { close(releaseStandard) }) }
	defer func() {
		release()
		for i := len(startedWorkers) - 1; i >= 0; i-- {
			startedWorkers[i].Stop()
		}
	}()
	for _, current := range workers {
		if err := current.Start(); err != nil {
			t.Fatalf("start Temporal queue worker: %v", err)
		}
		startedWorkers = append(startedWorkers, current)
	}

	workflowID := cfg.workflowID + "-queue-saturation"
	execution, err := temporalClient.ExecuteWorkflow(ctx, client.StartWorkflowOptions{
		ID:                       workflowID,
		TaskQueue:                queues.WorkflowTaskQueue,
		WorkflowExecutionTimeout: 2 * time.Minute,
	}, queueSaturationWorkflow)
	if err != nil {
		t.Fatalf("start queue saturation Workflow: %v", err)
	}
	select {
	case <-standardStarted:
	case <-ctx.Done():
		t.Fatalf("standard Activity did not occupy its reserved lane: %v", ctx.Err())
	}
	if err := temporalClient.SignalWorkflow(ctx, workflowID, execution.GetRunID(), "release-high-lane", true); err != nil {
		t.Fatalf("release high-priority Activity after standard lane saturation: %v", err)
	}
	select {
	case <-highCompleted:
		select {
		case <-releaseStandard:
			t.Fatal("standard Activity was released before the Workflow observed high-lane completion")
		default:
		}
	case <-time.After(15 * time.Second):
		t.Fatal("high-priority Activity did not complete while standard Activity lane was saturated")
	}
	release()
	if err := execution.Get(ctx, nil); err != nil {
		t.Fatalf("complete queue saturation Workflow: %v", err)
	}
}

func queueSaturationWorkflow(ctx workflow.Context) error {
	standardCtx := workflow.WithActivityOptions(ctx, workflow.ActivityOptions{
		TaskQueue:           queues.StandardActivityTaskQueue,
		StartToCloseTimeout: 2 * time.Minute,
	})
	highCtx := workflow.WithActivityOptions(ctx, workflow.ActivityOptions{
		TaskQueue:           queues.HighPriorityActivityTaskQueue,
		StartToCloseTimeout: 30 * time.Second,
	})
	standardFuture := workflow.ExecuteActivity(standardCtx, "standard-blocking")
	var releaseHigh bool
	workflow.GetSignalChannel(ctx, "release-high-lane").Receive(ctx, &releaseHigh)
	highFuture := workflow.ExecuteActivity(highCtx, "high-probe")
	if err := highFuture.Get(ctx, nil); err != nil {
		return err
	}
	markerCtx := workflow.WithActivityOptions(ctx, workflow.ActivityOptions{
		TaskQueue:           queues.HighPriorityActivityTaskQueue,
		StartToCloseTimeout: 30 * time.Second,
	})
	if err := workflow.ExecuteActivity(markerCtx, "high-completed").Get(ctx, nil); err != nil {
		return err
	}
	return standardFuture.Get(ctx, nil)
}

func TestTemporalServiceRoundTrip(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Minute)
	defer cancel()

	cfg := startTemporalTestStack(t, ctx)
	if cfg.ownsStack {
		waitForTemporal(t, ctx, cfg.address)
	}
	startupCtx, startupCancel := context.WithTimeout(ctx, 90*time.Second)
	healthClient, err := dialTemporalClient(startupCtx, client.Options{HostPort: cfg.address, Namespace: "default"})
	startupCancel()
	if err != nil {
		t.Fatalf("connect to healthy Temporal service: %v", err)
	}
	healthClient.Close()

	ensureTemporalNamespace(t, ctx, cfg)
	temporalClient, err := dialTemporalClient(ctx, client.Options{
		HostPort:  cfg.address,
		Namespace: cfg.namespace,
		Identity:  "video-service-test/" + cfg.workflowID,
	})
	if err != nil {
		t.Fatalf("connect to Temporal namespace %q: %v", cfg.namespace, err)
	}
	defer temporalClient.Close()

	if err := runTemporalRoundTrip(ctx, temporalClient, cfg.workflowID); err != nil {
		t.Fatalf("execute Temporal Workflow/Activity round trip: %v", err)
	}
	if err := runWorkerRestartScenario(t, ctx, temporalClient, cfg.address, cfg.namespace, cfg.workflowID+"-worker-restart"); err != nil {
		t.Fatalf("verify worker restart/reconnect: %v", err)
	}

	if !cfg.ownsStack {
		return
	}

	if err := runTemporalScript(ctx, cfg, "backup.sh"); err != nil {
		t.Fatalf("create consistent Temporal backup: %v", err)
	}
	if err := runTemporalScript(ctx, cfg, "upgrade-schema.sh"); err != nil {
		t.Fatalf("rehearse Temporal schema upgrade: %v", err)
	}
	if err := runTemporalCompose(ctx, cfg, "start", "temporal"); err != nil {
		t.Fatalf("restart Temporal after schema upgrade: %v", err)
	}
	waitForTemporal(t, ctx, cfg.address)
	verifyTemporalHistory(t, ctx, cfg, []string{cfg.workflowID, cfg.workflowID + "-worker-restart"})

	sentinelWorkflowID := cfg.workflowID + "-restore-sentinel"
	if err := runTemporalRoundTrip(ctx, temporalClient, sentinelWorkflowID); err != nil {
		t.Fatalf("create post-backup restore sentinel Workflow: %v", err)
	}

	if err := runTemporalScript(ctx, cfg, "restore.sh"); err != nil {
		t.Fatalf("restore both Temporal databases: %v", err)
	}
	waitForTemporal(t, ctx, cfg.address)
	verifyTemporalHistory(t, ctx, cfg, []string{cfg.workflowID, cfg.workflowID + "-worker-restart"})
	verifyTemporalWorkflowAbsent(t, ctx, cfg, sentinelWorkflowID)
}

type temporalTestConfig struct {
	root       string
	address    string
	namespace  string
	workflowID string
	project    string
	backupDir  string
	env        []string
	ownsStack  bool
}

func temporalExternalStackRequested() bool {
	return os.Getenv("TEMPORAL_USE_EXTERNAL_STACK") == "1"
}

func TestTemporalExternalStackRequiresExplicitOptIn(t *testing.T) {
	t.Setenv("TEMPORAL_INTEGRATION_ADDRESS", "127.0.0.1:7233")
	t.Setenv("TEMPORAL_USE_EXTERNAL_STACK", "")
	if temporalExternalStackRequested() {
		t.Fatal("an address alone must not select an externally managed Temporal stack")
	}
	t.Setenv("TEMPORAL_USE_EXTERNAL_STACK", "1")
	if !temporalExternalStackRequested() {
		t.Fatal("explicit external-stack opt-in was ignored")
	}
}

func startTemporalTestStack(t *testing.T, ctx context.Context) temporalTestConfig {
	t.Helper()
	workingDirectory, err := os.Getwd()
	if err != nil {
		t.Fatalf("resolve Temporal integration test working directory: %v", err)
	}
	root := filepath.Clean(filepath.Join(workingDirectory, "../../.."))

	if temporalExternalStackRequested() {
		address := os.Getenv("TEMPORAL_INTEGRATION_ADDRESS")
		if address == "" {
			t.Fatal("TEMPORAL_USE_EXTERNAL_STACK=1 requires TEMPORAL_INTEGRATION_ADDRESS")
		}
		return temporalTestConfig{
			root:       root,
			address:    address,
			namespace:  envOrDefault("TEMPORAL_NAMESPACE", "video-provider-ci"),
			workflowID: temporalWorkflowID(),
		}
	}
	if os.Getenv("CI") != "true" && os.Getenv("TEMPORAL_TEST_LOCAL_STACK") != "1" {
		t.Skip("set CI=true or TEMPORAL_TEST_LOCAL_STACK=1 to run the Temporal service lifecycle test")
	}

	project := "video-service-temporal-local-test"
	environment := "local"
	password := fmt.Sprintf("temporal-test-%d", os.Getpid())
	if configuredPassword := os.Getenv("TEMPORAL_DB_PASSWORD"); configuredPassword != "" {
		password = configuredPassword
	}
	shards := "512"
	namespace := "video-provider-local"
	if os.Getenv("CI") == "true" {
		project = "video-service-temporal-ci"
		environment = "ci"
		// Keep the test database password ephemeral; production credentials are not used here.
		shards = "4"
		namespace = "video-provider-ci"
	}
	backupDir, err := os.MkdirTemp("", "video-service-temporal-backup-")
	if err != nil {
		t.Fatalf("create temporary Temporal backup directory: %v", err)
	}
	cfg := temporalTestConfig{
		root:       root,
		address:    temporalTestAddress(),
		namespace:  envOrDefault("TEMPORAL_NAMESPACE", namespace),
		workflowID: temporalWorkflowID(),
		project:    project,
		backupDir:  backupDir,
		ownsStack:  true,
		env: []string{
			"COMPOSE_PROJECT_NAME=" + project,
			"TEMPORAL_DB_PASSWORD=" + password,
			"TEMPORAL_NUM_HISTORY_SHARDS=" + shards,
			"TEMPORAL_ENVIRONMENT=" + environment,
			"TEMPORAL_BACKUP_DIR=" + backupDir,
			"TEMPORAL_STOP_SERVER_FOR_BACKUP=1",
			"TEMPORAL_BACKUP_LEAVE_STOPPED=1",
			"TEMPORAL_ALLOW_DESTRUCTIVE_RESTORE=1",
			"TEMPORAL_SCHEMA_UPGRADE_APPROVED=1",
		},
	}

	t.Cleanup(func() {
		cleanupCtx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
		defer cancel()
		if t.Failed() {
			if output, err := temporalComposeOutput(cleanupCtx, cfg, "ps", "-a"); err == nil {
				t.Logf("Temporal Compose service status:\n%s", output)
			}
			if output, err := temporalComposeOutput(cleanupCtx, cfg, "logs", "--no-color"); err == nil {
				t.Logf("Temporal Compose logs:\n%s", output)
			}
		}
		if err := runTemporalCompose(cleanupCtx, cfg, "down", "--volumes", "--remove-orphans"); err != nil {
			t.Logf("clean up Temporal Compose stack: %v", err)
		}
		if err := os.RemoveAll(cfg.backupDir); err != nil {
			t.Logf("remove temporary Temporal backup directory: %v", err)
		}
	})

	if err := runTemporalCompose(ctx, cfg, "config", "--quiet"); err != nil {
		t.Fatalf("validate Temporal Compose model: %v", err)
	}
	if err := runTemporalCompose(ctx, cfg, "up", "-d"); err != nil {
		t.Fatalf("start pinned Temporal/PostgreSQL stack: %v", err)
	}
	return cfg
}

func ensureTemporalNamespace(t *testing.T, ctx context.Context, cfg temporalTestConfig) {
	t.Helper()
	admin, err := client.NewNamespaceClient(client.Options{HostPort: cfg.address, Namespace: "default"})
	if err != nil {
		t.Fatalf("create Temporal namespace client: %v", err)
	}
	defer admin.Close()
	if _, err := admin.Describe(ctx, cfg.namespace); err != nil {
		registerErr := admin.Register(ctx, &workflowservice.RegisterNamespaceRequest{
			Namespace:                        cfg.namespace,
			WorkflowExecutionRetentionPeriod: durationpb.New(7 * 24 * time.Hour),
		})
		if registerErr != nil {
			if _, describeErr := admin.Describe(ctx, cfg.namespace); describeErr != nil {
				t.Fatalf("register Temporal namespace %q: %v (describe after register: %v)", cfg.namespace, registerErr, describeErr)
			}
		} else {
			ticker := time.NewTicker(250 * time.Millisecond)
			defer ticker.Stop()
			for {
				if _, err := admin.Describe(ctx, cfg.namespace); err == nil {
					break
				}
				select {
				case <-ctx.Done():
					t.Fatalf("Temporal namespace %q did not become visible after registration: %v", cfg.namespace, ctx.Err())
				case <-ticker.C:
				}
			}
		}
	}
	waitForTemporalMatchingNamespace(t, ctx, cfg)
}

func waitForTemporalMatchingNamespace(t *testing.T, ctx context.Context, cfg temporalTestConfig) {
	t.Helper()
	var temporalClient client.Client
	var lastErr error
	queuesToCheck := []struct {
		name  string
		type_ enumspb.TaskQueueType
	}{
		{name: queues.WorkflowTaskQueue, type_: enumspb.TASK_QUEUE_TYPE_WORKFLOW},
		{name: queues.HighPriorityActivityTaskQueue, type_: enumspb.TASK_QUEUE_TYPE_ACTIVITY},
		{name: queues.StandardActivityTaskQueue, type_: enumspb.TASK_QUEUE_TYPE_ACTIVITY},
	}
	ticker := time.NewTicker(250 * time.Millisecond)
	defer ticker.Stop()
	for {
		if temporalClient == nil {
			temporalClient, lastErr = client.DialContext(ctx, client.Options{
				HostPort:  cfg.address,
				Namespace: cfg.namespace,
				Identity:  "video-service-namespace-readiness/" + cfg.workflowID,
			})
		}
		if temporalClient != nil {
			ready := true
			for _, queue := range queuesToCheck {
				if _, err := temporalClient.DescribeTaskQueue(ctx, queue.name, queue.type_); err != nil {
					lastErr = err
					ready = false
					break
				}
			}
			if ready {
				temporalClient.Close()
				return
			}
		}
		select {
		case <-ctx.Done():
			if temporalClient != nil {
				temporalClient.Close()
			}
			t.Fatalf("Temporal matching service did not recognize namespace %q: %v", cfg.namespace, lastErr)
		case <-ticker.C:
		}
	}
}

func runTemporalRoundTrip(ctx context.Context, temporalClient client.Client, workflowID string) error {
	w := worker.New(temporalClient, temporalSmokeQueue, worker.Options{})
	w.RegisterWorkflow(temporalServiceSmokeWorkflow)
	w.RegisterActivity(temporalServiceSmokeActivity)
	if err := w.Start(); err != nil {
		return fmt.Errorf("start Temporal smoke worker: %w", err)
	}
	defer w.Stop()

	run, err := temporalClient.ExecuteWorkflow(ctx, client.StartWorkflowOptions{
		ID:        workflowID,
		TaskQueue: temporalSmokeQueue,
	}, temporalServiceSmokeWorkflow, "roundtrip")
	if err != nil {
		return fmt.Errorf("start Temporal smoke Workflow: %w", err)
	}
	var result string
	if err := run.Get(ctx, &result); err != nil {
		return fmt.Errorf("wait for Temporal Workflow/Activity round trip: %w", err)
	}
	if result != "completed:roundtrip" {
		return fmt.Errorf("unexpected Temporal Workflow result %q", result)
	}
	return nil
}

func runWorkerRestartScenario(t *testing.T, ctx context.Context, firstClient client.Client, address, namespace, workflowID string) error {
	t.Helper()
	queue := temporalSmokeQueue + "-restart"
	firstWorker := worker.New(firstClient, queue, worker.Options{})
	firstWorker.RegisterWorkflow(temporalServiceRestartWorkflow)
	firstWorker.RegisterActivity(temporalServiceSmokeActivity)
	if err := firstWorker.Start(); err != nil {
		return fmt.Errorf("start first Temporal worker: %w", err)
	}
	firstWorkerRunning := true
	defer func() {
		if firstWorkerRunning {
			firstWorker.Stop()
		}
	}()

	run, err := firstClient.ExecuteWorkflow(ctx, client.StartWorkflowOptions{
		ID:        workflowID,
		TaskQueue: queue,
	}, temporalServiceRestartWorkflow)
	if err != nil {
		return fmt.Errorf("start worker-restart Workflow: %w", err)
	}
	if err := waitForWorkflowReady(ctx, firstClient, workflowID); err != nil {
		return fmt.Errorf("wait for Workflow to reach its durable signal wait: %w", err)
	}

	firstWorker.Stop()
	firstWorkerRunning = false

	secondClient, err := dialTemporalClient(ctx, client.Options{
		HostPort:  address,
		Namespace: namespace,
		Identity:  "video-service-test/worker-restart/" + workflowID,
	})
	if err != nil {
		return fmt.Errorf("reconnect second Temporal worker client: %w", err)
	}
	defer secondClient.Close()

	secondWorker := worker.New(secondClient, queue, worker.Options{})
	secondWorker.RegisterWorkflow(temporalServiceRestartWorkflow)
	secondWorker.RegisterActivity(temporalServiceSmokeActivity)
	if err := secondWorker.Start(); err != nil {
		return fmt.Errorf("start replacement Temporal worker: %w", err)
	}
	defer secondWorker.Stop()

	if err := firstClient.SignalWorkflow(ctx, workflowID, "", "continue", "restarted"); err != nil {
		return fmt.Errorf("signal Workflow after worker restart: %w", err)
	}
	var result string
	if err := run.Get(ctx, &result); err != nil {
		return fmt.Errorf("wait for Workflow after worker restart: %w", err)
	}
	if result != "completed:restarted" {
		return fmt.Errorf("unexpected result after worker restart: %q", result)
	}
	return nil
}

func waitForWorkflowReady(ctx context.Context, temporalClient client.Client, workflowID string) error {
	ticker := time.NewTicker(100 * time.Millisecond)
	defer ticker.Stop()
	for {
		value, err := temporalClient.QueryWorkflow(ctx, workflowID, "", "ready")
		if err == nil {
			var ready bool
			if value.Get(&ready) == nil && ready {
				return nil
			}
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-ticker.C:
		}
	}
}

func verifyTemporalHistory(t *testing.T, ctx context.Context, cfg temporalTestConfig, workflowIDs []string) {
	t.Helper()
	temporalClient, err := dialTemporalClient(ctx, client.Options{HostPort: cfg.address, Namespace: cfg.namespace})
	if err != nil {
		t.Fatalf("connect to Temporal service for history verification: %v", err)
	}
	defer temporalClient.Close()
	for _, id := range workflowIDs {
		description, err := temporalClient.DescribeWorkflowExecution(ctx, id, "")
		if err != nil {
			t.Fatalf("describe Workflow %q after restart/restore: %v", id, err)
		}
		info := description.GetWorkflowExecutionInfo()
		if info == nil || info.GetStatus() != enumspb.WORKFLOW_EXECUTION_STATUS_COMPLETED {
			t.Fatalf("Workflow %q is not completed after restart/restore: %#v", id, info)
		}

		expectedResult := "completed:roundtrip"
		if strings.HasSuffix(id, "-worker-restart") {
			expectedResult = "completed:restarted"
		}
		var actualResult string
		if err := temporalClient.GetWorkflow(ctx, id, "").Get(ctx, &actualResult); err != nil {
			t.Fatalf("read persisted Workflow result %q after restart/restore: %v", id, err)
		}
		if actualResult != expectedResult {
			t.Fatalf("Workflow %q result after restart/restore = %q, want %q", id, actualResult, expectedResult)
		}
	}
}

func temporalTestAddress() string {
	return net.JoinHostPort("127.0.0.1", envOrDefault("TEMPORAL_PORT", "7233"))
}

func TestTemporalTestAddressUsesConfiguredPort(t *testing.T) {
	t.Setenv("TEMPORAL_PORT", "17233")
	if got := temporalTestAddress(); got != "127.0.0.1:17233" {
		t.Fatalf("configured Temporal address = %q, want 127.0.0.1:17233", got)
	}
	t.Setenv("TEMPORAL_PORT", "")
	if got := temporalTestAddress(); got != "127.0.0.1:7233" {
		t.Fatalf("default Temporal address = %q, want 127.0.0.1:7233", got)
	}
}

func verifyTemporalWorkflowAbsent(t *testing.T, ctx context.Context, cfg temporalTestConfig, workflowID string) {
	t.Helper()
	temporalClient, err := dialTemporalClient(ctx, client.Options{HostPort: cfg.address, Namespace: cfg.namespace})
	if err != nil {
		t.Fatalf("connect to Temporal service for restore sentinel verification: %v", err)
	}
	defer temporalClient.Close()
	_, err = temporalClient.DescribeWorkflowExecution(ctx, workflowID, "")
	if err == nil {
		t.Fatalf("post-backup sentinel Workflow %q still exists after restore", workflowID)
	}
	var notFound *serviceerror.NotFound
	if !errors.As(err, &notFound) {
		t.Fatalf("checking restored-away sentinel Workflow %q returned unexpected error: %v", workflowID, err)
	}
}

func dialTemporalClient(ctx context.Context, options client.Options) (client.Client, error) {
	var lastErr error
	ticker := time.NewTicker(500 * time.Millisecond)
	defer ticker.Stop()
	for {
		attemptCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
		connected, err := client.DialContext(attemptCtx, options)
		if err == nil {
			if _, healthErr := connected.CheckHealth(attemptCtx, &client.CheckHealthRequest{}); healthErr == nil {
				cancel()
				return connected, nil
			} else {
				lastErr = healthErr
				connected.Close()
			}
		} else {
			lastErr = err
		}
		cancel()
		select {
		case <-ctx.Done():
			return nil, fmt.Errorf("Temporal service at %s did not become healthy: %w (last error: %v)", options.HostPort, ctx.Err(), lastErr)
		case <-ticker.C:
		}
	}
}

func waitForTemporal(t *testing.T, ctx context.Context, address string) {
	t.Helper()
	ticker := time.NewTicker(500 * time.Millisecond)
	defer ticker.Stop()
	for {
		dialer := net.Dialer{Timeout: 500 * time.Millisecond}
		conn, err := dialer.DialContext(ctx, "tcp", address)
		if err == nil {
			_ = conn.Close()
			return
		}
		select {
		case <-ctx.Done():
			t.Fatalf("Temporal gRPC frontend %s did not become ready: %v", address, ctx.Err())
		case <-ticker.C:
		}
	}
}

func runTemporalScript(ctx context.Context, cfg temporalTestConfig, script string) error {
	return runCommand(ctx, cfg.root, cfg.env, "sh", filepath.Join("scripts", "temporal", script))
}

func runTemporalCompose(ctx context.Context, cfg temporalTestConfig, args ...string) error {
	output, err := temporalComposeOutput(ctx, cfg, args...)
	if err != nil {
		return fmt.Errorf("docker compose %s: %w\n%s", strings.Join(args, " "), err, strings.TrimSpace(string(output)))
	}
	return nil
}

func temporalComposeOutput(ctx context.Context, cfg temporalTestConfig, args ...string) ([]byte, error) {
	composeArgs := []string{"compose", "--project-name", cfg.project, "--file", "compose.temporal.yaml"}
	composeArgs = append(composeArgs, args...)
	cmd := exec.CommandContext(ctx, "docker", composeArgs...)
	cmd.Dir = cfg.root
	cmd.Env = mergeEnvironment(os.Environ(), cfg.env)
	return cmd.CombinedOutput()
}

func runCommand(ctx context.Context, directory string, env []string, name string, args ...string) error {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Dir = directory
	cmd.Env = mergeEnvironment(os.Environ(), env)
	output, err := cmd.CombinedOutput()
	if err != nil {
		return fmt.Errorf("%s %s: %w\n%s", name, strings.Join(args, " "), err, strings.TrimSpace(string(output)))
	}
	return nil
}

func mergeEnvironment(base, overrides []string) []string {
	merged := append([]string(nil), base...)
	for _, override := range overrides {
		key, _, ok := strings.Cut(override, "=")
		if !ok {
			continue
		}
		filtered := merged[:0]
		for _, existing := range merged {
			if !strings.HasPrefix(existing, key+"=") {
				filtered = append(filtered, existing)
			}
		}
		merged = append(filtered, override)
	}
	return merged
}

func temporalWorkflowID() string {
	if id := os.Getenv("TEMPORAL_TEST_WORKFLOW_ID"); id != "" {
		return id
	}
	if runID := os.Getenv("GITHUB_RUN_ID"); runID != "" {
		return "video-service-temporal-" + runID + "-" + envOrDefault("GITHUB_RUN_ATTEMPT", "1")
	}
	return fmt.Sprintf("video-service-temporal-local-%d", os.Getpid())
}

func envOrDefault(key, fallback string) string {
	if value := os.Getenv(key); value != "" {
		return value
	}
	return fallback
}

func temporalServiceRestartWorkflow(ctx workflow.Context) (string, error) {
	if err := workflow.SetQueryHandler(ctx, "ready", func() (bool, error) {
		return true, nil
	}); err != nil {
		return "", err
	}
	var input string
	workflow.GetSignalChannel(ctx, "continue").Receive(ctx, &input)
	ctx = workflow.WithActivityOptions(ctx, workflow.ActivityOptions{
		StartToCloseTimeout: 10 * time.Second,
	})
	var result string
	if err := workflow.ExecuteActivity(ctx, temporalServiceSmokeActivity, input).Get(ctx, &result); err != nil {
		return "", err
	}
	return result, nil
}

func temporalServiceSmokeWorkflow(ctx workflow.Context, input string) (string, error) {
	ctx = workflow.WithActivityOptions(ctx, workflow.ActivityOptions{
		StartToCloseTimeout: 10 * time.Second,
	})
	var result string
	if err := workflow.ExecuteActivity(ctx, temporalServiceSmokeActivity, input).Get(ctx, &result); err != nil {
		return "", err
	}
	return result, nil
}

func temporalServiceSmokeActivity(_ context.Context, input string) (string, error) {
	return "completed:" + input, nil
}
