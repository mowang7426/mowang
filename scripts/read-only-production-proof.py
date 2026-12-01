import os,json,pathlib,urllib.request,hashlib,gzip,bz2,lzma,datetime,time
import boto3
D=pathlib.Path('read-only-production-proof');D.mkdir(exist_ok=True)
s=boto3.client('s3',endpoint_url='https://'+os.environ['R2_ACCOUNT_ID']+'.r2.cloudflarestorage.com',region_name='auto');b=os.environ['R2_BUCKET'];out={'sampled_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'deb_downloads':0,'production_writes':0}
out['debs']=[]
for digest,size in [('242b5a9b9893d26333f5f5ef3360b792a6418eeaeb6f8ba75eddd0ab139bc842',3516),('3c1cf8f6431f1f1356731f81768a77ce02905d39763d8a5bc626289bbc42cb64',2974)]:
 key='repo/debs/'+digest+'.deb';h=s.head_object(Bucket=b,Key=key);m=h.get('Metadata',{});out['debs'].append({'key':key,'size':h['ContentLength'],'metadata':m,'valid':h['ContentLength']==size and m.get('sha256')==digest and m.get('size')==str(size) and m.get('owner')=='mowang7426/mowang-r2-production' and m.get('owner-version')=='1'})
for name in ['production-publish.lock','managed-manifest.json']:
 try:
  r=s.get_object(Bucket=b,Key='repo/'+name);v=json.loads(r['Body'].read());r['Body'].close()
  if name.endswith('lock'):out['lock']={k:v for k,v in v.items() if 'token' not in k.lower()}
  else:out['manifest']={k:v.get(k) for k in ['commit','published_at','release_sha256','catalog_sha256','index_sha256']}
 except Exception as e:out[name]={'error_type':type(e).__name__}
out['endpoints']={}
for label,base in [('formal','https://mowang-repo.pages.dev/'),('canonical','https://pub-f47a5a9b45724684be0f3f006e95e609.r2.dev/repo/')]:
 files={}
 for name in ['Release','Packages','Packages.gz','Packages.bz2','Packages.xz']:
  for attempt in range(3):
   try:
    req=urllib.request.Request(base+name,headers={'Cache-Control':'no-cache','Accept-Encoding':'identity','User-Agent':'Mozilla/5.0'})
    with urllib.request.urlopen(req,timeout=60) as r:data=r.read()
    files[name]=data;(D/(label+'-'+name)).write_bytes(data);break
   except Exception:
    if attempt==2:raise
 rows=[];section=None
 for line in files['Release'].decode().splitlines():
  if line.endswith(':') and not line.startswith(' '):section=line[:-1]
  elif line.startswith(' ') and section in {'MD5Sum','SHA1','SHA256','SHA512'}:
   digest,size,name=line.split();algo={'MD5Sum':'md5','SHA1':'sha1','SHA256':'sha256','SHA512':'sha512'}[section];data=files[name];rows.append({'algorithm':algo,'file':name,'valid':len(data)==int(size) and hashlib.new(algo,data).hexdigest()==digest})
 arches=[]
 for stanza in files['Packages'].decode('utf-8','surrogateescape').split('\n\n'):
  fields=dict(line.split(': ',1) for line in stanza.splitlines() if ': ' in line and not line.startswith(' '))
  if fields.get('Package')=='com.mowang.airpodspopup' and fields.get('Version')=='0.0.34':arches.append({k:fields.get(k) for k in ['Package','Version','Architecture','SHA256','Size','Filename']})
 out['endpoints'][label]={'hash_checks':rows,'hash_checks_valid':len(rows)==16 and all(x['valid'] for x in rows),'decompression_valid':all(fn(files['Packages.'+ext])==files['Packages'] for ext,fn in [('gz',gzip.decompress),('bz2',bz2.decompress),('xz',lzma.decompress)]),'airpods_0034':arches,'files':{k:{'size':len(v),'sha256':hashlib.sha256(v).hexdigest()} for k,v in files.items()}}
out['endpoints_equal']=out['endpoints']['formal']['files']==out['endpoints']['canonical']['files'];(D/'proof.json').write_text(json.dumps(out,indent=2));print(json.dumps(out,indent=2))
