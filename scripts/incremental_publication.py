#!/usr/bin/env python3
"""Authenticated bounded receipt-chain reuse. No writes, no environment secrets in output.

An ETag is a change fence, never a content hash. Only same-owner objects with a
prior full-byte proof and the SAME ETag may be carried. Missing evidence falls
back to full reads; denied access/foreign ownership/conditional races fail closed.
"""
import hashlib, json, os, re, subprocess, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
POINTER = 'publication-proof-head.json'
MAX_DEPTH = 8

def sha(b): return hashlib.sha256(b).hexdigest()
def encoded(x): return json.dumps(x,ensure_ascii=True,sort_keys=True,indent=2).encode()+b'\n'
def enabled(): return os.environ.get('R2_INCREMENTAL_PUBLISH') == '1'
def fingerprint():
    names = ['scripts/publish-r2.py','scripts/catalog-publication.py','scripts/incremental_publication.py',
             'scripts/catalog.py','scripts/catalog-projection.py','scripts/build-details.py',
             'scripts/r2_gc_publication.py','scripts/r2-physical-gc.py',
             'scripts/sync-r2.py','scripts/r2_object_claims.py','scripts/r2_shared_lock.py',
             'scripts/import-catalog.py','scripts/catalog-build.py','scripts/update-repository.sh',
             'scripts/publish-indexes.sh','build.sh','validate-repo.sh',
             '.github/workflows/update-repository.yml','details-publication.json']
    names += [str(p) for p in sorted(Path('detail-assets').rglob('*')) if p.is_file()]
    return sha(encoded({n:sha(Path(n).read_bytes()) for n in names if Path(n).is_file()}))

class MissingEvidence(ValueError): pass

def owned_get(s3,bucket,key,owner):
    from botocore.exceptions import ClientError
    try: r=s3.get_object(Bucket=bucket,Key=key)
    except ClientError as e:
        if e.response['ResponseMetadata']['HTTPStatusCode']==404: raise MissingEvidence('missing '+key)
        raise
    try: raw=r['Body'].read()
    finally: r['Body'].close()
    m=r.get('Metadata',{})
    if m.get('owner')!=owner or m.get('owner-version')!='1': raise PermissionError('foreign evidence owner: '+key)
    if r.get('ContentLength')!=len(raw) or m.get('sha256')!=sha(raw) or m.get('size')!=str(len(raw)):
        raise MissingEvidence('evidence metadata mismatch: '+key)
    return raw

def succeeded(proof,branch):
    """R2 owner stamp alone is not a successful Actions publisher provenance."""
    run=str(proof.get('run_id','')); attempt=str(proof.get('run_attempt',''))
    if not run.isdigit() or not attempt.isdigit(): raise MissingEvidence('invalid prior run')
    token=os.environ.get('GITHUB_TOKEN')
    if not token: raise MissingEvidence('no Actions provenance credential')
    def get(path):
        req=urllib.request.Request('https://api.github.com/repos/mowang7426/mowang/'+path,
            headers={'Authorization':'Bearer '+token,'Accept':'application/vnd.github+json'})
        with urllib.request.urlopen(req,timeout=30) as r:return json.load(r)
    info=get('actions/runs/'+run)
    if (info.get('path')!='.github/workflows/update-repository.yml' or info.get('head_branch')!=branch or
        info.get('run_attempt')!=int(attempt) or info.get('event') not in ('push','schedule','workflow_dispatch')):
        raise MissingEvidence('prior run provenance mismatch')
    head = info.get('head_sha', '')
    if (not re.fullmatch(r'[0-9a-f]{40}', head) or
        subprocess.run(['git','merge-base','--is-ancestor',head,proof['commit']],
                       capture_output=True).returncode):
        raise MissingEvidence('publisher event is not an ancestor of receipt commit')
    name='publish' if branch=='main' else 'isolated_publish'
    for page in range(1,101):
        jobs=get(f'actions/runs/{run}/attempts/{attempt}/jobs?per_page=100&page={page}')['jobs']
        if any(j.get('name')==name and j.get('conclusion')=='success' for j in jobs):return
        if len(jobs)<100:break
    raise MissingEvidence('prior publisher has not succeeded')

