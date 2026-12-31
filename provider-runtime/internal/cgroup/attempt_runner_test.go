package cgroup

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

var errAttemptRunnerTestReceiptRequired = errors.New("Attempt termination receipt is required")

type memoryScopeLifecycleStore struct {
	mu         sync.Mutex
	states     map[string]string
	identities map[string]AttemptScopeIdentity
	receipts   map[string]VerifiedTerminationReceipt
}

func newMemoryScopeLifecycleStore() *memoryScopeLifecycleStore {
	return &memoryScopeLifecycleStore{
		states: map[string]string{}, identities: map[string]AttemptScopeIdentity{},
		receipts: map[string]VerifiedTerminationReceipt{},
	}
}

func (s *memoryScopeLifecycleStore) RegisterAttemptScope(ctx context.Context, claim ScopeClaim, identity AttemptScopeIdentity) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	if err := ValidateAttemptScopeIdentity(identity); err != nil {
		return err
	}
	if claim.ResourceProfile == "control" || claim.AttemptID != identity.AttemptID ||
		claim.WorkerID != identity.WorkerID || claim.JobID != identity.JobID ||
		claim.WorkflowID != identity.WorkflowID || claim.StageID != identity.StageID {
		return ErrInvalidScopeIdentity
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if _, exists := s.states[identity.AttemptID]; exists {
		return ErrCgroupScopeExists
	}
	s.states[identity.AttemptID] = "REGISTERED"
	s.identities[identity.AttemptID] = identity
	return nil
}

func (s *memoryScopeLifecycleStore) MarkAttemptScopeTerminationPending(ctx context.Context, identity AttemptScopeIdentity) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.matches(identity) {
		return ErrInvalidScopeIdentity
	}
	if s.states[identity.AttemptID] != "REGISTERED" && s.states[identity.AttemptID] != "TERMINATION_PENDING" {
		return ErrInvalidScopeIdentity
	}
	s.states[identity.AttemptID] = "TERMINATION_PENDING"
	return nil
}

func (s *memoryScopeLifecycleStore) PersistAttemptTerminationReceipt(ctx context.Context, envelope TerminationReceiptEnvelope, publicKeys map[string]ed25519.PublicKey) (VerifiedTerminationReceipt, error) {
	if err := ctx.Err(); err != nil {
		return VerifiedTerminationReceipt{}, err
	}
	verified, err := VerifyTerminationReceipt(envelope, publicKeys)
	if err != nil {
		return VerifiedTerminationReceipt{}, err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	identity := s.identities[verified.Payload.AttemptID]
	if s.states[identity.AttemptID] != "TERMINATION_PENDING" {
		return VerifiedTerminationReceipt{}, errAttemptRunnerTestReceiptRequired
	}
	s.states[identity.AttemptID] = "RECEIPT_PERSISTED"
	s.receipts[identity.AttemptID] = verified
	return verified, nil
}

func (s *memoryScopeLifecycleStore) MarkAttemptScopeCleanupPending(ctx context.Context, identity AttemptScopeIdentity, _ string) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.matches(identity) {
		return ErrInvalidScopeIdentity
	}
	state := s.states[identity.AttemptID]
	if state != "TERMINATION_PENDING" && state != "RECEIPT_PERSISTED" && state != "CLEANUP_PENDING" {
		return errAttemptRunnerTestReceiptRequired
	}
	s.states[identity.AttemptID] = "CLEANUP_PENDING"
	return nil
}

func (s *memoryScopeLifecycleStore) MarkAttemptScopeCleanupComplete(ctx context.Context, identity AttemptScopeIdentity) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.matches(identity) || s.states[identity.AttemptID] != "CLEANUP_PENDING" {
		return errAttemptRunnerTestReceiptRequired
	}
	if _, ok := s.receipts[identity.AttemptID]; !ok {
		return errAttemptRunnerTestReceiptRequired
	}
	s.states[identity.AttemptID] = "CLEANED"
	return nil
}

