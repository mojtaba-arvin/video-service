package cgroup

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"golang.org/x/sys/unix"
)

var (
	ErrCgroupControllersUnavailable = errors.New("delegated cgroup v2 controllers are unavailable")
	ErrCgroupScopeExists            = errors.New("attempt cgroup scope already exists")
	ErrAtomicAdmissionUnavailable   = errors.New("atomic clone3 cgroup admission is unavailable")
	ErrCgroupScopeNotEmpty          = errors.New("attempt cgroup remains populated after termination")
)

type AttemptRunnerConfig struct {
	CgroupRoot        string
	HelperPath        string
	ReceiptKeyID      string
	ReceiptPrivateKey ed25519.PrivateKey
	ReceiptPublicKeys map[string]ed25519.PublicKey
	Store             ScopeLifecycleStore
	PollInterval      time.Duration
	KillTimeout       time.Duration
	RemoveCgroup      func(string) error
}

type AttemptRequest struct {
	Claim   ScopeClaim
	Command string
	Args    []string
	Limits  Limits
	Env     []string
}

type AttemptResult struct {
	Identity  AttemptScopeIdentity
	ExitCode  *int
	Outcome   string
	Metrics   map[string]int64
	Receipt   VerifiedTerminationReceipt
	Output    string
	ErrorCode string
}

type AttemptExecutionError struct {
	Code  string
	Cause error
}

func (e *AttemptExecutionError) Error() string {
	if e == nil {
		return "Attempt execution failed"
	}
	if e.Cause == nil {
		return e.Code
	}
	return fmt.Sprintf("%s: %v", e.Code, e.Cause)
}

func (e *AttemptExecutionError) Unwrap() error {
	if e == nil {
		return nil
	}
	return e.Cause
}

type AttemptRunner struct {
	config                AttemptRunnerConfig
	readPidsMaxEventsFn   func(string) (int64, error)
}

func NewAttemptRunner(config AttemptRunnerConfig) (*AttemptRunner, error) {
	if !filepath.IsAbs(config.CgroupRoot) {
		return nil, errors.New("attempt cgroup root must be an absolute delegated path")
	}
	if !filepath.IsAbs(config.HelperPath) {
		return nil, errors.New("atomic cgroup helper path must be absolute")
	}
	if config.Store == nil {
		return nil, errors.New("attempt scope lifecycle store is required")
	}
	if !receiptKeyPattern.MatchString(config.ReceiptKeyID) {
		return nil, errors.New("attempt termination receipt key ID is invalid")
	}
	if len(config.ReceiptPrivateKey) != ed25519.PrivateKeySize {
		return nil, errors.New("attempt termination receipt signing key is invalid")
	}
	publicKey, ok := config.ReceiptPublicKeys[config.ReceiptKeyID]
	if !ok || len(publicKey) != ed25519.PublicKeySize ||
		!bytes.Equal(publicKey, config.ReceiptPrivateKey.Public().(ed25519.PublicKey)) {
		return nil, errors.New("attempt termination receipt signing key is not present in the trusted key set")
	}
	if config.PollInterval <= 0 {
		config.PollInterval = 50 * time.Millisecond
	}
	if config.KillTimeout <= 0 {
		config.KillTimeout = DefaultKillTimeout
	}
	if config.RemoveCgroup == nil {
		config.RemoveCgroup = os.Remove
	}
	config.CgroupRoot = filepath.Clean(config.CgroupRoot)
	config.HelperPath = filepath.Clean(config.HelperPath)
	return &AttemptRunner{config: config, readPidsMaxEventsFn: readPidsMaxEvents}, nil
}