def ref(proof,raw,key): return {'key':key,'sha256':sha(raw),'commit':proof['commit']}

def load(s3,bucket,owner,base,previous,commit,branch,prior_raw):
    """Absent/schema/chain errors choose FULL, never suppress ownership failures.

    Current head must descend from the receipt commit. An incomplete prior
    transaction (manifest advanced but pointer not) invalidates the fast path.
    Every chain link is authenticated, content-addressed and bounded; v1 cannot
    silently seed a v2 proof. Full baseline migration is intentionally required.
    """
    if not enabled() or os.environ.get('FORCE_FULL_VERIFY') == '1' or not previous:return None
    try:
        if owned_get(s3,bucket,'managed-manifest.json',owner) != prior_raw:
            raise MissingEvidence('live manifest changed while loading proof')
        pointer=json.loads(owned_get(s3,bucket,POINTER,owner))
        if pointer.get('schema')!=1:raise MissingEvidence('pointer schema')
        link=pointer['receipt']; chain=[];seen=set()
        for depth in range(MAX_DEPTH+1):
            key=link['key']
            if not re.fullmatch(r'receipts/[0-9a-f]{40}/[0-9]+-[0-9]+\.json',key) or key in seen:
                raise MissingEvidence('invalid/cyclic receipt key')
            seen.add(key);raw=owned_get(s3,bucket,key,owner)
            if sha(raw)!=link['sha256']:raise MissingEvidence('receipt hash mismatch')
            p=json.loads(raw)
            if (p.get('schema')!=2 or p.get('success') is not True or p.get('commit')!=link['commit'] or
                p.get('base')!=base or key!=f"receipts/{p['commit']}/{p['run_id']}-{p['run_attempt']}.json" or
                p.get('implementation_sha256')!=fingerprint() or
                p.get('manifest_sha256')!=sha(encoded(p['manifest']))):
                raise MissingEvidence('receipt/manifest/code binding mismatch')
            m=p['manifest']
            for field in ['commit','catalog_sha256','index_sha256','release_sha256']:
                if p.get(field)!=m.get(field):raise MissingEvidence('manifest identity mismatch')
            if depth==0 and encoded(m)!=prior_raw:raise MissingEvidence('live manifest differs from proof head')
            chain.append(p)
            link=p.get('parent_receipt')
            if not link:break
        else:raise MissingEvidence('receipt chain limit')
        # Validate origin and every carry transition, oldest first.
        ordered_chain = list(reversed(chain))
        for i,p in enumerate(ordered_chain):
            parent=None if i==0 else ordered_chain[i-1]
            if p.get('depth')!=(0 if parent is None else parent['depth']+1):raise MissingEvidence('invalid chain depth')
            if set(p['object_attestations']) != set(p['manifest']['objects']):
                raise MissingEvidence('incomplete object attestations')
            for key,v in p['verified_objects'].items():
                a=p['object_attestations'][key];row=p['manifest']['objects'][key]
                if a.get('owner') != owner:raise MissingEvidence('object proof owner mismatch')
                validate_object(row,v,a,parent,key)
            if set(p['verified_objects'])!=set(p['manifest']['objects']):raise MissingEvidence('incomplete object proof')
            for key,a in p.get('asset_attestations',{}).items():
                row=p['manifest']['site_assets'][key]
                validate_asset(row,a,parent,key)
            if set(p.get('asset_attestations',{}))!=set(p['manifest'].get('site_assets',{})):
                raise MissingEvidence('incomplete asset proof')
        p=chain[0]
        if p['depth']>=MAX_DEPTH:raise MissingEvidence('periodic full baseline required')
        if subprocess.run(['git','merge-base','--is-ancestor',p['commit'],commit],capture_output=True).returncode:
            raise MissingEvidence('rollback/non-ancestor receipt')
        succeeded(p,branch)
        return {'proof':p,'reference':pointer['receipt'],'depth':p['depth']+1}
    except (MissingEvidence,KeyError,TypeError,ValueError,AttributeError) as e:
        print('INCREMENTAL FALLBACK FULL: '+str(e),flush=True);return None
    # Network/auth errors deliberately propagate: no stale proof on unavailable provenance.

