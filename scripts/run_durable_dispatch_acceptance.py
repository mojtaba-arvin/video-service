"""Run the required AWS-free durable-dispatch integration matrix.

This runner is intentionally strict: absent suites, zero tests, skipped tests,
discovery errors, migration errors, or test failures produce a failed run and a
redacted evidence manifest. It never enables the durable-dispatch setting in
the environment; individual integration tests may patch it only in-process.
"""
import json
import os
import re
import subprocess
import sys
import traceback
import unittest
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path("/workspace")
EVIDENCE = Path("/evidence")
TESTS = ROOT / "video-streaming" / "tests"

SUITES = (
    ("postgres_repository", "test_workflow_repository.py", 1),
    ("outbox_repository_and_lease_fencing", "test_workflow_outbox.py", 1),
    ("relay_and_cancellation", "test_workflow_relay.py", 1),
    ("operator_admin_and_replay", "test_workflow_outbox_admin.py", 1),
    ("outbox_metrics_exporter", "test_workflow_outbox_metrics.py", 1),
    ("real_redis_celery", "test_workflow_redis_celery.py", 12),
    ("durable_celery_task_contracts", "test_workflow_tasks.py", 1),
    ("real_worker_process_recovery", "test_workflow_worker_process_recovery.py", 1),
    ("postgres_migration_guards", "test_migration_downgrade_postgres.py", 1),
)


