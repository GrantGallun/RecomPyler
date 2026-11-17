"""Offline S108 prepare/measure/publish using the shared fresh-process harness.

Usage: python -m bench.libs.admit nbody --split cpu --cache .cache/nbody
Evidence, including rejected trials, is written only under the supplied cache.
Held-out inputs are never admission inputs. Counters live in a separate proof
DLL; the measured and default artifact has no diagnostic counter instructions.
"""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import median
import sys

from recompyler.libraries.admission import member_identity, verdict
from recompyler.libraries.cache import DecisionCache
from recompyler.libraries.measure import choose_set
from .programs import manifest
from .shared_harness import ROOT, observe, source_fingerprint, interval, validate_samples
from .runner import timing_lock


def workspace():
    for path in ROOT.parents:
        if (path/'CLAUDE-TIMING-LOCK.md').is_file():return path
    raise ValueError('shared timing workspace required')


def benchmark_context(name,split):
    payload=dict(name=name,split=split,repeats=manifest(split)[name].repeats,source=source_fingerprint())
    return hashlib.sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest()


def _profile_functions(run,case,minimum_calls):
    # Explicit fixed TRAIN replay, not automatic replay of application calls.
    # No clock or retained arguments/frames are introduced by this census.
    try:
        from . import _frame_function_native
    except ImportError:
        import importlib,subprocess
        done=subprocess.run([sys.executable,'-m','bench.libs.build_profile_probe','build_ext','--inplace'],
            cwd=ROOT,capture_output=True,text=True,creationflags=0x08004000 if sys.platform=='win32' else 0)
        if done.returncode:raise ValueError('local profile probe build failed; no download attempted: '+done.stderr[-2000:])
        importlib.invalidate_caches()
        from . import _frame_function_native
    from .diagnose import collect_calls,select_targets
    from .workloads import output_digest
    expected=output_digest(run());observed={}
    for _ in range(case.repeats):
        value,rows=collect_calls(run,case.package_roots,include_driver=True)
        if output_digest(value)!=expected:raise ValueError('profile workload output changed')
        del value
        for row in rows:
            key=(row['function_id'],row['code_id']);old=observed.get(key)
            if old is not None and old['function']() is row['function']() and old['code']() is row['code']():
                old['calls']+=row['calls']
            else:observed[key]=dict(row)
    selected,_=select_targets(observed.values(),len(observed))
    selected=[row for row in selected if row['calls']>=minimum_calls]
    stable=[];public=[]
    for row in selected:
        fn=row['function']();code=row['code']()
        if fn is None or code is None or fn.__code__ is not code:continue
        stable.append(row);public.append(dict(qualname=code.co_qualname,module=fn.__module__,
            line=row['line'],calls=row['calls']))
    return stable,dict(runs=case.repeats,minimum_calls=minimum_calls,digest=expected,
        observed_functions=len(observed),functions=public)


def prepare_program(name,split,cache_dir,*,budget=120,minimum_calls=1):
    if split in ('heldout','components'):raise ValueError('held-out workloads and components cannot drive admission')
    import sys,time
    from recompyler import _rploader
    from recompyler.ir.frameless import prepare_frameless
    from recompyler.libraries.native_dll import build_native_dll
    from recompyler.libraries.artifacts import _normalise
    if type(minimum_calls) is not int or minimum_calls<1:raise ValueError('positive profile call minimum required')
    case=manifest(split)[name];run=case.prepare()
    profiled,profile=_profile_functions(run,case,minimum_calls)
    folder=Path(cache_dir).resolve();folder.mkdir(parents=True,exist_ok=True)
    stamp=_rploader.build_stamp();entries={};members=[];declined=[];seen=set();start=time.monotonic()
    for row in profiled:
        fn=row['function']();code=row['code']()
        if fn is None or code is None or fn.__code__ is not code:continue
        if id(fn) in seen:continue
        seen.add(id(fn))
        if time.monotonic()-start>budget:break
        try:
            candidate=prepare_frameless(fn)
            if candidate is None:raise ValueError('canonical frameless admission declined')
            owner=candidate.owner
            if owner.cold_address or owner.cold_plans or owner.cold_state is not None:
                raise ValueError('native DLL cold-map producer unavailable in this hub tip')
            _normalise(fn,owner,code=fn.__code__)
            entry='entry'+str(len(entries))
            member=dict(member_identity(fn,stamp),entry=entry,counter_index=len(entries))
            entries[entry]=(fn,candidate);members.append(member)
        except (OSError,ValueError,TypeError,NotImplementedError) as error:
            declined.append(dict(function=fn.__qualname__,reason=str(error)))
    if not entries:return dict(status='no-portable-candidates',declined=declined,members=[],profile=profile)
    reports={key:build_native_dll(entries,folder/(key+'.dll'),counted=key=='proof') for key in ('program','proof')}
    def artifact(key):
        row=reports[key]
        return dict(kind='native-dll',path=row['path'],sha256=row['object_digest'],runtime_stamp=row['runtime_stamp'])
    spec=dict(members=members,artifact=artifact('program'),proof_artifact=artifact('proof'),declined=declined,profile=profile)
    (folder/'prepared-program.json').write_text(json.dumps(spec,indent=2),encoding='utf-8')
    return spec


