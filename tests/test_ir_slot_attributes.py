"""Exact object-member slots use the canonical borrowed attribute helper."""
import ctypes
import gc
import weakref

import pytest

from test_ir_structure_lowerings import Compiled
from recompyler.ir import structure_lowerings as subject


def test_object_slots_inherited_shadowed_and_readonly_keep_identity():
    load=Compiled('try_load_attr',2,borrowed=True)
    class Base:
        __slots__=('value',)
    class Child(Base):
        __slots__=('value','__dict__')
    marker=object();base=Base();base.value=marker
    child=Child();Base.value.__set__(child,object());child.value=marker
    child.__dict__['value']=object()
    for owner in (base,child,base,child):
        assert load(owner,'value') is marker
    assert load(slice(marker,None),'start') is marker  # installed T_OBJECT/READONLY
    assert load(slice(None),'start') is None
    del child.value
    assert load(child,'value') is subject.GUARD_MISS
    with pytest.raises(AttributeError):getattr(child,'value')


def test_slot_cache_rechecks_class_descriptor_and_getter_changes():
    load=Compiled('try_load_attr',2,borrowed=True)
    class First:
        __slots__=('value',)
    class Second:
        __slots__=('value',)
    owner=First();marker=object();owner.value=marker
    assert load(owner,'value') is marker
    owner.__class__=Second
    assert load(owner,'value') is marker
    events=[]
    descriptor=Second.value
    Second.value=property(lambda self:events.append('property'))
    assert load(owner,'value') is subject.GUARD_MISS and events==[]
    Second.value=descriptor
    assert load(owner,'value') is marker
    Second.__getattribute__=lambda self,name:events.append(name)
    assert load(owner,'value') is subject.GUARD_MISS and events==[]


def test_slot_cache_declines_foreign_numeric_audited_and_null_members():
    import sys
    load=Compiled('try_load_attr',2,borrowed=True)
    class Slot:
        __slots__=('value',)
    class Foreign:
        __slots__=()
        value=Slot.value
    assert load(Foreign(),'value') is subject.GUARD_MISS
    with pytest.raises(TypeError):getattr(Foreign(),'value')
    assert load(1+2j,'real') is subject.GUARD_MISS
    def function():pass
    assert function.__closure__ is None
    assert load(function,'__closure__') is subject.GUARD_MISS
    assert load(function,'__globals__') is function.__globals__
    try:raise ValueError('audited member')
    except ValueError as error:traceback=error.__traceback__
    assert type(type(traceback).tb_frame).__name__=='member_descriptor'
    assert load(traceback,'tb_frame') is subject.GUARD_MISS
    assert traceback.tb_frame is sys._getframe()


def test_slot_cache_retains_neither_owner_value_nor_class():
    load=Compiled('try_load_attr',2,borrowed=True);events=[]
    class Value:
        def __del__(self):events.append('value')
    class Slot:
        __slots__=('value','__weakref__')
        def __del__(self):events.append('owner')
    owner=Slot();value=Value();owner.value=value
    owner_ref=weakref.ref(owner);value_ref=weakref.ref(value);class_ref=weakref.ref(Slot)
    assert load(owner,'value') is value
    del value,owner
    assert owner_ref() is None and value_ref() is None
    assert events==['owner','value']
    del Slot;gc.collect();assert class_ref() is None


def exact_call(function,value):
    api=ctypes.PyDLL(None,handle=ctypes.pythonapi._handle)
    invoke=api.PyObject_CallOneArg
    invoke.argtypes=[ctypes.py_object,ctypes.py_object];invoke.restype=ctypes.c_void_p
    decref=api.Py_DecRef;decref.argtypes=[ctypes.c_void_p];decref.restype=None
    pointer=invoke(function,value)
    assert pointer
    result=ctypes.cast(pointer,ctypes.py_object).value
    decref(pointer)
    return result


@pytest.mark.parametrize('case',['slot','sympy-args','sympy-hashable'])
def test_canonical_frameless_slot_getter_completes_real_native_entries(case):
    from types import FunctionType
    from recompyler.ir.frameless import prepare_frameless
    if case!='slot':
        package=pytest.importorskip('sympy')
        source=package.Basic.args.fget if case=='sympy-args' else package.Expr._hashable_content
        owner=package.Symbol('wave16_slot_symbol')
        expected=source(owner)
    else:
        def source(owner):return owner._args
        class Slot:
            __slots__=('_args',)
        owner=Slot();owner._args=object();expected=owner._args
    function=FunctionType(source.__code__.replace(),source.__globals__)
    candidate=prepare_frameless(function,counted=True)
    assert candidate is not None
    candidate.install()
    try:
        for _ in range(11):assert exact_call(function,owner) is expected
        assert candidate.native_calls==11
        if case=='slot':
            del owner._args
            with pytest.raises(AttributeError):exact_call(function,owner)
            assert candidate.native_calls==11
            owner._args=expected
            assert exact_call(function,owner) is expected and candidate.native_calls==12
            events=[];Slot._args=property(lambda self:events.append('cold') or expected)
            assert exact_call(function,owner) is expected
            assert events==['cold'] and candidate.native_calls==12
    finally:candidate.close()