// VerifyDelegatedCgroupV2Root requires both controller availability and
// delegation. It never enables controllers or changes the host's hierarchy.
func VerifyDelegatedCgroupV2Root(root string) error {
	var filesystem unix.Statfs_t
	if err := unix.Statfs(root, &filesystem); err != nil {
		return fmt.Errorf("stat delegated cgroup filesystem: %w", err)
	}
	const cgroup2SuperMagic = 0x63677270
	if uint64(filesystem.Type) != cgroup2SuperMagic {
		return fmt.Errorf("%w: path is not a unified cgroup v2 mount", ErrCgroupControllersUnavailable)
	}
	if err := VerifyCgroupV2Root(root); err != nil {
		return err
	}
	subtree, err := os.ReadFile(filepath.Join(root, "cgroup.subtree_control"))
	if err != nil {
		return fmt.Errorf("%w: read delegated subtree controllers: %v", ErrCgroupControllersUnavailable, err)
	}
	enabled := map[string]bool{}
	for _, item := range strings.Fields(string(subtree)) {
		enabled[strings.TrimPrefix(item, "+")] = true
	}
	for _, controller := range []string{"cpu", "memory", "pids"} {
		if !enabled[controller] {
			return fmt.Errorf("%w: %s is not enabled in cgroup.subtree_control", ErrCgroupControllersUnavailable, controller)
		}
	}
	return nil
}

