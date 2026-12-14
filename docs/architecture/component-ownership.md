# Independent component ownership: Bootstrap and Gateway

**Status:** Accepted architecture decision  
**Date:** 2026-12-09  
**Tracking:** [#158](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/158), [#159](https://github.com/mojtaba-arvin/github-repository-bootstrap/issues/159), [Gateway #650](https://github.com/mojtaba-arvin/github-agent-gateway/issues/650)

## Decision

Bootstrap and GitHub Agent Gateway are separate, independently versioned components. A repository may adopt Bootstrap without installing Gateway, and may update either component without resetting the other. The canonical Gateway Skill remains in the Gateway repository; Bootstrap does not vendor a second copy.

The consumer's shared policy and component-specific Gateway state have distinct owners:

| Consumer path | Owner | Purpose | Update authority |
|---|---|---|---|
| `.github/agent-policy.json` | Bootstrap | Shared actor/task policy only | Bootstrap's pinned, reviewed template PR |
| `.github/agent-gateway.json` | Gateway | Operator-selected Gateway repository and immutable Gateway source pin | Gateway INSTALL/UPGRADE PR |
| `.github/agent-gateway-skill.json` | Gateway | Canonical Skill source path, immutable SHA, and exact Skill version lock | Gateway INSTALL/UPGRADE PR |
| `.github/workflows/template-update.yml`, Bootstrap Skills and other declared Bootstrap paths | Bootstrap | Shared Bootstrap distribution | Bootstrap's pinned, reviewed template PR |
| Application files, local docs/configuration and stronger controls | Consumer | Project behavior and local governance | Consumer maintainers |

The Gateway Skill lock resolves its source repository through `.github/agent-gateway.json#gateway_repository` and its source pin through `.github/agent-gateway.json#gateway_ref`. The lock's `source.ref` must equal that `gateway_ref`, and its `version` must equal Gateway's `VERSION` at that exact commit. The Task-v1/Gateway workflow commit recorded in Bootstrap's own `bootstrap-manifest.json` is a separate integration pin; it is not the consumer Skill pin.

## Update lifecycles

### Bootstrap update

1. Select an immutable Bootstrap source commit.
2. The owner or authorized agent invokes the configured Gateway's `template_update_preview` and, after a READY result, `template_update_apply` as specified in [template maintenance](template-maintenance.md). The destination's `template-update.yml` is a read-only deprecation shim and does not invoke the updater.
3. The updater considers only paths whose destination manifest owner is `bootstrap-managed`.
4. It preserves repository-owned, owner-managed, and externally managed component paths byte-for-byte; local drift on a Bootstrap-managed path remains a blocking conflict.
5. It creates a normal destination PR. The updater itself does not merge or enable per-PR Auto-merge and never writes the default branch. After exact PR read-back, the invoking agent may separately enable Auto-merge under the shared policy.

### Gateway Skill update

1. The agent loads the canonical Gateway Skill at the exact source SHA recorded in the consumer lock.
2. Gateway resolves its own configured repository and candidate default-branch commit; it qualifies exact-head CI and requires a strict SemVer increase.
3. Gateway reconciles Gateway-owned installation files using a three-way comparison.
4. In one normal consumer PR, it updates Gateway-owned files, `.github/agent-gateway.json#gateway_ref`, and the Skill lock's SHA/version.
5. It verifies the merged consumer state against the exact Gateway commit.

These flows are independent. Bootstrap does not schedule Gateway upgrades, and Gateway does not update Bootstrap Skills or the Bootstrap manifest. Neither component installs a cross-repository writer or silently merges consumer PRs.

## Existing-consumer migration

Older consumers may have `gateway_ref` in `.github/agent-policy.json`. Gateway may read that field only as a one-time migration base when the new Gateway config pin is absent, and only if the Gateway repository is explicitly configured and the legacy value is a full lowercase 40-character SHA. The migration writes the new pin into `.github/agent-gateway.json` and creates the Skill lock in the same reviewed consumer PR. Ambiguous repository identity, invalid refs, inaccessible source, or conflicting local changes stop the migration without mutation.

Bootstrap updates must not reintroduce the legacy policy field. The Gateway-owned config and lock are not part of Bootstrap's copy set.

## Manifest semantics

The Bootstrap manifest may describe an `externally-managed` path to make the ownership boundary visible. This classification is informational to Bootstrap: it is not a source file, is not digest-managed by Bootstrap, and is never eligible for create/replace/delete operations. The updater's write allowlist remains exactly `owner == "bootstrap-managed"`. Overlapping ownership declarations are invalid.

Absence of optional Gateway files is valid. Consumers created before the ownership migration retain their existing files until an explicit Gateway migration PR updates them. Bootstrap must not create placeholder Gateway files or require a Gateway installation. If those files exist, their bytes and their independent lifecycle remain untouched by Bootstrap updates.

## Security and operational consequences

- No Gateway App secret, PAT, token, or private key is copied into consumers.
- No privileged Gateway workflow is installed locally; Task-v1 remains read-only.
- No automatic cross-repository writes or fleet polling are introduced.
- Consumers can receive Bootstrap improvements even when Gateway is absent, unavailable, or configured to another operator's fork.
- Gateway Skill updates do not depend on Bootstrap release cadence.
- A Bootstrap release cannot roll back a consumer's Gateway source pin or replace a locally customized Gateway lock.

## Acceptance

- The manifest schema recognizes `externally-managed` without treating it as writable.
- Updater tests prove external paths are preserved and ignored even when the source repository has a path with the same name.
- Bootstrap policy templates contain no Gateway source pin.
- Gateway templates, Skill instructions and tests use the Gateway config pin, with a fail-closed legacy migration.
- Both repositories pass exact-head checks before merge.
