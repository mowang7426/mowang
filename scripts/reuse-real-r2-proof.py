import importlib.util,os,json,time,pathlib,subprocess,statistics,sys
sys.path.insert(0,'scripts')
spec=importlib.util.spec_from_file_location('publisher','scripts/publish-r2.py');p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
import boto3,r2_shared_lock
from botocore.exceptions import ClientError
prefix=os.environ['R2_TEST_PREFIX'];branch=os.environ['R2_TEST_BRANCH'];assert prefix==branch+'/' and branch.startswith('catalog-e2e/reuse-proof-')
p.PREFIX=prefix;p.OWNER='mowang7426/mowang-detail-reuse-proof'
base='https://pub-f47a5a9b45724684be0f3f006e95e609.r2.dev/'+branch
raw=boto3.client('s3',endpoint_url='https://'+os.environ['R2_ACCOUNT_ID']+'.r2.cloudflarestorage.com',region_name='auto');s=p.ScopedS3(raw);bucket=os.environ['R2_BUCKET']
commit=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
p.audit_prefix(s,bucket)
lock=r2_shared_lock.Mutex(raw,bucket,prefix).acquire()
def gate():p.freshness(commit);lock.verify()
results={'prefix':prefix,'commit':commit,'production_mutated':False,'deletions':0,'samples':[]}
def timed(name,fn):
 start=time.monotonic();fn();elapsed=time.monotonic()-start;results['samples'].append({'case':name,'seconds':elapsed});print(name,round(elapsed,3),flush=True)
key='depictions/auto/reuse-proof.json';data=json.dumps({'proof':'verified-reuse','body':'x'*8192},sort_keys=True).encode();expected={'sha256':p.sha(data),'size':len(data)}
timed('seed',lambda:(gate(),p.put_verify(s,bucket,base,key,data)))
for i in range(5):
 for mode in (['original','reuse'] if i%2==0 else ['reuse','original']):
  if mode=='original':timed(mode,lambda:(gate(),p.put_verify(s,bucket,base,key,data)))
  else:timed(mode,lambda:p.publish_detail_asset(s,bucket,base,key,data,expected,gate))
# A real R2 mismatch must reject conditional HEAD, not silently ignore IfMatch.
try:s.head_object(Bucket=bucket,Key=key,IfMatch='"00000000000000000000000000000000"')
except ClientError as e:
 assert e.response['ResponseMetadata']['HTTPStatusCode']==412;results['conditional_head_wrong_etag_rejected']=True
else:raise AssertionError('R2 ignored conditional HEAD')
# Stable mutable path update must use original CAS and validate all readbacks.
new=data+b'\n';timed('changed-owned-fallback',lambda:p.publish_detail_asset(s,bucket,base,key,new,{'sha256':p.sha(new),'size':len(new)},gate))
missing='depictions/auto/previously-absent.json';timed('missing-fallback',lambda:p.publish_detail_asset(s,bucket,base,missing,data,expected,gate))
for mode in ['original','reuse']:
 samples=[x['seconds'] for x in results['samples'] if x['case']==mode];results[mode+'_median_seconds']=statistics.median(samples)
results['median_saving_percent']=100*(1-results['reuse_median_seconds']/results['original_median_seconds']);results['success']=True
# Retain this unique scratch prefix and lock as evidence. No DELETE calls.
pathlib.Path('reuse-real-r2-proof.json').write_text(json.dumps(results,indent=2));print(json.dumps(results,indent=2),flush=True)