func (r *AttemptRunner) Run(ctx context.Context, request AttemptRequest) (AttemptResult, error) {
	var result AttemptResult
	if r == nil {
		return result, errors.New("attempt cgroup runner is required")
	}
	if err := validateAttemptRequest(request); err != nil {
		return result, err
	}
	if ctx == nil || ctx.Err() != nil {
		if ctx == nil {
			return result, errors.New("attempt execution context is required")
		}
		return result, ctx.Err()
	}
	if err := VerifyDelegatedCgroupV2Root(r.config.CgroupRoot); err != nil {
		return result, err
	}
	helperInfo, err := os.Stat(r.config.HelperPath)
	if err != nil || !helperInfo.Mode().IsRegular() || helperInfo.Mode().Perm()&0111 == 0 {
		return result, fmt.Errorf("%w: helper is missing or not executable", ErrAtomicAdmissionUnavailable)
	}

	scopePath := filepath.Join(r.config.CgroupRoot, "attempt-"+request.Claim.AttemptID)
	if err := os.Mkdir(scopePath, 0755); err != nil {
		if errors.Is(err, os.ErrExist) {
			return result, ErrCgroupScopeExists
		}
		return result, fmt.Errorf("create Attempt cgroup: %w", err)
	}
	registered := false
	removed := false
	defer func() {
		if !registered && !removed {
			_ = r.removeScope(scopePath)
		}
	}()

	if err := applyAttemptLimits(scopePath, request.Limits); err != nil {
		return result, err
	}
	if err := verifyAttemptCgroupFiles(scopePath); err != nil {
		return result, err
	}
	populated, err := cgroupPopulated(scopePath)
	if err != nil || populated {
		if err != nil {
			return result, fmt.Errorf("verify new Attempt cgroup is empty: %w", err)
		}
		return result, errors.New("new Attempt cgroup is unexpectedly populated")
	}
	identity, err := attemptScopeIdentity(request.Claim, scopePath)
	if err != nil {
		return result, err
	}
	result.Identity = identity
	if err := r.config.Store.RegisterAttemptScope(ctx, request.Claim, identity); err != nil {
		return result, fmt.Errorf("persist Attempt scope ownership before admission: %w", err)
	}
	registered = true

	scopeDir, err := os.Open(scopePath)
	if err != nil {
		return result, fmt.Errorf("open Attempt cgroup directory: %w", err)
	}
	defer scopeDir.Close()
	if err := verifyAttemptScopeFileIdentity(scopeDir, identity); err != nil {
		_ = r.markTerminationPending(ctx, identity)
		_ = r.markCleanupPending(ctx, identity, "scope_identity_mismatch")
		return result, err
	}

	capture := &boundedCapture{limit: 64 * 1024}
	outputRead, outputWrite, err := os.Pipe()
	if err != nil {
		return result, fmt.Errorf("create Attempt output pipe: %w", err)
	}
	defer outputRead.Close()
	defer outputWrite.Close()
	admissionRead, admissionWrite, err := os.Pipe()
	if err != nil {
		return result, fmt.Errorf("create Attempt admission-status pipe: %w", err)
	}
	defer admissionRead.Close()
	defer admissionWrite.Close()

	commandArgs := []string{"3", "4", "--", request.Command}
	commandArgs = append(commandArgs, request.Args...)
	command := exec.CommandContext(context.WithoutCancel(ctx), r.config.HelperPath, commandArgs...)
	command.ExtraFiles = []*os.File{scopeDir, admissionWrite}
	command.Env = sanitizedAttemptEnvironment(request.Env)
	command.Stdout = outputWrite
	command.Stderr = outputWrite
	command.Stdin = nil

	if err := command.Start(); err != nil {
		_ = outputRead.Close()
		_ = outputWrite.Close()
		_ = admissionRead.Close()
		_ = admissionWrite.Close()
		_ = r.markTerminationPending(ctx, identity)
		if emptyErr := r.waitEmpty(scopePath, identity, r.config.KillTimeout); emptyErr == nil {
			if verifyErr := verifyAttemptScopeIdentityOnHost(scopePath, identity); verifyErr != nil {
				_ = r.markCleanupPending(ctx, identity, "scope_identity_mismatch")
				return result, verifyErr
			}
			if removeErr := r.removeScope(scopePath); removeErr == nil {
				removed = true
				_ = r.markScopeMissing(ctx, identity)
			} else {
				_ = r.markCleanupPending(ctx, identity, "helper_start_cleanup_failed")
			}
		} else {
			_ = r.markCleanupPending(ctx, identity, "helper_start_scope_not_empty")
		}
		return result, fmt.Errorf("%w: start helper: %v", ErrAtomicAdmissionUnavailable, err)
	}
	_ = outputWrite.Close()
	_ = admissionWrite.Close()

	captureDone := make(chan error, 1)
	go func() {
		defer outputRead.Close()
		_, captureErr := io.Copy(capture, outputRead)
		captureDone <- captureErr
	}()

	runContext, cancel := context.WithTimeout(ctx, request.Limits.Timeout)
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- command.Wait() }()

	var waitErr error
	var cancellation error
	var pidsMaxEventsBeforeTermination *int64
	var pidsCounterErr error
	terminationPendingMarked := false
	select {
	case waitErr = <-done:
	case <-runContext.Done():
		cancellation = runContext.Err()
		pidsMaxEvents, counterErr := r.readPidsMaxEventsFn(scopePath)
		if counterErr != nil {
			pidsCounterErr = counterErr
		} else {
			pidsMaxEventsBeforeTermination = &pidsMaxEvents
		}
		if err := r.markTerminationPending(ctx, identity); err != nil {
			_ = r.terminateScope(scopePath, identity)
			_ = r.markCleanupPending(ctx, identity, "termination_state_persist_failed")
			return result, fmt.Errorf("persist Attempt termination transition before kill: %w", err)
		}
		terminationPendingMarked = true
		killErr := r.terminateScope(scopePath, identity)
		waitErr, err = waitForHelper(done, command, r.config.KillTimeout)
		if err != nil {
			_ = r.markCleanupPending(ctx, identity, "helper_reap_failed")
			if pidsCounterErr != nil {
				return result, errors.Join(err, fmt.Errorf("read Attempt PID-limit counter before termination seal: %w", pidsCounterErr))
			}
			return result, err
		}
		if killErr != nil {
			_ = r.markCleanupPending(ctx, identity, "cgroup_kill_failed")
			terminationErr := fmt.Errorf("terminate timed-out Attempt cgroup: %w", killErr)
			if pidsCounterErr != nil {
				return result, errors.Join(terminationErr, fmt.Errorf("read Attempt PID-limit counter before termination seal: %w", pidsCounterErr))
			}
			return result, terminationErr
		}
	}

	if !terminationPendingMarked {
		if err := r.markTerminationPending(ctx, identity); err != nil {
			_ = r.terminateScope(scopePath, identity)
			_ = r.markCleanupPending(ctx, identity, "termination_state_persist_failed")
			return result, fmt.Errorf("persist Attempt termination transition: %w", err)
		}
	}

	if err := verifyAttemptScopeIdentityOnHost(scopePath, identity); err != nil {
		_ = r.markCleanupPending(ctx, identity, "scope_identity_mismatch")
		return result, err
	}
	populated, err = cgroupPopulated(scopePath)
	if err != nil {
		_ = r.markCleanupPending(ctx, identity, "cgroup_events_unavailable")
		return result, fmt.Errorf("read Attempt cgroup population: %w", err)
	}
	if populated {
		if pidsMaxEventsBeforeTermination == nil {
			pidsMaxEvents, counterErr := r.readPidsMaxEventsFn(scopePath)
			if counterErr != nil {
				pidsCounterErr = counterErr
			} else {
				pidsMaxEventsBeforeTermination = &pidsMaxEvents
			}
		}
		if err := r.terminateScope(scopePath, identity); err != nil {
			_ = r.markCleanupPending(ctx, identity, "descendant_termination_failed")
			if pidsCounterErr != nil {
				return result, errors.Join(err, fmt.Errorf("read Attempt PID-limit counter before descendant termination: %w", pidsCounterErr))
			}
			return result, err
		}
		if cancellation == nil {
			cancellation = errors.New("attempt cgroup retained descendant processes after leader exit")
		}
	}
	if err := r.waitEmpty(scopePath, identity, r.config.KillTimeout); err != nil {
		_ = r.markCleanupPending(ctx, identity, "scope_not_empty")
		return result, err
	}
	if err := verifyAttemptScopeIdentityOnHost(scopePath, identity); err != nil {
		_ = r.markCleanupPending(ctx, identity, "scope_identity_mismatch")
		return result, err
	}

	select {
	case captureErr := <-captureDone:
		if captureErr != nil {
			_ = r.markCleanupPending(ctx, identity, "attempt_output_capture_failed")
			return result, fmt.Errorf("capture Attempt process output: %w", captureErr)
		}
	case <-time.After(r.config.KillTimeout):
		_ = r.markCleanupPending(ctx, identity, "attempt_output_capture_timeout")
		return result, errors.New("attempt process output pipe did not close after cgroup became empty")
	}
	admissionStatus, admissionErr := io.ReadAll(admissionRead)
	if admissionErr != nil {
		_ = r.markCleanupPending(ctx, identity, "admission_status_read_failed")
		return result, fmt.Errorf("read atomic helper admission status: %w", admissionErr)
	}
	if string(admissionStatus) != "ADMITTED\n" && string(admissionStatus) != "REJECTED\n" {
		_ = r.markCleanupPending(ctx, identity, "admission_status_invalid")
		return result, errors.New("atomic cgroup helper did not provide a valid admission status")
	}

	output := capture.String()
	result.Output = output
	exitCode := exitCodeFromWaitError(waitErr)
	if exitCode != nil {
		result.ExitCode = exitCode
	}
	if string(admissionStatus) == "REJECTED\n" {
		if exitCode == nil || *exitCode != 125 {
			_ = r.markCleanupPending(ctx, identity, "admission_rejection_status_mismatch")
			return result, errors.New("atomic helper rejected admission with an unexpected exit status")
		}
		if err := verifyAttemptScopeIdentityOnHost(scopePath, identity); err != nil {
			_ = r.markCleanupPending(ctx, identity, "scope_identity_mismatch")
			return result, err
		}
		if err := r.removeScope(scopePath); err != nil {
			_ = r.markCleanupPending(ctx, identity, "atomic_admission_cleanup_failed")
			return result, fmt.Errorf("remove unused Attempt cgroup after admission failure: %w", err)
		}
		removed = true
		if err := r.markScopeMissing(ctx, identity); err != nil {
			return result, fmt.Errorf("record unused Attempt cgroup removal: %w", err)
		}
		if cancellation != nil {
			result.ErrorCode = attemptResultErrorCode(nil, cancellation, nil)
			executionErr := &AttemptExecutionError{Code: result.ErrorCode}
			if pidsCounterErr != nil {
				return result, errors.Join(executionErr, fmt.Errorf("read Attempt PID-limit counter before termination: %w", pidsCounterErr))
			}
			return result, executionErr
		}
		return result, fmt.Errorf("%w: %s", ErrAtomicAdmissionUnavailable, strings.TrimSpace(output))
	}

	if pidsCounterErr != nil {
		_ = r.markCleanupPending(ctx, identity, "pids_events_unavailable")
		return result, fmt.Errorf("read Attempt PID-limit counter before termination: %w", pidsCounterErr)
	}

	metrics, err := readAttemptCgroupMetrics(scopePath)
	if err != nil {
		_ = r.markCleanupPending(ctx, identity, "resource_metrics_unavailable")
		return result, fmt.Errorf("read Attempt cgroup resource counters: %w", err)
	}
	if pidsMaxEventsBeforeTermination != nil {
		metrics["pids_max_events"] = *pidsMaxEventsBeforeTermination
	}
	result.Metrics = metrics
	outcome := "NATURAL_EXIT"
	if cancellation != nil {
		outcome = "CGROUP_KILL"
	}
	result.Outcome = outcome

	monotonic, err := monotonicClockNS()
	if err != nil {
		_ = r.markCleanupPending(ctx, identity, "monotonic_clock_unavailable")
		return result, err
	}
	var exitCodes []*int
	exitCodes = append(exitCodes, exitCode)
	payload := TerminationReceiptPayload{
		SchemaVersion: 1, AttemptID: identity.AttemptID, JobID: identity.JobID,
		WorkflowID: identity.WorkflowID, StageID: identity.StageID,
		LeaseIdentitySHA256: identity.LeaseIdentitySHA256, WorkerID: identity.WorkerID,
		ScopeID: identity.ScopeID, ScopeDevice: identity.Device, ScopeInode: identity.Inode,
		BootID: identity.BootID, MonotonicNS: monotonic,
		ObservedAt: time.Now().UTC().Format("2006-01-02T15:04:05.000000-07:00"),
		Outcome:    outcome, ProcessExitCodes: exitCodes,
	}
	envelope, err := SignTerminationReceipt(payload, r.config.ReceiptKeyID, r.config.ReceiptPrivateKey)
	if err != nil {
		_ = r.markCleanupPending(ctx, identity, "receipt_sign_failed")
		return result, err
	}
	verified, err := r.persistTerminationReceipt(ctx, envelope)
	if err != nil {
		_ = r.markCleanupPending(ctx, identity, "receipt_persist_failed")
		return result, fmt.Errorf("persist verified Attempt termination receipt: %w", err)
	}
	result.Receipt = verified

	if err := r.markCleanupPending(ctx, identity, ""); err != nil {
		return result, fmt.Errorf("record Attempt cgroup cleanup pending: %w", err)
	}
	if err := verifyAttemptScopeIdentityOnHost(scopePath, identity); err != nil {
		return result, fmt.Errorf("verify Attempt cgroup before removal: %w", err)
	}
	if err := r.removeScope(scopePath); err != nil {
		return result, fmt.Errorf("remove empty Attempt cgroup: %w", err)
	}
	removed = true
	if err := r.markCleanupComplete(ctx, identity); err != nil {
		return result, fmt.Errorf("record Attempt cgroup cleanup completion: %w", err)
	}

	result.ErrorCode = attemptResultErrorCode(waitErr, cancellation, metrics)
	if result.ErrorCode != "" {
		return result, &AttemptExecutionError{Code: result.ErrorCode}
	}
	return result, nil
}

