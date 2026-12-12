"""Private, dependency-free Prometheus exporter for durable workflow outbox state."""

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


def render_prometheus_metrics(snapshot, thresholds=None):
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
        server_version = "VideoServiceOutboxMetrics/1.0"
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
                body = (
                    "ok\n" if path == "/healthz"
                    else render_prometheus_metrics(snapshot, thresholds)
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
