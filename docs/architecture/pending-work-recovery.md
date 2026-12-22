# Pending Work Recovery and Auto-merge Lifecycle

**Status:** Accepted implementation decision

**Scope:** New template repositories, schema-v2 template updates, and first-time adoption of existing repositories

**Implementation:** `.github/workflows/pending-actions.yml`, `.github/workflows/pending-actions-manual.yml`, `scripts/github-repository-bootstrap/pending_actions.py`, `schemas/pending-actions-v2.schema.json`, and `scripts/github-repository-bootstrap/configure_auto_merge.py`

## 1. Problem and outcome

An agent may leave an Issue-linked branch or PR unfinished and later start the same task in another conversation. Bootstrap provides a compact, repository-local recovery index so the agent can resume known work instead of creating duplicate branches or PRs.

The index is stored in one dedicated, open GitHub Issue. It is not a task tracker, event ledger, or copy of the repository backlog. It contains only identifiers and refs needed to recognize and resume work already in progress.

## 2. Accepted storage decision

| Area | Decision |
|---|---|
| Storage | One open GitHub Issue in the destination repository |
| Reserved title | `chore: bootstrap pending-work state` |
| Reserved label | `bootstrap:state` |
| Body marker | `<!-- bootstrap-pending-work-state:v2 -->` |
| Body format | Marker followed by compact JSON; machine-managed only |
| Issue settings | Open, labeled, unassigned, no milestone or Project; no human task content |
| Writer | Destination-owned GitHub Actions workflow using its `GITHUB_TOKEN` |
| Agent access | Find by exact reserved label, then fetch the single Issue body through GitHub Connector |
| Connector write capability | GitHub Connector's Issue update operation can update the Issue body when the connected identity has Issues:write; the canonical agent contract remains read-only to prevent competing writers |
| External infrastructure | None |
| Missing/partial/stale state | Continue independent work; absence is never proof that no work exists |

The label is created idempotently by the workflow with a purple color and a description identifying it as machine-maintained state. The Issue is not assigned, placed in a milestone/Project, or used for comments or human discussion. Its body is exclusively owned by the snapshot generator.

## 3. Minimal snapshot contract

Schema v2 stores only:

- `schema_version`, repository identity, and generation time;
- per-collection coverage booleans for PRs, Issues, and branches;
- optional per-PR update time and a conflict indicator when branch-derived and closing-issue evidence disagree;
- per-Issue stable task identity (`OWNER/REPOSITORY#issue-N`), canonical claim branch (`work/issue-N-execution`), independent claim status (`claimed`, `unclaimed`, `ambiguous`, or `unknown`), activity status (`active`, `stale`, `orphaned`, or `unknown`), relationship status (`matched`, `ambiguous`, `unmatched`, or `unknown`), and the newest observed branch/PR activity time;
- each open PR's number, head branch, head SHA, linked Issue numbers, and update time;
- each tracked Issue's number, stable identity, canonical claim ref, claim/activity/relationship states, newest observed activity time, matching Issue-linked branch names/SHAs, and linked PR numbers.

It deliberately omits PR titles, URLs, base metadata, review decisions, check states, Auto-merge status, Issue titles/bodies/assignees, event payloads, workflow run IDs, and the default-branch SHA. Those fields are not required to avoid duplicate task execution. Ordinary unassigned backlog Issues without an Issue-linked branch or open PR are excluded.

The body is capped below GitHub's Issue body limit. If the compact index exceeds the configured safe size, publication fails and the previous body remains intact.

## 3A. Relationship and activity classification

A PR is associated with every Issue supported by either (a) GitHub's `closingIssuesReferences` or (b) the repository's canonical `issue-<number>-` branch token in its head branch. The snapshot keeps the union of those references. If the branch-derived Issue is not among the closing references, `link_conflict` is true; the agent must treat the PR as ambiguous and must not silently choose one Issue as the sole owner.