func (r *AttemptRunner) cleanupStoreContext(parent context.Context) (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.WithoutCancel(parent), r.config.KillTimeout)
}

func (r *AttemptRunner) markTerminationPending(parent context.Context, identity AttemptScopeIdentity) error {
	ctx, cancel := r.cleanupStoreContext(parent)
	defer cancel()
	return r.config.Store.MarkAttemptScopeTerminationPending(ctx, identity)
}

func (r *AttemptRunner) markCleanupPending(parent context.Context, identity AttemptScopeIdentity, reason string) error {
	ctx, cancel := r.cleanupStoreContext(parent)
	defer cancel()
	return r.config.Store.MarkAttemptScopeCleanupPending(ctx, identity, reason)
}

func (r *AttemptRunner) markScopeMissing(parent context.Context, identity AttemptScopeIdentity) error {
	ctx, cancel := r.cleanupStoreContext(parent)
	defer cancel()
	return r.config.Store.MarkAttemptScopeMissing(ctx, identity)
}

func (r *AttemptRunner) markCleanupComplete(parent context.Context, identity AttemptScopeIdentity) error {
	ctx, cancel := r.cleanupStoreContext(parent)
	defer cancel()
	return r.config.Store.MarkAttemptScopeCleanupComplete(ctx, identity)
}

