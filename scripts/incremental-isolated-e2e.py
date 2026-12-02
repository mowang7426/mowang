#!/usr/bin/env python3
"""Approved <=100MB cross-run real R2 trial. Exact isolated branch only."""
import collections, importlib.util, json, os, random, subprocess, sys, tempfile, time
from pathlib import Path
import boto3
sys.path.insert(0,str(Path(__file__).resolve().parent))
import catalog as c
import r2_shared_lock
BRANCH='catalog-e2e/incremental-20261202-8861ebe'
PREFIX=BRANCH+'/'
OWNER='mowang7426/mowang-catalog-e2e'
LIMIT=100*1024*1024
stage=os.environ['INCREMENTAL_E2E_STAGE']
assert stage in ('baseline','delta','noop','full')
assert os.environ['R2_TEST_BRANCH']==BRANCH and os.environ['R2_TEST_PREFIX']==PREFIX
assert os.environ['R2_IMPORT_PREFIX']==PREFIX and os.environ['R2_TEST_OWNER']==OWNER
assert os.environ['GITHUB_REF']=='refs/heads/'+BRANCH and os.environ['GITHUB_EVENT_NAME']=='workflow_dispatch'
assert os.environ['GITHUB_REPOSITORY']=='mowang7426/mowang'
assert os.environ['R2_PUBLIC_BASE_URL']=='https://pub-f47a5a9b45724684be0f3f006e95e609.r2.dev/'+BRANCH
os.environ['R2_INCREMENTAL_PUBLISH']='1'
os.environ['FORCE_FULL_VERIFY']='1' if stage=='full' else '0'

def module(name,file):
 s=importlib.util.spec_from_file_location(name,Path(__file__).with_name(file));m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
pub=module('isolated_publisher','publish-r2.py')
imp=module('isolated_import','import-catalog.py')
raw=boto3.client('s3',endpoint_url='https://'+os.environ['R2_ACCOUNT_ID']+'.r2.cloudflarestorage.com',region_name='auto')
bucket=os.environ['R2_BUCKET'];ops=collections.Counter();body_keys=collections.Counter();written=0
existing=sum(o['Size'] for page in raw.get_paginator('list_objects_v2').paginate(Bucket=bucket,Prefix=PREFIX) for o in page.get('Contents',[]))
assert existing < LIMIT
class Body:
 def __init__(self,b,key):self.b=b;self.key=key
 def read(self,*a,**kw):
  data=self.b.read(*a,**kw);ops['s3_get_body_bytes']+=len(data);body_keys[self.key]+=len(data);return data
 def close(self):self.b.close()
 def __getattr__(self,n):return getattr(self.b,n)
class Guard:
 def __getattr__(self,name):
  if name=='get_paginator':
   def paginator(*a,**kw):
    inner=raw.get_paginator(*a,**kw)
    class P:
     def paginate(self,**args):
      assert args.get('Prefix')==PREFIX
      return inner.paginate(**args)
    return P()
   return paginator
  def call(**kw):
   global written
   assert kw.get('Bucket')==bucket
   key=kw.get('Key','');assert key.startswith(PREFIX) and not key.startswith('repo/')
   assert 'physical-gc' not in key
   if name=='delete_object':assert key==PREFIX+r2_shared_lock.KEY
   if name=='put_object':
    data=kw['Body']
    if isinstance(data,bytes):size=len(data)
    else:
     assert hasattr(data,'read')
     position=data.tell();data.seek(0,2);size=data.tell()-position;data.seek(position)
    written+=size;assert existing+written<=LIMIT
    ops['put_body_bytes']+=size
   ops[name]+=1
   result=getattr(raw,name)(**kw)
   if name=='get_object':result['Body']=Body(result['Body'],key)
   return result
  return call
client=Guard();boto3.client=lambda *a,**kw:client
pub.PREFIX=PREFIX;pub.OWNER=OWNER
# Claim only this empty prefix; foreign/nonempty unclaimed scope is fatal.
pub.audit_prefix(pub.ScopedS3(client),bucket)
original_run=subprocess.run

def counted_run(args,*a,**kw):
 iscurl=isinstance(args,(list,tuple)) and args and args[0]=='curl'
 if iscurl:
  assert str(args[-1]).startswith(os.environ['R2_PUBLIC_BASE_URL']+'/')
  ops['public_body_get']+=1
 result=original_run(args,*a,**kw)
 if iscurl:
  if isinstance(result.stdout,bytes):ops['public_body_bytes']+=len(result.stdout)
  elif kw.get('stdout') is not None:
   try:ops['public_body_bytes']+=kw['stdout'].tell()
   except (AttributeError,OSError):ops['public_bytes_unknown']+=1
 return result
subprocess.run=counted_run

def git(*a):return subprocess.check_output(['git',*a],text=True).strip()
def commit_fixture(names):
 with tempfile.TemporaryDirectory() as directory:
  root=Path(directory)
  for number in names:
   name='incremental-'+str(number);tree=root/name
   (tree/'DEBIAN').mkdir(parents=True);(tree/'usr/share/incremental').mkdir(parents=True)
   (tree/'DEBIAN/control').write_text('Package: '+name+'\nVersion: 1.0\nArchitecture: iphoneos-arm64\nMaintainer: Approved Isolated Trial\nDescription: Script-free <=100MB trial\n')
   (tree/'usr/share/incremental/payload').write_bytes(random.Random(number).randbytes(131072))
   subprocess.run(['dpkg-deb','--build','-Znone',str(tree),'debs/'+name+'.deb'],check=True)
 git('add','debs')
 git('-c','user.name=Isolated Trial','-c','user.email=isolated@example.invalid','commit','-qm','test: approved '+stage+' fixtures')
 subprocess.run(['git','push','origin','HEAD:refs/heads/'+BRANCH],check=True)

