import json,sys
mode=sys.argv[1]
install=None
if mode=='native':
    from recompyler.ir.fork_entry import install_function
    install=install_function
out={}
events=[]
def producer():
    yield 0
    events.append('after-pop')
    yield 1
class Sent:
    def __del__(self):events.append('dead')
h=install(producer) if install else None
gen=producer();next(gen);gen.send(Sent());gen.close()
out['sent']=events[:]
if h:h.close()
for explicit in (False,True):
    events=[]
    def target(action):
        action()
        marker=7
        return marker
    def trace(frame,event,arg):
        if frame.f_code is target.__code__:events.append((event,frame.f_lineno-target.__code__.co_firstlineno))
        return trace
    def enable():
        sys.settrace(trace)
        if explicit:sys._getframe(1).f_trace=trace
    h=install(target) if install else None
    try:assert target(enable)==7
    finally:sys.settrace(None)
    out['trace-'+str(explicit)]=events[:]
    if h:h.close()
print(json.dumps(out))
