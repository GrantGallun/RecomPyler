"""Cached-int arithmetic performs no allocation or user protocol before fallback."""
import subprocess,sys,textwrap
import pytest


def child(program):subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)


@pytest.mark.slow
def test_cached_integer_operations_have_exact_native_results_and_wide_fallbacks():
    child(r'''
        import math,struct,types
        from recompyler.copy_patch_tier import compile_function
        operands=[(-5,0),(256,0),(10,20),(-6,1),(2**29,-2**29),(2**29,2**29),
                  (2**200,1),(0,2**200),(True,False),(-0.0,0.0),(float('nan'),0.0),
                  (float('inf'),-float('inf')),(1+2j,3-4j)]
        for operator in ('+','-','*'):
            namespace={};exec('def calculate(a,b):return a'+operator+'b',namespace)
            function=namespace['calculate'];source=types.FunctionType(function.__code__,{})
            body=compile_function(function,counted=True);handle=body.install(function)
            for left,right in operands:
                expected=source(left,right);before=body.native_calls;actual=function(left,right)
                assert type(actual) is type(expected)
                if type(actual) is float:assert struct.pack('d',actual)==struct.pack('d',expected)
                elif type(actual) is complex:
                    assert struct.pack('dd',actual.real,actual.imag)==struct.pack('dd',expected.real,expected.imag)
                else:assert actual==expected
                hit=(type(left) is int and type(right) is int and abs(left)<2**30 and abs(right)<2**30 and -5<=expected<=256)
                assert body.native_calls==before+hit,(operator,left,right,actual,body.native_calls,before)
            handle.close()
    ''')


@pytest.mark.slow
def test_cached_chain_and_constant_operands_fall_back_before_observable_effects():
    child(r'''
        import dis,sys
        from recompyler.copy_patch_tier import compile_function
        def calculate(value):return (value+1)*2-3
        body=compile_function(calculate,counted=True);handle=body.install(calculate)
        assert calculate(10)==19 and body.native_calls==1
        assert calculate(200)==399 and body.native_calls==1
        events=[]
        class Value:
            def __add__(self,other):
                frame=sys._getframe(1);events.append((other,frame.f_code is calculate.__code__,frame.f_locals['value'] is self))
                handle.close();return 10
        assert calculate(Value())==17 and events==[(1,True,True)] and body.native_calls==1
        def negative(value):return -5+value
        body=compile_function(negative,counted=True)
        with body.install(negative):assert negative(10)==5
        assert body.native_calls==1
    ''')


@pytest.mark.slow
def test_arithmetic_protocol_can_retire_the_executing_owner_safely():
    child(r'''
        import sys,weakref
        from recompyler.copy_patch_tier import compile_function
        def calculate(left,right):return left+right
        body=compile_function(calculate,counted=True);handle=body.install(calculate)
        image=weakref.ref(body.executable);del body
        events=[];marker=object()
        class Value:
            def __add__(self,other):
                frame=sys._getframe(1);events.append(frame.f_code is calculate.__code__)
                handle.close();assert image() is None
                return marker
        assert calculate(Value(),None) is marker and events==[True]
    ''')


@pytest.mark.slow
def test_small_integer_loads_do_not_call_a_boxing_helper():
    child(r'''
        import ctypes
        from recompyler import copy_patch_tier as tier
        original=tier._python_address;calls=[]
        callback_type=ctypes.PYFUNCTYPE(ctypes.c_void_p,ctypes.c_long)
        @callback_type
        def fake(value):calls.append(value);return id(31)
        tier._python_address=lambda name:ctypes.cast(fake,ctypes.c_void_p).value if name=='PyLong_FromLong' else original(name)
        def constant():return 3
        body=tier.compile_function(constant,counted=True)
        with body.install(constant):assert constant()==3
        assert body.native_calls==1 and calls==[]
    ''')

def test_integer_cache_layout_mismatch_declines_before_execution():
    import dataclasses
    from recompyler.copy_patch_tier import compile_function,load_pack
    def add(a,b):return a+b
    pack=load_pack();bad=dataclasses.replace(pack,integer_layout=(0,0,0))
    with pytest.raises(ValueError,match='integer cache ABI'):compile_function(add,pack=bad)


def test_verified_integer_cache_geometry_matches_all_canonical_values():
    import ctypes
    from recompyler.ir import _entry_native
    facts=_entry_native._cached_integer_addresses()
    assert facts['minimum']==-5 and facts['maximum']==256 and facts['stride']>0
    for number in range(-5,257):
        value=ctypes.cast(facts['base']+(number+5)*facts['stride'],ctypes.py_object).value
        assert type(value) is int and value==number
