package cgroup

import (
	"bytes"
	"crypto/ed25519"
	"encoding/json"
	"errors"
	"strings"
	"testing"
)

func testTerminationReceiptPayload() TerminationReceiptPayload {
	exitSignal := -9
	exitSuccess := 0
	return TerminationReceiptPayload{
		SchemaVersion:       1,
		AttemptID:           "attempt-123",
		JobID:               "job-123",
		WorkflowID:          "workflow-123",
		StageID:             "stage-123",
		LeaseIdentitySHA256: strings.Repeat("a", 64),
		WorkerID:            "worker-test-1",
		ScopeID:             "attempt-attempt-123",
		ScopeDevice:         1,
		ScopeInode:          2,
		BootID:              "boot-test-1",
		MonotonicNS:         123456789,
		ObservedAt:          "2026-12-30T12:00:00+00:00",
		Outcome:             "CGROUP_KILL",
		ProcessExitCodes:    []*int{&exitSignal, &exitSuccess},
	}
}

func testTerminationReceiptKey() ed25519.PrivateKey {
	seed := bytes.Repeat([]byte{1}, ed25519.SeedSize)
	return ed25519.NewKeyFromSeed(seed)
}

func TestTerminationReceiptCanonicalBytesMatchPythonJSON(t *testing.T) {
	got, err := canonicalTerminationReceiptBytes(testTerminationReceiptPayload())
	if err != nil {
		t.Fatal(err)
	}
	want := `{"attempt_id":"attempt-123","boot_id":"boot-test-1","job_id":"job-123","lease_identity_sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","monotonic_ns":123456789,"observed_at":"2026-12-30T12:00:00+00:00","outcome":"CGROUP_KILL","process_exit_codes":[-9,0],"schema_version":1,"scope_device":1,"scope_id":"attempt-attempt-123","scope_inode":2,"stage_id":"stage-123","worker_id":"worker-test-1","workflow_id":"workflow-123"}`
	if string(got) != want {
		t.Fatalf("canonical payload differs from Python contract:\n got: %s\nwant: %s", got, want)
	}
}

func TestTerminationReceiptSignAndVerify(t *testing.T) {
	privateKey := testTerminationReceiptKey()
	envelope, err := SignTerminationReceipt(testTerminationReceiptPayload(), "worker-key-2026-12", privateKey)
	if err != nil {
		t.Fatal(err)
	}
	verified, err := VerifyTerminationReceipt(envelope, map[string]ed25519.PublicKey{
		"worker-key-2026-12": privateKey.Public().(ed25519.PublicKey),
	})
	if err != nil {
		t.Fatal(err)
	}
	if verified.Payload.AttemptID != "attempt-123" || verified.KeyID != "worker-key-2026-12" {
		t.Fatalf("verified receipt identity mismatch: %#v", verified)
	}
	if len(verified.SignatureSHA256) != 64 || len(verified.ReceiptSHA256) != 64 {
		t.Fatalf("receipt hashes must be SHA-256 hex: %#v", verified)
	}
}

func TestTerminationReceiptRejectsUnknownKeyAndTampering(t *testing.T) {
	privateKey := testTerminationReceiptKey()
	envelope, err := SignTerminationReceipt(testTerminationReceiptPayload(), "worker-key-2026-12", privateKey)
	if err != nil {
		t.Fatal(err)
	}
	publicKey := privateKey.Public().(ed25519.PublicKey)
	if _, err := VerifyTerminationReceipt(envelope, nil); !errors.Is(err, ErrUntrustedReceiptKey) {
		t.Fatalf("expected unknown key rejection, got %v", err)
	}
	envelope.Payload.WorkerID = "worker-other"
	if _, err := VerifyTerminationReceipt(envelope, map[string]ed25519.PublicKey{
		"worker-key-2026-12": publicKey,
	}); !errors.Is(err, ErrInvalidReceiptSignature) {
		t.Fatalf("expected tampered payload rejection, got %v", err)
	}
}

func TestTerminationReceiptRejectsMalformedPayloads(t *testing.T) {
	tests := []struct {
		name   string
		mutate func(*TerminationReceiptPayload)
	}{
		{name: "wrong scope", mutate: func(p *TerminationReceiptPayload) { p.ScopeID = "attempt-other" }},
		{name: "unsafe worker", mutate: func(p *TerminationReceiptPayload) { p.WorkerID = "worker\nforged" }},
		{name: "invalid lease hash", mutate: func(p *TerminationReceiptPayload) { p.LeaseIdentitySHA256 = "ABC" }},
		{name: "unsupported outcome", mutate: func(p *TerminationReceiptPayload) { p.Outcome = "UNKNOWN" }},
		{name: "naive timestamp", mutate: func(p *TerminationReceiptPayload) { p.ObservedAt = "2026-12-30T12:00:00" }},
		{name: "missing exit list", mutate: func(p *TerminationReceiptPayload) { p.ProcessExitCodes = nil }},
		{name: "too many exits", mutate: func(p *TerminationReceiptPayload) { p.ProcessExitCodes = make([]*int, 257) }},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			payload := testTerminationReceiptPayload()
			test.mutate(&payload)
			if _, err := canonicalTerminationReceiptBytes(payload); !errors.Is(err, ErrInvalidTerminationReceipt) {
				t.Fatalf("expected invalid payload rejection, got %v", err)
			}
		})
	}
}

func TestTerminationReceiptDecoderRejectsUnknownAndTrailingFields(t *testing.T) {
	privateKey := testTerminationReceiptKey()
	envelope, err := SignTerminationReceipt(testTerminationReceiptPayload(), "worker-key-2026-12", privateKey)
	if err != nil {
		t.Fatal(err)
	}
	encoded, err := json.Marshal(envelope)
	if err != nil {
		t.Fatal(err)
	}
	var object map[string]json.RawMessage
	if err := json.Unmarshal(encoded, &object); err != nil {
		t.Fatal(err)
	}
	object["unexpected"] = json.RawMessage(`true`)
	withUnknown, err := json.Marshal(object)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := DecodeTerminationReceiptEnvelope(withUnknown); !errors.Is(err, ErrInvalidTerminationReceipt) {
		t.Fatalf("expected unknown envelope field rejection, got %v", err)
	}
	if _, err := DecodeTerminationReceiptEnvelope(append(encoded, []byte(` {}`)...)); !errors.Is(err, ErrInvalidTerminationReceipt) {
		t.Fatalf("expected trailing JSON rejection, got %v", err)
	}
}

func TestTerminationReceiptEscapesUnicodeLikePython(t *testing.T) {
	payload := testTerminationReceiptPayload()
	payload.JobID = "job-ä"
	got, err := canonicalTerminationReceiptBytes(payload)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Contains(got, []byte(`"job_id":"job-\u00e4"`)) {
		t.Fatalf("canonical JSON must use Python ensure_ascii escaping: %s", got)
	}
}
