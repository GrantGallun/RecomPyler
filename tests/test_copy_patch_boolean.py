"""Short-circuit expressions retain borrowed operands and exact source fallback."""
import subprocess,sys,textwrap
import pytest


def child(program):subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)


@pytest.mark.slow
def test_short_circuit_returns_the_selected_original_operand_and_has_native_hits():
    child(r'''
        import types
        from recompyler.copy_patch_tier import compile_function
        sources=['a and b','a or b','(a and b) or c','a or (b and c)','(a+1) and b','not a','a is b','a is not b']
        values=[None,False,True,0,-5,-1,1,256,2**200]
        marker=object()
        for expression in sources:
            namespace={};exec('def f(a,b,c):return '+expression,namespace)
            f=namespace['f'];source=types.FunctionType(f.__code__,{})
            body=compile_function(f,counted=True)
            with body.install(f):
                for a in values:
                    for b in values+[marker]:
                        args=(a,b,marker)
                        try:expected=source(*args)
                        except TypeError:
                            try:f(*args)
                            except TypeError:pass
                            else:raise AssertionError('missing error')
                        else:
                            before=body.native_calls;actual=f(*args)
                            assert actual is expected,(expression,args,actual,expected)
                            if expression!='(a+1) and b' and b is not marker:assert body.native_calls==before+1,(expression,args)
                assert body.native_calls>0,expression
    ''')


@pytest.mark.slow
@pytest.mark.parametrize('operator',['and','or'])
def test_user_truth_runs_once_in_source_and_can_retire_executing_owner(operator):
    child(r'''
        import sys,weakref
        from recompyler.copy_patch_tier import compile_function
        namespace={};exec('def f(a,b):return a OP b',namespace);f=namespace['f']
        events=[]
        class Value:
            def __bool__(self):
                frame=sys._getframe(1)
                assert frame.f_code is f.__code__ and frame.f_locals['a'] is self
                events.append('bool');handle.close();assert image() is None
                return True
        body=compile_function(f,counted=True);handle=body.install(f)
        image=weakref.ref(body.executable);del body
        value=Value();marker=object();result=f(value,marker)
        assert result is (marker if 'OP'=='and' else value) and events==['bool']
    '''.replace('OP',operator))


@pytest.mark.slow
def test_short_circuit_unselected_attribute_is_not_observed_and_errors_keep_source_pc():
    child(r'''
        import dis,sys,types
        from recompyler.copy_patch_tier import compile_function
        def f(a,b):return a and b.value
        body=compile_function(f,counted=True);events=[]
        class Value:
            @property
            def value(self):
                frame=sys._getframe(1);events.append((frame.f_code,frame.f_lasti))
                raise LookupError('sentinel')
        with body.install(f):
            value=Value();assert f(0,value)==0 and body.native_calls==1 and events==[]
            try:f(1,value)
            except LookupError as error:
                tb=error.__traceback__.tb_next
                assert tb.tb_frame.f_code is f.__code__
                assert tb.tb_lasti==next(i.offset for i in dis.get_instructions(f) if i.opname=='LOAD_ATTR')
            else:raise AssertionError('missing source exception')
            assert len(events)==1 and events[0][0] is f.__code__ and body.native_calls==1
    ''')


@pytest.mark.slow
def test_selected_and_unused_temporary_destruction_order_matches_cpython():
    child(r'''
        import sys,types
        from recompyler.copy_patch_tier import compile_function
        def f(a,b,c):return (a and b) or c
        source=types.FunctionType(f.__code__,{});events=[]
        class Value:
            def __init__(self,label):self.label=label
            def __del__(self):
                frame=sys._getframe(1);events.append((self.label,frame.f_code,frame.f_lasti))
        def exercise(function,a):
            events.clear();result=function(a,Value('b'),Value('c'));events.append('returned');del result
            return events[:]
        expected=[exercise(source,a) for a in (False,True)]
        body=compile_function(f,counted=True)
        with body.install(f):actual=[exercise(f,a) for a in (False,True)]
        assert actual==expected,(actual,expected)
        # a=False exits without a user truth protocol; a=True tests b in source.
        assert body.native_calls==1
    ''')
