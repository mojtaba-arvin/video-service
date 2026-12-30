package cgroup

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const (
	DefaultCPUQuotaPercent = 80
	DefaultMemoryMaxBytes  = int64(2 * 1024 * 1024 * 1024)
	RetryMemoryMaxBytes    = int64(4 * 1024 * 1024 * 1024)
	DefaultTasksMax        = 256
	DefaultHardTimeout     = 120 * time.Second
	DefaultKillTimeout     = 5 * time.Second
)

var safeCommand = regexp.MustCompile(`^/[A-Za-z0-9_./+-]{1,512}$`)

type Limits struct {
	CPUQuotaPercent    int
	MemoryMaxBytes     int64
	MemorySwapMaxBytes int64
	TasksMax           int
	Timeout            time.Duration
}

func LimitsForAttempt(attempt int) (Limits, error) {
	if attempt < 1 || attempt > 2 {
		return Limits{}, errors.New("cgroup v2 permits one bounded memory escalation attempt")
	}
	memory := DefaultMemoryMaxBytes
	if attempt == 2 {
		memory = RetryMemoryMaxBytes
	}
	return Limits{
		CPUQuotaPercent:    DefaultCPUQuotaPercent,
		MemoryMaxBytes:     memory,
		MemorySwapMaxBytes: 0,
		TasksMax:           DefaultTasksMax,
		Timeout:            DefaultHardTimeout,
	}, nil
}

func (l Limits) Validate() error {
	if l.CPUQuotaPercent < 1 || l.CPUQuotaPercent > 1600 {
		return errors.New("CPU quota must be between 1 and 1600 percent")
	}
	if l.MemoryMaxBytes <= 0 || l.MemorySwapMaxBytes < 0 {
		return errors.New("memory limits must be positive and swap limit non-negative")
	}
	if l.TasksMax < 1 || l.TasksMax > 65536 {
		return errors.New("TasksMax must be between 1 and 65536")
	}
	if l.Timeout <= 0 || l.Timeout > 24*time.Hour {
		return errors.New("hard timeout must be greater than zero and at most 24 hours")
	}
	return nil
}

type Request struct {
	WorkflowID string
	ActivityID string
	Attempt    int
	Command    string
	Args       []string
}

func (r Request) Validate() error {
	if strings.TrimSpace(r.WorkflowID) == "" || strings.TrimSpace(r.ActivityID) == "" || r.Attempt < 1 {
		return errors.New("workflow, activity and positive attempt identities are required")
	}
	if !safeCommand.MatchString(r.Command) || filepath.Clean(r.Command) != r.Command {
		return errors.New("command must be a clean absolute executable path")
	}
	for _, arg := range r.Args {
		if strings.ContainsRune(arg, '\x00') {
			return errors.New("command arguments must not contain NUL")
		}
	}
	return nil
}

func UnitName(r Request) (string, error) {
	if err := r.Validate(); err != nil {
		return "", err
	}
	identity := fmt.Sprintf("%s\x00%s\x00%d", r.WorkflowID, r.ActivityID, r.Attempt)
	sum := sha256.Sum256([]byte(identity))
	return "ffmpeg-" + hex.EncodeToString(sum[:12]) + ".scope", nil
}

func BuildSystemdRunArgs(r Request, limits Limits) ([]string, error) {
	if err := r.Validate(); err != nil {
		return nil, err
	}
	if err := limits.Validate(); err != nil {
		return nil, err
	}
	unit, err := UnitName(r)
	if err != nil {
		return nil, err
	}
	args := []string{
		"--user",
		"--scope",
		"--quiet",
		"--unit=" + unit,
		"--property=CPUQuota=" + strconv.Itoa(limits.CPUQuotaPercent) + "%",
		"--property=MemoryMax=" + strconv.FormatInt(limits.MemoryMaxBytes, 10),
		"--property=MemorySwapMax=" + strconv.FormatInt(limits.MemorySwapMaxBytes, 10),
		"--property=OOMPolicy=kill",
		"--property=TasksMax=" + strconv.Itoa(limits.TasksMax),
		"--",
		r.Command,
	}
	return append(args, r.Args...), nil
}

