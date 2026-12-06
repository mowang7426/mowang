#!/usr/bin/env python3
"""Publisher-only future GC integration. No standalone receipt/path CLI.

State advances only after a complete successful publisher receipt. A failure
before that point cannot confirm absence or create new deletion candidates.
"""
import copy
import importlib.util
import json
import os
from pathlib import Path
import re
import time

spec = importlib.util.spec_from_file_location('physical_gc', Path(__file__).with_name('r2-physical-gc.py'))
gc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gc)
STATE = 'physical-gc-state-v2.json'


def clock(prefix):
    value = os.environ.get('R2_GC_TEST_NOW')
    if value is None:
        return time.time()
    # Clock injection is impossible for production and old general test scopes.
    import r2_shared_lock
    if (not re.fullmatch(r'catalog-e2e/r2-gc-[A-Za-z0-9_-]+/', prefix) or
            prefix != r2_shared_lock.scope()):
        raise ValueError('GC clock override is restricted to r2-gc isolated test scope')
    return float(value)


def validate_state(value, owner, prefix, now):
    if (value.get('schema') not in (2,3) or value.get('owner') != owner or
            value.get('prefix') != prefix):
        raise ValueError('old or foreign physical GC state; manual review required')
    if 'live_manifest_sha256' in value:
        binding = value['live_manifest_sha256']
        if not isinstance(binding, str) or not re.fullmatch('[0-9a-f]{64}', binding):
            raise ValueError('invalid GC live manifest binding')
    state = value['engine']
    if state.get('schema') != 1 or state['observed_at'] > now:
        raise ValueError('invalid GC clock/schema')
    gc.objects(state)
    if value['schema']==3:
        present=state.get('present_receipts')
        if not isinstance(present,dict) or set(present)!=set(state['objects']):
            raise ValueError('incomplete per-object present receipts')
        if any(not isinstance(v,str) or not re.fullmatch('[0-9a-f]{64}',v) for v in present.values()):
            raise ValueError('invalid present receipt identity')
    for field in ('last_receipt', 'baseline_receipt'):
        if not re.fullmatch('[0-9a-f]{64}', state[field]):
            raise ValueError('invalid receipt hash')
    for key, event in state['pending'].items():
        gc.objects({'objects': {key: event['object']}})
        if (event['object']['ownership'] != 'managed' or key in state['objects'] or
                not isinstance(event['removed_at'], (float, int)) or
                event['removed_at'] > state['observed_at'] or
                type(event['confirmations']) is not int or event['confirmations'] < 1):
            raise ValueError('invalid candidate event')
        for field in ('last_present_receipt', 'first_absent_receipt'):
            if not re.fullmatch('[0-9a-f]{64}', event[field]):
                raise ValueError('invalid candidate receipt')
    return state


