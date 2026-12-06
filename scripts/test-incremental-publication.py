#!/usr/bin/env python3
"""Offline adversarial receipt-chain and publisher tests. NEVER calls real R2/API.

Operation budgets are simulations, not latency or live isolated-E2E claims.
"""
import collections
import contextlib
import copy
import importlib.util
import io
import json
import os
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from botocore.exceptions import ClientError


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


fixture = module('incremental_fixture', 'test-catalog-publication.py')
p = fixture.p
m = p.catalog_publication
inc = p.incremental
cleanup = module('incremental_cleanup', 'cleanup-inbox.py')
BASE = fixture.BASE
ASSET = 'assets/banner.png'
DATA = b'original banner'


def error(status):
    return ClientError({'ResponseMetadata': {'HTTPStatusCode': status}}, 'test')


class S3(fixture.MemoryS3):
    """Metadata/body/ETag observations plus enforced conditional HEADs."""
    def __init__(self):
        super().__init__()
        self.ops = collections.Counter()
        self.get_keys = []
        self.head_keys = []

    def get_object(self, Bucket, Key):
        self.ops['GET'] += 1
        self.get_keys.append(Key)
        result = super().get_object(Bucket=Bucket, Key=Key)
        result.update(super().head_object(Bucket=Bucket, Key=Key))
        return result

    def head_object(self, Bucket, Key, **kw):
        self.ops['HEAD'] += 1
        self.head_keys.append(Key)
        result = super().head_object(Bucket=Bucket, Key=Key)
        if kw.get('IfMatch') and kw['IfMatch'] != result['ETag']:
            raise error(412)
        return result

    def put_object(self, **kw):
        self.ops['PUT'] += 1
        return super().put_object(**kw)

    def reset_counts(self):
        self.ops.clear()
        self.get_keys.clear()
        self.head_keys.clear()
        self.puts.clear()
        self.deleted.clear()


def stamp(s3, key, data):
    s3.data[key] = data
    s3.meta[key] = {'owner': p.OWNER, 'owner-version': '1',
                    'size': str(len(data)), 'sha256': p.sha(data)}


class Harness(unittest.TestCase):
    def setUp(self):
        self.f = fixture.Pipeline('test_empty_inbox_publishes_complete_catalog_and_receipt')
        self.f.setUp()
        self.s = S3()
        self.s.data = copy.deepcopy(self.f.s.data)
        self.s.meta = copy.deepcopy(self.f.s.meta)
        self.f.s = self.s
        Path('_site/assets').mkdir()
        Path('_site', ASSET).write_bytes(DATA)
        self.env = patch.dict(os.environ, {'R2_INCREMENTAL_PUBLISH': '1', 'FORCE_FULL_VERIFY': '0'})
        self.env.start()
        self.provenance = patch.object(inc, 'succeeded')
        self.succeeded = self.provenance.start()
        self.counter = 100

    def tearDown(self):
        self.provenance.stop()
        self.env.stop()
        self.f.tearDown()

    def run_publish(self, failure=None):
        self.counter += 1
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.f.run_pipeline(failure=failure, run_id=str(self.counter))
        self.output = output.getvalue()
        self.proof = json.loads(Path('r2-publication-receipt.json').read_bytes())
        return self.proof

    def baseline(self):
        proof = self.run_publish()
        self.assertEqual(proof['schema'], 2)
        self.assertEqual(proof['verification_mode'], 'full')
        self.assertEqual(proof['depth'], 0)
        self.assertIn('FULL COVERAGE PASS', self.output)
        self.assertIn(inc.POINTER, self.s.data)
        self.s.reset_counts()
        return proof

    def load(self, commit=None, previous=None, raw=None):
        raw = self.s.data[p.MANIFEST] if raw is None else raw
        previous = json.loads(raw) if previous is None else previous
        return inc.load(self.s, 'bucket', p.OWNER, BASE, previous,
                        commit or self.f.head, 'main', raw)

    def rewrite_head_proof(self, mutate):
        pointer = json.loads(self.s.data[inc.POINTER])
        key = pointer['receipt']['key']
        proof = json.loads(self.s.data[key])
        mutate(proof)
        raw = p.payload(proof)
        stamp(self.s, key, raw)
        pointer['receipt']['sha256'] = p.sha(raw)
        stamp(self.s, inc.POINTER, p.payload(pointer))


