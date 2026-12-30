package cgroup

import (
	"bytes"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"regexp"
	"strings"
	"time"
	"unicode/utf16"
	"unicode/utf8"
)

var (
	receiptSHA256Pattern = regexp.MustCompile(`^[0-9a-f]{64}$`)
	receiptWorkerPattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:-]{0,254}$`)
	receiptKeyPattern    = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$`)
)

var receiptOutcomes = map[string]struct{}{
	"NATURAL_EXIT":       {},
	"CGROUP_KILL":        {},
	"SUPERVISOR_RESTART": {},
}

var receiptPayloadFields = map[string]struct{}{
	"schema_version":         {},
	"attempt_id":              {},
	"job_id":                  {},
	"workflow_id":             {},
	"stage_id":                {},
	"lease_identity_sha256":   {},
	"worker_id":               {},
	"scope_id":                {},
	"scope_device":            {},
	"scope_inode":             {},
	"boot_id":                 {},
	"monotonic_ns":            {},
	"observed_at":             {},
	"outcome":                 {},
	"process_exit_codes":      {},
}

// TerminationReceiptPayload is the cross-language v1 receipt contract. Keep
// its field set and validation rules in sync with video_streaming.execution
// .termination_receipts.
type TerminationReceiptPayload struct {
	SchemaVersion       int    `json:"schema_version"`
	AttemptID           string `json:"attempt_id"`
	JobID               string `json:"job_id"`
	WorkflowID          string `json:"workflow_id"`
	StageID             string `json:"stage_id"`
	LeaseIdentitySHA256 string `json:"lease_identity_sha256"`
	WorkerID            string `json:"worker_id"`
	ScopeID             string `json:"scope_id"`
	ScopeDevice         int64  `json:"scope_device"`
	ScopeInode          int64  `json:"scope_inode"`
	BootID              string `json:"boot_id"`
	MonotonicNS         int64  `json:"monotonic_ns"`
	ObservedAt          string `json:"observed_at"`
	Outcome             string `json:"outcome"`
	ProcessExitCodes    []*int `json:"process_exit_codes"`
}

// TerminationReceiptEnvelope is an Ed25519-signed receipt.
type TerminationReceiptEnvelope struct {
	Payload   TerminationReceiptPayload `json:"payload"`
	KeyID     string                    `json:"key_id"`
	Signature string                    `json:"signature"`
}

// VerifiedTerminationReceipt contains the verified payload and stable hashes
// used by the append-only PostgreSQL receipt record.
type VerifiedTerminationReceipt struct {
	Payload          TerminationReceiptPayload
	KeyID            string
	SignatureSHA256  string
	ReceiptSHA256    string
}

var (
	ErrInvalidTerminationReceipt = errors.New("invalid Attempt termination receipt")
	ErrUntrustedReceiptKey       = errors.New("Attempt termination receipt key is not trusted")
	ErrInvalidReceiptSignature  = errors.New("Attempt termination receipt signature is invalid")
)

// DecodeTerminationReceiptEnvelope rejects unknown fields and trailing JSON
// before a receipt is considered for signature verification.
func DecodeTerminationReceiptEnvelope(data []byte) (TerminationReceiptEnvelope, error) {
	var envelope TerminationReceiptEnvelope
	if err := requireExactJSONFields(data, map[string]struct{}{
		"payload": {}, "key_id": {}, "signature": {},
	}); err != nil {
		return envelope, err
	}
	var outer map[string]json.RawMessage
	if err := json.Unmarshal(data, &outer); err != nil {
		return envelope, fmt.Errorf("%w: envelope JSON: %v", ErrInvalidTerminationReceipt, err)
	}
	if err := requireExactJSONFields(outer["payload"], receiptPayloadFields); err != nil {
		return envelope, err
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&envelope); err != nil {
		return envelope, fmt.Errorf("%w: envelope decode: %v", ErrInvalidTerminationReceipt, err)
	}
	if err := ensureJSONEOF(decoder); err != nil {
		return envelope, err
	}
	if err := validateTerminationReceiptPayload(envelope.Payload); err != nil {
		return envelope, err
	}
	if !receiptKeyPattern.MatchString(envelope.KeyID) {
		return envelope, fmt.Errorf("%w: key_id is invalid", ErrInvalidTerminationReceipt)
	}
	return envelope, nil
}

