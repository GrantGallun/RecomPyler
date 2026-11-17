"""S111a automatic, tiered accounts for the canonical fresh-process harness.

Inner: counters and disjoint process stamps. Result: also one importtime
observation per engine, outside ratio samples. Native sampling is requested
only for >5% unexplained time. Unavailable counters/times remain null.
"""
import argparse
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from .shared_harness import ROOT,ENGINES,observe,environment,headline,run_case,source_fingerprint
from .runner import timing_lock
from .admit import workspace

BUCKETS=('interpreter_startup','our_imports_and_loader','cache_or_stamp_checks','compile',
         'boundary_crossings','guards_and_deopts','boxing_and_allocation','native_work','interpreted_work','other','unexplained')


def import_costs(text):
    ours=stock=matched=0
    for line in text.splitlines():
        match=re.match(r'import time:\s*(\d+)\s*\|\s*\d+\s*\|\s*(\S+)',line)
        if not match:continue
        duration,name=match.groups();matched+=1
        if name=='recompyler' or name.startswith('recompyler.'):ours+=int(duration)
        else:stock+=int(duration)
    return dict(ours_self_seconds=ours/1e6 if matched else None,stock_self_seconds=stock/1e6 if matched else None,scope='separate -X importtime diagnostic; excluded from whole-process ratio samples')


def stamp_account(stamps,*,installed,counters=None):
    """Disjoint same-clock process boundaries, including parent launch and wait."""
    order=('parent_started','worker_entered','counter_ready','main_entered','enable_begin','enable_end',
        'prepare_begin','prepare_end','install_begin','install_end','work_begin','work_end','worker_leaving','parent_ended')
    if 'warmup_begin' in stamps or 'warmup_end' in stamps:
        index=order.index('work_begin')
        order=order[:index]+('warmup_begin','warmup_end')+order[index:]
    values=[stamps[key] for key in order]
    if any(not math.isfinite(value) for value in values) or any(b<a for a,b in zip(values,values[1:])):
        raise ValueError('non-monotonic cross-process clock boundaries')
    whole=values[-1]-values[0]
    if whole<=0:raise ValueError('positive whole-process duration required')
    parts={a+'__'+b:btime-atime for a,b,atime,btime in zip(order,order[1:],values,values[1:])}
    result=dict.fromkeys(BUCKETS,0.0)
    result['interpreter_startup']=parts['parent_started__worker_entered']
    result['our_imports_and_loader']=parts['enable_begin__enable_end']+parts['install_begin__install_end']
    result['unexplained']=parts['work_begin__work_end']
    selected={'parent_started__worker_entered','enable_begin__enable_end','install_begin__install_end','work_begin__work_end'}
    result['other']=sum(value for key,value in parts.items() if key not in selected)
    result['cache_or_stamp_checks']=None
    result['boxing_and_allocation']=None
    result['interpreted_work']=None
    result['compile']=0.0 if counters and type(counters.get('compile_calls_after_bootstrap')) is int and counters['compile_calls_after_bootstrap']==0 else None
    if installed or counters is not None and counters.get('boundary_crossings') is None:
        result['boundary_crossings']=result['guards_and_deopts']=result['boxing_and_allocation']=result['native_work']=None
    unexplained=result['unexplained']/whole
    return dict(whole_seconds=whole,seconds=result,exact_phase_seconds=parts,
        sum_error_fraction=abs(sum(v for v in result.values() if v is not None)-whole)/whole,
        unexplained_fraction=unexplained,
        work_items=['work body exceeds 5%; collect native samples'] if unexplained>.05 else [],
        method='exact parent/child perf_counter boundaries; workload body remains unattributed until native samples',
        scopes=dict(interpreter_startup='process launch through first worker stamp, including launcher/module bootstrap',
            our_imports_and_loader='public enable plus actual factory delivery; cache checks contained here',
            other='named neutral counter/import/parser/fixture/output/shutdown boundaries; see exact_phase_seconds',
            compile='not timed separately; exact audit counts are reported; interpreter bootstrap outside audit scope'))