func (s *memoryScopeLifecycleStore) MarkAttemptScopeMissing(ctx context.Context, identity AttemptScopeIdentity) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.matches(identity) {
		return ErrInvalidScopeIdentity
	}
	s.states[identity.AttemptID] = "MISSING"
	return nil
}

func (s *memoryScopeLifecycleStore) matches(identity AttemptScopeIdentity) bool {
	existing, ok := s.identities[identity.AttemptID]
	return ok && sameScopeIdentity(existing, identity)
}

func sameScopeIdentity(left, right AttemptScopeIdentity) bool {
	return left.AttemptID == right.AttemptID && left.StageID == right.StageID &&
		left.WorkflowID == right.WorkflowID && left.JobID == right.JobID &&
		left.WorkerID == right.WorkerID && left.LeaseIdentitySHA256 == right.LeaseIdentitySHA256 &&
		left.ScopeID == right.ScopeID && left.Device == right.Device &&
		left.Inode == right.Inode && left.BootID == right.BootID
}

func (s *memoryScopeLifecycleStore) state(attemptID string) string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.states[attemptID]
}

func TestVerifyAttemptScopeFileIdentityBindsOpenedDirectory(t *testing.T) {
	dir := t.TempDir()
	file, err := os.Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer file.Close()

	claim := ScopeClaim{
		AttemptID: "attempt-identity", JobID: "job-identity",
		WorkflowID: "workflow-identity", StageID: "stage-identity",
		WorkerID: "worker-identity", LeaseToken: "lease-identity",
	}
	identity, err := attemptScopeIdentity(claim, dir)
	if err != nil {
		t.Fatal(err)
	}
	if err := verifyAttemptScopeFileIdentity(file, identity); err != nil {
		t.Fatalf("matching opened cgroup identity rejected: %v", err)
	}
	identity.Inode++
	if err := verifyAttemptScopeFileIdentity(file, identity); err == nil {
		t.Fatal("mismatched opened cgroup inode was accepted")
	}
}

func TestApplyAttemptLimitsWritesAndReadsBackAllRequiredControls(t *testing.T) {
	dir := t.TempDir()
	for _, name := range []string{"cpu.max", "memory.max", "memory.swap.max", "memory.oom.group", "pids.max"} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte("0"), 0600); err != nil {
			t.Fatal(err)
		}
	}
	limits := Limits{
		CPUQuotaPercent: 80, MemoryMaxBytes: 1 << 30,
		MemorySwapMaxBytes: 0, TasksMax: 32, Timeout: 10 * time.Second,
	}
	if err := applyAttemptLimits(dir, limits); err != nil {
		t.Fatal(err)
	}
	expected := map[string]string{
		"cpu.max": "80000 100000", "memory.max": "1073741824",
		"memory.swap.max": "0", "memory.oom.group": "1", "pids.max": "32",
	}
	for name, want := range expected {
		got, err := os.ReadFile(filepath.Join(dir, name))
		if err != nil {
			t.Fatal(err)
		}
		if strings.TrimSpace(string(got)) != want {
			t.Fatalf("%s read-back = %q, want %q", name, got, want)
		}
	}
}

func TestSanitizedAttemptEnvironmentRemovesReceiptSigningSecret(t *testing.T) {
	got := sanitizedAttemptEnvironment([]string{
		"PATH=/usr/bin", "ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64=secret", "APP_MODE=test",
	})
	joined := strings.Join(got, "\n")
	if strings.Contains(joined, "PRIVATE_KEY") || !strings.Contains(joined, "PATH=/usr/bin") ||
		!strings.Contains(joined, "APP_MODE=test") {
		t.Fatalf("unexpected child environment: %q", joined)
	}
}

