"""T1 accepts only a proved callback-free prefix and uses immutable stencils."""
import json
import types
import weakref
from opcode import opmap
import pytest


def api():
    from recompyler.copy_patch_tier import classify, load_pack, Unsupported
    return classify, load_pack, Unsupported


def test_identity_and_constant_plans_do_not_retain_source_or_constants():
    classify, _, _ = api()
    def identity(value): return value
    plan = classify(identity)
    assert [op.name for op in plan.operations] == ['entry', 'arg', 'return']
    assert plan.operations[1].operand == 0
    assert plan.bytecodes == len(identity.__code__.co_code) // 2
    assert plan.source() is identity.__code__
    class Constant: pass
    value = Constant()
    def constant(): return None
    code = constant.__code__.replace(co_consts=(None, value),
        co_code=bytes([opmap['RESUME'], 0, opmap['LOAD_CONST'], 1, opmap['RETURN_VALUE'], 0]))
    fn = types.FunctionType(code, {})
    plan = classify(fn)
    ref = weakref.ref(value)
    del fn, code, value
    assert plan.source() is None
    assert ref() is None


@pytest.mark.parametrize('source', [
    'def f(x):\n return x/2',
    'def f(x):\n x=1\n return x',
    'def f(*x):\n return x',
    'def f(x, *, y=1):\n return x',
    'def f(x):\n return x.missing()',
    'def f(x):\n yield x',
])
def test_effects_and_unproved_shapes_decline_without_executing(source):
    classify, _, Unsupported = api()
    namespace = {}
    exec(source, namespace)
    with pytest.raises(Unsupported): classify(namespace['f'])


def test_closure_and_nonfunction_decline_without_user_protocols():
    classify, _, Unsupported = api()
    value = object()
    def closure(): return value
    with pytest.raises(Unsupported): classify(closure)
    class Callable:
        def __getattribute__(self, name): raise AssertionError(name)
        def __call__(self): raise AssertionError('called')
    with pytest.raises(Unsupported): classify(Callable())


def test_plan_is_immutable_and_bytecode_prefix_is_fully_checked():
    classify, _, Unsupported = api()
    def identity(x): return x
    plan = classify(identity)
    with pytest.raises(AttributeError): plan.bytecodes = 0
    code = identity.__code__.replace(co_code=identity.__code__.co_code + bytes([100, 255]))
    with pytest.raises(Unsupported): classify(types.FunctionType(code, {}))


def test_pack_is_bound_to_build_and_rejects_modified_stencils(tmp_path):
    _, load_pack, _ = api()
    pack = load_pack()
    assert set(pack.stencils) == {'entry', 'entry_arg', 'arg', 'const', 'small_int', 'cached_add', 'cached_sub', 'cached_mul', 'attr', 'global', 'index_const', 'index', 'return', 'counted_return', 'pass', 'compare', 'is', 'truth', 'jump', 'jump_false', 'jump_true', 'jump_none', 'jump_not_none', 'copy', 'pop', 'pop_keep', 'unary_not', 'jump_false_keep', 'jump_true_keep'}
    assert all(stencil.code for stencil in pack.stencils.values())
    document = json.loads(pack.path.read_text())
    document['stencils']['arg']['code'] = 'c3'
    path = tmp_path/'changed.json'
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match='digest'): load_pack(path)
    document = json.loads(pack.path.read_text())
    document['runtime'] = 'different interpreter build'
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match='runtime'): load_pack(path)

@pytest.mark.slow
def test_native_entry_preserves_binding_identity_lifetime_and_invalidation():
    import subprocess, sys, textwrap
    program = r'''
        import gc, inspect, sys, weakref
        from recompyler.copy_patch_tier import compile_function
        def identity(value=17): return value
        original_code = identity.__code__
        compiled = compile_function(identity)
        handle = compiled.install(identity)
        assert handle.active
        assert identity.__code__ is original_code
        assert str(inspect.signature(identity)) == '(value=17)'
        values = [None, True, 1, 2**200, -0.0, complex(1,-0.0), [], object()]
        for value in values:
            for _ in range(1000): assert identity(value) is value
        assert identity() == 17 and identity(value=19) == 19
        try: identity(1,2)
        except TypeError as error:
            assert 'positional' in str(error)
            assert error.__traceback__.tb_next is None
        else: raise AssertionError('bad arguments accepted')
        class Host: method=identity
        host=Host()
        assert host.method() is host
        events=[]
        class Temporary:
            def __del__(self): events.append('free')
        value=Temporary(); ref=weakref.ref(value)
        result=identity(value);del value
        assert ref() is result and events==[]
        del result
        assert ref() is None and events==['free']
        def changed(value=17): return ('changed',value)
        identity.__code__=changed.__code__
        assert not handle.active and identity(3)==('changed',3)
        handle.close()
        assert 'llvmlite' not in sys.modules
        assert 'recompyler.ir.compiler' not in sys.modules
    '''
    subprocess.run([sys.executable, '-c', textwrap.dedent(program)], check=True)


