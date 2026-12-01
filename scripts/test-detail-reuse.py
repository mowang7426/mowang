#!/usr/bin/env python3
"""Offline operation counts and fail-closed tests; not a live R2 claim."""
import collections, contextlib, copy, hashlib, importlib.util, io, os, unittest
from pathlib import Path
from unittest.mock import Mock, patch
from botocore.exceptions import ClientError

def load(name, filename):
    spec=importlib.util.spec_from_file_location(name,Path(__file__).with_name(filename))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module

fixture=load('production_fixture','test-r2-production.py')
p=fixture.p
BASE=fixture.BASE
KEY='depictions/auto/record/index.html'
DATA=b'verified detail bytes'

def stamp(data=DATA):
    return {'sha256':p.sha(data),'size':str(len(data)),'owner':p.OWNER,'owner-version':'1'}

class S3(fixture.MemoryS3):
    def __init__(self):
        super().__init__();self.ops=collections.Counter();self.bodies=[]
    def get_object(self,**kw):
        self.ops['GET']+=1
        response=super().get_object(**kw)
        response.update(super().head_object(**kw))
        self.bodies.append(response['Body']);return response
    def head_object(self,Bucket,Key,**kw):
        self.ops['HEAD']+=1
        result=super().head_object(Bucket,Key)
        if 'IfMatch' in kw and result['ETag']!=kw['IfMatch']:
            raise ClientError({'ResponseMetadata':{'HTTPStatusCode':412}},'HeadObject')
        return result
    def put_object(self,**kw):
        self.ops['PUT']+=1;return super().put_object(**kw)