def unexplained_account(whole, scope):
    """An uninstrumented interval stays unknown, never a fabricated native time."""
    if not math.isfinite(whole) or whole<=0:
        raise ValueError('positive finite duration required')
    seconds=dict.fromkeys(BUCKETS)
    seconds['unexplained']=whole
    return dict(whole_seconds=whole,seconds=seconds,exact_phase_seconds={},
        sum_error_fraction=0.,unexplained_fraction=1.,scope=scope,
        method='uninstrumented interval; no internal attribution available',
        work_items=['unexplained time exceeds 5%; collect native samples'])


def observation_account(row, started, ended):
    """Attach the same account contract to stock, full and opponent workers."""
    if row.get('status')!='ok':return row
    counters=row.setdefault('counters',dict.fromkeys((
        'compile_calls_after_bootstrap','compile_source_calls_after_bootstrap',
        'modules_imported_ours','modules_imported_stock','boundary_crossings',
        'deopts_by_reason','guard_checks','allocations','artifacts_loaded')))
    stamps=row.get('phase_stamps')
    if stamps:
        stamps.update(parent_started=started,parent_ended=ended)
        row['time_account']=stamp_account(stamps,installed=row.get('installed',0),counters=counters)
    else:
        row['time_account']=unexplained_account(ended-started,
            'whole fresh process including startup and exit; worker did not publish stamps')
    if row.get('metric','').startswith('resident work'):
        row['work_account']=unexplained_account(row['work_seconds'],
            'resident work after warmup; excludes process startup and warmup')
    return row


def ensure_counter():
    try:
        from . import _account_native
        return 'native-audit'
    except ImportError:
        command=[sys.executable,str(ROOT/'tools/build_bench_account.py')]
        result=subprocess.run(command,cwd=ROOT,capture_output=True,text=True,
            creationflags=0x08004000 if os.name=='nt' else 0)
        if result.returncode:raise ValueError('local neutral counter build failed; no download attempted: '+result.stderr[-2000:])
        return 'native-audit'


def run_accounts(name,split,*,pairs,cache_state,library_cache,folder,lock,ledger,tier='result'):
    if tier not in ('inner','result'):raise ValueError('inner or result account tier required')
    ensure_counter()
    normal=run_case(name,pairs=pairs,split=split,lock=lock,ledger=ledger,
        cache_state=cache_state,library_cache=library_cache,importtime=False)
    diagnostics={}
    if tier=='result':
        from .programs import manifest
        with timing_lock(Path(lock),Path(ledger),purpose='S111 import diagnostics '+name,expected=30):
            for engine in ENGINES:
                row=observe(name,engine,split=split,repeats=manifest(split)[name].repeats,
                    cache_state=cache_state if engine=='recompyler' else 'existing',
                    library_cache=library_cache if engine=='recompyler' else None,bench_lock=lock,importtime=True)
                diagnostics[engine]=dict(observation=row,importtime=import_costs(row.get('importtime','')))
    return dict(**normal,diagnostics=diagnostics,tier=tier)


def summary(rows,engines=ENGINES):
    observations=[sample[e] for row in rows for sample in row['samples'] for e in engines if sample.get(e,{}).get('status')=='ok']
    accounts=[row['time_account'] for row in observations if row.get('time_account')]
    return dict(processes=len(observations),accounted_processes=len(accounts),missing_accounts=len(observations)-len(accounts),
        max_sum_error_fraction=max((row['sum_error_fraction'] for row in accounts),default=None),
        max_unexplained_fraction=max((row['unexplained_fraction'] for row in accounts),default=None),
        compile_calls_after_bootstrap=sorted({row.get('counters',{}).get('compile_calls_after_bootstrap') for row in observations},key=repr),
        compile_source_calls_after_bootstrap=sorted({row.get('counters',{}).get('compile_source_calls_after_bootstrap') for row in observations},key=repr),
        missing_native_counters=any(row.get('installed',0)>0 and row.get('counters',{}).get('boundary_crossings') is None for row in observations),
        line='accounts %d/%d; max unexplained %s; unknown counters stay null'%(len(accounts),len(observations),
            format(max((row['unexplained_fraction'] for row in accounts),default=0),'.2%')))


