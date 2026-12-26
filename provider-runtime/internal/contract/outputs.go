package contract

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"strings"
	"sync"

	"github.com/santhosh-tekuri/jsonschema/v5"

	"github.com/mojtaba-arvin/video-service/provider-runtime/internal/schemas"
)

type PlanOutputs struct {
	SchemaVersion   int      `json:"schema_version"`
	Contract        string   `json:"contract"`
	JobID           string   `json:"job_id"`
	WorkflowName    string   `json:"workflow_name"`
	WorkflowVersion string   `json:"workflow_version"`
	Outputs         []Output `json:"outputs"`
}

type Output struct {
	OutputID     string          `json:"output_id"`
	StageKey     string          `json:"stage_key,omitempty"`
	Kind         string          `json:"kind"`
	Destination  Destination     `json:"destination"`
	Publication  Publication     `json:"publication"`
	UseWatermark bool            `json:"use_watermark"`
	Media        json.RawMessage `json:"media,omitempty"`
}

type Destination struct {
	Bucket string `json:"bucket"`
	Key    string `json:"key"`
}

type Publication struct {
	CreateBucket           bool   `json:"create_bucket"`
	DontReplace            bool   `json:"dont_replace"`
	RequestedLifecycleHint string `json:"requested_lifecycle_hint,omitempty"`
}

var (
	schemaOnce     sync.Once
	compiledSchema *jsonschema.Schema
	schemaErr      error
)

func providerSchema() (*jsonschema.Schema, error) {
	schemaOnce.Do(func() {
		compiler := jsonschema.NewCompiler()
		compiler.Draft = jsonschema.Draft2020
		if err := compiler.AddResource(
			"provider-plan-outputs-v2.schema.json",
			bytes.NewReader(schemas.ProviderPlanOutputsV2()),
		); err != nil {
			schemaErr = err
			return
		}
		compiledSchema, schemaErr = compiler.Compile(
			"provider-plan-outputs-v2.schema.json",
		)
	})
	return compiledSchema, schemaErr
}

// CanonicalJSON matches the provider's UTF-8, sorted-key, compact JSON digest
// contract. json.Number preserves lexical integer/decimal form across runtimes.
func CanonicalJSON(raw []byte) ([]byte, error) {
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()

	var value any
	if err := decoder.Decode(&value); err != nil {
		return nil, fmt.Errorf("decode JSON document: %w", err)
	}

	var extra any
	if err := decoder.Decode(&extra); !errors.Is(err, io.EOF) {
		if err == nil {
			return nil, errors.New("JSON document contains trailing values")
		}
		return nil, fmt.Errorf("decode trailing JSON: %w", err)
	}

	var buffer bytes.Buffer
	encoder := json.NewEncoder(&buffer)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(value); err != nil {
		return nil, fmt.Errorf("encode canonical JSON: %w", err)
	}
	return bytes.TrimSuffix(buffer.Bytes(), []byte("\n")), nil
}

func SHA256CanonicalJSON(raw []byte) (string, error) {
	canonical, err := CanonicalJSON(raw)
	if err != nil {
		return "", err
	}
	sum := sha256.Sum256(canonical)
	return hex.EncodeToString(sum[:]), nil
}

func ValidatePlanOutputs(
	raw []byte,
	expectedJobID string,
	expectedWorkflowName string,
	expectedWorkflowVersion string,
) (PlanOutputs, string, error) {
	var document PlanOutputs
	if err := json.Unmarshal(raw, &document); err != nil {
		return document, "", fmt.Errorf("decode PlanOutputs v2: %w", err)
	}

	schema, err := providerSchema()
	if err != nil {
		return document, "", fmt.Errorf("load PlanOutputs v2 schema: %w", err)
	}
	var schemaValue any
	if err := json.Unmarshal(raw, &schemaValue); err != nil {
		return document, "", fmt.Errorf("decode PlanOutputs schema value: %w", err)
	}
	if err := schema.Validate(schemaValue); err != nil {
		return document, "", fmt.Errorf("PlanOutputs v2 schema validation failed: %w", err)
	}

	if document.JobID != expectedJobID ||
		document.WorkflowName != expectedWorkflowName ||
		document.WorkflowVersion != expectedWorkflowVersion {
		return document, "", errors.New(
			"PlanOutputs identity does not match the accepted Workflow",
		)
	}
	if err := validateCrossItemInvariants(document); err != nil {
		return document, "", err
	}

	digest, err := SHA256CanonicalJSON(raw)
	if err != nil {
		return document, "", err
	}
	return document, digest, nil
}

func validateCrossItemInvariants(document PlanOutputs) error {
	outputIDs := make(map[string]struct{}, len(document.Outputs))
	destinations := make(map[string]struct{}, len(document.Outputs))

	for index, output := range document.Outputs {
		if _, exists := outputIDs[output.OutputID]; exists {
			return fmt.Errorf("duplicate PlanOutputs output_id at index %d", index)
		}
		outputIDs[output.OutputID] = struct{}{}

		key := output.Destination.Key
		if !safeRelativeObjectKey(key) {
			return fmt.Errorf("unsafe PlanOutputs destination key at index %d", index)
		}
		destination := output.Destination.Bucket + "\x00" + key
		if _, exists := destinations[destination]; exists {
			return fmt.Errorf("duplicate PlanOutputs destination at index %d", index)
		}
		destinations[destination] = struct{}{}

		if output.Kind == "playlist" {
			var media struct {
				QualityNames    []string          `json:"quality_names"`
				CustomQualities []json.RawMessage `json:"custom_qualities"`
			}
			if err := json.Unmarshal(output.Media, &media); err != nil {
				return fmt.Errorf("decode playlist media at index %d: %w", index, err)
			}
			if len(media.QualityNames)+len(media.CustomQualities) > 127 {
				return fmt.Errorf(
					"playlist output %q exceeds the 127-rendition limit",
					output.OutputID,
				)
			}
		}
	}
	return nil
}

func safeRelativeObjectKey(key string) bool {
	if key == "" ||
		strings.HasPrefix(key, "/") ||
		strings.Contains(key, "\\") ||
		strings.Contains(key, "\x00") ||
		strings.Contains(key, "://") {
		return false
	}

	for _, character := range key {
		if character < 0x20 || character == 0x7f {
			return false
		}
	}
	for _, segment := range strings.Split(key, "/") {
		if segment == "." || segment == ".." {
			return false
		}
	}
	return true
}
