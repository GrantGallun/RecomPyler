"""Constant list/tuple indexing is a guarded borrowed read, not a generic call."""
import subprocess,sys,textwrap
import pytest


@pytest.mark.slow
def test_list_tuple_indices_have_native_hits_and_exact_bounds_errors():
    program=r'''
        import dis
        from recompyler.copy_patch_tier import compile_function
        for index in (0,1,-1,-2,2**40,-2**40):
            namespace={};exec('def read(root):return root['+str(index)+']',namespace)
            read=namespace['read'];body=compile_function(read,counted=True);handle=body.install(read)
            for root in ([object(),object()],(object(),object()),[],()):
                if -len(root)<=index<len(root):
                    expected=root[index];before=body.native_calls
                    assert read(root) is expected and body.native_calls==before+1
                else:
                    try:read(root)
                    except IndexError as error:
                        tb=error.__traceback__.tb_next
                        assert tb.tb_frame.f_code is read.__code__
                        assert tb.tb_lasti==next(i.offset for i in dis.get_instructions(read) if i.opname=='BINARY_OP')
                    else:raise AssertionError('out-of-bounds accepted')
            handle.close()
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)


@pytest.mark.slow
def test_subclasses_and_custom_indices_run_once_in_original_frame():
    program=r'''
        import sys
        from recompyler.copy_patch_tier import compile_function
        def read(root):return root[-1]
        body=compile_function(read,counted=True);handle=body.install(read)
        events=[]
        class Sequence(list):
            def __getitem__(self,key):
                events.append((key,sys._getframe(1).f_code is read.__code__))
                return 91
        assert read(Sequence([1]))==91 and events==[(-1,True)] and body.native_calls==0
        try:read(None)
        except TypeError as error:assert error.__traceback__.tb_next.tb_frame.f_code is read.__code__
        else:raise AssertionError('None indexed')
        handle.close()
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)


@pytest.mark.slow
def test_index_then_attribute_preserves_graph_lifetime_and_cold_state():
    program=r'''
        import sys,weakref
        from recompyler.copy_patch_tier import compile_function
        def read(root):return root[0].value
        class Node:pass
        node=Node();node.value=object();root=[node]
        body=compile_function(read,counted=True);handle=body.install(read)
        assert read(root) is node.value and body.native_calls==1
        events=[]
        class Observer:
            @property
            def value(self):
                frame=sys._getframe(1);events.append(frame.f_code is read.__code__)
                return 81
        root[0]=Observer()
        assert read(root)==81 and events==[True] and body.native_calls==1
        handle.close()
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)


def test_noninteger_constant_index_does_not_enter_constant_index_tier():
    from recompyler.copy_patch_tier import classify,Unsupported
    def dynamic(root,index):return root[index]
    def noninteger(root):return root['name']
    def huge(root):return root[2**100]
    assert [step.name for step in classify(dynamic).operations]==['entry','arg','arg','index','return']
    for function in (noninteger,huge):
        with pytest.raises(Unsupported):classify(function)

@pytest.mark.slow
def test_borrowed_index_lifetimes_match_source_on_return_and_error():
    program=r'''
        import gc,sys,weakref
        from recompyler.copy_patch_tier import compile_function
        def read(root):return root[0][0]
        def original(root):return root[0][0]
        body=compile_function(read,counted=True);handle=body.install(read)
        def exercise(function,missing=False):
            events=[]
            class Item:
                def __del__(self):events.append('free')
            item=Item();ref=weakref.ref(item);root=[[item]];del item
            if missing:root=[[],root]
            try:result=function(root)
            except IndexError as error:
                # A live source traceback retains the original args graph.
                del root;gc.collect();assert ref() is not None and events==[]
                error=None
            else:
                del root;gc.collect();assert ref() is result and events==[]
                del result
            gc.collect();assert ref() is None and events==['free']
        for function in (original,read):
            exercise(function);exercise(function,True)
        assert body.native_calls==1
        handle.close()
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)


