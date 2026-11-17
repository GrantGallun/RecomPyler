"""Whole-process prepared-region candidates; these are not default installs.

The shared harness keeps its canonical stock workers. An explicitly supplied
warm cache may contain prepared-section.json exported by heap.build_regions.
A buffer-candidate.json selects the sealed raw C loader without the hook/heap.
Raw candidates report unknown process-total native compilations and cannot satisfy
the stricter S107 full-mode count-zero acceptance gate. No source admission.
"""
from time import perf_counter
_worker_entered=perf_counter()
from .program_worker import counter_snapshot,exit_resources
_counter_ready=perf_counter()
import argparse
import json
import os
from pathlib import Path
import sys
from time import perf_counter
from bench.libs.programs import manifest,SPLITS
from bench.libs.workloads import output_digest


def buffer_candidate_manifest(function,report,*,name,split,symbol,directory):
    """Offline witness for an explicit candidate, never a source approval receipt."""
    from recompyler import _rploader
    directory=Path(directory).resolve();image=Path(report['path']).resolve()
    kernel=report['buffer_kernels'][symbol]
    return dict(kind='sealed-buffer-candidate',schema_version=1,name=name,split=split,
        code_digest=_rploader.code_digest(function.__code__).hex(),
        symbol=symbol,source_digest=kernel['source_digest'],
        artifact=dict(file=image.relative_to(directory).as_posix(),sha256=report['object_digest']))


class BufferCandidate:
    """Count adapter invocations separately from actual raw body/status entries."""
    def __init__(self,call):self.call=call;self.invocations=0
    def __call__(self):
        self.invocations+=1
        return self.call()


def _load_buffer_candidate(function,path,section,*,name,split):
    import hashlib
    import re
    from recompyler import _rploader
    def sha(value):return type(value) is str and re.fullmatch('[0-9a-f]{64}',value) is not None
    if (type(section.get('schema_version')) is not int or section['schema_version']!=1
        or section.get('name')!=name or section.get('split')!=split or name is None or split is None):
        raise ValueError('buffer candidate workload/schema differs')
    code=function.__code__
    if function.__closure__ or code.co_argcount or code.co_kwonlyargcount or code.co_flags & (0x04|0x08|0x20|0x80|0x200):
        raise ValueError('closed zero-argument buffer candidate required')
    if not sha(section.get('code_digest')) or _rploader.code_digest(code).hex()!=section['code_digest']:
        raise ValueError('buffer candidate source code differs')
    symbol=section.get('symbol');digest=section.get('source_digest');artifact=section.get('artifact')
    if type(symbol) is not str or re.fullmatch('[A-Za-z_][A-Za-z_0-9]*',symbol) is None or not sha(digest):
        raise ValueError('invalid buffer candidate symbol/digest')
    if type(artifact) is not dict or type(artifact.get('file')) is not str or not sha(artifact.get('sha256')):
        raise ValueError('invalid buffer candidate artifact')
    directory=Path(path).resolve().parent;relative=Path(artifact['file'])
    image=(directory/relative).resolve()
    if relative.is_absolute() or not image.is_relative_to(directory) or image==directory:
        raise ValueError('buffer candidate artifact escapes cache')
    if hashlib.sha256(image.read_bytes()).hexdigest()!=artifact['sha256']:
        raise ValueError('buffer candidate image digest differs')
    call=_rploader.load_heap_kernel(str(image),symbol,bytes.fromhex(digest))
    if call is None:raise ValueError('buffer candidate unavailable')
    return BufferCandidate(call)


def load_candidate(function,path,*,name=None,split=None):
    section=json.loads(Path(path).read_text(encoding='utf-8'))
    if type(section) is not dict:raise ValueError('candidate manifest object required')
    if section.get('kind')=='sealed-buffer-candidate':
        return _load_buffer_candidate(function,path,section,name=name,split=split)
    if Path(path).name=='buffer-candidate.json':raise ValueError('invalid buffer candidate kind')
    from recompyler import heap,_prepared as pc
    if len(section['functions'])!=1: raise ValueError('one prepared entry required')
    snapshot=dict(mode='standalone',functions=[],plan=dict(aot_regions=section))
    index=pc.open_index(section,section['functions'][0],plan_snapshot=snapshot)
    if index is None: raise ValueError('prepared artifact unavailable: '+str(pc.last_miss()))
    return heap.lift_region(function,prepared=index,prepared_only=True)


