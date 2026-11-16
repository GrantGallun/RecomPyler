"""Bounded differential checks of the admitted entry; no timing evidence."""
import gc, json, random, sys, time
import psutil
from recompyler.ir.frameless import prepare_frameless
psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)

def read(owner): return owner.child.parent

def walk(owner):
    current = owner
    while current.parent is not None: current = current.parent
    return current

def canon(owner, root):
    current = root
    while current in owner.alias: current = owner.alias[current]
    return current

class Node: pass
class Legacy:
    __slots__ = ('__dict__',)
class Property:
    @property
    def parent(self): return None

rng=random.Random(94); cases=[]
for depth in (0,1,4,16,127,128,129,256):
    for cls in (Node,Legacy):
        root=cls();root.parent=None;leaf=root
        for _ in range(depth):
            node=cls();node.parent=leaf;leaf=node
        leaf.child=leaf
        cases.append((leaf, root))
property_root=Property(); leaf=Node(); leaf.parent=property_root; leaf.child=leaf
cases.append((leaf,property_root))
owner=Node(); owner.alias={}
keys=[type('Key'+str(i),(),{}) for i in range(18)]
owner.alias.update(zip(keys,keys[1:]))
inputs=[(read,[(item,) for item,root in cases]),(walk,[(item,) for item,root in cases]),(canon,[(owner,key) for key in keys])]
compiled=[]
for fn,arguments in inputs:
    candidate=prepare_frameless(fn,counted=True)
    assert candidate is not None,fn.__name__
    expected=[fn(*args) for args in arguments]
    candidate.install();assert candidate.active
    compiled.append((fn,arguments,expected,candidate))
stop=time.monotonic()+60;checked=0
try:
    while time.monotonic()<stop:
        for fn,arguments,expected,candidate in compiled:
            for _ in range(1000):
                index=rng.randrange(len(arguments))
                result=fn(*arguments[index])
                assert result is expected[index],(fn.__name__,index)
                checked+=1
        if checked%15000==0:gc.collect()
finally:
    hits=sum(candidate.native_calls for fn,args,expected,candidate in compiled)
    for fn,args,expected,candidate in compiled:candidate.close()
print(json.dumps(dict(checked=checked,native_hits=hits,wrong=0,crashes=0)),flush=True)
