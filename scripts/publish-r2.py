#!/usr/bin/env python3
"""Fail-closed full/incremental origin publication and manifest-scoped delayed GC."""
import collections, datetime, hashlib, importlib.util, io, json, mimetypes, os, re, subprocess, sys
from pathlib import Path
import boto3
from botocore.exceptions import ClientError
SPEC=importlib.util.spec_from_file_location('sync',Path(__file__).with_name('sync-r2.py'))
sync=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(sync)
CATALOG_SPEC=importlib.util.spec_from_file_location('catalog_publication',Path(__file__).with_name('catalog-publication.py'))
catalog_publication=importlib.util.module_from_spec(CATALOG_SPEC);CATALOG_SPEC.loader.exec_module(catalog_publication)
import incremental_publication as incremental
MANIFEST='managed-manifest.json'
LOCK='production-publish.lock'
OWNER='mowang7426/mowang-r2-production'
PREFIX='repo/'
GRACE=48*3600
class ScopedS3:
    """All operations are physically confined to the audited production prefix."""
    def __init__(self, client): self.client=client
    def __getattr__(self, name):
        def call(**kw):
            if 'Key' in kw: kw['Key']=PREFIX+kw['Key']
            return getattr(self.client,name)(**kw)
        return call

def audit_prefix(s3,bucket):
    marker=payload({'owner':OWNER,'version':1,'prefix':PREFIX})
    existing=read(s3,bucket,'ownership.json')
    if existing is not None:
        if existing!=marker: raise ValueError('production prefix has foreign ownership')
        return
    # Before first write list every existing key; never overwrite/adopt an external prefix.
    pages=s3.client.get_paginator('list_objects_v2').paginate(Bucket=bucket,Prefix=PREFIX)
    keys=[r['Key'] for page in pages for r in page.get('Contents',[])]
    if keys: raise ValueError('unclaimed production prefix not empty: '+json.dumps(keys))
    s3.put_object(Bucket=bucket,Key='ownership.json',Body=marker,IfNoneMatch='*')

PAT=r'debs/[0-9a-f]{64}\.deb'
def sha(b): return hashlib.sha256(b).hexdigest()
def payload(x): return json.dumps(x,ensure_ascii=True,sort_keys=True,indent=2).encode()+b'\n'
def read(s3,bucket,key):
    try:
        r=s3.get_object(Bucket=bucket,Key=key)
        try: return r['Body'].read()
        finally: r['Body'].close()
    except ClientError as e:
        if e.response['ResponseMetadata']['HTTPStatusCode']==404:return None
        raise

def public(base,key):
    # Mirror the deployed Worker's client-route allowlist. Everything else
    # (including .nojekyll and audit evidence) is verified on canonical R2.
    # Never move bulk DEB verification away from the short-domain binding.
    client_route = key not in ('ownership.json', 'physical-gc-state-v2.json') and re.fullmatch(r'(?:Release(?:\.gpg)?|InRelease|Packages(?:\.(?:gz|xz|bz2))?|[A-Za-z0-9_-]+\.(?:png|jpg|jpeg|webp|ico|json|html)|(?:debs|assets|depictions)/[^?#]+)', key)
    read_base = catalog_publication.read_base(base) if client_route else base
    return subprocess.check_output(['curl','--user-agent','Mozilla/5.0 (compatible; MowangPublisher/2.0)','--fail','--silent','--show-error','--max-redirs','0','--connect-timeout','30','--max-time','1800','--retry','5','--retry-max-time','600','--retry-all-errors',read_base.rstrip('/')+'/'+key])

def validate(m,base):
    if not isinstance(m,dict) or m.get('schema')!=1 or m.get('base')!=base or not m.get('objects'):
        raise ValueError('invalid/empty managed manifest')
    for key,row in m['objects'].items():
        if not re.fullmatch(PAT,key) or row.get('sha256')!=key[5:-4] or not isinstance(row.get('size'),int) or row['size']<=0 or row.get('refs',0)<1:
            raise ValueError('invalid managed object')
    for key,t in m.get('garbage',{}).items():
        if not re.fullmatch(PAT,key) or not isinstance(t,(float,int)) or key in m['objects']:
            raise ValueError('invalid tombstone')
    return m

