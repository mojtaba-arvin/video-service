# Licensed codec benchmark corpus governance

This gate is a manifest validator, not a license grant or legal opinion. No media is downloaded, stored or redistributed by the validator.

## Required approval before adding a source

Every licensed source must have:

- Stable source ID, HTTPS source URI without credentials/query/fragment and pinned SHA-256.
- Explicit SPDX license identifier and license URL; custom `LicenseRef-*` licenses also require a pinned license-text URI and SHA-256.
- Rights holder, exact attribution text, acquisition date and optional expiry date.
- Explicit `ci_use_allowed`, `redistribution_allowed` and `derivatives_allowed` decisions.
- Named approver and a durable approval reference at both corpus and source level.
- Asset type and duration for benchmark accounting.

The corpus itself must have `approved_for_ci: true`, an approver and an approval reference. The validator rejects unknown/unlicensed/no-assertion license labels, unapproved CI use, duplicate IDs, unsafe URLs and missing provenance.

## Separation from synthetic fixtures

The JIT CMAF benchmark in PR #320 uses generated synthetic H.264/AAC fixtures. Those fixtures are not a licensed corpus and must not be copied into this manifest as proof of third-party rights. The manifest schema is for sources whose rights have actually been reviewed and approved.

## Validation

```bash
python video-streaming/tools/validate_codec_corpus_manifest.py path/to/codec-corpus-manifest.json
```

The command validates metadata only; it does not fetch the source URI or verify the remote content hash. A separate controlled acquisition job must download to an isolated workspace, verify SHA-256, enforce the source's CI/redistribution terms, and retain an auditable acquisition record before benchmark execution.

## Evidence boundary

A syntactically valid manifest does not prove that the approver had authority, the license is applicable to the asset, or the rights holder consented. Attach the actual grant/contract/legal decision to the approval reference. Keep this issue open until at least one real source has passed that independent review.
