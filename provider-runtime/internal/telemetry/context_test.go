package telemetry

import (
	"strings"
	"testing"
)

var validParent = SpanContext{TraceID: "0123456789abcdef0123456789abcdef", SpanID: "0123456789abcdef", TraceFlags: "01"}

func TestTraceParentRoundTrip(t *testing.T) {
	value, err := validParent.TraceParent()
	if err != nil {
		t.Fatal(err)
	}
	got, err := ParseTraceParent(value)
	if err != nil {
		t.Fatal(err)
	}
	if got != validParent {
		t.Fatalf("round trip mismatch: %#v", got)
	}
}

func TestTraceParentRejectsInvalidAndZeroIdentifiers(t *testing.T) {
	for _, value := range []string{"00-00000000000000000000000000000000-0123456789abcdef-01", "00-0123456789abcdef0123456789abcdef-0000000000000000-01", "01-0123456789abcdef0123456789abcdef-0123456789abcdef-01", "00-short-0123456789abcdef-01"} {
		if _, err := ParseTraceParent(value); err == nil {
			t.Fatalf("expected invalid traceparent %q to fail", value)
		}
	}
}

func TestActivityCreatesNewRootWithRequestSpanLink(t *testing.T) {
	span, err := NewActivityRootSpan("transcode", "vod", validParent)
	if err != nil {
		t.Fatal(err)
	}
	if !span.IsRoot || span.Kind != "internal" || len(span.Links) != 1 || span.Links[0].Context != validParent {
		t.Fatalf("Activity must be a new root linked to request context: %#v", span)
	}
	if span.Attributes["workflow.id"] != "" || span.Attributes["activity.id"] != "" {
		t.Fatal("raw workflow/activity identifiers must not be added as span attributes")
	}
}

func TestMetricLabelsRejectUnboundedValues(t *testing.T) {
	labels := MetricLabels{CodecFamily: "av1", Outcome: "success", Region: "eu-central-1", TenantClass: "standard"}
	if _, err := labels.Values(); err != nil {
		t.Fatal(err)
	}
	labels.Region = "customer-12345"
	if err := labels.Validate(); err == nil {
		t.Fatal("expected invalid region label to fail")
	}
	labels.Region = "eu-central-1"
	labels.TenantClass = "tenant-123"
	if err := labels.Validate(); err == nil {
		t.Fatal("tenant ID must not be a metric label")
	}
}

func TestAttributeSanitizerUsesAllowlistAndBoundsRetry(t *testing.T) {
	got := SanitizeAttributes(map[string]string{"service.name": "video-service", "workflow.type": "vod", "retry.attempt": "2", "workflow.id": "secret-workflow-id", "source.url": "https://private.invalid/video.mp4", "authorization": "Bearer secret", "retry.attempt.bad": "999"})
	if _, ok := got["workflow.id"]; ok {
		t.Fatal("workflow ID leaked")
	}
	if _, ok := got["source.url"]; ok {
		t.Fatal("source URL leaked")
	}
	if _, ok := got["authorization"]; ok {
		t.Fatal("authorization leaked")
	}
	if got["retry.attempt"] != "2" {
		t.Fatal("valid retry attempt was not retained")
	}
	if got["service.name"] != "video-service" || got["workflow.type"] != "vod" {
		t.Fatalf("expected allowlisted attributes, got %#v", got)
	}
	if bad := SanitizeAttributes(map[string]string{"retry.attempt": "3"}); bad["retry.attempt"] != "" {
		t.Fatal("retry attempt outside bounded range was retained")
	}
}

func TestActivityTypeAndWorkflowTypeAreBounded(t *testing.T) {
	if _, err := NewActivityRootSpan("shell", "vod", validParent); err == nil {
		t.Fatal("unsupported Activity type must fail")
	}
	if _, err := NewActivityRootSpan("transcode", "workflow/tenant-secret", validParent); err == nil {
		t.Fatal("unbounded workflow type must fail")
	}
	if _, err := NewActivityRootSpan("transcode", "vod", SpanContext{}); err == nil || !strings.Contains(err.Error(), "trace ID") {
		t.Fatalf("expected invalid parent context, got %v", err)
	}
}
