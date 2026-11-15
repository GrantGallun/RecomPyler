"""Merged generic protocols preserve observers enabled by their callbacks."""
import sys
import pytest
from test_ir_existing_frame import frame_entry

def branch(value):
    if value:
        return True
    return False

def relation(left,right):
    result=left<right
    return result

def relation_truth(left,right):
    if left<right:
        return True
    return False

@pytest.mark.parametrize('kind',['truth','compare','compare_truth'])
def test_observer_enabled_inside_generic_protocol_resumes_source(kind):
    events=[]
    source=branch if kind=='truth' else relation_truth if kind=='compare_truth' else relation
    def trace(frame,event,arg):
        if frame.f_code is source.__code__:events.append((event,frame.f_lineno))
        return trace
    def activate():
        frame=sys._getframe(2);frame.f_trace=trace;sys.settrace(trace)
    class Verdict:
        def __bool__(self):activate();return True
    class Left:
        def __lt__(self,other):
            if kind=='compare_truth':return Verdict()
            activate()
            return True
    value=Verdict() if kind=='truth' else Left()
    args=(value,) if kind=='truth' else (value,object())
    native,_,_=frame_entry(source)
    try:expected_value=source(*args)
    finally:sys.settrace(None)
    expected=list(events);events.clear()
    try:actual=native(*args)
    finally:sys.settrace(None)
    assert actual is expected_value
    assert events==expected