before=None
try:
 r=client.get_object(Bucket=bucket,Key=PREFIX+pub.MANIFEST)
 before=json.loads(r['Body'].read());r['Body'].close()
except Exception as e:
 from botocore.exceptions import ClientError
 if not isinstance(e,ClientError) or e.response['ResponseMetadata']['HTTPStatusCode']!=404:raise
if stage=='baseline':
 assert before is None,'baseline scope already used: do not overwrite'
 commit_fixture([1,2])
else:
 assert before is not None,'prior successful baseline required'
 if stage=='delta':
  assert len(before['objects'])==2
  commit_fixture([3])
 else:assert len(before['objects'])==3
api=imp.GitHub('mowang7426/mowang',os.environ['GITHUB_TOKEN'])
started=time.monotonic()
with r2_shared_lock.hold(client,bucket,PREFIX):
 if stage=='baseline':
  source=b'debs/incremental-1.deb';blob=c.tree_snapshot('.')[source]
  with tempfile.TemporaryDirectory() as directory:
   record,package=imp.archived_record(Path('.'),source,blob,Path(directory))
   imp.r2_upload()(record,package)
  Path('packages').mkdir(exist_ok=True)
  Path('packages',record['id']+'.json').write_bytes(c.encoded(record))
  Path('catalog-state/processed.json').write_bytes(c.encoded({'schema':1,'processed':{c.source_token(record['source']):c.ledger_row(record)}}))
  git('add','packages','catalog-state/processed.json')
  git('-c','user.name=Isolated Trial','-c','user.email=isolated@example.invalid','commit','-qm','test: archive-verified isolated baseline bootstrap')
  subprocess.run(['git','push','origin','HEAD:refs/heads/'+BRANCH],check=True)
 result=imp.transaction('.',BRANCH,api,imp.r2_upload())
 subprocess.run(['git','fetch','--no-tags','origin',result['commit']],check=True)
 subprocess.run(['git','checkout','--detach',result['commit']],check=True)
Path('e2e-import.json').write_bytes(c.encoded(result))
for command in [['bash','build.sh'],['bash','validate-repo.sh'],['bash','scripts/update-repository.sh']]:subprocess.run(command,check=True)
# Freeze only Date to compare complete Release bytes across independent runs.
release=Path('_site/Release');lines=release.read_text().splitlines()
release.write_text('\n'.join('Date: Wed, 02 Dec 2026 00:00:00 +0000' if s.startswith('Date:') else s for s in lines)+'\n')
prior_hashes=None
if before:
 prior_hashes={k:before.get(k) for k in ['catalog_sha256','index_sha256','release_sha256']}
full_gate=pub.freshness
def gate(commit):ops['git_freshness_gate']+=1;return full_gate(commit)
pub.freshness=gate
verify=r2_shared_lock.Mutex.verify
def mutex_verify(self):ops['mutex_verify']+=1;return verify(self)
r2_shared_lock.Mutex.verify=mutex_verify
# Separate publisher-only counters from fixture/import/build traffic.
pre=ops.copy();pre_keys=body_keys.copy();publish_started=time.monotonic()
pub.main()
proof=c.loads(Path('r2-publication-receipt.json').read_bytes())
assert proof['schema']==2 and proof['success'] and not proof['physical_gc_enabled']
expected='full' if stage in ('baseline','full') else 'incremental'
assert proof['verification_mode']==expected,(stage,proof['verification_mode'])
assert proof['no_op'] is (stage=='noop')
summary=proof['verification_summary']
if stage=='delta':assert summary['objects_full_now']==1 and summary['objects_carried']==2
if stage=='noop':assert summary['objects_full_now']==0 and summary['objects_carried']==3
if stage=='full':
 assert summary['objects_full_now']==3 and summary['objects_carried']==0
 assert all(proof[k]==v for k,v in prior_hashes.items()),'full/noop content identity differs'
metrics={'stage':stage,'success':True,'branch':BRANCH,'prefix':PREFIX,'run':os.environ['GITHUB_RUN_ID'],
 'commit':proof['commit'],'total_seconds':time.monotonic()-started,'publish_seconds':time.monotonic()-publish_started,
 'ops_total':dict(ops),'ops_publisher':dict(ops-pre),'publisher_get_bytes_by_key':dict(body_keys-pre_keys),
 'write_body_bytes_this_stage':written,'prefix_bytes_before':existing,'verification_summary':summary,
 'content_hashes':{k:proof[k] for k in ['catalog_sha256','index_sha256','release_sha256','manifest_sha256']},
 'not_large_library_benchmark':True,'physical_gc_disabled':True}
Path('e2e-incremental-'+stage+'.json').write_bytes(c.encoded(metrics))
print('REAL ISOLATED METRICS '+json.dumps(metrics,sort_keys=True),flush=True)
