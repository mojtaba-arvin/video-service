# Maintainer PR branch synchronization

The repository owner can request a non-destructive branch sync by commenting exactly:

```text
/update-branch
```

The workflow runs only for an open pull request targeting `main` or compatibility `develop`, only for comments authored by the repository owner, and only when the PR head is a branch in this repository. It fetches the current PR head and the PR's exact base branch, verifies that neither moved during the operation, then merges that base branch into the PR branch with a normal two-parent merge commit.

The merge commit uses the maintainer identity from `COMMIT_IDENTITY.md` (`Mojtaba Arvin <m.arvin@live.com>`), so the repository's commit-attribution validator does not need a GitHub Actions bot exception. Existing commits are not amended, rebased, cherry-picked or squashed. The push is a fast-forward from the original PR head; force-push is never used. Conflicts or races fail without pushing.

The workflow checks out the repository's trusted default branch and then fetches only the exact validated PR base (`main` or compatibility `develop`); it never executes PR code. The default `GITHUB_TOKEN` has no permissions. A dedicated GitHub App installation token performs the checkout, API reads and fast-forward push because GitHub rejects workflow-file updates made with the standard Actions token.

Configure the App for this repository only, with exactly these repository permissions:

- **Contents: read and write** — fetch and fast-forward the PR branch.
- **Pull requests: read** — validate the PR state, base and head before and after the merge.
- **Workflows: write** — permit the push when the merge changes files under `.github/workflows/`.

Store the App's Client ID as repository variable `PR_BRANCH_SYNC_APP_CLIENT_ID` and its private key as repository secret `PR_BRANCH_SYNC_APP_PRIVATE_KEY`. Install the App on `mojtaba-arvin/video-service` only. The workflow requests only the three permissions above when minting a short-lived installation token. It fails closed with a configuration error if either variable or secret is missing, or if the installation has not approved the requested permissions. Never put the private key in a variable, workflow file, issue comment or command output.

Fork PRs, closed PRs, the PR's own base branch as a head, malformed refs and PRs targeting branches other than `main` or compatibility `develop` are deliberately excluded. The merge commit continues to use the exact maintainer author and committer identity; the App identity is used only for authentication and does not become the Git commit author or committer.

Because the push is performed by `GITHUB_TOKEN`, GitHub may suppress the follow-on `synchronize` workflow event. After a successful sync, reopen the PR (or otherwise trigger a fresh PR event) to run exact-head CI against the new merge commit.