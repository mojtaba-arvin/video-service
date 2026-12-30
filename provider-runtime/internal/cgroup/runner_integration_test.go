//go:build linux

package cgroup

import (
	"context"
	"fmt"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

type runnerOutcome struct {
	result Result
	err    error
}

func TestSystemdRunnerIntegration(t *testing.T) {
	if os.Getenv("VIDEO_CGROUP_SYSTEMD_INTEGRATION") != "1" {
		t.Skip("requires an explicitly provisioned systemd user manager and delegated cgroup v2 controllers")
	}
	if _, err := exec.LookPath("systemd-run"); err != nil {
		t.Fatal(err)
	}
	if _, err := exec.LookPath("systemctl"); err != nil {
		t.Fatal(err)
	}

	const cgroupRoot = "/sys/fs/cgroup"
	if err := VerifyCgroupV2Root(cgroupRoot); err != nil {
		t.Fatal(err)
	}
	runner := Runner{CgroupRoot: cgroupRoot, KillTimeout: 5 * time.Second}
	managerUnit := fmt.Sprintf("user@%d.service", os.Getuid())
	managerControlGroup, err := exec.Command("/usr/bin/systemctl", "show", managerUnit, "-p", "ControlGroup", "--value").Output()
	if err != nil {
		t.Fatalf("read delegated user manager cgroup: %v", err)
	}
	managerDir, err := runner.cgroupDirectory(strings.TrimSpace(string(managerControlGroup)))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := os.ReadFile(filepath.Join(managerDir, "cgroup.events")); err != nil {
		t.Fatalf("delegated user manager has no cgroup event interface: %v", err)
	}
	limits := Limits{
		CPUQuotaPercent:    80,
		MemoryMaxBytes:     128 * 1024 * 1024,
		MemorySwapMaxBytes: 0,
		TasksMax:           64,
		Timeout:            20 * time.Second,
	}

	request := Request{
		WorkflowID: "systemd-integration",
		ActivityID: "resource-limits",
		Attempt:    1,
		Command:    "/usr/bin/sleep",
		Args:       []string{"5"},
	}
	unit, err := UnitName(request)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 35*time.Second)
	defer cancel()
	runDone := make(chan runnerOutcome, 1)
	go func() {
		result, runErr := runner.Run(ctx, request, limits)
		runDone <- runnerOutcome{result: result, err: runErr}
	}()

	state, err := waitForSystemdScopeState(ctx, runner, unit, runDone)
	if err != nil {
		t.Fatalf("wait for transient scope %s: %v", unit, err)
	}
	cgroupDir, err := runner.cgroupDirectory(state.ControlGroup)
	if err != nil {
		t.Fatal(err)
	}
	assertCgroupFile(t, filepath.Join(cgroupDir, "memory.max"), strconv.FormatInt(limits.MemoryMaxBytes, 10))
	assertCgroupFile(t, filepath.Join(cgroupDir, "memory.swap.max"), "0")
	assertCgroupFile(t, filepath.Join(cgroupDir, "memory.oom.group"), "1")
	assertCgroupFile(t, filepath.Join(cgroupDir, "pids.max"), strconv.Itoa(limits.TasksMax))
	assertCPUQuota(t, filepath.Join(cgroupDir, "cpu.max"), limits.CPUQuotaPercent)

	select {
	case outcome := <-runDone:
		if outcome.err != nil {
			t.Fatalf("run bounded sleep in systemd scope: %v", outcome.err)
		}
		if outcome.result.Outcome != "succeeded" || !outcome.result.TerminationConfirmed {
			t.Fatalf("unexpected bounded-scope result: %#v", outcome.result)
		}
	case <-ctx.Done():
		t.Fatalf("bounded scope did not finish: %v", ctx.Err())
	}

	t.Run("cancellation kills the complete process tree", func(t *testing.T) {
		pidFile := filepath.Join(t.TempDir(), "child.pid")
		script := `import subprocess,sys,time; child=subprocess.Popen(["/usr/bin/sleep","30"]); open(sys.argv[1],"w").write(str(child.pid)); time.sleep(30)`
		cancelCtx, cancelRun := context.WithTimeout(context.Background(), 20*time.Second)
		defer cancelRun()
		cancelRequest := Request{
			WorkflowID: "systemd-integration",
			ActivityID: "process-tree-cancellation",
			Attempt:    1,
			Command:    "/usr/bin/python3",
			Args:       []string{"-c", script, pidFile},
		}
		cancelDone := make(chan runnerOutcome, 1)
		go func() {
			result, runErr := runner.Run(cancelCtx, cancelRequest, limits)
			cancelDone <- runnerOutcome{result: result, err: runErr}
		}()
		pid, err := waitForPIDFile(cancelCtx, pidFile)
		if err != nil {
			cancelRun()
			t.Fatal(err)
		}
		time.Sleep(250 * time.Millisecond)
		cancelRun()
		select {
		case outcome := <-cancelDone:
			if outcome.err != nil || outcome.result.Outcome != "cancelled" || !outcome.result.TerminationConfirmed {
				t.Fatalf("cancellation did not confirm scope termination: %#v %v", outcome.result, outcome.err)
			}
		case <-time.After(10 * time.Second):
			t.Fatal("cancelled systemd scope did not return")
		}
		if err := waitForProcessExit(pid, 3*time.Second); err != nil {
			t.Fatal(err)
		}
	})

	t.Run("memory OOM is classified as resource exhaustion", func(t *testing.T) {
		oomLimits := limits
		oomLimits.MemoryMaxBytes = 96 * 1024 * 1024
		oomLimits.Timeout = 15 * time.Second
		script := `import time; data=bytearray(512*1024*1024); [data.__setitem__(i,1) for i in range(0,len(data),4096)]; time.sleep(30)`
		oomRequest := Request{
			WorkflowID: "systemd-integration",
			ActivityID: "memory-oom",
			Attempt:    1,
			Command:    "/usr/bin/python3",
			Args:       []string{"-c", script},
		}
		result, err := runner.Run(context.Background(), oomRequest, oomLimits)
		if err != nil {
			t.Fatalf("OOM probe did not complete with confirmed cleanup: result=%#v error=%v", result, err)
		}
		if result.Outcome != "resource_exceeded" || !result.OOMKilled || !result.TerminationConfirmed {
			t.Fatalf("OOM was not evidenced and classified as resource exhaustion: %#v", result)
		}
	})
}

