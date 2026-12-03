# Maintainer PR branch synchronization

The repository owner can request GitHub's official, non-destructive **Update branch** operation by commenting exactly:

```text
/update-branch
```

The workflow runs only on pull requests targeting `develop`, only for comments authored by the repository owner, and only when the PR is open and its head is a branch in this repository. It fetches the current PR head SHA and sends it as `expected_head_sha` to GitHub's update-branch endpoint, so a concurrent push fails closed instead of being overwritten.

The workflow checks the `develop...head` comparison first and exits successfully when the branch is already current. Otherwise, it creates a merge commit from the current `develop` branch into the PR head. It preserves both histories and does not rebase, squash, force-push, or execute PR code. Fork PRs and PRs targeting other branches are deliberately excluded.

The workflow uses a narrowly scoped `GITHUB_TOKEN` with `contents: write` and `pull-requests: write` only for this maintainer-triggered job. It does not read secrets or check out untrusted code.