def candidate_snapshot(candidate):
    if isinstance(candidate,BufferCandidate):
        return dict(installed=0,installed_ids=[],candidate_invocations=candidate.invocations,
            candidate_native_calls=None,candidate_aot_calls=None,candidate_jit_calls=None,candidate_fallback_calls=None,
            candidate_kind='sealed-buffer',delivery_mode='raw-buffer-cache',runtime_native_compilations=None,
            candidate_load_native_compilations=0,candidate_compile_scope='adapter calls canonical C loader only; process-total native compilations uninstrumented')
    return dict(installed=0,installed_ids=[],candidate_native_calls=candidate.compiled_calls,
                candidate_aot_calls=candidate.aot_calls,candidate_jit_calls=candidate.jit_calls,
                candidate_fallback_calls=candidate.fallback_calls)


def main():
    main_entered=perf_counter()
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('name');p.add_argument('--engine',choices=['recompyler'],required=True)
    p.add_argument('--split',choices=SPLITS,default='train')
    p.add_argument('--repeats',type=int,default=1)
    args=p.parse_args()
    if args.repeats<1: raise ValueError('positive repeats required')
    jit=bool(getattr(sys,'_jit',None) and sys._jit.is_enabled())
    if not jit: raise RuntimeError('requested JIT state unavailable')
    case=manifest(args.split)[args.name]
    cache=os.environ.get('RECOMPYLER_FULL_CACHE') or os.environ.get('RECOMPYLER_PREPARED_CACHE') or os.environ.get('RECOMPYLER_LIBRARY_CACHE')
    raw_path=Path(cache)/'buffer-candidate.json' if cache else None
    raw=raw_path is not None and raw_path.is_file()
    if (os.environ.get('RECOMPYLER_FULL_CACHE') or os.environ.get('RECOMPYLER_PREPARED_CACHE')) and not raw and not (Path(cache)/'prepared-section.json').is_file():
        raise ValueError('explicit candidate manifest missing')
    enable_begin=perf_counter();session=None
    if not raw:
        from recompyler.libraries.hook import enable
        session=enable(packages=(case.package,),profile=False)
    enable_end=perf_counter()
    candidate=None
    try:
        prepare_begin=perf_counter()
        run=case.prepare()
        prepare_end=perf_counter()
        install_begin=perf_counter()
        path=raw_path if raw else Path(cache)/'prepared-section.json' if cache else None
        if path is not None and path.is_file():
            candidate=load_candidate(run,path,name=args.name,split=args.split);run=candidate
        install_end=perf_counter()
        start=perf_counter();digests=[output_digest(run()) for _ in range(args.repeats)]
        work_end=perf_counter();elapsed=work_end-start
        if len(set(digests))!=1: raise ValueError('nondeterministic workload output')
        stats=candidate_snapshot(candidate) if candidate else dict(installed=0,installed_ids=[])
        if candidate is not None and not raw and (candidate.aot_calls!=args.repeats or candidate.jit_calls or candidate.fallback_calls):
            raise ValueError('candidate did not execute exclusively from its prepared artifact')
        if raw and any(name in sys.modules for name in ('numpy','numba','llvmlite','recompyler.heap','recompyler.lift','recompyler.ir','recompyler._prepared','recompyler.libraries.hook')):
            raise ValueError('forbidden runtime import during raw buffer observation')
        if 'numba' in sys.modules or 'llvmlite.binding' in sys.modules:
            raise ValueError('compiler imported during prepared observation')
        row=dict(status='ok',digest=digests[0],work_seconds=elapsed,repeats=args.repeats,
            pid=os.getpid(),jit=jit,python=sys.version,delivery=dict(session.report) if session else dict(mode='explicit sealed buffer candidate; no source installation'),**stats)
    finally:
        if session is not None:session.close()
    row['exit_resources']=exit_resources()
    row['counters']=counter_snapshot(session,candidate=candidate is not None)
    row['phase_stamps']=dict(worker_entered=_worker_entered,counter_ready=_counter_ready,main_entered=main_entered,
        enable_begin=enable_begin,enable_end=enable_end,prepare_begin=prepare_begin,prepare_end=prepare_end,
        install_begin=install_begin,install_end=install_end,work_begin=start,work_end=work_end,worker_leaving=perf_counter())
    print(json.dumps(row),flush=True)


if __name__=='__main__':main()