func VerifyCgroupV2Root(root string) error {
	if !filepath.IsAbs(root) {
		return errors.New("cgroup v2 root must be an absolute path")
	}
	controllers, err := os.ReadFile(filepath.Join(root, "cgroup.controllers"))
	if err != nil {
		return fmt.Errorf("cgroup v2 controllers are unavailable: %w", err)
	}
	available := map[string]bool{}
	for _, item := range strings.Fields(string(controllers)) {
		available[item] = true
	}
	for _, required := range []string{"cpu", "memory", "pids"} {
		if !available[required] {
			return fmt.Errorf("required cgroup v2 controller %q is unavailable", required)
		}
	}
	return nil
}

type Executor interface {
	Run(context.Context, string, ...string) error
	Output(context.Context, string, ...string) ([]byte, error)
}

type OSExecutor struct{}

type commandExecutionError struct {
	command string
	output  string
	err     error
}

func (e *commandExecutionError) Error() string {
	if e.output == "" {
		return fmt.Sprintf("%s failed: %v", e.command, e.err)
	}
	return fmt.Sprintf("%s failed: %v: %s", e.command, e.err, e.output)
}

func (e *commandExecutionError) Unwrap() error { return e.err }

func (OSExecutor) Run(ctx context.Context, name string, args ...string) error {
	outputFile, err := os.CreateTemp("", "video-service-command-output-*")
	if err != nil {
		return &commandExecutionError{command: name, err: fmt.Errorf("create output capture: %w", err)}
	}
	outputPath := outputFile.Name()
	defer func() {
		_ = outputFile.Close()
		_ = os.Remove(outputPath)
	}()

	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Stdin = nil
	// Use a real file descriptor rather than os/exec's capture pipe. A process
	// launched inside a systemd scope may outlive systemd-run briefly and inherit
	// stdout/stderr; waiting for a pipe EOF would then block cancellation before
	// the runner can kill and verify the complete cgroup.
	cmd.Stdout = outputFile
	cmd.Stderr = outputFile
	err = cmd.Run()
	if err != nil {
		_ = outputFile.Sync()
		readFile, readErr := os.Open(outputPath)
		var output []byte
		if readErr == nil {
			output, _ = io.ReadAll(io.LimitReader(readFile, 64*1024))
			_ = readFile.Close()
		}
		return &commandExecutionError{
			command: name,
			output:  strings.TrimSpace(string(output)),
			err:     err,
		}
	}
	return nil
}

func (OSExecutor) Output(ctx context.Context, name string, args ...string) ([]byte, error) {
	return exec.CommandContext(ctx, name, args...).Output()
}

type Result struct {
	Unit                 string
	CgroupPath           string
	SystemdResult        string
	Outcome              string
	ExitCode             int
	Duration             time.Duration
	TerminationConfirmed bool
	OOMKilled            bool
}

type Runner struct {
	SystemdRunPath string
	SystemctlPath  string
	CgroupRoot     string
	Executor       Executor
	KillTimeout    time.Duration
}

