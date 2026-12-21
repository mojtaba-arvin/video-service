"""Private, dependency-free Prometheus exporter for workflow and upload admission state."""

import ipaddress
import logging
import math
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


logger = logging.getLogger(__name__)

STATES = ("pending", "processing", "published", "dead", "cancelled")
OUTCOMES = (
    "publish", "retry", "dead_letter", "cancel", "lease_loss", "manual_replay",
)
TERMINATION_OUTCOMES = ("NATURAL_EXIT", "CGROUP_KILL", "SUPERVISOR_RESTART")
UPLOAD_ADMISSION_STATES = (
    "queued", "reserved", "reconcile_required", "released", "expired", "cancelled",
)
UPLOAD_ADMISSION_REJECTIONS = (
    "global_queue_full",
    "tenant_queue_full",
    "queue_deadline_expired",
    "admission_wait_deadline_expired",
)
UPLOAD_ADMISSION_OUTCOMES = (
    "enqueued", "reserved", "released", "expired", "cancelled", "reconcile_required",
)


def _number(value):
    rendered = format(float(value), ".15g")
    return rendered


def _config_value(config, name):
    if config is not None:
        return config.get(name, default="", cast=str)
    return os.environ.get(name, "")


def _positive_float_env(name, config=None):
    raw = _config_value(config, name).strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError("{} must be a positive finite number".format(name)) from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError("{} must be a positive finite number".format(name))
    return value


def _positive_int_env(name, config=None):
    raw = _config_value(config, name).strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("{} must be a positive integer".format(name)) from exc
    if value < 1:
        raise ValueError("{} must be a positive integer".format(name))
    return value


def load_thresholds_from_env(config=None):
    """Load optional baseline-owned thresholds; never invent defaults."""
    seconds = {}
    totals = {}
    for env_name, signal in (
        ("WORKFLOW_OUTBOX_ALERT_OLDEST_PENDING_AGE_SECONDS", "oldest_pending_age"),
        ("WORKFLOW_OUTBOX_ALERT_TELEMETRY_STALE_AFTER_SECONDS", "telemetry_stale_after"),
    ):
        value = _positive_float_env(env_name, config)
        if value is not None:
            seconds[signal] = value
    for env_name, signal in (
        ("WORKFLOW_OUTBOX_ALERT_LEASE_LOSS_COUNT", "lease_loss"),
        ("WORKFLOW_OUTBOX_ALERT_RETRY_COUNT", "relay_retries"),
    ):
        value = _positive_int_env(env_name, config)
        if value is not None:
            totals[signal] = value
    return {"seconds": seconds, "totals": totals}