class Reuse(unittest.TestCase):
    def setUp(self):
        self.s=S3();self.s.data[KEY]=DATA;self.s.meta[KEY]=stamp()
        self.gate=Mock();self.public=Mock(return_value=DATA)
    def run_asset(self,key=KEY,expected=None):
        expected=expected if expected is not None else {'sha256':p.sha(DATA),'size':len(DATA)}
        with patch.object(p,'public',self.public):
            p.publish_detail_asset(self.s,'bucket',BASE,key,DATA,expected,self.gate)
    def test_identical_reuses_with_exact_operation_budget(self):
        self.run_asset()
        self.assertEqual(self.s.ops,{'GET':1,'HEAD':1})
        self.public.assert_called_once_with(BASE,KEY)
        self.assertEqual(self.gate.call_count,2);self.assertFalse(self.s.puts)
        self.assertTrue(all(body.closed for body in self.s.bodies))
    def test_total_budget_includes_shared_lock_reads_and_git_freshness(self):
        def gate():
            self.s.ops['LOCK_GET']+=1;self.s.ops['GIT_LS_REMOTE']+=1
        self.gate=Mock(side_effect=gate)
        self.run_asset()
        self.assertEqual(self.s.ops,{'GET':1,'HEAD':1,'LOCK_GET':2,'GIT_LS_REMOTE':2})
        # Original path has GET=2, HEAD=2, PUT=1, LOCK_GET=1, GIT=1.
        self.assertEqual(sum(self.s.ops[k] for k in ['GET','HEAD','PUT','LOCK_GET']),4)
    def test_conditional_head_failure_is_not_fallback(self):
        with patch.object(self.s,'head_object',side_effect=ClientError({'ResponseMetadata':{'HTTPStatusCode':403}},'HeadObject')):
            with self.assertRaises(ClientError):self.run_asset()
        self.assertFalse(self.s.puts)
    def test_stream_failure_closes_body_and_never_writes(self):
        body=Mock();body.read.side_effect=RuntimeError('stream failed')
        with patch.object(self.s,'get_object',return_value={'Body':body}):
            with self.assertRaises(RuntimeError):self.run_asset()
        body.close.assert_called_once();self.assertFalse(self.s.puts)
    def test_metadata_size_race_at_final_fence_fails(self):
        def race(*args):self.s.meta[KEY]['size']='999';return DATA
        self.public.side_effect=race
        with self.assertRaises(ValueError):self.run_asset()
        self.assertFalse(self.s.puts)
    def test_baseline_exact_operation_budget(self):
        with patch.object(p,'public',self.public):p.put_verify(self.s,'bucket',BASE,KEY,DATA)
        self.assertEqual(self.s.ops,{'GET':2,'HEAD':2,'PUT':1})
        self.public.assert_called_once()
    def test_foreign_owner_fails_without_public_or_write(self):
        self.s.meta[KEY]['owner']='foreign'
        with self.assertRaises(ValueError):self.run_asset()
        self.assertFalse(self.s.puts);self.public.assert_not_called()
    def test_wrong_owner_version_fails(self):
        self.s.meta[KEY]['owner-version']='2'
        with self.assertRaises(ValueError):self.run_asset()
        self.assertFalse(self.s.puts)
    def test_missing_owner_fails(self):
        self.s.meta[KEY]={}
        with self.assertRaises(ValueError):self.run_asset()
    def test_changed_bytes_at_stable_path_use_original_cas(self):
        self.s.data[KEY]=b'older template rendering';self.s.meta[KEY]=stamp(self.s.data[KEY])
        self.run_asset();self.assertEqual(self.s.puts,[KEY]);self.assertEqual(self.s.data[KEY],DATA)
        self.assertEqual(self.s.ops,{'GET':3,'HEAD':2,'PUT':1})
    def test_same_length_corruption_despite_matching_metadata_is_not_reused(self):
        self.s.data[KEY]=b'x'*len(DATA)
        self.run_asset();self.assertEqual(self.s.puts,[KEY]);self.assertEqual(self.s.data[KEY],DATA)
    def test_wrong_hash_metadata_is_repaired_via_original_writer(self):
        self.s.meta[KEY]['sha256']='0'*64
        self.run_asset();self.assertEqual(self.s.puts,[KEY]);self.assertEqual(self.s.meta[KEY],stamp())
    def test_wrong_size_metadata_is_repaired_via_original_writer(self):
        self.s.meta[KEY]['size']='1'
        self.run_asset();self.assertEqual(self.s.puts,[KEY])
    def test_missing_object_is_created_and_fully_verified(self):
        del self.s.data[KEY];del self.s.meta[KEY]
        self.run_asset();self.assertEqual(self.s.puts,[KEY]);self.public.assert_called_once()
    def test_public_mismatch_is_fatal_not_fallback(self):
        self.public.return_value=b'cached wrong content'
        with self.assertRaises(ValueError):self.run_asset()
        self.assertFalse(self.s.puts);self.assertEqual(self.s.ops,{'GET':1})
    def test_public_read_failure_is_fatal_not_fallback(self):
        self.public.side_effect=RuntimeError('HTTP403')
        with self.assertRaises(RuntimeError):self.run_asset()
        self.assertFalse(self.s.puts)
    def test_authenticated_access_error_is_not_absence(self):
        with patch.object(self.s,'get_object',side_effect=ClientError({'ResponseMetadata':{'HTTPStatusCode':403}},'GetObject')):
            with self.assertRaises(ClientError):self.run_asset()
        self.assertFalse(self.s.puts);self.public.assert_not_called()
    def test_missing_etag_fails_closed(self):
        original=self.s.get_object
        def without_etag(**kw):
            result=original(**kw);del result['ETag'];return result
        with patch.object(self.s,'get_object',side_effect=without_etag):
            with self.assertRaises(ValueError):self.run_asset()
        self.assertFalse(self.s.puts)
    def test_content_replacement_during_public_read_fails_conditional_head(self):
        def race(*args):self.s.data[KEY]=b'concurrent replacement';return DATA
        self.public.side_effect=race
        with self.assertRaises(ClientError):self.run_asset()
        self.assertFalse(self.s.puts)
    def test_metadata_only_owner_race_fails_even_when_etag_unchanged(self):
        def race(*args):self.s.meta[KEY]['owner']='foreign';return DATA
        self.public.side_effect=race
        with self.assertRaises(ValueError):self.run_asset()
        self.assertFalse(self.s.puts)
    def test_body_and_metadata_are_from_same_get_not_separate_head(self):
        original=self.s.get_object
        def race(**kw):
            result=original(**kw);self.s.data[KEY]=b'newer value';return result
        with patch.object(self.s,'get_object',side_effect=race):
            with self.assertRaises(ClientError):self.run_asset()
        self.assertFalse(self.s.puts)
    def test_truncated_get_is_not_reused(self):
        original=self.s.get_object
        def truncated(**kw):
            result=original(**kw);result['Body'].close();result['Body']=io.BytesIO(DATA[:-1]);return result
        with patch.object(self.s,'get_object',side_effect=truncated):
            with self.assertRaises(ValueError):self.run_asset()
        self.assertEqual(self.s.puts,[KEY])  # fallback still detects bad S3 readback
    def test_freshness_or_lock_failure_at_each_reuse_gate_is_fatal(self):
        for position in range(2):
            with self.subTest(position=position):
                self.gate=Mock(side_effect=[None]*position+[RuntimeError('freshness/lock')])
                with self.assertRaises(RuntimeError):self.run_asset()
                self.assertFalse(self.s.puts)
    def test_local_projection_mismatch_and_out_of_scope_keys_are_refused(self):
        for key,expected in [(KEY,{'sha256':'0'*64,'size':len(DATA)}),('Packages',None),('debs/a.deb',None),('depictions/author/index.html',None)]:
            with self.subTest(key=key):
                with self.assertRaises(ValueError):self.run_asset(key,expected)
        self.assertFalse(self.s.ops);self.public.assert_not_called()
    def test_fallback_cas_conflict_is_fatal(self):
        self.s.data[KEY]=b'old'
        original=self.s.head_object
        def race(**kw):
            result=original(**kw);self.s.data[KEY]=b'competitor';return result
        with patch.object(self.s,'head_object',side_effect=race):
            with self.assertRaises(RuntimeError):self.run_asset()
        self.assertEqual(self.s.data[KEY],b'competitor')

