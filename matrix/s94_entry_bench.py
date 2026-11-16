"""Entry components only; preparation is outside these diagnostic timings."""
import json, statistics, sys, timeit

def identity(value): return value

def walk(owner):
    current = owner
    while current.parent is not None: current = current.parent
    return current

def attributes(owner): return owner.parent.parent.parent.parent.parent.parent.parent.parent

class Node: pass
root=Node();root.parent=None;leaf=root
for _ in range(8):
    item=Node();item.parent=leaf;leaf=item
engine,case=sys.argv[1:]
fn={'identity':identity,'walk8':walk,'attributes8':attributes}[case]
value=leaf
candidate=None
if engine=='native':
    from recompyler.ir.frameless import prepare_frameless
    candidate=prepare_frameless(fn)
    assert candidate is not None and not candidate.counted
    assert candidate.install().active
expected=leaf if case=='identity' else root
for _ in range(30000): assert fn(value) is expected
samples=timeit.repeat('fn(value)',globals=globals(),number=1000000,repeat=5)
print(json.dumps(dict(engine=engine,case=case,jit=bool(getattr(sys,'_jit',None) and sys._jit.is_enabled()),
    ns=statistics.median(samples)*1000,samples_ns=[s*1000 for s in samples],active=candidate.active if candidate else False)),flush=True)
if candidate: candidate.close()
