"""Bounded exact protocol oracle, reusing the fork's committed case generator."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[2]
CASE_FILE=ROOT/'cpython-rp/rp/fuzz_native.py'


def worker(seed, native):
    spec=importlib.util.spec_from_file_location('fork_protocol_cases',CASE_FILE)
    cases=importlib.util.module_from_spec(spec);spec.loader.exec_module(cases)
    calls=[]
    if native:
        import _testinternalcapi as capi
        from recompyler.ir.fork_entry import install_function,stats
        class CountedHandle:
            def __init__(self,handle):self.handle=handle
            def close(self):
                calls.append(stats(self.handle)['calls'])
                self.handle.close()
        def install(fn, mode, owner):
            return CountedHandle(install_function(fn,count=True,
                specialize=os.environ.get('RP_FORK_SPECIALIZE')=='1',
                borrow_guards=os.environ.get('RP_FORK_BORROW_GUARDS')=='1'))
        capi.rp_native_install=install
    result=cases.run(seed,'on' if native else 'off')
    if native:
        assert sum(calls)>0, 'no LLVM native entries exercised'
        result['native_calls']=sum(calls)
    return result


def compare(stock,fork,seconds=60):
    deadline=time.monotonic()+seconds
    rounds=cases=steps=native_calls=0
    def child(exe,seed,native):
        return json.loads(subprocess.check_output([exe,__file__,'worker',str(seed),str(int(native))],
            text=True,creationflags=0x08004000 if os.name=='nt' else 0))
    with ThreadPoolExecutor(max_workers=2) as pool:
        while time.monotonic()<deadline:
            a=pool.submit(child,stock,rounds,False)
            b=pool.submit(child,fork,rounds,True)
            left,right=a.result(),b.result()
            native_calls+=right.pop('native_calls')
            assert left==right,(rounds,left,right)
            rounds+=1;cases+=left['cases'];steps+=left['steps']
    return dict(rounds=rounds,cases=cases,protocol_steps=steps,native_calls=native_calls,mismatches=0)


if __name__=='__main__':
    if sys.argv[1]=='worker':print(json.dumps(worker(int(sys.argv[2]),bool(int(sys.argv[3])))))
    else:print(json.dumps(compare(*sys.argv[2:4]),indent=2))
