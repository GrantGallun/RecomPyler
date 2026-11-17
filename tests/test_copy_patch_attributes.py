"""T1 attributes borrow only an unchanged source-owned graph; misses tail to source."""
import dis
import subprocess
import sys
import textwrap
import pytest


def test_attribute_plan_counts_logical_bytecodes_not_cache_words():
    from recompyler.copy_patch_tier import classify
    def read(value): return value.child.value
    plan=classify(read)
    assert [step.name for step in plan.operations]==['entry','arg','attr','attr','return']
    assert [step.operand for step in plan.operations[2:4]]==[0,1]
    assert plan.bytecodes==len(list(dis.get_instructions(read)))==5


@pytest.mark.slow
def test_attribute_hits_and_descriptor_misses_preserve_source_frames_and_effects():
    program=r'''
        import sys
        from recompyler.copy_patch_tier import compile_function
        def read(value): return value.child.value
        class Box: pass
        root=Box();root.child=Box();root.child.value=37
        compiled=compile_function(read);handle=compiled.install(read)
        assert handle.active
        for _ in range(1000):assert read(root)==37
        root.child.value=object()
        assert read(root) is root.child.value
        events=[]
        class Descriptor:
            @property
            def value(self):
                frame=sys._getframe(1)
                events.append((frame.f_code is read.__code__,frame.f_locals['value'] is root))
                return 91
        root.child=Descriptor()
        assert read(root)==91 and events==[(True,True)]
        class Missing: pass
        root.child=Missing()
        try:read(root)
        except AttributeError as error:
            tb=error.__traceback__.tb_next
            assert tb.tb_frame.f_code is read.__code__
            assert tb.tb_lasti==next(i.offset for i in __import__('dis').get_instructions(read) if i.opname=='LOAD_ATTR' and i.argval=='value')
        else:raise AssertionError('missing attribute accepted')
        handle.close()
        assert 'llvmlite' not in sys.modules
        assert 'recompyler.ir.compiler' not in sys.modules
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)


@pytest.mark.slow
def test_temporary_root_chain_and_cached_names_do_not_retain_application_graph():
    program=r'''
        import gc,weakref
        from recompyler.copy_patch_tier import compile_function
        def read(value): return value.child.value
        events=[]
        class Box:
            def __init__(self,name):self.name=name
            def __del__(self):events.append(self.name)
        root=Box('root');child=Box('child');value=Box('value')
        root.child=child;child.value=value
        refs=[weakref.ref(item) for item in (root,child,value)]
        compiled=compile_function(read);handle=compiled.install(read)
        for _ in range(100):assert read(root) is value
        del child,value
        result=read(root);del root
        assert refs[0]() is None and refs[1]() is None and refs[2]() is result
        assert events==['root','child']
        del result
        assert events==['root','child','value']
        assert all(ref() is None for ref in refs)
        handle.close()
        gc.collect()
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)


@pytest.mark.slow
def test_type_mutation_and_custom_getattribute_take_original_path_once():
    program=r'''
        import sys
        from recompyler.copy_patch_tier import compile_function
        def read(value): return value.item
        class Box: pass
        value=Box();value.item=11
        compiled=compile_function(read);handle=compiled.install(read)
        for _ in range(100):assert read(value)==11
        seen=[]
        class Descriptor:
            def __get__(self,instance,owner):
                seen.append(sys._getframe(1).f_code is read.__code__)
                return 99
            def __set__(self,instance,value):raise AssertionError('unexpected store')
        Box.item=Descriptor()
        assert read(value)==99 and seen==[True]
        class Custom:
            def __getattribute__(self,name):
                seen.append(sys._getframe(1).f_code is read.__code__)
                return 81
        assert read(Custom())==81 and seen==[True,True]
        handle.close()
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)

@pytest.mark.slow
def test_counted_returns_count_completed_native_hits_without_counting_misses():
    program=r'''
        from recompyler.copy_patch_tier import compile_function
        def read(value):return value.item
        class Box:pass
        value=Box();value.item=31
        compiled=compile_function(read,counted=True);handle=compiled.install(read)
        assert compiled.native_calls==0
        for _ in range(1000):assert read(value)==31
        assert compiled.native_calls==1000
        class Descriptor:
            @property
            def item(self):return 81
        assert read(Descriptor())==81
        assert compiled.native_calls==1000
        assert read(value=value)==31
        assert compiled.native_calls==1000
        handle.close()
        assert read(value)==31 and compiled.native_calls==1000
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)

