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
| `experiment/issue-81-jit-cmaf-packaging-prototype` | `cd9576c0a5c6550c2261746c9167ace77363096f` | no | #81 open | Nonconforming open PR head; preserve |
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
