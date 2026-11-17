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


def buffer_kernel_calls(counters):
    """Actual process-total raw body entries, separate from source crossings."""
    loader=(counters or {}).get('loader') or {}
    value=loader.get('buffer_kernel_calls')
    return value if type(value) is int and value>=0 else None


def stamp_account(stamps,*,installed,counters=None):
    """Disjoint same-clock process boundaries, including parent launch and wait."""
    order=('parent_started','worker_entered','counter_ready','main_entered','enable_begin','enable_end',
        'prepare_begin','prepare_end','install_begin','install_end','work_begin','work_end','worker_leaving','parent_ended')
    if 'warmup_begin' in stamps or 'warmup_end' in stamps:
        index=order.index('work_begin')
        order=order[:index]+('warmup_begin','warmup_end')+order[index:]
    if 'compile_begin' in stamps or 'compile_end' in stamps:
        index=order.index('install_begin')
        order=order[:index]+('compile_begin','compile_end')+order[index:]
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
    if installed or counters is not None and counters.get('boundary_crossings') is None or buffer_kernel_calls(counters):
        result['boundary_crossings']=result['guards_and_deopts']=result['boxing_and_allocation']=result['native_work']=None
    if 'compile_begin__compile_end' in parts:
        result['compile']=parts['compile_begin__compile_end']
        result['other']-=result['compile']
    unexplained=result['unexplained']/whole
    return dict(whole_seconds=whole,seconds=result,exact_phase_seconds=parts,
        sum_error_fraction=abs(sum(v for v in result.values() if v is not None)-whole)/whole,
        unexplained_fraction=unexplained,
        work_items=['work body exceeds 5%; collect native samples'] if unexplained>.05 else [],
        method='exact parent/child perf_counter boundaries; workload body remains unattributed until native samples',
        scopes=dict(interpreter_startup='process launch through first worker stamp, including launcher/module bootstrap',
            our_imports_and_loader='public enable plus actual factory delivery; cache checks contained here',
            other='named neutral counter/import/parser/fixture/output/shutdown boundaries; see exact_phase_seconds',
            compile='not timed separately; exact audit counts are reported; interpreter bootstrap outside audit scope; explicit component compile stamps include requested compiler import/setup'))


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
    if row.get('metric','').startswith(('resident work','explicit component')):
        row['work_account']=unexplained_account(row['work_seconds'],
            'explicit component call loop; excludes compilation, setup and startup' if row.get('metric','').startswith('explicit component') else 'resident work after warmup; excludes process startup and warmup')
    return row


def ensure_counter():
    if os.name!='nt' and os.environ.get('RECOMPYLER_BENCH_COUNTER_BACKEND','python')=='python':return 'python-audit'
    try:
        from . import _account_native
        if not hasattr(_account_native,'exit_resources'):raise ImportError('resource helper requires local rebuild')
        return 'native-audit'
    except ImportError:
        command=[sys.executable,str(ROOT/'tools/build_bench_account.py')]
        result=subprocess.run(command,cwd=ROOT,capture_output=True,text=True,
            creationflags=0x08004000 if os.name=='nt' else 0)
        if result.returncode:raise ValueError('local neutral counter build failed; no download attempted: '+result.stderr[-2000:])
        return 'native-audit'


def run_accounts(name,split,*,pairs,cache_state,library_cache,folder,lock,ledger,tier='result',pypy=None,worker_arguments=(),run_name='wave21-libs'):
    if tier not in ('inner','result'):raise ValueError('inner or result account tier required')
    ensure_counter()
    normal=run_case(name,pairs=pairs,split=split,lock=lock,ledger=ledger,
        cache_state=cache_state,library_cache=library_cache,importtime=False,pypy=pypy,worker_arguments=worker_arguments,run_name=run_name)
    diagnostics={}
    if tier=='result':
        from .programs import manifest
        with timing_lock(Path(lock),Path(ledger),purpose='S111 import diagnostics '+name,expected=30,run_name=run_name):
            for engine in ENGINES:
                row=observe(name,engine,split=split,repeats=manifest(split)[name].repeats,
                    cache_state=cache_state if engine=='recompyler' else 'existing',
                    library_cache=library_cache if engine=='recompyler' else None,bench_lock=lock,importtime=True,
                    worker_arguments=worker_arguments if engine=='recompyler' else (),run_name=run_name)
                diagnostics[engine]=dict(observation=row,importtime=import_costs(row.get('importtime','')))
    if tier=='result' and pypy is not None:
        diagnostics['pypy']=dict(status='unavailable',reason='PyPy importtime unsupported; stamped process account and audit/module counters retained',importtime=import_costs(''))
    return dict(**normal,diagnostics=diagnostics,tier=tier)