func waitForSystemdScopeState(ctx context.Context, runner Runner, unit string, runDone <-chan runnerOutcome) (systemdScopeState, error) {
	ticker := time.NewTicker(25 * time.Millisecond)
	defer ticker.Stop()
	for {
		probeCtx, cancel := context.WithTimeout(ctx, time.Second)
		state, err := runner.readScopeState(probeCtx, OSExecutor{}, "/usr/bin/systemctl", unit)
		cancel()
		if err == nil && state.ControlGroup != "" {
			return state, nil
		}
		select {
		case outcome := <-runDone:
			return systemdScopeState{}, fmt.Errorf("runner completed before scope became visible: result=%#v error=%v", outcome.result, outcome.err)
		default:
		}
		select {
		case <-ctx.Done():
			return systemdScopeState{}, ctx.Err()
		case <-ticker.C:
		}
	}
}

func assertCgroupFile(t *testing.T, path, expected string) {
	t.Helper()
	contents, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("read cgroup limit %s: %v", path, err)
	}
	if value := strings.TrimSpace(string(contents)); value != expected {
		t.Fatalf("unexpected cgroup limit %s: got %q, want %q", path, value, expected)
	}
}

func assertCPUQuota(t *testing.T, path string, percent int) {
	t.Helper()
	contents, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("read cgroup CPU quota %s: %v", path, err)
	}
	fields := strings.Fields(string(contents))
	if len(fields) != 2 || fields[0] == "max" {
		t.Fatalf("unexpected cgroup CPU quota %q", strings.TrimSpace(string(contents)))
	}
	quota, err := strconv.ParseFloat(fields[0], 64)
	if err != nil {
		t.Fatal(err)
	}
	period, err := strconv.ParseFloat(fields[1], 64)
	if err != nil || period <= 0 {
		t.Fatalf("invalid cgroup CPU period %q: %v", fields[1], err)
	}
	actual := quota / period * 100
	if math.Abs(actual-float64(percent)) > 1 {
		t.Fatalf("unexpected cgroup CPU quota: got %.1f%%, want %d%%", actual, percent)
	}
}

func waitForPIDFile(ctx context.Context, path string) (int, error) {
	ticker := time.NewTicker(25 * time.Millisecond)
	defer ticker.Stop()
	for {
		contents, err := os.ReadFile(path)
		if err == nil {
			pid, parseErr := strconv.Atoi(strings.TrimSpace(string(contents)))
			return pid, parseErr
		}
		if !os.IsNotExist(err) {
			return 0, err
		}
		select {
		case <-ctx.Done():
			return 0, fmt.Errorf("child process did not start before cancellation: %w", ctx.Err())
		case <-ticker.C:
		}
	}
}

func waitForProcessExit(pid int, timeout time.Duration) error {
	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		contents, err := os.ReadFile(fmt.Sprintf("/proc/%d/stat", pid))
		if os.IsNotExist(err) {
			return nil
		}
		if err != nil {
			return err
		}
		fields := strings.Fields(string(contents))
		if len(fields) > 2 && fields[2] == "Z" {
			return nil
		}
		time.Sleep(25 * time.Millisecond)
	}
	return fmt.Errorf("descendant process %d remained alive after scope termination", pid)
}
