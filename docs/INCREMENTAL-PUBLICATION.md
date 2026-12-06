# Trusted incremental R2 publication — review / rollout gate

Status: this unlist/presence repair is a review candidate, NOT deployed. The
existing incremental implementation from PR21 is already enabled on main; this
repair does not change its repository variable, production queue, lock, Worker,
D1, package records/versions or DEBs. No live R2 write test was run for this repair.

## Trust and verification contract

- Opt-in `R2_INCREMENTAL_PUBLISH=1` (workflow reads repository variable, default
  `0`). `FORCE_FULL_VERIFY=1` always disables reuse. Scheduled production runs
  force full verification. Forced full runs still emit v2 baseline proofs when
  the feature is opted in; turning the flag off restores the v1/full path.
- `publication-proof-head.json` points to immutable, owner-managed receipt bytes
  by key/hash/commit. v2 receipts embed the exact manifest, catalog/index/Release
  hashes, run/attempt, implementation fingerprint and optional parent reference.
  Verify the authenticated metadata/body of manifest, pointer and every chain
  link. Live manifest must equal the receipt's manifest byte-for-byte. The chain
  is at most eight carry generations followed by a mandatory fresh full baseline.
- Current commit must descend from the receipt commit. GitHub Actions provenance
  must name this workflow, branch, attempt and a successful publisher job; the
  run's event SHA must be an ancestor of the receipt's imported catalog commit.
  Owner metadata alone and Git import alone are never sufficient evidence.
- Unchanged DEB key/hash/size/refs/Git blob + valid historical full authenticated
  AND public hashes + current same-owner, owner-version, metadata and IfMatch
  ETag HEAD permit carry-forward. Every changed/new or still-in-inbox object gets
  current full authenticated and public GET/hash/Git-blob verification. Full GET
  concurrency stays TWO; only carried HEADs fan out to eight.
- Unchanged site assets/projection hashes have the same historical-chain plus
  current conditional HEAD fence (16 HEAD workers, batches of 64). Changed or
  missing details/static assets retain the existing complete reads, owner/CAS
  writer and public full readback. Changed detail publication remains four-way;
  opted-in full baselines also gate these reads in <=64-key batches rather than
  issuing remote Git/lock gates per detail.
- `mode=carried` explicitly records current full-read booleans FALSE and its
  parent manifest hash. Full asset attestations must have both full-read flags
  TRUE. No incremental/no-op run prints `FULL COVERAGE PASS`. Receipt/log
  `verification_summary` distinguishes current full objects/bytes/assets from
  historical carried coverage.
- Gates remain before/after each carry batch, before live index writes, directly
  before Release, and around manifest/receipt/proof-head writes. Lock loss,
  stale HEAD, owner/version changes, 403/network errors and 412 races abort;
  they do not authorize writes or silently downgrade to reuse. Missing, old,
  malformed or hash-inconsistent proof selects the full verifier, not a bypass.
- Deleted/unlisted keys do NOT invalidate the remaining trusted subset. They
  rebuild live indexes/changed assets (never no-op); changed refs still force
  that object full. Incremental paths keep `physical_gc_enabled=false` and never
  DELETE DEBs. In the same authenticated/live-gated mutex section they may only
  journal current presence, cancel restored candidates and conservatively migrate
  legacy GC state; fast absence never starts/increments missing confirmation.
  Existing full-publication GC ownership/grace/receipt fences remain. Every
  coordinated publication (even fast with unchanged presence) persists the new
  raw live manifest SHA in GC wrapper v3 `live_manifest_sha256`. Before live
  replacement the publisher captures the prior manifest's raw-byte SHA. If this
  prior SHA differs from the authenticated state binding, an intervening live
  restore may have failed its journal write: discard ALL old pending clocks and
  confirmations, retaining only already-tracked rows and their actual historical
  present receipts. Full starts fresh absence at now/1; fast does not. Schema 2
  and old schema 3 without a binding use the same one-time conservative reset;
  malformed bindings fail closed. Matching later full audits do not reset again.
  State read403/412, PUT403/412 and ambiguous commits abort without DELETE or
  local success. A non-committed journal is detected next time by the binding;
  a committed journal already canceled restored pending. No history/bucket
  adoption or fabricated current present receipt is used. First baseline still
  tracks only currently referenced objects.
  Interrupted finalization leaves manifest/proof-head mismatch, or unsuccessful
  publisher provenance, requiring a full run next time; that fallback ALONE is
  not continuity proof. Pointer remains the final R2 write
  after GC/presence gates. A live-content observation before that pointer may be
  valid even if the eventual Actions job fails; it is not Actions-success proof.
- No-op means NO rewrite of live indexes, Release or site assets, NOT zero writes:
  authenticated/public index reads, current fences, fresh manifest/immutable
  receipt/proof-head and same-run cleanup evidence are still required. Inbox
  objects are forced full even during no-op; cleanup's strict exact current full
  proof and exact-blob Git CAS are unchanged. Schema 2 is accepted in addition
  to schema 1; carried evidence alone can never authorize inbox deletion.
- Local success artifacts are emitted only after all final gates and owner-checked
  publisher mutex-context exit. A failed rerun first removes old local artifacts.

## Offline validation

Run `python3 scripts/test-incremental-publication.py` (expanded lifecycle suite),
then the existing catalog/publication/detail/cleanup/GC/import suites and:

```
node --test cloudflare/test-stats.mjs cloudflare/test-provenance.mjs scripts/test-detail-ui.mjs
python3 -m compileall -q scripts
git diff --check
```