def timing_quality(rows):
    """Qualify selected cohorts only; missing load records never prove quiet."""
    fields=('concurrent_tests_before','concurrent_tests_after','concurrent_tests_observed')
    flagged=[];unknown=[]
    for row in rows:
        if any(row.get(field) for field in fields):flagged.append(row['name'])
        elif not all(type(row.get(field)) is list for field in fields):unknown.append(row['name'])
    status='load-flagged' if flagged else 'unknown' if unknown or not rows else 'quiet'
    line={
        'load-flagged':'LOAD-FLAGGED: selected cohorts observed correctness load; ratios are provisional, no acceptance claim.',
        'unknown':'UNKNOWN: selected-cohort load records are incomplete; quiet timing is not established.',
        'quiet':'No correctness processes observed at selected cohort boundaries or by the load watch.',
    }[status]
    if flagged:line+=' Flagged: '+', '.join(flagged)+'.'
    if unknown:line+=' Unknown: '+', '.join(unknown)+'.'
    return dict(status=status,flagged_workloads=flagged,unknown_workloads=unknown,line=line,
        scope='selected cohorts only; output correctness is separate; discarded attempts do not qualify retained samples')


RESOURCE_LIMITS=dict(private_bytes=2*1024*1024,page_faults=200,os_threads=0,python_modules=5)


def resource_check(samples,*,stock='cpython_on',candidate='recompyler'):
    """S121 paired exit deltas; independent of speed, exactness or admission."""
    results=[];exceeded=False;unknown=not samples
    for sample in samples:
        baseline=sample.get(stock,{}) or {};subject=sample.get(candidate,{}) or {}
        left=baseline.get('exit_resources') or {};right=subject.get('exit_resources') or {}
        deltas={}
        for key,limit in RESOURCE_LIMITS.items():
            a,b=left.get(key),right.get(key)
            known=(baseline.get('status')==subject.get('status')=='ok'
                and type(a) is int and a>=0 and type(b) is int and b>=0)
            deltas[key]=b-a if known else None
            if not known:unknown=True
            elif b-a>limit:exceeded=True
        results.append(dict(stock=left,candidate=right,deltas=deltas))
    return dict(status='exceeds-budget' if exceeded else 'unknown' if unknown else 'within-budget',
        stock=stock,candidate=candidate,limits=dict(RESOURCE_LIMITS),samples=results,
        scope='S121 paired process exit snapshots; +2 MiB private/+200 cumulative faults/+0 OS threads/+5 Python modules; not source admission or timing acceptance')


def resource_lines(checks):
    lines=['','S121 exit resource deltas against CPython JIT-on (maximum paired increase):','',
        '| Program | Mode | Private bytes | Page faults | OS threads | Python modules | Resource budget |',
        '|---|---|---:|---:|---:|---:|---|']
    for name,modes in checks.items():
        for mode,check in modes.items():
            cells=[]
            for key in RESOURCE_LIMITS:
                values=[sample['deltas'][key] for sample in check['samples']]
                cells.append(str(max(values)) if values and all(type(v) is int for v in values) else 'unknown')
            lines.append('| '+' | '.join([name,mode,*cells,check['status']])+' |')
    lines+=['','Exit snapshots precede JSON and interpreter teardown. Faults are cumulative; private bytes, threads and module counts are current. Python modules are sys.modules entries; separate OS module counts remain in each JSON observation. Unknown is not a pass. Resource budgets do not establish source admission or timing acceptance.']
    return lines


