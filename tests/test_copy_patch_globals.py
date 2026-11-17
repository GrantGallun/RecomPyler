"""Global reads borrow current source namespaces without retaining their values."""
import subprocess,sys,textwrap
import pytest


def child(program):subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)


@pytest.mark.slow
def test_global_and_builtin_rebindings_read_live_values_and_name_errors_use_source():
    child(r'''
        import dis,types
        from recompyler.copy_patch_tier import compile_function
        def template():return item
        globals={'item':object(),'__builtins__':{'item':object()}}
        read=types.FunctionType(template.__code__,globals)
        body=compile_function(read,counted=True);handle=body.install(read)
        first=globals['item'];assert read() is first and body.native_calls==1
        globals['item']=object();assert read() is globals['item'] and body.native_calls==2
        del globals['item'];assert read() is globals['__builtins__']['item'] and body.native_calls==3
        globals['__builtins__']['item']=object();assert read() is globals['__builtins__']['item'] and body.native_calls==4
        globals['item']=object();assert read() is globals['item'] and body.native_calls==5
        del globals['item'];del globals['__builtins__']['item']
        try:read()
        except NameError as error:
            frame=error.__traceback__.tb_next
            assert frame.tb_frame.f_code is read.__code__
            assert frame.tb_lasti==next(i.offset for i in dis.get_instructions(read) if i.opname=='LOAD_GLOBAL')
        else:raise AssertionError('missing global accepted')
        assert body.native_calls==5
        handle.close()
    ''')


@pytest.mark.slow
def test_global_cache_does_not_hold_old_values_or_function_namespaces():
    child(r'''
        import gc,types,weakref
        from recompyler.copy_patch_tier import compile_function
        events=[]
        class Value:
            def __init__(self,label):self.label=label
            def __del__(self):events.append(self.label)
        def template():return item
        namespace={'item':Value('first'),'__builtins__':{}}
        read=types.FunctionType(template.__code__,namespace)
        body=compile_function(read,counted=True);handle=body.install(read)
        result=read();ref=weakref.ref(result);assert body.native_calls==1
        del result;namespace['item']=Value('second')
        assert ref() is None and events==['first']
        second=weakref.ref(namespace['item']);function=weakref.ref(read)
        del read,namespace;gc.collect()
        assert function() is None and second() is None and events==['first','second']
        assert not handle.active
        handle.close()
    ''')


@pytest.mark.slow
def test_hostile_namespace_key_and_custom_builtins_run_only_in_original_frame():
    child(r'''
        import sys,types
        from recompyler.copy_patch_tier import compile_function
        def template():return item
        events=[]
        class Key(str):
            __hash__=str.__hash__
            def __eq__(self,other):events.append(sys._getframe(1).f_code);return False
        namespace={Key('item'):17,'item':object(),'__builtins__':{}}
        read=types.FunctionType(template.__code__,namespace)
        body=compile_function(read,counted=True);handle=body.install(read)
        expected=namespace['item'];events.clear();assert read() is expected
        assert events and all(code is read.__code__ for code in events) and body.native_calls==0
        handle.close()
        class Builtins:
            def __getitem__(self,name):
                events.append(sys._getframe(1).f_code);handle.close();return 81
        namespace={'__builtins__':Builtins()}
        read=types.FunctionType(template.__code__,namespace)
        body=compile_function(read,counted=True);handle=body.install(read)
        events.clear();assert read()==81 and events==[read.__code__] and body.native_calls==0
    ''')


@pytest.mark.slow
def test_global_root_index_attribute_and_other_function_same_code_use_actual_context():
    child(r'''
        import types
        from recompyler.copy_patch_tier import compile_function
        def template():return item[0].value
        class Node:pass
        first=Node();first.value=object();second=Node();second.value=object()
        left=types.FunctionType(template.__code__,{'item':[first]})
        right=types.FunctionType(template.__code__,{'item':[second]})
        body=compile_function(left,counted=True)
        with body.install(left),body.install(right):
            assert left() is first.value and right() is second.value and left() is first.value
        assert body.native_calls==3
    ''')

def test_global_cache_layout_mismatch_declines_before_native_publication():
    import dataclasses
    from recompyler.copy_patch_tier import compile_function,load_pack
    def read():return item
    pack=load_pack();bad=dataclasses.replace(pack,global_layout=(0,)*6)
    with pytest.raises(ValueError,match='global cache ABI'):compile_function(read,pack=bad)

@pytest.mark.slow
def test_global_hit_does_not_consult_unused_custom_builtins():
    child(r'''
        import types
        from recompyler.copy_patch_tier import compile_function
        def template():return item
        class Builtins:
            def __getitem__(self,name):raise AssertionError('unused builtins lookup')
        marker=object();read=types.FunctionType(template.__code__,{'item':marker,'__builtins__':Builtins()})
        body=compile_function(read,counted=True)
        with body.install(read):assert read() is marker
        assert body.native_calls==1
    ''')


@pytest.mark.slow
def test_unused_global_provider_stays_unimported():
    child(r'''
        import sys
        from recompyler.copy_patch_tier import compile_function
        def identity(value):return value
        assert 'recompyler.ir._preload_native' not in sys.modules
        body=compile_function(identity,counted=True)
        with body.install(identity):assert identity(31)==31
        assert body.native_calls==1 and 'recompyler.ir._preload_native' not in sys.modules
        assert 'recompyler.ir.compiler' not in sys.modules and 'llvmlite' not in sys.modules
    ''')


@pytest.mark.slow
def test_retained_global_compilation_does_not_keep_a_function_namespace_cycle():
    child(r'''
        import gc,weakref
        from recompyler.copy_patch_tier import compile_function
        events=[]
        class Value:
            def __del__(self):events.append('value')
        namespace={'item':Value()}
        exec('def read():return item',namespace)
        function=namespace['read'];body=compile_function(function,counted=True);handle=body.install(function)
        result=function();value_ref=weakref.ref(result);function_ref=weakref.ref(function);del result
        del function,namespace;gc.collect()
        assert value_ref() is None and function_ref() is None and events==['value']
        assert body.native_calls==1 and not handle.active
        handle.close()
    ''')