catalog_fixture=load('catalog_fixture','test-catalog-publication.py')

class BoundedAssets(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp=tempfile.TemporaryDirectory();self.site=Path(self.tmp.name)
        self.keys=['depictions/auto/%02d.json'%i for i in range(12)]
        self.expected={k:{'sha256':p.sha(DATA),'size':len(DATA)} for k in self.keys}
        for key in self.keys:
            path=self.site/key;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(DATA)
        for key in ['Packages','Release','assets/author.png']:
            path=self.site/key;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'original')
    def tearDown(self):self.tmp.cleanup()
    def test_four_disjoint_candidates_run_together_with_no_duplicates(self):
        import threading
        barrier=threading.Barrier(4,timeout=5);lock=threading.Lock();seen=[];active=0;peak=0
        def worker(s,b,base,key,data,expected,gate):
            nonlocal active,peak
            with lock:active+=1;peak=max(peak,active);seen.append(key)
            barrier.wait()
            with lock:active-=1
        with patch.object(p,'publish_detail_asset',side_effect=worker),patch.object(p,'put_verify') as writer:
            gate=Mock();p.publish_assets(None,'bucket',BASE,self.site,{'Packages'},self.expected,gate)
        self.assertEqual(sorted(seen),self.keys);self.assertEqual(peak,4)
        self.assertEqual([call.args[3] for call in writer.call_args_list],['assets/author.png'])
        gate.assert_called_once()
    def test_failed_batch_never_submits_later_batches_or_live_indexes(self):
        import threading
        seen=[];barrier=threading.Barrier(4,timeout=5)
        def worker(s,b,base,key,*rest):
            seen.append(key);barrier.wait()
            if key==self.keys[0]:raise RuntimeError('lost lock')
        with patch.object(p,'publish_detail_asset',side_effect=worker),patch.object(p,'put_verify') as writer:
            with self.assertRaises(RuntimeError):p.publish_assets(None,'bucket',BASE,self.site,{'Packages'},self.expected,Mock())
        self.assertEqual(sorted(seen),self.keys[:4])
        self.assertEqual([call.args[3] for call in writer.call_args_list],['assets/author.png'])
    def test_actual_helpers_keep_all_per_asset_gates_and_full_reads(self):
        s=S3()
        for key in self.keys:s.data[key]=DATA;s.meta[key]=stamp()
        gate=Mock()
        with patch.object(p,'public',side_effect=lambda base,key:DATA if key in self.expected else b'original'):
            p.publish_assets(s,'bucket',BASE,self.site,{'Packages'},self.expected,gate)
        self.assertEqual(gate.call_count,2*len(self.keys)+1)
        self.assertTrue(all(key not in s.puts for key in self.keys))
        self.assertEqual(s.puts,['assets/author.png'])


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.fixture=catalog_fixture.Pipeline('test_empty_inbox_publishes_complete_catalog_and_receipt')
        self.fixture.setUp();self.cp=catalog_fixture.p
        rich=S3();rich.data=copy.deepcopy(self.fixture.s.data);rich.meta=copy.deepcopy(self.fixture.s.meta)
        self.fixture.s=rich;self.s=rich
        self.s.data[KEY]=DATA;self.s.meta[KEY]=stamp()
        Path('details-publication.json').write_bytes(b'{}')
        target=Path('_site')/KEY;target.parent.mkdir(parents=True);target.write_bytes(DATA)
        for name in ['depictions/author/index.html','assets/banner.png']:
            target=Path('_site')/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(b'author')
        self.expected={KEY:{'sha256':p.sha(DATA),'size':len(DATA)}}
    def tearDown(self):self.fixture.tearDown()
    def run_pipeline(self):
        records=self.fixture.records
        projection=Mock();projection.verify.return_value=self.expected
        with patch.object(self.cp.catalog_publication,'snapshot',return_value=(records,self.fixture.ledger)), \
             patch.object(self.cp.catalog_publication.c,'publication_render',return_value=catalog_fixture.c.render(records)), \
             patch.object(self.cp.catalog_publication.c,'projection',return_value=projection):
            self.fixture.run_pipeline()
    def test_reuse_precedes_live_indexes_and_keeps_deb_manifest_receipt_checks(self):
        with patch.object(self.cp,'publish_detail_asset',wraps=self.cp.publish_detail_asset) as helper:
            self.run_pipeline()
        self.assertEqual([call.args[3] for call in helper.call_args_list],[KEY])
        self.assertNotIn(KEY,self.s.puts)
        for name in ['depictions/author/index.html','assets/banner.png','Packages','Release',self.cp.MANIFEST]:
            self.assertIn(name,self.s.puts)
        start=self.s.puts.index('Packages')
        self.assertEqual(self.s.puts[start:start+2],['Packages','Release'])
        self.assertLess(self.s.puts.index('assets/banner.png'),start)
        self.assertTrue(Path('r2-publication-receipt.json').exists())
        import json
        proof=json.loads(Path('r2-publication-receipt.json').read_bytes())
        self.assertEqual(len(proof['verified_objects']),2)
        self.assertEqual(json.loads(self.s.data[self.cp.MANIFEST])['details']['assets'],self.expected)
    def test_changed_detail_uses_writer_before_index_segment(self):
        self.s.data[KEY]=b'previous rendering';self.s.meta[KEY]=stamp(self.s.data[KEY])
        self.run_pipeline()
        self.assertLess(self.s.puts.index(KEY),self.s.puts.index('Packages'))
        self.assertEqual(self.s.data[KEY],DATA)
    def test_external_detail_failure_blocks_all_live_indexes_manifest_receipt(self):
        self.s.meta[KEY]['owner']='foreign'
        with self.assertRaises(ValueError):self.run_pipeline()
        for name in ['Packages','Release',self.cp.MANIFEST]:self.assertNotIn(name,self.s.puts)
        self.assertFalse(Path('r2-publication-receipt.json').exists())
        self.assertFalse(any(key.startswith('receipts/') for key in self.s.puts))
        self.assertEqual(self.s.deleted,[self.cp.LOCK])
    def test_public_failure_in_reuse_blocks_live_commit(self):
        original=self.s.get_object
        def race(**kw):
            result=original(**kw)
            if kw['Key']==KEY:self.s.data[KEY]=b'public differs'
            return result
        with patch.object(self.s,'get_object',side_effect=race):
            with self.assertRaises(ValueError):self.run_pipeline()
        for name in ['Packages','Release',self.cp.MANIFEST]:self.assertNotIn(name,self.s.puts)
        self.assertFalse(Path('r2-publication-receipt.json').exists())

if __name__=='__main__':unittest.main()