def render_prometheus_metrics(
        snapshot, thresholds=None, upload_admission_snapshot=None):
    """Render fixed names and fixed labels only; never interpolate identifiers."""
    if not isinstance(snapshot, dict):
        raise ValueError("telemetry snapshot must be an object")
    states = snapshot.get("states")
    outcomes = snapshot.get("outcomes")
    if not isinstance(states, dict) or not isinstance(outcomes, dict):
        raise ValueError("telemetry snapshot is incomplete")

    lines = [
        "# HELP video_workflow_outbox_events Current durable outbox rows by state.",
        "# TYPE video_workflow_outbox_events gauge",
    ]
    for state in STATES:
        value = states.get(state, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("outbox state counts must be nonnegative integers")
        lines.append(
            'video_workflow_outbox_events{{state="{0}"}} {1}'.format(state, value)
        )

    oldest = snapshot.get("oldest_pending_age_seconds")
    if oldest is not None:
        if isinstance(oldest, bool) or not isinstance(oldest, (int, float)):
            raise ValueError("oldest pending age must be numeric or absent")
        if not math.isfinite(float(oldest)) or oldest < 0:
            raise ValueError("oldest pending age must be finite and nonnegative")
        lines.extend([
            "# HELP video_workflow_outbox_oldest_pending_age_seconds Age of the oldest pending outbox row.",
            "# TYPE video_workflow_outbox_oldest_pending_age_seconds gauge",
            "video_workflow_outbox_oldest_pending_age_seconds {}".format(_number(oldest)),
        ])

    lines.extend([
        "# HELP video_workflow_outbox_outcomes_total Durable relay outcomes recorded in PostgreSQL workflow events.",
        "# TYPE video_workflow_outbox_outcomes_total counter",
    ])
    for outcome in OUTCOMES:
        value = outcomes.get(outcome, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("outcome counts must be nonnegative integers")
        lines.append(
            'video_workflow_outbox_outcomes_total{{outcome="{0}"}} {1}'.format(
                outcome, value
            )
        )

    if (
        "termination_receipts" not in snapshot
        or "supervisor_reconciliations_total" not in snapshot
    ):
        raise ValueError("termination receipt telemetry snapshot is incomplete")
    termination_receipts = snapshot["termination_receipts"]
    if not isinstance(termination_receipts, dict):
        raise ValueError("termination receipt counts must be an object")
    lines.extend([
        "# HELP video_workflow_attempt_termination_receipts_total Authenticated supervisor receipts persisted by termination outcome.",
        "# TYPE video_workflow_attempt_termination_receipts_total counter",
    ])
    for outcome in TERMINATION_OUTCOMES:
        if outcome not in termination_receipts:
            raise ValueError("termination receipt outcome counts are incomplete")
        value = termination_receipts[outcome]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("termination receipt counts must be nonnegative integers")
        lines.append(
            'video_workflow_attempt_termination_receipts_total{{outcome="{0}"}} {1}'.format(
                outcome, value
            )
        )
    reconciled = snapshot["supervisor_reconciliations_total"]
    if isinstance(reconciled, bool) or not isinstance(reconciled, int) or reconciled < 0:
        raise ValueError("supervisor reconciliation count must be a nonnegative integer")
    lines.extend([
        "# HELP video_workflow_capacity_supervisor_reconciliations_total Reservations released using authenticated supervisor receipts.",
        "# TYPE video_workflow_capacity_supervisor_reconciliations_total counter",
        "video_workflow_capacity_supervisor_reconciliations_total {}".format(reconciled),
    ])

    if upload_admission_snapshot is not None:
        admission = upload_admission_snapshot
        if not isinstance(admission, dict):
            raise ValueError("upload admission telemetry snapshot must be an object")
        admission_states = admission.get("states")
        admission_rejections = admission.get("rejections")
        admission_outcomes = admission.get("outcomes")
        if (
            not isinstance(admission_states, dict)
            or not isinstance(admission_rejections, dict)
            or not isinstance(admission_outcomes, dict)
        ):
            raise ValueError("upload admission telemetry snapshot is incomplete")

        lines.extend([
            "# HELP video_workflow_upload_admission_requests Current durable admission requests by state.",
            "# TYPE video_workflow_upload_admission_requests gauge",
        ])
        for state in UPLOAD_ADMISSION_STATES:
            value = admission_states.get(state, 0)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("upload admission state counts must be nonnegative integers")
            lines.append(
                'video_workflow_upload_admission_requests{{state="{0}"}} {1}'.format(
                    state, value
                )
            )

        for metric, help_text in (
            (
                "video_workflow_upload_admission_queue_depth",
                "Current number of queued upload admission requests.",
            ),
            (
                "video_workflow_upload_admission_active_reservations",
                "Current number of active or reconciliation-required upload reservations.",
            ),
        ):
            value = admission.get(
                "queue_depth" if metric.endswith("queue_depth")
                else "active_reservations"
            )
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("upload admission gauges must be nonnegative integers")
            lines.extend([
                "# HELP {} {}".format(metric, help_text),
                "# TYPE {} gauge".format(metric),
                "{} {}".format(metric, value),
            ])

        oldest_admission = admission.get("oldest_queue_age_seconds")
        if oldest_admission is not None:
            if (
                isinstance(oldest_admission, bool)
                or not isinstance(oldest_admission, (int, float))
                or not math.isfinite(float(oldest_admission))
                or oldest_admission < 0
            ):
                raise ValueError("oldest upload queue age must be finite and nonnegative")
            lines.extend([
                "# HELP video_workflow_upload_admission_oldest_queue_age_seconds Age of the oldest queued upload admission request.",
                "# TYPE video_workflow_upload_admission_oldest_queue_age_seconds gauge",
                "video_workflow_upload_admission_oldest_queue_age_seconds {}".format(
                    _number(oldest_admission)
                ),
            ])

        lines.extend([
            "# HELP video_workflow_upload_admission_rejection_records Durable rejected admission attempts by fixed reason code.",
            "# TYPE video_workflow_upload_admission_rejection_records gauge",
        ])
        for reason in UPLOAD_ADMISSION_REJECTIONS:
            value = admission_rejections.get(reason, 0)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("upload admission rejection counts must be nonnegative integers")
            lines.append(
                'video_workflow_upload_admission_rejection_records{{reason="{0}"}} {1}'.format(
                    reason, value
                )
            )

        lines.extend([
            "# HELP video_workflow_upload_admission_outcome_records Durable admission request records by aggregate outcome.",
            "# TYPE video_workflow_upload_admission_outcome_records gauge",
        ])
        for outcome in UPLOAD_ADMISSION_OUTCOMES:
            value = admission_outcomes.get(outcome, 0)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("upload admission outcome counts must be nonnegative integers")
            lines.append(
                'video_workflow_upload_admission_outcome_records{{outcome="{0}"}} {1}'.format(
                    outcome, value
                )
            )

        for metric_prefix, sample_prefix, help_text in (
            (
                "queue_wait",
                "queue_wait",
                "Sampled time from enqueue to durable reservation.",
            ),
            (
                "wait",
                "admission_wait",
                "Sampled time from enqueue to upload start.",
            ),
        ):
            for quantile in ("p50", "p95"):
                metric_name = (
                    "video_workflow_upload_admission_{}_{}_seconds".format(
                        metric_prefix, quantile
                    )
                )
                value = admission.get("{}_{}_seconds".format(
                    sample_prefix, quantile
                ))
                if value is None:
                    continue
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(float(value))
                    or value < 0
                ):
                    raise ValueError("upload admission wait quantiles must be finite and nonnegative")
                lines.extend([
                    "# HELP {} {} {}".format(metric_name, quantile, help_text),
                    "# TYPE {} gauge".format(metric_name),
                    "{} {}".format(metric_name, _number(value)),
                ])
            sample_count = admission.get("{}_sample_count".format(sample_prefix))
            if (
                isinstance(sample_count, bool)
                or not isinstance(sample_count, int)
                or sample_count < 0
            ):
                raise ValueError("upload admission wait sample counts must be nonnegative integers")
            sample_metric = (
                "video_workflow_upload_admission_{}_sample_count".format(
                    metric_prefix
                )
            )
            lines.extend([
                "# HELP {} Number of rows in the bounded recent wait sample.".format(
                    sample_metric
                ),
                "# TYPE {} gauge".format(sample_metric),
                "{} {}".format(sample_metric, sample_count),
            ])


    last_success = snapshot.get("last_success_timestamp_seconds")
    if (
            isinstance(last_success, bool)
            or not isinstance(last_success, (int, float))
            or not math.isfinite(float(last_success))
            or last_success <= 0):
        raise ValueError("last successful observation timestamp is required")
    lines.extend([
        "# HELP video_workflow_outbox_telemetry_last_success_timestamp_seconds Unix timestamp of the last successful PostgreSQL observation.",
        "# TYPE video_workflow_outbox_telemetry_last_success_timestamp_seconds gauge",
        "video_workflow_outbox_telemetry_last_success_timestamp_seconds {}".format(
            _number(last_success)
        ),
    ])

    thresholds = thresholds or {}
    seconds = thresholds.get("seconds", {})
    totals = thresholds.get("totals", {})
    if seconds:
        lines.extend([
            "# HELP video_workflow_outbox_alert_threshold_seconds Operator-configured threshold sourced from an accepted baseline.",
            "# TYPE video_workflow_outbox_alert_threshold_seconds gauge",
        ])
        for signal in ("oldest_pending_age", "telemetry_stale_after"):
            if signal in seconds:
                value = seconds[signal]
                if not math.isfinite(float(value)) or float(value) <= 0:
                    raise ValueError("seconds thresholds must be positive and finite")
                lines.append(
                    'video_workflow_outbox_alert_threshold_seconds{{signal="{0}"}} {1}'.format(
                        signal, _number(value)
                    )
                )
    if totals:
        lines.extend([
            "# HELP video_workflow_outbox_alert_threshold_total Operator-configured count threshold sourced from an accepted baseline.",
            "# TYPE video_workflow_outbox_alert_threshold_total gauge",
        ])
        for signal in ("lease_loss", "relay_retries"):
            if signal in totals:
                value = totals[signal]
                if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                    raise ValueError("count thresholds must be positive integers")
                lines.append(
                    'video_workflow_outbox_alert_threshold_total{{signal="{0}"}} {1}'.format(
                        signal, value
                    )
                )
    return "\n".join(lines) + "\n"


def create_metrics_handler(repository, thresholds=None, query_timeout_ms=2000):
    """Create a handler bound to one repository; DB failures return no metrics."""
    if repository is None:
        raise ValueError("repository is required")
    if (
            isinstance(query_timeout_ms, bool)
            or not isinstance(query_timeout_ms, int)
            or not 1 <= query_timeout_ms <= 30000):
        raise ValueError("query_timeout_ms must be between 1 and 30000")

    class MetricsHandler(BaseHTTPRequestHandler):
        server_version = "VideoServiceWorkflowMetrics/1.0"
        sys_version = ""

        def log_message(self, _format, *_args):
            # Avoid access-log query strings and untrusted request text.
            return

        def _respond(self, status, body, content_type):
            encoded = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path not in ("/metrics", "/healthz"):
                self._respond(404, "not found\n", "text/plain; charset=utf-8")
                return
            try:
                snapshot = repository.get_outbox_telemetry(
                    statement_timeout_ms=query_timeout_ms
                )
                admission_snapshot = None
                if path == "/metrics":
                    admission_getter = getattr(
                        repository, "get_upload_admission_telemetry", None
                    )
                    if admission_getter is not None:
                        admission_snapshot = admission_getter(
                            statement_timeout_ms=query_timeout_ms
                        )
                body = (
                    "ok\n" if path == "/healthz"
                    else render_prometheus_metrics(
                        snapshot, thresholds, admission_snapshot
                    )
                )
            except Exception:
                logger.warning("workflow_outbox_metrics_observation_failed")
                self._respond(
                    503,
                    "telemetry unavailable\n",
                    "text/plain; charset=utf-8",
                )
                return
            content_type = (
                "text/plain; charset=utf-8" if path == "/healthz"
                else "text/plain; version=0.0.4; charset=utf-8"
            )
            self._respond(200, body, content_type)

    return MetricsHandler


class _BoundedThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 8
    allow_reuse_address = True

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(5.0)
        return request, address


def create_metrics_server(
        repository, host="127.0.0.1", port=9108, thresholds=None,
        query_timeout_ms=2000, allow_remote=False):
    """Build the private scrape server; non-loopback binds require explicit opt-in."""
    if not isinstance(host, str) or not host.strip():
        raise ValueError("host is required")
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise ValueError("port must be between 0 and 65535")
    normalized_host = host.strip()
    is_loopback = normalized_host.lower() == "localhost"
    try:
        is_loopback = is_loopback or ipaddress.ip_address(normalized_host).is_loopback
    except ValueError:
        pass
    if not is_loopback and not allow_remote:
        raise ValueError(
            "non-loopback metrics binding requires WORKFLOW_OUTBOX_METRICS_ALLOW_REMOTE=true"
        )
    handler = create_metrics_handler(
        repository, thresholds=thresholds, query_timeout_ms=query_timeout_ms
    )
    return _BoundedThreadingHTTPServer((normalized_host, port), handler)


def serve_metrics(
        repository, host="127.0.0.1", port=9108, thresholds=None,
        query_timeout_ms=2000, allow_remote=False):
    server = create_metrics_server(
        repository,
        host=host,
        port=port,
        thresholds=thresholds,
        query_timeout_ms=query_timeout_ms,
        allow_remote=allow_remote,
    )
    logger.info(
        "workflow_outbox_metrics_server_started",
        extra={"host": host, "port": port},
    )
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
