"""One whole-program observation. No preparation hidden in a resident parent."""
from time import perf_counter
_worker_entered=perf_counter()
import sys
import os
_counter=None
_resource_counter=False  # lazy neutral collector; the Python audit path stays lightweight
_compile_calls=_compile_source_calls=_audit_events=_import_events=0
_counter_backend=os.environ.get('RECOMPYLER_BENCH_COUNTER_BACKEND','python')
if _counter_backend not in ('native','python'):raise ValueError('native or python counter backend required')
if '--no-counters' not in sys.argv:
    try:
        if _counter_backend=='python':raise ImportError('lightweight audit requested')
        from bench.libs import _account_native as _counter
        _counter.start()
    except ImportError:
        _initial_names=frozenset(sys.modules)
        def _audit(event,args):
            global _compile_calls,_compile_source_calls,_audit_events,_import_events
            _audit_events+=1
            if event=='compile':
                _compile_calls+=1
                if len(args)>=2 and type(args[1]) is str and args[1].endswith(('.py','.pyw')):_compile_source_calls+=1
            elif event=='import':_import_events+=1
        sys.addaudithook(_audit)
_counter_ready=perf_counter()
import argparse
import json
import os
import sys
from time import perf_counter
from bench.libs.programs import manifest,SPLITS
from bench.libs.workloads import output_digest


def exit_resources():
    """Neutral native helper, or explicit unavailable OS counts on this runtime."""
    global _resource_counter
    if _resource_counter is False:
        try:
            from bench.libs import _account_native as _resource_counter
        except ImportError:
            _resource_counter=None
    snapshot=getattr(_resource_counter,'exit_resources',None)
    if snapshot is not None:return snapshot()
    return dict(status='unavailable',reason='neutral native resource helper unavailable for this runtime',
        private_bytes=None,page_faults=None,os_threads=None,os_modules=None,python_modules=len(sys.modules),
        working_set_bytes=None,peak_working_set_bytes=None,
        scope='process exit snapshot before JSON/teardown')


def installation_snapshot(session):
    if session is None or session.report['installed']==0: return 0,[]
    if hasattr(session,'installation_snapshot'): return session.installation_snapshot()
    from recompyler.libraries.hook import _functions
    from recompyler.ir import compilation_info
    identities=set();seen=set();count=0
    for name,module in tuple(sys.modules.items()):
        if module is None or not session.selected(name): continue
        for fn in _functions(module):
            if id(fn) in seen: continue
            seen.add(id(fn));info=compilation_info(fn)
            if info and info.get('installed'):
                count+=1
                identities.add(fn.__module__+':'+fn.__qualname__+':'+str(fn.__code__.co_firstlineno))
    return count,sorted(identities)


def body_map(session):
    if session is None or session.report['installed']==0: return []
    from recompyler.libraries.hook import _functions
    from recompyler.ir import compilation_info
    from recompyler.ir._entry_native import _compilation_owner
    result=[];seen=set()
    for name,module in tuple(sys.modules.items()):
        if module is None or not session.selected(name): continue
        for fn in _functions(module):
            info=compilation_info(fn)
            if not info or not info.get('installed') or info['body_address'] in seen: continue
            address=info['body_address'];seen.add(address)
            state=_compilation_owner(fn)
            owner=state[1] if state is not None else None
            ranges=getattr(owner,'native_ranges',()) if getattr(owner,'body_address',None)==address else ()
            valid=(type(ranges) is tuple and bool(ranges)
                   and all(type(item) is tuple and len(item)==2 and type(item[0]) is int and item[0]>0
                           and type(item[1]) is int and item[1]>0 for item in ranges)
                   and any(start<=address<start+size for start,size in ranges))
            if valid:
                for start,size in ranges:
                    result.append(dict(start=start,size=size,function=fn.__module__+':'+fn.__qualname__,bounds='published native owner range'))
            else:
                result.append(dict(start=address,size=1,function=fn.__module__+':'+fn.__qualname__,bounds='entry address only; native extent not published'))
    return result


