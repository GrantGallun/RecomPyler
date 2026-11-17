"""Whole-process prepared-region candidates; these are not default installs.

The shared harness keeps its canonical stock workers. An explicitly supplied
warm cache may contain prepared-section.json exported by heap.build_regions.
This diagnostic measures the existing load-only route before runtime admission.
"""
from time import perf_counter
_worker_entered=perf_counter()
from .program_worker import counter_snapshot
_counter_ready=perf_counter()
import argparse
import json
import os
from pathlib import Path
import sys
from time import perf_counter
from bench.libs.programs import manifest
from bench.libs.workloads import output_digest


def load_candidate(function,path):
    from recompyler import heap,_prepared as pc
    section=json.loads(Path(path).read_text())
    if len(section['functions'])!=1: raise ValueError('one prepared entry required')
    snapshot=dict(mode='standalone',functions=[],plan=dict(aot_regions=section))
    index=pc.open_index(section,section['functions'][0],plan_snapshot=snapshot)
    if index is None: raise ValueError('prepared artifact unavailable: '+str(pc.last_miss()))
    return heap.lift_region(function,prepared=index,prepared_only=True)


def candidate_snapshot(candidate):
    return dict(installed=0,installed_ids=[],candidate_native_calls=candidate.compiled_calls,
                candidate_aot_calls=candidate.aot_calls,candidate_jit_calls=candidate.jit_calls,
                candidate_fallback_calls=candidate.fallback_calls)


def main():
    main_entered=perf_counter()
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('name');p.add_argument('--engine',choices=['recompyler'],required=True)
    p.add_argument('--split',choices=['train','heldout'],default='train')
    p.add_argument('--repeats',type=int,default=1)
    args=p.parse_args()
    if args.repeats<1: raise ValueError('positive repeats required')
    jit=bool(getattr(sys,'_jit',None) and sys._jit.is_enabled())
    if not jit: raise RuntimeError('requested JIT state unavailable')
    case=manifest(args.split)[args.name]
    enable_begin=perf_counter()
    from recompyler.libraries.hook import enable
    session=enable(packages=(case.package,),profile=False)
    enable_end=perf_counter()
    candidate=None
    try:
        prepare_begin=perf_counter()
        run=case.prepare()
        prepare_end=perf_counter()
        install_begin=perf_counter()
        cache=os.environ.get('RECOMPYLER_LIBRARY_CACHE')
        path=Path(cache)/'prepared-section.json' if cache else None
        if path is not None and path.is_file():
            candidate=load_candidate(run,path);run=candidate
        install_end=perf_counter()
        start=perf_counter();digests=[output_digest(run()) for _ in range(args.repeats)]
        work_end=perf_counter();elapsed=work_end-start
        if len(set(digests))!=1: raise ValueError('nondeterministic workload output')
        stats=candidate_snapshot(candidate) if candidate else dict(installed=0,installed_ids=[])
        if candidate is not None and (candidate.aot_calls!=args.repeats or candidate.jit_calls or candidate.fallback_calls):
            raise ValueError('candidate did not execute exclusively from its prepared artifact')
        if 'numba' in sys.modules or 'llvmlite.binding' in sys.modules:
            raise ValueError('compiler imported during prepared observation')
        row=dict(status='ok',digest=digests[0],work_seconds=elapsed,repeats=args.repeats,
            pid=os.getpid(),jit=jit,python=sys.version,delivery=dict(session.report),counters=counter_snapshot(session,candidate=candidate is not None),**stats)
    finally:session.close()
    row['phase_stamps']=dict(worker_entered=_worker_entered,counter_ready=_counter_ready,main_entered=main_entered,
        enable_begin=enable_begin,enable_end=enable_end,prepare_begin=prepare_begin,prepare_end=prepare_end,
        install_begin=install_begin,install_end=install_end,work_begin=start,work_end=work_end,worker_leaving=perf_counter())
    print(json.dumps(row),flush=True)


if __name__=='__main__':main()
