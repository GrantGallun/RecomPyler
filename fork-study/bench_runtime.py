"""S81 step5 fork-only canonical specialization and frame-borrow experiments.
Compare only under the shared timing lock, with no own correctness jobs.
"""
import ast
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
ROOT=Path(__file__).resolve().parents[1]

def subjects():
    if sys.implementation.name=='pypy':
        # Extract exact helper bodies: PyPy has no compatible numpy/llvmlite.
        tree=ast.parse((ROOT/'src/recompyler/heap.py').read_text())
        find=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_find')
        program=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='_Program')
        canon=next(n for n in program.body if isinstance(n,ast.FunctionDef) and n.name=='canon')
        namespace={};exec(compile(ast.Module(body=[find,canon],type_ignores=[]),'<original-heap-helpers>','exec'),namespace)
        class Cell:
            def __init__(self):self.parent=None
        class Program:pass
        return namespace['_find'],namespace['canon'],Cell,Program
    from recompyler import heap
    return heap._find,heap._Program.canon,heap._Cell,heap._Program

def identity(value):return value

def worker(mode):
    find,canon,Cell,Program=subjects()
    examples={};classes=[type('K'+str(i),(),{}) for i in range(65)]
    for depth in (0,4,64):
        cells=[Cell() for _ in range(depth+1)]
        for left,right in zip(cells,cells[1:]):left.parent=right
        owner=object.__new__(Program);owner.alias=dict(zip(classes[:depth],classes[1:depth+1]))
        examples['find'+str(depth)]=(find,(cells[0],),cells[-1])
        examples['canon'+str(depth)]=(canon,(owner,classes[0]),classes[depth])
    examples['identity']=(identity,(object(),),None)
    examples['identity']=(identity,examples['identity'][1],examples['identity'][1][0])
    for fn,args,want in examples.values():
        for _ in range(2000):assert fn(*args) is want
    handles=[];proof={}
    if mode in ('generic','specialized','borrowed','combined'):
        from recompyler.ir.fork_entry import install_function,stats
        options=dict(specialize=mode in ('specialized','combined'),borrow_guards=mode in ('borrowed','combined'))
        for fn in (find,canon,identity):
            probe=install_function(fn,count=True,**options)
            for name,(target,args,want) in examples.items():
                if target is fn:assert target(*args) is want
            proof[fn.__name__]=stats(probe);assert proof[fn.__name__]['calls']>0
            probe.close();handles.append(install_function(fn,**options))
    elif mode=='spike':
        sys.path.insert(0,str(ROOT/'fork-study/runtime-spike'))
        import rpspike;rpspike.install(find,canon)
    samples={};n=100000
    for name,(fn,args,want) in examples.items():
        # Constant call shape per source, avoiding argument packing overhead.
        if name.startswith('canon'):
            owner,key=args
            def exercise():
                result=None
                for _ in range(n):result=fn(owner,key)
                return result
        else:
            value=args[0]
            def exercise():
                result=None
                for _ in range(n):result=fn(value)
                return result
        for _ in range(3):assert exercise() is want
        values=[]
        for _ in range(5):
            begin=time.perf_counter_ns();result=exercise();values.append(time.perf_counter_ns()-begin)
            assert result is want
        samples[name]={'ns_per_call':min(values)/n,'samples_ns':values}
    for handle in handles:handle.close()
    jit=getattr(sys,'_jit',None)
    return dict(mode=mode,jit=bool(jit and jit.is_enabled()),samples=samples,counted_proof=proof)

def compare(stock,fork,pypy):
    owner=(ROOT.parent/'TIMING.lock/owner.txt').read_text()
    assert 'wave20' in owner,'wave20 timing lock required'
    variants=[('stock_off',stock,'plain','0'),('stock_on',stock,'plain','1'),('fork_off',fork,'plain','0'),('fork_on',fork,'plain','1'),('generic',fork,'generic','0'),('specialized',fork,'specialized','0'),('borrowed',fork,'borrowed','0'),('combined',fork,'combined','0'),('spike',fork,'spike','0'),('pypy',pypy,'plain','0')]
    pairs=[]
    for round in range(3):
        row={}
        for label,exe,mode,jit in variants[round:]+variants[:round]:
            env=dict(os.environ,PYTHONPATH=str(ROOT/'src'),PYTHON_JIT=jit)
            row[label]=json.loads(subprocess.check_output([exe,__file__,'worker',mode],text=True,env=env,creationflags=0x08004000))
        pairs.append(row)
    names=list(pairs[0]['generic']['samples'])
    medians={label:{name:statistics.median(row[label]['samples'][name]['ns_per_call'] for row in pairs) for name in names} for label,*_ in variants}
    ratios={variant:{baseline:{name:statistics.median(row[variant]['samples'][name]['ns_per_call']/row[baseline]['samples'][name]['ns_per_call'] for row in pairs) for name in names} for baseline in ('generic','stock_off','stock_on')} for variant in ('specialized','borrowed','combined')}
    return dict(pairs=pairs,median_ns_per_call=medians,paired_ratios=ratios,source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),protocol='3 rotated fresh-process rounds; 3x100k warmups + minimum of5x100k; exact identity; original heap helpers (PyPy exact AST extraction); separate counted probes')

if __name__=='__main__':
    print(json.dumps(worker(sys.argv[2]) if sys.argv[1]=='worker' else compare(*sys.argv[2:5]),indent=2))