def loader_counters():
    """Read the canonical C image only when the program already loaded it."""
    native=sys.modules.get('recompyler._rploader')
    snapshot=getattr(native,'loader_snapshot',None)
    return snapshot() if snapshot is not None else None


def counter_snapshot(session=None,installed=0,*,candidate=False):
    if _counter is not None:
        counters=_counter.snapshot();counters['backend']='native-audit'
    else:
        from itertools import repeat
        names={name for name in sys.modules if type(name) is str}
        added=names-_initial_names
        # str.startswith stays in C; a generator would re-enter Python per name.
        ours=sum(map(str.startswith,names,repeat('recompyler.')))+('recompyler' in names)
        new_ours=sum(map(str.startswith,added,repeat('recompyler.')))+('recompyler' in added)
        counters=dict(compile_calls_after_bootstrap=_compile_calls,compile_source_calls_after_bootstrap=_compile_source_calls,
            audit_events_after_bootstrap=_audit_events,import_events_after_bootstrap=_import_events,modules_total_ours=ours,
            modules_total_stock=len(names)-ours,modules_imported_ours=new_ours,modules_imported_stock=len(added)-new_ours,backend='python-audit' if _counter_backend=='python' else 'python-audit-fallback')
    counters.update(compile_calls=counters['compile_calls_after_bootstrap'],compile_calls_total=None,
        artifacts_loaded=None if candidate or session and session.report['prepared'] else 0,
        native_attachments=session.report['prepared'] if session else 0,
        boundary_crossings=0 if installed==0 and not candidate else None,deopts_by_reason={} if installed==0 and not candidate else None,
        guard_checks=0 if installed==0 and not candidate else None,allocations=None)
    counters['loader']=loader_counters()
    if (counters['loader'] or {}).get('buffer_kernel_calls'):
        # Raw bodies bypass source installation. Their own exact entry total
        # cannot determine generic crossings, guards or deopt events.
        counters.update(boundary_crossings=None,guard_checks=None,deopts_by_reason=None)
    # Generic prepared candidates can load artifacts outside this C loader. Its
    # process history stays exact below, but cannot account for their total.
    if counters['loader'] is not None and not candidate:
        counters['artifacts_loaded']=counters['loader']['artifact_load_calls']
    return counters


