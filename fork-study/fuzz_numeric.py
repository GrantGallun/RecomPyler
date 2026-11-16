"""Bounded differential numeric test; no speed measurements or timing lock."""
import ctypes
import gc
import json
from pathlib import Path
import random
import sys
import time
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'tests'))
from test_ir_numeric_ops import add,subtract,multiply,numeric_entry
from test_ir_existing_frame import frame_entry


def check(seconds=60, baseline=False):
    ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
    functions=(add,subtract,multiply)
    entries=tuple(frame_entry(fn)[0] if baseline else numeric_entry(fn) for fn in functions)
    randoms=random.Random(9202001)
    edges=[-(1<<200),-(1<<63),-(1<<61)-1,-(1<<61),-257,-1,0,1,256,
           (1<<61)-1,1<<61,(1<<63)-1,1<<200,False,True,1.5,-0.0,2j]
    limit=time.monotonic()+seconds
    cases=0
    while time.monotonic()<limit:
        left=randoms.choice(edges) if cases%3 else randoms.getrandbits(randoms.randrange(0,220))
        right=randoms.choice(edges) if cases%5 else -randoms.getrandbits(randoms.randrange(0,220))
        for source,entry in zip(functions,entries):
            expected=source(left,right)
            actual=entry(left,right)
            assert type(actual) is type(expected) and actual==expected,(source.__name__,left,right,expected,actual)
            cases+=1
        if cases%30000==0:gc.collect()
    return {'seed':9202001,'cases':cases,'mismatches':0,'baseline':baseline,'executable':sys.executable}


if __name__=='__main__':
    print(json.dumps(check(float(sys.argv[1]) if len(sys.argv)>1 else 60,'--baseline' in sys.argv)))