def summary(rows,engines=ENGINES):
    observations=[sample[e] for row in rows for sample in row['samples'] for e in engines if sample.get(e,{}).get('status')=='ok']
    accounts=[row['time_account'] for row in observations if row.get('time_account')]
    return dict(resource_checks={row.get('name','unnamed-'+str(index)):{engine:resource_check(row['samples'],candidate=engine)
            for engine in ('recompyler','us_default','us_full') if engine in engines} for index,row in enumerate(rows)},
        instruction_accounts={row['name']:row['instruction_accounts'] for row in rows if 'instruction_accounts' in row},
        instruction_accounts_unavailable=[row.get('name') for row in rows if 'instruction_accounts' not in row],
        processes=len(observations),accounted_processes=len(accounts),missing_accounts=len(observations)-len(accounts),
        max_sum_error_fraction=max((row['sum_error_fraction'] for row in accounts),default=None),
        max_unexplained_fraction=max((row['unexplained_fraction'] for row in accounts),default=None),
        compile_calls_after_bootstrap=sorted({row.get('counters',{}).get('compile_calls_after_bootstrap') for row in observations},key=repr),
        compile_source_calls_after_bootstrap=sorted({row.get('counters',{}).get('compile_source_calls_after_bootstrap') for row in observations},key=repr),
        buffer_kernel_calls=sorted({buffer_kernel_calls(row.get('counters')) for row in observations},key=repr),
        buffer_kernel_calls_scope='exact loader process totals including status exits; not source entries or native time',
        missing_native_counters=any(row.get('counters',{}).get('boundary_crossings') is None for row in observations),
        line='accounts %d/%d; max unexplained %s; unknown counters stay null'%(len(accounts),len(observations),
            format(max((row['unexplained_fraction'] for row in accounts),default=0),'.2%')))


def counter_cost_model(rows,probes):
    """Conservative bootstrap + audit events + module-scaled snapshot cost."""
    estimates=[];unmodeled=0
    def nonnegative(value):return type(value) in (int,float) and math.isfinite(value) and value>=0
    valid=[p for p in probes if type(p.get('event_tolls')) is dict
        and all(nonnegative(p['event_tolls'].get(key)) for key in ('other','compile','import_'))
        and nonnegative(p.get('snapshot_seconds')) and nonnegative(p.get('cold_snapshot_seconds'))
        and type(p.get('modules_total')) is int and p['modules_total']>0]
    for row in rows:
        for sample in row['samples']:
            for engine in ENGINES:
                observed=sample[engine];stamps=observed.get('phase_stamps',{});counters=observed.get('counters',{})
                matching=[p for p in valid if p['backend']==counters.get('backend')
                    and (counters.get('loader') is None or p.get('loader') is True)
                    and ('exit_resources' not in observed or p.get('exit_resources_included') is True)]
                counts=[counters.get(key) for key in ('audit_events_after_bootstrap','compile_calls_after_bootstrap','import_events_after_bootstrap','modules_total_stock','modules_total_ours')]
                if not stamps or not matching or any(type(value) is not int or value<0 for value in counts):
                    unmodeled+=1;continue
                total,compiled,imports,stock,ours=counts;other=total-compiled-imports
                startup=stamps['counter_ready']-stamps['worker_entered']
                whole=observed.get('seconds')
                if other<0 or not nonnegative(startup) or not nonnegative(whole) or whole==0:
                    unmodeled+=1;continue
                costs=[]
                for p in matching:
                    tolls=p['event_tolls']
                    events=tolls['compile']*compiled+tolls['import_']*imports+tolls['other']*other
                    snapshot=max(p['snapshot_seconds'],p['cold_snapshot_seconds'])
                    costs.append(startup+events+snapshot*max(1,(stock+ours)/p['modules_total']))
                cost=max(costs)
                estimates.append(dict(program=row['name'],engine=engine,backend=counters['backend'],whole_seconds=observed['seconds'],
                    helper_startup_seconds=startup,modeled_counter_seconds=cost,fraction=cost/observed['seconds']))
    passed=bool(estimates) and unmodeled==0 and all(row['fraction']<.001 for row in estimates)
    return dict(probes=probes,estimates=estimates,unmodeled_processes=unmodeled,budget_fraction=.001,budget_met_by_cost_model=passed,
        scope='selected CPython processes only; full subject counter bootstrap + measured audit microcost + module-scaled full snapshot; not a sub-permille wall-clock claim',
        work_items=[] if passed else ['counter startup/model exceeds 0.1% or is missing; always-on overhead acceptance remains open'])