def plan(previous,current,now):
    validate(current,current['base'])
    if previous is None:return {},[]
    validate(previous,current['base'])
    protected=set(current['objects'])
    for generation in current.get('history',[]): protected.update(generation.get('objects',[]))
    garbage={k:t for k,t in previous.get('garbage',{}).items() if k not in protected}
    for k in previous['objects'].keys()-protected:
        if previous['objects'][k].get('ownership')=='managed': garbage.setdefault(k,now)
    return garbage,sorted(k for k,t in garbage.items() if now-t>=GRACE)

def isolated_scope():
    prefix=os.environ.get('R2_TEST_PREFIX','')
    branch=os.environ.get('R2_TEST_BRANCH','')
    if not prefix:
        return None
    if (not re.fullmatch(r'catalog-e2e/[A-Za-z0-9_-]+/',prefix)
        or not re.fullmatch(r'catalog-e2e/[A-Za-z0-9_-]+',branch)
        or os.environ.get('GITHUB_REF')!='refs/heads/'+branch
        or os.environ.get('GITHUB_EVENT_NAME')!='workflow_dispatch'
        or os.environ.get('R2_TEST_OWNER')!='mowang7426/mowang-catalog-e2e'
        or os.environ.get('GITHUB_REPOSITORY')!='mowang7426/mowang'):
        raise ValueError('untrusted isolated publication scope')
    return prefix, branch


def freshness(commit):
    scope=isolated_scope()
    ref='refs/heads/'+scope[1] if scope else 'refs/heads/main'
    prepublish=os.environ.get('GITHUB_REF')=='refs/heads/feat/r2-deb-publish'
    if prepublish: ref='refs/heads/feat/r2-deb-publish'
    r=subprocess.run(['git','ls-remote','origin',ref],check=True,capture_output=True,text=True).stdout.split()
    if not r or r[0]!=commit:raise RuntimeError('branch changed; refuse stale publication')
    if prepublish:
        main=subprocess.run(['git','ls-remote','origin','refs/heads/main'],check=True,capture_output=True,text=True).stdout.split()[0]
        recorded=subprocess.check_output(['git','rev-parse','origin/main'],text=True).strip()
        trees=[subprocess.check_output(['git','rev-parse',x+':debs'],text=True).strip() for x in ('HEAD','origin/main')]
        if main!=recorded or trees[0]!=trees[1]:raise RuntimeError('main advanced or DEB tree differs')

def put_verify(s3,bucket,base,key,data,immutable=False):
    existing=read(s3,bucket,key)
    if existing is not None:
        if immutable: raise ValueError('immutable object already exists: '+key)
        head=s3.head_object(Bucket=bucket,Key=key)
        meta=head.get('Metadata',{})
        if meta.get('owner')!=OWNER or meta.get('owner-version')!='1':raise ValueError('refuse overwrite of external object: '+key)
        # The object may change between read and write: require its observed ETag.
        kw={'IfMatch':head['ETag']}
    else:
        kw={'IfNoneMatch':'*'}
    s3.put_object(Bucket=bucket,Key=key,Body=data,ContentType=mimetypes.guess_type(key)[0] or 'application/octet-stream',CacheControl='public, max-age=60' if key in ('Release',MANIFEST) or key.startswith('Packages') else 'public, max-age=3600',Metadata={'sha256':sha(data),'size':str(len(data)),'owner':OWNER,'owner-version':'1'},**kw)
    h=s3.head_object(Bucket=bucket,Key=key)
    if h['ContentLength']!=len(data) or h.get('Metadata',{}).get('sha256')!=sha(data) or read(s3,bucket,key)!=data or public(base,key)!=data:
        raise ValueError('published object verification failed: '+key)
    if incremental.enabled():
        if not h.get('ETag'):raise ValueError('missing published object verification ETag: '+key)
        if incremental.fence(s3,bucket,key,{'sha256':sha(data),'size':len(data)},OWNER,h.get('ETag')) is None:
            raise ValueError('published object changed before final fence: '+key)
    print('Published and S3/public verified '+key+' '+sha(data),flush=True)
    return h.get('ETag')