@pytest.mark.slow
def test_native_constant_and_observer_fallback_use_the_source_frame():
    import subprocess, sys, textwrap
    program = r'''
        import sys
        from recompyler.copy_patch_tier import compile_function
        def constant(): return (1,2,3)
        compiled=compile_function(constant)
        handle=compiled.install(constant)
        assert handle.active and constant() is constant.__code__.co_consts[1]
        events=[]
        def trace(frame,event,arg):
            if frame.f_code is constant.__code__: events.append(event)
            return trace
        sys.settrace(trace)
        try: assert constant()==(1,2,3)
        finally: sys.settrace(None)
        assert 'call' in events and 'return' in events and not handle.active
        handle.close()
    '''
    subprocess.run([sys.executable, '-c', textwrap.dedent(program)], check=True)


@pytest.mark.slow
def test_native_owner_does_not_retain_function_code_or_returned_constant():
    import subprocess, sys, textwrap
    program = r'''
        import gc, types, weakref
        from opcode import opmap
        from recompyler.copy_patch_tier import compile_function
        class Value: pass
        value=Value()
        def stub(): return None
        code=stub.__code__.replace(co_consts=(None,value),co_code=bytes([
            opmap['RESUME'],0,opmap['LOAD_CONST'],1,opmap['RETURN_VALUE'],0]))
        function=types.FunctionType(code,{})
        compiled=compile_function(function);handle=compiled.install(function)
        assert handle.active and function() is value
        refs=[weakref.ref(obj) for obj in (function,code,value)]
        del function,code,value
        gc.collect()
        assert all(ref() is None for ref in refs)
        assert not handle.active
        handle.close()
        del compiled,handle
        gc.collect()
    '''
    subprocess.run([sys.executable, '-c', textwrap.dedent(program)], check=True)

@pytest.mark.slow
def test_audit_mutation_between_install_check_and_publication_cannot_rebind_machine_code():
    import subprocess, sys, textwrap
    program = r'''
        import sys
        from recompyler.copy_patch_tier import compile_function
        def original(value): return value
        def replacement(value): return 990
        changed_code=replacement.__code__
        compiled=compile_function(original)
        reads=0
        def audit(event,args):
            global reads
            if event=='object.__getattr__' and args[0] is original and args[1]=='__code__':
                reads+=1
                if reads==2: original.__code__=changed_code
        sys.addaudithook(audit)
        try: handle=compiled.install(original)
        except (ValueError,RuntimeError): pass
        else:
            assert original(5)==990 if reads>=2 else original(5)==5
            handle.close()
    '''
    subprocess.run([sys.executable, '-c', textwrap.dedent(program)], check=True)

@pytest.mark.parametrize('operation', ['.child', '[0]'])
def test_complete_cache_spans_are_checked_and_logical_words_counted(operation):
    import dis,types
    from recompyler.copy_patch_tier import classify,Unsupported
    namespace={};exec('def read(root):return root'+operation*128,namespace)
    function=namespace['read'];plan=classify(function)
    assert plan.bytecodes==len(list(dis.get_instructions(function)))
    assert len(plan.operations)==131
    code=function.__code__
    # Truncation leaves an incomplete final read/cache span, never valid IR.
    truncated=types.FunctionType(code.replace(co_code=code.co_code[:-6]),{})
    with pytest.raises(Unsupported):classify(truncated)