class Pipeline(Harness):
    def test_full_baseline_then_noop_carries_without_archive_or_asset_get(self):
        old = self.baseline()
        proof = self.run_publish()
        self.assertTrue(proof['no_op'])
        self.assertEqual(proof['depth'], 1)
        self.assertEqual(proof['parent_receipt']['commit'], old['commit'])
        self.assertIn('INCREMENTAL NO-OP PASS', self.output)
        self.assertNotIn('FULL COVERAGE PASS', self.output)
        for key in old['manifest']['objects']:
            self.assertNotIn(key, self.s.get_keys)
            self.assertIn(key, self.s.head_keys)
            self.assertFalse(proof['verified_objects'][key]['full_get_hash_verified'])
            self.assertFalse(proof['object_attestations'][key]['public_full_get_verified'])
        self.assertNotIn(ASSET, self.s.get_keys)
        self.assertFalse(proof['asset_attestations'][ASSET]['s3_full_get_verified'])
        self.assertFalse(set(self.s.puts) & {'Packages', 'Release', ASSET})
        self.assertIn(p.MANIFEST, self.s.puts)  # no-op still emits SAME-RUN cleanup evidence
        self.assertEqual(self.s.deleted, [p.LOCK])
        self.assertEqual(proof['verification_summary']['objects_full_now'], 0)
        self.assertEqual(proof['verification_summary']['objects_carried'], 2)
        self.assertEqual(proof['verification_summary']['assets_carried'], 1)
        self.assertFalse(proof['manifest']['physical_gc_enabled'])

    def test_last_pointer_failure_leaves_no_local_success_and_forces_full(self):
        self.baseline()
        writer = p.put_verify
        def fail_pointer(s3, bucket, base, key, *args, **kw):
            if key == inc.POINTER:
                raise RuntimeError('lost lock before proof-head commit')
            return writer(s3, bucket, base, key, *args, **kw)
        with patch.object(p, 'put_verify', side_effect=fail_pointer):
            with self.assertRaises(RuntimeError):
                self.run_publish()
        self.assertFalse(Path('r2-publication-receipt.json').exists())
        self.assertFalse(Path('r2-publication-result.json').exists())
        self.assertIsNone(self.load())
        self.run_publish()
        self.assertEqual(self.proof['verification_mode'], 'full')

    def test_lost_mutex_during_carry_fails_before_release(self):
        self.baseline()
        import r2_shared_lock
        original = r2_shared_lock.Mutex.verify
        calls = [0]
        def lost(mutex):
            calls[0] += 1
            if calls[0] >= 3:
                raise RuntimeError('lost shared mutex')
            return original(mutex)
        with patch.object(r2_shared_lock.Mutex, 'verify', new=lost):
            with self.assertRaises(RuntimeError):
                self.run_publish()
        self.assertNotIn('Release', self.s.puts)
        self.assertFalse(Path('r2-publication-receipt.json').exists())

    def test_foreign_live_manifest_metadata_fails_before_release(self):
        self.baseline()
        self.s.meta[p.MANIFEST]['owner'] = 'foreign'
        with self.assertRaises(PermissionError):
            self.run_publish()
        self.assertNotIn('Release', self.s.puts)

    def test_incremental_and_forced_full_preserve_all_published_bytes(self):
        self.baseline()
        self.run_publish()
        incremental = self.proof
        live = {k: self.s.data[k] for k in ['Packages', 'Release', ASSET]}
        with patch.dict(os.environ, {'FORCE_FULL_VERIFY': '1'}):
            full = self.run_publish()
        self.assertEqual(full['schema'], 2)
        self.assertEqual(full['depth'], 0)
        self.assertIsNone(full['parent_receipt'])
        self.assertEqual(full['verification_mode'], 'full')
        self.assertEqual(live, {k: self.s.data[k] for k in live})
        # Timestamps/history/GC/evidence intentionally differ; content identities do not.
        for field in ['objects', 'files', 'catalog_sha256', 'index_sha256', 'release_sha256', 'site_assets']:
            self.assertEqual(incremental['manifest'][field], full['manifest'][field])
        self.assertIsNotNone(self.load())  # full audit seeds the next fast path

    def test_changed_asset_fully_reads_and_publishes_before_release(self):
        self.baseline()
        Path('_site', ASSET).write_bytes(b'changed banner')
        proof = self.run_publish()
        self.assertFalse(proof['no_op'])
        self.assertEqual(proof['asset_attestations'][ASSET]['mode'], 'full')
        self.assertTrue(proof['asset_attestations'][ASSET]['public_full_get_verified'])
        self.assertIn(ASSET, self.s.get_keys)
        self.assertLess(self.s.puts.index(ASSET), self.s.puts.index('Release'))

    def test_missing_asset_is_repaired_with_full_reads(self):
        self.baseline()
        self.s.data.pop(ASSET)
        proof = self.run_publish()
        self.assertEqual(proof['asset_attestations'][ASSET]['mode'], 'full')
        self.assertEqual(self.s.data[ASSET], DATA)

    def test_new_object_has_full_proof_while_old_objects_carry(self):
        old = self.baseline()
        record = fixture.record(b'fixture-new', 3)
        Path('packages', record['id'] + '.json').write_bytes(m.c.encoded(record))
        self.f.ledger['processed'][m.c.source_token(record['source'])] = m.c.ledger_row(record)
        Path('catalog-state/processed.json').write_bytes(m.c.encoded(self.f.ledger))
        self.f.commit()
        stamp(self.s, record['object_key'], b'fixture-new')
        proof = self.run_publish()
        self.assertEqual(proof['verification_mode'], 'incremental')
        self.assertTrue(proof['verified_objects'][record['object_key']]['full_get_hash_verified'])
        self.assertIn(record['object_key'], self.s.get_keys)
        for key in old['manifest']['objects']:
            self.assertNotIn(key, self.s.get_keys)
            self.assertEqual(proof['verified_objects'][key]['mode'], 'carried')

    def test_same_run_inbox_proof_still_authorizes_exact_cleanup(self):
        self.baseline()
        Path('debs').mkdir()
        Path('debs/source1.deb').write_bytes(b'fixture-1')
        self.f.git('add', 'debs')
        self.f.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                   'commit', '-qm', 'duplicate inbox transport')
        self.f.head = self.f.git('rev-parse', 'HEAD')
        proof = self.run_publish()
        proof['_owner'] = p.OWNER
        rows, _ = cleanup.candidates(self.f.records, self.f.ledger,
                                     m.c.tree_snapshot('.', self.f.head), proof, set())
        self.assertEqual(len(rows), 1)
        self.assertTrue(proof['no_op'])
        self.assertTrue(proof['verified_objects'][rows[0]['object_key']]['full_get_hash_verified'])
        forged = copy.deepcopy(proof)
        key = rows[0]['object_key']
        forged['verified_objects'][key]['full_get_hash_verified'] = False
        with self.assertRaises(ValueError):
            cleanup.candidates(self.f.records, self.f.ledger,
                               m.c.tree_snapshot('.', self.f.head), forged, set())

    def test_unlist_delta_carries_remaining_objects_and_retains_r2_deb(self):
        old = self.baseline()
        removed = self.f.records[1]
        ledger = Path('catalog-state/processed.json').read_bytes()
        gc_before = self.s.data['physical-gc-state-v2.json']
        Path('packages', removed['id'] + '.json').unlink()
        self.f.commit()
        proof = self.run_publish()
        self.assertEqual(proof['verification_mode'], 'incremental')
        self.assertIn('INCREMENTAL UNLIST DELTA', self.output)
        self.assertFalse(proof['no_op'])
        self.assertFalse(proof['manifest']['physical_gc_enabled'])
        self.assertNotIn(removed['object_key'], proof['manifest']['objects'])
        self.assertIn(removed['object_key'], self.s.data)
        self.assertEqual(self.s.deleted, [p.LOCK])
        gc_after=json.loads(self.s.data['physical-gc-state-v2.json'])
        self.assertEqual(gc_after['engine'],json.loads(gc_before)['engine'])
        self.assertEqual(gc_after['live_manifest_sha256'],p.sha(self.s.data[p.MANIFEST]))
        self.assertIn('physical-gc-state-v2.json',self.s.puts)
        self.assertEqual(Path('catalog-state/processed.json').read_bytes(), ledger)
        self.assertIn(old['commit'], [h['commit'] for h in proof['manifest']['history']])
        self.assertIn('Packages', self.s.puts)
        self.assertIn('Release', self.s.puts)
        self.assertNotIn(ASSET, self.s.get_keys)
        self.assertEqual(proof['verification_summary']['objects_full_now'], 0)
        self.assertEqual(proof['verification_summary']['objects_carried'], 1)
        for key in old['manifest']['objects']:
            self.assertNotIn(key, self.s.get_keys)
        self.assertEqual(self.s.data['Packages'], m.c.publication_render([self.f.records[0]]))
        self.assertIsNotNone(self.load())  # New subset proof also validates as a parent.

    def test_stale_head_stops_before_release_or_success_artifact(self):
        self.baseline()
        with self.assertRaises(RuntimeError):
            self.run_publish('race')
        self.assertNotIn('Release', self.s.puts)
        self.assertFalse(Path('r2-publication-receipt.json').exists())

    def test_foreign_asset_owner_fails_without_release(self):
        self.baseline()
        self.s.meta[ASSET]['owner'] = 'foreign'
        with self.assertRaises(PermissionError):
            self.run_publish()
        self.assertNotIn('Release', self.s.puts)
        self.assertFalse(Path('r2-publication-receipt.json').exists())

    def test_asset_replacement_etag_race_fails_closed(self):
        self.baseline()
        stamp(self.s, ASSET, b'concurrent replacement')
        with self.assertRaises(ClientError):
            self.run_publish()
        self.assertNotIn('Release', self.s.puts)
        self.assertNotIn(ASSET, self.s.puts)

    def test_noop_public_index_error_never_emits_success(self):
        self.baseline()
        with self.assertRaises(ValueError):
            self.run_publish('public-index')
        self.assertFalse(Path('r2-publication-receipt.json').exists())
        self.assertNotIn(inc.POINTER, self.s.puts)


