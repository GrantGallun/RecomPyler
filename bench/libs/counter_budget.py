"""Local audit/snapshot microcost probe, run only under the account timing lock.

Import work is not timed here: each subject's actual complete bootstrap phase
is included by counter_cost_model. This helper is never on the subject path.
"""
import argparse
import json
import sys
from time import perf_counter


def probe(repetitions):
    if not 100<=repetitions<=1000000:raise ValueError('100..1000000 repetitions required')
    if 'bench.libs.program_worker' in sys.modules:raise ValueError('fresh process required')
    events={'other':('recompyler.benchmark.noop',()),
        'import_':('import',('budget_fixture',None,[],[],[])),
        'compile':('compile',(b'x=1','budget_fixture.py'))}
    def event_cost(event,args):
        begin=perf_counter()
        for _ in range(repetitions):sys.audit(event,*args)
        return (perf_counter()-begin)/repetitions
    baseline={key:event_cost(*event) for key,event in events.items()}
    from .program_worker import counter_snapshot,exit_resources
    enabled={key:event_cost(*event) for key,event in events.items()}
    begin=perf_counter();row=counter_snapshot();exit_resources();cold_snapshot=perf_counter()-begin
    begin=perf_counter()
    for _ in range(repetitions):
        row=counter_snapshot();exit_resources()
    snapshot=(perf_counter()-begin)/repetitions
    return dict(exit_resources_included=True,backend=row['backend'],event_baseline_seconds=baseline,event_enabled_seconds=enabled,
        event_tolls={key:max(0,enabled[key]-baseline[key]) for key in events},
        snapshot_seconds=snapshot,cold_snapshot_seconds=cold_snapshot,modules_total=row['modules_total_stock']+row['modules_total_ours'],
        loader=row['loader'] is not None,repetitions=repetitions)


def main():
    from pathlib import Path
    import os
    from .admit import workspace
    lock=Path(os.environ.get('RECOMPYLER_BENCH_LOCK',str(workspace()/'TIMING.lock')))
    owner=(lock/'owner.txt').read_text(encoding='utf-8')
    if owner.splitlines()[0]!='wave21-libs':raise RuntimeError('owned timing lock required')
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--repetitions',type=int,default=20000)
    args=parser.parse_args()
    print(json.dumps(probe(args.repetitions)))


if __name__=='__main__':main()
