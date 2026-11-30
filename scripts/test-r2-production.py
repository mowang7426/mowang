#!/usr/bin/env python3
"""Regression of the exact production orchestration, not an independent simulator."""
import contextlib, hashlib, importlib.util, io, json, os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from botocore.exceptions import ClientError
spec=importlib.util.spec_from_file_location('pub',Path(__file__).with_name('publish-r2.py'));p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
BASE='https://example.r2.dev/repo'; A='debs/'+'a'*64+'.deb';B='debs/'+'b'*64+'.deb'
def manifest(keys=(A,),refs=1):
 return {'schema':1,'base':BASE,'commit':'previous','objects':{k:{'sha256':k[5:-4],'size':3,'refs':refs,'ownership':'managed'} for k in keys},'garbage':{}}
class MemoryS3:
 def __init__(self):self.data={};self.meta={};self.deleted=[];self.puts=[]
 def get_object(self,Bucket,Key):
  if Key not in self.data:raise ClientError({'ResponseMetadata':{'HTTPStatusCode':404},'Error':{'Code':'404'}},'GetObject')
  return {'Body':io.BytesIO(self.data[Key])}
 def put_object(self,Bucket,Key,Body,**kw):
  if kw.get('IfNoneMatch')=='*' and Key in self.data:raise RuntimeError('conditional create conflict')
  if 'IfMatch' in kw and (Key not in self.data or kw['IfMatch']!='"'+hashlib.md5(self.data[Key]).hexdigest()+'"'):raise RuntimeError('conditional update conflict')
  self.data[Key]=Body if isinstance(Body,bytes) else Body.read();self.meta[Key]=kw.get('Metadata',{});self.puts.append(Key)
 def head_object(self,Bucket,Key):return {'ContentLength':len(self.data[Key]),'Metadata':self.meta[Key],'ETag':'"'+hashlib.md5(self.data[Key]).hexdigest()+'"'}
 def delete_object(self,Bucket,Key):self.deleted.append(Key);self.data.pop(Key,None)