// SignTerminationReceipt signs the canonical v1 payload with a raw Ed25519
// private key. The key is never copied into the receipt envelope.
func SignTerminationReceipt(payload TerminationReceiptPayload, keyID string, privateKey ed25519.PrivateKey) (TerminationReceiptEnvelope, error) {
	envelope := TerminationReceiptEnvelope{Payload: payload, KeyID: keyID}
	if !receiptKeyPattern.MatchString(keyID) {
		return envelope, fmt.Errorf("%w: key_id is invalid", ErrInvalidTerminationReceipt)
	}
	if len(privateKey) != ed25519.PrivateKeySize {
		return envelope, fmt.Errorf("%w: Ed25519 private key must be %d bytes", ErrInvalidTerminationReceipt, ed25519.PrivateKeySize)
	}
	canonical, err := canonicalTerminationReceiptBytes(payload)
	if err != nil {
		return envelope, err
	}
	envelope.Signature = base64.StdEncoding.EncodeToString(ed25519.Sign(privateKey, canonical))
	return envelope, nil
}

// VerifyTerminationReceipt validates the exact payload, trusts only the
// configured key ID, and verifies the canonical Python-compatible signature.
func VerifyTerminationReceipt(envelope TerminationReceiptEnvelope, publicKeys map[string]ed25519.PublicKey) (VerifiedTerminationReceipt, error) {
	var verified VerifiedTerminationReceipt
	if err := validateTerminationReceiptPayload(envelope.Payload); err != nil {
		return verified, err
	}
	if !receiptKeyPattern.MatchString(envelope.KeyID) {
		return verified, fmt.Errorf("%w: key_id is invalid", ErrInvalidTerminationReceipt)
	}
	publicKey, ok := publicKeys[envelope.KeyID]
	if !ok || len(publicKey) != ed25519.PublicKeySize {
		return verified, ErrUntrustedReceiptKey
	}
	signature, err := base64.StdEncoding.Strict().DecodeString(envelope.Signature)
	if err != nil || len(signature) != ed25519.SignatureSize {
		return verified, ErrInvalidReceiptSignature
	}
	canonical, err := canonicalTerminationReceiptBytes(envelope.Payload)
	if err != nil {
		return verified, err
	}
	if !ed25519.Verify(publicKey, canonical, signature) {
		return verified, ErrInvalidReceiptSignature
	}
	signatureHash := sha256.Sum256(signature)
	receiptBytes := make([]byte, 0, len(envelope.KeyID)+1+len(canonical)+1+len(signature))
	receiptBytes = append(receiptBytes, envelope.KeyID...)
	receiptBytes = append(receiptBytes, 0)
	receiptBytes = append(receiptBytes, canonical...)
	receiptBytes = append(receiptBytes, 0)
	receiptBytes = append(receiptBytes, signature...)
	receiptHash := sha256.Sum256(receiptBytes)
	verified = VerifiedTerminationReceipt{
		Payload:         envelope.Payload,
		KeyID:           envelope.KeyID,
		SignatureSHA256: hex.EncodeToString(signatureHash[:]),
		ReceiptSHA256:   hex.EncodeToString(receiptHash[:]),
	}
	return verified, nil
}

func canonicalTerminationReceiptBytes(payload TerminationReceiptPayload) ([]byte, error) {
	if err := validateTerminationReceiptPayload(payload); err != nil {
		return nil, err
	}
	values := map[string]any{
		"schema_version":       payload.SchemaVersion,
		"attempt_id":           payload.AttemptID,
		"job_id":               payload.JobID,
		"workflow_id":          payload.WorkflowID,
		"stage_id":             payload.StageID,
		"lease_identity_sha256": payload.LeaseIdentitySHA256,
		"worker_id":            payload.WorkerID,
		"scope_id":              payload.ScopeID,
		"scope_device":          payload.ScopeDevice,
		"scope_inode":           payload.ScopeInode,
		"boot_id":               payload.BootID,
		"monotonic_ns":          payload.MonotonicNS,
		"observed_at":           payload.ObservedAt,
		"outcome":               payload.Outcome,
		"process_exit_codes":    payload.ProcessExitCodes,
	}
	var buffer bytes.Buffer
	encoder := json.NewEncoder(&buffer)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(values); err != nil {
		return nil, fmt.Errorf("%w: canonical JSON: %v", ErrInvalidTerminationReceipt, err)
	}
	encoded := bytes.TrimSuffix(buffer.Bytes(), []byte("\n"))
	return escapeNonASCIIJSON(encoded), nil
}