@pytest.mark.slow
def test_argument_root_positions_and_temporary_finalizers_match_source():
    import subprocess,sys,textwrap
    program=r'''
        import sys,types
        from recompyler.copy_patch_tier import compile_function
        for source in ('def read(a,b):return None','def read(a,b):return a','def read(a,b):return b'):
            namespace={};exec(source,namespace);original=namespace['read']
            native=types.FunctionType(original.__code__,{})
            body=compile_function(native,counted=True);handle=body.install(native)
            def exercise(function):
                events=[]
                class Item:
                    def __init__(self,label):self.label=label
                    def __del__(self):
                        frame=sys._getframe(1);events.append((self.label,frame.f_code,frame.f_lasti))
                result=function(Item('a'),Item('b'));events.append('returned');del result
                return events
            assert exercise(native)==exercise(original) and body.native_calls==1
            handle.close()
        names=['arg'+str(i) for i in range(20)];arguments=[object() for i in names]
        for index in (0,1,10,19):
            namespace={};exec('def read('+','.join(names)+'):return '+names[index],namespace)
            native=namespace['read'];body=compile_function(native,counted=True)
            with body.install(native):assert native(*arguments) is arguments[index]
            assert body.native_calls==1
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)

@pytest.mark.slow
@pytest.mark.parametrize('before_import',[False,True])
def test_mutating_disassembly_metadata_cannot_change_native_source_semantics(before_import):
    import subprocess,sys,textwrap
    program=r'''
        import opcode
        def identity(value):return value
        if BEFORE_IMPORT:opcode.opmap['LOAD_CONST']=opcode.opmap['LOAD_FAST_BORROW']
        from recompyler.copy_patch_tier import compile_function
        opcode.opmap['LOAD_CONST']=opcode.opmap['LOAD_FAST_BORROW']
        opcode._inline_cache_entries['LOAD_ATTR']=0
        opcode._inline_cache_entries['BINARY_OP']=0
        compiled=compile_function(identity,counted=True)
        marker=object()
        with compiled.install(identity):assert identity(marker) is marker
        assert compiled.native_calls==1
        def read(root):return root[0].value
        class Node:pass
        node=Node();node.value=object()
        body=compile_function(read,counted=True)
        with body.install(read):assert read([node]) is node.value
        assert body.native_calls==1
    '''
    program=program.replace('BEFORE_IMPORT',repr(before_import))
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)

@pytest.mark.slow
def test_ephemeral_function_keeps_exact_code_and_default_destruction_order():
    import subprocess,sys,textwrap
    program=r'''
        import sys,types,weakref
        from recompyler.copy_patch_tier import compile_function
        def stub(value):return None
        def exercise(native):
            events=[]
            class Value:
                def __init__(self,label):self.label=label
                def __del__(self):
                    frame=sys._getframe(1);events.append((self.label,frame.f_code,frame.f_lasti))
            code=stub.__code__.replace(co_consts=(None,Value('const')))
            function=types.FunctionType(code,{'hidden':Value('globals')},argdefs=(Value('defaults'),))
            function.attribute=Value('attribute');function.__kwdefaults__={'hidden':Value('kwdefaults')}
            refs=[weakref.ref(function,lambda _:events.append('function')),weakref.ref(code,lambda _:events.append('code'))]
            body=compile_function(function,counted=True) if native else None
            handle=body.install(function) if native else None
            holder=[function];del function,code
            events.clear();result=holder.pop()(None);events.append('returned')
            if body:assert body.native_calls==1
            if handle:handle.close()
            assert result is None and all(ref() is None for ref in refs)
            return events
        assert exercise(True)==exercise(False)
    '''
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)


@pytest.mark.slow
@pytest.mark.parametrize('mode',['trace','profile','monitor'])
def test_late_observers_invalidate_t1_before_any_native_work(mode):
    import subprocess,sys,textwrap
    program=r'''
        import sys
        from recompyler.copy_patch_tier import compile_function
        def read(value):return value
        marker=object();body=compile_function(read,counted=True);handle=body.install(read)
        assert read(marker) is marker and body.native_calls==1
        seen=[]
        def callback(frame,event,arg):
            if frame.f_code is read.__code__:seen.append(event)
            return callback
        if MODE=='monitor':
            tool=4;event=sys.monitoring.events.PY_START
            sys.monitoring.use_tool_id(tool,'wave20-t1-observer')
            try:
                sys.monitoring.register_callback(tool,event,lambda code,offset:seen.append(code))
                sys.monitoring.set_local_events(tool,read.__code__,event)
                assert read(marker) is marker and read.__code__ in seen
            finally:
                sys.monitoring.set_local_events(tool,read.__code__,0)
                sys.monitoring.register_callback(tool,event,None);sys.monitoring.free_tool_id(tool)
        else:
            setter=sys.settrace if MODE=='trace' else sys.setprofile
            setter(callback)
            try:assert read(marker) is marker
            finally:setter(None)
            assert 'call' in seen
        assert body.native_calls==1 and not handle.active
        handle.close()
    '''
    program=program.replace('MODE',repr(mode))
    subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)


@pytest.mark.slow
def test_precompiled_t1_import_and_identity_compile_generate_no_python_source():
    import subprocess,sys,textwrap
    program=r'''
        import sys
        generated=[]
        sys.addaudithook(lambda event,args:generated.append(args[1]) if event=='compile' else None)
        from recompyler.copy_patch_tier import compile_function
        def identity(value):return value
        body=compile_function(identity,counted=True)
        with body.install(identity):assert identity(7)==7
        assert body.native_calls==1
        class Node:pass
        root=Node();root.value=17
        GLOBAL=root
        def global_read(flag):return GLOBAL.value if flag else 3
        def index_read(root,key):return root[key].value
        def arithmetic(a,b):return (a+1) and b
        for function,args in ((global_read,(1,)),(index_read,([root],0)),(arithmetic,(3,17))):
            compiled=compile_function(function,counted=True)
            with compiled.install(function):assert function(*args)==17
            assert compiled.native_calls==1
        assert tuple(generated)==(),tuple(generated)
        assert 'dataclasses' not in sys.modules and 'inspect' not in sys.modules
        assert not any(name=='llvmlite' or name.startswith('llvmlite.') for name in sys.modules)
    '''
    # Build/install preparation is outside the audited cached path. Warm pycs
    # in a separate process; runtime class generation would recur in the next.
    cached=textwrap.dedent(program)
    bootstrap=cached[:cached.index('assert tuple(generated)')]
    bootstrap='\n'.join(line for line in bootstrap.splitlines() if 'sys.addaudithook' not in line)
    subprocess.run([sys.executable,'-c',bootstrap],check=True)
    subprocess.run([sys.executable,'-c',cached],check=True)
