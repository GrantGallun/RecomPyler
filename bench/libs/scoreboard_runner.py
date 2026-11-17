"""S107 fresh CPU scoreboard: stock, cold/warm PyPy, existing C, cached modes.

Outputs are evidence and must be placed under .cache or workspace evidence.
Runtime ratios are us/opponent (smaller is faster). C timings include startup;
resident warm PyPy explicitly excludes startup/warmup and has a separate cold
whole-process column. No C sources or binaries are modified or generated.
"""
import argparse
import json
import math
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import sys
from time import perf_counter
from .cpu_scoreboard import parse_checks,checks_digest,rank_opportunities,typed_cython_reference
from .cpu_c_fixtures import PORTS,REPETITIONS,PARAMETERS,c_root
from .shared_harness import ROOT,environment,observe,interval,source_fingerprint,cache_fingerprint,bytecode_fairness

ENGINES=('cpython_off','cpython_on','pypy_cold','pypy_warm','c','us_default','us_full')


def profile_reports(name,source,digest,profiles):
    from .amdahl import ceiling
    result={};seen=set()
    for row in profiles:
        if row['name']!=name:continue
        engine=row['engine']
        if engine in seen:raise ValueError('duplicate native profile')
        seen.add(engine)
        if row['source_sha256']!=source or row['split']!='cpu_scoreboard':raise ValueError('native profile source/group differs')
        if row['status']!='ok':continue
        if row['workload']['digest']!=digest:raise ValueError('native profile output differs')
        if engine in ('cpython_off','cpython_on'):result[engine]=ceiling(row['attribution']['counts'])
        elif engine in ('recompyler','us_default','us_full'):
            counts=row['attribution']['counts'];total=math.fsum(counts.values())
            result[engine]=dict(fraction=counts.get('compiled_body',0)/total if total else None,
                unknown_fraction=counts.get('unknown',0)/total if total else None,
                ranges_complete=row.get('body_ranges_complete',False))
    return result


def ratio_headline(groups,expected):
    if not groups:return dict(status='unavailable',median=None,workloads=0,expected=expected)
    point=math.exp(sum(math.log(median(values)) for values in groups)/len(groups));rng=random.Random(107)
    draws=sorted(math.exp(sum(math.log(median(rng.choices(values,k=len(values)))) for values in groups)/len(groups)) for _ in range(2000))
    return dict(status='ok',median=point,low=draws[50],high=draws[1950],workloads=len(groups),expected=expected,subset=len(groups)!=expected)


