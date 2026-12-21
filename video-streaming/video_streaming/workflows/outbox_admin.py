"""Operator CLI for inspecting and replaying transactional workflow dispatch."""

import argparse
import json
import os
import socket

from video_streaming.workflows.service import get_workflow_repository


def _parser():
    from video_streaming import settings

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("stats", help="show bounded relay health counters")
    metrics = commands.add_parser(
        "metrics-server", help="serve private Prometheus workflow metrics"
    )
    metrics.add_argument(
        "--host",
        default=settings.env_config.get(
            "WORKFLOW_OUTBOX_METRICS_HOST", default="127.0.0.1", cast=str
        ),
    )
    metrics.add_argument(
        "--port",
        type=int,
        default=settings.env_config.get(
            "WORKFLOW_OUTBOX_METRICS_PORT", default=9108, cast=int
        ),
    )
    metrics.add_argument(
        "--query-timeout-ms",
        type=int,
        default=settings.env_config.get(
            "WORKFLOW_OUTBOX_METRICS_QUERY_TIMEOUT_MS", default=2000, cast=int
        ),
    )
    admission = commands.add_parser(
        "admission-stats",
        help="show durable upload admission outcomes grouped by tenant key",
    )
    admission.add_argument("--tenant-key")
    admission.add_argument("--limit", type=int, default=100)
    admission.add_argument("--query-timeout-ms", type=int, default=2000)
    dead = commands.add_parser("dead", help="list dead-lettered dispatch rows")
    dead.add_argument("--limit", type=int, default=100)
    inspect = commands.add_parser("inspect", help="inspect one outbox row")
    inspect.add_argument("outbox_id")
    replay = commands.add_parser("replay", help="audited replay of one dead row")
    replay.add_argument("outbox_id")
    replay.add_argument("--operator-id", required=True)
    replay.add_argument("--reason", required=True)
    relay = commands.add_parser("relay-once", help="publish one due outbox batch")
    relay.add_argument("--owner", default=socket.gethostname())
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    repository = get_workflow_repository()
    try:
        if args.command == "stats":
            output = repository.get_outbox_telemetry()
        elif args.command == "metrics-server":
            from video_streaming.workflows.outbox_metrics import (
                load_thresholds_from_env,
                serve_metrics,
            )
            from video_streaming import settings
            allow_remote = settings.env_config.get(
                "WORKFLOW_OUTBOX_METRICS_ALLOW_REMOTE",
                default=False,
                cast=bool,
            )
            serve_metrics(
                repository,
                host=args.host,
                port=args.port,
                thresholds=load_thresholds_from_env(settings.env_config),
                query_timeout_ms=args.query_timeout_ms,
                allow_remote=allow_remote,
            )
            return 0
        elif args.command == "admission-stats":
            output = repository.get_upload_admission_tenant_stats(
                tenant_key=args.tenant_key,
                limit=args.limit,
                statement_timeout_ms=args.query_timeout_ms,
            )
        elif args.command == "dead":
            output = repository.list_outbox("DEAD", args.limit)
        elif args.command == "inspect":
            output = repository.get_outbox_snapshot(args.outbox_id)
            if output is None:
                raise SystemExit("outbox row not found")
        elif args.command == "replay":
            replayed = repository.replay_dead_outbox(
                args.outbox_id,
                operator_id=args.operator_id,
                reason=args.reason,
            )
            if not replayed:
                raise SystemExit("outbox row is missing or not DEAD")
            output = repository.get_outbox_snapshot(args.outbox_id)
        else:
            # Manual relay has the same fail-closed gates as the scheduled task.
            # Never publish or acknowledge durable work while dispatch is off
            # or the complete production handler registry is unavailable.
            from video_streaming import settings
            if not settings.WORKFLOW_DURABLE_DISPATCH_ENABLED:
                raise SystemExit("durable workflow dispatch is disabled")
            from video_streaming.workflows.tasks import _build_executor
            _build_executor()

            from video_streaming.celery import celery_app
            from video_streaming.workflows.relay import WorkflowOutboxRelay

            relay = WorkflowOutboxRelay(
                repository=repository,
                publisher=celery_app,
                owner=args.owner,
                queue=os.environ.get("WORKFLOW_OUTBOX_QUEUE") or None,
                lease_ttl_seconds=int(os.environ.get(
                    "WORKFLOW_OUTBOX_LEASE_TTL_SECONDS", "30"
                )),
                batch_size=int(os.environ.get(
                    "WORKFLOW_OUTBOX_BATCH_SIZE", "25"
                )),
                max_attempts=int(os.environ.get(
                    "WORKFLOW_OUTBOX_MAX_ATTEMPTS", "20"
                )),
            )
            output = relay.run_once()
        print(json.dumps(output, sort_keys=True, indent=2))
        return 0
    finally:
        repository.close()


if __name__ == "__main__":
    raise SystemExit(main())