func (r Runner) Run(ctx context.Context, request Request, limits Limits) (Result, error) {
	if err := request.Validate(); err != nil {
		return Result{}, err
	}
	if err := limits.Validate(); err != nil {
		return Result{}, err
	}
	if err := VerifyCgroupV2Root(r.CgroupRoot); err != nil {
		return Result{}, err
	}
	unit, err := UnitName(request)
	if err != nil {
		return Result{}, err
	}
	args, err := BuildSystemdRunArgs(request, limits)
	if err != nil {
		return Result{}, err
	}
	executor := r.Executor
	if executor == nil {
		executor = OSExecutor{}
	}
	systemdRun := r.SystemdRunPath
	if systemdRun == "" {
		systemdRun = "/usr/bin/systemd-run"
	}
	systemctl := r.SystemctlPath
	if systemctl == "" {
		systemctl = "/usr/bin/systemctl"
	}
	killTimeout := r.KillTimeout
	if killTimeout <= 0 {
		killTimeout = DefaultKillTimeout
	}

	started := time.Now()
	runCtx, cancel := context.WithTimeout(ctx, limits.Timeout)
	runErr := executor.Run(runCtx, systemdRun, args...)
	contextErr := runCtx.Err()
	cancel()
	result := Result{Unit: unit, ExitCode: 0, Duration: time.Since(started)}

	if errors.Is(contextErr, context.DeadlineExceeded) || errors.Is(runErr, context.DeadlineExceeded) {
		result.Outcome = "timeout"
		result.ExitCode = 124
		result.TerminationConfirmed = r.killAndConfirm(executor, systemctl, unit, killTimeout)
		if !result.TerminationConfirmed {
			result.Outcome = "termination_unconfirmed"
			return result, errors.New("timed-out FFmpeg scope termination could not be confirmed")
		}
		return result, nil
	}
	if ctx.Err() != nil || errors.Is(contextErr, context.Canceled) || errors.Is(runErr, context.Canceled) {
		result.Outcome = "cancelled"
		result.ExitCode = 130
		result.TerminationConfirmed = r.killAndConfirm(executor, systemctl, unit, killTimeout)
		if !result.TerminationConfirmed {
			result.Outcome = "termination_unconfirmed"
			return result, errors.New("cancelled FFmpeg scope termination could not be confirmed")
		}
		return result, nil
	}

	probeCtx, probeCancel := context.WithTimeout(context.Background(), killTimeout)
	state, stateErr := r.readScopeState(probeCtx, executor, systemctl, unit)
	probeCancel()
	if stateErr == nil {
		result.CgroupPath = state.ControlGroup
		result.SystemdResult = state.Result
	}
	scopeStarted := stateErr == nil && state.LoadState == "loaded" && (state.ControlGroup != "" || state.Result == "oom-kill")
	oomKilled := stateErr == nil && state.Result == "oom-kill"
	if stateErr == nil && state.ControlGroup != "" {
		oomKilled = oomKilled || r.scopeOOMKilled(state.ControlGroup)
	}
	result.OOMKilled = oomKilled

	// A completed launcher is not proof that descendants have exited. Confirm
	// cgroup.events populated=0; if anything remains, kill the complete scope
	// and wait for the kernel's cgroup event to report it empty.
	result.TerminationConfirmed = r.killAndConfirm(executor, systemctl, unit, killTimeout)
	if !result.TerminationConfirmed {
		result.Outcome = "termination_unconfirmed"
		if runErr == nil {
			return result, errors.New("completed FFmpeg scope still contains processes")
		}
		return result, fmt.Errorf("FFmpeg scope termination could not be confirmed: %w", runErr)
	}

	if runErr == nil {
		result.Outcome = "succeeded"
		return result, nil
	}

	code := exitCode(runErr)
	result.ExitCode = code
	switch {
	case code == 137:
		result.Outcome = "resource_exceeded"
	case wasKilledBySIGKILL(runErr) && oomKilled:
		result.Outcome = "resource_exceeded"
	case code == 124:
		result.Outcome = "timeout"
	case code == 1 && scopeStarted:
		result.Outcome = "encoding_error"
	case code == 1:
		result.Outcome = "execution_error"
		return result, fmt.Errorf("systemd scope startup failed before the command began: %w", runErr)
	case code == 255:
		result.Outcome = "execution_error"
		return result, fmt.Errorf("systemd scope execution failed: %w", runErr)
	default:
		result.Outcome = "execution_error"
	}
	return result, nil
}

type systemdScopeState struct {
	LoadState    string
	ActiveState  string
	ControlGroup string
	Result       string
}

func (r Runner) readScopeState(
	ctx context.Context,
	executor Executor,
	systemctl string,
	unit string,
) (systemdScopeState, error) {
	output, err := executor.Output(
		ctx,
		systemctl,
		"--user",
		"show",
		"--property=LoadState",
		"--property=ActiveState",
		"--property=ControlGroup",
		"--property=Result",
		unit,
	)
	if err != nil {
		return systemdScopeState{}, fmt.Errorf("read systemd scope state: %w", err)
	}
	values := map[string]string{}
	for _, line := range strings.Split(string(output), "\n") {
		key, value, ok := strings.Cut(strings.TrimSpace(line), "=")
		if ok {
			values[key] = value
		}
	}
	return systemdScopeState{
		LoadState:    values["LoadState"],
		ActiveState:  values["ActiveState"],
		ControlGroup: values["ControlGroup"],
		Result:       values["Result"],
	}, nil
}

