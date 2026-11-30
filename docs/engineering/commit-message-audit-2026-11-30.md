# Commit message audit — 2026-11-30

Repository: `mojtaba-arvin/video-service`  
Default branch: `develop`  
Default HEAD audited: `0aed87f2516d63708a9ab49207e002ba31dccc90`  
PR/branch inventory snapshot head: `4de3527b1012a1ba76dd92be272ea1c4e561ff5d` (the audit report commits added afterward are excluded from the 563-entry PR snapshot and are themselves checked by CI).

## Scope and coverage

- Enumerated all **28 branch refs** (including `develop`): 27 topic branches and the protected default branch.
- Enumerated all **27 PRs** associated with those topic branches: 15 open and 12 closed/unmerged.
- Retrieved every PR commit list. All PRs had fewer than 100 commits, so one API page per PR was the complete result. Total: **563 PR commit entries** (entries are not deduplicated across stacked PRs) and **27 PR titles**.
- Enumerated the complete `develop` ancestry: 254 commits on pages 1–3; page 4 returned the terminal empty page.
- No branch, PR base, PR head, commit author, or historical commit was rewritten during the audit.

## Results

| Scope | Inspected | Conforming | Legacy/nonconforming | Unknown |
|---|---:|---:|---:|---:|
| `develop` reachable history | 254 commits | 151 | 103 | 0 |
| PR titles | 27 | 27 | 0 | 0 |
| PR commit entries | 563 | 563 | 0 | 0 |

The PR audit uses the final target-local policy in
[`docs/commit-message-policy.md`](../commit-message-policy.md). The policy includes
repository-observed `ops` and `security` types and narrow multi-parent merge
commit exceptions. This is why the closed, unmerged PR #244's repeated
`ops: consolidate durable dispatch readiness` subjects and PR #245's
two-parent `Merge develop and complete Docker Compose durable dispatch harness`
commit are classified as conforming rather than rejected by a generic
Conventional Commit preset. The repeated identical #244 subjects remain an
editorial quality concern, not a deterministic syntax violation.

## Legacy subjects in protected history

These 103 subjects are reachable from `develop` and therefore already part of
the protected branch's history. They predate the newly established policy.
They are recorded as legacy, not rewritten. Their originating PR/source branch
was not mapped in this audit; the exact commit SHA and current reachability are
known.

