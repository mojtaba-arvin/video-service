"""Operator CLI for inspecting and explicitly fencing upload-admission host epochs.

A missed heartbeat or expired lease is not proof that a remote host is dead.
Use `fence-worker` only after independently verifying host termination and
providing an auditable operator identity, reason, and evidence reference.
"""

import argparse
import json

from video_streaming.workflows.service import get_workflow_repository


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    state = commands.add_parser(
        "fence-state",
        help="inspect a worker's fence epoch and last-heartbeat observations",
    )
    state.add_argument("--worker-id", required=True)
    state.add_argument("--limit", type=int, default=100)

    fence = commands.add_parser(
        "fence-worker",
        help="append an audited fence for one exact worker boot epoch",
    )
    fence.add_argument("--worker-id", required=True)
    fence.add_argument("--boot-id", required=True)
    fence.add_argument("--expected-fence-epoch", type=int, required=True)
    fence.add_argument("--operator-id", required=True)
    fence.add_argument("--reason", required=True)
    fence.add_argument("--evidence-ref", required=True)
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    repository = get_workflow_repository()
    try:
        if args.command == "fence-state":
            output = repository.get_upload_admission_worker_fence_state(
                args.worker_id,
                limit=args.limit,
            )
        else:
            output = repository.fence_upload_admission_worker(
                worker_id=args.worker_id,
                boot_id=args.boot_id,
                operator_id=args.operator_id,
                reason=args.reason,
                evidence_ref=args.evidence_ref,
                expected_fence_epoch=args.expected_fence_epoch,
            )
        print(json.dumps(output, sort_keys=True, indent=2))
        return 0
    finally:
        repository.close()


if __name__ == "__main__":
    raise SystemExit(main())
