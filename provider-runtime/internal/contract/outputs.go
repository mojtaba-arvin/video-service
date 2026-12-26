package contract

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"sort"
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
		var schemaDocument any
		if err := json.Unmarshal(schemas.ProviderPlanOutputsV2(), &schemaDocument); err != nil {
			schemaErr = err
			return
		}
		adaptSchemaRegexes(schemaDocument)
		adaptedSchema, err := json.Marshal(schemaDocument)
		if err != nil {
			schemaErr = err
			return
		}

		compiler := jsonschema.NewCompiler()
		compiler.Draft = jsonschema.Draft2020
		if err := compiler.AddResource(
			"provider-plan-outputs-v2.schema.json",
			bytes.NewReader(adaptedSchema),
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

// adaptSchemaRegexes adapts ECMA-262 constructs that Go's RE2 engine cannot
// compile. The destination-key lookaheads are enforced by safeRelativeObjectKey.
func adaptSchemaRegexes(value any) {
	switch typed := value.(type) {
	case map[string]any:
		if pattern, ok := typed["pattern"].(string); ok {
			if strings.Contains(pattern, "(?!") || strings.Contains(pattern, "(?=") {
				delete(typed, "pattern")
			} else {
				typed["pattern"] = strings.ReplaceAll(pattern, "(?:", "(")
			}
		}
		for _, child := range typed {
			adaptSchemaRegexes(child)
		}
	case []any:
		for _, child := range typed {
			adaptSchemaRegexes(child)
		}
	}
}

// CanonicalJSON matches the provider PlanOutputs UTF-8, sorted-key, compact
// JSON digest contract. json.Number preserves lexical integer/decimal form.
func CanonicalJSON(raw []byte) ([]byte, error) {
	return canonicalJSON(raw, false)
}

// CanonicalExecutionPlanJSON matches Python's ExecutionPlan serializer,
// including ensure_ascii=True. The two contracts intentionally differ.
func CanonicalExecutionPlanJSON(raw []byte) ([]byte, error) {
	return canonicalJSON(raw, true)
}

func canonicalJSON(raw []byte, escapeUnicode bool) ([]byte, error) {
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
	if err := writeCanonicalValue(&buffer, value, escapeUnicode); err != nil {
		return nil, err
	}
	return buffer.Bytes(), nil
}

func writeCanonicalValue(buffer *bytes.Buffer, value any, escapeUnicode bool) error {
	switch typed := value.(type) {
	case nil:
		buffer.WriteString("null")
	case bool:
		if typed {
			buffer.WriteString("true")
		} else {
			buffer.WriteString("false")
		}
	case string:
		writeJSONString(buffer, typed, escapeUnicode)
	case json.Number:
		buffer.WriteString(typed.String())
	case []any:
		buffer.WriteByte('[')
		for index, item := range typed {
			if index > 0 {
				buffer.WriteByte(',')
			}
			if err := writeCanonicalValue(buffer, item, escapeUnicode); err != nil {
				return err
			}
		}
		buffer.WriteByte(']')
	case map[string]any:
		keys := make([]string, 0, len(typed))
		for key := range typed {
			keys = append(keys, key)
		}
		sort.Strings(keys)
		buffer.WriteByte('{')
		for index, key := range keys {
			if index > 0 {
				buffer.WriteByte(',')
			}
			writeJSONString(buffer, key, escapeUnicode)
			buffer.WriteByte(':')
			if err := writeCanonicalValue(buffer, typed[key], escapeUnicode); err != nil {
				return err
			}
		}
		buffer.WriteByte('}')
	default:
		return fmt.Errorf("unsupported canonical JSON value %T", value)
	}
	return nil
}

func writeJSONString(buffer *bytes.Buffer, value string, escapeUnicode bool) {
	const hexDigits = "0123456789abcdef"
	buffer.WriteByte('"')
	for _, character := range value {
		switch character {
		case '"':
			buffer.WriteString("\\\"")
		case '\\':
			buffer.WriteString("\\\\")
		case '\b':
			buffer.WriteString("\\b")
		case '\f':
			buffer.WriteString("\\f")
		case '\n':
			buffer.WriteString("\\n")
		case '\r':
			buffer.WriteString("\\r")
		case '\t':
			buffer.WriteString("\\t")
		default:
			if character < 0x20 {
				buffer.WriteString("\\u00")
				buffer.WriteByte(hexDigits[byte(character)>>4])
				buffer.WriteByte(hexDigits[byte(character)&0x0f])
			} else if escapeUnicode && character >= 0x7f {
				if character <= 0xffff {
					buffer.WriteString(fmt.Sprintf("\\u%04x", character))
				} else {
					adjusted := character - 0x10000
					high := rune(0xd800 + (adjusted >> 10))
					low := rune(0xdc00 + (adjusted & 0x3ff))
					buffer.WriteString(fmt.Sprintf("\\u%04x\\u%04x", high, low))
				}
			} else {
				buffer.WriteRune(character)
			}
		}
	}
	buffer.WriteByte('"')
}

func SHA256CanonicalJSON(raw []byte) (string, error) {
	canonical, err := CanonicalJSON(raw)
	if err != nil {
		return "", err
	}
	sum := sha256.Sum256(canonical)
	return hex.EncodeToString(sum[:]), nil
}

func SHA256CanonicalExecutionPlan(raw []byte) (string, error) {
	canonical, err := CanonicalExecutionPlanJSON(raw)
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

// ValidatePlanOutputsAgainstExecutionPlan binds every planned output to
// exactly one immutable upload node. A missing stage_key is resolved by the
// provider-owned output_id; legacy stage keys remain separate identifiers.
func ValidatePlanOutputsAgainstExecutionPlan(
	document PlanOutputs,
	executionPlanRaw []byte,
) error {
	var plan struct {
		Nodes []struct {
			Operation  string         `json:"operation"`
			StageKey   string         `json:"stage_key"`
			Parameters map[string]any `json:"parameters"`
		} `json:"nodes"`
	}
	if err := json.Unmarshal(executionPlanRaw, &plan); err != nil {
		return fmt.Errorf("decode ExecutionPlan for output binding: %w", err)
	}

	uploadNodes := make([]struct {
		Operation  string         `json:"operation"`
		StageKey   string         `json:"stage_key"`
		Parameters map[string]any `json:"parameters"`
	}, 0, len(document.Outputs))
	byStageKey := make(map[string]int, len(document.Outputs))
	for index, node := range plan.Nodes {
		if node.Operation != "video.output.upload_file" &&
			node.Operation != "video.output.upload_directory" {
			continue
		}
		if node.StageKey == "" {
			return errors.New("ExecutionPlan upload node is missing stage_key")
		}
		if _, exists := byStageKey[node.StageKey]; exists {
			return errors.New("ExecutionPlan contains duplicate upload stage_key")
		}
		byStageKey[node.StageKey] = len(uploadNodes)
		uploadNodes = append(uploadNodes, plan.Nodes[index])
	}
	if len(uploadNodes) != len(document.Outputs) {
		return errors.New("PlanOutputs declarations must match ExecutionPlan upload nodes")
	}

	matched := make(map[string]struct{}, len(uploadNodes))
	for _, output := range document.Outputs {
		var nodeIndex int
		var found bool
		if output.StageKey != "" {
			nodeIndex, found = byStageKey[output.StageKey]
		} else {
			for index, node := range uploadNodes {
				if node.Parameters["output_id"] == output.OutputID {
					if found {
						return errors.New("PlanOutputs output_id matches multiple upload nodes")
					}
					nodeIndex = index
					found = true
				}
			}
		}
		if !found {
			return fmt.Errorf("PlanOutputs output %q does not identify an upload node", output.OutputID)
		}
		node := uploadNodes[nodeIndex]
		expectedOperation := "video.output.upload_file"
		if output.Kind == "playlist" {
			expectedOperation = "video.output.upload_directory"
		}
		if node.Operation != expectedOperation {
			return fmt.Errorf(
				"PlanOutputs kind %q does not match upload operation %q",
				output.Kind,
				node.Operation,
			)
		}
		if _, exists := matched[node.StageKey]; exists {
			return errors.New("multiple PlanOutputs declarations identify one upload node")
		}
		bucket, bucketOK := node.Parameters["bucket"].(string)
		key, keyOK := node.Parameters["key"].(string)
		outputID, outputIDOK := node.Parameters["output_id"].(string)
		dontReplace, dontReplaceOK := node.Parameters["dont_replace"].(bool)
		if !bucketOK || !keyOK || !outputIDOK || !dontReplaceOK ||
			outputID != output.OutputID ||
			bucket != output.Destination.Bucket ||
			key != output.Destination.Key ||
			dontReplace != output.Publication.DontReplace {
			return fmt.Errorf(
				"PlanOutputs output %q identity, destination or publication policy differs from its upload node",
				output.OutputID,
			)
		}
		matched[node.StageKey] = struct{}{}
	}
	if len(matched) != len(byStageKey) {
		return errors.New("ExecutionPlan contains an undeclared output upload node")
	}
	return nil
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