class Production(unittest.TestCase):
 def test_initial_no_ownership_no_cleanup(self):self.assertEqual(p.plan(None,manifest(),10),({},[]))
 def test_shared_reference_retains(self):self.assertEqual(p.plan(manifest(refs=2),manifest(refs=1),10),({},[]))
 def test_newly_unreferenced_is_delayed(self):self.assertEqual(p.plan(manifest(),manifest((B,)),10),({A:10},[]))
 def test_48_hour_delay(self):
  old=manifest((B,));old['garbage']={A:1};self.assertEqual(p.plan(old,manifest((B,)),p.GRACE+1)[1],[A])
 def test_readded_cancels_tombstone(self):
  old=manifest((B,));old['garbage']={A:1};self.assertEqual(p.plan(old,manifest((A,B)),p.GRACE+5),({},[]))
 def test_wrong_base_refuses(self):
  old=manifest();old['base']='https://wrong'
  with self.assertRaises(ValueError):p.plan(old,manifest(),10)
 def test_empty_refuses(self):
  with self.assertRaises(ValueError):p.plan(manifest(),manifest(()),10)
 def test_unmanaged_key_refuses(self):
  old=manifest();old['garbage']={'test-runs/x.deb':1}
  with self.assertRaises(ValueError):p.plan(old,manifest(),10)
 def test_missing_previous_objects_refuses(self):
  with self.assertRaises(ValueError):p.plan({},manifest(),10)
 def test_main_race_refuses(self):
  with patch.object(p.subprocess,'run') as r:
   r.return_value.stdout='other refs/heads/main'
   with self.assertRaises(RuntimeError):p.freshness('old')
 def run_pipeline(self,failure=None,prior=True):
  s=MemoryS3();old=manifest((A,));old['garbage']={B:1}
  if prior:
   s.data[p.MANIFEST]=p.payload(old);s.meta[p.MANIFEST]={'owner':p.OWNER,'owner-version':'1'}
  with tempfile.TemporaryDirectory() as t:
   cwd=os.getcwd();os.chdir(t)
   try:
    d=Path('debs');d.mkdir();(d/'p.deb').write_bytes(b'new');h=hashlib.sha256(b'new').hexdigest();site=Path('_site');site.mkdir()
    (site/'Packages').write_text(f'Package: test\nVersion: 1\nArchitecture: iphoneos-arm64e\nSize: 3\nSHA256: {h}\nFilename: debs/{h}.deb\n\n');(site/'Release').write_text('fixture Release')
    import gzip,bz2,lzma
    for ext,compress in [('gz',gzip.compress),('bz2',bz2.compress),('xz',lzma.compress)]:
     (site/('Packages.'+ext)).write_bytes(compress((site/'Packages').read_bytes()))
    for name in ['assets/icon.png','depictions/z/Release','depictions/z/Packages','z-last.html']:
     asset=site/name;asset.parent.mkdir(parents=True,exist_ok=True);asset.write_bytes(b'asset')
    def public(base,key):
     if failure=='asset' and key=='depictions/z/Release':return b'wrong'
     if failure=='public' and key=='Packages':return b'wrong'
     if failure=='compressed' and key=='Packages.xz':return b'wrong'
     if failure=='release' and key=='Release':return b'wrong'
     return s.data[key]
    def sync(*args,**kw):
     if failure=='sync':raise RuntimeError('sync failure')
     return 'managed'
    calls=[0]
    def fresh(commit):
     calls[0]+=1
     if failure=='race' and calls[0]>=3:raise RuntimeError('stale commit')
    env={'R2_PUBLIC_BASE_URL':BASE,'R2_BUCKET':'bucket','R2_ACCOUNT_ID':'account','GITHUB_REF':'refs/heads/main'}
    with patch.dict(os.environ,env),patch.object(p,'ScopedS3',side_effect=lambda s:s),patch.object(p,'audit_prefix'),patch.object(p.boto3,'client',return_value=s),patch.object(p,'freshness',side_effect=fresh),patch.object(p,'public',side_effect=public),patch.object(p,'verify_indexes'),patch.object(p.sync,'sync_one',side_effect=sync),patch.object(p.subprocess,'check_output',return_value='commit'):
     if failure:
      with self.assertRaises((RuntimeError,ValueError)):p.main()
     else:p.main()
   finally:os.chdir(cwd)
  return s
 def test_full_production_delayed_plan_no_delete_after_release(self):
  s=self.run_pipeline();self.assertEqual(s.deleted,[p.LOCK]);self.assertLess(s.puts.index('Release'),s.puts.index(p.MANIFEST));self.assertNotIn(p.LOCK,s.data)
  self.assertFalse(json.loads(s.data[p.MANIFEST])['physical_gc_enabled'])
 def test_assets_finish_before_contiguous_live_index_segment(self):
  s=self.run_pipeline()
  indexes=['Packages','Packages.bz2','Packages.gz','Packages.xz','Release']
  start=s.puts.index('Packages')
  self.assertEqual(s.puts[start:start+len(indexes)],indexes)
  for asset in ['assets/icon.png','depictions/z/Release','depictions/z/Packages','z-last.html']:
   self.assertLess(s.puts.index(asset),start)
 def test_asset_failure_leaves_live_indexes_and_metadata_untouched(self):
  s=self.run_pipeline('asset')
  for name in ['Packages','Packages.gz','Packages.bz2','Packages.xz','Release',p.MANIFEST]:
   self.assertNotIn(name,s.puts)
  self.assertEqual(s.deleted,[p.LOCK])
 def test_compressed_index_failure_blocks_release_and_manifest(self):
  s=self.run_pipeline('compressed')
  self.assertIn('Packages.xz',s.puts)
  self.assertNotIn('Release',s.puts);self.assertNotIn(p.MANIFEST,s.puts)
  self.assertEqual(s.deleted,[p.LOCK])
 def test_release_failure_blocks_manifest_and_success_receipt(self):
  s=self.run_pipeline('release')
  self.assertIn('Release',s.puts);self.assertNotIn(p.MANIFEST,s.puts)
  self.assertFalse(any(k.startswith('receipts/') for k in s.puts))
  self.assertEqual(s.deleted,[p.LOCK])
 def test_sync_failure_never_publishes_or_deletes(self):
  s=self.run_pipeline('sync');self.assertNotIn('Release',s.puts);self.assertEqual(s.deleted,[p.LOCK])
 def test_public_failure_never_deletes(self):
  s=self.run_pipeline('public');self.assertEqual(s.deleted,[p.LOCK])
 def test_main_race_never_deletes(self):
  s=self.run_pipeline('race');self.assertEqual(s.deleted,[p.LOCK])
 def test_first_production_zero_candidates(self):
  s=self.run_pipeline(prior=False);self.assertEqual(s.deleted,[p.LOCK])
 def test_bad_public_put_fails(self):
  s=MemoryS3()
  with patch.object(p,'public',return_value=b'corrupt'):
   with self.assertRaises(ValueError):p.put_verify(s,'bucket',BASE,'Packages',b'ok')
 def test_external_same_hash_never_planned(self):
  old=manifest();old['objects'][A]['ownership']='external'
  self.assertEqual(p.plan(old,manifest((B,)),10),({},[]))
 def test_unstamped_legacy_manifest_never_grants_ownership(self):
  old=manifest();del old['objects'][A]['ownership']
  self.assertEqual(p.plan(old,manifest((B,)),10),({},[]))
 def test_history_reference_prevents_candidate(self):
  old=manifest((B,));old['garbage']={A:1};current=manifest((B,));current['history']=[{'objects':[A]}]
  self.assertEqual(p.plan(old,current,p.GRACE+5),({},[]))
 def test_external_index_cannot_be_overwritten(self):
  s=MemoryS3();s.data['Packages']=b'foreign';s.meta['Packages']={}
  with self.assertRaises(ValueError):p.put_verify(s,'b',BASE,'Packages',b'new')
  self.assertEqual(s.data['Packages'],b'foreign')
 def test_scoped_all_operations_never_touch_root(self):
  s=MemoryS3();scoped=p.ScopedS3(s);scoped.put_object(Bucket='b',Key='Packages',Body=b'ok')
  self.assertEqual(s.data,{'repo/Packages':b'ok'})
 def test_unclaimed_nonempty_prefix_refuses(self):
  from unittest.mock import Mock
  s=Mock();s.get_object.side_effect=ClientError({'ResponseMetadata':{'HTTPStatusCode':404}},'GetObject')
  s.get_paginator.return_value.paginate.return_value=[{'Contents':[{'Key':'repo/external'}]}]
  with self.assertRaises(ValueError):p.audit_prefix(p.ScopedS3(s),'b')
  s.put_object.assert_not_called()
 def test_owner_stamp_without_prior_manifest_remains_external(self):
  s=MemoryS3();content=b'abc';h=hashlib.sha256(content).hexdigest();key='debs/'+h+'.deb';s.data[key]=content;s.meta[key]={'sha256':h,'size':'3','owner':p.OWNER,'owner-version':'1'}
  with tempfile.TemporaryDirectory() as t:
   path=Path(t)/'p.deb';path.write_bytes(content)
   with patch.object(p.sync.subprocess,'run',side_effect=lambda args,stdout,check:stdout.write(content)):
    self.assertEqual(p.sync.sync_one(s,'b',path,BASE,owner=p.OWNER),'external')
   self.assertEqual(s.puts,[])
 def test_external_same_hash_is_verified_not_adopted(self):
  s=MemoryS3();content=b'abc';h=hashlib.sha256(content).hexdigest();key='debs/'+h+'.deb';s.data[key]=content;s.meta[key]={}
  with tempfile.TemporaryDirectory() as t:
   path=Path(t)/'p.deb';path.write_bytes(content)
   with patch.object(p.sync.subprocess,'run',side_effect=lambda args,stdout,check:stdout.write(content)):
    self.assertEqual(p.sync.sync_one(s,'b',path,BASE,owner=p.OWNER),'external')
   self.assertEqual(s.puts,[])
 def test_conditional_update_rejects_concurrent_replacement(self):
  s=MemoryS3();s.data['Packages']=b'owned';s.meta['Packages']={'owner':p.OWNER,'owner-version':'1'}
  original=s.head_object
  def racing_head(**kw):
   result=original(**kw);s.data['Packages']=b'foreign';return result
  with patch.object(s,'head_object',side_effect=racing_head),patch.object(p,'public',return_value=b'new'):
   with self.assertRaises(RuntimeError):p.put_verify(s,'b',BASE,'Packages',b'new')
  self.assertEqual(s.data['Packages'],b'foreign')
 def test_distributed_lock_conflict(self):
  s=MemoryS3();s.data[p.LOCK]=b'other'
  with self.assertRaises(RuntimeError):s.put_object(Bucket='b',Key=p.LOCK,Body=b'mine',IfNoneMatch='*')
if __name__=='__main__':unittest.main()