def after_publication(pub, s3, bucket, base, current, receipt_key, proof, gate, *,
                      prior_manifest_sha256, audit=True):
    """Only invoked in publisher's still-held shared critical section.

    pub is the publisher module: supplies authenticated reads/CAS puts and curl.
    Git head must still equal the published commit. Legitimate later inbox-only
    cleanup is handled by the NEXT schedule publication, not by weakening gate.
    prior_manifest_sha256 is captured from raw live bytes BEFORE this transaction
    replaces them. Comparing to the new manifest would reset every audit; using
    the final proof-head instead would miss failed journal writes after restore.
    """
    now = clock(pub.PREFIX)
    receipt_raw = pub.payload(proof)
    manifest_raw = pub.payload(current)
    receipt_sha = gc.digest(receipt_raw)
    if (not proof.get('success') or proof.get('commit') != current['commit'] or
            proof.get('manifest_sha256') != gc.digest(manifest_raw) or
            proof.get('catalog_sha256') != current.get('catalog_sha256') or
            proof.get('index_sha256') != current.get('index_sha256') or
            proof.get('release_sha256') != current['release_sha256'] or
            not re.fullmatch(r'receipts/[0-9a-f]{40}/[0-9]+-[0-9]+\.json', receipt_key)):
        raise ValueError('untrusted publisher receipt')

    def live_gate():
        gate()  # exact branch head AND mutex token/run/scope
        if gc.owned_bytes(s3, bucket, receipt_key, pub.OWNER) != receipt_raw:
            raise ValueError('immutable receipt mismatch')
        if gc.owned_bytes(s3, bucket, pub.MANIFEST, pub.OWNER) != manifest_raw:
            raise ValueError('live manifest changed')
        for key, field in [('Release', 'release_sha256'), ('Packages', 'index_sha256')]:
            raw = gc.owned_bytes(s3, bucket, key, pub.OWNER)
            if gc.digest(raw) != current[field] or pub.public(base, key) != raw:
                raise ValueError('live public/S3 index mismatch')
        gate()
        return receipt_sha

    live_gate()
    old_raw = pub.read(s3, bucket, STATE)
    old = None
    if old_raw is not None:
        if gc.owned_bytes(s3, bucket, STATE, pub.OWNER) != old_raw:
            raise ValueError('GC state changed')
        old_wrapper=json.loads(old_raw)
        old = validate_state(old_wrapper, pub.OWNER, pub.PREFIX, now)
        if old_wrapper['schema']==2:
            old=copy.deepcopy(old)
            old['present_receipts']={key:old['last_receipt'] for key in old['objects']}
        if (old_wrapper['schema']==2 or
                old_wrapper.get('live_manifest_sha256') != prior_manifest_sha256 or
                'live_manifest_sha256' not in old_wrapper):
            # A live publication may have restored a key but failed its state
            # write (including an ambiguous commit). The prior live bytes, NOT
            # the new manifest or proof-head, must match our last reconciliation.
            # Missing legacy binding has the same conservative meaning. Keep
            # ONLY already-tracked evidence; never claim this receipt saw these
            # pending objects present, and never adopt history/garbage/orphans.
            old=copy.deepcopy(old)
            for key,event in old['pending'].items():
                old['objects'][key]=copy.deepcopy(event['object'])
                old['present_receipts'][key]=event['last_present_receipt']
            old['pending']={}
    if not audit:
        if current.get('physical_gc_enabled') or proof.get('verification_mode')!='incremental':
            raise ValueError('presence-only reconciliation requires incremental receipt')
        restored=sorted(set(old['pending']) & set(current['objects'])) if old else []
        engine=gc.note_present(old,current,receipt_sha,now)
        wrapper={'schema':3,'owner':pub.OWNER,'prefix':pub.PREFIX,'engine':engine,
                 'live_manifest_sha256':gc.digest(manifest_raw)}
        validate_state(wrapper,pub.OWNER,pub.PREFIX,now)
        if old_raw!=pub.payload(wrapper):
            live_gate()
            pub.put_verify(s3,bucket,base,STATE,pub.payload(wrapper))
            live_gate()
        result={'deleted':[],'restored':restored,'audit':False}
        print('PHYSICAL GC PRESENCE ONLY '+json.dumps(result,sort_keys=True),flush=True)
        return result
    engine = gc.observe(old, current, receipt_sha, now)
    wrapper = {'schema': 3, 'owner': pub.OWNER, 'prefix': pub.PREFIX, 'engine': engine,
               'live_manifest_sha256': gc.digest(manifest_raw)}
    validate_state(wrapper, pub.OWNER, pub.PREFIX, now)
    live_gate()
    # put_verify does IfNoneMatch for baseline, IfMatch on existing state.
    pub.put_verify(s3, bucket, base, STATE, pub.payload(wrapper))
    result = gc.delete_coordinated(s3, bucket, pub.OWNER, engine, now, live_gate)
    if result['deleted'] or result['absent']:
        for key in result['deleted'] + result['absent']:
            engine['pending'].pop(key, None)
        live_gate()
        pub.put_verify(s3, bucket, base, STATE, pub.payload(wrapper))
    result.update(baseline=old is None, pending=len(engine['pending']),
                  future_only=True, grace_seconds=gc.GRACE, receipt_sha256=receipt_sha)
    Path('r2-physical-gc-result.json').write_bytes(pub.payload(result))
    print('PHYSICAL GC ' + json.dumps(result, sort_keys=True), flush=True)
    return result