def publish_detail_asset(s3,bucket,base,key,data,expected,gate):
    """Reuse only a byte-verified committed projection; paths are NOT immutable.

    A single GET binds body, metadata and ETag to one observation. A final
    conditional HEAD fences replacement during the public read. Neither an
    ETag nor metadata is a substitute for reading and hashing the whole body.
    On a missing/changed owned object use the original CAS writer (including
    its independent observation); access failures and races never mean reuse.
    """
    if (not key.startswith('depictions/auto/') or
        expected != {'sha256':sha(data),'size':len(data)}):
        raise ValueError('unverified detail reuse candidate: '+key)
    gate()
    try:
        observed=s3.get_object(Bucket=bucket,Key=key)
    except ClientError as e:
        if e.response['ResponseMetadata']['HTTPStatusCode']!=404:raise
        gate();return put_verify(s3,bucket,base,key,data)
    try:
        existing=observed['Body'].read()
    finally:
        observed['Body'].close()
    meta=observed.get('Metadata',{})
    if meta.get('owner')!=OWNER or meta.get('owner-version')!='1':
        raise ValueError('refuse reuse of external object: '+key)
    valid_meta={'sha256':sha(data),'size':str(len(data)),
                'owner':OWNER,'owner-version':'1'}
    if (existing!=data or len(existing)!=len(data) or sha(existing)!=sha(data) or
        observed.get('ContentLength')!=len(data) or
        any(meta.get(k)!=v for k,v in valid_meta.items())):
        gate();return put_verify(s3,bucket,base,key,data)
    etag=observed.get('ETag')
    if not isinstance(etag,str) or not etag:
        raise ValueError('missing detail observation ETag: '+key)
    visible=public(base,key)
    if visible!=data or len(visible)!=len(data) or sha(visible)!=sha(data):
        raise ValueError('reused detail public verification failed: '+key)
    head=s3.head_object(Bucket=bucket,Key=key,IfMatch=etag)
    if (head.get('ETag')!=etag or head.get('ContentLength')!=len(data) or
        any(head.get('Metadata',{}).get(k)!=v for k,v in valid_meta.items())):
        raise ValueError('detail changed during reuse verification: '+key)
    gate()
    print('Reused and S3/public verified '+key+' '+sha(data),flush=True)
    return head['ETag']


def publish_assets(s3,bucket,base,site,index_names,detail_assets,gate,skip=frozenset()):
    """Bounded parallelism only for disjoint, strictly projected detail keys.

    Disabled mode retains legacy per-asset gates/four-item batches. Enabled
    mode gates before/after <=64-key batches, still with four full-read workers.
    On an error no later batch or live index/Release/manifest/receipt starts.
    """
    from concurrent.futures import ThreadPoolExecutor
    details=[]; etags={}
    batched = incremental.enabled()
    # A full baseline must not pay thousands of remote git/lock gates either.
    # Helpers retain byte/owner/CAS checks; enabled mode fences each <=64-key
    # batch instead, followed by the unchanged final pre-index/Release gates.
    detail_gate = (lambda: None) if batched else gate
    for path in sorted(site.rglob('*')):
        if not path.is_file():continue
        key=path.relative_to(site).as_posix()
        if key in index_names|{'Release'} or key in skip:continue
        if key in detail_assets:
            details.append((key,path))
        else:
            gate();etags[key]=put_verify(s3,bucket,base,key,path.read_bytes())
    def detail(item):
        key,path=item
        return key,publish_detail_asset(s3,bucket,base,key,path.read_bytes(),detail_assets[key],detail_gate)
    batch_size = 64 if batched else 4
    with ThreadPoolExecutor(max_workers=4) as workers:
        for start in range(0,len(details),batch_size):
            if batched:gate()
            etags.update(workers.map(detail,details[start:start+batch_size]))
            if batched:gate()
    return etags


