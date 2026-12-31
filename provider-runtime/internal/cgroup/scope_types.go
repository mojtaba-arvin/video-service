package cgroup

import (
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"regexp"
	"strings"
)

var (
	ErrInvalidScopeIdentity    = errors.New("invalid Attempt cgroup scope identity")
	scopeIdentityWorkerPattern = regexp.MustCompile("^[A-Za-z0-9][A-Za-z0-9._:-]{0,254}$")
	scopeIdentityIDPattern     = regexp.MustCompile("^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
	scopeIdentityHashPattern   = regexp.MustCompile("^[0-9a-f]{64}$")
)

// ScopeClaim carries only the fields required to bind cgroup ownership to a
// lease-fenced provider Attempt. LeaseToken is never persisted or serialized.
type ScopeClaim struct {
	AttemptID       string
	JobID           string
	WorkflowID      string
	StageID         string
	WorkerID        string
	ResourceProfile string
	LeaseToken      string
}

// AttemptScopeIdentity is the non-secret identity of one cgroup directory.
type AttemptScopeIdentity struct {
	AttemptID           string
	StageID             string
	WorkflowID          string
	JobID               string
	WorkerID            string
	LeaseIdentitySHA256 string
	ScopeID             string
	Device              int64
	Inode               int64
	BootID              string
}

func AttemptScopeIdentityForClaim(claim ScopeClaim, device, inode int64, bootID string) (AttemptScopeIdentity, error) {
	if strings.TrimSpace(claim.LeaseToken) == "" {
		return AttemptScopeIdentity{}, ErrInvalidScopeIdentity
	}
	digest := sha256.Sum256([]byte(claim.LeaseToken))
	identity := AttemptScopeIdentity{
		AttemptID: claim.AttemptID, StageID: claim.StageID, WorkflowID: claim.WorkflowID,
		JobID: claim.JobID, WorkerID: claim.WorkerID,
		LeaseIdentitySHA256: hex.EncodeToString(digest[:]),
		ScopeID:             "attempt-" + claim.AttemptID, Device: device, Inode: inode, BootID: bootID,
	}
	if err := ValidateAttemptScopeIdentity(identity); err != nil {
		return AttemptScopeIdentity{}, err
	}
	return identity, nil
}

func ValidateAttemptScopeIdentity(identity AttemptScopeIdentity) error {
	if !scopeIdentityIDPattern.MatchString(identity.AttemptID) || !scopeIdentityIDPattern.MatchString(identity.StageID) ||
		!scopeIdentityIDPattern.MatchString(identity.WorkflowID) || !scopeIdentityIDPattern.MatchString(identity.JobID) ||
		!scopeIdentityWorkerPattern.MatchString(identity.WorkerID) ||
		strings.TrimSpace(identity.BootID) == "" ||
		identity.ScopeID != "attempt-"+identity.AttemptID ||
		!scopeIdentityHashPattern.MatchString(identity.LeaseIdentitySHA256) ||
		identity.Device <= 0 || identity.Inode <= 0 {
		return ErrInvalidScopeIdentity
	}
	return nil
}

// ScopeLifecycleStore is implemented by the PostgreSQL store. It keeps the
// runner independent from the persistence package while preserving the
// receipt-before-cleanup contract.
type ScopeLifecycleStore interface {
	RegisterAttemptScope(context.Context, ScopeClaim, AttemptScopeIdentity) error
	MarkAttemptScopeTerminationPending(context.Context, AttemptScopeIdentity) error
	PersistAttemptTerminationReceipt(context.Context, TerminationReceiptEnvelope, map[string]ed25519.PublicKey) (VerifiedTerminationReceipt, error)
	MarkAttemptScopeCleanupPending(context.Context, AttemptScopeIdentity, string) error
	MarkAttemptScopeCleanupComplete(context.Context, AttemptScopeIdentity) error
	MarkAttemptScopeMissing(context.Context, AttemptScopeIdentity) error
}
