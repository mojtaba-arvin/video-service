"""Run the required AWS-free durable-dispatch integration matrix.

Discovery and test execution are supervised in a bounded child process. The
runner separates migration commands from test-suite results and writes a
redacted evidence manifest even when a command times out or discovery hangs.
It never enables durable dispatch; the feature gate must remain literal false.
"""
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import traceback
import unittest
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path("/workspace")
EVIDENCE = Path("/evidence")
TESTS = ROOT / "video-streaming" / "tests"
MAX_LOG_BYTES = 2 * 1024 * 1024
COMMAND_TIMEOUT_SECONDS = 180
SUITE_TIMEOUT_SECONDS = 240

SUITES = (
    ("postgres_repository", "test_workflow_repository.py", 1, ()),
    (
        "outbox_repository_and_lease_fencing",
        "test_workflow_outbox.py",
        1,
        ("test_two_independent_relays_claim_disjoint_rows_concurrently",),
    ),
    ("relay_and_cancellation", "test_workflow_relay.py", 1, ()),
    ("operator_admin_and_replay", "test_workflow_outbox_admin.py", 1, ()),
    ("outbox_metrics_exporter", "test_workflow_outbox_metrics.py", 1, ()),
    ("real_redis_celery", "test_workflow_redis_celery.py", 12, ()),
    ("durable_celery_task_contracts", "test_workflow_tasks.py", 1, ()),
    (
        "real_worker_process_recovery",
        "test_workflow_worker_process_recovery.py",
        3,
        (
            "test_worker_kill_during_ffmpeg_recovers_after_restart",
            "test_worker_crash_after_callback_acceptance_retries_same_delivery_key",
        ),
    ),
    ("postgres_migration_guards", "test_migration_downgrade_postgres.py", 1, ()),
)


SMOKE_SUITES = (
    (
        "real_redis_celery_smoke",
        "test_workflow_redis_celery_smoke.py",
        3,
        (
            "test_relay_process_crash_after_real_broker_acceptance_republishes_same_task_id",
            "test_broker_connection_outage_retries_then_recovers_to_real_redis",
            "test_redelivery_recovers_an_expired_attempt_after_worker_loss",
        ),
    ),
    (
        "real_worker_process_recovery",
        "test_workflow_worker_process_recovery.py",
        3,
        (
            "test_worker_kill_during_ffmpeg_recovers_after_restart",
            "test_worker_crash_after_callback_acceptance_retries_same_delivery_key",
        ),
    ),
)


def _terminate_process_group(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=5)


def _run_bounded_process(argv, env, log_path, timeout_seconds):
    """Run a command in its own process group and retain at most 2 MiB of logs."""
    log_path = Path(log_path)
    written = 0
    truncated = False
    timed_out = False
    process = subprocess.Popen(
        argv,
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        shell=False,
        start_new_session=True,
    )

    def drain_output():
        nonlocal written, truncated
        with log_path.open("wb") as log:
            while True:
                chunk = process.stdout.read(65536)
                if not chunk:
                    break
                remaining = MAX_LOG_BYTES - written
                if remaining > 0:
                    retained = chunk[:remaining]
                    log.write(retained)
                    written += len(retained)
                if len(chunk) > max(remaining, 0):
                    truncated = True
            if truncated:
                log.write(b"\n[diagnostic output truncated at 2097152 bytes]\n")
            log.flush()

    reader = threading.Thread(target=drain_output, name="acceptance-log-drain", daemon=True)
    reader.start()
    try:
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        _terminate_process_group(process)
    reader.join(timeout=10)
    if reader.is_alive():
        _terminate_process_group(process)
        reader.join(timeout=5)
    if reader.is_alive():
        truncated = True
    return {
        "exit_code": 124 if timed_out else process.returncode,
        "timed_out": timed_out,
        "log_truncated": truncated,
        "timeout_seconds": timeout_seconds,
    }


def run_command(name, argv, env, commands, timeout_seconds=COMMAND_TIMEOUT_SECONDS):
    log_path = EVIDENCE / (name + ".log")
    outcome = _run_bounded_process(argv, env, log_path, timeout_seconds)
    passed = not outcome["timed_out"] and outcome["exit_code"] == 0
    commands.append({
        "name": name,
        "command": argv,
        **outcome,
        "log": log_path.name,
        "result": "passed" if passed else "failed",
    })
    if not passed:
        raise RuntimeError(
            "{} failed or timed out (exit_code={}, timeout={})".format(
                name, outcome["exit_code"], outcome["timed_out"]
            )
        )


