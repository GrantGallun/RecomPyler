"""Explicit fork entry complete-call development cohort; caller holds TIMING.lock."""
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time


def identity(value):
    return value


def arithmetic(n):
    i=0
    value=0
    while i<n:
        value+=i
        i+=1
    return value


def squares(n):
    i=0
    while i<n:
        yield i*i
        i+=1


def exercise(name, n):
    if name=='identity':
        result=0
        for i in range(n):result=identity(i)
        return result
    if name=='arithmetic':return arithmetic(n)
    return sum(squares(n))


WORK={'identity':200000,'arithmetic':100000,'squares':100000}


def worker(mode):
    handles=[]
    proof={}
    if mode=='ir':
        from recompyler.ir.fork_entry import install_function,stats
        for name,fn in [('identity',identity),('arithmetic',arithmetic),('squares',squares)]:
            probe=install_function(fn,count=True)
            exercise(name,20)
            proof[name]=stats(probe)
            assert proof[name]['calls']>0, name
            probe.close()
            handles.append(install_function(fn))
    elif mode=='spike':
        import _testinternalcapi
        handles.append(_testinternalcapi.rp_native_install(squares,'squares-reuse',None))
    samples={}
    for name,n in WORK.items():
        if mode=='spike' and name!='squares':continue
        want=n-1 if name=='identity' else n*(n-1)//2 if name=='arithmetic' else n*(n-1)*(2*n-1)//6
        for _ in range(3):assert exercise(name,n)==want
        values=[]
        for _ in range(5):
            begin=time.perf_counter_ns()
            result=exercise(name,n)
            values.append(time.perf_counter_ns()-begin)
            assert type(result) is int and result==want
        samples[name]={'ns':min(values),'samples_ns':values,'result':want}
    jit=getattr(sys,'_jit',None)
    for handle in handles:handle.close()
    return {'mode':mode,'jit':bool(jit and jit.is_enabled()),'samples':samples,'counted_proof':proof,
            'version':sys.version,'executable':sys.executable}


def compare(stock,fork,pypy):
    root=Path(__file__).resolve().parents[2]
    owner=(root/'TIMING.lock/owner.txt').read_text()
    if 'wave20' not in owner:raise RuntimeError('wave20 timing lock required')
    variants=[('stock_off',stock,'plain','0'),('stock_on',stock,'plain','1'),
              ('fork_off',fork,'plain','0'),('fork_on',fork,'plain','1'),
              ('fork_ir',fork,'ir','0'),('typed_spike',fork,'spike','0'),('pypy',pypy,'plain','0')]
    pairs=[]
    for index in range(3):
        row={}
        for name,exe,mode,jit in variants[index:]+variants[:index]:
            env=os.environ.copy();env['PYTHON_JIT']=jit
            env['PYTHONPATH']=str(Path(__file__).resolve().parents[1]/'src')
            output=subprocess.check_output([exe,__file__,'worker',mode],env=env,text=True,
                creationflags=0x08004000 if sys.platform=='win32' else 0)
            row[name]=json.loads(output)
        for name in WORK:
            assert len({item['samples'][name]['result'] for item in row.values() if name in item['samples']})==1
        pairs.append(row)
    medians={name:{work:statistics.median(row[name]['samples'][work]['ns'] for row in pairs)
                  for work in pairs[0][name]['samples']} for name,*_ in variants}
    return {'pairs':pairs,'median_ns':medians,
            'ir_over_stock_off':{name:statistics.median(row['fork_ir']['samples'][name]['ns']/row['stock_off']['samples'][name]['ns'] for row in pairs) for name in WORK},
            'ir_over_stock_on':{name:statistics.median(row['fork_ir']['samples'][name]['ns']/row['stock_on']['samples'][name]['ns'] for row in pairs) for name in WORK},
            'source_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'protocol':'3 rotated fresh-process rounds; 3 warmups then minimum of 5; counters off, separate counted probe; exact int results'}


if __name__=='__main__':
    print(json.dumps(worker(sys.argv[2]) if sys.argv[1]=='worker' else compare(*sys.argv[2:5]),indent=2))