def summarize(rows,expected,*,source=None,profiles=()):
    from .account import timing_quality,buffer_kernel_calls
    reports=[];ratios={mode:{opponent:[] for opponent in ('pypy_warm','c','cpython_off','cpython_on')} for mode in ('default','full')}
    identities=set();count_known=True
    for row in rows:
        samples=row['samples']
        if len(samples)<3:raise ValueError('three fresh processes required')
        fairness={}
        for mode in ('default','full'):
            engine='us_'+mode
            if all(sample[engine].get('status')=='ok' for sample in samples):
                fairness[mode]=bytecode_fairness([dict(cpython_off=sample['cpython_off'],
                    cpython_on=sample['cpython_on'],recompyler=sample[engine]) for sample in samples])
                if fairness[mode]['comparable'] is False:raise ValueError(fairness[mode]['reason'])
            else:fairness[mode]=dict(status='unavailable',comparable=None,reason='mode unavailable')
        reference=samples[0]['cpython_off']['digest'];columns={}
        for engine in ENGINES:
            values=[sample[engine] for sample in samples]
            good=all(value.get('status')=='ok' and value.get('digest')==reference for value in values)
            columns[engine]=dict(status='ok',**interval(value['seconds'] for value in values)) if good else dict(status='unavailable',reasons=sorted(set(('different-output' if value.get('status')=='ok' and value.get('digest')!=reference else value.get('reason',value.get('status','missing'))) for value in values)))
        columns['cython_typed']=typed_cython_reference(row['name'])
        for sample in samples:
            for engine in ('cpython_off','cpython_on','us_default'):
                if sample[engine].get('status')!='ok' or sample[engine].get('digest')!=reference:raise ValueError('stock/default output mismatch or unavailable')
            installed=sample['us_default'].get('installed');ids=sample['us_default'].get('installed_ids',[])
            if type(installed) is not int or installed!=len(ids):count_known=False
            identities.update(ids)
        mode_reports={};native={}
        matched=profile_reports(row['name'],source,reference,profiles) if source else {}
        for mode in ('default','full'):
            engine='us_'+mode;mode_reports[mode]={}
            for opponent in ratios[mode]:
                values=[sample[engine]['seconds']/sample[opponent]['seconds'] for sample in samples] if columns[engine]['status']=='ok' and columns[opponent]['status']=='ok' else []
                mode_reports[mode]['us_over_'+opponent]=interval(values) if values else None
                if values:ratios[mode][opponent].append(values)
            # Default0 excludes source entries, not raw buffer kernels. Full
            # prepared candidates likewise require their own native map.
            if mode=='default' and columns[engine]['status']=='ok' and all(sample[engine].get('installed')==0 and not buffer_kernel_calls(sample[engine].get('counters')) for sample in samples):
                native[mode]=dict(fraction=0,source='no product functions installed',ranges_complete=True)
            else:native[mode]=matched.get(engine,matched.get('recompyler') if mode=='default' else None) or dict(fraction=None,source='native profile unavailable')
        reports.append(dict(name=row['name'],digest=reference,columns=columns,comparisons=mode_reports,native_share=native,bytecode_fairness=fairness,timing_quality=timing_quality([row]),
            ceilings={engine:matched.get(engine,dict(status='unavailable',reason='plain CPython native profile unavailable')) for engine in ('cpython_off','cpython_on')}))
    headline={'installed_default':len(identities) if count_known else None,'timing_quality':timing_quality(rows)}
    for mode in ratios:
        headline[mode]={'us_over_'+opponent:ratio_headline(groups,sum(name in PORTS for name in expected) if opponent=='c' else len(expected)) for opponent,groups in ratios[mode].items()}
    ranked=[]
    for row in reports:
        default=row['columns']['us_default'];c=row['columns']['c']
        ranked.append(dict(name=row['name'],us_seconds=default['median'],c_seconds=c.get('median')))
    from .account import summary as account_summary
    return dict(account_summary=account_summary(rows,ENGINES),status='different-output' if any('different-output' in column.get('reasons',[]) for row in reports for column in row['columns'].values()) else 'ok',headline=headline,rows=reports,opportunities=rank_opportunities(ranked) if ranked else [],
        ratio_direction='runtime(us)/runtime(opponent); smaller is faster',warm_scope='resident work; excludes startup/warmup, separate cold column includes startup')


def observation(name,engine,case,*,pypy,library_cache,full_worker=None,full_cache=None,bench_lock=None,warmup=5,importtime=False,run_name='wave21-libs'):
    from .account import observation_account
    if engine=='c':
        if name not in PORTS:return dict(status='unavailable',reason='no existing C port')
        executable=c_root()/(PORTS[name]+'.exe')
        if not executable.is_file():return dict(status='unavailable',reason='existing C binary missing; no build or download')
        command=[str(executable),str(REPETITIONS[name])];start=perf_counter()
        result=subprocess.run(command,cwd=ROOT,capture_output=True,text=True,timeout=600,creationflags=0x08004000 if os.name=='nt' else 0)
        ended=perf_counter();elapsed=ended-start
        if result.returncode:return dict(status='error',returncode=result.returncode,reason=result.stderr[-2000:])
        return observation_account(dict(status='ok',seconds=elapsed,digest=checks_digest(parse_checks(result.stdout)),command=command,stdout=result.stdout,
            metric='whole fresh C process including startup and exit',repetitions=REPETITIONS[name]),start,ended)
    if engine=='us_full' and full_worker is None:return dict(status='unavailable',reason='no cache-only full worker/artifact supplied')
    if engine=='pypy_warm':
        command=[str(pypy),'-m','bench.libs.pypy_warm_worker',name,'--split','cpu_scoreboard','--repeats',str(case.repeats),'--warmup-seconds',str(warmup)]
        env=environment('pypy');env.update(RECOMPYLER_BENCH_LOAD_ONLY='1',RECOMPYLER_BENCH_RUN_NAME=run_name,RECOMPYLER_TIMING_RUN=run_name)
        if bench_lock is not None:env['RECOMPYLER_BENCH_LOCK']=str(Path(bench_lock).resolve())
        start=perf_counter()
        result=subprocess.run(command,cwd=ROOT,env=env,capture_output=True,text=True,timeout=1200,creationflags=0x08004000 if os.name=='nt' else 0)
        ended=perf_counter();elapsed=ended-start
        if result.returncode:return dict(status='error',reason=result.stderr[-2000:])
        row=json.loads(result.stdout.splitlines()[-1]);row.update(command=command,process_seconds_including_warmup=elapsed)
        observation_account(row,start,ended)
        if row['status']=='ok':row['seconds']=row['work_seconds']
        return row
    target='recompyler' if engine.startswith('us_') else 'pypy' if engine=='pypy_cold' else engine
    row=observe(name,target,executable=pypy if engine=='pypy_cold' else None,repeats=case.repeats,split='cpu_scoreboard',
        worker_module=full_worker if engine=='us_full' else 'bench.libs.program_worker',cache_state='warm' if engine.startswith('us_') else 'existing',library_cache=library_cache if engine.startswith('us_') else None,prepared_cache=full_cache if engine=='us_full' else None,bench_lock=bench_lock,importtime=importtime,run_name=run_name)
    if engine=='us_full' and row.get('status')=='ok' and (row.get('runtime_native_compilations')!=0 or row.get('delivery_mode')!='full-cache'):
        return dict(status='unavailable',reason='full worker did not verify cache-only delivery contract',raw=row)
    return row