def verify_counter_budget(rows,*,lock,ledger,run_name='wave21-libs'):
    """One backend-specific local cohort, outside ratio samples; no downloads."""
    command=[sys.executable,'-m','bench.libs.counter_budget']
    backends={s[e].get('counters',{}).get('backend') for row in rows for s in row['samples'] for e in ENGINES}
    probes=[]
    with timing_lock(Path(lock),Path(ledger),purpose='S111a one-time audit counter cost',expected=30,run_name=run_name):
        for backend in sorted(backends,key=repr):
            if backend not in ('native-audit','python-audit'):continue
            for _ in range(3):
                env=environment('cpython_off')
                env.update(RECOMPYLER_BENCH_RUN=run_name,RECOMPYLER_BENCH_COUNTER_BACKEND='python' if backend=='python-audit' else 'native',RECOMPYLER_BENCH_LOCK=str(Path(lock).resolve()))
                result=subprocess.run(command,cwd=ROOT,env=env,capture_output=True,text=True,
                    creationflags=0x08004000 if os.name=='nt' else 0,timeout=30)
                if result.returncode:raise ValueError('audit budget probe failed: '+result.stderr[-2000:])
                probes.append(json.loads(result.stdout.splitlines()[-1]))
    return counter_cost_model(rows,probes)