func (r *AttemptRunner) persistTerminationReceipt(parent context.Context, envelope TerminationReceiptEnvelope) (VerifiedTerminationReceipt, error) {
	ctx, cancel := r.cleanupStoreContext(parent)
	defer cancel()
	return r.config.Store.PersistAttemptTerminationReceipt(ctx, envelope, r.config.ReceiptPublicKeys)
}

func validateAttemptRequest(request AttemptRequest) error {
	if strings.TrimSpace(request.Claim.AttemptID) == "" ||
		strings.TrimSpace(request.Claim.JobID) == "" ||
		strings.TrimSpace(request.Claim.WorkflowID) == "" ||
		strings.TrimSpace(request.Claim.StageID) == "" ||
		strings.TrimSpace(request.Claim.WorkerID) == "" ||
		strings.TrimSpace(request.Claim.LeaseToken) == "" ||
		request.Claim.ResourceProfile == "" || request.Claim.ResourceProfile == "control" {
		return errors.New("process Attempt claim identity and lease are required")
	}
	if len(request.Claim.AttemptID) > 128 ||
		strings.ContainsAny(request.Claim.AttemptID, "/\\\x00") ||
		!safeCommand.MatchString(request.Command) || filepath.Clean(request.Command) != request.Command {
		return errors.New("attempt ID or process command is not a safe path component")
	}
	for _, arg := range request.Args {
		if strings.ContainsRune(arg, '\x00') {
			return errors.New("process command arguments must not contain NUL")
		}
	}
	return request.Limits.Validate()
}