def diagnostics(name,case,*,tier,lock,ledger,run_name='wave21-libs',**options):
    """One import observation per supported engine, never in ratio samples."""
    if tier=='inner':return {}
    from .account import import_costs
    from .runner import timing_lock
    result={engine:dict(status='unavailable',reason='existing read-only native binary has no import instrumentation') for engine in ('c',)}
    result['pypy_warm']=dict(status='unavailable',reason='resident PyPy uses stamped startup/warmup/work phases; importtime unsupported')
    result['pypy_cold']=dict(status='unavailable',reason='PyPy importtime unsupported; audit/module-diff counters reported')
    with timing_lock(lock,ledger,purpose='S111 scoreboard import diagnostics '+name,expected=120,run_name=run_name):
        for engine in ('cpython_off','cpython_on','us_default','us_full'):
            row=observation(name,engine,case,bench_lock=lock,importtime=True,run_name=run_name,**options)
            result[engine]=dict(observation=row,importtime=import_costs(row.get('importtime','')))
    return result


def render(report):
    lines=['# S107 CPU scoreboard','',report['summary']['ratio_direction']+'. '+report['summary']['warm_scope']+'.',
        '',report['summary']['headline']['timing_quality']['line'],
        '',report['summary']['account_summary']['line'],
        'Uninstrumented C/full-worker intervals remain unexplained and request native sampling. Warm PyPy also carries a separate resident-work account.',
        '', '| Program | CP off ms | CP on ms | PyPy cold ms | PyPy warm ms | C ms | Typed Cython ms | Us default ms | Us full ms | Us/PyPy warm | Us/C | Native share | Timing quality |','|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|']
    for row in report['summary']['rows']:
        def cell(engine):
            data=row['columns'][engine]
            return f"{data['median']*1000:.3f}" if data['status']=='ok' else '—'
        comparison=row['comparisons']['default']
        def ratio(name):
            value=comparison[name]
            return f"{value['median']:.3f}" if value else '—'
        share=row['native_share']['default']['fraction']
        lines.append('| '+' | '.join([row['name'],*(cell(engine) for engine in ENGINES[:-2]),cell('cython_typed'),cell('us_default'),cell('us_full'),ratio('us_over_pypy_warm'),ratio('us_over_c'),f'{share:.1%}' if share is not None else '—',row['timing_quality']['status']])+' |')
    lines+=['','Typed Cython reference availability:']
    lines += [row['name']+': '+'; '.join(row['columns']['cython_typed'].get('reasons',[]))+'.' for row in report['summary']['rows']]
    lines+=['','C-matched preset: unchanged existing C and Python DRIVERS, matching fixed repetitions and exact emitted numeric checks. Earlier CPU/CPU-long/64-call sets remain separate. Dash means unavailable, never a substituted baseline. Full mode requires an explicit cache-only worker and runtime compilation count0. JSON includes fresh-process bootstrap intervals, both ceiling scopes, unavailable reasons and native-map completeness. Unknown native samples remain unknown.','', '| Rank | Program | Gap to C | Us time share | Gap x share |','|---|---|---:|---:|---:|']
    for row in report['summary']['opportunities']:
        gap=f"{row['gap_to_c']:.3f}" if row['gap_to_c'] is not None else '—';score=f"{row['gap_times_share']:.3f}" if row['gap_times_share'] is not None else '—'
        lines.append(f"| {row['rank']} | {row['name']} | {gap} | {row['time_share']:.1%} | {score} |")
    from .account import resource_lines
    lines+=resource_lines(report['summary']['account_summary'].get('resource_checks',{}))
    instruction_accounts=report['summary']['account_summary'].get('instruction_accounts',{})
    lines += ['', 'Instruction accounts (offline):',
        'Static listed instruction counts and loop call sites are an upper bound; fall-through CFG calls are not measured branch hotness. No complete hot-function inventory or live body linkage is inferred.',
        '', '| Program | Function | Listed instructions | Static calls | Inner fall-through calls |', '|---|---|---:|---:|---|']
    for name,accounts in instruction_accounts.items():
        for item in accounts:
            calls=[row['fallthrough_calls'] for row in item['loops'] if row['inner']]
            shown=', '.join('unknown' if value is None else str(value) for value in calls)
            if item.get('irreducible_branches') or item.get('unresolved_branches'):
                shown=', '.join(filter(None, (shown, 'incomplete control flow')))
            shown=shown or 'no loops'
            lines.append(f"| {name} | {item['function']} | {item['instructions']} | {item['totals']['call']} | {shown} |")
    if not instruction_accounts:lines.append('Unavailable: no source-matched saved listings supplied.')
    return '\n'.join(lines)+'\n'


