# Maintainer PR branch synchronization

The repository owner can request a non-destructive branch sync by commenting exactly:

```text
/update-branch
```

The workflow runs only for an open pull request targeting `develop`, only for comments authored by the repository owner, and only when the PR head is a branch in this repository. It fetches the current PR head and `develop`, verifies that neither moved during the operation, then merges `develop` into the PR branch with a normal two-parent merge commit.

The merge commit uses the maintainer identity from `COMMIT_IDENTITY.md` (`Mojtaba Arvin <m.arvin@live.com>`), so the repository's commit-attribution validator does not need a GitHub Actions bot exception. Existing commits are not amended, rebased, cherry-picked or squashed. The push is a fast-forward from the original PR head; force-push is never used. Conflicts or races fail without pushing.

The workflow checks out only the trusted `develop` branch and never executes PR code. It uses a narrowly scoped `GITHUB_TOKEN` with `contents: write` and `pull-requests: read`; it does not read secrets. Fork PRs, closed PRs, `develop` itself as a head, malformed refs and PRs targeting other branches are deliberately excluded.

Because the push is performed by `GITHUB_TOKEN`, GitHub may suppress the follow-on `synchronize` workflow event. After a successful sync, reopen the PR (or otherwise trigger a fresh PR event) to run exact-head CI against the new merge commit.