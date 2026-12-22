# actionlint compatibility for GitHub Actions concurrency queues

GitHub Actions supports workflow-level `concurrency.queue` with `single` and `max`. Keep the Bootstrap pending-work workflows' `queue: single` semantics: removing the key changes the queue contract.

The released actionlint versions used by current adopters may still report this exact false positive:

```text
unexpected key "queue" for "concurrency" section. expected one of "cancel-in-progress", "group"
```

Use the Bootstrap compatibility wrapper instead of a broad `-ignore`:

```sh
python scripts/github-repository-bootstrap/actionlint_compat.py
```

The wrapper runs actionlint with its normal checks enabled and accepts only a `syntax-check` diagnostic that simultaneously matches the exact message, one of these two managed files, and a source snippet containing `queue: single`:

- `.github/workflows/pending-actions.yml`
- `.github/workflows/pending-actions-manual.yml`

ShellCheck, expression validation, permissions, action references, every other syntax diagnostic, and findings in every other workflow remain errors. Malformed output or an unexpected actionlint exit status also fails closed. Do not disable ShellCheck or use a global regular-expression ignore.

When actionlint learns this documented GitHub key, the false-positive diagnostic disappears and the wrapper passes without suppressing anything. Keep the queue fields and their regression tests; remove the compatibility wrapper only after the supported actionlint version is pinned and verified across the adopter fleet.


## Completion-driven merge-gate scheduling

Use `workflow_run` completion events instead of occupying a runner while polling for required CI workflows. A completion event is only a wake-up signal: resolve the exact open PR and require every applicable run to match its PR number, head SHA, base SHA, and expected event. If another required workflow is missing or pending, exit promptly; its own completion triggers a new evaluation. Failed, cancelled, skipped, or missing checks are never success.

The canonical merge procedure owns final admission, exact-head/base revalidation, dependency closure, idempotency, serialization, and the actual squash merge. A unique `github.run_id` identifies one workflow run but does not serialize different workflow-run events for the same PR. Do not rely on it as a cross-run lock. Confirm supported concurrency contexts with current GitHub documentation and actionlint; test a real `workflow_run` event after the workflow reaches the default branch.

A post-merge guard must understand the successful authorized-merge `workflow_run`: resolve the merged PR by exact head branch and SHA, verify the merge commit and its ancestry on the default branch, and fail closed on stale or unmatched events. Cover out-of-order/duplicate completions, pending/missing/failed/skipped checks, docs-only/code PRs, stale head/base, already-merged idempotency, and exact post-merge correlation.

A PR check passing does not prove the merge-gate workflow can start. Keep the related Issue open until a fresh post-merge `workflow_run` creates its expected job and reaches the intended terminal conclusion. Diagnose `startup_failure` separately from runner queue starvation; do not encode an unverified root-cause hypothesis as a general template rule.