func TestAttemptResultErrorCodeMapsCancellationAndResourceLimits(t *testing.T) {
	if got := attemptResultErrorCode(nil, context.DeadlineExceeded, nil); got != "execution_timeout" {
		t.Fatalf("deadline mapping = %q", got)
	}
	if got := attemptResultErrorCode(nil, context.Canceled, nil); got != "execution_cancelled" {
		t.Fatalf("cancel mapping = %q", got)
	}
	if got := attemptResultErrorCode(nil, errors.New("orphaned descendants"), nil); got != "orphan_process_killed" {
		t.Fatalf("orphan mapping = %q", got)
	}
	if got := attemptResultErrorCode(nil, nil, map[string]int64{"memory_oom_kill_events": 1}); got != "memory_limit_exceeded" {
		t.Fatalf("OOM mapping = %q", got)
	}
	if got := attemptResultErrorCode(nil, nil, map[string]int64{"pids_max_events": 1}); got != "pids_limit_exceeded" {
		t.Fatalf("pids mapping = %q", got)
	}
	if got := attemptResultErrorCode(nil, context.Canceled, map[string]int64{"pids_max_events": 0}); got != "execution_cancelled" {
		t.Fatalf("PID seal must not override cancellation mapping = %q", got)
	}
	if got := attemptResultErrorCode(nil, context.DeadlineExceeded, map[string]int64{"pids_max_events": 1}); got != "pids_limit_exceeded" {
		t.Fatalf("workload PID-limit mapping must remain higher priority = %q", got)
	}
}

func TestNewAttemptRunnerRequiresTrustedSigningKey(t *testing.T) {
	privateKey := ed25519.NewKeyFromSeed(bytes.Repeat([]byte{1}, ed25519.SeedSize))
	wrongKey := ed25519.NewKeyFromSeed(bytes.Repeat([]byte{2}, ed25519.SeedSize))
	_, err := NewAttemptRunner(AttemptRunnerConfig{
		CgroupRoot: "/sys/fs/cgroup", HelperPath: "/usr/bin/true",
		ReceiptKeyID: "worker-key-test", ReceiptPrivateKey: privateKey,
		ReceiptPublicKeys: map[string]ed25519.PublicKey{
			"worker-key-test": wrongKey.Public().(ed25519.PublicKey),
		},
		Store: newMemoryScopeLifecycleStore(),
	})
	if err == nil || !strings.Contains(err.Error(), "trusted key set") {
		t.Fatalf("expected trusted-key mismatch, got %v", err)
	}
}