class ReceiptChain(Harness):
    def setUp(self):
        super().setUp()
        self.baseline()

    def test_valid_root_loads_with_exact_manifest_binding(self):
        self.assertIsNotNone(self.load())
        self.succeeded.assert_called_once()

    def test_valid_multigeneration_chain(self):
        self.run_publish()
        self.run_publish()
        self.assertEqual(self.load()['depth'], 3)

    def test_opt_out_and_force_full_do_not_read_proof_pointer(self):
        for env in [{'R2_INCREMENTAL_PUBLISH': '0'}, {'FORCE_FULL_VERIFY': '1'}]:
            with self.subTest(env=env), patch.dict(os.environ, env):
                self.s.reset_counts()
                self.assertIsNone(self.load())
                self.assertNotIn(inc.POINTER, self.s.get_keys)

    def test_missing_pointer_falls_back(self):
        self.s.data.pop(inc.POINTER)
        self.assertIsNone(self.load())

    def test_missing_receipt_falls_back(self):
        key = json.loads(self.s.data[inc.POINTER])['receipt']['key']
        self.s.data.pop(key)
        self.assertIsNone(self.load())

    def test_receipt_content_address_tamper_falls_back(self):
        pointer = json.loads(self.s.data[inc.POINTER])
        pointer['receipt']['sha256'] = '0' * 64
        stamp(self.s, inc.POINTER, p.payload(pointer))
        self.assertIsNone(self.load())

    def test_live_manifest_not_equal_proof_falls_back(self):
        manifest = json.loads(self.s.data[p.MANIFEST])
        manifest['published_at'] += 1
        self.assertIsNone(self.load(raw=p.payload(manifest)))

    def test_foreign_pointer_owner_is_fatal(self):
        self.s.meta[inc.POINTER]['owner'] = 'foreign'
        with self.assertRaises(PermissionError):
            self.load()

    def test_foreign_receipt_owner_is_fatal(self):
        key = json.loads(self.s.data[inc.POINTER])['receipt']['key']
        self.s.meta[key]['owner-version'] = '2'
        with self.assertRaises(PermissionError):
            self.load()

    def test_network_or_access_error_is_not_missing_evidence(self):
        for status in [403, 429, 500]:
            with self.subTest(status=status), patch.object(self.s, 'get_object', side_effect=error(status)):
                with self.assertRaises(ClientError):
                    self.load()

    def test_metadata_hash_error_falls_back(self):
        self.s.meta[inc.POINTER]['sha256'] = '0' * 64
        self.assertIsNone(self.load())

    def test_invalid_bindings_and_incomplete_evidence_fall_back(self):
        key = next(iter(self.proof['verified_objects']))
        mutations = [
            lambda x: x.update(schema=1),
            lambda x: x.update(success=False),
            lambda x: x.update(base='https://foreign.invalid'),
            lambda x: x.update(implementation_sha256='0' * 64),
            lambda x: x.update(commit='0' * 40),
            lambda x: x.update(catalog_sha256='0' * 64),
            lambda x: x.update(manifest_sha256='0' * 64),
            lambda x: x.update(depth=2),
            lambda x: x['verified_objects'].pop(key),
            lambda x: x['object_attestations'].pop(key),
            lambda x: x['object_attestations'][key].update(owner='foreign'),
            lambda x: x['object_attestations'][key].update(s3_full_get_verified=False),
            lambda x: x['verified_objects'][key].update(mode='unknown'),
            lambda x: x['asset_attestations'].pop(ASSET),
            lambda x: x['asset_attestations'][ASSET].update(public_full_get_verified=False),
            lambda x: x.update(parent_receipt={'key': '../escape', 'sha256': '0'*64, 'commit': x['commit']}),
        ]
        original = copy.deepcopy((self.s.data, self.s.meta))
        for mutate in mutations:
            with self.subTest(mutate=mutations.index(mutate)):
                self.s.data, self.s.meta = copy.deepcopy(original)
                self.rewrite_head_proof(mutate)
                self.assertIsNone(self.load())

    def test_nonancestor_or_missing_git_commit_falls_back(self):
        self.assertIsNone(self.load(commit='0' * 40))

    def test_unsuccessful_previous_publisher_falls_back(self):
        self.succeeded.side_effect = inc.MissingEvidence('publisher failed')
        self.assertIsNone(self.load())

    def test_provenance_network_error_is_fatal(self):
        self.succeeded.side_effect = OSError('GitHub unavailable')
        with self.assertRaises(OSError):
            self.load()

    def test_chain_depth_bound_requires_new_full_baseline(self):
        for _ in range(inc.MAX_DEPTH):
            self.run_publish()
        self.assertEqual(self.proof['depth'], inc.MAX_DEPTH)
        self.assertIsNone(self.load())
        self.run_publish()
        self.assertEqual(self.proof['depth'], 0)
        self.assertEqual(self.proof['verification_mode'], 'full')

    def test_carried_etag_tamper_or_fake_current_full_evidence_rejected(self):
        self.run_publish()
        original = copy.deepcopy((self.s.data, self.s.meta))
        key = next(iter(self.proof['verified_objects']))
        for mutate in [
            lambda x: x['object_attestations'][key].update(etag='fake'),
            lambda x: x['verified_objects'][key].update(full_get_hash_verified=True),
            lambda x: x['verified_objects'][key].update(carried_from='0'*64),
            lambda x: x['asset_attestations'][ASSET].update(public_full_get_verified=True),
            lambda x: x['asset_attestations'][ASSET].update(etag='fake'),
        ]:
            self.s.data, self.s.meta = copy.deepcopy(original)
            self.rewrite_head_proof(mutate)
            self.assertIsNone(self.load())