| Full commit SHA | Exact subject | Branch/source | Merged/shared status | Safe action |
|---|---|---|---|---|
| `d546607e20ea6fcec4859688ebed9286bcf0b3da` | `Add attempt-scoped CPU and memory cgroup v2 enforcement` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `ead3c17de2f74223f25908f05f2600574b515b41` | `Complete durable VOD execution and artifact foundation` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `de4154f1b590f6e05348e3c8a8afb34c5289fce9` | `Refresh runtime and execution plan status` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `4062b6998b5fd6b1e0bd7b01de900f01f4137663` | `Migrate production container to Python 3.12` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `0ec1a13a4e7a9c1ca2dfcfe1399761ea758a1c1b` | `Add provider-neutral workload classification` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `a2ce4d8afe4d82241025c9bc77e5eb9d08c80803` | `Add versioned creative workflow definition contracts (#153)` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `75f2dc62edcd42ebf22ee86e2235883d6341e8f2` | `rebase Job-scoped secret persistence onto latest develop (#121)` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `c6ab4f9015b202eecf8e19772aead5755c891eae` | `rebase security secret envelope primitives onto develop (#119)` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `37a6bce9e20bdf1cb5b69ca9dca80e4e5b69b3d9` | `Persist VOD workflow state and resource metrics` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `dffdf22b319216b0cdc58138b8b7a6288c070298` | `Enforce VOD package validation and publication invariants` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `ef748a3f6660952642e9f01b3b9affdd825bbcf0` | `Sync backlog, contributor instructions, and CI coverage status (#60)` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `a11dd491e399402e5da0aaed58d89aa521ab72d7` | `Validate thumbnail artifacts before marking tasks complete (#59)` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `9ae98bb2e73d9be0f61db5daed84cd4e97627a8f` | `Replace phased roadmap with an evidence-backed outcome backlog (#58)` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `f5ca803402c802244c345b218f814bd706e85ffa` | `Fix thumbnail scaling and add FFmpeg render integration tests (#57)` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `aaf729943b6d2d318180200bdc7c5518fec9ad5f` | `Replace tracked local env file with a safe template (#56)` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `fd3ef55641cb2fd9456009daf4c9085c9f589c01` | `Establish configuration regression tests and CI baseline (#55)` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `515143bbf451e01e669a1652f1ffde079b74a582` | `add an example` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `f46a4400e2ca2bee36b41974cbcf7fff017cee78` | `add log` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `17c4d17699668fbe371b54b797d6d5f214ec4985` | `remove imports` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `6e25694f676dff92a2e176111e2e540262cb394c` | `add watermark callback` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `60399ff563a3c124d4516023ecd6ff71aaa2d9a4` | `watermark log` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `b93a286087ba37a29e662d4464cf6e0b23bcdc87` | `ffmpeg watermark` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `5bcfcbf5b991c24e05feaa7b7938904c16010b1b` | `🎉 Happy Iranian new year ( Norouz 1400 ) - the repo is ready to use` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `2dbde2ed5789f0303d6e8d07fa0ae23525a1578f` | `revoke jobs or outputs of a job` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `206e021347af01f17fcb429a6e6d8ee134e758be` | `use watermark for some playlists or thumbnails` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `70784359c5ce1aebde49ef93b4baaec5c5330202` | `support watermark` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `352e8491bfa263ec8379e07bc1f0b423fda170c3` | `revoke thumbnails` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `ec7a87bd7a9dadf288c1d14e9bd9713de50ed264` | `update proto` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `e25553eb1717c09fd0fae871fdf13a863e13b842` | `generate thumbnails` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `7f6d9d62203ddd761812676bd0c0e89d57984ecf` | `Update README.md` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `d44228c979159b4e1f02327fd7a2c4dbdedafc94` | `return CPU and memory usage for every output` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `597a1c6bcd88a16efc3848348baf1770020e13f8` | `return every output directory size` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `0137023418e3f3b1f9a582ff01d21a4062c948c9` | `Update README.md` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `8278e037e89bf7bd5140478e98b0cc9144bb943d` | `revoke job outputs` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `b03dadf2ff9b52fdebf31c2aa8b9016b8201f6db` | `returns input informations in job result via FFprobe` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `8a4416320d29abbcf3cd38d2d342722315726636` | `Update README.md` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `1b4945c8f17493acb102c8b3e94772981adcba13` | `Update README.md` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `3bc52f594cd37f29d7dca97042e076f2cc659b77` | `Update README.md` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `33b9f59892fbb6666ce1d3bd33e017eaa9054523` | `Update README.md` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `1b22e80587313ed9e4f0f5a3a7b99e36f09c0d82` | `add ping to wait for dependencies before run the circusd` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `5818cb40830904364f0cf8c5fbd6c4fa2a7cca0a` | `Update README.md` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `cabb1ed8c6390c2f60aef5055f1bb6448ecf40d1` | `update README.md` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `eab2a7f50c04856753e47d47da7ba2d7e0d9c582` | `update readme` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `f2e93ab11044094d612d64aada7e7002a1a06ed6` | `update readme` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `8e246a8110c64f10ade168610b3ce58b4c436fb2` | `update celery tasks` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `e39caecf74715cb1b5c248aadcfc0b5f8c8c3d01` | `handle revoke` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `5e364507619ff0df8182c0cf59db7c668edbe2c0` | `add revoke check` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `b09cbbe899817979beab6aa5c047e6256c328d88` | `add jobs revoke request to gRPC` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `a447135bce1d80ba806ddbc37399c07fc2719252` | `Separate tasks base class into mixins` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `16a549a5ee1dd2cfcb4dbfd1a0a3dd8edc2a0527` | `save FFProbe result on cache` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `d568e02cbe99cfac6d95c32a8df676053ba2319b` | `call webhook and delete downloaded inputs and local outputs` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `43c799f482f7fa573211a646bff6412ec38e4b93` | `cleanup wrong comments` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `cfee06b22159be9d0aaf1da8f282640effa9cddc` | `return progress of every output in gRPC get_results` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `3a2b5019567b0c5b7024a14629cd2a1fa69ffadb` | `add get_result to Streaming class` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `7099a7cdfc2463a0c6c9eaaad38ff4e9ad48d997` | `add mixin to Streaming class` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `ceef1d872c87a13ba35b33c3cb6eb7a026d299de` | `add get_result to .proto file` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `47ea8ecb0ded13ee9dd79d31135eda394fc06fa5` | `track callback progresses of the steps + add redis` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `b689128db154e09d7563362587441fb7b8a8396d` | `grpc request parser and error exceptions, handle BucketAlreadyExist` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `0c3f19de17147e78d2a152127b608c3f072f8f6d` | `update proto + add task flow + parse grpc request` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `9fb964e910b0d9dfdde96679b4625ce9af6522ee` | `add fields to proto + add grpc base exception` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `cdae68d70600ea40c2c606dfd83136798aacbffd` | `add flower + rabbit management. prevent running async method inside the celery task` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `2aa863551897b62b9dda28ac8d052b8402282b54` | `add task mixins to update kwargs by chord and chains args` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `265785a5433d6c777bb10dd19a590d69344820c7` | `to better retry, split the task up into small tasks + add dash task` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `536e803d5818e592dd17bff8cc79ddee5aa6b7f7` | `add methods to base task class` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `ac9c1061a8fa29a32e4faff6b576252d25db4db1` | `add custom task states and auto retry exceptions` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `067e2d9eb16659363e784182a04fa7818c844f54` | `add ffmpeg bin path + ...` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `0f2309ef94bfce17efedb8cb3c65b21f32cbd0da` | `remove prints` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `6e7f70f9b3edc6b90a9637db76b0213b6e769bb7` | `add task_cls to Celery` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `87703a1e3579f02b015456589a4a1088c91679cf` | `trigger task failure signal + exception handler for s3 service + check buckets are exists and add flag to replace the output` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `f837877302e4fd6bb4871d462588df57bec5789f` | `add partial callback to upload all files in the directory to s3` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `bba804b9d87c30f460b771f9f6b3fb7a09dc61ec` | `update readme + comments` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `bb7cecfd03b76c8d38c1053b98c55e3ba88cfcbc` | `pass resolutions and format to celery task and parse them` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `7c6b99fb4be30d004e68aebadef161dde3665e16` | `share input file between streaming tasks to prevent download again + add s3 service and setup tmp path` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `5fdfc9c9ae13509d870a4f904993de61095d6b34` | `some changes` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `ec66ff305b78797f0a87c4aa9c2d13092f9e4d5f` | `update readme` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `77ad7f1372b3e0c6d7356a7f9eca05175df533c5` | `create wrapper class for S3 cloud of ffmpeg_streaming package + utils` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `a5637cb128bc301d4036844255c949954469043c` | `remove unwanted` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `6ab29e8e579aa09601d98021d4d4c7b2ac3cd662` | `add health_servicer to servicers` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `69aaeca0459d3fbb9361acd8da8a73ed54601d9c` | `create grpc server command base class` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `1ba5780cd8a3f86a4a4a9d209fb9342890b6fef9` | `move Streaming servicer class to servicers module` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `26e5082f8666700d74e9ba877c94e3283c2853ce` | `update readme` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `f029cb52ee8fd719f2469006cdbb7c11898da079` | `setup celery + changing structure + some fix` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `49090e6adab6ba9ea5cedc46817d8f4cb7853496` | `fix service name` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `e4c0fca76b025dd7b5b039e8d69a3a1fb3c06b38` | `add local redis and rabbitmq` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `068b4f87dc3d5621ebc9398487952bdda278d469` | `update readme` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `b23efa240977d8bb780cab34c984fcf5d4b4f524` | `add a TODO` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `0c4e5973163bc91450fd2495d38476062f1fb1cb` | `add codegen and update readme` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `5cf8f1c6f15b85c90da96c037397ff8e25e46988` | `add expose and some docker-compose bash` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `85984bb21ef892718668a71bfc6fd327b8d5d405` | `update readme` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `a17cabbc03fd3d74c072d50d1e3e0b6b0a6212ff` | `update readme` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `a0cb08476b3c30bf7a91f4343fa3a920a478a931` | `update readme for grpc command` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `47ef69d48b871ccb901f1c7b99e346bf5d613a98` | `update readme for config circus` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `43334e11d5d7c6036f1098f25e362088bfa98684` | `add *_pb2 files to .gitignore` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `07b280f6578faf28d0b7a87d847714205f6ef207` | `remove *_pb2 files` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `9cfbc69e31a0968f7c3198d1021033062a061f49` | `add circus to run grpc server` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `238cdb762f05f83a3679105d92be797c022d5ea0` | `add gRPC server` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `25f0842efc4b0658f385bda7f0243dba9fe1205e` | `adding grpc code generator command` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `f22613742edc4eaf8f1ef46f91563abe831c92b3` | `add streaming proto file` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `e7c014172fcf688313b246b90b74a37720edc4d1` | `using multi-stage builds` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `b1dc4501173c0ae36b83f1dd723e4833d3033eb2` | `fix symlink to use python 3.10 instead of 3.8.5` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `9ce372ca90bfa0b47e06f5ea26d71126c6d62340` | `add video stream service` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `fcc7d562260dde61e1e7064b12cc5517c96476b1` | `update .gitignore` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |
| `5527b543c447de4ec8c6ccdb6a5ef6e91ed66539` | `Initial commit` | `develop` ancestry; original PR/source branch not mapped | Reachable from protected develop | Preserve; do not rewrite |

## Enforcement controls

- Canonical policy: `docs/commit-message-policy.md`.
- Validator: `scripts/check_commit_message.py`.
- Positive/negative tests: `scripts/test_check_commit_message.py`.
- Aggregate result helper: `scripts/check_commit_message_gate.py`.
- Local hook: `.githooks/commit-msg`, installed per clone with
  `git config core.hooksPath .githooks`. It remains advisory and bypassable.
- PR CI: dedicated `Commit message` job validates the squash PR title and
  every PR commit subject using complete GitHub API pagination. The workflow
  also reruns for PR title edits and all target branches.
- Aggregate: `Commit message` is a dependency of `Quality gates`; a helper
  rejects failure, cancellation, or skipped results on PR events.
- GitHub ruleset: active `Protect develop` (ID `27483712`) requires the
  exact `Quality gates` status check with strict up-to-date checks and squash
  as the allowed merge method. No ruleset mutation was needed.

## Rollout decision

Keep all 103 legacy subjects untouched. The prospective PR gate applies to
new/current PR inputs; the audited open PRs conform to the target-local
contract. PR CI does not prevent arbitrary branch/ref creation, and the local
hook is not server-side enforcement. Required-at-merge enforcement is
established only because the active ruleset requires `Quality gates`.