A branch-only association uses the same canonical branch token and records the branch's current head SHA. A PR head is also an execution artifact even when the PR body does not close the Issue. This prevents a valid issue-linked PR from disappearing from the recovery view merely because its body lacks a closing keyword.

Activity classification is deliberately conservative:

| Status | Meaning |
|---|---|
| `active` | At least one observed Issue-linked branch commit or open PR was updated within the last 14 days. |
| `stale` | An Issue-linked branch or open PR exists, all observed activity is older than 14 days, and all three collections were read completely. |
| `orphaned` | The Issue is closed while an Issue-linked branch or open PR still exists. This flags a lifecycle mismatch; it does not authorize cleanup. |
| `unknown` | Timestamps are missing/unparseable, the Issue is only assigned with no execution artifact, or any relevant collection is incomplete; absence cannot be inferred. |

The newest observed branch commit or PR update is stored as `last_activity_at`. Assignment alone never produces `active`. Claim ownership is a separate dimension: `claim_status=claimed` when an unambiguous branch/PR execution artifact exists, `unclaimed` when complete coverage finds none, `ambiguous` when multiple/conflicting work identities exist, and `unknown` when coverage is incomplete. Every tracked Issue stores `task_identity` and the deterministic `claim_branch`. Classification is evaluated against the snapshot's own timezone-aware `generated_at` value, not the runner's wall clock. Timezone-free or future activity timestamps produce `unknown` rather than a false active/stale classification. These labels are recovery hints, not authoritative GitHub workflow states.

The legacy `claimed` activity value remains schema-compatible for older v2 snapshots but is no longer emitted; new snapshots use `claim_status` for ownership. The `relationship_status` field is independent of activity status. `matched` means one unambiguous execution branch/PR identity is supported; `ambiguous` means conflicting PR/Issue evidence or multiple distinct execution branches/PRs are associated with the Issue; `unmatched` means the Issue is assigned but no execution artifact is observed; `unknown` means collection coverage is incomplete. An agent must never select one item arbitrarily from an `ambiguous` record or create another branch/PR for that Issue. It must inspect the exact recorded refs/PRs and resolve the relationship first. An `unknown` relationship is not evidence that no work exists. Stale work is never auto-closed, deleted, or overwritten. A human or agent must inspect current GitHub evidence before changing its disposition. The 14-day threshold is a classification threshold only, not a cleanup policy.

## 4. Idempotent publication and loop prevention

The workflow creates the reserved label if absent, then identifies the state Issue by its exact reserved title or v2 body marker in the bounded, updated-time-ordered open-Issue collection. It creates the Issue only when none exists. Multiple matches fail closed. A reserved title without the marker is repairable only when the exact reserved label is also present; otherwise the generator refuses to overwrite an unrelated Issue.

For an existing state Issue, the generator:
1. restores the reserved label if it was removed;
2. restores the reserved title and changes only the machine-owned Issue body;
3. reads the Issue back and verifies exact title, open state, label, and body.

It does not replace assignees, milestones, or unrelated metadata. It reopens the Issue only when the reserved marker or exact reserved title plus state label proves that the closed Issue is the machine-owned state record. The update is idempotent apart from the generation timestamp.

The workflow cannot loop on its own state Issue:
- state-Issue `closed`, `deleted`, `edited`, and `unlabeled` events are allowed through for recovery; routine state-Issue events remain excluded;
- its `issues` job condition excludes routine events whose Issue has `bootstrap:state`, while allowing only `closed`, `deleted`, `edited`, and `unlabeled` recovery actions;
- the initial Issue is created with the label in the same API request, so its `opened` event is excluded;
- if someone removes the label, the resulting `unlabeled` event causes one repair run that restores it; the subsequent `labeled` event is excluded;
- `issue_comment` is not a workflow trigger;
- GitHub does not start new workflow runs for events created using the workflow's own `GITHUB_TOKEN`, except the documented dispatch exceptions, which this workflow does not use.

