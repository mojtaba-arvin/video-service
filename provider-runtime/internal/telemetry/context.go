package telemetry

import (
	"encoding/hex"
	"errors"
	"fmt"
	"regexp"
	"strconv"
	"strings"
)

var traceIDPattern = regexp.MustCompile(`^[0-9a-f]{32}$`)
var spanIDPattern = regexp.MustCompile(`^[0-9a-f]{16}$`)
var flagsPattern = regexp.MustCompile(`^[0-9a-f]{2}$`)
var labelValuePattern = regexp.MustCompile(`^[a-z0-9_-]{1,32}package telemetry

import (
	"encoding/hex"
	"errors"
	"fmt"
	"regexp"
	"strconv"
	"strings"
)

var traceIDPattern = regexp.MustCompile(`^[0-9a-f]{32}$`)
var spanIDPattern = regexp.MustCompile(`^[0-9a-f]{16}$`)
var flagsPattern = regexp.MustCompile(`^[0-9a-f]{2}$`)
)
var serviceVersionPattern = regexp.MustCompile(`^v?[0-9]+\.[0-9]+\.[0-9]+([-+][A-Za-z0-9._-]+)?package telemetry

import (
	"encoding/hex"
	"errors"
	"fmt"
	"regexp"
	"strconv"
	"strings"
)

var traceIDPattern = regexp.MustCompile(`^[0-9a-f]{32}$`)
var spanIDPattern = regexp.MustCompile(`^[0-9a-f]{16}$`)
var flagsPattern = regexp.MustCompile(`^[0-9a-f]{2}$`)
)

var knownRegions = map[string]bool{
	"eu-central-1": true,
	"us-east-1": true,
	"us-west-2": true,
	"ap-southeast-1": true,
	"local": true,
	"unknown": true,
}

type SpanContext struct {
	TraceID   string
	SpanID    string
	TraceFlags string
}

func (c SpanContext) Validate() error {
	if !traceIDPattern.MatchString(c.TraceID) || c.TraceID == "00000000000000000000000000000000" {
		return errors.New("trace ID must be 16 non-zero bytes")
	}
	if !spanIDPattern.MatchString(c.SpanID) || c.SpanID == "0000000000000000" {
		return errors.New("span ID must be 8 non-zero bytes")
	}
	if !flagsPattern.MatchString(c.TraceFlags) {
		return errors.New("trace flags must be two lowercase hexadecimal characters")
	}
	if _, err := hex.DecodeString(c.TraceID); err != nil {
		return errors.New("trace ID is not hexadecimal")
	}
	if _, err := hex.DecodeString(c.SpanID); err != nil {
		return errors.New("span ID is not hexadecimal")
	}
	return nil
}

func ParseTraceParent(value string) (SpanContext, error) {
	parts := strings.Split(strings.ToLower(strings.TrimSpace(value)), "-")
	if len(parts) != 4 || parts[0] != "00" {
		return SpanContext{}, errors.New("traceparent must use W3C version 00")
	}
	context := SpanContext{TraceID: parts[1], SpanID: parts[2], TraceFlags: parts[3]}
	if err := context.Validate(); err != nil {
		return SpanContext{}, err
	}
	return context, nil
}

func (c SpanContext) TraceParent() (string, error) {
	if err := c.Validate(); err != nil {
		return "", err
	}
	return fmt.Sprintf("00-%s-%s-%s", c.TraceID, c.SpanID, c.TraceFlags), nil
}

type SpanLink struct {
	Context    SpanContext
	Attributes map[string]string
}

type ActivityRootSpan struct {
	Name       string
	IsRoot     bool
	Links      []SpanLink
	Attributes map[string]string
}

var activityTypes = map[string]bool{
	"probe": true, "transcode": true, "package": true,
	"publish": true, "callback": true, "cleanup": true,
}

func NewActivityRootSpan(activityType, workflowType string, requestContext SpanContext) (ActivityRootSpan, error) {
	if !activityTypes[activityType] {
		return ActivityRootSpan{}, fmt.Errorf("unsupported Activity type %q", activityType)
	}
	if !labelValuePattern.MatchString(workflowType) {
		return ActivityRootSpan{}, errors.New("workflow type must be a bounded lowercase identifier")
	}
	if err := requestContext.Validate(); err != nil {
		return ActivityRootSpan{}, err
	}
	return ActivityRootSpan{
		Name:   "provider.activity." + activityType,
		IsRoot: true,
		Links: []SpanLink{{
			Context: requestContext,
			Attributes: map[string]string{"link.type": "temporal.request_context"},
		}},
		Attributes: map[string]string{
			"span.kind":     "internal",
			"activity.type": activityType,
			"workflow.type": workflowType,
		},
	}, nil
}

type MetricLabels struct {
	CodecFamily string
	Outcome     string
	Region      string
	TenantClass string
}

func (l MetricLabels) Validate() error {
	if l.CodecFamily != "av1" && l.CodecFamily != "hevc" && l.CodecFamily != "h264" && l.CodecFamily != "unknown" {
		return errors.New("codec family is not a bounded metric value")
	}
	switch l.Outcome {
	case "success", "failed", "timeout", "resource_exceeded", "cancelled":
	default:
		return errors.New("outcome is not a bounded metric value")
	}
	if !knownRegions[l.Region] {
		return errors.New("worker region is not a bounded metric value")
	}
	switch l.TenantClass {
	case "free", "standard", "enterprise", "internal":
	default:
		return errors.New("tenant class is not a bounded metric value")
	}
	return nil
}

func (l MetricLabels) Values() (map[string]string, error) {
	if err := l.Validate(); err != nil {
		return nil, err
	}
	return map[string]string{
		"codec.family": l.CodecFamily,
		"outcome": l.Outcome,
		"worker.region": l.Region,
		"tenant.class": l.TenantClass,
	}, nil
}

var spanAttributeAllowlist = map[string]bool{
	"service.name": true,
	"service.version": true,
	"workflow.type": true,
	"activity.type": true,
	"codec.family": true,
	"outcome": true,
	"worker.region": true,
	"tenant.class": true,
	"retry.attempt": true,
}

func SanitizeAttributes(input map[string]string) map[string]string {
	result := make(map[string]string)
	for key, value := range input {
		if !spanAttributeAllowlist[key] || strings.TrimSpace(value) == "" {
			continue
		}
		switch key {
		case "retry.attempt":
			attempt, err := strconv.Atoi(value)
			if err != nil || attempt < 1 || attempt > 2 {
				continue
			}
		case "service.version":
			if !serviceVersionPattern.MatchString(value) {
				continue
			}
		case "codec.family":
			if value != "av1" && value != "hevc" && value != "h264" && value != "unknown" {
				continue
			}
		case "outcome":
			if value != "success" && value != "failed" && value != "timeout" && value != "resource_exceeded" && value != "cancelled" {
				continue
			}
		case "worker.region":
			if !knownRegions[value] {
				continue
			}
		case "tenant.class":
			if value != "free" && value != "standard" && value != "enterprise" && value != "internal" {
				continue
			}
		default:
			if !labelValuePattern.MatchString(value) {
				continue
			}
		}
		result[key] = value
	}
	return result
}
