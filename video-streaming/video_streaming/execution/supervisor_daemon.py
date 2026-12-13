"""Standalone per-host cgroup supervisor process.

Run one instance on each worker host. The process must share that host's
delegated cgroup-v2 root and stable ATTEMPT_CGROUP_V2_WORKER_ID with its worker.
"""

import argparse
import json
import logging
import os
import time

from video_streaming import settings
from video_streaming.execution.supervisor import reconcile_orphaned_attempt_cgroups
from video_streaming.workflows.service import get_workflow_repository


logger = logging.getLogger(__name__)


def run_once(limit=100):
    """Run one bounded local-host scan without exposing secret configuration."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    if not settings.ATTEMPT_CGROUP_V2_ENABLED:
        return {
            "status": "disabled",
            "scanned": 0,
            "receipts": 0,
            "failed": 0,
        }
    try:
        repository = get_workflow_repository(required=True)
        result = reconcile_orphaned_attempt_cgroups(
            repository,
            settings.ATTEMPT_CGROUP_V2_ROOT,
            os.environ.get("ATTEMPT_TERMINATION_RECEIPT_KEY_ID"),
            os.environ.get("ATTEMPT_TERMINATION_RECEIPT_PRIVATE_KEY_B64"),
            os.environ.get("ATTEMPT_TERMINATION_RECEIPT_PUBLIC_KEYS_JSON"),
            worker_id=settings.ATTEMPT_CGROUP_V2_WORKER_ID,
            limit=limit,
            cleanup_timeout_seconds=(
                settings.ATTEMPT_CGROUP_V2_CLEANUP_TIMEOUT_SECONDS
            ),
        )
        if result.get("status") == "disabled":
            result["status"] = "credentials_unavailable"
        return result
    except Exception as exc:
        # Keep database and environment diagnostics out of supervisor output.
        return {
            "status": "unavailable",
            "scanned": 0,
            "receipts": 0,
            "failed": 1,
            "error_code": type(exc).__name__,
        }


def run_forever(interval_seconds=15, limit=100):
    """Run continuously on this host; never scan reservations owned by peers."""
    if (
            isinstance(interval_seconds, bool)
            or not isinstance(interval_seconds, int)
            or not 1 <= interval_seconds <= 300):
        raise ValueError("interval_seconds must be between 1 and 300")
    if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= 500):
        raise ValueError("limit must be between 1 and 500")
    if not settings.ATTEMPT_CGROUP_V2_ENABLED:
        logger.info("cgroup supervisor disabled")
        return
    while True:
        try:
            result = run_once(limit=limit)
            logger.info(
                "cgroup supervisor status=%s scanned=%s receipts=%s failed=%s",
                result.get("status"),
                result.get("scanned", 0),
                result.get("receipts", 0),
                result.get("failed", 0),
            )
        except Exception as exc:
            # Do not log provider/DB exception messages or environment values.
            logger.error(
                "cgroup supervisor iteration failed (%s)",
                type(exc).__name__,
            )
        time.sleep(interval_seconds)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Per-host video-service Attempt cgroup supervisor"
    )
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval-seconds", type=int, default=15)
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)

    if args.once:
        result = run_once(limit=args.limit)
        print(json.dumps(result, sort_keys=True))
        return 0 if (
            result.get("status") == "disabled"
            or (
                result.get("status") == "reconciled"
                and int(result.get("failed", 0) or 0) == 0
            )
        ) else 2
    run_forever(
        interval_seconds=args.interval_seconds,
        limit=args.limit,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
