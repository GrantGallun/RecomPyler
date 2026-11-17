"""One fresh resident PyPy process, warmup then a separately measured work batch."""
from time import perf_counter
_worker_entered=perf_counter()
from .program_worker import counter_snapshot,_counter_ready,exit_resources
import argparse
import json
import sys
from time import perf_counter
from .workloads import output_digest


def sample(run,*,repeats,warmup_seconds,clock=perf_counter):
    if repeats<1 or warmup_seconds<0:raise ValueError('positive repeats and nonnegative warmup required')
    expected=None;calls=0;start=clock()
    while calls<3 or clock()-start<warmup_seconds:
        digest=output_digest(run())
        if expected is not None and digest!=expected:raise ValueError('warmup output changed')
        expected=digest;calls+=1
    warmup_begin=start;warmup_end=clock();warmed=warmup_end-start;start=clock()
    for _ in range(repeats):
        if output_digest(run())!=expected:raise ValueError('measured output changed')
    work_end=clock();elapsed=work_end-start
    return dict(status='ok',digest=expected,work_seconds=elapsed,warmup_seconds=warmed,warmup_calls=calls,repeats=repeats,
        resident_phase_stamps=dict(warmup_begin=warmup_begin,warmup_end=warmup_end,work_begin=start,work_end=work_end),
        metric='resident work after warmup; process startup and warmup excluded; separate cold column includes startup')


def main():
    main_entered=perf_counter()
    from .programs import manifest,SPLITS
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('name')
    parser.add_argument('--split',choices=SPLITS,default='cpu_scoreboard');parser.add_argument('--repeats',type=int,required=True)
    parser.add_argument('--warmup-seconds',type=float,default=5)
    args=parser.parse_args()
    if sys.implementation.name!='pypy':raise RuntimeError('warm PyPy requires actual PyPy')
    case=manifest(args.split)[args.name]
    enable_begin=perf_counter();enable_end=enable_begin
    try:
        prepare_begin=perf_counter();run=case.prepare();prepare_end=perf_counter()
        result=sample(run,repeats=args.repeats,warmup_seconds=args.warmup_seconds)
    except ModuleNotFoundError as error:result=dict(status='unavailable',reason=str(error))
    import os
    result.update(pid=os.getpid(),python=sys.version)
    if result['status']=='ok':
        result.update(installed=0,installed_ids=[])
        result['exit_resources']=exit_resources()
        result['counters']=counter_snapshot()
        result['phase_stamps']=dict(worker_entered=_worker_entered,counter_ready=_counter_ready,main_entered=main_entered,
            enable_begin=enable_begin,enable_end=enable_end,prepare_begin=prepare_begin,prepare_end=prepare_end,
            install_begin=prepare_end,install_end=prepare_end,**result.pop('resident_phase_stamps'),worker_leaving=perf_counter())
    print(json.dumps(result))


if __name__=='__main__':main()
