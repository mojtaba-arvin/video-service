# Legacy branch and open-PR inventory

**Audit date:** 2026-11-29  
**Repository:** `mojtaba-arvin/video-service`  
**Default branch:** `develop`  
**Default SHA:** `0aed87f2516d63708a9ab49207e002ba31dccc90`  
**Branch refs:** 26 (including develop)  
**Open PRs:** 13  
**Active ruleset:** `Protect develop` (ID `27483712`)

This is a read-only baseline snapshot taken before the policy implementation branch `chore/issue-252-enforce-branch-naming` was created. All 26 pre-existing branch refs and all 13 open PR heads/bases were preserved. No existing branch was renamed, deleted, force-updated or retargeted.

## Complete current branch inventory

| Branch | Current SHA | Default/protected | PR reference(s) at audit | Disposition |
|---|---|---|---|---|
| `chore/issue-204-commit-identity-policy` | `209f4a888d3e01756699c47a0efadaf57519a2fb` | no | #205 closed, unmerged | Preserve as legacy; closure is not deletion evidence |
| `chore/issue-204-policy-docs` | `52c61a22d3877ec423934ae22c58be11b477abc9` | no | #234 closed, unmerged | Preserve as legacy |
| `develop` | `0aed87f2516d63708a9ab49207e002ba31dccc90` | default; protected | Base of most open PRs | Preserve; default-branch migration blocker |
| `docs/issue-85-issue-title-contract` | `f7b8474a95175f420f80c9127b2f8f6089aef60a` | no | #203 open | Open PR head; name conforms |
| `experiment/issue-81-jit-cmaf-packaging` | `7c1a426047d3fb981400552e2206cd73918c1775` | no | #216 open | Nonconforming open PR head; preserve |
| `experiment/issue-81-jit-cmaf-packaging-prototype` | `29dc3d37018398ac87f36ad277774c7473b2cc92` | no | #81 open | Nonconforming open PR head; preserve |
| `feat/codec-benchmark-reproducibility` | `0fd4fc6464be838548c6f8df5b8314c001c3ebdf` | no | #206 open | Nonconforming open PR head; missing Issue marker; preserve |
| `feat/issue-76-durable-cancellation-contract` | `b851c13a94deccd37cb97b0507c652f2ad754f8c` | no | #208 open | Open PR head; name conforms |
| `feat/issue-79-workflow-version-pinning` | `8e1569d36bd2d5445c69ae6497dcf2fe01e49192` | no | #209 open | Open PR head; name conforms |
| `feat/issue-80-explainable-cpu-scheduling` | `1ed995dddc4280f2899017952401ab1056622bce` | no | #211 open | Open PR head; name conforms |
| `feat/issue-82-cdn-qoe` | `72e36716c9d7d58484921682b092ff30887f3ff0` | no | #217 closed, unmerged | Preserve as legacy |
| `feat/issue-82-cdn-qoe-final` | `e37889e3069ed6c819216c28eb9b202b10f7b16b` | no | #220 open | Open PR head; name conforms |
| `feat/issue-83-edge-preprocessing-pilot` | `b20346ab0f7fdc16dcbe9538ca00c4d3db2d7ade` | no | #213 closed, unmerged | Preserve as legacy |
| `feat/issue-83-edge-preprocessing-pilot-v2` | `922ffef547e254f3546c83d70c5096990b50a6ea` | no | #219 open | Open PR head; name conforms |
| `feat/issue-84-incremental-ingestion` | `bbee09809c12e32cf39dc87c73f60948074c1cf0` | no | #218 open | Open PR head; name conforms |
| `feat/job-status-application-service` | `14c34e292c2b9e84a17365e14d8f12d2014860e7` | no | #198 open; base of #208 and #221 | Nonconforming open PR head and active base; preserve |
| `feat/mcp-typed-video-operations` | `659be8cd0b00defa1b0a3c356becdbcf9de2aed3` | no | #221 open | Nonconforming open PR head; missing Issue marker; preserve |
| `fix/issue-71-suppress-cancelled-outbox` | `bdc148e63012c9074d3412f86898f222f342fb62` | no | #210 closed, unmerged | Preserve as legacy |
| `ops/durable-dispatch-readiness-latest-base` | `28e60d80a6f4c7af90b9a9a8c9304645365e157c` | no | #244 closed, unmerged | Preserve as legacy |
| `ops/issue-212-aws-free-current-base` | `2951095350e35ba8683c5147881dffe19d5991f2` | no | #240 closed, unmerged | Preserve as legacy |
| `ops/issue-212-aws-free-latest-base` | `f3eef1e155a488badaea6e509f0c8adad98b9218` | no | #241 closed, unmerged | Preserve as legacy |
| `ops/issue-212-staging-acceptance` | `1c1889dad5a13595cecca5df615d2306b1554577` | no | #222 closed, unmerged | Preserve as legacy |
| `ops/issue-215-exporter-current-base` | `fd1871314d159251f3c3ed2386181541f258f41c` | no | #242 closed, unmerged | Preserve as legacy |
| `ops/issue-239-aws-free-fault-harness` | `9ea1f3e90b7fe7403ed5bbedcc0eb79161d98ec3` | no | #245 closed, unmerged | Preserve as legacy |
| `ops/issue-239-aws-free-fault-harness-final` | `ca371e88089464b1db00153d13ed3844dac32f4b` | no | #251 open | Nonconforming open PR head; preserve |
| `test/issue-227-secret-runtime-fail-closed` | `f408a7cc9b741e5e6a7206e78cceeefe05ae6b47` | no | #231 closed, unmerged | Preserve as legacy |