def verify_indexes(site):
    import gzip,bz2,lzma
    raw=(site/'Packages').read_bytes()
    if not raw:raise ValueError('empty index')
    for ext,fn in [('gz',gzip.decompress),('bz2',bz2.decompress),('xz',lzma.decompress)]:
        if fn((site/('Packages.'+ext)).read_bytes())!=raw:raise ValueError('compression mismatch')
    text=(site/'Release').read_text()
    for field in ['Origin: 莫忘专属备份源','Label: 莫忘专属备份源','Components: main','Suite: stable','Codename:','Date:','Architectures:','SHA256:']:
        if field not in text:raise ValueError('missing Release field '+field)
    section=None
    algorithms={'MD5Sum':'md5','SHA1':'sha1','SHA256':'sha256','SHA512':'sha512'}
    seen=set()
    for line in text.split('\n'):
        if line.endswith(':') and not line.startswith(' '): section=line[:-1]
        elif line.startswith(' ') and section in algorithms:
            digest,size,name=line.split()
            if '/' in name or not name.startswith('Packages'):raise ValueError('unsafe Release file')
            data=(site/name).read_bytes()
            if int(size)!=len(data) or hashlib.new(algorithms[section],data).hexdigest()!=digest:raise ValueError('Release digest mismatch: '+section+' '+name)
            seen.add((section,name))
    for p in site.glob('Packages*'):
        if ('SHA256',p.name) not in seen:raise ValueError('missing Release SHA256')