func applyAttemptLimits(scopePath string, limits Limits) error {
	period := int64(100000)
	quota := int64(limits.CPUQuotaPercent) * period / 100
	values := map[string]string{
		"cpu.max":          fmt.Sprintf("%d %d", quota, period),
		"memory.max":       strconv.FormatInt(limits.MemoryMaxBytes, 10),
		"memory.swap.max":  strconv.FormatInt(limits.MemorySwapMaxBytes, 10),
		"memory.oom.group": "1",
		"pids.max":         strconv.Itoa(limits.TasksMax),
	}
	for name, expected := range values {
		path := filepath.Join(scopePath, name)
		if err := os.WriteFile(path, []byte(expected), 0644); err != nil {
			return fmt.Errorf("write Attempt cgroup %s: %w", name, err)
		}
		actual, err := os.ReadFile(path)
		if err != nil {
			return fmt.Errorf("read Attempt cgroup %s back: %w", name, err)
		}
		if strings.TrimSpace(string(actual)) != expected {
			return fmt.Errorf("Attempt cgroup %s read-back mismatch", name)
		}
	}
	return nil
}

func verifyAttemptCgroupFiles(scopePath string) error {
	required := []string{
		"cgroup.procs", "cgroup.events", "cgroup.kill", "cpu.stat",
		"memory.peak", "memory.events", "memory.swap.max", "memory.oom.group", "pids.current", "pids.events",
	}
	for _, name := range required {
		info, err := os.Stat(filepath.Join(scopePath, name))
		if err != nil || !info.Mode().IsRegular() {
			return fmt.Errorf("%w: required kernel file %s is unavailable", ErrCgroupControllersUnavailable, name)
		}
	}
	return nil
}