def verify_counter_budget(rows,*,lock,ledger):
    """One local audit microcost cohort, conservatively including helper startup.

    This is a cost model, not a sub-permille wall-clock speedup claim. A failed
    model explicitly leaves the always-on overhead acceptance open.
    """
    command=[sys.executable,'-c',
        'import json;from bench.libs import _account_native as c;print(json.dumps(c.budget(20000)))']
    probes=[]
    with timing_lock(Path(lock),Path(ledger),purpose='S111a one-time native audit counter cost',expected=10):
        for _ in range(3):
            result=subprocess.run(command,cwd=ROOT,env=environment('cpython_off'),capture_output=True,text=True,
                creationflags=0x08004000 if os.name=='nt' else 0,timeout=30)
            if result.returncode:raise ValueError('native audit budget probe failed: '+result.stderr[-2000:])
            probes.append(json.loads(result.stdout.splitlines()[-1]))
    toll=max(max(0,p['audit_enabled_seconds']-p['audit_baseline_seconds']) for p in probes)
    snapshot=max(p['snapshot_seconds'] for p in probes)
    estimates=[]
    for row in rows:
        for sample in row['samples']:
            for engine in ENGINES:
                observed=sample[engine];stamps=observed.get('phase_stamps',{});counters=observed.get('counters',{})
                if not stamps or counters.get('backend')!='native-audit':continue
                startup=stamps['counter_ready']-stamps['worker_entered']
                # Snapshot work is linear in sys.modules. Probe starts with only
                # the helper's minimal imports; scaling by total modules is a
                # conservative allowance, not a claim about Python allocations.
                cost=startup+toll*counters['audit_events_after_bootstrap']+snapshot*max(1,
                    (counters['modules_total_stock']+counters['modules_total_ours'])/50)
                estimates.append(dict(program=row['name'],engine=engine,whole_seconds=observed['seconds'],
                    helper_startup_seconds=startup,modeled_counter_seconds=cost,fraction=cost/observed['seconds']))
    passed=bool(estimates) and all(row['fraction']<.001 for row in estimates)
    return dict(probes=probes,estimates=estimates,budget_fraction=.001,budget_met_by_cost_model=passed,
        scope='selected processes only; C audit microcost plus full helper-startup phase and module-scaled snapshot',
        work_items=[] if passed else ['counter startup/model exceeds 0.1%; always-on overhead acceptance remains open'])