def main():
    # A failed rerun must never leave an earlier local success artifact behind.
    for artifact in ('r2-publication-result.json','r2-publication-receipt.json'):
        Path(artifact).unlink(missing_ok=True)
    global PREFIX, OWNER
    scope=isolated_scope()
    base=os.environ['R2_PUBLIC_BASE_URL'].rstrip('/')
    if scope:
        PREFIX=scope[0]; OWNER=os.environ['R2_TEST_OWNER']
        if base!='https://pub-f47a5a9b45724684be0f3f006e95e609.r2.dev/'+PREFIX.rstrip('/'):
            raise ValueError('isolated public base must match exact trusted prefix')
    elif not base.endswith('/repo'): raise ValueError('production public base must end /repo')
    bucket=os.environ['R2_BUCKET'];commit=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    prepublish=os.environ.get('GITHUB_EVENT_NAME')=='workflow_dispatch' and os.environ.get('GITHUB_REF')=='refs/heads/feat/r2-deb-publish' and os.environ.get('R2_PREPUBLISH')=='true'
    if os.environ.get('GITHUB_REF')!='refs/heads/main' and not prepublish and not scope:raise RuntimeError('production only on main or explicitly trusted prepublish dispatch')
    freshness(commit)
    s3=ScopedS3(boto3.client('s3',endpoint_url='https://'+os.environ['R2_ACCOUNT_ID']+'.r2.cloudflarestorage.com',region_name='auto'))
    audit_prefix(s3,bucket)
    import r2_shared_lock
    mutex_context = r2_shared_lock.hold(s3, bucket, PREFIX, key_prefix='')
    mutex = mutex_context.__enter__()
    def gate():
        freshness(commit)
        mutex.verify()
    try:
        prior=read(s3,bucket,MANIFEST)
        previous=validate(json.loads(prior),base) if prior is not None else None
        site=Path('_site');verify_indexes(site)
        objects={};files={};sources={}
        catalog_mode=(Path('packages').is_dir() or Path('catalog-state/processed.json').exists() or
            subprocess.run(['git','cat-file','-e',commit+':catalog-state/processed.json'],
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0)
        records=verified=attestations=None
        trusted=None; asset_evidence={}; noop=False
        detail_assets={}
        if catalog_mode:
            # Never fall back to stale inbox blobs when permanent records exist.
            # Pending uploads must already have passed archive validation, R2
            # verification and the import CAS transaction in this same job.
            records,ledger=catalog_publication.snapshot('.',commit)
            if not re.fullmatch(r'[0-9]+',os.environ.get('GITHUB_RUN_ID','')) or not re.fullmatch(r'[0-9]+',os.environ.get('GITHUB_RUN_ATTEMPT','1')):
                raise ValueError('catalog production receipt requires trusted numeric GitHub run/attempt')
            if (site/'Packages').read_bytes()!=catalog_publication.c.publication_render(records, '.'):
                raise ValueError('site index is not the exact committed catalog rendering')
            detail_assets = {}
            if Path('details-publication.json').exists():
                detail_assets = catalog_publication.c.projection().verify(records, '.', site)
            if incremental.enabled():
                trusted=incremental.load(s3,bucket,OWNER,base,previous,commit,
                    scope[1] if scope else 'main',prior)
            # Any archive still in inbox MUST obtain same-run full evidence so
            # the existing exact-blob cleanup policy is never weakened.
            inbox=catalog_publication.c.tree_snapshot('.',commit)
            force_keys={r['object_key'] for r in records if inbox.get(
                catalog_publication.c.unb64(r['source']['filename_b64']))==r['source']['git_blob']}
            if trusted:
                removed=set(trusted['proof']['manifest']['objects'])-set(
                    catalog_publication.catalog_objects(records)[0])
                if removed:
                    # Unlisting is an index delta, not authorization to DELETE.
                    # Remaining objects still satisfy every per-object carry fence.
                    print('INCREMENTAL UNLIST DELTA: '+str(len(removed))+
                        ' objects; physical GC deferred to full audit',flush=True)
            objects,files,verified,attestations=catalog_publication.verify_objects(
                s3,bucket,base,records,OWNER,previous=previous,gate=gate,
                trusted=trusted,force_keys=force_keys)
        else:
            # Compatibility for unmigrated repositories and original regressions.
            for p in sorted(Path('debs').glob('*.deb')):
                with p.open('rb') as f:size,digest=sync.digest(f)
                key='debs/'+digest+'.deb';files[p.name]=key
                if key not in objects:
                    sources[key]=p
                    objects[key]={'sha256':digest,'size':size,'refs':0}
                objects[key]['refs']+=1
            from concurrent.futures import ThreadPoolExecutor
            def upload(item):
                key,path=item
                owned=previous is not None and previous['objects'].get(key,{}).get('ownership')=='managed'
                return key,sync.sync_one(s3,bucket,path,base,owner=OWNER,previous_owned=owned)
            with ThreadPoolExecutor(max_workers=2) as workers:
                for key,ownership in workers.map(upload,sources.items()):objects[key]['ownership']=ownership
        raw=(site/'Packages').read_bytes().decode('utf-8','surrogateescape')
        rows=[]
        for block in raw.strip('\n').split('\n\n'):
            fields=dict(line.split(': ',1) for line in block.split('\n') if ': ' in line and not line.startswith((' ','\t')))
            rows.append((fields['Filename'],int(fields['Size']),fields['SHA256']))
        expected=collections.Counter((k,objects[k]['size'],objects[k]['sha256']) for k in files.values())
        if collections.Counter(rows)!=expected:raise ValueError('full index coverage differs from repository DEBs')
        current={'schema':1,'base':base,'commit':commit,'files':files,'objects':objects,'release_sha256':sha((site/'Release').read_bytes()),'published_at':datetime.datetime.now(datetime.timezone.utc).timestamp()}
        current['history']=(([{'commit':previous['commit'],'objects':list(previous['objects'])}]+previous.get('history',[]))[:3] if previous else [])
        current['physical_gc_enabled']=bool(catalog_mode and not prepublish and not trusted)
        if trusted:current['physical_gc_deferred_reason']='incremental proof; require full audit for GC'
        if catalog_mode:
            current['source_of_truth']='packages/*.json'
            current['catalog_sha256']=catalog_publication.c.sha(catalog_publication.c.encoded(sorted(records,key=lambda r:r['id'])))
            current['index_sha256']=sha((site/'Packages').read_bytes())
            if detail_assets:
                current['details']={'schema':1,'assets':detail_assets,'projection_sha256':sha(payload(detail_assets))}
        garbage,candidates=plan(previous,current,current['published_at']);current['garbage']=garbage
        index_names={p.name for p in site.glob('Packages*') if p.is_file()}
        if catalog_mode and incremental.enabled():
            current['site_assets']=incremental.asset_rows(site,index_names)
            asset_evidence=incremental.carry_assets(s3,bucket,OWNER,current['site_assets'],trusted,gate)
            # A no-change publication still emits a SAME-RUN receipt for cleanup,
            # but does not rewrite identical live indexes or all static assets.
            noop=bool(trusted and current['catalog_sha256']==previous.get('catalog_sha256') and
                current['site_assets']==previous.get('site_assets') and
                len(asset_evidence)==len(current['site_assets']))
            if noop:
                gate()
                for name in sorted(index_names|{'Release'}):
                    raw=incremental.owned_get(s3,bucket,name,OWNER)
                    if public(base,name)!=raw:raise ValueError('no-op public index mismatch')
                    (site/name).write_bytes(raw)
                verify_indexes(site)
                if sha((site/'Packages').read_bytes())!=current['index_sha256']:
                    raise ValueError('no-op catalog differs from current live Packages')
                if sha((site/'Release').read_bytes())!=previous['release_sha256']:
                    raise ValueError('no-op Release differs from trusted publication')
                current['release_sha256']=previous['release_sha256']
                gate()
        gate()
        # Keep immutable per-version index snapshots. Root multi-object PUT is not atomic.
        for p in ([] if noop else sorted(site.iterdir())):
            if p.is_file() and (p.name.startswith('Packages') or p.name=='Release'):
                snap='snapshots/'+commit+'/'+p.name
                existing=read(s3,bucket,snap)
                if existing is None:put_verify(s3,bucket,base,snap,p.read_bytes())
                elif existing!=p.read_bytes():print('Snapshot already retained from earlier run: '+snap,flush=True)
        # Finish slow depiction/assets publication before replacing live indexes.
        # Fixed paths still have a cross-object window (and client/CDN caching);
        # this is deliberately not an atomic snapshot or by-hash implementation.
        index_names={p.name for p in site.glob('Packages*') if p.is_file()}
        full_asset_etags={}
        if not noop:
            full_asset_etags=publish_assets(s3,bucket,base,site,index_names,detail_assets,gate,skip=set(asset_evidence))
        if catalog_mode and incremental.enabled():
            for key,row in current['site_assets'].items():
                if key not in asset_evidence:
                    tag=full_asset_etags.get(key)
                    if not tag:raise ValueError('missing full asset verification: '+key)
                    # put_verify/reuse performed R2 + public full-byte reads and
                    # a conditional final HEAD; record those facts explicitly.
                    asset_evidence[key]=dict(row,etag=tag,mode='full',
                        s3_full_get_verified=True,public_full_get_verified=True)
        # Short final commit segment: retain every per-object freshness, lock,
        # ownership, CAS and authenticated/public verification gate, then Release.
        for name in ([] if noop else sorted(index_names)):
            p=site/name
            gate();put_verify(s3,bucket,base,name,p.read_bytes())
        gate()
        if not noop:put_verify(s3,bucket,base,'Release',(site/'Release').read_bytes())
        # Read all public indexes back after Release, not just PUT responses.
        for p in site.glob('Packages*'):
            if public(base,p.name)!=p.read_bytes():raise ValueError('post-Release index mismatch')
        gate();put_verify(s3,bucket,base,MANIFEST,payload(current))
        if catalog_mode:
            # This receipt is emitted only after all object and index checks AND
            # the authoritative manifest have passed authenticated/public reads.
            # Trusted consumers obtain it from this job or owned immutable key,
            # never accept an inbox-supplied receipt as authorization.
            gate()
            proof=catalog_publication.receipt(records,commit,site,objects,verified,attestations,
                base,os.environ.get('GITHUB_RUN_ID'),payload(current),trusted=trusted)
            run=os.environ.get('GITHUB_RUN_ID','')
            attempt=os.environ.get('GITHUB_RUN_ATTEMPT','1')
            if not re.fullmatch(r'[0-9]+',run) or not re.fullmatch(r'[0-9]+',attempt):
                raise ValueError('catalog production receipt requires trusted numeric GitHub run/attempt')
            if incremental.enabled():
                proof.update(schema=2,run_attempt=attempt,manifest=current,
                    implementation_sha256=incremental.fingerprint(),
                    parent_receipt=trusted['reference'] if trusted else None,
                    depth=trusted['depth'] if trusted else 0,
                    asset_attestations=asset_evidence,
                    verification_mode='incremental' if trusted else 'full',no_op=noop,
                    verification_summary={
                        'objects_full_now':sum(v['full_get_hash_verified'] is True for v in verified.values()),
                        'objects_carried':sum(v.get('mode')=='carried' for v in verified.values()),
                        'bytes_full_now':sum(v['size'] for v in verified.values() if v['full_get_hash_verified'] is True),
                        'bytes_carried':sum(v['size'] for v in verified.values() if v.get('mode')=='carried'),
                        'assets_full_now':sum(a['mode']=='full' for a in asset_evidence.values()),
                        'assets_carried':sum(a['mode']=='carried' for a in asset_evidence.values())})
            receipt_key='receipts/'+commit+'/'+run+'-'+attempt+'.json'
            put_verify(s3,bucket,base,receipt_key,payload(proof),immutable=True)
            gate()
            if proof.get('schema') == 2:
                print('VERIFICATION SUMMARY '+json.dumps(proof['verification_summary'],sort_keys=True),flush=True)
            print('CATALOG RECEIPT '+json.dumps({'key':receipt_key,'sha256':sha(payload(proof)),
                'commit':commit,'records':len(records),'cleanup_enabled':False}),flush=True)
        print('CLEANUP PLAN '+json.dumps({'first_publication':previous is None,'candidates':candidates,'deferred':garbage},sort_keys=True),flush=True)
        gc_result = {'deleted': []}
        if current['physical_gc_enabled'] or (trusted and not prepublish):
            import r2_gc_publication
            import types
            # Fast publications can revoke restored candidates, but cannot
            # initialize/confirm absence, advance its clock or DELETE a DEB.
            gc_result = r2_gc_publication.after_publication(types.SimpleNamespace(**globals()),
                s3, bucket, base, current, receipt_key, proof, gate,
                prior_manifest_sha256=sha(prior) if prior is not None else None,
                audit=current['physical_gc_enabled'])
        if catalog_mode and incremental.enabled():
            # Last write after the existing GC fences. An interrupted transaction
            # leaves a stale pointer -> manifest mismatch -> next run FULL.
            gate()
            put_verify(s3,bucket,base,incremental.POINTER,payload({'schema':1,
                'receipt':incremental.ref(proof,payload(proof),receipt_key)}))
            gate()
    finally:
        mutex_context.__exit__(*sys.exc_info())
    # Neither a failed final gate nor a failed owner-checked unlock can leave
    # local success artifacts for a later artifact uploader/cleanup consumer.
    print(('INCREMENTAL NO-OP PASS ' if noop else 'INCREMENTAL COVERAGE PASS ' if trusted else 'FULL COVERAGE PASS ')+json.dumps({'commit':commit,'packages':len(files),'unique_objects':len(objects),'bytes':sum(x['size'] for x in objects.values()),'deleted':len(gc_result['deleted']),'physical_gc_enabled':current['physical_gc_enabled'],'deferred':len(current['garbage'])}),flush=True)
    if catalog_mode:
        Path('r2-publication-receipt.json').write_bytes(payload(proof))
    Path('r2-publication-result.json').write_bytes(payload(current))
if __name__=='__main__':main()
