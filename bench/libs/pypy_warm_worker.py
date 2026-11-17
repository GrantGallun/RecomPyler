"""One fresh resident PyPy process, warmup then a separately measured work batch."""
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
    warmed=clock()-start;start=clock()
    for _ in range(repeats):
        if output_digest(run())!=expected:raise ValueError('measured output changed')
    elapsed=clock()-start
    return dict(status='ok',digest=expected,work_seconds=elapsed,warmup_seconds=warmed,warmup_calls=calls,repeats=repeats,
        metric='resident work after warmup; process startup and warmup excluded; separate cold column includes startup')


def main():
    from .programs import manifest,SPLITS
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('name')
    parser.add_argument('--split',choices=SPLITS,default='cpu_scoreboard');parser.add_argument('--repeats',type=int,required=True)
    parser.add_argument('--warmup-seconds',type=float,default=5)
    args=parser.parse_args()
    if sys.implementation.name!='pypy':raise RuntimeError('warm PyPy requires actual PyPy')
    case=manifest(args.split)[args.name]
    try:result=sample(case.prepare(),repeats=args.repeats,warmup_seconds=args.warmup_seconds)
    except ModuleNotFoundError as error:result=dict(status='unavailable',reason=str(error))
    import os
    result.update(pid=os.getpid(),python=sys.version)
    print(json.dumps(result))


if __name__=='__main__':main()