func TestAttemptRunnerAtomicAdmissionIntegration(t *testing.T) {
	if os.Getenv("VIDEO_CGROUP_ATOMIC_INTEGRATION") != "1" {
		t.Skip("set VIDEO_CGROUP_ATOMIC_INTEGRATION=1 on a delegated cgroup v2 host")
	}
	root := os.Getenv("VIDEO_SERVICE_CGROUP_ROOT")
	helper := os.Getenv("VIDEO_CGROUP_EXEC_HELPER")
	if root == "" || helper == "" {
		t.Fatal("CI must provide VIDEO_SERVICE_CGROUP_ROOT and VIDEO_CGROUP_EXEC_HELPER")
	}
	privateKey := ed25519.NewKeyFromSeed(bytes.Repeat([]byte{9}, ed25519.SeedSize))
	publicKeys := map[string]ed25519.PublicKey{
		"worker-key-integration": privateKey.Public().(ed25519.PublicKey),
	}
	// The native helper is shared with the existing Python worker. Keep the
	// historical [helper, cgroup_fd, "--", command, ...] invocation working.
	legacyScopePath := filepath.Join(root, fmt.Sprintf("legacy-compat-%d", time.Now().UnixNano()))
	if err := os.Mkdir(legacyScopePath, 0755); err != nil {
		t.Fatalf("create legacy compatibility cgroup: %v", err)
	}
	for name, value := range map[string]string{
		"cpu.max": "80000 100000", "memory.max": "536870912",
		"memory.swap.max": "0", "memory.oom.group": "1", "pids.max": "8",
	} {
		if err := os.WriteFile(filepath.Join(legacyScopePath, name), []byte(value), 0644); err != nil {
			t.Fatalf("configure legacy compatibility cgroup %s: %v", name, err)
		}
	}
	legacyScope, err := os.Open(legacyScopePath)
	if err != nil {
		t.Fatalf("open legacy compatibility cgroup: %v", err)
	}
	legacyCommand := exec.Command(helper, "3", "--", "/usr/bin/true")
	legacyCommand.ExtraFiles = []*os.File{legacyScope}
	legacyErr := legacyCommand.Run()
	_ = legacyScope.Close()
	if legacyErr != nil {
		t.Fatalf("legacy Python helper invocation failed: %v", legacyErr)
	}
	legacyEvents, err := readCgroupKeyValues(filepath.Join(legacyScopePath, "cgroup.events"))
	if err != nil || legacyEvents["populated"] != 0 {
		t.Fatalf("legacy helper left its cgroup populated: events=%v err=%v", legacyEvents, err)
	}
	if err := os.Remove(legacyScopePath); err != nil {
		t.Fatalf("remove legacy compatibility cgroup: %v", err)
	}

	store := newMemoryScopeLifecycleStore()
	runner, err := NewAttemptRunner(AttemptRunnerConfig{
		CgroupRoot: root, HelperPath: helper, ReceiptKeyID: "worker-key-integration",
		ReceiptPrivateKey: privateKey, ReceiptPublicKeys: publicKeys, Store: store,
		PollInterval: 25 * time.Millisecond, KillTimeout: 5 * time.Second,
	})
	if err != nil {
		t.Fatal(err)
	}
	runWithLimits := func(suffix, command string, args []string, parent context.Context, limits Limits) (AttemptResult, error) {
		claim := ScopeClaim{
			AttemptID: fmt.Sprintf("ci-%s-%d", suffix, time.Now().UnixNano()),
			JobID:     "job-ci", WorkflowID: "workflow-ci", StageID: "stage-ci",
			WorkerID: "worker-ci", ResourceProfile: "standard", LeaseToken: "lease-ci-" + suffix,
		}
		limits.Timeout = 10 * time.Second
		return runner.Run(parent, AttemptRequest{Claim: claim, Command: command, Args: args, Limits: limits})
	}
	run := func(suffix, command string, args []string, parent context.Context) (AttemptResult, error) {
		limits, err := LimitsForAttempt(1)
		if err != nil {
			t.Fatalf("load default Attempt limits: %v", err)
		}
		return runWithLimits(suffix, command, args, parent, limits)
	}

	normal, err := run("normal", "/usr/bin/true", nil, context.Background())
	if err != nil {
		t.Fatalf("normal atomic Attempt: result=%#v err=%v", normal, err)
	}
	if normal.Outcome != "NATURAL_EXIT" || normal.ExitCode == nil || *normal.ExitCode != 0 ||
		normal.Receipt.ReceiptSHA256 == "" || store.state(normal.Identity.AttemptID) != "CLEANED" {
		t.Fatalf("normal Attempt was not receipted and cleaned: %#v state=%s", normal, store.state(normal.Identity.AttemptID))
	}
	if _, err := os.Stat(filepath.Join(root, normal.Identity.ScopeID)); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("normal Attempt cgroup was not removed: %v", err)
	}

	tree, err := run("tree", "/bin/sh", []string{"-c", "sleep 30 & exit 0"}, context.Background())
	var executionError *AttemptExecutionError
	if !errors.As(err, &executionError) || executionError.Code != "orphan_process_killed" {
		t.Fatalf("expected orphan descendant termination, got result=%#v err=%v", tree, err)
	}
	if tree.Outcome != "CGROUP_KILL" || store.state(tree.Identity.AttemptID) != "CLEANED" {
		t.Fatalf("descendant cgroup was not killed, receipted and cleaned: %#v state=%s", tree, store.state(tree.Identity.AttemptID))
	}

	cancelContext, cancel := context.WithTimeout(context.Background(), 250*time.Millisecond)
	defer cancel()
	cancelled, err := run("cancel", "/bin/sleep", []string{"30"}, cancelContext)
	if !errors.As(err, &executionError) || executionError.Code != "execution_timeout" {
		t.Fatalf("expected cancellation termination, got result=%#v err=%v", cancelled, err)
	}
	if cancelled.Outcome != "CGROUP_KILL" || store.state(cancelled.Identity.AttemptID) != "CLEANED" {
		t.Fatalf("cancelled cgroup was not killed, receipted and cleaned: %#v state=%s", cancelled, store.state(cancelled.Identity.AttemptID))
	}

	counterFailureRunner, err := NewAttemptRunner(AttemptRunnerConfig{
		CgroupRoot: root, HelperPath: helper, ReceiptKeyID: "worker-key-integration",
		ReceiptPrivateKey: privateKey, ReceiptPublicKeys: publicKeys, Store: store,
		PollInterval: 25 * time.Millisecond, KillTimeout: 5 * time.Second,
	})
	if err != nil {
		t.Fatal(err)
	}
	counterReadErr := errors.New("simulated pids.events read failure")
	counterFailureRunner.readPidsMaxEventsFn = func(string) (int64, error) {
		return 0, counterReadErr
	}
	counterFailureLimits, err := LimitsForAttempt(1)
	if err != nil {
		t.Fatal(err)
	}
	counterFailureLimits.Timeout = 250 * time.Millisecond
	counterFailure, counterFailureErr := counterFailureRunner.Run(context.Background(), AttemptRequest{
		Claim: ScopeClaim{
			AttemptID: fmt.Sprintf("ci-pids-read-failure-%d", time.Now().UnixNano()),
			JobID:     "job-ci", WorkflowID: "workflow-ci", StageID: "stage-ci",
			WorkerID: "worker-ci", ResourceProfile: "standard", LeaseToken: "lease-ci-pids-read-failure",
		},
		Command: "/bin/sleep", Args: []string{"30"}, Limits: counterFailureLimits,
	})
	if !errors.Is(counterFailureErr, counterReadErr) ||
		store.state(counterFailure.Identity.AttemptID) != "CLEANUP_PENDING" {
		t.Fatalf("PID-counter read failure was not preserved after cleanup: result=%#v state=%s err=%v",
			counterFailure, store.state(counterFailure.Identity.AttemptID), counterFailureErr)
	}
	counterFailureEvents, err := readCgroupKeyValues(filepath.Join(root, counterFailure.Identity.ScopeID, "cgroup.events"))
	if err != nil || counterFailureEvents["populated"] != 0 {
		t.Fatalf("PID-counter read failure bypassed bounded termination: events=%v err=%v", counterFailureEvents, err)
	}
	if err := os.Remove(filepath.Join(root, counterFailure.Identity.ScopeID)); err != nil {
		t.Fatalf("remove empty PID-counter failure cgroup: %v", err)
	}

	// Exercise the descendant branch too: the leader exits while a child
	// remains, and a failed PID-counter read must not bypass cgroup.kill.
	counterDescendantLimits, err := LimitsForAttempt(1)
	if err != nil {
		t.Fatal(err)
	}
	counterDescendantLimits.Timeout = 10 * time.Second
	counterDescendant, counterDescendantErr := counterFailureRunner.Run(context.Background(), AttemptRequest{
		Claim: ScopeClaim{
			AttemptID: fmt.Sprintf("ci-pids-descendant-read-failure-%d", time.Now().UnixNano()),
			JobID:     "job-ci", WorkflowID: "workflow-ci", StageID: "stage-ci",
			WorkerID: "worker-ci", ResourceProfile: "standard", LeaseToken: "lease-ci-pids-descendant-read-failure",
		},
		Command: "/bin/sh", Args: []string{"-c", "sleep 30 & exit 0"}, Limits: counterDescendantLimits,
	})
	if !errors.Is(counterDescendantErr, counterReadErr) ||
		store.state(counterDescendant.Identity.AttemptID) != "CLEANUP_PENDING" {
		t.Fatalf("descendant PID-counter failure was not preserved after cleanup: result=%#v state=%s err=%v",
			counterDescendant, store.state(counterDescendant.Identity.AttemptID), counterDescendantErr)
	}
	counterDescendantEvents, err := readCgroupKeyValues(filepath.Join(root, counterDescendant.Identity.ScopeID, "cgroup.events"))
	if err != nil || counterDescendantEvents["populated"] != 0 {
		t.Fatalf("descendant PID-counter failure bypassed bounded termination: events=%v err=%v",
			counterDescendantEvents, err)
	}
	if err := os.Remove(filepath.Join(root, counterDescendant.Identity.ScopeID)); err != nil {
		t.Fatalf("remove empty descendant PID-counter failure cgroup: %v", err)
	}

	// Force cancellation before the native helper reaches clone3. The sealed
	// cgroup must be reported as a timeout, not as missing host capability.
	delayedHelper := filepath.Join(t.TempDir(), "delayed-cgroup-helper")
	delayedScript := fmt.Sprintf("#!/bin/sh\nsleep 0.2\nexec %q \"$@\"\n", helper)
	if err := os.WriteFile(delayedHelper, []byte(delayedScript), 0700); err != nil {
		t.Fatalf("write delayed helper: %v", err)
	}
	delayedRunner, err := NewAttemptRunner(AttemptRunnerConfig{
		CgroupRoot: root, HelperPath: delayedHelper, ReceiptKeyID: "worker-key-integration",
		ReceiptPrivateKey: privateKey, ReceiptPublicKeys: publicKeys, Store: store,
		PollInterval: 25 * time.Millisecond, KillTimeout: 5 * time.Second,
	})
	if err != nil {
		t.Fatal(err)
	}
	delayedLimits, err := LimitsForAttempt(1)
	if err != nil {
		t.Fatal(err)
	}
	delayedLimits.Timeout = 50 * time.Millisecond
	delayed, delayedErr := delayedRunner.Run(context.Background(), AttemptRequest{
		Claim: ScopeClaim{
			AttemptID: fmt.Sprintf("ci-pre-admission-cancel-%d", time.Now().UnixNano()),
			JobID:     "job-ci", WorkflowID: "workflow-ci", StageID: "stage-ci",
			WorkerID: "worker-ci", ResourceProfile: "standard", LeaseToken: "lease-ci-pre-admission",
		},
		Command: "/usr/bin/true", Limits: delayedLimits,
	})
	if !errors.As(delayedErr, &executionError) || executionError.Code != "execution_timeout" ||
		delayed.ErrorCode != "execution_timeout" || store.state(delayed.Identity.AttemptID) != "MISSING" {
		t.Fatalf("pre-admission timeout was misclassified: result=%#v state=%s err=%v",
			delayed, store.state(delayed.Identity.AttemptID), delayedErr)
	}

	cpuLimits, err := LimitsForAttempt(1)
	if err != nil {
		t.Fatal(err)
	}
	cpuLimits.CPUQuotaPercent = 10
	cpuLimits.MemoryMaxBytes = 512 << 20
	cpuResult, cpuErr := runWithLimits("cpu-limit", "/usr/bin/python3",
		[]string{"-c", "import time; end=time.monotonic()+1.0; x=0\nwhile time.monotonic()<end: x+=1"},
		context.Background(), cpuLimits)
	if cpuErr != nil {
		t.Fatalf("CPU-limited Attempt: result=%#v err=%v", cpuResult, cpuErr)
	}
	if cpuResult.Metrics["cpu_nr_throttled"] == 0 || cpuResult.Metrics["cpu_throttled_usec"] == 0 {
		t.Fatalf("CPU quota did not produce observable throttling counters: %#v", cpuResult.Metrics)
	}

	pidsLimits, err := LimitsForAttempt(1)
	if err != nil {
		t.Fatal(err)
	}
	pidsLimits.TasksMax = 4
	pidsResult, pidsErr := runWithLimits("pids-limit", "/usr/bin/python3",
		[]string{"-c", "import os,time; children=[]\nfor i in range(32):\n try: pid=os.fork()\n except OSError: break\n if pid==0: time.sleep(0.1); os._exit(0)\n children.append(pid)\nfor pid in children: os.waitpid(pid,0)"},
		context.Background(), pidsLimits)
	if !errors.As(pidsErr, &executionError) || executionError.Code != "pids_limit_exceeded" ||
		pidsResult.Metrics["pids_max_events"] == 0 {
		t.Fatalf("PID limit was not enforced and mapped: result=%#v err=%v", pidsResult, pidsErr)
	}

	memoryLimits, err := LimitsForAttempt(1)
	if err != nil {
		t.Fatal(err)
	}
	memoryLimits.MemoryMaxBytes = 128 << 20
	memoryResult, memoryErr := runWithLimits("memory-limit", "/usr/bin/python3",
		[]string{"-c", "payload=bytearray(256*1024*1024)\nfor i in range(0,len(payload),4096): payload[i]=1"},
		context.Background(), memoryLimits)
	if !errors.As(memoryErr, &executionError) || executionError.Code != "memory_limit_exceeded" ||
		memoryResult.Metrics["memory_oom_kill_events"] == 0 {
		t.Fatalf("memory limit was not enforced and mapped: result=%#v err=%v", memoryResult, memoryErr)
	}

	cleanupFailure := errors.New("injected cgroup removal failure")
	cleanupRunner, err := NewAttemptRunner(AttemptRunnerConfig{
		CgroupRoot: root, HelperPath: helper, ReceiptKeyID: "worker-key-integration",
		ReceiptPrivateKey: privateKey, ReceiptPublicKeys: publicKeys, Store: store,
		PollInterval: 25 * time.Millisecond, KillTimeout: 5 * time.Second,
		RemoveCgroup: func(string) error { return cleanupFailure },
	})
	if err != nil {
		t.Fatal(err)
	}
	cleanupClaim := ScopeClaim{
		AttemptID: fmt.Sprintf("ci-cleanup-%d", time.Now().UnixNano()),
		JobID:     "job-ci", WorkflowID: "workflow-ci", StageID: "stage-ci",
		WorkerID: "worker-ci", ResourceProfile: "standard", LeaseToken: "lease-ci-cleanup",
	}
	cleanupLimits, err := LimitsForAttempt(1)
	if err != nil {
		t.Fatal(err)
	}
	cleanupLimits.Timeout = 10 * time.Second
	cleanupResult, cleanupErr := cleanupRunner.Run(context.Background(), AttemptRequest{
		Claim: cleanupClaim, Command: "/usr/bin/true", Limits: cleanupLimits,
	})
	if !errors.Is(cleanupErr, cleanupFailure) {
		t.Fatalf("expected injected cleanup failure, got result=%#v err=%v", cleanupResult, cleanupErr)
	}
	if cleanupResult.Receipt.ReceiptSHA256 == "" || store.state(cleanupResult.Identity.AttemptID) != "CLEANUP_PENDING" {
		t.Fatalf("cleanup failure did not preserve the verified receipt and pending state: %#v state=%s",
			cleanupResult, store.state(cleanupResult.Identity.AttemptID))
	}

	fakeMarker, fakeMarkerErr := run("fake-helper-output", "/bin/sh",
		[]string{"-c", "printf 'video-cgroup-exec: fake rejection\\n'; exit 125"},
		context.Background())
	if !errors.As(fakeMarkerErr, &executionError) || executionError.Code != "process_exit" {
		t.Fatalf("workload output must not impersonate helper admission status: result=%#v err=%v",
			fakeMarker, fakeMarkerErr)
	}
	if fakeMarker.Receipt.ReceiptSHA256 == "" || store.state(fakeMarker.Identity.AttemptID) != "CLEANED" {
		t.Fatalf("workload exit 125 was not receipted and cleaned as an admitted process: %#v state=%s",
			fakeMarker, store.state(fakeMarker.Identity.AttemptID))
	}

	cleanupPath := filepath.Join(root, cleanupResult.Identity.ScopeID)
	if _, err := os.Stat(cleanupPath); err != nil {
		t.Fatalf("cleanup failure unexpectedly removed the cgroup: %v", err)
	}
	if err := os.Remove(cleanupPath); err != nil {
		t.Fatalf("simulate successful supervisor cleanup: %v", err)
	}
	if err := store.MarkAttemptScopeCleanupComplete(context.Background(), cleanupResult.Identity); err != nil {
		t.Fatalf("reconcile cleanup after restart: %v", err)
	}
	if store.state(cleanupResult.Identity.AttemptID) != "CLEANED" {
		t.Fatal("cleanup recovery did not reach CLEANED")
	}
}