def main():
    from .programs import manifest,SPLITS
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--only',nargs='+',required=True);p.add_argument('--split',choices=SPLITS,default='libraries')
    p.add_argument('--tier',choices=('inner','result'),default='result');p.add_argument('--pairs',type=int,default=3);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--cache-state',choices=('cold','warm','existing'),default='cold');p.add_argument('--library-cache',type=Path)
    p.add_argument('--run-name',default='wave21-libs');p.add_argument('--lock',type=Path);p.add_argument('--ledger',type=Path)
    p.add_argument('--component-compiler',choices=('t1','llvm'),help='explicit component diagnostics only; includes compilation')
    p.add_argument('--counter-backend',choices=('native','python'))
    p.add_argument('--pypy',type=Path);p.add_argument('--full-worker');p.add_argument('--full-cache',type=Path)
    p.add_argument('--warmup-seconds',type=float,default=5)
    p.add_argument('--verify-counter-budget',action='store_true');p.add_argument('--native-profiles',type=Path);p.add_argument('--redundancy',type=Path)
    p.add_argument('--instruction-listings',type=Path,help='offline listing manifest; source fingerprint must match; no target execution')
    p.add_argument('--spy',type=Path,help='existing py-spy executable; adds native samples without installation')
    args=p.parse_args();root=workspace()
    lock=args.lock if args.lock is not None else root/'TIMING.lock'
    ledger=args.ledger if args.ledger is not None else root/'WAVE21-LIBS-PLAN.md'
    if (args.split=='components') != (args.component_compiler is not None):p.error('components requires --component-compiler; unavailable for other groups')
    if args.split=='components' and (args.cache_state!='cold' or args.library_cache is not None or args.spy or args.native_profiles or args.redundancy):p.error('components use isolated cold decisions; existing profile import/sampling options are not component-aware')
    if args.counter_backend is not None:os.environ['RECOMPYLER_BENCH_COUNTER_BACKEND']=args.counter_backend
    if args.split=='cpu_scoreboard':
        if args.pypy is None:p.error('cpu_scoreboard requires existing --pypy')
        if args.verify_counter_budget or args.spy or args.redundancy:p.error('scoreboard does not support these diagnostic options; use its generated sampling work items')
        from .scoreboard_runner import main as scoreboard_main
        forwarded=['--pypy',str(args.pypy),'--output',str(args.output),'--only',*args.only,'--pairs',str(args.pairs),'--tier',args.tier,'--warmup-seconds',str(args.warmup_seconds)]
        for option,value in (('--lock',lock),('--ledger',ledger),('--library-cache',args.library_cache),('--full-worker',args.full_worker),('--full-cache',args.full_cache)):
            if value is not None:forwarded += [option,str(value)]
        if args.run_name!='wave21-libs':forwarded += ['--run-name',args.run_name]
        if args.instruction_listings:forwarded += ['--instruction-listings',str(args.instruction_listings)]
        if args.native_profiles:forwarded += ['--profiles',str(args.native_profiles)]
        return scoreboard_main(forwarded)
    if args.full_worker or args.full_cache:p.error('these options require cpu_scoreboard')
    ensure_counter();root=workspace();folder=args.output.parent.resolve();folder.mkdir(parents=True,exist_ok=True)
    rows=[];source=source_fingerprint()
    from .instruction_account import load_instruction_accounts
    instructions=load_instruction_accounts(args.instruction_listings,source,args.only) if args.instruction_listings else {}
    engines=(*ENGINES,'pypy') if args.pypy is not None else ENGINES
    for name in args.only:
        if name not in manifest(args.split):p.error('program outside selected split')
        row=run_accounts(name,args.split,pairs=args.pairs,cache_state=args.cache_state,library_cache=args.library_cache,
            folder=folder,lock=lock,ledger=ledger,tier=args.tier,pypy=args.pypy,run_name=args.run_name,
            worker_arguments=('--component-compiler',args.component_compiler) if args.component_compiler else ())
        if source_fingerprint()!=source:raise ValueError('source changed during account cohort')
        if name in instructions:row['instruction_accounts']=instructions[name]
        rows.append(row)
        report=dict(run_name=args.run_name,lock=str(lock.resolve()),ledger=str(ledger.resolve()),source_sha256=source,split=args.split,only=args.only,rows=rows,
            headline=headline(rows,args.only),account_summary=summary(rows,engines=engines),caveats=['same-run exact process stamps and native audit/import counters; no blanket cProfile run',
                'stock-wide allocation totals unavailable; exact counters never invented',
                'native-installed profiles require native sampling; cProfile invokes observer fallback'])
        if args.split=='components':
            report['component_compiler']=args.component_compiler
            from .components import comparisons
            report['component_comparison']=comparisons(rows)
            report['headline']=dict(status='not-applicable',installed_default=0,reason='explicit component compilation and candidate installation; not a cached whole-program/default result')
            report['caveats'].append('same Python call loop/retained argument on all engines; native entries and native time remain unknown without separate proof/sampling')
        needs_samples=row['status']=='ok' and any(sample[engine]['time_account']['unexplained_fraction']>.05 for sample in row['samples'] for engine in engines if sample[engine].get('status')=='ok')
        if args.tier=='result' and needs_samples and args.spy:
            native_folder=folder/(name+'-native')
            command=[sys.executable,'-m','bench.libs.profile_programs','--spy',str(args.spy),'--only',name,
                '--engine','recompyler','--split',args.split,'--samples','1','--rate','100','--output',str(native_folder),
                '--lock',str(lock),'--ledger',str(ledger),'--run-name',args.run_name]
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
        report['timing_quality']=timing_quality(rows)['line']
        args.output.write_text(json.dumps(report,indent=2),encoding='utf-8')
        print(name,report['account_summary']['line'],flush=True)
    if args.verify_counter_budget:
        report['counter_budget']=verify_counter_budget(rows,lock=lock,ledger=ledger,run_name=args.run_name)
        args.output.write_text(json.dumps(report,indent=2),encoding='utf-8')
    return 0


if __name__=='__main__':raise SystemExit(main())