## Open PR head audit

| PR | Head branch | Exact head SHA | Base | Naming result |
|---|---|---|---|---|
| [#251](https://github.com/mojtaba-arvin/video-service/pull/251) | `ops/issue-239-aws-free-fault-harness-final` | `ca371e88089464b1db00153d13ed3844dac32f4b` | `develop` | nonconforming: unsupported ops prefix |
| [#221](https://github.com/mojtaba-arvin/video-service/pull/221) | `feat/mcp-typed-video-operations` | `659be8cd0b00defa1b0a3c356becdbcf9de2aed3` | `feat/job-status-application-service` | nonconforming: missing Issue marker |
| [#220](https://github.com/mojtaba-arvin/video-service/pull/220) | `feat/issue-82-cdn-qoe-final` | `e37889e3069ed6c819216c28eb9b202b10f7b16b` | `develop` | conforms |
| [#219](https://github.com/mojtaba-arvin/video-service/pull/219) | `feat/issue-83-edge-preprocessing-pilot-v2` | `922ffef547e254f3546c83d70c5096990b50a6ea` | `develop` | conforms |
| [#218](https://github.com/mojtaba-arvin/video-service/pull/218) | `feat/issue-84-incremental-ingestion` | `bbee09809c12e32cf39dc87c73f60948074c1cf0` | `develop` | conforms |
| [#216](https://github.com/mojtaba-arvin/video-service/pull/216) | `experiment/issue-81-jit-cmaf-packaging` | `7c1a426047d3fb981400552e2206cd73918c1775` | `develop` | nonconforming: unsupported experiment prefix |
| [#81](https://github.com/mojtaba-arvin/video-service/pull/81) | `experiment/issue-81-jit-cmaf-packaging-prototype` | `cd9576c0a5c6550c2261746c9167ace77363096f` | `develop` | nonconforming: unsupported experiment prefix |
| [#211](https://github.com/mojtaba-arvin/video-service/pull/211) | `feat/issue-80-explainable-cpu-scheduling` | `1ed995dddc4280f2899017952401ab1056622bce` | `develop` | conforms |
| [#209](https://github.com/mojtaba-arvin/video-service/pull/209) | `feat/issue-79-workflow-version-pinning` | `8e1569d36bd2d5445c69ae6497dcf2fe01e49192` | `develop` | conforms |
| [#208](https://github.com/mojtaba-arvin/video-service/pull/208) | `feat/issue-76-durable-cancellation-contract` | `b851c13a94deccd37cb97b0507c652f2ad754f8c` | `feat/job-status-application-service` | conforms |
| [#206](https://github.com/mojtaba-arvin/video-service/pull/206) | `feat/codec-benchmark-reproducibility` | `0fd4fc6464be838548c6f8df5b8314c001c3ebdf` | `develop` | nonconforming: missing Issue marker |
| [#203](https://github.com/mojtaba-arvin/video-service/pull/203) | `docs/issue-85-issue-title-contract` | `f7b8474a95175f420f80c9127b2f8f6089aef60a` | `develop` | conforms |
| [#198](https://github.com/mojtaba-arvin/video-service/pull/198) | `feat/job-status-application-service` | `14c34e292c2b9e84a17365e14d8f12d2014860e7` | `develop` | nonconforming: missing Issue marker |

**Summary:** 7 of 13 open PR heads conform; 6 are legacy nonconforming heads. Preserve every PR head SHA and review history. A supported GitHub rename of the default branch from `develop` to `main` will automatically update the base of each open PR that targets `develop` to `main`; that expected base-name change is not a manual retarget. Preserve all other base relationships, especially the dependency chain in which PRs #208 and #221 target `feat/job-status-application-service`, the head branch of PR #198. Do not retarget or otherwise alter that feature-branch dependency chain.

## Default branch and protection

- GitHub repository metadata reports `develop` as default at SHA `0aed87f2516d63708a9ab49207e002ba31dccc90`.
- Branch listing reports `develop` as protected; other listed refs are not marked protected.
- Active repository ruleset `Protect develop` (ID `27483712`) is verified by ruleset read. The separate branch-protection endpoint returned HTTP 403 from the connected integration, so no additional protection detail is claimed.
- The connected integration does not expose a supported repository-settings update or default-branch rename operation. No branch ref was moved to simulate a rename.

**Required next administrative action:** use GitHub's supported default-branch rename from `develop` to `main`; verify `main` is default and update/verify the protection ruleset targets `main`. Keep all open PR heads and the feature-branch dependency chain intact. This blocker means the repository is not yet fully compliant.


## Follow-up audit — 2026-11-30 after PR #257

The original 2026-11-29 table above is retained as a historical snapshot. GitHub now reports `develop` at `32cbffcab4d5b07757b1daa4f37e8035970ea8d1` after PR #257 merged.

Four additional human-authored branches were created from the current develop head during stale-base remediation:

| Branch | Purpose | PR | Base at creation |
|---|---|---|---|
| `refactor/issue-198-job-status-application-service` | Replacement Job status application service | #258 | `32cbffcab4d5b07757b1daa4f37e8035970ea8d1` |
| `test/issue-79-workflow-version-pinning-current` | Replacement workflow-version pinning acceptance | #259 | `32cbffcab4d5b07757b1daa4f37e8035970ea8d1` |
| `test/issue-75-codec-benchmark-evidence` | Replacement reproducible codec benchmark evidence | #260 | `32cbffcab4d5b07757b1daa4f37e8035970ea8d1` |
| `chore/issue-252-enforce-branch-naming-current` | Current-base branch naming policy and required CI gate | replacement PR pending | `32cbffcab4d5b07757b1daa4f37e8035970ea8d1` |

All four names satisfy the canonical issue-linked pattern. Their commit authors were checked against the repository identity policy.

### Dependency-chain preservation

The original PR #198 remains open because PRs #208 and #221 still target its original feature branch. PR #258 is a parallel current-base replacement containing the same three-file implementation; it is not yet a safe replacement base for those dependents. Do not close PR #198 or delete its branch until #208 and #221 have been migrated or otherwise reconciled.

PR #259 replaces the stale-base implementation in #209; PR #260 replaces the stale-base implementation in #206. The original PRs remain open as fallback until their replacements pass required CI. No history was rewritten.

### Current issue/PR counts at follow-up

At this follow-up snapshot GitHub returned 20 open Issues and 18 open PRs (including the three replacement PRs above). Issues #261 and #262 were subsequently created to separate the customer/legal retention decision from #79 and licensed-corpus/GPU benchmark acceptance from #75. Re-query GitHub before treating these counts as current.


## Current inventory — 2026-11-30

This is the live follow-up snapshot after PR #285 and PR #287 merged. GitHub reports **52 branch refs**, **10 open PRs**, and default branch `develop` at `d21689a3064fc9e1f4d7ae2edb2d0812bfeb401f`. The two merged PR heads (#285 and #287) were automatically deleted. This table records the current head SHA and disposition for every remaining ref; it supplements rather than rewrites the 2026-11-29 baseline above.

| Branch | Current SHA | PR / disposition |
|---|---|---|
| `chore/issue-204-commit-identity-policy` | `209f4a888d3e01756699c47a0efadaf57519a2fb` | historical; PR #205 closed |
| `chore/issue-204-policy-docs` | `52c61a22d3877ec423934ae22c58be11b477abc9` | historical; PR #234 closed |
| `chore/issue-252-enforce-branch-naming` | `5adb2bdc073c43c325f91a05e75ca3a7486664bb` | PR #253 closed; superseded |
| `chore/issue-252-enforce-branch-naming-current` | `49effe4bd730696ee5246175eddab078e1669a14` | PR #263 closed; superseded |
| `chore/issue-252-enforce-branch-naming-current-develop` | `7c1dfb09ca04acfbc7dc25e5ca2189a8dcf6f880` | PR #280 closed; patch duplicate |
| `chore/issue-252-enforce-branch-naming-develop-d26b71c` | `e5298d8fc7eed252aa4993092819af1bd77d7655` | PR #284 open; current candidate; requires branch update and exact-head CI |
| `develop` | `d21689a3064fc9e1f4d7ae2edb2d0812bfeb401f` | default branch |
| `docs/issue-85-issue-title-contract` | `5556b63173f26890a703f41967bad77d477ef8fa` | historical; no open PR |
| `docs/issue-202-issue-title-convention-current` | `520edda8b581ffff381ca8e5cba88184d841e77c` | historical; no open PR |
| `experiment/issue-81-jit-cmaf-packaging` | `552ee1852932c6085bd8469e4c98b22337124134` | PR #216 open Draft; legacy nonconforming head |
| `experiment/issue-81-jit-cmaf-packaging-prototype` | `cd9576c0a5c6550c2261746c9167ace77363096f` | PR #81 open; legacy nonconforming head |
| `feat/codec-benchmark-reproducibility` | `f5a1d905c70315581eb61428c50a6a4ce9fb6508` | historical; no open PR |
| `feat/issue-76-durable-cancellation-contract` | `788ff7de5994325f0f6747afe7cb548c30f7eee1` | PR #208 closed; replaced by merged PR #287 documentation |
| `feat/issue-79-workflow-version-pinning` | `18dd2cabc8bd193fd1f5c97dfb9bd8ba6ac9f988` | PR #209 closed; superseded |
| `feat/issue-80-explainable-cpu-scheduling` | `1ed995dddc4280f2899017952401ab1056622bce` | PR #211 open Draft |
| `feat/issue-82-cdn-qoe` | `72e36716c9d7d58484921682b092ff30887f3ff0` | PR #217 closed; historical |
| `feat/issue-82-cdn-qoe-final` | `1143c25da6cc2e3a94939c92b7e25b12116dc839` | PR #220 open |
| `feat/issue-83-edge-preprocessing-pilot` | `b20346ab0f7fdc16dcbe9538ca00c4d3db2d7ade` | historical; PR #219 closed |
| `feat/issue-83-edge-preprocessing-pilot-v2` | `f7e2a40025fbefbcd9a122418c0c1cfd0e2f7cf7` | historical; PR #219 closed |
| `feat/issue-84-incremental-ingestion` | `cde65bf47776093d1d8adc109b2bf41181cc4d08` | PR #218 closed; superseded |
| `feat/issue-84-incremental-ingestion-current` | `072850de48528220d38a8228d869e854976d6c15` | PR #264 closed; superseded |
| `feat/issue-84-incremental-ingestion-current-develop` | `a47acd6604ae0d01be95c656bb332f0e787248ec` | PR #275 closed; superseded |
| `feat/issue-84-incremental-ingestion-current-develop-2` | `b8600d56c8de098204dfe438e795762808f6abb1` | PR #279 closed; superseded |
| `feat/issue-84-incremental-ingestion-develop-d26b71c` | `210f61fc611ec12a14c6ec5acadffe4c7ea1af6d` | PR #283 open; ready; required checks need refresh |
| `feat/issue-249-redacted-otel-tracing` | `138c4c570e53667fb4e5a0b4820caa838e85cd68` | no PR; 0 ahead / 5 behind develop |
| `feat/job-status-application-service` | `2761547661705142ccff15e0ce7b8631ed7bc2b8` | PR #198 closed; identical service patch merged via #276 |
| `feat/mcp-typed-video-operations` | `659be8cd0b00defa1b0a3c356becdbcf9de2aed3` | PR #221 open; legacy nonconforming head; diverged/conflicting |
| `fix/issue-71-suppress-cancelled-outbox` | `bdc148e63012c9074d3412f86898f222f342fb62` | historical; no open PR |
| `ops/durable-dispatch-readiness-latest-base` | `28e60d80a6f4c7af90b9a9a8c9304645365e157c` | historical; no open PR |
| `ops/issue-212-aws-free-current-base` | `2951095350e35ba8683c5147881dffe19d5991f2` | historical; no open PR |
| `ops/issue-212-aws-free-latest-base` | `f3eef1e155a488badaea6e509f0c8adad98b9218` | historical; no open PR |
| `ops/issue-212-staging-acceptance` | `1c1889dad5a13595cecca5df615d2306b1554577` | historical; no open PR |
| `ops/issue-215-exporter-current-base` | `fd1871314d159251f3c3ed2386181541f258f41c` | historical; no open PR |
| `ops/issue-239-aws-free-fault-harness` | `9ea1f3e90b7fe7403ed5bbedcc0eb79161d98ec3` | historical; no open PR |
| `ops/issue-239-aws-free-fault-harness-final` | `03c8ef97d634875e802c4f048e0de95413389f73` | PR #251 closed; superseded by merged #285 |
| `refactor/issue-198-job-status-application-service` | `fa1986ad2277ebc1d4cb03a34781553f9b9efb40` | PR #258 closed; superseded by merged #276 |
| `refactor/issue-198-job-status-application-service-atomic` | `0db69969a1618c57d82c9efc2a6ab5320256aab6` | PR #270 closed; superseded by merged #276 |
| `refactor/issue-198-job-status-application-service-current-develop` | `d175ed1ea46dba1783abf9522c17b7bf7e988109` | PR #272 closed; superseded by merged #276 |
| `refactor/issue-198-job-status-application-service-single-commit` | `4b9b6827bdd01cec1e5f6ecaeefbc6cab0b74f23` | historical; no open PR |
| `test/issue-75-codec-benchmark-evidence` | `83b51ffc3c9074f1ad2f46753743026353e6cecc` | no open PR |
| `test/issue-79-workflow-version-pinning-current` | `fefa391cf1d2909dde0d332f89156600e6936aa1` | PR #259 closed; superseded |
| `test/issue-79-workflow-version-pinning-current-develop` | `0263d61cf1a3a3be44f17063f722dc562cd5169e` | PR #273 closed; superseded |
| `test/issue-79-workflow-version-pinning-current-develop-2` | `ca76019f44190a7e4532e9a49450ba522072e773` | PR #278 closed; superseded |
| `test/issue-79-workflow-version-pinning-develop-d26b71c` | `7e84b2ed34ec064925afa154572857e63b7e1257` | PR #282 open; required checks need refresh |
| `test/issue-83-edge-preprocessing-pilot-current-develop` | `39d737bd4d609464fbf789958a25d0dda175948f` | PR #286 open Draft; manual benchmark not run |
| `test/issue-227-secret-boundary-canaries` | `bd2f03c9b8cfa413b81ffc15fb3015109cfb226d` | PR #256 closed; duplicate of #281 |
| `test/issue-227-secret-boundary-canaries-atomic` | `87d6158932549ab4b34667eeffae3536df2ae179` | PR #268 closed; superseded |
| `test/issue-227-secret-boundary-canaries-current` | `142982f271acf77bc3e3af2d5e0f449546e1c726` | PR #265 closed; superseded |
| `test/issue-227-secret-boundary-canaries-current-develop` | `46e37ea81e025f6bc35dbe6287dcbee6638c9f87` | PR #271 closed; superseded |
| `test/issue-227-secret-boundary-canaries-current-develop-2` | `efa3a7320e28cc3631cf4ff5d9809256050c9901` | PR #277 closed; superseded |
| `test/issue-227-secret-boundary-canaries-develop-d26b71c` | `283b36404eef7bbdd74bd6c72eb7a38fd0ba4987` | PR #281 open; required checks need refresh |
| `test/issue-227-secret-runtime-fail-closed` | `f408a7cc9b741e5e6a7206e78cceeefe05ae6b47` | no open PR |

### Active open PR heads and policy implications

| PR | Head branch | Current disposition |
|---:|---|---|
| #81 | `experiment/issue-81-jit-cmaf-packaging-prototype` | Open; legacy nonconforming branch name |
| #211 | `feat/issue-80-explainable-cpu-scheduling` | Open Draft |
| #216 | `experiment/issue-81-jit-cmaf-packaging` | Open Draft; legacy nonconforming branch name |
| #220 | `feat/issue-82-cdn-qoe-final` | Open; not mergeable |
| #221 | `feat/mcp-typed-video-operations` | Open; legacy nonconforming branch name; diverged/conflicting after retarget to develop |
| #281 | `test/issue-227-secret-boundary-canaries-develop-d26b71c` | Open; exact-head CI passed before #285; required check now needs branch synchronization |
| #282 | `test/issue-79-workflow-version-pinning-develop-d26b71c` | Open; exact-head CI passed before #285; required check now needs branch synchronization |
| #283 | `feat/issue-84-incremental-ingestion-develop-d26b71c` | Open, ready; exact-head CI passed before #285; required check now needs branch synchronization |
| #284 | `chore/issue-252-enforce-branch-naming-develop-d26b71c` | Open; CI policy merge conflict manually reconciled in a new head commit; no new exact-head CI observed yet; branch synchronization still required |
| #286 | `test/issue-83-edge-preprocessing-pilot-current-develop` | Open Draft; CI passed; manual benchmark not run |

The policy validator intentionally checks new human-authored branches. Three active legacy heads (#81, #216, #221) do not satisfy the canonical pattern; preserve their historical refs, but create compliant replacement branches before merging them under the new required gate. Do not silently rename their refs. The audit is a branch-ref snapshot, not evidence that every branch is mergeable or that every PR has passed current CI.


### Legacy PR enforcement cutoff

The branch-name CI gate enforces the canonical contract for PRs created on or after `2026-11-30T00:00:00Z`. The pre-existing legacy PR heads #81, #216 and #221 are grandfathered for this one check only; their refs and review history remain unchanged. New replacement PRs must use canonical issue-linked names. This avoids silently rewriting existing heads while ensuring new work cannot add more legacy names.


## Default-branch migration completion — 2026-12-17

The historical inventories above remain immutable snapshots of their audit dates. The live migration is now complete:

- GitHub reports `main` as the default branch at `f9f73df596fffc4e7acce1a87af2a5cfc6b39e61`.
- `develop` and `main` were identical at the switch (`ahead_by=0`, `behind_by=0`); no history was rewritten or moved.
- Gateway GH-026 request [#7610](https://github.com/mojtaba-arvin/github-agent-gateway/issues/7610) changed the default from `develop` to `main` with exact current-default and target-SHA preconditions; the operation read back `main` and the same target SHA with `verified=true`.
- Active ruleset [#27483712](https://github.com/mojtaba-arvin/video-service/rules/27483712) is now `Protect main and develop`. It explicitly covers `~DEFAULT_BRANCH`, `refs/heads/main`, and `refs/heads/develop`; requires strict `Quality gates` and review-thread resolution; blocks deletion and non-fast-forward updates; has no bypass actors; and permits merge/rebase.
- At the switch there were zero open PRs. The live branch inventory contains `main`, `develop`, and `feat/issue-506-worker-owned-input-consumer`. The Issue #506 branch was preserved; it was not retargeted or deleted as part of this migration.
- PR #507 upgraded the target Gateway pin; PR #508 merged CI/workflow, contributor-guidance, and branch-sync updates. Push CI and Dependency Review include both `main` and compatibility `develop`.

`develop` remained a protected compatibility branch immediately after the Issue #292 migration. **Current follow-up policy (2026-12-17):** `main` is the only supported PR/CI integration branch; `develop` is frozen and retained only while outstanding Issue/workflow references are reconciled. The current workflow and contributor guidance no longer target it. Its deletion remains a separate guarded lifecycle operation and must pass Gateway GH-005 preflight.

## Final follow-up — 2026-12-17: frozen develop ref deleted

This section supersedes the earlier 2026-12-17 follow-up paragraph that described `develop` as frozen and awaiting a separate deletion request. All earlier inventories remain immutable historical snapshots.

- GitHub default branch is `main` at `2affe9b567c17273586ac0556ad1f752bb1e071b`; it remains protected.
- Gateway GH-005 request [#7884](https://github.com/mojtaba-arvin/github-agent-gateway/issues/7884) deleted `refs/heads/develop` at expected SHA `f9f73df596fffc4e7acce1a87af2a5cfc6b39e61`. Its live preflight verified `ahead_by=0`, `behind_by=53`, `changed_path_count=0`, no open PRs, no linked Issue work, and no active/queued workflows. The response records `unique_content_discarded=false`; no unique commit or changed path was discarded.
- Gateway GH-014 request [#7820](https://github.com/mojtaba-arvin/github-agent-gateway/issues/7820) removed the dedicated `develop` ruleset scope. The live ruleset read now reports [#27483712](https://github.com/mojtaba-arvin/video-service/rules/27483712) as `Protect main`, active and scoped to `~DEFAULT_BRANCH` and `refs/heads/main`, retaining strict `Quality gates`, review-thread resolution, deletion/non-fast-forward protection, and no bypass actors.
- Post-deletion branch inventory contains `main` and the temporary PR #520 head `work/issue-506-execution`; `main` is the only long-lived integration branch. PR #520 must merge or its branch must be deleted under the normal branch-lifecycle policy.
- No archive tag, force-push, direct default-branch push, or protection bypass was used.