def run_expected_failure(name, argv, env, expected_text, commands):
    log_path = EVIDENCE / (name + ".log")
    outcome = _run_bounded_process(argv, env, log_path, 120)
    output = log_path.read_text(encoding="utf-8", errors="replace")
    passed = (
        not outcome["timed_out"]
        and outcome["exit_code"] != 0
        and expected_text in output
    )
    commands.append({
        "name": name,
        "command": argv,
        **outcome,
        "expected_failure": True,
        "expected_output": expected_text,
        "log": log_path.name,
        "result": "passed" if passed else "failed",
    })
    if not passed:
        raise RuntimeError(
            "{} did not fail for the expected safety guard; exit_code={}".format(
                name, outcome["exit_code"]
            )
        )


class _TrackingTestResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.executed_test_ids = []

    def startTest(self, test):
        self.executed_test_ids.append(test.id())
        super().startTest(test)


def _run_suite_child(pattern, result_path):
    """Child entry point: test discovery and imports are covered by parent timeout."""
    loader = unittest.TestLoader()
    try:
        suite = loader.discover(str(TESTS), pattern=pattern)
        discovery_errors = list(loader.errors)
        discovered = suite.countTestCases()
        runner = unittest.TextTestRunner(
            verbosity=2,
            resultclass=_TrackingTestResult,
        )
        result = runner.run(suite)
        payload = {
            "discovered": discovered,
            "executed": result.testsRun,
            "executed_test_ids": result.executed_test_ids,
            "skipped": len(result.skipped),
            "failures": len(result.failures),
            "errors": len(result.errors),
            "discovery_errors": discovery_errors,
        }
        passed = (
            not discovery_errors
            and discovered > 0
            and result.testsRun == discovered
            and not result.skipped
            and not result.failures
            and not result.errors
        )
    except BaseException as exc:
        payload = {
            "discovered": 0,
            "executed": 0,
            "executed_test_ids": [],
            "skipped": 0,
            "failures": 0,
            "errors": 1,
            "discovery_errors": [
                "{}: {}".format(type(exc).__name__, str(exc)[:500])
            ],
        }
        passed = False
    Path(result_path).write_text(
        json.dumps(payload, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return 0 if passed else 1


def run_suite(name, pattern, minimum, required_tests, env, suites):
    log_path = EVIDENCE / (name + ".log")
    result_path = EVIDENCE / (name + ".result.json")
    result_path.unlink(missing_ok=True)
    argv = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--suite-child",
        pattern,
        str(result_path),
    ]
    print(
        "START {}: pattern={} minimum={} timeout={}".format(
            name, pattern, minimum, SUITE_TIMEOUT_SECONDS
        ),
        flush=True,
    )
    outcome = _run_bounded_process(
        argv,
        env,
        log_path,
        SUITE_TIMEOUT_SECONDS,
    )
    payload = {}
    if result_path.exists():
        try:
            payload = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = {}
    executed_ids = payload.get("executed_test_ids", [])
    missing_required = [
        required
        for required in required_tests
        if not any(test_id.endswith("." + required) for test_id in executed_ids)
    ]
    discovered = int(payload.get("discovered", 0))
    executed = int(payload.get("executed", 0))
    skipped = int(payload.get("skipped", 0))
    failures = int(payload.get("failures", 0))
    errors = int(payload.get("errors", 0))
    discovery_errors = payload.get("discovery_errors", [])
    passed = (
        not outcome["timed_out"]
        and outcome["exit_code"] == 0
        and discovered >= minimum
        and executed == discovered
        and skipped == 0
        and failures == 0
        and errors == 0
        and not discovery_errors
        and not missing_required
    )
    suites.append({
        "name": name,
        "pattern": pattern,
        "minimum_required": minimum,
        "required_test_id_suffixes": list(required_tests),
        "missing_required_test_id_suffixes": missing_required,
        "discovered": discovered,
        "executed": executed,
        "executed_test_ids": executed_ids,
        "skipped": skipped,
        "failures": failures,
        "errors": errors,
        "discovery_errors": discovery_errors,
        **outcome,
        "log": log_path.name,
        "result": "passed" if passed else "failed",
    })
    result_path.unlink(missing_ok=True)
    print(
        "{} {}: discovered={} executed={} skipped={} failures={} errors={} "
        "required_missing={} exit_code={} timed_out={} log_truncated={}".format(
            "PASS" if passed else "FAIL",
            name,
            discovered,
            executed,
            skipped,
            failures,
            errors,
            len(missing_required),
            outcome["exit_code"],
            outcome["timed_out"],
            outcome["log_truncated"],
        ),
        flush=True,
    )
    if not passed:
        raise RuntimeError(
            "{} did not execute every required test without skips/failures".format(name)
        )


def cancelled_history_rollback_guard(env, commands, suites, database_url):
    """Prove schema rollback refuses to erase a real CANCELLED outbox history."""
    from uuid import uuid4

    from video_streaming.workflows import repository as workflow_repository

    JobRecord = workflow_repository.JobRecord
    OutboxRecord = workflow_repository.OutboxRecord
    WorkflowEventRecord = workflow_repository.WorkflowEventRecord
    WorkflowRepository = workflow_repository.WorkflowRepository
    cursor_record = getattr(
        workflow_repository, "WorkflowTenantDispatchCursorRecord", None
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
    with repository._session() as session:
        event_before = session.query(WorkflowEventRecord).filter_by(
            job_id=job_id,
            event_type="OUTBOX_CANCELLED_BEFORE_DISPATCH",
        ).one_or_none()
        if event_before is None:
            repository.close()
            raise RuntimeError("migration guard did not persist cancellation event")
        event_id_before = str(event_before.id)
        event_payload_before = json.loads(json.dumps(event_before.payload_json))
    # Capacity dispatch cursors are retained operational metadata guarded
    # by migration 0019. This isolated rollback assertion is specifically
    # proving the independent CANCELLED outbox-history guard, so remove only
    # the synthetic tenant cursor after its cancellation evidence is verified.
    if cursor_record is not None:
        # The cursor model is introduced with the capacity-reservation stack.
        # This acceptance runner also executes against develop before that
        # stack is integrated, where no cursor model/table exists yet.
        with repository._session.begin() as session:
            synthetic_job = session.get(JobRecord, job_id)
            tenant_id = (
                synthetic_job.owner_tenant_id if synthetic_job else None
            ) or "system"
            session.query(cursor_record).filter_by(
                tenant_id=tenant_id
            ).delete(synchronize_session=False)
    repository.close()

    run_expected_failure(
        "migration-history-downgrade-refused",
        ["alembic", "-c", "video-streaming/alembic.ini", "downgrade", "0015_asset_provenance"],
        env,
        "Refusing to remove CANCELLED outbox state while cancellation history exists",
        commands,
    )
    run_command(
        "migration-history-forward-upgrade",
        ["alembic", "-c", "video-streaming/alembic.ini", "upgrade", "head"],
        env,
        commands,
    )

    repository = WorkflowRepository(database_url)
    try:
        after = repository.get_outbox_snapshot(outbox_id)
        plan_after = repository.get_execution_plan(job_id)
        with repository._session() as session:
            job = session.get(JobRecord, job_id)
            event_after = session.query(WorkflowEventRecord).filter_by(
                job_id=job_id,
                event_type="OUTBOX_CANCELLED_BEFORE_DISPATCH",
            ).one_or_none()
        event_preserved = (
            event_after is not None
            and str(event_after.id) == event_id_before
            and event_after.payload_json == event_payload_before
        )
        if (
            before["state"] != "CANCELLED"
            or after["state"] != "CANCELLED"
            or after["plan_fingerprint"] != before["plan_fingerprint"]
            or plan_after["fingerprint"] != fingerprint_before
            or job is None
            or job.state != "CANCELLED"
            or not event_preserved
        ):
            raise RuntimeError(
                "rollback/forward rehearsal changed durable cancellation history or identity"
            )
        event_payload_digest = hashlib.sha256(
            json.dumps(event_payload_before, sort_keys=True).encode("utf-8")
        ).hexdigest()
        suites.append({
            "name": "migration_history_rollback_forward_preservation",
            "discovered": 1,
            "executed": 1,
            "skipped": 0,
            "failures": 0,
            "errors": 0,
            "result": "passed",
            "outbox_id": outbox_id,
            "job_id": job_id,
            "plan_fingerprint": fingerprint_before,
            "outbox_state_before": before["state"],
            "outbox_state_after": after["state"],
            "cancellation_event_id": event_id_before,
            "cancellation_event_payload_sha256": event_payload_digest,
            "cancellation_event_preserved": True,
        })
    finally:
        repository.close()


def migration_rehearsal(env, commands, suites):
    run_command(
        "migrations-upgrade-head",
        ["alembic", "-c", "video-streaming/alembic.ini", "upgrade", "head"],
        env,
        commands,
    )
    run_command(
        "migrations-current",
        ["alembic", "-c", "video-streaming/alembic.ini", "current"],
        env,
        commands,
    )

    import psycopg2
    from psycopg2 import sql
    from sqlalchemy.engine import make_url

    database_url = make_url(env["WORKFLOW_DATABASE_URL"])
    rehearsal_database = "workflow_migration_rehearsal"
    connection_options = "-c statement_timeout=15000 -c lock_timeout=5000"
    connection = psycopg2.connect(
        host=database_url.host,
        port=database_url.port,
        dbname="postgres",
        user=database_url.username,
        password=database_url.password,
        connect_timeout=5,
        options=connection_options,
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
        commands,
    )
    run_command(
        "migration-rehearsal-downgrade-base",
        ["alembic", "-c", "video-streaming/alembic.ini", "downgrade", "base"],
        rehearsal_env,
        commands,
    )

    connection = psycopg2.connect(
        host=database_url.host,
        port=database_url.port,
        dbname=rehearsal_database,
        user=database_url.username,
        password=database_url.password,
        connect_timeout=5,
        options=connection_options,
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
        commands,
    )
    cancelled_history_rollback_guard(
        rehearsal_env, commands, suites, rehearsal_env["WORKFLOW_DATABASE_URL"]
    )
    connection = psycopg2.connect(
        host=database_url.host,
        port=database_url.port,
        dbname=rehearsal_database,
        user=database_url.username,
        password=database_url.password,
        connect_timeout=5,
        options=connection_options,
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT version_num FROM alembic_version")
            revisions = [row[0] for row in cursor.fetchall()]
            from alembic.config import Config
            from alembic.script import ScriptDirectory

            expected_heads = set(
                ScriptDirectory.from_config(
                    Config("video-streaming/alembic.ini")
                ).get_heads()
            )
            if set(revisions) != expected_heads:
                raise RuntimeError(
                    "forward migration did not reach all current heads: "
                    "actual={!r}, expected={!r}".format(
                        revisions, sorted(expected_heads)
                    )
                )
    finally:
        connection.close()


def _write_failure_log(exc):
    message = "{}: {}".format(type(exc).__name__, str(exc))
    message = re.sub(
        r"(?i)(://[^:/\s]+:)[^@/\s]+@",
        r"\1[REDACTED]@",
        message,
    )
    log_path = EVIDENCE / "runner-failure.log"
    text = (message + "\n" + traceback.format_exc())[:MAX_LOG_BYTES]
    log_path.write_text(text, encoding="utf-8")


def main():
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    commands = []
    suites = []
    failures = []
    gate = env.get("WORKFLOW_DURABLE_DISPATCH_ENABLED")
    scope = env.get("DURABLE_ACCEPTANCE_SCOPE", "full")
    selected_suites = SMOKE_SUITES if scope == "compose-smoke" else SUITES
    manifest = {
        "classification": "AWS_FREE_EPHEMERAL_INTEGRATION_NOT_STAGING",
        "acceptance_scope": scope,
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
        "test_suites": suites,
        "commands": commands,
        "not_proven": [
            "deployed staging or production topology",
            "AWS IAM, STS, KMS, S3, or cloud workload identity",
            "external operator approval or sign-off",
            "production readiness",
            "exactly-once delivery",
        ],
    }

    try:
        if scope not in ("full", "compose-smoke"):
            raise RuntimeError("DURABLE_ACCEPTANCE_SCOPE must be full or compose-smoke")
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
            raise RuntimeError(
                "missing required integration environment: " + ", ".join(missing)
            )

        migration_rehearsal(env, commands, suites)
        for name, pattern, minimum, required_tests in selected_suites:
            run_suite(name, pattern, minimum, required_tests, env, suites)

    except Exception as exc:
        _write_failure_log(exc)
        failures.append({
            "type": type(exc).__name__,
            "message": str(exc)[:500],
            "log": "runner-failure.log",
        })

    manifest["result"] = "passed" if not failures else "failed"
    manifest["failures"] = failures
    manifest["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    manifest["test_suites"] = suites
    manifest["commands"] = commands
    manifest["failed_suites"] = sum(
        1 for item in suites if item.get("result") != "passed"
    )
    manifest["failed_commands"] = sum(
        1 for item in commands if item.get("result") != "passed"
    )
    manifest_path = EVIDENCE / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "result": manifest["result"],
        "source_sha": manifest["source_sha"],
        "suites": len(suites),
        "failed_suites": manifest["failed_suites"],
        "failed_commands": manifest["failed_commands"],
        "evidence": str(manifest_path),
    }, sort_keys=True))
    return 0 if not failures else 1


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--suite-child":
        sys.exit(_run_suite_child(sys.argv[2], sys.argv[3]))
    sys.exit(main())