def test_index_plan_copies_signed_bits_and_does_not_retain_source():
    import dis,types,weakref
    from recompyler.copy_patch_tier import classify,Unsupported
    for index in (0,1,-1,-2,sys.maxsize,-sys.maxsize-1):
        namespace={};exec('def read(root):return root['+str(index)+']',namespace)
        function=namespace.pop('read');code=function.__code__;plan=classify(function)
        assert [step.name for step in plan.operations]==['entry','arg','index_const','return']
        assert plan.operations[2].operand==index%(2**64)
        assert plan.bytecodes==len(list(dis.get_instructions(function)))
        ref=weakref.ref(code);del function,code;assert ref() is None and plan.source() is None
    def read(root):return root[-1]
    class Integer(int):pass
    code=read.__code__;constants=tuple(Integer(-1) if value==-1 else value for value in code.co_consts)
    with pytest.raises(Unsupported):classify(types.FunctionType(code.replace(co_consts=constants),{}))

@pytest.mark.slow
def test_dynamic_index_hits_exact_compact_ints_and_preserves_protocol_misses():
    program=r'''
        import dis,sys
        from recompyler.copy_patch_tier import compile_function
        def read(root,index):return root[index]
        body=compile_function(read,counted=True);handle=body.install(read)
        for root in ([object(),object()],(object(),object()),[],()):
            for index in (0,1,-1,-2,2**29,-2**29,2**200,-2**200,True,False,None,1.0):
                before=body.native_calls
                try:expected=root[index]
                except (IndexError,TypeError) as error:
                    expected=(type(error),str(error))
                    try:read(root,index)
                    except (IndexError,TypeError) as actual:
                        assert (type(actual),str(actual))==expected
                        frame=actual.__traceback__.tb_next
                        assert frame.tb_frame.f_code is read.__code__
                        assert frame.tb_lasti==next(i.offset for i in dis.get_instructions(read) if i.opname=='BINARY_OP')
                    else:raise AssertionError('error lost')
                    assert body.native_calls==before
                else:
                    assert read(root,index) is expected
                    assert body.native_calls==before+(type(index) is int)
        events=[]
        class Key:
            def __index__(self):
                events.append(('index',sys._getframe(1).f_code is read.__code__))
                handle.close()
                return -1
        root=[object()]
        assert read(root,Key()) is root[-1] and events==[('index',True)]
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)


@pytest.mark.slow
def test_dynamic_index_chain_borrows_roots_and_misses_in_original_frame():
    program=r'''
        import sys
        from recompyler.copy_patch_tier import compile_function
        def read(root,index):return root[index][index].value
        class Node:pass
        node=Node();node.value=object();root=[[node]]
        body=compile_function(read,counted=True);handle=body.install(read)
        assert read(root,0) is node.value and body.native_calls==1
        events=[]
        class Observe:
            @property
            def value(self):events.append(sys._getframe(1).f_code is read.__code__);return 19
        root[0][0]=Observe()
        assert read(root,0)==19 and events==[True] and body.native_calls==1
        handle.close()
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)

def test_compile_resolves_fixed_cpython_type_addresses_once(monkeypatch):
    import ctypes
    from recompyler import copy_patch_tier as tier
    resolver=getattr(tier,'_python_address',None)
    if resolver is not None:resolver.cache_clear()
    original=ctypes.c_char;lookups=[]
    class Character:
        @staticmethod
        def in_dll(library,name):lookups.append(name);return original.in_dll(library,name)
    monkeypatch.setattr(ctypes,'c_char',Character)
    def constant(root):return root[0]
    def dynamic(root,index):return root[index]
    owners=[tier.compile_function(function) for function in (constant,dynamic,constant,dynamic)]
    assert lookups.count('PyList_Type')==1 and lookups.count('PyTuple_Type')==1 and lookups.count('PyLong_Type')==1,lookups
    assert all(owner.plan.source() is not None for owner in owners)
