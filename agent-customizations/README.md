# Repository-specific agent customizations

This file records local policy that must remain in force alongside Bootstrap-managed guidance.

## Bootstrap adoption and pull-request merge policy

- Bootstrap Template Update may create a normal destination pull request only.
- Do not enable per-PR Auto-merge for Bootstrap adoption or other repository changes.
- Do not write directly to the default branch, force-push, bypass rulesets, alter repository permissions or secrets, change branch protection, or weaken destination checks.
- Merge only through the repository's normal protected pull-request path after the maintainer has reviewed the exact diff and all required destination checks have passed.
- This local restriction is intentionally stricter than the generic Bootstrap workflow's optional Auto-merge capability.
