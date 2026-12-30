package cgroup

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strconv"
	"strings"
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
	scope := filepath.Join(root, "scope")
	if err := os.MkdirAll(scope, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(scope, "cgroup.events"), []byte("populated 0\nfrozen 0\n"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(scope, "memory.events"), []byte("low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\n"), 0600); err != nil {
		t.Fatal(err)
	}
	return root
}

const scopeStateOutput = "LoadState=loaded\nActiveState=inactive\nControlGroup=/scope\n"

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
		"--property=OOMPolicy=kill",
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

func TestOSExecutorCancellationDoesNotWaitForInheritedOutputDescriptor(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is required for the inherited-output-descriptor regression test")
	}
	sleep, err := exec.LookPath("sleep")
	if err != nil {
		t.Skip("sleep is required for the inherited-output-descriptor regression test")
	}
	pidFile := filepath.Join(t.TempDir(), "child.pid")
	script := `import subprocess,sys,time; child=subprocess.Popen([sys.argv[2],"30"]); open(sys.argv[1],"w").write(str(child.pid)); time.sleep(30)`
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan error, 1)
	go func() {
		done <- (OSExecutor{}).Run(ctx, python, "-c", script, pidFile, sleep)
	}()

	var childPID int
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		contents, readErr := os.ReadFile(pidFile)
		if readErr == nil {
			childPID, err = strconv.Atoi(strings.TrimSpace(string(contents)))
			if err != nil {
				t.Fatal(err)
			}
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	if childPID == 0 {
		cancel()
		t.Fatal("child process did not start")
	}
	cancel()
	select {
	case runErr := <-done:
		if runErr == nil {
			t.Fatal("cancelled command unexpectedly succeeded")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("OSExecutor waited for a descendant to close inherited output descriptors")
	}
	child, err := os.FindProcess(childPID)
	if err == nil {
		_ = child.Kill()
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

func TestVerifyCgroupV2RootRequiresControllers(t *testing.T) {
	root := testRoot(t)
	if err := os.Remove(filepath.Join(root, "cgroup.events")); err != nil {
		t.Fatal(err)
	}
	if err := VerifyCgroupV2Root(root); err != nil {
		t.Fatalf("mount root may not expose cgroup.events; scope-level verification is authoritative: %v", err)
	}
	if err := os.WriteFile(filepath.Join(root, "cgroup.controllers"), []byte("cpu pids"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := VerifyCgroupV2Root(root); err == nil {
		t.Fatal("expected missing memory controller to fail closed")
	}
}

func TestScopeEmptyAcceptsRemovedInactiveCgroup(t *testing.T) {
	root := t.TempDir()
	runner := Runner{CgroupRoot: root}
	state := systemdScopeState{LoadState: "loaded", ActiveState: "failed", ControlGroup: "/removed.scope"}
	executor := &fakeExecutor{output: []byte("LoadState=loaded\nActiveState=failed\nControlGroup=/removed.scope\n")}
	empty, err := runner.scopeEmpty(context.Background(), executor, "systemctl", "removed.scope")
	if err != nil || !empty {
		t.Fatalf("removed inactive cgroup must be confirmed empty: empty=%v err=%v state=%#v", empty, err, state)
	}
}

func TestRunnerFailsClosedWhenScopeEventInterfaceMissing(t *testing.T) {
	root := testRoot(t)
	if err := os.Remove(filepath.Join(root, "scope", "cgroup.events")); err != nil {
		t.Fatal(err)
	}
	req := Request{WorkflowID: "workflow", ActivityID: "encode", Attempt: 1, Command: "/usr/bin/ffmpeg"}
	limits, _ := LimitsForAttempt(1)
	executor := &fakeExecutor{output: []byte(strings.Replace(scopeStateOutput, "ActiveState=inactive", "ActiveState=active", 1))}
	result, err := (Runner{CgroupRoot: root, Executor: executor, KillTimeout: 40 * time.Millisecond}).Run(context.Background(), req, limits)
	if err == nil || result.Outcome != "termination_unconfirmed" || result.TerminationConfirmed {
		t.Fatalf("missing scope event interface must fail closed: %#v %v", result, err)
	}
}

func TestRunnerMapsOOMAndTimeoutAndConfirmsTermination(t *testing.T) {
	root := testRoot(t)
	req := Request{WorkflowID: "workflow", ActivityID: "encode", Attempt: 1, Command: "/usr/bin/ffmpeg"}
	limits, _ := LimitsForAttempt(1)

	oom := &fakeExecutor{runErr: fakeExitError(137), output: []byte(scopeStateOutput)}
	result, err := (Runner{CgroupRoot: root, Executor: oom}).Run(context.Background(), req, limits)
	if err != nil {
		t.Fatal(err)
	}
	if result.Outcome != "resource_exceeded" || result.ExitCode != 137 || !result.TerminationConfirmed {
		t.Fatalf("unexpected OOM result: %#v", result)
	}

	timedOut := &fakeExecutor{runErr: context.DeadlineExceeded, output: []byte(scopeStateOutput)}
	result, err = (Runner{CgroupRoot: root, Executor: timedOut}).Run(context.Background(), req, limits)
	if err != nil {
		t.Fatal(err)
	}
	if result.Outcome != "timeout" || result.ExitCode != 124 || !result.TerminationConfirmed {
		t.Fatalf("unexpected timeout result: %#v", result)
	}
	if len(timedOut.runCalls) != 1 || len(timedOut.outputCalls) != 1 {
		t.Fatalf("expected run, kill and state verification: %#v", timedOut)
	}
}

func TestRunnerFailsClosedWhenTimeoutTerminationCannotBeConfirmed(t *testing.T) {
	root := testRoot(t)
	req := Request{WorkflowID: "workflow", ActivityID: "encode", Attempt: 1, Command: "/usr/bin/ffmpeg"}
	limits, _ := LimitsForAttempt(1)
	executor := &fakeExecutor{runErr: context.DeadlineExceeded, outputErr: errors.New("systemd state unavailable")}
	result, err := (Runner{CgroupRoot: root, Executor: executor, KillTimeout: 40 * time.Millisecond}).Run(context.Background(), req, limits)
	if err == nil || result.Outcome != "termination_unconfirmed" || result.TerminationConfirmed {
		t.Fatalf("expected fail-closed termination result: %#v %v", result, err)
	}
}

func TestRunnerVerifiesScopeEmptyAfterSuccessfulCommand(t *testing.T) {
	root := testRoot(t)
	req := Request{WorkflowID: "workflow", ActivityID: "encode", Attempt: 1, Command: "/usr/bin/ffmpeg"}
	limits, _ := LimitsForAttempt(1)
	executor := &fakeExecutor{output: []byte(scopeStateOutput)}
	result, err := (Runner{CgroupRoot: root, Executor: executor}).Run(context.Background(), req, limits)
	if err != nil {
		t.Fatal(err)
	}
	if result.Outcome != "succeeded" || !result.TerminationConfirmed {
		t.Fatalf("unexpected successful result: %#v", result)
	}
}

func TestRunnerDoesNotAcceptFailedPopulatedScopeAsTerminated(t *testing.T) {
	root := testRoot(t)
	if err := os.WriteFile(filepath.Join(root, "scope", "cgroup.events"), []byte("populated 1\nfrozen 0\n"), 0600); err != nil {
		t.Fatal(err)
	}
	req := Request{WorkflowID: "workflow", ActivityID: "encode", Attempt: 1, Command: "/usr/bin/ffmpeg"}
	limits, _ := LimitsForAttempt(1)
	executor := &fakeExecutor{
		output: []byte("LoadState=loaded\nActiveState=failed\nControlGroup=/scope\n"),
	}
	result, err := (Runner{CgroupRoot: root, Executor: executor, KillTimeout: 40 * time.Millisecond}).Run(context.Background(), req, limits)
	if err == nil || result.Outcome != "termination_unconfirmed" || result.TerminationConfirmed {
		t.Fatalf("failed scope with live tasks must not confirm termination: %#v %v", result, err)
	}
}

func TestRunnerDistinguishesLauncherFailureFromEncodingFailure(t *testing.T) {
	root := testRoot(t)
	req := Request{WorkflowID: "workflow", ActivityID: "encode", Attempt: 1, Command: "/usr/bin/ffmpeg"}
	limits, _ := LimitsForAttempt(1)

	launcher := &fakeExecutor{
		runErr: fmt.Errorf("systemd-run failed to create scope: %w", fakeExitError(1)),
		output: []byte("LoadState=not-found\nActiveState=inactive\nControlGroup=\n"),
	}
	result, err := (Runner{CgroupRoot: root, Executor: launcher}).Run(context.Background(), req, limits)
	if err == nil || result.Outcome != "execution_error" || !result.TerminationConfirmed ||
		!strings.Contains(err.Error(), "failed to create scope") {
		t.Fatalf("launcher failure must preserve startup diagnostics: %#v %v", result, err)
	}

	command := &fakeExecutor{runErr: fakeExitError(1), output: []byte(scopeStateOutput)}
	result, err = (Runner{CgroupRoot: root, Executor: command}).Run(context.Background(), req, limits)
	if err != nil || result.Outcome != "encoding_error" || !result.TerminationConfirmed {
		t.Fatalf("started command failure must be encoding_error: %#v %v", result, err)
	}
}

func TestRunnerRequiresOOMEvidenceForSignalDerivedResourceFailure(t *testing.T) {
	root := testRoot(t)
	req := Request{WorkflowID: "workflow", ActivityID: "encode", Attempt: 1, Command: "/usr/bin/ffmpeg"}
	limits, _ := LimitsForAttempt(1)
	child := exec.Command("/bin/sleep", "5")
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	if err := child.Process.Kill(); err != nil {
		t.Fatal(err)
	}
	signalErr := child.Wait()
	if !wasKilledBySIGKILL(signalErr) {
		t.Fatalf("expected a real SIGKILL exit status, got %v", signalErr)
	}

	nonOOM := &fakeExecutor{runErr: signalErr, output: []byte(scopeStateOutput)}
	result, err := (Runner{CgroupRoot: root, Executor: nonOOM}).Run(context.Background(), req, limits)
	if err != nil || result.Outcome != "execution_error" || result.OOMKilled {
		t.Fatalf("SIGKILL without OOM evidence must remain execution_error: %#v %v", result, err)
	}

	if err := os.WriteFile(filepath.Join(root, "scope", "memory.events"), []byte("low 0\nhigh 0\nmax 0\noom 1\noom_kill 1\n"), 0600); err != nil {
		t.Fatal(err)
	}
	oom := &fakeExecutor{runErr: signalErr, output: []byte(scopeStateOutput)}
	result, err = (Runner{CgroupRoot: root, Executor: oom}).Run(context.Background(), req, limits)
	if err != nil || result.Outcome != "resource_exceeded" || !result.OOMKilled {
		t.Fatalf("SIGKILL with scope OOM evidence must be resource_exceeded: %#v %v", result, err)
	}
}

func TestRunnerUsesSystemdOOMResultWhenCgroupWasRemoved(t *testing.T) {
	root := testRoot(t)
	child := exec.Command("/bin/sleep", "5")
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	if err := child.Process.Kill(); err != nil {
		t.Fatal(err)
	}
	signalErr := child.Wait()
	if !wasKilledBySIGKILL(signalErr) {
		t.Fatalf("expected SIGKILL exit status, got %v", signalErr)
	}
	executor := &fakeExecutor{
		runErr: signalErr,
		output: []byte("LoadState=loaded\nActiveState=failed\nControlGroup=/removed.scope\nResult=oom-kill\n"),
	}
	req := Request{WorkflowID: "workflow", ActivityID: "encode", Attempt: 1, Command: "/usr/bin/ffmpeg"}
	limits, _ := LimitsForAttempt(1)
	result, err := (Runner{CgroupRoot: root, Executor: executor}).Run(context.Background(), req, limits)
	if err != nil || result.Outcome != "resource_exceeded" || !result.OOMKilled || !result.TerminationConfirmed {
		t.Fatalf("systemd OOM result must survive cgroup removal: result=%#v error=%v", result, err)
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