def measure_program(name,split,cache_dir,spec,*,pairs=3,lock=None,ledger=None,cache_state='warm',pypy=None,tier='result',run_name='wave21-libs'):
    """Account explicit trials, then validate actual default delivery from cache.

    cache_state describes the trial decision cache, never the OS file cache.
    Final default validation always uses an explicit warm receipt cache. PyPy
    is a cold fresh-process opponent; it never receives native trial arguments.
    """
    if split in ('heldout','components'):raise ValueError('held-out workloads and components cannot drive admission')
    if pairs<3:raise ValueError('three fresh pairs required')
    if cache_state not in ('cold','warm'):raise ValueError('cold or warm trial cache required')
    if tier not in ('inner','result'):raise ValueError('inner or result account tier required')
    from .account import run_accounts, summary, timing_quality, resource_check
    from .timing_runner import test_processes
    cache=DecisionCache(cache_dir);folder=cache.directory.resolve();folder.mkdir(parents=True,exist_ok=True)
    context=benchmark_context(name,split);repeats=manifest(split)[name].repeats
    trials=[]
    root=workspace();lock=Path(lock) if lock else root/'TIMING.lock';ledger=Path(ledger) if ledger else root/'WAVE21-LIBS-PLAN.md'

    def prediction_for(members):
        key=','.join(sorted(m['identity'] for m in members))
        return spec.get('predictions',{}).get(key)

    def measure(members):
        key=hashlib.sha256(json.dumps([m['identity'] for m in members]).encode()).hexdigest()[:12]
        trial_path=folder/'trial-program.json'
        trial_path.write_text(json.dumps(dict(members=members,artifact=spec['artifact'])),encoding='utf-8')
        proof=dict(members=members,artifact=spec['proof_artifact'])
        path=folder/'proof-program.json';path.write_text(json.dumps(proof),encoding='utf-8')
        before=test_processes()
        accounted=run_accounts(name,split,pairs=pairs,cache_state=cache_state,
            library_cache=folder if cache_state=='warm' else None,folder=folder,lock=lock,ledger=ledger,
            pypy=pypy,tier=tier,run_name=run_name,worker_arguments=['--program-context',context,'--admission-spec',str(trial_path)])
        samples=accounted['samples']
        quality=timing_quality([accounted])
        resources=resource_check(samples)
        # The canonical account cohort primes bytecode before any worker runs.
        # Diagnostic counter-DLL execution follows in its own protected cohort.
        with timing_lock(lock,ledger,purpose='S108 native proof '+name+' subset '+key,expected=120,run_name=run_name):
            native=observe(name,'recompyler',repeats=repeats,split=split,cache_state='warm',library_cache=folder,
                worker_arguments=['--admission-spec',str(path),'--native-proof'],bench_lock=lock,run_name=run_name)
        hits=native.get('native_entries',{})
        try:
            result=verdict(members,samples,hits,spec['artifact'],prediction=prediction_for(members))
            if not validate_samples(samples) or native.get('digest')!=samples[0]['cpython_off'].get('digest'):result['accepted']=False
        except ValueError as error:result=dict(accepted=False,reason=str(error))
        result['accepted']=bool(result['accepted'] and quality['status']=='quiet' and resources['status']=='within-budget')
        result.update(timing_quality=quality,resource_check=resources,members=members,observations=samples,native_entries=hits,proof=native,cache_state=cache_state,
            bytecode=accounted.get('bytecode'),account_diagnostics=accounted.get('diagnostics',{}),
            account_summary=summary([dict(samples=samples)],engines=('cpython_off','cpython_on','recompyler','pypy') if pypy else ('cpython_off','cpython_on','recompyler')),
            concurrent_tests_before=before,concurrent_tests_after=test_processes(),
            score=median(min(s[e].get('seconds',0) for e in ('cpython_off','cpython_on'))/s['recompyler']['seconds'] for s in samples) if all(s['recompyler'].get('seconds') for s in samples) else 0)
        trials.append(result)
        (folder/'measurement-trials.json').write_text(json.dumps(trials,indent=2),encoding='utf-8')
        return result

    members,result=choose_set(spec['members'],measure)
    report=dict(context=context,bytecode=trials[0].get('bytecode') if trials else None,trials=trials,
        cache_state=cache_state,pypy=str(pypy) if pypy is not None else None,tier=tier,installed_default=0,status='no-winning-set')
    # Revoke any earlier winner for the same context before publishing this one.
    existing=cache.program_directory/(context+'.json')
    existing.unlink(missing_ok=True)
    from recompyler.libraries.admission import publish_index
    publish_index(cache)
    if result is not None:
        validation=DecisionCache(folder/'validation-cache')
        validation.record_program(context,members=members,observations=result['observations'],native_entries=result['native_entries'],artifact=spec['artifact'],prediction=prediction_for(members))
        try:
            final=run_accounts(name,split,pairs=pairs,cache_state='warm',library_cache=validation.directory,
                folder=folder,lock=lock,ledger=ledger,pypy=pypy,tier=tier,run_name=run_name)
            samples=final['samples']
        finally:
            (validation.program_directory/(context+'.json')).unlink(missing_ok=True)
            publish_index(validation)
        try:accepted=verdict(members,samples,result['native_entries'],spec['artifact'],prediction=prediction_for(members))['accepted']
        except ValueError:accepted=False
        quality=timing_quality([final])
        resources=resource_check(samples)
        accepted=accepted and validate_samples(samples) and quality['status']=='quiet' and resources['status']=='within-budget'
        report.update(default_timing_quality=quality,default_resource_check=resources,default_cache_state='warm',default_observations=samples,account_diagnostics=final.get('diagnostics',{}),
            account_summary=summary([dict(samples=samples)],engines=('cpython_off','cpython_on','recompyler','pypy') if pypy else ('cpython_off','cpython_on','recompyler')))
        if accepted:
            cache.record_program(context,members=members,observations=samples,native_entries=result['native_entries'],artifact=spec['artifact'],prediction=prediction_for(members))
            report.update(status='accepted',installed_default=len(members),default_observations=samples,account_diagnostics=final['diagnostics'],
                ratios={e:interval(s[e]['seconds']/s['recompyler']['seconds'] for s in samples) for e in ('cpython_off','cpython_on')})
        else:
            existing.unlink(missing_ok=True);publish_index(cache)
            report.update(status='default-validation-declined',default_observations=samples)
    (folder/'measurement.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('name');p.add_argument('--split',default='cpu');p.add_argument('--cache',type=Path,required=True)
    p.add_argument('--cache-state',choices=('cold','warm'),default='warm',help='trial decision cache; final default validation always uses its explicit warm cache')
    p.add_argument('--pypy',type=Path);p.add_argument('--tier',choices=('inner','result'),default='result')
    p.add_argument('--pairs',type=int,default=3);p.add_argument('--budget',type=int,default=120);p.add_argument('--spec',type=Path);p.add_argument('--predictions',type=Path,help='independent saving model per exact comma-joined member set')
    p.add_argument('--run-name',default='wave21-libs');p.add_argument('--lock',type=Path);p.add_argument('--ledger',type=Path)
    args=p.parse_args()
    spec=json.loads(args.spec.read_text()) if args.spec else prepare_program(args.name,args.split,args.cache,budget=args.budget)
    if args.predictions:spec['predictions']=json.loads(args.predictions.read_text(encoding='utf-8'))
    context={}
    if args.run_name!='wave21-libs':context['run_name']=args.run_name
    if args.lock is not None:context['lock']=args.lock
    if args.ledger is not None:context['ledger']=args.ledger
    report=measure_program(args.name,args.split,args.cache,spec,pairs=args.pairs,cache_state=args.cache_state,pypy=args.pypy,tier=args.tier,**context) if spec.get('members') else spec
    print(json.dumps(report))


if __name__=='__main__':main()