def run_command(name, argv, env, results):
    log_path = EVIDENCE / (name + ".log")
    with log_path.open("w", encoding="utf-8") as log:
        completed = subprocess.run(
            argv,
            cwd=str(ROOT),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
    results.append({
        "name": name,
        "command": argv,
        "exit_code": completed.returncode,
        "log": log_path.name,
    })
    if completed.returncode:
        raise RuntimeError("{} failed with exit code {}".format(name, completed.returncode))


def run_suite(name, pattern, minimum, results):
    loader = unittest.TestLoader()
    suite = loader.discover(str(TESTS), pattern=pattern)
    if loader.errors:
        raise RuntimeError(
            "{} discovery failed: {}".format(name, " | ".join(loader.errors))
        )
    discovered = suite.countTestCases()
    if discovered < minimum:
        raise RuntimeError(
            "{} discovered {} tests; at least {} are required".format(
                name, discovered, minimum
            )
        )

    argv = [
        sys.executable,
        "-m",
        "unittest",
        "discover",
        "-s",
        str(TESTS),
        "-p",
        pattern,
        "-v",
    ]
    log_path = EVIDENCE / (name + ".log")
    print(
        "START {}: discovered={} pattern={}".format(name, discovered, pattern),
        flush=True,
    )
    timed_out = False
    try:
        with log_path.open("w", encoding="utf-8") as log:
            completed = subprocess.run(
                argv,
                cwd=str(ROOT),
                env=os.environ.copy(),
                stdout=log,
                stderr=subprocess.STDOUT,
                check=False,
                timeout=240,
            )
        exit_code = completed.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        exit_code = 124

    output = log_path.read_text(encoding="utf-8", errors="replace")
    ran_match = re.search(r"Ran (\d+) tests? in ", output)
    executed = int(ran_match.group(1)) if ran_match else 0
    skipped_match = re.search(r"skipped=(\d+)", output)
    skipped = int(skipped_match.group(1)) if skipped_match else 0
    failures_match = re.search(r"failures=(\d+)", output)
    failures = int(failures_match.group(1)) if failures_match else 0
    errors_match = re.search(r"errors=(\d+)", output)
    errors = int(errors_match.group(1)) if errors_match else 0

    passed = (
        not timed_out
        and exit_code == 0
        and executed == discovered
        and skipped == 0
        and failures == 0
        and errors == 0
    )
    item = {
        "name": name,
        "pattern": pattern,
        "discovered": discovered,
        "executed": executed,
        "skipped": skipped,
        "failures": failures,
        "errors": errors,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "timeout_seconds": 240,
        "log": log_path.name,
        "result": "passed" if passed else "failed",
    }
    results.append(item)
    print(
        "{} {}: discovered={} executed={} skipped={} failures={} errors={} "
        "exit_code={} timed_out={}".format(
            "PASS" if passed else "FAIL",
            name,
            discovered,
            executed,
            skipped,
            failures,
            errors,
            exit_code,
            timed_out,
        ),
        flush=True,
    )
    if not passed:
        raise RuntimeError(
            "{} did not execute every discovered test without skips/failures".format(name)
        )


def run_expected_failure(name, argv, env, expected_text, results):
    log_path = EVIDENCE / (name + ".log")
    with log_path.open("w", encoding="utf-8") as log:
        completed = subprocess.run(
            argv,
            cwd=str(ROOT),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=120,
        )
    output = log_path.read_text(encoding="utf-8", errors="replace")
    results.append({
        "name": name,
        "command": argv,
        "exit_code": completed.returncode,
        "expected_failure": True,
        "expected_output": expected_text,
        "log": log_path.name,
    })
    if completed.returncode == 0 or expected_text not in output:
        raise RuntimeError(
            "{} did not fail for the expected safety guard; exit_code={}".format(
                name, completed.returncode
            )
        )


def cancelled_history_rollback_guard(env, results, database_url):
    """Prove schema rollback refuses to erase a real CANCELLED outbox history."""
    from uuid import uuid4

    from video_streaming.workflows.repository import (
        JobRecord,
        OutboxRecord,
        WorkflowEventRecord,
        WorkflowRepository,
    )

    repository = WorkflowRepository(database_url)
    job_id = str(uuid4())
    plan = {
        "schema_version": 1,
        "workflow_name": "video.vod",
        "workflow_version": "1",
        "job_id": job_id,
        "nodes": [{
            "node_id": "root",
            "operation": "video.input.check",
            "stage_key": "root",
            "depends_on": [],
            "parameters": {},
            "retry_policy": {
                "max_attempts": 3,
                "backoff": "exponential",
                "initial_delay_seconds": 0,
                "max_delay_seconds": 1,
            },
            "resource_profile": "control",
        }],
    }
    repository.create_job(
        job_id=job_id,
        idempotency_key="migration-guard-" + job_id,
        request_hash="f" * 64,
        execution_plan=plan,
        execution_backend="durable_vod_v1",
        enqueue_dispatch=True,
    )
    with repository._session() as session:
        outbox_id = session.query(OutboxRecord.id).filter_by(
            job_id=job_id
        ).scalar()
    claimed = repository.claim_outbox_batch(
        owner="migration-rollback-guard",
        lease_ttl_seconds=30,
        limit=1,
    )
    claim = next(
        (item for item in claimed if item["id"] == outbox_id),
        None,
    )
    if claim is None:
        repository.close()
        raise RuntimeError("migration guard could not claim its synthetic outbox row")

    with repository._session.begin() as session:
        session.get(JobRecord, job_id).state = "CANCELLED"
    outcome = repository.cancel_outbox_if_job_cancelled(
        outbox_id, claim["lease_token"]
    )
    if outcome != "CANCELLED":
        repository.close()
        raise RuntimeError(
            "migration guard failed to persist CANCELLED state: {!r}".format(
                outcome
            )
        )
    before = repository.get_outbox_snapshot(outbox_id)
    plan_before = repository.get_execution_plan(job_id)
    fingerprint_before = plan_before["fingerprint"]
    repository.close()

    run_expected_failure(
        "migration-history-downgrade-refused",
        ["alembic", "-c", "video-streaming/alembic.ini", "downgrade", "-1"],
        env,
        "Refusing to remove CANCELLED outbox state while cancellation history exists",
        results,
    )
    run_command(
        "migration-history-forward-upgrade",
        ["alembic", "-c", "video-streaming/alembic.ini", "upgrade", "head"],
        env,
        results,
    )

    repository = WorkflowRepository(database_url)
    try:
        after = repository.get_outbox_snapshot(outbox_id)
        plan_after = repository.get_execution_plan(job_id)
        with repository._session() as session:
            job = session.get(JobRecord, job_id)
            event = session.query(WorkflowEventRecord).filter_by(
                job_id=job_id,
                event_type="OUTBOX_CANCELLED_BEFORE_DISPATCH",
            ).one_or_none()
        if (
            before["state"] != "CANCELLED"
            or after["state"] != "CANCELLED"
            or after["plan_fingerprint"] != before["plan_fingerprint"]
            or plan_after["fingerprint"] != fingerprint_before
            or job is None
            or job.state != "CANCELLED"
            or event is None
        ):
            raise RuntimeError(
                "rollback/forward rehearsal changed durable cancellation history or identity"
            )
        results.append({
            "name": "migration_history_rollback_forward_preservation",
            "result": "passed",
            "outbox_id": outbox_id,
            "job_id": job_id,
            "plan_fingerprint": fingerprint_before,
            "outbox_state_before": before["state"],
            "outbox_state_after": after["state"],
            "cancellation_event_preserved": True,
        })
    finally:
        repository.close()


def migration_rehearsal(env, results):
    run_command(
        "migrations-upgrade-head",
        ["alembic", "-c", "video-streaming/alembic.ini", "upgrade", "head"],
        env,
        results,
    )
    run_command(
        "migrations-current",
        ["alembic", "-c", "video-streaming/alembic.ini", "current"],
        env,
        results,
    )

    import psycopg2
    from psycopg2 import sql
    from sqlalchemy.engine import make_url

    database_url = make_url(env["WORKFLOW_DATABASE_URL"])
    rehearsal_database = "workflow_migration_rehearsal"
    connection = psycopg2.connect(
        host=database_url.host,
        port=database_url.port,
        dbname="postgres",
        user=database_url.username,
        password=database_url.password,
    )
    connection.autocommit = True
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s",
                (rehearsal_database,),
            )
            if cursor.fetchone():
                raise RuntimeError(
                    "migration rehearsal database unexpectedly exists"
                )
            cursor.execute(
                sql.SQL("CREATE DATABASE {}").format(
                    sql.Identifier(rehearsal_database)
                )
            )
    finally:
        connection.close()

    rehearsal_env = env.copy()
    rehearsal_env["WORKFLOW_DATABASE_URL"] = database_url.set(
        database=rehearsal_database
    ).render_as_string(hide_password=False)
    run_command(
        "migration-rehearsal-upgrade-head",
        ["alembic", "-c", "video-streaming/alembic.ini", "upgrade", "head"],
        rehearsal_env,
        results,
    )
    run_command(
        "migration-rehearsal-downgrade-base",
        ["alembic", "-c", "video-streaming/alembic.ini", "downgrade", "base"],
        rehearsal_env,
        results,
    )

    connection = psycopg2.connect(
        host=database_url.host,
        port=database_url.port,
        dbname=rehearsal_database,
        user=database_url.username,
        password=database_url.password,
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT to_regclass('public.workflow_jobs'), "
                "to_regclass('public.workflow_outbox')"
            )
            remaining = cursor.fetchone()
            if any(remaining):
                raise RuntimeError(
                    "migration downgrade left durable workflow tables: {!r}".format(
                        remaining
                    )
                )
    finally:
        connection.close()

    run_command(
        "migration-rehearsal-forward-upgrade",
        ["alembic", "-c", "video-streaming/alembic.ini", "upgrade", "head"],
        rehearsal_env,
        results,
    )
    cancelled_history_rollback_guard(
        rehearsal_env, results, rehearsal_env["WORKFLOW_DATABASE_URL"]
    )
    connection = psycopg2.connect(
        host=database_url.host,
        port=database_url.port,
        dbname=rehearsal_database,
        user=database_url.username,
        password=database_url.password,
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT version_num FROM alembic_version")
            revisions = [row[0] for row in cursor.fetchall()]
            if revisions != ["0016_outbox_cancelled_state"]:
                raise RuntimeError(
                    "forward migration did not reach expected head: {!r}".format(
                        revisions
                    )
                )
    finally:
        connection.close()


def main():
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    results = []
    failures = []
    gate = env.get("WORKFLOW_DURABLE_DISPATCH_ENABLED")
    manifest = {
        "classification": "AWS_FREE_EPHEMERAL_INTEGRATION_NOT_STAGING",
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "repository": env.get("GITHUB_REPOSITORY", "local"),
        "source_sha": env.get("DURABLE_SOURCE_SHA", "unknown"),
        "checkout_sha": env.get("DURABLE_CHECKOUT_SHA", "unknown"),
        "pull_request_head_sha": env.get("DURABLE_PR_HEAD_SHA") or None,
        "run_id": env.get("DURABLE_RUN_ID", "local"),
        "run_attempt": env.get("DURABLE_RUN_ATTEMPT", "1"),
        "runtime": {
            "python": sys.version,
            "postgres_image_id": env.get("DURABLE_POSTGRES_IMAGE_ID", "unknown"),
            "postgres_image_digest": env.get("DURABLE_POSTGRES_IMAGE_DIGEST", "unknown"),
            "redis_image_id": env.get("DURABLE_REDIS_IMAGE_ID", "unknown"),
            "redis_image_digest": env.get("DURABLE_REDIS_IMAGE_DIGEST", "unknown"),
            "acceptance_image_id": env.get("DURABLE_ACCEPTANCE_IMAGE_ID", "unknown"),
        },
        "feature_gate_environment": gate,
        "aws_account_required": False,
        "aws_credentials_used": False,
        "test_suites": results,
        "commands": [],
        "not_proven": [
            "deployed staging or production topology",
            "AWS IAM, STS, KMS, S3, or cloud workload identity",
            "external operator approval or sign-off",
            "production readiness",
            "exactly-once delivery",
        ],
    }

    try:
        if gate != "false":
            raise RuntimeError(
                "WORKFLOW_DURABLE_DISPATCH_ENABLED must remain the literal string false"
            )
        required = (
            "WORKFLOW_DATABASE_URL",
            "WORKFLOW_TEST_BROKER_URL",
            "WORKFLOW_TEST_RESULT_BACKEND",
        )
        missing = [key for key in required if not env.get(key)]
        if missing:
            raise RuntimeError("missing required integration environment: " + ", ".join(missing))

        migration_rehearsal(env, results)
        for name, pattern, minimum in SUITES:
            run_suite(name, pattern, minimum, results)

    except Exception as exc:
        failures.append("{}: {}".format(type(exc).__name__, str(exc)))
        failures.append(traceback.format_exc())

    manifest["result"] = "passed" if not failures else "failed"
    manifest["failures"] = failures
    manifest["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    manifest["test_suites"] = results
    manifest["commands"] = results
    manifest_path = EVIDENCE / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "result": manifest["result"],
        "source_sha": manifest["source_sha"],
        "suites": len(results),
        "failed_suites": sum(
            1
            for item in results
            if item.get("result") == "failed"
            or (
                item.get("exit_code", 0)
                and not item.get("expected_failure", False)
            )
        ),
        "evidence": str(manifest_path),
    }, sort_keys=True))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
