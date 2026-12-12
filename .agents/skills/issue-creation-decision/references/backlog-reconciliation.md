# Backlog Reconciliation Reference

Use this reference when changing existing Issues, closing/defering work, or verifying the resulting backlog.

## Phase 4 — Reconcile existing Issues

For every existing Issue that falls within the reviewed scope:

1. Read the full body, comments, labels, milestone, linked PRs, parent/child relationships, and relevant history.
2. Re-evaluate the original requirement against current user intent and authoritative target policy.
3. Determine whether it is core implementation, agent-solvable investigation, automated acceptance, owner-only, third-party, optional real-world acceptance, or hypothetical.
4. Compare its acceptance criteria with implementation and evidence. Separate what is proven from what remains untested.
5. Check for duplicates, superseding work, and existing canonical tracking.
6. Choose one disposition:
   - KEEP_ACTIONABLE
   - REWRITE_TO_ACTIONABLE_SCOPE
   - SPLIT_INDEPENDENT_DELIVERABLES
   - MOVE_TO_OPTIONAL_RELEASE_CHECKLIST
   - OWNER_ONLY_WAITING (only if required and target policy supports it)
   - THIRD_PARTY_WAITING (only if required and target policy supports it)
   - CLOSE_COMPLETED (verified acceptance actually met)
   - CLOSE_NOT_PLANNED (not required in current scope; not a claim of test success)
   - DUPLICATE_OR_SUPERSEDED
   - UNKNOWN_PRESERVE (insufficient evidence)
7. Add a comment explaining the decision, evidence, remaining limitations, and whether closure is a planning decision or verified completion.
8. Update title/body/labels/state only through the target's normal governance. Preserve links and historical context.

Never close an Issue as completed merely because it is optional. Use the repository's appropriate not-planned/withdrawn disposition. Never close an Issue as not planned if it is actually a required security, correctness, compliance, or user-requested acceptance gate.

## Phase 5 — Convert mandatory real-world acceptance into a precise gate

When the owner confirms a physical/external action is mandatory:

1. Keep software implementation and real-world acceptance as distinct workstreams.
2. State why source-level and CI tests cannot prove the required property.
3. Define the exact target build/version/source SHA and environment.
4. Define the operator and access needed.
5. Define reproducible steps, expected result, failure evidence, and pass criteria.
6. Specify whether the gate blocks release, distribution, or all project completion.
7. Do not leave an unbounded "test on real device" Issue without a specific test objective and evidence format.
8. If the gate fails, create/track a defect against the exact tested build and preserve raw evidence.

## Phase 6 — Verify the backlog after changes

After creating or mutating Issues:

- Re-fetch every changed Issue and confirm its title, body, labels, state, and relationships.
- Verify newly created Issues are not duplicates and have actionable acceptance criteria.
- Verify optional owner/third-party actions do not accidentally block software completion.
- Re-run the critical-path audit across changed Issues, milestones, labels, parent/child links, dependency relationships, and roadmap references; verify optional owner-only, third-party, physical-acceptance, signing, publication, and provider actions are not prerequisites for software completion.
- Run Phase 2B against every claimed blocker and every stale parent-roadmap gate; confirm closed `not_planned` Issues and deferred lanes cannot be resurrected by old comments, labels, milestones, or links.
- Verify execution continuity: false/optional blockers were reconciled in GitHub and independent authorized work continued in the same run; if nothing remains executable, report that precise condition rather than a global blocker.
- For every remaining completion/release gate, verify its authoritative requirement source, responsible actor, exact evidence, and lifecycle boundary; do not infer necessity from metadata or historical backlog state.
- Verify optional provider integrations do not require live credentials/accounts for local/core use unless explicitly mandated by the product contract.
- Verify mocks/simulations are described only as simulated evidence and that no live provider/device/customer acceptance is claimed without real evidence.
- Verify mandatory acceptance gates remain visible and correctly owned.
- Verify issue links in parent trackers/roadmaps remain valid.
- Summarize counts by disposition and provide direct URLs.
- Clearly distinguish a closed-as-not-planned Issue from a completed/test-passed Issue.

Do not claim the backlog is normalized if search/inventory was incomplete. State exactly what could not be inspected.

## Final report

Report briefly:

1. New Issues created and why they passed the decision test.
2. Existing Issues retained, rewritten, split, or closed, with exact URLs.
3. Owner-only and third-party actions moved out of the development critical path.
4. Mandatory acceptance gates that remain and who controls them.
5. Evidence gaps and any incomplete inventory.
6. The resulting Definition-of-Done boundary.

The final report is not a substitute for GitHub updates. Perform authorized mutations and verify them before reporting.
