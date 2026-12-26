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
	expectedDigests := map[string]string{
		"valid-vod-outputs.json":         "925fb5b3930f2ea8e8d7238d5756f1afbe67ce2f7414922fbe66a90889c3270f",
		"valid-dash-custom-quality.json": "ff27c273f80d04814fffcaffc429f6494f22f1347b4e2c65e33ad82b11e98d57",
	}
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
		if digest != expectedDigests[filepath.Base(path)] {
			t.Fatalf("%s digest mismatch: got %s want %s", filepath.Base(path), digest, expectedDigests[filepath.Base(path)])
		}
	}
}

func TestPlanOutputsMatchExecutionPlanWithOptionalStageKey(t *testing.T) {
	root := repositoryRoot(t)
	raw, err := os.ReadFile(filepath.Join(
		root,
		"provider-runtime",
		"testdata",
		"fixtures",
		"valid-vod-outputs.json",
	))
	if err != nil {
		t.Fatal(err)
	}
	var document PlanOutputs
	if err := json.Unmarshal(raw, &document); err != nil {
		t.Fatal(err)
	}
	plan := map[string]any{
		"nodes": []any{
			map[string]any{
				"operation": "video.output.upload_directory",
				"stage_key": "playlist.master",
				"parameters": map[string]any{
					"output_id":    "playlist-0",
					"bucket":       "video-output",
					"key":          "jobs/job-1/hls/master.m3u8",
					"dont_replace": false,
				},
			},
			map[string]any{
				"operation": "video.output.upload_file",
				"stage_key": "thumbnail.preview",
				"parameters": map[string]any{
					"output_id":    "thumbnail-0",
					"bucket":       "video-output",
					"key":          "jobs/job-1/thumbnails/preview.jpg",
					"dont_replace": true,
				},
			},
			map[string]any{
				"operation": "video.output.upload_file",
				"stage_key": "watermarked-video-upload",
				"parameters": map[string]any{
					"output_id":    "watermarked-video",
					"bucket":       "video-output",
					"key":          "jobs/job-1/watermarked/output.mp4",
					"dont_replace": false,
				},
			},
		},
	}
	planRaw, err := json.Marshal(plan)
	if err != nil {
		t.Fatal(err)
	}
	if err := ValidatePlanOutputsAgainstExecutionPlan(document, planRaw); err != nil {
		t.Fatalf("valid PlanOutputs/ExecutionPlan pair rejected: %v", err)
	}

	plan["nodes"].([]any)[0].(map[string]any)["operation"] = "video.output.upload_file"
	planRaw, err = json.Marshal(plan)
	if err != nil {
		t.Fatal(err)
	}
	if err := ValidatePlanOutputsAgainstExecutionPlan(document, planRaw); err == nil {
		t.Fatal("mismatched output kind/upload operation must be rejected")
	}
	plan["nodes"].([]any)[0].(map[string]any)["operation"] = "video.output.upload_directory"
	plan["nodes"].([]any)[0].(map[string]any)["parameters"].(map[string]any)["key"] = "jobs/job-1/hls/other.m3u8"
	planRaw, err = json.Marshal(plan)
	if err != nil {
		t.Fatal(err)
	}
	if err := ValidatePlanOutputsAgainstExecutionPlan(document, planRaw); err == nil {
		t.Fatal("mismatched output destination must be rejected")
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

func TestCanonicalExecutionPlanJSONMatchesPythonSerializer(t *testing.T) {
	raw := []byte(`{"unicode":"café","escaped":"<&>","n":1.0}`)
	got, err := CanonicalExecutionPlanJSON(raw)
	if err != nil {
		t.Fatal(err)
	}
	want := []byte(`{"escaped":"<&>","n":1.0,"unicode":"caf\u00e9"}`)
	if !bytes.Equal(got, want) {
		t.Fatalf("ExecutionPlan canonical JSON mismatch: got %s want %s", got, want)
	}
	digest, err := SHA256CanonicalExecutionPlan(raw)
	if err != nil {
		t.Fatal(err)
	}
	if digest != "7c200a54f52b11d5bb10edce81780caee7b9dcf56a6077b2d14f7a931e8468ae" {
		t.Fatalf("ExecutionPlan digest mismatch: %s", digest)
	}
}

func TestValidatePlanOutputsRejectsUnsafeObjectKey(t *testing.T) {
	root := repositoryRoot(t)
	raw, err := os.ReadFile(filepath.Join(
		root,
		"provider-runtime",
		"testdata",
		"fixtures",
		"valid-vod-outputs.json",
	))
	if err != nil {
		t.Fatal(err)
	}
	var document map[string]any
	if err := json.Unmarshal(raw, &document); err != nil {
		t.Fatal(err)
	}
	outputs := document["outputs"].([]any)
	destination := outputs[0].(map[string]any)["destination"].(map[string]any)
	destination["key"] = "../private/master.m3u8"
	mutated, err := json.Marshal(document)
	if err != nil {
		t.Fatal(err)
	}
	_, _, err = ValidatePlanOutputs(
		mutated,
		"00000000-0000-4000-8000-000000000001",
		"video.vod",
		"1",
	)
	if err == nil {
		t.Fatal("unsafe object key must be rejected even when the JSON Schema regex is adapted")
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
