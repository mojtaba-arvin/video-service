package cgroup

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"testing"
	"time"
)

type fakeExitError int

func (e fakeExitError) Error() string { return "fake command exit" }
func (e fakeExitError) ExitCode() int { return int(e) }

type fakeExecutor struct {
	runCalls    [][]string
	outputCalls [][]string
	runErr      error
	output      []byte
	outputErr   error
}

func (f *fakeExecutor) Run(_ context.Context, name string, args ...string) error {
	f.runCalls = append(f.runCalls, append([]string{name}, args...))
	if len(f.runCalls) == 1 {
		return f.runErr
	}
	return nil
}

func (f *fakeExecutor) Output(_ context.Context, name string, args ...string) ([]byte, error) {
	f.outputCalls = append(f.outputCalls, append([]string{name}, args...))
	return f.output, f.outputErr
}

func testRoot(t *testing.T) string {
	t.Helper()
	root := t.TempDir()
	if err := os.WriteFile(filepath.Join(root, "cgroup.controllers"), []byte("cpu memory pids io"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "cgroup.events"), []byte("populated 0\nfrozen 0\n"), 0600); err != nil {
		t.Fatal(err)
	}
	return root
}

func TestLimitsForAttempt(t *testing.T) {
	first, err := LimitsForAttempt(1)
	if err != nil {
		t.Fatal(err)
	}
	second, err := LimitsForAttempt(2)
	if err != nil {
		t.Fatal(err)
	}
	if first.CPUQuotaPercent != 80 || first.MemoryMaxBytes != DefaultMemoryMaxBytes || first.MemorySwapMaxBytes != 0 || first.TasksMax != 256 || first.Timeout != 120*time.Second {
		t.Fatalf("unexpected first attempt limits: %#v", first)
	}
	if second.MemoryMaxBytes != RetryMemoryMaxBytes {
		t.Fatalf("unexpected retry memory: %#v", second)
	}
	if _, err := LimitsForAttempt(3); err == nil {
		t.Fatal("expected third attempt to be rejected")
	}
}

func TestBuildSystemdRunArgsUsesIsolatedScopeAndNoShell(t *testing.T) {
	req := Request{WorkflowID: "wf/secret", ActivityID: "transcode", Attempt: 1, Command: "/usr/bin/ffmpeg", Args: []string{"-i", "/tmp/input file.mp4", "/tmp/out.mp4"}}
	limits, _ := LimitsForAttempt(1)
	args, err := BuildSystemdRunArgs(req, limits)
	if err != nil {
		t.Fatal(err)
	}
	expected := []string{
		"--user", "--scope", "--quiet",
		"--unit=" + mustUnit(t, req),
		"--property=CPUQuota=80%",
		"--property=MemoryMax=2147483648",
		"--property=MemorySwapMax=0",
		"--property=TasksMax=256",
		"--", "/usr/bin/ffmpeg", "-i", "/tmp/input file.mp4", "/tmp/out.mp4",
	}
	if !reflect.DeepEqual(args, expected) {
		t.Fatalf("args mismatch\nwant %#v\n got %#v", expected, args)
	}
	for _, arg := range args {
		if arg == "wf/secret" {
			t.Fatal("raw workflow identity leaked into systemd unit arguments")
		}
	}
}

func mustUnit(t *testing.T, req Request) string {
	t.Helper()
	unit, err := UnitName(req)
	if err != nil {
		t.Fatal(err)
	}
	return unit
}

func TestVerifyCgroupV2RootRequiresControllersAndEvents(t *testing.T) {
	root := testRoot(t)
	if err := VerifyCgroupV2Root(root); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "cgroup.controllers"), []byte("cpu pids"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := VerifyCgroupV2Root(root); err == nil {
		t.Fatal("expected missing memory controller to fail closed")
	}
}

func TestRunnerMapsOOMAndTimeoutAndConfirmsTermination(t *testing.T) {
	root := testRoot(t)
	req := Request{WorkflowID: "workflow", ActivityID: "encode", Attempt: 1, Command: "/usr/bin/ffmpeg"}
	limits, _ := LimitsForAttempt(1)

	oom := &fakeExecutor{runErr: fakeExitError(137)}
	result, err := (Runner{CgroupRoot: root, Executor: oom}).Run(context.Background(), req, limits)
	if err != nil {
		t.Fatal(err)
	}
	if result.Outcome != "resource_exceeded" || result.ExitCode != 137 || !result.TerminationConfirmed {
		t.Fatalf("unexpected OOM result: %#v", result)
	}

	timedOut := &fakeExecutor{runErr: context.DeadlineExceeded, output: []byte("inactive\n")}
	result, err = (Runner{CgroupRoot: root, Executor: timedOut}).Run(context.Background(), req, limits)
	if err != nil {
		t.Fatal(err)
	}
	if result.Outcome != "timeout" || result.ExitCode != 124 || !result.TerminationConfirmed {
		t.Fatalf("unexpected timeout result: %#v", result)
	}
	if len(timedOut.runCalls) != 2 || len(timedOut.outputCalls) != 1 {
		t.Fatalf("expected run, kill and state verification: %#v", timedOut)
	}
}

func TestRunnerFailsClosedWhenTimeoutTerminationCannotBeConfirmed(t *testing.T) {
	root := testRoot(t)
	req := Request{WorkflowID: "workflow", ActivityID: "encode", Attempt: 1, Command: "/usr/bin/ffmpeg"}
	limits, _ := LimitsForAttempt(1)
	executor := &fakeExecutor{runErr: context.DeadlineExceeded, outputErr: errors.New("systemd state unavailable")}
	result, err := (Runner{CgroupRoot: root, Executor: executor}).Run(context.Background(), req, limits)
	if err == nil || result.Outcome != "termination_unconfirmed" || result.TerminationConfirmed {
		t.Fatalf("expected fail-closed termination result: %#v %v", result, err)
	}
}

func TestRequestRejectsShellAndRelativeCommands(t *testing.T) {
	for _, command := range []string{"ffmpeg", "/bin/sh -c id", "/usr/bin/../bin/ffmpeg"} {
		req := Request{WorkflowID: "wf", ActivityID: "act", Attempt: 1, Command: command}
		if err := req.Validate(); err == nil {
			t.Fatalf("expected command %q to be rejected", command)
		}
	}
}
