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
from .shared_harness import ROOT, observe, source_fingerprint, interval
from .runner import timing_lock


def workspace():
    for path in ROOT.parents:
        if (path/'CLAUDE-TIMING-LOCK.md').is_file():return path
    raise ValueError('shared timing workspace required')


def benchmark_context(name,split):
    payload=dict(name=name,split=split,repeats=manifest(split)[name].repeats,source=source_fingerprint())
    return hashlib.sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest()


def prepare_program(name,split,cache_dir,*,budget=120):
    if split=='heldout':raise ValueError('held-out workloads cannot drive admission')
    import sys,time
    from recompyler import _rploader
    from recompyler.ir.frameless import prepare_frameless
    from recompyler.libraries.hook import _functions
    from recompyler.libraries.native_dll import build_native_dll
    from recompyler.libraries.artifacts import _normalise
    case=manifest(split)[name];run=case.prepare();functions=[run]
    for module_name,module in tuple(sys.modules.items()):
        if module_name==case.package or module_name.startswith(case.package+'.'):
            if module is not None:functions.extend(_functions(module))
    folder=Path(cache_dir).resolve();folder.mkdir(parents=True,exist_ok=True)
    stamp=_rploader.build_stamp();entries={};members=[];declined=[];seen=set();start=time.monotonic()
    for fn in functions:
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
        except (ValueError,TypeError,NotImplementedError) as error:
            declined.append(dict(function=fn.__qualname__,reason=str(error)))
    if not entries:return dict(status='no-portable-candidates',declined=declined,members=[])
    reports={key:build_native_dll(entries,folder/(key+'.dll'),counted=key=='proof') for key in ('program','proof')}
    def artifact(key):
        row=reports[key]
        return dict(kind='native-dll',path=row['path'],sha256=row['object_digest'],runtime_stamp=row['runtime_stamp'])
    spec=dict(members=members,artifact=artifact('program'),proof_artifact=artifact('proof'),declined=declined)
    (folder/'prepared-program.json').write_text(json.dumps(spec,indent=2),encoding='utf-8')
    return spec


def measure_program(name,split,cache_dir,spec,*,pairs=3,lock=None,ledger=None):
    """Run offline trials, then independently validate the actual default path."""
    if split=='heldout':raise ValueError('held-out workloads cannot drive admission')
    if pairs<3:raise ValueError('three fresh pairs required')
    from .bytecode_cache import prepare
    from .timing_runner import test_processes
    cache=DecisionCache(cache_dir);folder=cache.directory.resolve();folder.mkdir(parents=True,exist_ok=True)
    context=benchmark_context(name,split);repeats=manifest(split)[name].repeats
    bytecode=prepare(sys.executable,split=split,names=[name]);trials=[]
    root=workspace();lock=Path(lock) if lock else root/'TIMING.lock';ledger=Path(ledger) if ledger else root/'WAVE21-LIBS-PLAN.md'

    def observations(members,*,default=False,default_cache=None):
        trial=dict(members=members,artifact=spec['artifact'])
        path=folder/'trial-program.json';path.write_text(json.dumps(trial),encoding='utf-8')
        rows=[]
        for pair in range(pairs):
            row={}
            for engine in (('cpython_off','cpython_on','recompyler') if pair%2==0 else ('recompyler','cpython_on','cpython_off')):
                arguments=['--program-context',context]
                if engine=='recompyler' and not default:arguments+=['--admission-spec',str(path)]
                row[engine]=observe(name,engine,repeats=repeats,split=split,
                    cache_state='warm' if engine=='recompyler' else 'existing',
                    library_cache=(default_cache or folder) if engine=='recompyler' else None,worker_arguments=arguments,bench_lock=lock)
            rows.append(row)
        return rows

    def prediction_for(members):
        key=','.join(sorted(m['identity'] for m in members))
        return spec.get('predictions',{}).get(key)

    def measure(members):
        key=hashlib.sha256(json.dumps([m['identity'] for m in members]).encode()).hexdigest()[:12]
        proof=dict(members=members,artifact=spec['proof_artifact'])
        path=folder/'proof-program.json';path.write_text(json.dumps(proof),encoding='utf-8')
        before=test_processes()
        with timing_lock(lock,ledger,purpose='S108 whole-program '+name+' subset '+key,expected=120):
            native=observe(name,'recompyler',repeats=repeats,split=split,cache_state='warm',library_cache=folder,
                worker_arguments=['--admission-spec',str(path),'--native-proof'],bench_lock=lock)
            samples=observations(members)
        for sample in samples:
            for row in sample.values():
                if row.get('seconds') and not row.get('time_account'):
                    row['time_account']=dict(whole_seconds=row['seconds'],seconds={'unexplained':row['seconds']},
                        unexplained_fraction=1,work_items=['preliminary bisection trial; final default requires diagnostic account'])
        hits=native.get('native_entries',{})
        try:
            result=verdict(members,samples,hits,spec['artifact'],prediction=prediction_for(members))
            if native.get('digest')!=samples[0]['cpython_off'].get('digest'):result['accepted']=False
        except ValueError as error:result=dict(accepted=False,reason=str(error))
        result.update(members=members,observations=samples,native_entries=hits,proof=native,
            concurrent_tests_before=before,concurrent_tests_after=test_processes(),
            score=median(min(s[e].get('seconds',0) for e in ('cpython_off','cpython_on'))/s['recompyler']['seconds'] for s in samples) if all(s['recompyler'].get('seconds') for s in samples) else 0)
        trials.append(result)
        (folder/'measurement-trials.json').write_text(json.dumps(trials,indent=2),encoding='utf-8')
        return result

    members,result=choose_set(spec['members'],measure)
    report=dict(context=context,bytecode=bytecode,trials=trials,installed_default=0,status='no-winning-set')
    # Revoke any earlier winner for the same context before publishing this one.
    existing=cache.program_directory/(context+'.json')
    existing.unlink(missing_ok=True)
    from recompyler.libraries.admission import publish_index
    publish_index(cache)
    if result is not None:
        validation=DecisionCache(folder/'validation-cache')
        validation.record_program(context,members=members,observations=result['observations'],native_entries=result['native_entries'],artifact=spec['artifact'],prediction=prediction_for(members))
        try:
            from .account import run_accounts
            final=run_accounts(name,split,pairs=pairs,cache_state='warm',library_cache=validation.directory,
                folder=folder,lock=lock,ledger=ledger)
            samples=final['samples']
        finally:
            (validation.program_directory/(context+'.json')).unlink(missing_ok=True)
            publish_index(validation)
        try:accepted=verdict(members,samples,result['native_entries'],spec['artifact'],prediction=prediction_for(members))['accepted']
        except ValueError:accepted=False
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
    p.add_argument('--pairs',type=int,default=3);p.add_argument('--budget',type=int,default=120);p.add_argument('--spec',type=Path);p.add_argument('--predictions',type=Path,help='independent saving model per exact comma-joined member set')
    args=p.parse_args()
    spec=json.loads(args.spec.read_text()) if args.spec else prepare_program(args.name,args.split,args.cache,budget=args.budget)
    if args.predictions:spec['predictions']=json.loads(args.predictions.read_text(encoding='utf-8'))
    report=measure_program(args.name,args.split,args.cache,spec,pairs=args.pairs) if spec.get('members') else spec
    print(json.dumps(report))


if __name__=='__main__':main()