Connector edits to the state Issue can trigger one repair run for the `edited` action. Agents must not edit the body; the workflow remains the canonical writer and restores its reserved title/body on the next qualifying refresh.

## 5. Refresh events and consistency

The event workflow explicitly allows state-Issue `closed`, `deleted`, `edited`, and `unlabeled` events through the refresh condition. Routine events on the labeled state Issue remain excluded. Workflow-originated Issue writes use `GITHUB_TOKEN` and do not recursively trigger another workflow run. A deleted state Issue is absent from the Issue query, so the next refresh creates a replacement. A closed state Issue is queried explicitly and reopened only when its reserved marker or exact reserved title plus state label establishes its identity; its title, label, body, open state, and exact read-back are then verified. A malformed reserved Issue is repaired only when the same identity evidence is present. Multiple candidates remain a hard failure.

The workflow rebuilds current state on relevant PR open/reopen/synchronize/close events; open and closed Issue edit/assignment/close/reopen/label events, plus state-Issue close/delete/edit/unlabel recovery actions; creation and pushes of issue-linked branches (including `work/issue-N-execution`); branch deletion; manual dispatch; and a periodic repair schedule. Branch events are filtered to the repository's `issue-<number>-` naming token to avoid refreshing for unrelated branches. It does not listen to comments, review events, or check-suite events because those do not affect duplicate branch/PR detection.

New branches and pushes without a PR are detected by the scheduled rebuild. The schedule is a repair mechanism, not a freshness SLA. An event whose workflow has not started cannot appear in the previous Issue body.

Each run reconstructs current state rather than applying event deltas. Collection pagination is bounded to five pages of 100 nodes. Coverage is recorded separately for PRs, Issues, and branches. A failed API read, malformed response, multiple state Issues, or failed read-back aborts publication and leaves the previous body intact. Partial collections publish known entries with the relevant coverage flag set to false; partial coverage never proves absence.

## 6. Concurrency and least privilege

The refresh job uses a repository-scoped concurrency group with `queue: single` and `cancel-in-progress: false`, so only one refresh writer can publish at a time; retries then read and repair the same reserved Issue rather than creating a parallel state record. Independent agent starts use the deterministic Issue ref and GitHub's atomic create-ref operation as their claim boundary. Because each refresh rebuilds current state, an older pending run may be replaced by the newest pending run while the active run is allowed to finish. This setting applies only to this job.

The workflow requires only:
- `contents: read` to check out trusted default-branch source;
- `issues: write` to create the reserved label/Issue and update the body;
- `pull-requests: read` to enumerate open PRs.

It does not require Contents:write, Checks:read, repository administration, Git Database writes, or an external service. It checks out only the trusted default branch and never executes PR-head code.

## 7. Preflight contract for agents

Before every new Issue/feature/task and every repository switch, the agent must:

1. Search only for the exact state record using `repo:OWNER/REPOSITORY is:issue is:open label:bootstrap:state`.
2. Require exactly one result, then fetch that Issue through the GitHub Connector.
3. Validate the reserved title, label, body marker, schema version, and repository identity.
4. Parse the compact JSON and match the current task by Issue number, branch name, or PR number; inspect its `relationship_status`.
5. For `matched`, resume the exact recorded PR/head SHA or branch. For `ambiguous`, do not select one item or create another branch/PR; resolve the recorded refs and relationship evidence first. For `unknown`, never infer absence or start duplicate work for that Issue. For `unmatched`, assignment alone is not proof of execution; complete the normal Issue/branch preflight before starting work.
6. Use the stable identity `OWNER/REPOSITORY#issue-N` and canonical ref `work/issue-N-execution`. Resolve that exact ref and any PR head/base before creating work. If the ref is absent and coverage is complete with no legacy Issue-linked ref/PR, create it from the exact default-branch SHA. GitHub ref creation is atomic; on already-exists/conflict, read the ref back and reuse it. Never create an alternate branch name or overwrite an existing ref.
7. Before PR creation, query the exact head/base pair. On a create conflict, read the pair again and reuse exactly one matching PR; multiple matches or incomplete reads fail closed. `stale` work requires inspection and explicit continuation/recovery; `orphaned` means a closed Issue still has an execution artifact and must be reconciled, never auto-deleted.
6. If no match exists, proceed with independent work only while treating absence as unknown. Partial or unavailable state must not block unrelated work.

