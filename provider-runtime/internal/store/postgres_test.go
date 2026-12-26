package store

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"regexp"
	"testing"

	"github.com/DATA-DOG/go-sqlmock"

	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/contract"
	temporalcontract "github.com/mojtaba-arvin/video-service/provider-runtime/internal/temporal"
)

func validStoreFixture(t *testing.T) ([]byte, []byte, temporalcontract.WorkflowEnvelope, string, string) {
	t.Helper()
	fixturePath := filepath.Join("..", "..", "testdata", "fixtures", "valid-vod-outputs.json")
	planOutputsRaw, err := os.ReadFile(fixturePath)
	if err != nil {
		t.Fatal(err)
	}
	var identity struct {
		JobID           string `json:"job_id"`
		WorkflowName    string `json:"workflow_name"`
		WorkflowVersion string `json:"workflow_version"`
	}
	if err := json.Unmarshal(planOutputsRaw, &identity); err != nil {
		t.Fatal(err)
	}
	plan := map[string]any{
		"schema_version":   1,
		"workflow_name":    identity.WorkflowName,
		"workflow_version": identity.WorkflowVersion,
		"job_id":           identity.JobID,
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
	executionPlanRaw, err := json.Marshal(plan)
	if err != nil {
		t.Fatal(err)
	}
	executionPlanDigest, err := contract.SHA256CanonicalExecutionPlan(executionPlanRaw)
	if err != nil {
		t.Fatal(err)
	}
	_, planOutputsDigest, err := contract.ValidatePlanOutputs(
		planOutputsRaw,
		identity.JobID,
		identity.WorkflowName,
		identity.WorkflowVersion,
	)
	if err != nil {
		t.Fatal(err)
	}
	envelope := temporalcontract.WorkflowEnvelope{
		SchemaVersion:            temporalcontract.EnvelopeSchemaVersion,
		JobID:                    identity.JobID,
		WorkflowID:               "00000000-0000-4000-8000-000000000002",
		WorkflowName:             identity.WorkflowName,
		WorkflowVersion:          identity.WorkflowVersion,
		ExecutionPlanFingerprint: executionPlanDigest,
		PlanOutputsSHA256:        planOutputsDigest,
	}
	return executionPlanRaw, planOutputsRaw, envelope, executionPlanDigest, planOutputsDigest
}

func TestLoadWorkflowVerifiesImmutablePostgresSnapshots(t *testing.T) {
	executionPlanRaw, planOutputsRaw, envelope, executionPlanDigest, planOutputsDigest := validStoreFixture(t)
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	store, err := NewPostgresStore(db)
	if err != nil {
		t.Fatal(err)
	}

	mock.ExpectQuery(`(?s)SELECT.*workflow_plan_outputs.*WHERE w.id = \$1`).
		WithArgs(envelope.WorkflowID).
		WillReturnRows(sqlmock.NewRows([]string{
			"id",
			"job_id",
			"name",
			"workflow_version",
			"execution_plan_schema_version",
			"execution_plan_fingerprint",
			"execution_plan_json",
			"execution_backend",
			"dispatch_enabled",
			"schema_version",
			"sha256",
			"document_json",
		}).AddRow(
			envelope.WorkflowID,
			envelope.JobID,
			envelope.WorkflowName,
			envelope.WorkflowVersion,
			1,
			executionPlanDigest,
			executionPlanRaw,
			temporalcontract.ExecutionBackend,
			true,
			2,
			planOutputsDigest,
			planOutputsRaw,
		))

	loaded, err := store.LoadWorkflow(context.Background(), envelope)
	if err != nil {
		t.Fatal(err)
	}
	if loaded.Envelope.WorkflowID != envelope.WorkflowID {
		t.Fatalf("loaded Workflow %q, want %q", loaded.Envelope.WorkflowID, envelope.WorkflowID)
	}
	if loaded.PlanOutputsSHA256 != envelope.PlanOutputsSHA256 {
		t.Fatalf("loaded PlanOutputs digest %q, want %q", loaded.PlanOutputsSHA256, envelope.PlanOutputsSHA256)
	}
	if loaded.PlanOutputs.JobID != envelope.JobID {
		t.Fatalf("loaded PlanOutputs for Job %q, want %q", loaded.PlanOutputs.JobID, envelope.JobID)
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}

func TestLoadWorkflowRejectsCeleryBackendAndFingerprintDrift(t *testing.T) {
	executionPlanRaw, planOutputsRaw, envelope, executionPlanDigest, planOutputsDigest := validStoreFixture(t)
	for _, testCase := range []struct {
		name        string
		backend     string
		fingerprint string
		wantError   bool
	}{
		{name: "celery backend", backend: "durable_vod_v1", fingerprint: executionPlanDigest, wantError: true},
		{name: "plan fingerprint drift", backend: temporalcontract.ExecutionBackend, fingerprint: "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc", wantError: true},
	} {
		t.Run(testCase.name, func(t *testing.T) {
			db, mock, err := sqlmock.New()
			if err != nil {
				t.Fatal(err)
			}
			defer db.Close()
			store, err := NewPostgresStore(db)
			if err != nil {
				t.Fatal(err)
			}
			mock.ExpectQuery(`(?s)SELECT.*workflow_plan_outputs.*WHERE w.id = \$1`).
				WithArgs(envelope.WorkflowID).
				WillReturnRows(sqlmock.NewRows([]string{
					"id", "job_id", "name", "workflow_version",
					"execution_plan_schema_version", "execution_plan_fingerprint",
					"execution_plan_json", "execution_backend", "dispatch_enabled",
					"schema_version", "sha256", "document_json",
				}).AddRow(
					envelope.WorkflowID, envelope.JobID, envelope.WorkflowName,
					envelope.WorkflowVersion, 1, testCase.fingerprint,
					executionPlanRaw, testCase.backend, true, 2,
					planOutputsDigest, planOutputsRaw,
				))
			_, err = store.LoadWorkflow(context.Background(), envelope)
			if testCase.wantError && err == nil {
				t.Fatal("expected invalid persisted workflow to be rejected")
			}
			if err := mock.ExpectationsWereMet(); err != nil {
				t.Fatal(err)
			}
		})
	}
}

func TestCancellationRequestedReadsPostgresJobState(t *testing.T) {
	db, mock, err := sqlmock.New()
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	store, err := NewPostgresStore(db)
	if err != nil {
		t.Fatal(err)
	}
	mock.ExpectQuery(regexp.QuoteMeta("SELECT state FROM workflow_jobs WHERE id = $1")).
		WithArgs("job-1").
		WillReturnRows(sqlmock.NewRows([]string{"state"}).AddRow("CANCEL_REQUESTED"))
	requested, err := store.CancellationRequested(context.Background(), "job-1")
	if err != nil {
		t.Fatal(err)
	}
	if !requested {
		t.Fatal("expected cancellation request to be visible")
	}
	if err := mock.ExpectationsWereMet(); err != nil {
		t.Fatal(err)
	}
}
