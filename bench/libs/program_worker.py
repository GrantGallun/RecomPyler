"""One whole-program observation. No preparation hidden in a resident parent."""
import argparse
import json
import os
import sys
from time import perf_counter
from bench.libs.programs import manifest
from bench.libs.workloads import output_digest


def installation_snapshot(session):
    if session is None or session.report['installed']==0: return 0,[]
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
    from llvmlite import binding
    result=[];seen=set()
    for name,module in tuple(sys.modules.items()):
        if module is None or not session.selected(name): continue
        for fn in _functions(module):
            info=compilation_info(fn)
            if not info or not info.get('installed') or info['body_address'] in seen: continue
            seen.add(info['body_address']);state=_compilation_owner(fn)
            owner=state[1]
            native=getattr(owner,'native_module',None)
            if native is None:
                result.append(dict(start=info['body_address'],size=1,function=fn.__module__+':'+fn.__qualname__,bounds='entry address only; cached object extent unavailable'))
                continue
            target=binding.Target.from_default_triple().create_target_machine()
            obj=binding.ObjectFileRef.from_data(target.emit_object(native))
            result.append(dict(start=info['body_address'],size=sum(section.size() for section in obj.sections() if section.is_text()),
                function=fn.__module__+':'+fn.__qualname__,bounds='single body object text extent'))
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('name');p.add_argument('--engine',choices=['cpython_off','cpython_on','recompyler','pypy'],required=True)
    p.add_argument('--split',choices=['train','heldout'],default='train');p.add_argument('--repeats',type=int,default=1)
    p.add_argument('--body-map')
    args=p.parse_args()
    if args.repeats<1: raise ValueError('positive repeats required')
    jit=bool(getattr(sys,'_jit',None) and sys._jit.is_enabled())
    if args.engine!='pypy' and jit!=(args.engine!='cpython_off'): raise RuntimeError('requested JIT state unavailable')
    session=None
    try:
        case=manifest(args.split)[args.name]
        if args.engine=='recompyler':
            from recompyler.libraries.hook import enable
            session=enable(packages=(case.package,),profile=False)
        run=case.prepare()
        start=perf_counter();digests=[]
        for _ in range(args.repeats): digests.append(output_digest(run()))
        elapsed=perf_counter()-start
        if len(set(digests))!=1: raise ValueError('nondeterministic workload output')
        installed,ids=installation_snapshot(session)
        if args.body_map:
            from pathlib import Path
            Path(args.body_map).write_text(json.dumps(body_map(session),indent=2))
        row=dict(status='ok',digest=digests[0],work_seconds=elapsed,repeats=args.repeats,
                 pid=os.getpid(),jit=jit,python=sys.version,installed=installed,installed_ids=ids,
                 delivery=dict(session.report) if session else None)
    except ModuleNotFoundError as error:
        row=dict(status='unavailable',reason=str(error))
    finally:
        if session is not None: session.close()
    print(json.dumps(row),flush=True)


if __name__=='__main__':main()
