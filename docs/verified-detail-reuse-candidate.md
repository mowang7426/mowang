# Verified detail-asset reuse and bounded publication (not yet deployed)

## Scope and invariants

Based on main `b953a346a9adeb2d4784b20387ad86e86dcece42` (1643 catalog records; deterministic projection: 3649 assets, 17,925,431 bytes). This remains a branch/PR candidate, not a production deployment. No production cancellation, production dispatch, merge, lock deletion, index repair, Worker/D1 change, or DEB download is part of this change. Separately scoped dispatch-only scratch verification is documented below.

Only keys returned by the existing strict committed `catalog-projection.verify()` in the selected generation may take the new path. An independent `depictions/auto/` namespace and exact expected SHA256/size check are also required by the helper. Root Packages*, Release, snapshots, manifest, immutable receipt, DEB validation, author-provided depiction files outside the generated namespace, and other assets retain their existing paths. No previous manifest, HTTP HEAD alone, ETag alone, or metadata equality authorizes reuse.

**These detail paths are not all content-addressed.** A record-derived HTML/Sileo path can change when the reviewed template, CSS, JS, or rendering changes, without a different record id. `mapping.json`, package mappings, generated index, CSS and JS have explicitly stable mutable paths. External author URLs/assets are neither immutable nor transitively verified by this feature; no such claim is made. Even an unchanged URL is therefore read and compared in full for each publication.

## Algorithm

1. Validate candidate against this generation's verified projection SHA256 and size. Run the existing freshness + shared-lock ownership gate.
2. Authenticated full S3 GET: bind full body, ContentLength, owner/version metadata, SHA256/size metadata and ETag to **the same response**. Close the body even if reading fails.
3. Foreign/missing owner or owner-version is fatal, even for byte-identical data. Non-404 access/transport/read errors are fatal.
4. On absent object, different bytes, or wrong owned SHA/size metadata: run another gate and invoke the original `put_verify` CAS writer, including its independent GET/HEAD, conditional PUT and complete authenticated/public readback. A bad observation never authorizes a skip. This conservative fallback intentionally costs one extra GET; it does not reuse an observation across the original writer's CAS boundary.
5. For an unchanged candidate require byte equality, computed SHA256 and actual length, GET ContentLength, all expected metadata, and a nonempty ETag. Full public GET via the existing public routing function must also match bytes, computed SHA256 and length. Public mismatch/access failure is fatal, not a reason to suppress an error by uploading.
6. Conditional S3 HEAD `IfMatch=<GET ETag>` fences content replacement during the public read. Require returned ETag, ContentLength, owner/version and SHA/size metadata to still match. This catches metadata-only owner changes even when a provider retains the same content ETag. Conditional/access errors fail closed.
7. Run the freshness + shared-lock gate again, then and only then log `Reused and S3/public verified`.

The final HEAD is a change fence, **not** a substitute for the authenticated full GET. SHA256 remains the integrity check; ETag is a concurrency token, not a content digest assumption. The publisher still finishes all assets before the PR19 contiguous live Packages* group and Release-last segment. Post-Release public index reads, manifest, receipt, complete DEB validation and existing GC gates are unchanged.

## Operation budget (per already-owned, byte-identical candidate)

| Operation | Original asset path | Reuse candidate |
| --- | ---: | ---: |
| Asset S3 GET | 2 | 1 |
| Asset S3 HEAD | 2 | 1 (conditional fence) |
| Asset S3 PUT | 1 | 0 |
| Full public GET | 1 | 1 |
| Freshness/lock gate | 1 | 2 |
| Shared-lock S3 GET inside gates | 1 | 2 |
| `git ls-remote` inside freshness | 1 | 2 |

Asset-only S3 calls: 5 -> 2. Including shared-lock reads: 6 -> 4, saving **2 S3 calls**, not 3, plus one extra git freshness request per reused asset. Public reads and public bytes are not reduced. Authenticated asset bytes read drop from 2S to S, and repeated upload S is eliminated. For N unchanged eligible assets: save N PUT + N asset GET + N HEAD; add N lock GET + N git freshness checks. The maximum current-projection bound N=3649 is not a measured reuse count: at that bound, 3649 PUT, 3649 asset GET, 3649 HEAD are avoided, 3649 lock GET and 3649 git checks added, net 7298 fewer S3 calls. Changed/missing assets use full original verification plus the extra conservative observation/gate; they can be slower.

No elapsed-time guarantee follows from operation counts. S3/public/gateway latency, git freshness checks, retries, runner load, mandatory DEB verification, catalog projection, index/receipt publication and the active production queue remain relevant. In particular this candidate cannot accelerate an already-running production process because it is not deployed.

## Tests and limitations

New offline tests cover exact original/reuse operation counts (including gate cost), full bytes despite matching metadata, owner/version mismatch, changed stable-path bytes, missing/wrong SHA/size, missing object, authenticated/public errors, conditional HEAD failures, same-length corruption, stream failure/close, truncation, missing ETag, GET-to-public and public-to-HEAD content races, metadata-only races, final freshness/lock failures and fallback CAS conflict. Catalog orchestration tests verify strict eligible-key routing, non-generated author assets retaining PUT, full DEB proof and receipt/manifest generation, asset-before-index order, and no live indexes/manifest/receipt on reuse failure. PR19 compressed-index/Release failure regressions are retained.