def main():
    from .programs import manifest,SPLITS
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--only',nargs='+',required=True);p.add_argument('--split',choices=SPLITS,default='libraries')
    p.add_argument('--tier',choices=('inner','result'),default='result');p.add_argument('--pairs',type=int,default=3);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--cache-state',choices=('cold','warm','existing'),default='cold');p.add_argument('--library-cache',type=Path)
    p.add_argument('--pypy',type=Path);p.add_argument('--full-worker');p.add_argument('--full-cache',type=Path)
    p.add_argument('--warmup-seconds',type=float,default=5)
    p.add_argument('--verify-counter-budget',action='store_true');p.add_argument('--native-profiles',type=Path);p.add_argument('--redundancy',type=Path)
    p.add_argument('--spy',type=Path,help='existing py-spy executable; adds native samples without installation')
    args=p.parse_args()
    if args.split=='cpu_scoreboard':
        if args.pypy is None:p.error('cpu_scoreboard requires existing --pypy')
        if args.verify_counter_budget or args.spy or args.redundancy:p.error('scoreboard does not support these diagnostic options; use its generated sampling work items')
        from .scoreboard_runner import main as scoreboard_main
        forwarded=['--pypy',str(args.pypy),'--output',str(args.output),'--only',*args.only,'--pairs',str(args.pairs),'--tier',args.tier,'--warmup-seconds',str(args.warmup_seconds)]
        for option,value in (('--library-cache',args.library_cache),('--full-worker',args.full_worker),('--full-cache',args.full_cache)):
            if value is not None:forwarded += [option,str(value)]
        if args.native_profiles:forwarded += ['--profiles',str(args.native_profiles)]
        return scoreboard_main(forwarded)
    if args.pypy is not None or args.full_worker or args.full_cache:p.error('these options require cpu_scoreboard')
    ensure_counter();root=workspace();folder=args.output.parent.resolve();folder.mkdir(parents=True,exist_ok=True)
    rows=[];source=source_fingerprint()
    for name in args.only:
        if name not in manifest(args.split):p.error('program outside selected split')
        row=run_accounts(name,args.split,pairs=args.pairs,cache_state=args.cache_state,library_cache=args.library_cache,
            folder=folder,lock=root/'TIMING.lock',ledger=root/'WAVE21-LIBS-PLAN.md',tier=args.tier)
        if source_fingerprint()!=source:raise ValueError('source changed during account cohort')
        rows.append(row)
        report=dict(source_sha256=source,split=args.split,only=args.only,rows=rows,
            headline=headline(rows,args.only),account_summary=summary(rows),caveats=['same-run exact process stamps and native audit/import counters; no blanket cProfile run',
                'stock-wide allocation totals unavailable; exact counters never invented',
                'native-installed profiles require native sampling; cProfile invokes observer fallback'])
        needs_samples=any(sample[engine]['time_account']['unexplained_fraction']>.05 for sample in row['samples'] for engine in ENGINES)
        if args.tier=='result' and needs_samples and args.spy:
            native_folder=folder/(name+'-native')
            command=[sys.executable,'-m','bench.libs.profile_programs','--spy',str(args.spy),'--only',name,
                '--engine','recompyler','--split',args.split,'--samples','1','--rate','100','--output',str(native_folder),
                '--lock',str(root/'TIMING.lock'),'--ledger',str(root/'WAVE21-LIBS-PLAN.md')]
            from .shared_harness import observation_cache
            with observation_cache(args.cache_state,args.library_cache) as directory:
                env=environment('recompyler')
                if directory is not None:env['RECOMPYLER_LIBRARY_CACHE']=str(directory)
                completed=subprocess.run(command,cwd=ROOT,env=env,text=True,capture_output=True,
                    creationflags=0x08004000 if os.name=='nt' else 0)
            if completed.returncode:report['native_sampling_deviation']=completed.stderr[-3000:]
            else:report['native_profiles']=json.loads((native_folder/'index.json').read_text(encoding='utf-8'))
        if args.native_profiles:
            native=json.loads(args.native_profiles.read_text(encoding='utf-8'))
            if any(item.get('source_sha256')!=source for item in native):raise ValueError('native profile source differs')
            report['native_profiles']=native
        if args.redundancy:
            report['redundancy']=json.loads(args.redundancy.read_text(encoding='utf-8'))
            report['caveats'].append('redundancy counters are separate diagnostic native helper invocations; not allocation totals')
        if args.tier=='result' and needs_samples and not args.spy:
            report['native_sampling_deviation']='unexplained time exceeds 5%; pass existing --spy executable; no download attempted'
        args.output.write_text(json.dumps(report,indent=2),encoding='utf-8')
        report['timing_quality']='correctness load present; no acceptance claim' if any(r.get('concurrent_tests_before') or r.get('concurrent_tests_after') for r in rows) else 'no correctness processes observed at cohort boundaries'
        args.output.write_text(json.dumps(report,indent=2),encoding='utf-8')
        print(name,report['account_summary']['line'],flush=True)
    if args.verify_counter_budget:
        report['counter_budget']=verify_counter_budget(rows,lock=root/'TIMING.lock',ledger=root/'WAVE21-LIBS-PLAN.md')
        args.output.write_text(json.dumps(report,indent=2),encoding='utf-8')
    return 0


if __name__=='__main__':raise SystemExit(main())
