package cgroup

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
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
	if _, err := os.ReadFile(filepath.Join(root, "cgroup.events")); err != nil {
		return fmt.Errorf("cgroup v2 event interface is unavailable: %w", err)
	}
	return nil
}

type Executor interface {
	Run(context.Context, string, ...string) error
	Output(context.Context, string, ...string) ([]byte, error)
}

type OSExecutor struct{}

func (OSExecutor) Run(ctx context.Context, name string, args ...string) error {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Stdin = nil
	cmd.Stdout = nil
	cmd.Stderr = nil
	return cmd.Run()
}

func (OSExecutor) Output(ctx context.Context, name string, args ...string) ([]byte, error) {
	return exec.CommandContext(ctx, name, args...).Output()
}

type Result struct {
	Unit                 string
	Outcome              string
	ExitCode             int
	Duration             time.Duration
	TerminationConfirmed bool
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
		confirmed := r.killAndConfirm(executor, systemctl, unit, killTimeout)
		result.TerminationConfirmed = confirmed
		if !confirmed {
			result.Outcome = "termination_unconfirmed"
			return result, errors.New("timed-out FFmpeg scope termination could not be confirmed")
		}
		return result, nil
	}
	if ctx.Err() != nil || errors.Is(contextErr, context.Canceled) || errors.Is(runErr, context.Canceled) {
		result.Outcome = "cancelled"
		result.ExitCode = 130
		confirmed := r.killAndConfirm(executor, systemctl, unit, killTimeout)
		result.TerminationConfirmed = confirmed
		if !confirmed {
			result.Outcome = "termination_unconfirmed"
			return result, errors.New("cancelled FFmpeg scope termination could not be confirmed")
		}
		return result, nil
	}
	if runErr == nil {
		result.Outcome = "succeeded"
		result.TerminationConfirmed = true
		return result, nil
	}

	// systemd-run --scope is synchronous: a returned exit status means the
	// scope command has completed. Timeout/cancellation take the explicit
	// kill-and-confirm path above.
	result.TerminationConfirmed = true
	code := exitCode(runErr)
	result.ExitCode = code
	switch code {
	case 137:
		result.Outcome = "resource_exceeded"
	case 124:
		result.Outcome = "timeout"
	case 1, 255:
		result.Outcome = "encoding_error"
	default:
		result.Outcome = "execution_error"
	}
	return result, nil
}

func (r Runner) killAndConfirm(executor Executor, systemctl, unit string, timeout time.Duration) bool {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	_ = executor.Run(
		ctx, systemctl, "--user", "kill", "--kill-whom=all", "--signal=KILL", unit,
	)
	state, err := executor.Output(
		ctx, systemctl, "--user", "show", "--property=ActiveState", "--value", unit,
	)
	if err != nil {
		return false
	}
	value := strings.TrimSpace(string(state))
	return value == "inactive" || value == "failed"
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