class Fences(unittest.TestCase):
    def setUp(self):
        self.s = S3()
        stamp(self.s, ASSET, DATA)
        self.row = {'sha256': p.sha(DATA), 'size': len(DATA)}
        self.etag = self.s.head_object(Bucket='b', Key=ASSET)['ETag']
        self.s.reset_counts()

    def test_same_etag_is_one_conditional_head_not_a_get(self):
        self.assertEqual(inc.fence(self.s, 'b', ASSET, self.row, p.OWNER, self.etag), self.etag)
        self.assertEqual(self.s.ops, {'HEAD': 1})

    def test_missing_object_has_no_carried_evidence(self):
        self.s.data.pop(ASSET)
        self.assertIsNone(inc.fence(self.s, 'b', ASSET, self.row, p.OWNER, self.etag))

    def test_bad_metadata_has_no_carried_evidence(self):
        self.s.meta[ASSET]['sha256'] = '0'*64
        self.assertIsNone(inc.fence(self.s, 'b', ASSET, self.row, p.OWNER, self.etag))

    def test_metadata_owner_race_is_fatal_even_if_etag_same(self):
        self.s.meta[ASSET]['owner'] = 'foreign'
        with self.assertRaises(PermissionError):
            inc.fence(self.s, 'b', ASSET, self.row, p.OWNER, self.etag)

    def test_conditional_or_auth_failure_is_fatal(self):
        for status in [412, 403, 500]:
            with self.subTest(status=status), patch.object(self.s, 'head_object', side_effect=error(status)):
                with self.assertRaises(ClientError):
                    inc.fence(self.s, 'b', ASSET, self.row, p.OWNER, self.etag)

    def test_3652_assets_use_116_batch_gates_not_7304_per_item_gates(self):
        rows = {f'depictions/auto/{i}.json': self.row for i in range(3652)}
        for key in rows:
            stamp(self.s, key, DATA)
        proof = {'manifest': {'site_assets': rows}, 'manifest_sha256': 'a'*64,
                 'asset_attestations': {key: {'etag': self.etag} for key in rows}}
        gate = Mock()
        carried = inc.carry_assets(self.s, 'b', p.OWNER, rows, {'proof': proof}, gate)
        self.assertEqual(len(carried), 3652)
        self.assertEqual(self.s.ops, {'HEAD': 3652})
        self.assertEqual(gate.call_count, 2*((3652+63)//64))
        self.assertTrue(all(a['s3_full_get_verified'] is False for a in carried.values()))

    def test_lost_lock_or_stale_branch_does_not_schedule_next_batch(self):
        rows = {f'depictions/auto/{i:03}.json': self.row for i in range(130)}
        for key in rows:
            stamp(self.s, key, DATA)
        proof = {'manifest': {'site_assets': rows}, 'manifest_sha256': 'a'*64,
                 'asset_attestations': {key: {'etag': self.etag} for key in rows}}
        gate = Mock(side_effect=[None, RuntimeError('lost shared mutex')])
        with self.assertRaises(RuntimeError):
            inc.carry_assets(self.s, 'b', p.OWNER, rows, {'proof': proof}, gate)
        self.assertEqual(self.s.ops, {'HEAD': 64})
        self.assertFalse(self.s.puts)


class Objects(unittest.TestCase):
    def setUp(self):
        self.records = [fixture.record(b'fixture-'+str(i).encode(), i) for i in range(1, 8)]
        self.s = S3()
        for i, record in enumerate(self.records, 1):
            stamp(self.s, record['object_key'], b'fixture-'+str(i).encode())
        self.env = patch.dict(os.environ, {'R2_INCREMENTAL_PUBLISH': '1', 'FORCE_FULL_VERIFY': '0'})
        self.env.start()
        with patch.object(m, 'public_digest', side_effect=self.public_digest):
            objects, _, verified, attestations = m.verify_objects(self.s, 'b', BASE, self.records, p.OWNER)
        self.trusted = {'proof': {'manifest': {'objects': objects}, 'manifest_sha256': 'a'*64,
                                 'verified_objects': verified, 'object_attestations': attestations}}
        self.s.reset_counts()

    def tearDown(self):
        self.env.stop()

    def public_digest(self, base, key, size):
        return m.digest(io.BytesIO(self.s.data[key]), size)

    def verify(self, **kw):
        return m.verify_objects(self.s, 'b', BASE, self.records, p.OWNER, trusted=self.trusted, **kw)

    def test_old_objects_only_head_and_no_public_or_s3_full_get(self):
        gate = Mock()
        with patch.object(m, 'public_digest') as public:
            objects, _, verified, attestations = self.verify(gate=gate)
        public.assert_not_called()
        self.assertEqual(self.s.ops, {'HEAD': len(self.records)})
        self.assertEqual(gate.call_count, 4)
        self.assertTrue(all(v['full_get_hash_verified'] is False for v in verified.values()))

    def test_inbox_or_new_objects_keep_two_public_full_gets_in_flight(self):
        barrier = threading.Barrier(2, timeout=5)
        guard = threading.Lock()
        active = 0
        peak = 0
        calls = []
        def full(base, key, size):
            nonlocal active, peak
            with guard:
                active += 1
                peak = max(peak, active)
                calls.append(key)
            barrier.wait()
            result = self.public_digest(base, key, size)
            with guard:
                active -= 1
            return result
        forced = {r['object_key'] for r in self.records[:6]}
        with patch.object(m, 'public_digest', side_effect=full):
            _, _, verified, _ = self.verify(force_keys=forced)
        self.assertEqual(peak, 2)
        self.assertEqual(set(calls), forced)
        self.assertTrue(all(verified[key]['full_get_hash_verified'] for key in forced))
        self.assertFalse(verified[self.records[-1]['object_key']]['full_get_hash_verified'])

    def test_new_public_get_mismatch_is_fatal(self):
        key = self.records[0]['object_key']
        with patch.object(m, 'public_digest', return_value=(1, '0'*64, '0'*40)):
            with self.assertRaises(ValueError):
                self.verify(force_keys={key})

    def test_current_owner_or_conditional_race_is_fatal(self):
        key = self.records[0]['object_key']
        self.s.meta[key]['owner'] = 'foreign'
        with self.assertRaises(PermissionError):
            self.verify()

    def test_git_blob_change_cannot_carry(self):
        self.trusted['proof']['object_attestations'][self.records[0]['object_key']]['git_blob'] = '0'*40
        with patch.object(m, 'public_digest', side_effect=self.public_digest) as public:
            _, _, verified, _ = self.verify()
        self.assertEqual(public.call_count, 1)
        self.assertTrue(verified[self.records[0]['object_key']]['full_get_hash_verified'])


class Provenance(unittest.TestCase):
    def setUp(self):
        self.proof = {'run_id': '123', 'run_attempt': '2', 'commit': 'a'*40}
        self.info = {'path': '.github/workflows/update-repository.yml', 'head_branch': 'main',
                     'run_attempt': 2, 'event': 'push', 'head_sha': 'b'*40}
        self.jobs = [{'name': 'publish', 'conclusion': 'success'}]

    def run_provenance(self, pages=None, ancestor=0):
        pages = pages if pages is not None else [self.jobs]
        replies = [self.info] + [{'jobs': page} for page in pages]
        def response(*args, **kw):
            return contextlib.closing(io.BytesIO(json.dumps(replies.pop(0)).encode()))
        with patch.dict(os.environ, {'GITHUB_TOKEN': 'offline-dummy'}), \
             patch.object(inc.urllib.request, 'urlopen', side_effect=response) as api, \
             patch.object(inc.subprocess, 'run', return_value=Mock(returncode=ancestor)):
            inc.succeeded(self.proof, 'main')
        return api

    def test_successful_named_publisher_and_import_ancestry(self):
        api = self.run_provenance()
        self.assertEqual(api.call_count, 2)
        self.assertIn('/attempts/2/jobs?', api.call_args.args[0].full_url)

    def test_paginated_jobs_find_publisher_after_first_hundred(self):
        unrelated = [{'name': 'regression', 'conclusion': 'success'}]*100
        self.assertEqual(self.run_provenance([unrelated, self.jobs]).call_count, 3)

    def test_wrong_workflow_branch_attempt_or_event_refuses(self):
        original = dict(self.info)
        for key, value in [('path', 'untrusted.yml'), ('head_branch', 'fork'),
                           ('run_attempt', 1), ('event', 'pull_request'), ('head_sha', 'bad')]:
            with self.subTest(field=key):
                self.info = dict(original, **{key: value})
                with self.assertRaises(inc.MissingEvidence):
                    self.run_provenance()

    def test_failed_missing_or_differently_named_publish_job_refuses(self):
        for jobs in [[], [{'name': 'publish', 'conclusion': 'failure'}],
                     [{'name': 'regression', 'conclusion': 'success'}]]:
            with self.subTest(jobs=jobs):
                self.jobs = jobs
                with self.assertRaises(inc.MissingEvidence):
                    self.run_provenance()

    def test_unrelated_event_commit_refuses(self):
        with self.assertRaises(inc.MissingEvidence):
            self.run_provenance(ancestor=1)

    def test_missing_token_never_calls_github(self):
        with patch.dict(os.environ, {'GITHUB_TOKEN': ''}), \
             patch.object(inc.urllib.request, 'urlopen') as api:
            with self.assertRaises(inc.MissingEvidence):
                inc.succeeded(self.proof, 'main')
        api.assert_not_called()


class FullAssetBatches(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.site = Path(self.tmp.name)
        self.s = S3()
        self.rows = {}
        for i in range(130):
            key = f'depictions/auto/{i:03}.json'
            path = self.site/key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(DATA)
            self.rows[key] = {'sha256': p.sha(DATA), 'size': len(DATA)}
            stamp(self.s, key, DATA)

    def tearDown(self):
        self.tmp.cleanup()

    def publish(self, gate, public=None):
        with patch.dict(os.environ, {'R2_INCREMENTAL_PUBLISH': '1'}), \
             patch.object(p, 'public', side_effect=public or (lambda *a: DATA)):
            return p.publish_assets(self.s, 'b', BASE, self.site, set(), self.rows, gate)

    def test_full_baseline_130_assets_use_six_gates_but_still_full_reads(self):
        gate = Mock()
        evidence = self.publish(gate)
        self.assertEqual(len(evidence), 130)
        self.assertEqual(self.s.ops, {'GET': 130, 'HEAD': 130})
        self.assertEqual(gate.call_count, 6)
        self.assertFalse(self.s.puts)

    def test_full_baseline_lost_lock_never_submits_second_batch(self):
        gate = Mock(side_effect=[None, RuntimeError('lost mutex')])
        with self.assertRaises(RuntimeError):
            self.publish(gate)
        self.assertEqual(self.s.ops, {'GET': 64, 'HEAD': 64})
        self.assertFalse(self.s.puts)

    def test_full_baseline_public_failure_never_submits_second_batch(self):
        def public(base, key):
            if key.endswith('/000.json'):
                raise ValueError('public full GET failed')
            return DATA
        with self.assertRaises(ValueError):
            self.publish(Mock(), public)
        self.assertLessEqual(self.s.ops['GET'], 64)
        self.assertTrue(all(key < 'depictions/auto/064.json' for key in self.s.get_keys))
        self.assertFalse(self.s.puts)


class OfflineImport(unittest.TestCase):
    def test_projection_import_requires_no_boto3_or_botocore(self):
        import subprocess
        import sys
        scripts = str(Path(__file__).resolve().parent)
        code = ('import sys,importlib.util; sys.path.insert(0,sys.argv[1]); '
                's=importlib.util.spec_from_file_location("publication",sys.argv[1]+"/catalog-publication.py"); '
                'm=importlib.util.module_from_spec(s); s.loader.exec_module(m); '
                'assert "botocore" not in sys.modules; assert "boto3" not in sys.modules')
        subprocess.run([sys.executable, '-S', '-c', code, scripts], check=True)



class UnlistLifecycles(Harness):
    def add(self, data, number):
        record=fixture.record(data,number)
        Path('packages',record['id']+'.json').write_bytes(m.c.encoded(record))
        self.f.ledger['processed'][m.c.source_token(record['source'])]=m.c.ledger_row(record)
        Path('catalog-state/processed.json').write_bytes(m.c.encoded(self.f.ledger))
        self.f.commit();stamp(self.s,record['object_key'],data)
        return record

    def test_four_unique_subset_then_subset_chain(self):
        self.add(b'fixture-3',3);self.add(b'fixture-4',4)
        root=self.baseline()
        for removed in [self.f.records[1],self.f.records[0]]:
            Path('packages',removed['id']+'.json').unlink();self.f.commit()
            self.s.reset_counts();proof=self.run_publish()
            self.assertFalse(proof['no_op'])
            self.assertEqual(proof['verification_mode'],'incremental')
            self.assertEqual(set(proof['manifest']['objects']),set(proof['verified_objects']))
            self.assertEqual(set(proof['manifest']['objects']),set(proof['object_attestations']))
            self.assertFalse(set(root['manifest']['objects']) & set(self.s.get_keys))
            self.assertFalse(any(k.startswith('debs/') for k in self.s.deleted))
            self.assertIsNotNone(self.load())
        self.assertEqual(len(proof['manifest']['objects']),2)
        self.assertEqual(proof['depth'],2)

    def test_shared_object_refs_change_only_that_object_full(self):
        alias=self.add(b'fixture-1',3)
        self.baseline()
        Path('packages',alias['id']+'.json').unlink();self.f.commit()
        proof=self.run_publish();key=alias['object_key']
        self.assertEqual(proof['manifest']['objects'][key]['refs'],1)
        self.assertEqual(proof['verification_summary']['objects_full_now'],1)
        self.assertEqual(proof['verification_summary']['objects_carried'],1)
        self.assertTrue(proof['verified_objects'][key]['full_get_hash_verified'])
        self.assertEqual([k for k in self.s.get_keys if k.startswith('debs/')],[key])
        state=json.loads(self.s.data['physical-gc-state-v2.json'])['engine']
        self.assertNotIn(key,state['pending'])

    def test_stale_inbox_unlist_does_not_resurrect_or_clear_ledger(self):
        self.baseline();removed=self.f.records[1]
        ledger=Path('catalog-state/processed.json').read_bytes()
        Path('packages',removed['id']+'.json').unlink()
        Path('debs').mkdir();Path('debs/source2.deb').write_bytes(b'fixture-2')
        self.f.git('add','debs');self.f.commit()
        proof=self.run_publish()
        self.assertNotIn(removed['object_key'],proof['manifest']['objects'])
        self.assertEqual(Path('catalog-state/processed.json').read_bytes(),ledger)
        self.assertEqual(len(m.c.paragraphs(self.s.data['Packages'])),1)
        self.assertTrue(Path('debs/source2.deb').exists())

    def test_same_source_new_blob_is_pending_then_new_object_requires_full(self):
        self.baseline()
        Path('debs').mkdir();Path('debs/source1.deb').write_bytes(b'new-upload')
        self.f.git('add','debs');self.f.git('-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','new blob')
        self.f.head=self.f.git('rev-parse','HEAD')
        with self.assertRaises(ValueError):self.run_publish()
        self.assertNotIn('Release',self.s.puts)
        self.assertTrue(m.c.pending(m.c.tree_snapshot('.',self.f.head),self.f.ledger))
        # Simulate the committed result of the separately archive-tested importer:
        # same filename, NEW blob/token and content key must get same-run full GETs.
        added=self.add(b'new-upload',1)
        proof=self.run_publish();key=added['object_key']
        self.assertEqual(proof['verification_mode'],'incremental')
        self.assertTrue(proof['verified_objects'][key]['full_get_hash_verified'])
        self.assertTrue(proof['object_attestations'][key]['public_full_get_verified'])
        self.assertEqual(proof['verification_summary']['objects_full_now'],1)

    def test_all_unlist_still_requires_independent_approval(self):
        self.baseline()
        for r in self.f.records:Path('packages',r['id']+'.json').unlink()
        self.f.commit()
        with self.assertRaises(ValueError):self.run_publish()
        self.assertNotIn('Release',self.s.puts)
        self.assertFalse(any(k.startswith('debs/') for k in self.s.deleted))

    def test_missing_proof_after_unlist_requires_full(self):
        self.baseline();self.s.data.pop(inc.POINTER)
        Path('packages',self.f.records[1]['id']+'.json').unlink();self.f.commit()
        proof=self.run_publish()
        self.assertEqual(proof['verification_mode'],'full')
        self.assertEqual(proof['verification_summary']['objects_full_now'],1)

    def test_carry_only_receipt_never_authorizes_inbox_cleanup(self):
        self.baseline();proof=self.run_publish();proof['_owner']=p.OWNER
        # An exact old upload may appear after this receipt: it had NO same-run
        # full proof, so it cannot be cleaned merely because its key was carried.
        snapshot={m.c.unb64(r['source']['filename_b64']):r['source']['git_blob'] for r in self.f.records}
        with self.assertRaises(ValueError):
            cleanup.candidates(self.f.records,self.f.ledger,snapshot,proof,set())


class BoundedFullReads(unittest.TestCase):
    def test_full_stale_or_lock_loss_reads_only_first_two_objects(self):
        records=[fixture.record(('fixture-'+str(i)).encode(),i) for i in range(1,131)]
        for reason in ['branch changed','lost shared mutex']:
            with self.subTest(reason=reason):
                s=S3()
                for i,r in enumerate(records,1):stamp(s,r['object_key'],('fixture-'+str(i)).encode())
                previous={'objects':{r['object_key']:{'ownership':'managed'} for r in records}}
                checkpoints=[]
                def gate():
                    count=sum(k.startswith('debs/') for k in s.get_keys)
                    checkpoints.append(count)
                    if count:raise RuntimeError(reason)
                def public(base,key,size):return m.digest(io.BytesIO(s.data[key]),size)
                with patch.dict(os.environ,{'R2_INCREMENTAL_PUBLISH':'1'}),patch.object(m,'public_digest',side_effect=public) as get:
                    with self.assertRaises(RuntimeError):m.verify_objects(s,'b',BASE,records,p.OWNER,previous,gate=gate)
                self.assertEqual(checkpoints,[0,0,2])
                self.assertEqual(get.call_count,2)
                self.assertEqual(s.ops,{'HEAD':4,'GET':2})
                self.assertFalse(s.puts)

    def test_full_batch_byte_budget_and_oversized_solo(self):
        mib=1024*1024
        items=[(str(i),{'size':n*mib}) for i,n in enumerate([40,40,100,1,1,1])]
        batches=list(m.full_batches(items))
        self.assertEqual([[r[1]['size']//mib for r in b] for b in batches],[[40],[40],[100],[1,1],[1]])
        self.assertTrue(all(len(b)<=2 for b in batches))

    def test_full_abort_never_writes_release_or_success(self):
        h=Harness();h.setUp()
        try:
            h.baseline()
            import r2_shared_lock
            verify=r2_shared_lock.Mutex.verify
            def stale(lock):
                if any(k.startswith('debs/') for k in h.s.get_keys):raise RuntimeError('lost mutex after bounded reads')
                return verify(lock)
            with patch.dict(os.environ,{'FORCE_FULL_VERIFY':'1'}),patch.object(r2_shared_lock.Mutex,'verify',new=stale):
                with self.assertRaises(RuntimeError):h.run_publish()
            self.assertNotIn('Release',h.s.puts)
            self.assertNotIn('Packages',h.s.puts)
            self.assertFalse(Path('r2-publication-receipt.json').exists())
            self.assertLessEqual(sum(k.startswith('debs/') for k in h.s.get_keys),2)
        finally:h.tearDown()

class FastGCLifecycles(Harness):
    def setUp(self):
        super().setUp()
        import r2_gc_publication
        self.integration=r2_gc_publication
        self.now=0
        self.clock=patch.object(r2_gc_publication,'clock',side_effect=lambda prefix:self.now)
        self.clock.start()

    def tearDown(self):
        self.clock.stop();super().tearDown()

    def state(self):return json.loads(self.s.data[self.integration.STATE])['engine']

    def publish_at(self,now,full=False):
        self.now=now
        with patch.dict(os.environ,{'FORCE_FULL_VERIFY':'1' if full else '0'}):return self.run_publish()

    def remove(self):
        r=self.f.records[1];self.path=Path('packages',r['id']+'.json')
        self.original=self.path.read_bytes();self.path.unlink();self.f.commit()
        return r['object_key']

    def test_fast_restore_reunlist_needs_new_48h_and_confirmations(self):
        for claimed in [True,False]:
            if claimed is False:
                # Each variant gets an independent fake bucket/catalog/state.
                self.tearDown();self.setUp()
            self.publish_at(0);key=self.remove();self.publish_at(1,full=True)
            first=self.state()['pending'][key]
            self.assertEqual(first['removed_at'],1)
            self.path.write_bytes(self.original);self.f.commit()
            import r2_object_claims
            with patch.object(r2_object_claims,'verified',return_value=claimed):restored=self.publish_at(172791)
            self.assertEqual(restored['verification_mode'],'incremental')
            self.assertEqual(restored['manifest']['objects'][key]['ownership'],'managed' if claimed else 'external')
            self.assertNotIn(key,self.state()['pending'])
            self.assertEqual(self.state()['present_receipts'][key],p.sha(p.payload(restored)))
            self.path.unlink();self.f.commit();self.publish_at(172796)
            self.publish_at(172801,full=True)
            self.assertIn(key,self.s.data)
            if claimed:
                event=self.state()['pending'][key]
                self.assertEqual(event['removed_at'],172801)
                self.assertEqual(event['confirmations'],1)
                self.publish_at(172801+self.integration.gc.GRACE-1,full=True)
                self.assertIn(key,self.s.data)
                self.publish_at(172801+self.integration.gc.GRACE,full=True)
                self.assertNotIn(key,self.s.data)
            else:
                self.assertNotIn(key,self.state()['pending'])
                self.publish_at(10*self.integration.gc.GRACE,full=True)
                self.assertIn(key,self.s.data)

    def test_fast_new_managed_then_fast_unlist_is_eventually_reclaimed(self):
        self.publish_at(0)
        data=b'fresh-managed';r=fixture.record(data,3)
        Path('packages',r['id']+'.json').write_bytes(m.c.encoded(r))
        self.f.ledger['processed'][m.c.source_token(r['source'])]=m.c.ledger_row(r)
        Path('catalog-state/processed.json').write_bytes(m.c.encoded(self.f.ledger))
        self.f.commit();stamp(self.s,r['object_key'],data)
        import r2_object_claims
        with patch.object(r2_object_claims,'verified',return_value=True):added=self.publish_at(1)
        key=r['object_key']
        self.assertEqual(added['verification_mode'],'incremental')
        self.assertTrue(added['verified_objects'][key]['full_get_hash_verified'])
        self.assertEqual(self.state()['objects'][key]['ownership'],'managed')
        self.assertEqual(self.state()['present_receipts'][key],p.sha(p.payload(added)))
        Path('packages',r['id']+'.json').unlink();self.f.commit();self.publish_at(10)
        self.assertNotIn(key,self.state()['pending'])
        self.publish_at(100,full=True)
        self.assertEqual(self.state()['pending'][key]['removed_at'],100)
        self.assertEqual(self.state()['pending'][key]['confirmations'],1)
        self.publish_at(100+self.integration.gc.GRACE-1,full=True)
        self.assertIn(key,self.s.data)
        self.publish_at(100+self.integration.gc.GRACE,full=True)
        self.assertNotIn(key,self.s.data)

    def test_legacy_mature_pending_is_restarted_not_deleted(self):
        self.publish_at(0);key=self.remove();self.publish_at(1,full=True)
        wrapper=json.loads(self.s.data[self.integration.STATE]);wrapper['schema']=2
        wrapper['engine'].pop('present_receipts')
        wrapper['engine']['pending'][key]['confirmations']=5
        stamp(self.s,self.integration.STATE,p.payload(wrapper))
        now=10*self.integration.gc.GRACE
        self.publish_at(now,full=True)
        self.assertIn(key,self.s.data)
        wrapper=json.loads(self.s.data[self.integration.STATE])
        self.assertEqual(wrapper['schema'],3)
        self.assertEqual(wrapper['engine']['pending'][key]['removed_at'],now)
        self.assertEqual(wrapper['engine']['pending'][key]['confirmations'],1)
        self.publish_at(now+self.integration.gc.GRACE-1,full=True)
        self.assertIn(key,self.s.data)
        self.publish_at(now+self.integration.gc.GRACE,full=True)
        self.assertNotIn(key,self.s.data)

    def test_pointer_failure_after_live_receipt_keeps_valid_observation(self):
        self.publish_at(0);key=self.remove();writer=p.put_verify
        def fail(s3,bucket,base,name,*args,**kw):
            if name==inc.POINTER:raise RuntimeError('late pointer failure')
            return writer(s3,bucket,base,name,*args,**kw)
        self.now=1
        with patch.dict(os.environ,{'FORCE_FULL_VERIFY':'1'}),patch.object(p,'put_verify',side_effect=fail):
            with self.assertRaises(RuntimeError):self.run_publish()
        self.assertEqual(self.state()['pending'][key]['confirmations'],1)
        self.assertFalse(Path('r2-publication-receipt.json').exists())
        self.assertFalse(Path('r2-publication-result.json').exists())
        self.assertIn(key,self.s.data)

    def test_interrupted_live_restore_cannot_reuse_old_absence_clock(self):
        failures=['read403','read412','put403','put412','committed-error','pointer']
        for index,failure in enumerate(failures):
            with self.subTest(failure=failure):
                if index:self.tearDown();self.setUp()
                self.publish_at(0);key=self.remove();self.publish_at(1,full=True)
                self.path.write_bytes(self.original);self.f.commit()
                import r2_object_claims
                stamp(self.s,r2_object_claims.key(self.f.records[1]),
                      r2_object_claims.data(self.f.records[1]))
                getter=self.s.get_object;putter=self.s.put_object;writer=p.put_verify
                def get(**kw):
                    if kw['Key']==self.integration.STATE and failure.startswith('read'):
                        raise error(int(failure[4:]))
                    return getter(**kw)
                def put(**kw):
                    if kw['Key']==self.integration.STATE:
                        if failure=='committed-error':
                            putter(**kw)
                            raise RuntimeError('state committed but response lost')
                        if failure.startswith('put'):raise error(int(failure[3:]))
                    return putter(**kw)
                def write(s3,bucket,base,name,*args,**kw):
                    if name==inc.POINTER and failure=='pointer':
                        raise RuntimeError('pointer tail failure')
                    return writer(s3,bucket,base,name,*args,**kw)
                with patch.object(self.s,'get_object',side_effect=get), \
                        patch.object(self.s,'put_object',side_effect=put), \
                        patch.object(p,'put_verify',side_effect=write):
                    with self.assertRaises((ClientError,RuntimeError)):
                        self.publish_at(172791)
                manifest=json.loads(self.s.data[p.MANIFEST])
                self.assertIn(key,manifest['objects'])
                self.assertIn(key.encode(),self.s.data['Packages'])
                receipt=f'receipts/{self.f.head}/{self.counter}-1.json'
                self.assertTrue(json.loads(self.s.data[receipt])['success'])
                self.assertFalse(Path('r2-publication-result.json').exists())
                self.assertFalse(Path('r2-publication-receipt.json').exists())
                self.assertNotIn(key,self.s.deleted)
                self.path.unlink();self.f.commit()
                self.publish_at(172796)
                self.assertEqual(self.proof['verification_mode'],'full')
                event=self.state()['pending'][key]
                self.assertEqual(event['removed_at'],172796)
                self.assertEqual(event['confirmations'],1)
                # Lost non-commits retain the last TRUE presence receipt, not
                # the failed restore/new absence receipt as fictional presence.
                if failure not in ('committed-error','pointer'):
                    self.assertNotEqual(event['last_present_receipt'],
                                        p.sha(self.s.data[receipt]))
                self.publish_at(172801,full=True)
                self.assertIn(key,self.s.data)
                self.assertNotIn(key,self.s.deleted)
                self.assertEqual(self.state()['pending'][key]['removed_at'],172796)
                self.publish_at(172796+self.integration.gc.GRACE-1,full=True)
                self.assertIn(key,self.s.data)
                self.publish_at(172796+self.integration.gc.GRACE,full=True)
                self.assertNotIn(key,self.s.data)

    def test_fast_unchanged_presence_updates_binding_without_confirming_absence(self):
        self.publish_at(0);key=self.remove();self.publish_at(1,full=True)
        before=self.state()
        for now in [2,3]:
            self.publish_at(now)
            wrapper=json.loads(self.s.data[self.integration.STATE])
            self.assertEqual(wrapper['live_manifest_sha256'],p.sha(self.s.data[p.MANIFEST]))
            self.assertEqual(wrapper['engine'],before)
            self.assertIn(self.integration.STATE,self.s.puts)
        self.publish_at(1+self.integration.gc.GRACE,full=True)
        self.assertNotIn(key,self.s.data)

    def test_unbound_legacy_states_restart_once_via_full_or_fast(self):
        for index,(schema,fast) in enumerate([(2,False),(2,True),(3,False),(3,True)]):
            with self.subTest(schema=schema,fast=fast):
                if index:self.tearDown();self.setUp()
                self.publish_at(0);key=self.remove();self.publish_at(1,full=True)
                wrapper=json.loads(self.s.data[self.integration.STATE])
                wrapper['schema']=schema;wrapper.pop('live_manifest_sha256')
                if schema==2:wrapper['engine'].pop('present_receipts')
                old_present=wrapper['engine']['pending'][key]['last_present_receipt']
                stamp(self.s,self.integration.STATE,p.payload(wrapper))
                now=10*self.integration.gc.GRACE
                if fast:
                    self.publish_at(now)
                    self.assertEqual(self.state()['pending'],{})
                    self.assertEqual(self.state()['present_receipts'][key],old_present)
                    now+=1
                self.publish_at(now,full=True)
                self.assertIn(key,self.s.data)
                event=self.state()['pending'][key]
                self.assertEqual(event['removed_at'],now)
                self.assertEqual(event['confirmations'],1)
                self.assertEqual(event['last_present_receipt'],old_present)
                self.publish_at(now+1,full=True)
                self.assertEqual(self.state()['pending'][key]['removed_at'],now)
                self.publish_at(now+self.integration.gc.GRACE,full=True)
                self.assertNotIn(key,self.s.data)

    def test_missing_baseline_after_live_restore_failure_adopts_only_current(self):
        self.publish_at(0);key=self.remove();self.publish_at(1,full=True)
        self.s.data.pop(self.integration.STATE);self.s.meta.pop(self.integration.STATE)
        self.path.write_bytes(self.original);self.f.commit();writer=p.put_verify
        def fail(s3,bucket,base,name,*args,**kw):
            if name==self.integration.STATE:raise error(403)
            return writer(s3,bucket,base,name,*args,**kw)
        with patch.object(p,'put_verify',side_effect=fail):
            with self.assertRaises(ClientError):self.publish_at(172791)
        self.path.unlink();self.f.commit();self.publish_at(172796)
        self.assertNotIn(key,self.state()['objects'])
        self.assertNotIn(key,self.state()['pending'])
        self.publish_at(10*self.integration.gc.GRACE,full=True)
        self.assertIn(key,self.s.data)

    def test_initial_baseline_failed_or_ambiguous_write_never_adopts_absent_key(self):
        for index,committed in enumerate([False,True]):
            with self.subTest(committed=committed):
                if index:self.tearDown();self.setUp()
                putter=self.s.put_object
                def put(**kw):
                    if kw['Key']==self.integration.STATE:
                        if committed:putter(**kw)
                        raise RuntimeError('first baseline response unavailable')
                    return putter(**kw)
                with patch.object(self.s,'put_object',side_effect=put):
                    with self.assertRaises(RuntimeError):self.publish_at(0)
                self.assertEqual(self.integration.STATE in self.s.data,committed)
                self.assertFalse(Path('r2-publication-result.json').exists())
                key=self.remove();self.publish_at(1,full=True)
                if committed:
                    self.assertEqual(self.state()['pending'][key]['removed_at'],1)
                    self.assertEqual(self.state()['pending'][key]['confirmations'],1)
                    self.publish_at(1+self.integration.gc.GRACE,full=True)
                    self.assertNotIn(key,self.s.data)
                else:
                    self.assertNotIn(key,self.state()['objects'])
                    self.assertNotIn(key,self.state()['pending'])
                    self.publish_at(10*self.integration.gc.GRACE,full=True)
                    self.assertIn(key,self.s.data)

    def test_public_index_failure_before_observation_does_not_advance(self):
        self.publish_at(0);before=self.s.data[self.integration.STATE];self.remove();self.now=1
        with self.assertRaises(ValueError):self.run_publish('public-index')
        self.assertEqual(self.s.data[self.integration.STATE],before)
        self.assertFalse(any(k.startswith('debs/') for k in self.s.deleted))



class CompressionAndFallback(Harness):
    def test_unlist_compressed_indexes_equal_forced_full_content(self):
        import gzip,bz2,lzma,subprocess
        self.baseline();removed=self.f.records[1]
        Path('packages',removed['id']+'.json').unlink();self.f.commit()
        raw=m.c.publication_render([self.f.records[0]])
        compressed={'Packages.gz':gzip.compress(raw,mtime=0),'Packages.bz2':bz2.compress(raw),
                    'Packages.xz':lzma.compress(raw),
                    'Packages.zst':subprocess.check_output(['zstd','-q','--stdout'],input=raw)}
        for name,data in compressed.items():Path('_site',name).write_bytes(data)
        delta=self.run_publish()
        live={k:self.s.data[k] for k in ['Packages','Release',*compressed]}
        self.assertFalse(delta['no_op']);self.assertEqual(delta['verification_mode'],'incremental')
        self.assertEqual(gzip.decompress(live['Packages.gz']),raw)
        self.assertEqual(bz2.decompress(live['Packages.bz2']),raw)
        self.assertEqual(lzma.decompress(live['Packages.xz']),raw)
        self.assertEqual(subprocess.check_output(['zstd','-dq','--stdout'],input=live['Packages.zst']),raw)
        with patch.dict(os.environ,{'FORCE_FULL_VERIFY':'1'}):full=self.run_publish()
        self.assertEqual(full['verification_mode'],'full')
        self.assertEqual(live,{k:self.s.data[k] for k in live})

    def test_carry_miss_falls_back_on_two_worker_lane_only(self):
        for i in range(3,9):
            record=fixture.record(('fixture-'+str(i)).encode(),i)
            Path('packages',record['id']+'.json').write_bytes(m.c.encoded(record))
            self.f.ledger['processed'][m.c.source_token(record['source'])]=m.c.ledger_row(record)
            stamp(self.s,record['object_key'],('fixture-'+str(i)).encode())
        Path('catalog-state/processed.json').write_bytes(m.c.encoded(self.f.ledger));self.f.commit()
        self.baseline();fence=inc.fence;seen=set();guard=threading.Lock();active=0;peak=0
        def missed(s3,bucket,key,row,owner,etag=None):
            if key.startswith('debs/') and key not in seen:
                seen.add(key);return None
            return fence(s3,bucket,key,row,owner,etag)
        get=self.s.get_object
        def body(**kw):
            nonlocal active,peak
            with guard:active+=1;peak=max(peak,active)
            try:return get(**kw)
            finally:
                with guard:active-=1
        with patch.object(inc,'fence',side_effect=missed),patch.object(self.s,'get_object',side_effect=body):
            proof=self.run_publish()
        self.assertEqual(proof['verification_summary']['objects_full_now'],8)
        self.assertLessEqual(peak,2)


if __name__ == '__main__':
    unittest.main()
