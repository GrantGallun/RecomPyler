"""Whole-program admission data. Publishing is offline; runtime never measures.

The native module supplies one build-time policy stamp. A fast module index is
only a prefilter; this receipt, exact source membership, DLL bytes and the native
loader's own source/ABI checks must all agree before installation.
"""
import hashlib
import json
import math
import marshal
from pathlib import Path
import re

_SHA=re.compile('[0-9a-f]{64}\\Z')


def _sha(value):return type(value) is str and _SHA.fullmatch(value) is not None


def _serialized(value):return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8')


def script_context(path,arguments=(),*,source=None):
    path=Path(path).resolve()
    if any(type(value) is not str for value in arguments):raise TypeError('string script arguments required')
    payload=dict(kind='script',path=str(path),arguments=list(arguments),source_sha256=hashlib.sha256(path.read_bytes() if source is None else source).hexdigest())
    return hashlib.sha256(_serialized(payload)).hexdigest()


def member_identity(function,stamp):
    from recompyler import _rploader
    code=function.__code__
    # Reuse the loader's bounded constant-tree validation before the unshared
    # encoding; a small shared DAG must not expand without its existing limit.
    _rploader.code_digest(code)
    source=Path(code.co_filename)
    source_bytes=source.read_bytes()
    # Format 3+ includes refcount-dependent sharing flags. The compiler holding
    # co_consts must not invalidate a program receipt. Format 2 retains code,
    # nested constants and observer metadata without encoding reference counts.
    # This key only identifies program membership; native source/alias guards
    # and the legacy object-cache key remain independent admission checks.
    key=hashlib.sha256(b'recompyler-program-member-v1\0'+marshal.dumps((stamp,code,source_bytes),2)).hexdigest()
    return dict(module=function.__module__,qualname=function.__qualname__,firstlineno=code.co_firstlineno,
        identity=function.__module__+':'+function.__qualname__+':'+str(code.co_firstlineno),
        key=key,source_path=str(source.resolve()),
        source_sha256=hashlib.sha256(source_bytes).hexdigest())


def policy_stamp(cache):
    # Explicit tags are useful to callers managing an isolated versioned cache.
    # Default delivery never hashes compiler sources or imports LLVM for a tag.
    if cache._compiler_tag is not None:return cache._compiler_tag
    from recompyler import _rploader
    return _rploader.build_stamp()


def _members(members):
    if type(members) is not list or not members:raise ValueError('nonempty exact member set required')
    identities=set()
    for member in members:
        if type(member) is not dict or not _sha(member.get('key')):raise ValueError('source member key required')
        if any(type(member.get(name)) is not str or not member[name] for name in ('module','qualname','identity','entry')):raise ValueError('member names required')
        if type(member.get('firstlineno')) is not int or member['firstlineno']<1:raise ValueError('source line required')
        if member['identity']!=member['module']+':'+member['qualname']+':'+str(member['firstlineno']):raise ValueError('member identity differs')
        if member['identity'] in identities:raise ValueError('duplicate member identity')
        if type(member.get('source_path')) is not str or not _sha(member.get('source_sha256')):raise ValueError('whole-set source witness required')
        identities.add(member['identity'])
    return identities


def _accounted(row):
    account=row.get('time_account')
    if type(account) is not dict or type(account.get('seconds')) is not dict:return False
    whole=account.get('whole_seconds')
    if type(whole) not in (int,float) or not math.isfinite(whole) or whole<=0:return False
    values=[value for value in account['seconds'].values() if value is not None]
    if not values or any(type(value) not in (int,float) or not math.isfinite(value) or value<0 for value in values):return False
    return abs(sum(values)-whole)<=whole*.05 and abs(whole-row['seconds'])<=whole*.05


def verdict(members,observations,native_entries,artifact,*,prediction=None):
    expected=_members(members)
    if type(observations) is not list or len(observations)<3:raise ValueError('three fresh process observations required')
    if type(native_entries) is not dict or any(type(value) is not int or value<0 for value in native_entries.values()):raise ValueError('nonnegative native entry counts required')
    if not set(native_entries)<=expected:raise ValueError('native proof refers to another member')
    if (type(artifact) is not dict or artifact.get('kind')!='native-dll' or not _sha(artifact.get('sha256'))
            or type(artifact.get('path')) is not str or type(artifact.get('runtime_stamp')) is not str):raise ValueError('exact native DLL artifact required')
    nonces=set();digest=None;faster=True;verified=True;membership=True;accounted=True;compile_free=True
    for sample in observations:
        if type(sample) is not dict:raise ValueError('whole-process sample required')
        for engine in ('cpython_off','cpython_on','recompyler'):
            row=sample.get(engine)
            if type(row) is not dict or row.get('status')!='ok':raise ValueError('complete successful fresh process required')
            seconds=row.get('seconds');nonce=row.get('process_nonce')
            if type(seconds) not in (int,float) or not math.isfinite(seconds) or seconds<=0:raise ValueError('positive finite whole-process seconds required')
            if not _sha(row.get('digest')) or not _sha(nonce) or nonce in nonces:raise ValueError('distinct process evidence and digest required')
            nonces.add(nonce)
            if digest is None:digest=row['digest']
            verified &= row['digest']==digest
        accounted &= all(_accounted(sample[engine]) for engine in ('cpython_off','cpython_on','recompyler'))
        candidate=sample['recompyler']
        counters=candidate.get('counters',{})
        calls=counters.get('compile_source_calls_after_bootstrap',counters.get('compile_calls_after_bootstrap'))
        compile_free &= type(calls) is int and calls==0
        ids=candidate.get('installed_ids')
        membership &= (type(ids) is list and all(type(value) is str for value in ids) and len(ids)==len(expected) and set(ids)==expected
                       and type(candidate.get('installed')) is int and candidate['installed']==len(expected))
        # A <6% effect is unresolved on the shared machine. Every alternating
        # pair must beat both stock states; no per-function timing can override.
        faster &= min(sample[engine]['seconds'] for engine in ('cpython_off','cpython_on'))/candidate['seconds']>1.06
    predicted=None
    if type(prediction) is dict and type(prediction.get('basis')) is str and prediction['basis']:
        values=[prediction.get(key) for key in ('native_work_saved_seconds','crossing_toll_seconds','load_seconds')]
        crossings=prediction.get('crossings')
        if (all(type(value) in (int,float) and math.isfinite(value) and value>=0 for value in values)
                and type(crossings) is int and crossings>=0):
            predicted=values[0]-crossings*values[1]-values[2]
    def median(values):
        values=sorted(values);half=len(values)//2
        return values[half] if len(values)%2 else (values[half-1]+values[half])/2
    measured=median(min(sample[e]['seconds'] for e in ('cpython_off','cpython_on'))-sample['recompyler']['seconds'] for sample in observations)
    agrees=predicted is not None and predicted>0 and measured>0
    return dict(accepted=bool(verified and membership and faster and agrees and accounted and compile_free and sum(native_entries.values())>0),
        accounted=accounted,cached_compile_free=compile_free,prediction_agrees=agrees,predicted_saving_seconds=predicted,measured_saving_seconds=measured,
        prediction_error_seconds=measured-predicted if predicted is not None else None,
        verified=bool(verified),exact_membership=bool(membership),faster=bool(faster),native_exercised=sum(native_entries.values())>0,
        criterion='all >=3 fresh alternating pairs, exact output/set, stock off and on / candidate >1.06; native proof; independent prediction and observed delta both positive',metric='whole_process_seconds')


