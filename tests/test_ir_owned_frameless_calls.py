"""Compiled callers transfer their real operand owners to a frameless child."""
import dis
import sys
import types
import weakref
import pytest
from test_ir_existing_frame import frame_entry


def invoke(function,value):return function(value)

def invoke_temporary(function,make):return function(make())

def invoke_bound_temporary(make):return make()()


def prepared(parent,child):
    from recompyler.ir.native_calls import prepare_native_child
    candidate=prepare_native_child(child.__code__,frameless=True,counted=True)
    assert candidate is not None and candidate.abi=='callback-free-vectorcall'
    sites={i.offset:candidate for i in dis.get_instructions(parent) if i.opname=='CALL'}
    entry,lowered,_=frame_entry(parent,lowering_options={'native_calls':sites})
    return entry,candidate,lowered


def test_owned_leaf_has_no_child_frame_binding_and_returns_owned_result():
    def identity(value):return value
    entry,candidate,lowered=prepared(invoke,identity)
    token=object()
    assert entry(identity,token) is token and candidate.native_calls==1
    assert 'rc_ir_frame_call_frameless_owned' in str(lowered.module)


@pytest.mark.parametrize('bound',[False,True])
def test_temporary_argument_and_cached_bound_self_cleanup_match_source(bound):
    def child(self):return None
    parent=invoke_bound_temporary if bound else invoke_temporary
    entry,candidate,_=prepared(parent,child)
    def observe(call):
        events=[];references=[]
        class Item:
            method=child
            def __init__(self):references.append(weakref.ref(self,lambda _:events.append('weak')))
            def __del__(self):
                frame=sys._getframe(1)
                events.append(('drop',frame.f_code is parent.__code__,frame.f_lasti))
        if bound:
            def make():
                method=Item().method
                references.append(weakref.ref(method,lambda _:events.append('method-weak')))
                return method
            assert call(make) is None
        else:assert call(child,Item) is None
        assert references[0]() is None
        return events
    assert observe(entry)==observe(parent)
    assert candidate.native_calls==1


def test_descriptor_miss_uses_original_child_frame_and_observes_parent_locals():
    def child(owner):return owner.value
    entry,candidate,_=prepared(invoke,child)
    events=[]
    class Owner:
        @property
        def value(self):
            frame=sys._getframe(1)
            events.append((frame.f_code is child.__code__,frame.f_back.f_code is invoke.__code__))
            return frame.f_locals['owner']
    owner=Owner()
    assert entry(child,owner) is owner
    assert events==[(True,True)] and candidate.native_calls==0


def test_owned_candidate_declines_rebinding_and_never_fabricates_a_function():
    from recompyler.ir.native_calls import prepare_native_child
    def child(value):
        del value
        return None
    assert prepare_native_child(child.__code__,frameless=True) is None


def test_rejected_public_scope_does_not_build_unused_ir(monkeypatch):
    import recompyler.ir.frameless as implementation
    def generator():yield 1
    def forbidden(*args,**kwargs):raise AssertionError('built unused generator IR')
    monkeypatch.setattr(implementation,'build',forbidden)
    assert implementation.prepare_frameless(generator) is None


def test_ephemeral_function_and_multiple_temporary_arguments_retire_in_source_order():
    def child(left,right):return None
    def parent(make_function,make_left,make_right):return make_function()(make_left(),make_right())
    entry,candidate,_=prepared(parent,child)
    def observe(call):
        events=[];references=[]
        class Item:
            def __init__(self,label):self.label=label
            def __del__(self):
                frame=sys._getframe(1)
                events.append((self.label,frame.f_code is parent.__code__,frame.f_lasti))
        def make_function():
            function=types.FunctionType(child.__code__,{})
            references.append(weakref.ref(function,lambda _:events.append('function-weak')))
            return function
        assert call(make_function,lambda:Item('left'),lambda:Item('right')) is None
        assert references[0]() is None
        return events
    assert observe(entry)==observe(parent)
    assert candidate.native_calls==1


def test_cached_bound_method_uses_actual_self_and_replacement_code_falls_back():
    def child(self,value):return value
    entry,candidate,_=prepared(invoke,child)
    class Item:method=child
    first=Item();second=Item();left=first.method;right=second.method
    for method in (left,right,left):assert entry(method,method.__self__) is method.__self__
    assert candidate.native_calls==3
    original=child.__code__
    try:
        child.__code__=(lambda self,value:'changed').__code__
        assert entry(left,None)=='changed' and candidate.native_calls==3
    finally:child.__code__=original