Do not enumerate all Issues, PRs, or branches to check snapshot freshness or compensate for a missing entry. The state Issue is a read model, not an authoritative event ledger. The agent must not edit its body, label, title, assignees, or state.

## 8. Consistency limits

The index is eventually consistent. A workflow that has not started cannot contribute information to the previous Issue body. Relationship ambiguity is a hard stop for starting another execution item for that Issue; it is not a reason to stop unrelated work. Generation time and coverage describe what the generator observed; they cannot prove that no newer GitHub event is waiting.

Therefore:
- Actions queue delay and runner capacity can delay refresh;
- the scheduled rebuild repairs missed event paths only after it runs;
- missing entries are never proof that no matching work exists;
- partial or unavailable state does not block independent tasks;
- zero duplicate risk is not promised during the refresh gap.

Eliminating that uncertainty would require allowing targeted live GitHub checks or adding an external event receiver. Neither is part of this design.

## 9. Auto-merge lifecycle

Repository-level `allow_auto_merge` is a GitHub repository setting. GitHub template creation, file synchronization, and adoption PRs do not copy or change this setting.

For an eligible target, the preferred control-plane operation is the configured central Gateway capability GH-024, `rest.repository.auto_merge.update`. It accepts only the boolean `allow_auto_merge`, requires `administration:write` on the exact target installation, preserves unrelated settings, and reads the requested value back before returning success. Public Gateway Inbox requests are allowed only for independently verified public targets; private/internal targets require an authorized private Gateway.

The managed `configure_auto_merge.py` helper remains an administrator fallback for destinations without an eligible configured Gateway. It verifies exact repository identity and effective repository-admin permission, changes only `allow_auto_merge` with explicit `--apply`, and reads the setting back. Run it from an authenticated `gh` session only when the central Gateway route is unavailable or ineligible:

```bash
python3 scripts/github-repository-bootstrap/configure_auto_merge.py OWNER/REPOSITORY
python3 scripts/github-repository-bootstrap/configure_auto_merge.py OWNER/REPOSITORY --apply
```

Both paths are deliberately separate from file-only initialization/adoption because the target workflow's `GITHUB_TOKEN` does not provide repository-administration permission. Neither path changes branch protection, rulesets, required checks, reviews, merge methods, secrets, or App installations.

After the repository capability is enabled, an agent may enable Auto-merge on an individual PR only when:
- the exact PR is the intended task PR;
- the repository permits the chosen merge method;
- all required checks/reviews and branch protection remain in force;
- the PR is not blocked by unresolved review threads or merge queue requirements;
- the connector/API confirms Auto-merge was enabled for that exact PR.

Enabling the repository setting alone does not enable Auto-merge on every PR. Agents must explicitly enable it on each eligible PR. They must not merge immediately as a substitute, bypass protections, weaken checks, or claim Auto-merge is active without read-back evidence.

## 10. Lifecycle integration

### New repository from the GitHub template

The workflow, generator, schema, and agent guidance are copied as template files. After the destination's initialization PR is merged and Actions is enabled, the default-branch push triggers the first refresh and creates the reserved open Issue labeled `bootstrap:state`. An eligible destination uses central Gateway GH-024 to enable repository-level Auto-merge; an administrator may use the shipped helper only when no eligible Gateway is configured. GitHub template creation itself does not copy Actions enablement or repository settings.

### Existing Bootstrap consumer update

The new workflow, generator, schema, and Auto-merge helper are `bootstrap-managed` paths with manifest SHA-256 digests. The normal immutable-source template updater proposes them in the destination PR. It does not modify destination settings. After merging the update, the workflow refreshes the state Issue; the administrator can run the idempotent Auto-merge audit/apply command to repair setting drift.