func verifyAttemptScopeFileIdentity(scopeDir *os.File, identity AttemptScopeIdentity) error {
	if scopeDir == nil {
		return errors.New("opened Attempt cgroup directory is required")
	}
	info, err := scopeDir.Stat()
	if err != nil {
		return fmt.Errorf("stat opened Attempt cgroup directory: %w", err)
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok || !info.IsDir() || int64(stat.Dev) != identity.Device || int64(stat.Ino) != identity.Inode {
		return errors.New("opened Attempt cgroup device/inode identity changed")
	}
	return nil
}

func attemptScopeIdentity(claim ScopeClaim, scopePath string) (AttemptScopeIdentity, error) {
	info, err := os.Stat(scopePath)
	if err != nil {
		return AttemptScopeIdentity{}, fmt.Errorf("stat Attempt cgroup: %w", err)
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok {
		return AttemptScopeIdentity{}, errors.New("attempt cgroup filesystem identity is unavailable")
	}
	bootID, err := os.ReadFile("/proc/sys/kernel/random/boot_id")
	if err != nil {
		return AttemptScopeIdentity{}, fmt.Errorf("read host boot ID: %w", err)
	}
	return AttemptScopeIdentityForClaim(claim, int64(stat.Dev), int64(stat.Ino), strings.TrimSpace(string(bootID)))
}

func cgroupPopulated(scopePath string) (bool, error) {
	values, err := readCgroupKeyValues(filepath.Join(scopePath, "cgroup.events"))
	if err != nil {
		return false, err
	}
	populated, ok := values["populated"]
	if !ok {
		return false, errors.New("cgroup.events does not contain populated")
	}
	return populated != 0, nil
}

func (r *AttemptRunner) removeScope(scopePath string) error {
	return r.config.RemoveCgroup(scopePath)
}

func (r *AttemptRunner) terminateScope(scopePath string, identity AttemptScopeIdentity) error {
	if err := verifyAttemptScopeIdentityOnHost(scopePath, identity); err != nil {
		return err
	}
	sealErr := writeAndVerifyCgroupValue(filepath.Join(scopePath, "pids.max"), "0")
	if err := verifyAttemptScopeIdentityOnHost(scopePath, identity); err != nil {
		return err
	}
	killErr := os.WriteFile(filepath.Join(scopePath, "cgroup.kill"), []byte("1"), 0644)
	if killErr != nil {
		return fmt.Errorf("write cgroup.kill: %w", killErr)
	}
	if sealErr != nil {
		return fmt.Errorf("Attempt cgroup kill requested after pids.max seal failed: %w", sealErr)
	}
	return r.waitEmpty(scopePath, identity, r.config.KillTimeout)
}

func writeAndVerifyCgroupValue(path, expected string) error {
	if err := os.WriteFile(path, []byte(expected), 0644); err != nil {
		return err
	}
	actual, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	if strings.TrimSpace(string(actual)) != expected {
		return errors.New("cgroup control value read-back mismatch")
	}
	return nil
}

func (r *AttemptRunner) waitEmpty(scopePath string, identity AttemptScopeIdentity, timeout time.Duration) error {
	if timeout <= 0 {
		return errors.New("cgroup termination timeout must be positive")
	}
	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		if err := verifyAttemptScopeIdentityOnHost(scopePath, identity); err != nil {
			return err
		}
		populated, err := cgroupPopulated(scopePath)
		if err != nil {
			return fmt.Errorf("read cgroup.events: %w", err)
		}
		if !populated {
			return nil
		}
		time.Sleep(r.config.PollInterval)
	}
	return ErrCgroupScopeNotEmpty
}

func readCgroupKeyValues(path string) (map[string]int64, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	values := map[string]int64{}
	for _, line := range strings.Split(strings.TrimSpace(string(data)), "\n") {
		fields := strings.Fields(line)
		if len(fields) != 2 {
			continue
		}
		value, err := strconv.ParseInt(fields[1], 10, 64)
		if err != nil {
			return nil, fmt.Errorf("parse cgroup counter %s: %w", fields[0], err)
		}
		values[fields[0]] = value
	}
	return values, nil
}

func readPidsMaxEvents(scopePath string) (int64, error) {
	values, err := readCgroupKeyValues(filepath.Join(scopePath, "pids.events"))
	if err != nil {
		return 0, err
	}
	value, ok := values["max"]
	if !ok {
		return 0, errors.New("pids.events does not contain max")
	}
	return value, nil
}

func readAttemptCgroupMetrics(scopePath string) (map[string]int64, error) {
	cpu, err := readCgroupKeyValues(filepath.Join(scopePath, "cpu.stat"))
	if err != nil {
		return nil, err
	}
	memoryEvents, err := readCgroupKeyValues(filepath.Join(scopePath, "memory.events"))
	if err != nil {
		return nil, err
	}
	pidsEvents, err := readCgroupKeyValues(filepath.Join(scopePath, "pids.events"))
	if err != nil {
		return nil, err
	}
	memoryPeak, err := readSingleCgroupInt(filepath.Join(scopePath, "memory.peak"))
	if err != nil {
		return nil, err
	}
	pidsCurrent, err := readSingleCgroupInt(filepath.Join(scopePath, "pids.current"))
	if err != nil {
		return nil, err
	}
	metrics := map[string]int64{
		"memory_peak_bytes":      memoryPeak,
		"memory_oom_events":      memoryEvents["oom"],
		"memory_oom_kill_events": memoryEvents["oom_kill"],
		"pids_current":           pidsCurrent,
		"pids_max_events":        pidsEvents["max"],
	}
	if usage, ok := cpu["usage_usec"]; ok {
		metrics["cpu_usage_usec"] = usage
	}
	if throttled, ok := cpu["throttled_usec"]; ok {
		metrics["cpu_throttled_usec"] = throttled
	}
	if count, ok := cpu["nr_throttled"]; ok {
		metrics["cpu_nr_throttled"] = count
	}
	return metrics, nil
}

func readSingleCgroupInt(path string) (int64, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return 0, err
	}
	value, err := strconv.ParseInt(strings.TrimSpace(string(data)), 10, 64)
	if err != nil {
		return 0, fmt.Errorf("parse cgroup counter %s: %w", filepath.Base(path), err)
	}
	return value, nil
}