This is MOCKED operation/byte-equality evidence, not a real R2 latency benchmark.
The 3652-asset test performs exactly 3652 conditional HEADs, zero asset body GETs,
zero PUTs and 116 gate invocations (two per 64-item batch), rather than 7304
per-resource Git/lock gates. New full GETs are separately tested to peak at two.
Full/incremental outputs must have identical Packages/Release/assets and content
identity fields. Entire manifest/receipt bytes intentionally differ because they
truthfully carry timestamps, history, GC policy and current-vs-carried evidence.

## Performance model (not a speed guarantee)

Observed incident: 1657 old records / 1625 unique DEBs / 4,011,909,224 bytes and
3652 detail assets; the next batch added 12 DEBs / 25,261,010 bytes. Every upload
previously reread the whole archive from BOTH authenticated and public endpoints,
plus all detail bodies; Release latency was 47m12s for the reported batch.

Expected warm-path work is `O(N current HEADs + delta full bytes + delta assets)`:
roughly 1637 conditional archive HEADs and 3652+ asset HEADs, two full reads only
for new/changed/still-in-inbox archives and changed assets, plus small indexes
and at most nine receipt bodies. With those old objects eligible, archive body
traffic falls from approximately 8.02GB to 50.5MB for this batch (~99.37% less).
HEAD RTT, bounded thread pools, 116 detail batch gates, proof-chain bytes, build,
public rate limits and cleanup remain real costs. No-op still scans HEADs; it is
not O(1). A first migration, missing proof, rollback, depth exhaustion,
implementation change, or daily full audit is intentionally still expensive.
Full archive reads now gate before/after batches of <=2 objects and <=64 MiB
catalog bytes (a larger single object travels alone), with only two full-read
workers. Carry HEAD misses retry in that two-worker lane, not eight HEAD workers.
A stale head or lost lock prevents the next batch and live publication. Blocking
in-flight I/O is not preempted; existing curl `--max-time 1800`, retry settings and
SDK timeouts remain. This is a bounded request/byte scheduling guarantee, not a
seconds-level wall-clock deadline.

Target for separately approved live trials: last upload -> Release <=10min and
cleanup <=12min; measure p50/p95 across repeated trials before promising it.

## Isolated live trial — approval required BEFORE writes

Nothing below has been executed. The current general `catalog-e2e.py` is NOT an
incremental benchmark: several publishes in one unfinished job cannot reuse a
receipt because prior publisher-success provenance is deliberately mandatory.
Do not mock `succeeded()` in a real benchmark or claim that same-job runs prove
warm reuse. A stage-specific isolated workflow/driver must be reviewed/prepared
before dispatch; this PR does not silently add a credentialed benchmark runner.

Proposed exact scope (replace date/nonce ONCE, then approve the literal values):

- Branch `catalog-e2e/incremental-20261202-<nonce>` only.
- Prefix `catalog-e2e/incremental-20261202-<nonce>/` only; owner
  `mowang7426/mowang-catalog-e2e`.
- Canonical public base
  `https://pub-f47a5a9b45724684be0f3f006e95e609.r2.dev/catalog-e2e/incremental-20261202-<nonce>`.
- Allowed after approval: create isolated Git refs/fixture catalog and script-free
  DEBs, conditional R2 fixture/claim/index/manifest/receipt/proof-head PUTs only in
  that prefix, ephemeral scope mutex acquire/release, isolated-branch exact Git
  inbox cleanup CAS after its successful publisher job. No production `repo/`
  writes, no production dispatch, no Worker/D1 changes, no lock takeover, no DEB
  deletion/GC. Preserve fixture R2 objects; any later cleanup needs new approval.
- The existing strict isolated_scope/ref/event/owner/base checks MUST be used;
  never repoint production `R2_PUBLIC_BASE_URL` to a test URL to bypass them.

Required independent successful workflow runs, not four calls inside one job:

1. Small smoke full baseline with two archives, committed projection assets and
   a retained `debs/README.md`, then real downstream exact-blob inbox cleanup.
2. A new run on its descendant isolated branch: add one/new 12 archives, run the
   actual importer CAS, publisher and cleanup. Verify old/current fence counts,
   current full counts, public full GET failures, owner/ETag fences, and Release
   gate ordering. The previous publisher must already have succeeded.
3. Next run with unchanged catalog and empty inbox: prove no-op; live index,
   Release and asset PUT counts must be zero, but fresh receipt + cleanup remain.
4. Same fixture, FORCE_FULL_VERIFY=1: compare Packages, Release (freeze build
   timestamp for deterministic comparison) and every asset hash; compare content
   identity manifest fields, not inherently different proof/manifest bytes.
5. Repeat at ~1657 old records / 1625 old objects / ~4.01GB + new 12/~25MB and
   ~3652 assets only after separately approving fixture transfer/storage volume.
   Keep cold-baseline time separate from warm-delta/no-op elapsed times.
6. Isolated adverse trials: missing/corrupt receipt, unsuccessful previous job,
   rollback/unlist, foreign owner, metadata-only race, 412, public GET failure,
   stale branch/lost mutex, interrupted proof-head and deferred GC. Never damage
   production objects to test these cases.

Archive CI/run URLs, mode and verification_summary, byte/request counts, phase
elapsed times, original/live public hashes, and cleanup exact-blob results.
Public-read-only checks alone do not count as the real incremental R2 write test.

## Production authorization boundary

This PR being open/green is NOT rollout authorization. Merge/deploy, setting
repository variable `R2_INCREMENTAL_PUBLISH=1`, first full v2 baseline, and a warm
production trial each need explicit approval after isolated results are reviewed.
No merge, production dispatch/cancel/disable, repository-variable change, forced
unlock, manual DEB removal, GC-plan approval, Worker/D1/package/version change is
authorized by local tests or this document. Rollback is feature flag OFF or an
approved force-full run, not editing/deleting remote proof/lock objects.