Local fifteen-suite Python regression baseline plus 32 new tests: 313 tests. The read-only PR CI runs the new suite explicitly. Offline mocked tests alone do not establish R2 behavior; the independently scoped real R2 checks below now provide conditional-HEAD and limited latency evidence. No unsupported conditional operation is silently ignored; it fails the candidate closed.

No cross-object atomicity is introduced. There is still a last-check-to-next-operation boundary under the existing shared mutex, as with the original publisher. A non-cooperating writer can mutate objects after a successful fence; no finite readback can eliminate that risk. ETag ABA with restored identical bytes is not version-history detection. Metadata is rechecked, but this is not Object VersionId retention. CDN mixed-generation windows and root index multi-object writes remain separate concerns.

## Bounded publication and real R2 evidence (2026-12-02 Beijing)

The serial reuse-only proof exposed a modest benefit after including the extra git/lock gate: on one 8 KiB owned scratch object, five alternating samples per mode measured original median 4.451142 s versus reuse median 3.961870 s, **10.99% lower**, with substantial variance (reuse 2.718–6.177 s). This is not a large-delay fix by itself and must not be described as one. Run [46688845282](https://github.com/mowang7426/mowang/actions/runs/46688845282) succeeded using the unmodified PR20 helper; real R2 accepted matching conditional HEAD and rejected a deliberately wrong ETag with HTTP412. Changed-owned and absent-object paths completed the original CAS/write/full-readback fallback. Scratch scope: `catalog-e2e/reuse-proof-20261202/`.

To address the dominant serial network latency, only strictly projected generated detail keys now run in a **fixed four-worker pool, four-item batches**. Every item still calls the same helper with both git freshness/shared-lock gates and every authenticated/public byte check and final conditional HEAD. The verified dictionary supplies unique paths; threads never write the same key. Non-generated author assets remain serial original writers. There is no concurrency change to production runs, mutexes, import, DEB proofs, snapshots, live indexes, Release, manifest, receipt or physical GC. The current batch fully joins before the next batch; any exception prevents later batches and all live-index/receipt publication. At most three peer detail operations can finish after another item fails; these are only owned non-index assets and never authorize a receipt. No verification or cleanup gate is omitted.

New tests prove four distinct workers actually overlap without duplicate keys, a failing first batch never submits later batches or writes root indexes, and real helper execution retains exactly two gates per eligible asset while non-generated assets keep their original gate. Existing pipeline tests continue proving failure blocks Release/manifest/receipt and full DEB attestation remains present.

Independent real R2 run [46690001713](https://github.com/mowang7426/mowang/actions/runs/46690001713) succeeded on scratch scope `catalog-e2e/reuse-bounded-20261202/`, using publisher SHA256 `c90331c386fdf5e69f9050d2b40c5fd2dedd7f3f84541fcdb175f2ee98f7d924`. Eight distinct owned 8 KiB objects, two rounds with order reversed, all real git/lock gates and full S3/public verification included:

| Round | Original serial full writer | Bounded reuse, four workers |
| --- | ---: | ---: |
| 1 | 25.384551 s | 3.713708 s |
| 2 (reverse order) | 22.365205 s | 3.866366 s |
| Median | 23.874878 s | 3.790037 s |

This small experiment measured **84.13% less asset-stage wall time (6.30x)**, not a production SLA or complete-publication speedup. It cannot change the already-running production process, DEB verification costs, queue wait, CDN cache behavior or failures. Scratch prefixes were audited empty/owned before writes, production `repo/` was never mutated, no DEB was downloaded, and **zero objects were deleted**; uniquely scoped objects and evidence locks were retained deliberately. The independent test workflows have dispatch-only concurrency groups and cannot cancel or block production. Production deployment remains gated on the naturally drained production queue, current main/catalog preservation, newest PR CI and the existing full publish/receipt/cleanup chain.

## Repeated push / pending queue deduplication: design only

Do not change production concurrency, freshness, workflow triggers, import CAS or lock semantics in this candidate. Event SHA is not necessarily the imported catalog SHA; a pending run may contain new inbox uploads. `cancel-in-progress`, skipping because run.updated_at is old, or comparing only event/tree SHA risks dropping uploads or invalidating the active publisher.

A future design could, **after the normal mutex acquisition and inbox import CAS**, compare the actual selected commit, validated catalog/projection hashes, current live index generation and a trusted successful receipt bound to all of them. Only a fully proven no-new-upload/no-change generation could be considered duplicate, and it must still preserve the existing freshness, lock and required object/index/receipt verification contract. A commit-only shortcut is insufficient, and an updated template at stable paths must invalidate the fingerprint. Definition of receipt behavior, source SHA pinning, race proofs, import conflict tests and interrupted-publication recovery are prerequisites. This is not implemented here because it touches new-upload safety and scheduling authorization.