func monotonicClockNS() (int64, error) {
	var ts unix.Timespec
	if err := unix.ClockGettime(unix.CLOCK_MONOTONIC, &ts); err != nil {
		return 0, fmt.Errorf("read monotonic clock: %w", err)
	}
	return ts.Sec*int64(time.Second) + ts.Nsec, nil
}

func exitCodeFromWaitError(waitErr error) *int {
	if waitErr == nil {
		code := 0
		return &code
	}
	var exitErr *exec.ExitError
	if errors.As(waitErr, &exitErr) {
		code := exitErr.ExitCode()
		if code >= 0 {
			return &code
		}
		if status, ok := exitErr.Sys().(syscall.WaitStatus); ok && status.Signaled() {
			signalCode := -int(status.Signal())
			return &signalCode
		}
	}
	return nil
}

func attemptResultErrorCode(waitErr, cancellation error, metrics map[string]int64) string {
	if metrics["memory_oom_kill_events"] > 0 {
		return "memory_limit_exceeded"
	}
	if metrics["pids_max_events"] > 0 {
		return "pids_limit_exceeded"
	}
	if cancellation != nil {
		if errors.Is(cancellation, context.DeadlineExceeded) {
			return "execution_timeout"
		}
		if errors.Is(cancellation, context.Canceled) {
			return "execution_cancelled"
		}
		return "orphan_process_killed"
	}
	if waitErr != nil {
		return "process_exit"
	}
	return ""
}

func sanitizedAttemptEnvironment(environment []string) []string {
	source := environment
	if source == nil {
		source = os.Environ()
	}
	result := make([]string, 0, len(source))
	for _, item := range source {
		name, _, ok := strings.Cut(item, "=")
		if !ok || name == "ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64" {
			continue
		}
		result = append(result, item)
	}
	return result
}

func waitForHelper(done <-chan error, command *exec.Cmd, timeout time.Duration) (error, error) {
	select {
	case err := <-done:
		return err, nil
	case <-time.After(timeout):
		if command.Process != nil {
			_ = command.Process.Kill()
		}
		select {
		case err := <-done:
			return err, nil
		case <-time.After(timeout):
			return nil, errors.New("atomic cgroup helper did not exit after cgroup.kill")
		}
	}
}

type boundedCapture struct {
	mu     sync.Mutex
	buffer bytes.Buffer
	limit  int
}

func (capture *boundedCapture) Write(data []byte) (int, error) {
	capture.mu.Lock()
	defer capture.mu.Unlock()
	remaining := capture.limit - capture.buffer.Len()
	if remaining > 0 {
		if len(data) > remaining {
			_, _ = capture.buffer.Write(data[:remaining])
		} else {
			_, _ = capture.buffer.Write(data)
		}
	}
	return len(data), nil
}

func (capture *boundedCapture) String() string {
	capture.mu.Lock()
	defer capture.mu.Unlock()
	return capture.buffer.String()
}

var _ io.Writer = (*boundedCapture)(nil)

func verifyAttemptScopeIdentityOnHost(scopePath string, identity AttemptScopeIdentity) error {
	info, err := os.Stat(scopePath)
	if err != nil {
		return fmt.Errorf("stat registered Attempt cgroup: %w", err)
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok || int64(stat.Dev) != identity.Device || int64(stat.Ino) != identity.Inode {
		return errors.New("registered Attempt cgroup device/inode identity changed")
	}
	bootID, err := os.ReadFile("/proc/sys/kernel/random/boot_id")
	if err != nil {
		return fmt.Errorf("read current host boot ID: %w", err)
	}
	if strings.TrimSpace(string(bootID)) != identity.BootID {
		return errors.New("registered Attempt cgroup boot identity changed")
	}
	return nil
}