func validateTerminationReceiptPayload(payload TerminationReceiptPayload) error {
	if payload.SchemaVersion != 1 {
		return fmt.Errorf("%w: unsupported schema_version", ErrInvalidTerminationReceipt)
	}
	for name, value := range map[string]string{
		"attempt_id": payload.AttemptID,
		"job_id": payload.JobID,
		"workflow_id": payload.WorkflowID,
		"stage_id": payload.StageID,
		"worker_id": payload.WorkerID,
		"scope_id": payload.ScopeID,
		"boot_id": payload.BootID,
		"observed_at": payload.ObservedAt,
	} {
		if strings.TrimSpace(value) == "" {
			return fmt.Errorf("%w: %s is required", ErrInvalidTerminationReceipt, name)
		}
	}
	if payload.ScopeID != "attempt-"+payload.AttemptID {
		return fmt.Errorf("%w: scope_id does not match Attempt", ErrInvalidTerminationReceipt)
	}
	if !receiptWorkerPattern.MatchString(payload.WorkerID) {
		return fmt.Errorf("%w: worker_id is invalid", ErrInvalidTerminationReceipt)
	}
	if !receiptSHA256Pattern.MatchString(payload.LeaseIdentitySHA256) {
		return fmt.Errorf("%w: lease_identity_sha256 is invalid", ErrInvalidTerminationReceipt)
	}
	if payload.ScopeDevice <= 0 || payload.ScopeInode <= 0 || payload.MonotonicNS <= 0 {
		return fmt.Errorf("%w: scope identity and monotonic_ns must be positive", ErrInvalidTerminationReceipt)
	}
	if _, ok := receiptOutcomes[payload.Outcome]; !ok {
		return fmt.Errorf("%w: unsupported outcome", ErrInvalidTerminationReceipt)
	}
	if _, err := time.Parse(time.RFC3339Nano, payload.ObservedAt); err != nil {
		return fmt.Errorf("%w: observed_at must be a timezone-aware ISO timestamp", ErrInvalidTerminationReceipt)
	}
	if payload.ProcessExitCodes == nil || len(payload.ProcessExitCodes) > 256 {
		return fmt.Errorf("%w: process_exit_codes must contain at most 256 entries", ErrInvalidTerminationReceipt)
	}
	for _, exitCode := range payload.ProcessExitCodes {
		if exitCode != nil && (*exitCode < -255 || *exitCode > 255) {
			return fmt.Errorf("%w: process exit code is invalid", ErrInvalidTerminationReceipt)
		}
	}
	return nil
}

func requireExactJSONFields(data []byte, expected map[string]struct{}) error {
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(data, &fields); err != nil {
		return fmt.Errorf("%w: JSON object: %v", ErrInvalidTerminationReceipt, err)
	}
	if len(fields) != len(expected) {
		return fmt.Errorf("%w: JSON field set is incomplete or contains unknown fields", ErrInvalidTerminationReceipt)
	}
	for field := range expected {
		if _, ok := fields[field]; !ok {
			return fmt.Errorf("%w: required JSON field %q is missing", ErrInvalidTerminationReceipt, field)
		}
	}
	return nil
}

func ensureJSONEOF(decoder *json.Decoder) error {
	var extra any
	if err := decoder.Decode(&extra); !errors.Is(err, io.EOF) {
		if err == nil {
			return fmt.Errorf("%w: trailing JSON value", ErrInvalidTerminationReceipt)
		}
		return fmt.Errorf("%w: trailing JSON: %v", ErrInvalidTerminationReceipt, err)
	}
	return nil
}

func escapeNonASCIIJSON(encoded []byte) []byte {
	var escaped bytes.Buffer
	for offset := 0; offset < len(encoded); {
		if encoded[offset] < utf8.RuneSelf {
			escaped.WriteByte(encoded[offset])
			offset++
			continue
		}
		r, size := utf8.DecodeRune(encoded[offset:])
		if r == utf8.RuneError && size == 1 {
			escaped.WriteString(`\ufffd`)
			offset++
			continue
		}
		if r <= 0xffff {
			fmt.Fprintf(&escaped, `\u%04x`, r)
		} else {
			high, low := utf16.EncodeRune(r)
			fmt.Fprintf(&escaped, `\u%04x\u%04x`, high, low)
		}
		offset += size
	}
	return escaped.Bytes()
}