def main():
    main_entered=perf_counter()
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('name');p.add_argument('--engine',choices=['cpython_off','cpython_on','recompyler','pypy'],required=True)
    p.add_argument('--split',choices=SPLITS,default='train');p.add_argument('--repeats',type=int,default=1)
    p.add_argument('--account',action='store_true')
    p.add_argument('--no-counters',action='store_true',help=argparse.SUPPRESS)
    p.add_argument('--body-map')
    p.add_argument('--component-compiler',choices=('t1','llvm'))
    p.add_argument('--admission-spec');p.add_argument('--program-context');p.add_argument('--native-proof',action='store_true')
    args=p.parse_args()
    if args.repeats<1: raise ValueError('positive repeats required')
    if args.component_compiler and (args.split!='components' or args.engine!='recompyler'):
        raise ValueError('component compiler requires explicit components candidate')
    if args.split=='components' and (args.admission_spec or args.program_context or args.native_proof):
        raise ValueError('components cannot use whole-program admission')
    if args.split=='components' and args.engine=='recompyler' and not args.component_compiler:
        raise ValueError('explicit component compiler required')
    jit=bool(getattr(sys,'_jit',None) and sys._jit.is_enabled())
    if args.engine!='pypy' and jit!=(args.engine!='cpython_off'): raise RuntimeError('requested JIT state unavailable')
    session=None;component_candidate=None
    try:
        case=manifest(args.split)[args.name]
        enable_begin=perf_counter()
        if args.engine=='recompyler' and args.split!='components':
            if args.admission_spec:
                from pathlib import Path
                from recompyler.libraries.cache import DecisionCache
                from recompyler.libraries.hook import LibrarySession
                from recompyler.libraries.admission import validate_trial
                trial=json.loads(Path(args.admission_spec).read_text(encoding='utf-8'))
                validate_trial(trial)
                session=LibrarySession(tuple(m['module'] for m in trial['members']),
                    DecisionCache(os.environ['RECOMPYLER_LIBRARY_CACHE']),False,trial_receipt=trial)
                session._start()
                for name in sorted(set(m['module'] for m in trial['members'])):
                    module=sys.modules.get(name)
                    if module is not None and hasattr(session,'process_module'):session.process_module(module)
            else:
                from recompyler import enable
                session=enable(packages=case.package_roots,profile=False,program_context=args.program_context)
        enable_end=perf_counter()
        prepare_begin=perf_counter()
        run=case.prepare()
        prepare_end=perf_counter()
        if args.split=='components':
            compile_begin=perf_counter()
            if args.component_compiler:
                from .components import prepare_candidate
                component_candidate=prepare_candidate(run.function,args.component_compiler)
            compile_end=perf_counter() if args.component_compiler else compile_begin
        install_begin=perf_counter()
        if component_candidate is not None:component_candidate.install()
        if session is not None: run=session.process_function(run)
        if session is not None and args.split in ('cpu','cpu_long','cpu_scoreboard') and hasattr(session,'process_module'):
            for root in case.package_roots:
                module=sys.modules.get(root)
                if module is not None:session.process_module(module)
        install_end=perf_counter()
        start=perf_counter();digests=[]
        for _ in range(args.repeats): digests.append(output_digest(run()))
        work_end=perf_counter()
        elapsed=work_end-start
        if len(set(digests))!=1: raise ValueError('nondeterministic workload output')
        installed,ids=installation_snapshot(session)
        if args.body_map:
            from pathlib import Path
            Path(args.body_map).write_text(json.dumps(body_map(session),indent=2))
        proof={}
        if args.native_proof and args.admission_spec:
            import ctypes
            image=ctypes.WinDLL(trial['artifact']['path'])
            hits=image.Recompyler_EntryHits;hits.argtypes=[ctypes.c_size_t];hits.restype=ctypes.c_uint64
            proof={member['identity']:hits(member['counter_index']) for member in trial['members']}
        row=dict(status='ok',digest=digests[0],work_seconds=elapsed,repeats=args.repeats,
                 pid=os.getpid(),jit=jit,python=sys.version,installed=installed,installed_ids=ids,native_entries=proof,
                 delivery=dict(session.report) if session else None)
        if args.split=='components':
            row['metric']='explicit component including compilation; not whole-program/default'
            row['component_calls']=run.calls*args.repeats
            row['component_fixture']=run.metadata
        if component_candidate is not None:
            row['component']=component_candidate.snapshot()
            if not row['component']['active_after_work']:raise ValueError('component native entry invalidated during work')
        if not args.no_counters:
            row['counter_caveats']=['audit starts at neutral helper bootstrap; interpreter bootstrap compilation is outside scope',
                'allocation totals and active native event counters remain null without owner instrumentation']
    except ModuleNotFoundError as error:
        row=dict(status='unavailable',reason=str(error))
    finally:
        if component_candidate is not None:component_candidate.close()
        if session is not None: session.close()
    if row['status']=='ok':
        if not args.no_counters:
            row['exit_resources']=exit_resources()
            row['counters']=counter_snapshot(session,installed,candidate=component_candidate is not None)
            if component_candidate is not None:row['counters']['native_attachments']=1
        row['phase_stamps']=dict(worker_entered=_worker_entered,counter_ready=_counter_ready,main_entered=main_entered,
            enable_begin=enable_begin,enable_end=enable_end,prepare_begin=prepare_begin,prepare_end=prepare_end,
            install_begin=install_begin,install_end=install_end,work_begin=start,work_end=work_end,
            worker_leaving=perf_counter())
    if row['status']=='ok' and args.split=='components':
        row['phase_stamps'].update(compile_begin=compile_begin,compile_end=compile_end)
    print(json.dumps(row),flush=True)


if __name__=='__main__':main()
