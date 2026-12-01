import importlib.util,os,json,time,pathlib,subprocess,statistics,sys
sys.path.insert(0,'scripts')
spec=importlib.util.spec_from_file_location('publisher','scripts/publish-r2.py');p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
import boto3,r2_shared_lock
prefix=os.environ['R2_TEST_PREFIX'];branch=os.environ['R2_TEST_BRANCH'];assert prefix==branch+'/' and branch.startswith('catalog-e2e/reuse-bounded-')
p.PREFIX=prefix;p.OWNER='mowang7426/mowang-detail-reuse-proof';base='https://pub-f47a5a9b45724684be0f3f006e95e609.r2.dev/'+branch
raw=boto3.client('s3',endpoint_url='https://'+os.environ['R2_ACCOUNT_ID']+'.r2.cloudflarestorage.com',region_name='auto');s=p.ScopedS3(raw);bucket=os.environ['R2_BUCKET'];p.audit_prefix(s,bucket)
commit=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip();lock=r2_shared_lock.Mutex(raw,bucket,prefix).acquire()
def gate():p.freshness(commit);lock.verify()
results={'prefix':prefix,'commit':commit,'publisher_sha256':p.sha(pathlib.Path('scripts/publish-r2.py').read_bytes()),'production_mutated':False,'deletions':0,'samples':[]}
site=pathlib.Path('_bounded_proof');expected={}
for i in range(8):
 key='depictions/auto/proof-%02d.json'%i;data=json.dumps({'proof':i,'body':'x'*8192},sort_keys=True).encode();path=site/key;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data);expected[key]={'sha256':p.sha(data),'size':len(data)};gate();p.put_verify(s,bucket,base,key,data)
for round in range(2):
 for mode in (['original-serial','reuse-bounded-4'] if round==0 else ['reuse-bounded-4','original-serial']):
  start=time.monotonic()
  if mode=='original-serial':
   for key in expected:gate();p.put_verify(s,bucket,base,key,(site/key).read_bytes())
  else:p.publish_assets(s,bucket,base,site,set(),expected,gate)
  seconds=time.monotonic()-start;results['samples'].append({'case':mode,'round':round,'objects':8,'seconds':seconds});print(mode,seconds,flush=True)
for mode in ['original-serial','reuse-bounded-4']:results[mode+'_median_seconds']=statistics.median(x['seconds'] for x in results['samples'] if x['case']==mode)
results['median_saving_percent']=100*(1-results['reuse-bounded-4_median_seconds']/results['original-serial_median_seconds']);results['success']=True
# Keep the uniquely owned scratch objects/lock; no irreversible deletion.
pathlib.Path('reuse-real-r2-proof.json').write_text(json.dumps(results,indent=2));print(json.dumps(results,indent=2),flush=True)