def _write(path,data):
    import os
    import tempfile
    path.parent.mkdir(parents=True,exist_ok=True);temporary=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as stream:
            temporary=Path(stream.name);stream.write(data)
        os.replace(temporary,path)
    finally:
        if temporary is not None:temporary.unlink(missing_ok=True)


def record_program(cache,context,*,members,observations,native_entries,artifact,prediction=None):
    if not _sha(context):raise ValueError('SHA256 whole-program context required')
    result=verdict(members,observations,native_entries,artifact,prediction=prediction);stamp=policy_stamp(cache)
    if artifact['runtime_stamp']!=stamp:raise ValueError('artifact policy stamp differs')
    artifact=dict(artifact,path=str(Path(artifact['path']).resolve()))
    if hashlib.sha256(Path(artifact['path']).read_bytes()).hexdigest()!=artifact['sha256']:raise ValueError('actual DLL digest differs')
    row=dict(schema=2,context=context,compiler=stamp,members=members,artifact=artifact,observations=observations,native_entries=native_entries,prediction=prediction,**result)
    row['evidence_sha256']=hashlib.sha256(_serialized(row)).hexdigest()
    _write(cache.program_directory/(context+'.json'),_serialized(row))
    publish_index(cache)
    return row


def program_receipt(cache,context):
    if not _sha(context):return None
    path=cache.program_directory/(context+'.json')
    try:
        row=json.loads(path.read_text(encoding='utf-8'))
        if type(row) is not dict or row.get('schema')!=2 or row.get('context')!=context or row.get('accepted') is not True:return None
        fields={key:value for key,value in row.items() if key!='evidence_sha256'}
        if hashlib.sha256(_serialized(fields)).hexdigest()!=row.get('evidence_sha256'):return None
        result=verdict(row['members'],row['observations'],row['native_entries'],row['artifact'],prediction=row.get('prediction'))
        if not result['accepted'] or row['compiler']!=policy_stamp(cache) or row['artifact']['runtime_stamp']!=row['compiler']:return None
        if hashlib.sha256(Path(row['artifact']['path']).read_bytes()).hexdigest()!=row['artifact']['sha256']:return None
        for member in row['members']:
            if hashlib.sha256(Path(member['source_path']).read_bytes()).hexdigest()!=member.get('source_sha256'):return None
        return row
    except (OSError,ValueError,TypeError,KeyError,OverflowError,ImportError):return None


def publish_index(cache):
    """Publish a native prefilter. A stale/missing receipt still installs nothing."""
    stamp=policy_stamp(cache);modules=set()
    for path in cache.program_directory.glob('*.json'):
        row=program_receipt(cache,path.stem)
        if row is not None:modules.update(member['module'] for member in row['members'])
    # Match the native reader's bounded ASCII identifier grammar exactly.
    if len(modules)>4096 or any(re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)*',name) is None for name in modules):
        raise ValueError('native approval module names required')
    data=('RecompylerApprovedV1\n'+stamp+'\n'+''.join(name+'\n' for name in sorted(modules))).encode('ascii')
    if len(data)>65536:raise ValueError('approval index exceeds native limit')
    _write(cache.directory/'approved.rpi',data)


def validate_trial(trial):
    """An explicit offline trial has the same source/DLL checks as delivery."""
    from recompyler import _rploader
    _members(trial['members'])
    artifact=trial['artifact']
    if artifact['runtime_stamp']!=_rploader.build_stamp():raise ValueError('trial policy stamp differs')
    if hashlib.sha256(Path(artifact['path']).read_bytes()).hexdigest()!=artifact['sha256']:raise ValueError('trial DLL digest differs')
    for member in trial['members']:
        if hashlib.sha256(Path(member['source_path']).read_bytes()).hexdigest()!=member['source_sha256']:raise ValueError('trial source changed')
    return trial