def test_descriptor_error_preserves_source_child_traceback_and_single_effect():
    def child(owner):return owner.value
    entry,candidate,_=prepared(invoke,child)
    events=[]
    class Owner:
        @property
        def value(self):events.append('once');raise ValueError('expected')
    with pytest.raises(ValueError) as caught:entry(child,Owner())
    frames=[];trace=caught.value.__traceback__
    while trace:frames.append(trace.tb_frame.f_code);trace=trace.tb_next
    assert frames[-3:]==[invoke.__code__,child.__code__,Owner.value.fget.__code__]
    assert events==['once'] and candidate.native_calls==0


def test_bound_method_weakref_callback_revalidates_code_before_native_body():
    def child(self):return None
    def replacement(self):return 'replacement'
    entry,candidate,_=prepared(invoke_bound_temporary,child)
    events=[];references=[]
    class Item:method=child
    def make():
        method=Item().method
        def expired(_):events.append('method-weak');child.__code__=replacement.__code__
        references.append(weakref.ref(method,expired))
        return method
    original=child.__code__
    try:
        assert entry(make)=='replacement'
        assert events==['method-weak'] and candidate.native_calls==0
    finally:child.__code__=original


def test_keyword_wrong_arity_and_custom_slot_keep_cpython_binding():
    def child(value):return value
    def keyword(function,value):return function(value=value)
    entry,candidate,_=prepared(keyword,child)
    assert entry(child,17)==17 and candidate.native_calls==0
    def missing(function):return function()
    entry,candidate,_=prepared(missing,child)
    with pytest.raises(TypeError) as expected:missing(child)
    with pytest.raises(TypeError) as actual:entry(child)
    assert str(actual.value)==str(expected.value) and candidate.native_calls==0


def test_argument_limit_fails_closed_without_heap_scratch():
    from recompyler.ir.native_calls import prepare_native_child
    def child(a,b,c,d,e,f,g,h,i):return a
    assert prepare_native_child(child.__code__,frameless=True) is None


def test_public_frameless_install_refuses_another_source_owner():
    from recompyler.ir.frameless import prepare_frameless
    def identity(value):return value
    def other(value):return None
    function=types.FunctionType(identity.__code__.replace(),{})
    candidate=prepare_frameless(function,counted=True)
    candidate.owner=prepare_frameless(other).owner
    try:
        try:candidate.install()
        except ValueError:pass
        else:
            token=object()
            assert function(token) is token,'installed another source execution owner'
    finally:candidate.close()


@pytest.mark.parametrize('frameless',[False,True])
def test_retained_candidate_does_not_keep_ephemeral_source_constants_alive(frameless):
    from recompyler.ir.native_calls import prepare_native_child
    events=[]
    class Value:
        def __del__(self):events.append('drop')
    value=Value();reference=weakref.ref(value)
    def template():return 'placeholder'
    code=template.__code__.replace(co_consts=tuple(value if type(item) is str else item for item in template.__code__.co_consts))
    candidate=prepare_native_child(code,frameless=frameless,counted=frameless)
    assert candidate is not None
    def parent(make):return make()()
    sites={i.offset:candidate for i in dis.get_instructions(parent) if i.opname=='CALL'}
    entry,lowered,_=frame_entry(parent,lowering_options={'native_calls':sites})
    holder=[code]
    def make():return types.FunctionType(holder.pop(),{})
    del code,value
    result=entry(make)
    assert result is reference()
    if frameless:assert candidate.native_calls==1
    del result
    assert reference() is None and events==['drop'],'candidate retained the source constant'
    assert candidate.code is None


def test_dead_source_witness_declines_without_dereferencing_a_stale_code_address():
    from recompyler.ir.native_calls import prepare_native_child
    def source(value):return value
    code=source.__code__.replace()
    candidate=prepare_native_child(code,frameless=True,counted=True)
    entry,_,_=frame_entry(invoke,lowering_options={'native_calls':{
        i.offset:candidate for i in dis.get_instructions(invoke) if i.opname=='CALL'}})
    del code
    assert candidate.code is None
    def replacement(value):return ('new-source',value)
    assert entry(replacement,17)==('new-source',17) and candidate.native_calls==0