func (r Runner) scopeEmpty(
	ctx context.Context,
	executor Executor,
	systemctl string,
	unit string,
) (bool, error) {
	state, err := r.readScopeState(ctx, executor, systemctl, unit)
	if err != nil {
		return false, err
	}
	if state.LoadState == "not-found" {
		return true, nil
	}
	if state.ControlGroup == "" {
		return state.ActiveState == "inactive" || state.ActiveState == "failed", nil
	}
	cgroupDir, err := r.cgroupDirectory(state.ControlGroup)
	if err != nil {
		return false, err
	}
	populated, found, err := readCgroupCounter(filepath.Join(cgroupDir, "cgroup.events"), "populated")
	if err != nil {
		if errors.Is(err, os.ErrNotExist) && (state.ActiveState == "inactive" || state.ActiveState == "failed") {
			// systemd/kernel removed an inactive scope's cgroup after all tasks exited.
			return true, nil
		}
		return false, err
	}
	return found && populated == 0, nil
}

func (r Runner) cgroupDirectory(controlGroup string) (string, error) {
	if !filepath.IsAbs(r.CgroupRoot) || !filepath.IsAbs(controlGroup) ||
		filepath.Clean(controlGroup) != controlGroup {
		return "", errors.New("systemd returned an invalid cgroup path")
	}
	root := filepath.Clean(r.CgroupRoot)
	directory := filepath.Join(root, strings.TrimPrefix(controlGroup, string(os.PathSeparator)))
	relative, err := filepath.Rel(root, directory)
	if err != nil || relative == ".." || strings.HasPrefix(relative, ".."+string(os.PathSeparator)) {
		return "", errors.New("systemd cgroup path escapes the configured cgroup v2 root")
	}
	return directory, nil
}

func readCgroupCounter(path, key string) (uint64, bool, error) {
	contents, err := os.ReadFile(path)
	if err != nil {
		return 0, false, fmt.Errorf("read cgroup event file %s: %w", path, err)
	}
	for _, line := range strings.Split(string(contents), "\n") {
		fields := strings.Fields(line)
		if len(fields) != 2 || fields[0] != key {
			continue
		}
		value, err := strconv.ParseUint(fields[1], 10, 64)
		if err != nil {
			return 0, false, fmt.Errorf("parse cgroup counter %q: %w", key, err)
		}
		return value, true, nil
	}
	return 0, false, nil
}

func (r Runner) scopeOOMKilled(controlGroup string) bool {
	cgroupDir, err := r.cgroupDirectory(controlGroup)
	if err != nil {
		return false
	}
	count, found, err := readCgroupCounter(filepath.Join(cgroupDir, "memory.events"), "oom_kill")
	return err == nil && found && count > 0
}

func (r Runner) waitForScopeEmpty(
	ctx context.Context,
	executor Executor,
	systemctl string,
	unit string,
) bool {
	ticker := time.NewTicker(25 * time.Millisecond)
	defer ticker.Stop()
	for {
		empty, err := r.scopeEmpty(ctx, executor, systemctl, unit)
		if err == nil && empty {
			return true
		}
		select {
		case <-ctx.Done():
			return false
		case <-ticker.C:
		}
	}
}

func (r Runner) killAndConfirm(executor Executor, systemctl, unit string, timeout time.Duration) bool {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	if empty, err := r.scopeEmpty(ctx, executor, systemctl, unit); err == nil && empty {
		return true
	}
	_ = executor.Run(
		ctx, systemctl, "--user", "kill", "--kill-whom=all", "--signal=KILL", unit,
	)
	return r.waitForScopeEmpty(ctx, executor, systemctl, unit)
}

func wasKilledBySIGKILL(err error) bool {
	var exitErr *exec.ExitError
	if !errors.As(err, &exitErr) || exitErr.ProcessState == nil {
		return false
	}
	status, ok := exitErr.ProcessState.Sys().(syscall.WaitStatus)
	return ok && status.Signaled() && status.Signal() == syscall.SIGKILL
}

type exitCoder interface {
	ExitCode() int
}

func exitCode(err error) int {
	var coded exitCoder
	if errors.As(err, &coded) {
		return coded.ExitCode()
	}
	return -1
}