@pytest.mark.slow
def test_zero_argument_constant_has_counted_native_hits():
    program=r'''
        from recompyler.copy_patch_tier import compile_function
        def constant():return 42
        compiled=compile_function(constant,counted=True);handle=compiled.install(constant)
        for _ in range(100):assert constant()==42
        assert compiled.native_calls==100
        handle.close()
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)

@pytest.mark.slow
def test_counted_chain_and_small_integer_endpoints_execute_natively():
    program=r'''
        from recompyler.copy_patch_tier import compile_function
        def read(value):return value.child.item
        class Box:pass
        root=Box();root.child=Box();root.child.item=object()
        compiled=compile_function(read,counted=True);handle=compiled.install(read)
        for _ in range(100):assert read(root) is root.child.item
        assert compiled.native_calls==100
        handle.close()
        for integer in range(256):
            namespace={};exec('def constant():return '+str(integer),namespace)
            constant=namespace['constant']
            compiled=compile_function(constant,counted=True);handle=compiled.install(constant)
            actual=constant()
            assert type(actual) is int and actual==integer and compiled.native_calls==1
            handle.close()
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)

@pytest.mark.slow
def test_hostile_inherited_class_key_runs_only_in_source_and_can_retire_owner():
    program=r'''
        import gc,sys,weakref
        from recompyler.copy_patch_tier import compile_function
        events=[];state={}
        class Key(str):
            __hash__=str.__hash__
            def __eq__(self,other):
                events.append(sys._getframe(1).f_code.co_name)
                if state:
                    state.pop('handle').close();state.pop('body');gc.collect()
                return False
        base=type('Base',(),{Key('item'):17})
        kind=type('Kind',(base,),{})
        value=kind();value.item=31
        def read(value):return value.item
        def invoke():return read(value)
        kind.changed=1;events.clear();expected=(invoke(),tuple(events))
        body=compile_function(read,counted=True);handle=body.install(read)
        image=weakref.ref(body.executable)
        state.update(body=body,handle=handle)
        del body,handle
        kind.changed=2;events.clear();actual=(invoke(),tuple(events))
        assert actual==expected
        assert state=={} and image() is None
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)

@pytest.mark.slow
def test_multiple_temporary_arguments_match_source_cleanup_order_and_frame():
    program=r'''
        import sys
        from recompyler.copy_patch_tier import compile_function
        events=[]
        class Temporary:
            def __init__(self,name):self.name=name
            def __del__(self):
                frame=sys._getframe(1);events.append((self.name,frame.f_code.co_name,frame.f_lasti))
        def constant(a,b,c):return None
        def invoke():
            events.clear();value=constant(Temporary('a'),Temporary('b'),Temporary('c'))
            return value,tuple(events)
        expected=invoke();body=compile_function(constant,counted=True);handle=body.install(constant)
        actual=invoke();handle.close()
        assert actual==expected and body.native_calls==1
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)

@pytest.mark.slow
def test_warm_inline_attribute_hit_does_not_dispatch_generic_helper():
    import subprocess,sys,textwrap
    program=r'''
        import ctypes
        from recompyler import copy_patch_tier as tier
        from recompyler import _structure_ops_native as provider
        class Node:pass
        root=Node();root.value=object()
        def read(root):return root.value
        cache=provider.new_cache();assert provider.load(root,'value',cache) is root.value
        calls=[]
        callback_type=ctypes.PYFUNCTYPE(ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p)
        @callback_type
        def miss(*arguments):calls.append('helper');return None
        library=ctypes.PyDLL(provider.__file__)
        tier._structure_support=lambda:(provider,library,ctypes.cast(miss,ctypes.c_void_p).value)
        provider.new_cache=lambda:cache
        body=tier.compile_function(read,counted=True)
        with body.install(read):assert read(root) is root.value
        assert body.native_calls==1 and calls==[],(body.native_calls,calls)
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)