def validate_object(row,v,a,parent,key):
    if (v.get('sha256')!=row['sha256'] or v.get('size')!=row['size'] or
        v.get('head_metadata_verified') is not True or not a.get('etag') or
        a.get('owner_version')!='1' or not a.get('git_blob')):raise MissingEvidence('invalid object evidence')
    if v.get('mode')=='carried':
        if (parent is None or v.get('full_get_hash_verified') is not False or
            a.get('s3_full_get_verified') is not False or a.get('public_full_get_verified') is not False or
            v.get('carried_from')!=parent['manifest_sha256'] or
            parent['manifest']['objects'].get(key)!=row or
            a.get('etag')!=parent['object_attestations'][key].get('etag') or
            a.get('git_blob')!=parent['object_attestations'][key].get('git_blob') or
            a.get('owner')!=parent['object_attestations'][key].get('owner')):
            raise MissingEvidence('broken carried object proof')
    elif not (v.get('mode') in (None, 'full') and
              v.get('full_get_hash_verified') is True and a.get('s3_full_get_verified') is True and
              a.get('public_full_get_verified') is True):raise MissingEvidence('missing full object proof')

def validate_asset(row,a,parent,key):
    if a.get('sha256')!=row['sha256'] or a.get('size')!=row['size'] or not a.get('etag'):
        raise MissingEvidence('asset evidence mismatch')
    if a.get('mode')=='carried':
        if (parent is None or a.get('s3_full_get_verified') is not False or
            a.get('public_full_get_verified') is not False or
            a.get('carried_from')!=parent['manifest_sha256'] or
            parent['manifest'].get('site_assets',{}).get(key)!=row or
            parent['asset_attestations'][key].get('etag')!=a['etag']):raise MissingEvidence('broken asset chain')
    elif not (a.get('mode')=='full' and a.get('s3_full_get_verified') is True and
              a.get('public_full_get_verified') is True):raise MissingEvidence('missing full asset proof')

def fence(s3,bucket,key,row,owner,etag=None):
    from botocore.exceptions import ClientError
    kw={'Bucket':bucket,'Key':key}
    if etag:kw['IfMatch']=etag
    try:h=s3.head_object(**kw)
    except ClientError as e:
        if e.response['ResponseMetadata']['HTTPStatusCode']==404:return None
        # 412 means a concurrent replacement, NOT permission to overwrite/reuse.
        raise
    m=h.get('Metadata',{})
    if m.get('owner')!=owner or m.get('owner-version')!='1':raise PermissionError('foreign object owner: '+key)
    if (h.get('ContentLength')!=row['size'] or m.get('sha256')!=row['sha256'] or
        m.get('size')!=str(row['size']) or not h.get('ETag')):return None
    if etag and h['ETag']!=etag:raise ValueError('conditional ETag fence failed: '+key)
    return h['ETag']

def asset_rows(site,index_names):
    return {p.relative_to(site).as_posix():{'sha256':sha(p.read_bytes()),'size':p.stat().st_size}
            for p in sorted(Path(site).rglob('*')) if p.is_file() and p.relative_to(site).as_posix() not in index_names|{'Release'}}

def carry_assets(s3,bucket,owner,rows,trusted,gate):
    carried={}
    if not trusted:return carried
    p=trusted['proof'];items=[(k,r) for k,r in rows.items() if p['manifest'].get('site_assets',{}).get(k)==r]
    def one(item):
        k,r=item;a=p['asset_attestations'][k]
        tag=fence(s3,bucket,k,r,owner,a['etag'])
        return k, None if tag is None else dict(r,etag=tag,mode='carried',carried_from=p['manifest_sha256'],
            s3_full_get_verified=False,public_full_get_verified=False)
    # Bounded batches, no Git or lock request for each of thousands of resources.
    with ThreadPoolExecutor(max_workers=16) as pool:
        for start in range(0,len(items),64):
            gate()
            for k,a in pool.map(one,items[start:start+64]):
                if a:carried[k]=a
            gate()
    return carried
