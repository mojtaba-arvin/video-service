package contract

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func repositoryRoot(t *testing.T) string {
	t.Helper()
	_, source, _, ok := runtime.Caller(0)
	if !ok {
		t.Fatal("cannot locate test source")
	}
	root := filepath.Clean(filepath.Join(filepath.Dir(source), "..", "..", ".."))
	if _, err := os.Stat(filepath.Join(root, "schemas", "provider-plan-outputs-v2.schema.json")); err != nil {
		t.Fatalf("repository root is unavailable: %v", err)
	}
	return root
}

func TestGoSchemaAndFixturesMatchCanonicalRepositoryCopies(t *testing.T) {
	root := repositoryRoot(t)
	canonicalSchema, err := os.ReadFile(filepath.Join(root, "schemas", "provider-plan-outputs-v2.schema.json"))
	if err != nil {
		t.Fatal(err)
	}
	for _, path := range []string{
		filepath.Join(root, "provider-runtime", "schemas", "provider-plan-outputs-v2.schema.json"),
		filepath.Join(root, "provider-runtime", "internal", "schemas", "provider-plan-outputs-v2.schema.json"),
	} {
		packaged, readErr := os.ReadFile(path)
		if readErr != nil {
			t.Fatal(readErr)
		}
		if !bytes.Equal(canonicalSchema, packaged) {
			t.Fatalf("packaged schema drifted from %s", path)
		}
	}

	fixtureRoot := filepath.Join(root, "video-streaming", "tests", "fixtures", "provider-plan-outputs-v2")
	packagedRoot := filepath.Join(root, "provider-runtime", "testdata", "fixtures")
	for _, name := range []string{
		"valid-vod-outputs.json",
		"valid-dash-custom-quality.json",
	} {
		canonical, readErr := os.ReadFile(filepath.Join(fixtureRoot, name))
		if readErr != nil {
			t.Fatal(readErr)
		}
		packaged, readErr := os.ReadFile(filepath.Join(packagedRoot, name))
		if readErr != nil {
			t.Fatal(readErr)
		}
		if !bytes.Equal(canonical, packaged) {
			t.Fatalf("Go fixture %s differs from the shared Python fixture", name)
		}
	}
}

func TestSharedPlanOutputsFixturesValidateAndHash(t *testing.T) {
	root := repositoryRoot(t)
	fixtures := []string{
		filepath.Join(root, "provider-runtime", "testdata", "fixtures", "valid-vod-outputs.json"),
		filepath.Join(root, "provider-runtime", "testdata", "fixtures", "valid-dash-custom-quality.json"),
	}
	for _, path := range fixtures {
		raw, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		var identity struct {
			JobID           string `json:"job_id"`
			WorkflowName    string `json:"workflow_name"`
			WorkflowVersion string `json:"workflow_version"`
		}
		if err := json.Unmarshal(raw, &identity); err != nil {
			t.Fatal(err)
		}
		_, digest, err := ValidatePlanOutputs(
			raw, identity.JobID, identity.WorkflowName, identity.WorkflowVersion,
		)
		if err != nil {
			t.Fatalf("%s: %v", filepath.Base(path), err)
		}
		if len(digest) != 64 || strings.ToLower(digest) != digest {
			t.Fatalf("%s returned a malformed SHA-256 digest %q", filepath.Base(path), digest)
		}
	}
}

func TestCanonicalJSONSortsKeysAndRemovesWhitespace(t *testing.T) {
	got, err := CanonicalJSON([]byte(`{"z": 2, "a": {"d":true,"b":"ok"}}`))
	if err != nil {
		t.Fatal(err)
	}
	want := []byte(`{"a":{"b":"ok","d":true},"z":2}`)
	if !bytes.Equal(got, want) {
		t.Fatalf("canonical JSON mismatch: got %s want %s", got, want)
	}
}

func TestSafeRelativeObjectKeyRejectsUnsafeReferences(t *testing.T) {
	for _, key := range []string{
		"",
		"/absolute/key",
		"../private/key",
		"tenant/../private",
		"tenant\\private",
		"s3://bucket/key",
		"https://bucket/key?signature=secret",
		"tenant/\x00key",
	} {
		if safeRelativeObjectKey(key) {
			t.Errorf("unsafe object key accepted: %q", key)
		}
	}
	for _, key := range []string{
		"tenant/jobs/output/master.m3u8",
		"tenant/a?b#c",
	} {
		if !safeRelativeObjectKey(key) {
			t.Errorf("valid relative object key rejected: %q", key)
		}
	}
}