### First-time adoption of an old repository

The standard-agent adoption package selects these new `bootstrap-managed` paths from the source manifest and adds them through the adoption PR. It does not overwrite project-owned files or change repository settings. Once the PR is merged and Actions is enabled, the workflow creates the state Issue. The repository administrator runs the separate Auto-merge helper.

A repository with a valid schema-v2 manifest uses the updater, not first-time adoption. A supported older manifest uses the registered migration before the updater. Unknown schemas remain fail-closed.

## 11. Security and ownership

- The refresh workflow checks out only the trusted default branch; it never checks out or executes PR head code.
- The workflow token is scoped to the current repository and only the permissions needed to read Issues/PRs/check state and write the dedicated state Issue.
- The generator accepts no arbitrary repository URL or branch path from Issue/PR bodies.
- The state Issue is written only by the refresh workflow; agents are readers. If it is closed, deleted, or malformed, a qualifying recovery event triggers reconstruction from current GitHub state; ambiguous duplicate state Issues fail closed.
- Snapshot content contains public repository work metadata and no credentials, tokens, secrets, private Gateway identifiers, or user profile data.
- The Auto-merge helper changes exactly one repository setting and requires an administrator.
- Repository-owned and owner-managed files/settings remain outside normal shared-file overwrite authority.

## 12. Failure handling and acceptance

| Condition | Behavior |
|---|---|
| State Issue missing or deleted | A qualifying Issue event or scheduled/manual refresh creates one labeled state Issue from current GitHub state; missing state is never interpreted as an empty backlog |
| State Issue closed but identity is established | A qualifying refresh reopens and repairs the same Issue, then verifies exact identity/label/body; it does not create a replacement |
| Duplicate state Issue creation or duplicate agent branch/PR start | Refresh runs serialize with `queue: single`; agent starts converge on `work/issue-N-execution` through atomic ref creation and exact head/base PR read-back; multiple matches fail closed |
| One collection exceeds pagination bound | Publish known records with that collection marked incomplete |
| GitHub API read fails or response is malformed | Fail refresh; retain previous snapshot |
| State Issue publication/read-back fails | Fail refresh; do not claim new snapshot published |
| Repository rules prevent the Actions token from writing the state Issue | Fail refresh; do not bypass or weaken rules; preserve the previous state and continue independent work |
| Actions run is queued/delayed | Previous snapshot remains; no freshness guarantee |
| Matching PR/branch found | Resume it; avoid duplicate creation |
| Canonical branch ref already exists | Reuse exact ref; never overwrite or select an alternate branch |
| No matching entry in incomplete state | Do not infer non-existence; stop duplicate-prone work or resolve exact Issue-linked refs first |
| Auto-merge setting already enabled | Report `ALREADY_CONFIGURED` |
| Auto-merge setting disabled in audit mode | Report `NEEDS_UPDATE`, no mutation |
| Apply lacks repository admin | Fail without changing settings |
| Auto-merge setting read-back differs | Fail; do not report success |

The implementation is accepted only when policy tests pass, workflow YAML parses, the snapshot generator's unit tests pass, the consumer manifest digests match all four managed artifacts, and the reviewed PR contains the complete change set.


## Tracking-only coordinator Issues

An Issue that coordinates child work without owning an execution branch may opt out of branch-name inference by including the exact body marker `<!-- bootstrap-tracking-only-coordinator:v1 -->`. The pending-work snapshot must not associate `issue-N-` branch refs or PR head names with that Issue solely by naming convention. Matching refs remain visible in the snapshot's `unlinked_branches` collection. Explicit GitHub PR closing-issue references remain authoritative and are never suppressed by this marker. Ordinary implementation Issues retain the existing branch-name matching behavior. The marker is an opt-out from heuristic ownership, not a deletion authorization or a change to Gateway branch-deletion checks.