def main(argv=None):
    from .programs import manifest
    from .cpu_programs import fixture_identity
    from .bytecode_cache import prepare
    from .runner import timing_lock
    from .timing_runner import test_processes
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--pypy',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--only',nargs='+');parser.add_argument('--pairs',type=int,default=3)
    parser.add_argument('--library-cache',type=Path);parser.add_argument('--full-worker');parser.add_argument('--full-cache',type=Path);parser.add_argument('--warmup-seconds',type=float,default=5)
    workspace=next((parent for parent in ROOT.parents if (parent/'CLAUDE-STEERING.md').is_file()),ROOT.parent)
    parser.add_argument('--lock',type=Path,default=workspace/'TIMING.lock');parser.add_argument('--ledger',type=Path,default=workspace/'WAVE21-LIBS-PLAN.md')
    parser.add_argument('--run-name',default='wave21-libs')
    parser.add_argument('--instruction-listings',type=Path,help='offline source-matched assembly inventory')
    parser.add_argument('--profiles',type=Path,nargs='*',default=[]);parser.add_argument('--resume',action='store_true')
    parser.add_argument('--tier',choices=('inner','result'),default='result')
    args=parser.parse_args(argv)
    from .account import ensure_counter
    ensure_counter()
    if args.pairs<3 or not math.isfinite(args.warmup_seconds) or args.warmup_seconds<0:parser.error('three fresh samples and finite nonnegative warmup required')
    if args.full_worker and (args.full_cache is None or not args.full_cache.is_dir()):parser.error('full worker requires explicit immutable --full-cache')
    output=args.output.resolve();allowed=(ROOT/'.cache').resolve();evidence=(workspace/'evidence').resolve()
    if not output.is_relative_to(allowed) and not output.is_relative_to(evidence):parser.error('S96 output must stay under clone .cache or workspace evidence')
    cache=(args.library_cache or ROOT/'.cache/s107-default-libraries').resolve();cache.mkdir(parents=True,exist_ok=True)
    cases=manifest('cpu_scoreboard');names=args.only or list(cases)
    if not set(names)<=set(cases):parser.error('unknown CPU program')
    source=source_fingerprint(args.full_worker);fixtures=fixture_identity('cpu_scoreboard');cache_sha=cache_fingerprint(cache)
    config=dict(counter_backend=os.environ.get('RECOMPYLER_BENCH_COUNTER_BACKEND','python'),tier=args.tier,pairs=args.pairs,pypy=str(args.pypy.resolve()),python=sys.executable,warmup=args.warmup_seconds,cache=str(cache),cache_sha256=cache_sha,full_worker=args.full_worker,fixture_sha256=fixtures,
        bytecode='pyc-fixed checked-hash package precompile; load-only content-addressed fixture code; inherited disable unset')
    if args.run_name!='wave21-libs':config['run_name']=args.run_name
    def full_fingerprint():
        import hashlib
        digest=hashlib.sha256()
        if args.full_cache is not None:
            for path in sorted(args.full_cache.rglob('*')):
                if path.is_file():digest.update(path.relative_to(args.full_cache).as_posix().encode());digest.update(path.read_bytes())
        return digest.hexdigest()
    config['full_cache']=str(args.full_cache.resolve()) if args.full_cache else None
    config['full_cache_sha256']=full_fingerprint()
    config['port_parameters']={name:dict(PARAMETERS[name],repetitions=REPETITIONS[name]) for name in PORTS}
    profiles=[row for path in args.profiles for row in json.loads(path.read_text())];rows=[]
    from .instruction_account import load_instruction_accounts
    instructions=load_instruction_accounts(args.instruction_listings,source,names) if args.instruction_listings else {}
    if args.instruction_listings:config['instruction_listings']=instructions
    if args.resume and output.exists():
        old=json.loads(output.read_text())
        if old['source_sha256']!=source or old['config']!=config:raise ValueError('resume source/config differs')
        rows=old['rows']
    def check():
        if source_fingerprint(args.full_worker)!=source or fixture_identity('cpu_scoreboard')!=fixtures or cache_fingerprint(cache)!=cache_sha or full_fingerprint()!=config['full_cache_sha256']:raise ValueError('source/fixture/cache changed during scoreboard')
    def publish():
        for row in rows:
            if row['name'] in instructions:row['instruction_accounts']=instructions[row['name']]
        report=dict(run_name=args.run_name,lock=str(args.lock.resolve()),ledger=str(args.ledger.resolve()),head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),schema=1,label='S107 pyc-fixed C-matched CPU scoreboard',source_sha256=source,split='cpu_scoreboard',config=config,rows=rows,summary=summarize(rows,list(cases),source=source,profiles=profiles))
        output.write_text(json.dumps(report,indent=2));output.with_suffix('.md').write_text(render(report),encoding='utf-8')
        return report
    for name in names:
        if any(row['name']==name for row in rows):continue
        check();case=cases[name];bytecode={str(executable):prepare(executable,split='cpu_scoreboard',names=[name]) for executable in (sys.executable,args.pypy)};attempts=[]
        for attempt in range(2):
            with timing_lock(args.lock,args.ledger,purpose='S107 CPU scoreboard '+name+' attempt'+str(attempt+1),expected=600,run_name=args.run_name):
                from .cohort_load import LoadWatch
                with LoadWatch() as load:
                    before=test_processes();samples=[]
                    for pair in range(args.pairs):
                        samples.append({engine:observation(name,engine,case,pypy=args.pypy,library_cache=cache,full_worker=args.full_worker,full_cache=args.full_cache,bench_lock=args.lock,warmup=args.warmup_seconds,run_name=args.run_name) for engine in ENGINES[::1 if pair%2==0 else -1]})
                    after=test_processes()
            attempts.append(dict(samples=samples,concurrent_tests_before=before,concurrent_tests_after=after,concurrent_tests_observed=load.observed))
            output.parent.mkdir(parents=True,exist_ok=True)
            output.with_name(output.stem+'-'+name+'-raw.json').write_text(json.dumps(dict(source_sha256=source,bytecode=bytecode,attempts=attempts),indent=2))
            if not (before or after or load.observed):break
        details=diagnostics(name,case,tier=args.tier,lock=args.lock,ledger=args.ledger,run_name=args.run_name,pypy=args.pypy,library_cache=cache,full_worker=args.full_worker,full_cache=args.full_cache,warmup=args.warmup_seconds)
        check();rows.append(dict(name=name,samples=samples,bytecode=bytecode,diagnostics=details,attempts=len(attempts),concurrent_tests_before=before,concurrent_tests_after=after,concurrent_tests_observed=load.observed))
        report=publish();print(name,json.dumps(report['summary']['headline']),flush=True)
    report=publish()
    return int(report['summary']['status']!='ok')


if __name__=='__main__':raise SystemExit(main())
