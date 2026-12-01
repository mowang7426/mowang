# Verified detail-asset reuse candidate (draft; never deployed)

## Scope and invariants

Based on main `b953a346a9adeb2d4784b20387ad86e86dcece42` (1643 catalog records; deterministic projection: 3649 assets, 17,925,431 bytes). This is a branch/PR candidate only. No production cancellation, dispatch, merge, lock deletion, index repair, Worker/D1 change, or DEB download is part of this change.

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

Local fifteen-suite Python regression baseline plus 29 new tests: 310 tests. The read-only PR CI runs the new suite explicitly. Offline mocked tests do not establish real R2 conditional-HEAD support or production latency: that behavior requires a separately authorized isolated end-to-end test before deployment. No unsupported conditional operation is silently ignored; it fails the candidate closed.

No cross-object atomicity is introduced. There is still a last-check-to-next-operation boundary under the existing shared mutex, as with the original publisher. A non-cooperating writer can mutate objects after a successful fence; no finite readback can eliminate that risk. ETag ABA with restored identical bytes is not version-history detection. Metadata is rechecked, but this is not Object VersionId retention. CDN mixed-generation windows and root index multi-object writes remain separate concerns.

## Repeated push / pending queue deduplication: design only

Do not change production concurrency, freshness, workflow triggers, import CAS or lock semantics in this candidate. Event SHA is not necessarily the imported catalog SHA; a pending run may contain new inbox uploads. `cancel-in-progress`, skipping because run.updated_at is old, or comparing only event/tree SHA risks dropping uploads or invalidating the active publisher.

A future design could, **after the normal mutex acquisition and inbox import CAS**, compare the actual selected commit, validated catalog/projection hashes, current live index generation and a trusted successful receipt bound to all of them. Only a fully proven no-new-upload/no-change generation could be considered duplicate, and it must still preserve the existing freshness, lock and required object/index/receipt verification contract. A commit-only shortcut is insufficient, and an updated template at stable paths must invalidate the fingerprint. Definition of receipt behavior, source SHA pinning, race proofs, import conflict tests and interrupted-publication recovery are prerequisites. This is not implemented here because it touches new-upload safety and scheduling authorization.
