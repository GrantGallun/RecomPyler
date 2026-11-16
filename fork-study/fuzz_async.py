"""Bounded stock/fork differential async protocol checks; no speed claims."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import time

EVENTS=[]
class Await:
    def __await__(self):
        answer=yield 'pending'
        return answer

async def coroutine(n):
    total=0
    try:
        for index in range(n):
            EVENTS.append(('before',index))
            answer=await Await()
            total+=answer
            EVENTS.append(('after',index,total))
        return total
    finally:
        error=sys.exception()
        EVENTS.append(('finally',type(error).__name__,str(error)))

async def generator(n):
    total=0
    try:
        for index in range(n):
            answer=await Await()
            total+=answer
            sent=yield total
            EVENTS.append(('sent',sent))
            total+=sent or 0
    finally:
        error=sys.exception()
        EVENTS.append(('finally',type(error).__name__,str(error)))

def outcome(action):
    try:
        result=action()
        return ('value',type(result).__name__,result)
    except BaseException as error:
        return ('error',type(error).__name__,error.args)

def snapshot(obj,coroutine_case):
    frame=obj.cr_frame if coroutine_case else obj.ag_frame
    if frame is None:return None
    return (frame.f_lineno,{key:(type(value).__name__,value) for key,value in frame.f_locals.items()})

def worker(seed,native):
    ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
    handles=[]
    if native:
        from recompyler.ir.fork_entry import install_function,stats
        handles=[install_function(fn,count=True,
            specialize=os.environ.get('RP_FORK_SPECIALIZE')=='1',
            borrow_guards=os.environ.get('RP_FORK_BORROW_GUARDS')=='1') for fn in (coroutine,generator)]
    rng=random.Random(seed);digest=hashlib.sha256();steps=0
    for case in range(2000):
        EVENTS.clear();is_coroutine=bool(case%2);n=rng.randrange(5)
        obj=coroutine(n) if is_coroutine else generator(n)
        records=[];operation=None
        for step in range(rng.randrange(1,14)):
            choice=rng.randrange(10);value=rng.choice([None,-3,0,1,8,2**65,1.5,'bad'])
            if is_coroutine:
                if choice<7:result=outcome(lambda:obj.send(None if step==0 else value))
                elif choice<9:result=outcome(lambda:obj.throw(LookupError('injected')))
                else:result=outcome(obj.close)
            else:
                if operation is None:
                    if choice<5:operation=obj.__anext__()
                    elif choice<7:operation=obj.asend(value)
                    elif choice<9:operation=obj.athrow(LookupError('injected'))
                    else:operation=obj.aclose()
                    result=outcome(lambda:operation.send(None))
                elif choice<8:result=outcome(lambda:operation.send(value))
                else:result=outcome(lambda:operation.throw(LookupError('delegated')))
                if result[0]=='error':operation=None
            records.append((result,snapshot(obj,is_coroutine),list(EVENTS)));steps+=1
        if operation is not None:
            records.append(outcome(operation.close))
        if is_coroutine:records.append(outcome(obj.close))
        else:
            closing=obj.aclose();records.append(outcome(lambda:closing.send(None)));closing.close()
        records.append(list(EVENTS))
        digest.update(json.dumps(records,sort_keys=True).encode())
    counted=sum(stats(h)['calls'] for h in handles) if native else 0
    for handle in handles:handle.close()
    if native:assert counted>0
    return dict(cases=2000,steps=steps,digest=digest.hexdigest(),native_calls=counted)

def compare(stock,fork,seconds=60):
    deadline=time.monotonic()+seconds;rounds=cases=steps=calls=0
    while time.monotonic()<deadline:
        results=[]
        for native,exe in ((False,stock),(True,fork)):
            output=subprocess.check_output([exe,__file__,'worker',str(rounds),str(int(native))],text=True,creationflags=0x08004000)
            results.append(json.loads(output))
        left,right=results;calls+=right.pop('native_calls');left.pop('native_calls')
        assert left==right,(rounds,left,right)
        cases+=left['cases'];steps+=left['steps'];rounds+=1
    return dict(rounds=rounds,cases=cases,protocol_steps=steps,native_calls=calls,mismatches=0)

if __name__=='__main__':
    print(json.dumps(worker(int(sys.argv[2]),bool(int(sys.argv[3]))) if sys.argv[1]=='worker' else compare(*sys.argv[2:4]),indent=2))
