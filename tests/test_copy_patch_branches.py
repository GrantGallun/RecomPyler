"""Read-only forward branches preserve the original fallback frame and owners."""
import subprocess,sys,textwrap
import pytest


def child(program):subprocess.run([sys.executable,'-c',textwrap.dedent(program)],check=True)


@pytest.mark.parametrize('source',[
    'def f(a,b):return a if a<b else b',
    'def f(a,b):return (a+1) if a>b else (b-1)',
    'def f(a,b):return a if a else b',
    'def f(a,b):return a if a is None else b',
    'def f(a,b):return a if a is b else b',
    'def f(a,b):return (a if a<0 else b) if b else 7',
])
def test_forward_branch_plans_are_complete_and_keep_only_weak_source(source):
    import types,weakref
    from recompyler.copy_patch_tier import classify
    namespace={};exec(source,namespace);function=namespace['f']
    plan=classify(function)
    assert any(op.target is not None for op in plan.operations)
    code=weakref.ref(function.__code__)
    del namespace['f']
    del namespace,function
    assert code() is None and plan.source() is None


@pytest.mark.slow
def test_branch_comparisons_truth_and_selected_result_have_native_hits():
    child(r''' 
        import types
        from recompyler.copy_patch_tier import compile_function
        for operator in ('<','<=','==','!=','>','>='):
            namespace={};exec('def f(a,b):return a if a'+operator+'b else b',namespace)
            f=namespace['f'];source=types.FunctionType(f.__code__,{})
            body=compile_function(f,counted=True)
            with body.install(f):
                for a,b in ((-5,20),(20,-5),(7,7),(2**29,-2**29)):
                    before=body.native_calls;assert f(a,b)==source(a,b)
                    assert body.native_calls==before+1,(operator,a,b)
        def truth(a,b):return a if a else b
        body=compile_function(truth,counted=True);marker=object()
        with body.install(truth):
            for value in (None,False,True,0,1,-5,2**200):
                before=body.native_calls
                assert truth(value,marker) is (value if value else marker)
                assert body.native_calls==before+1
        def identity(a,b):return a if a is b else b
        body=compile_function(identity,counted=True)
        with body.install(identity):
            assert identity(marker,marker) is marker
            assert identity(object(),marker) is marker
        assert body.native_calls==2
        def nested(a,b):return ((a+1) if a<0 else (b-1)) if b else 7
        body=compile_function(nested,counted=True)
        with body.install(nested):
            assert nested(-3,10)==-2 and nested(4,10)==9 and nested(4,0)==7
        assert body.native_calls==3
    ''')


@pytest.mark.slow
def test_user_comparison_and_truth_protocols_run_once_in_source_frame_and_can_retire_owner():
    child(r''' 
        import dis,sys,weakref
        from recompyler.copy_patch_tier import compile_function
        events=[]
        def choose(a,b):return a if a<b else b
        class Result:
            def __bool__(self):
                frame=sys._getframe(1);events.append(('bool',frame.f_code is choose.__code__))
                return False
        class Value:
            def __lt__(self,other):
                frame=sys._getframe(1)
                events.append(('lt',frame.f_code is choose.__code__,frame.f_locals['a'] is self))
                handle.close();assert image() is None
                return Result()
        body=compile_function(choose,counted=True);handle=body.install(choose)
        image=weakref.ref(body.executable);del body
        marker=object();assert choose(Value(),marker) is marker
        assert events==[('lt',True,True),('bool',True)]
        def truth(a,b):return a if a else b
        class Condition:
            def __bool__(self):
                frame=sys._getframe(1)
                assert frame.f_code is truth.__code__ and frame.f_locals['a'] is self
                events.append('truth');return False
        body=compile_function(truth,counted=True)
        with body.install(truth):assert truth(Condition(),marker) is marker
        assert body.native_calls==0 and events[-1]=='truth'
    ''')


@pytest.mark.slow
def test_branch_guard_miss_after_cached_math_preserves_error_pc_and_temporary_lifetimes():
    child(r''' 
        import dis,sys,types
        from recompyler.copy_patch_tier import compile_function
        def choose(a,b):return b.missing if a+1>3 else b
        source=types.FunctionType(choose.__code__,{})
        body=compile_function(choose,counted=True);handle=body.install(choose)
        events=[]
        class Value:
            def __getattribute__(self,name):
                frame=sys._getframe(1)
                events.append((name,frame.f_code is choose.__code__,frame.f_lasti))
                raise LookupError('sentinel')
            def __del__(self):events.append('free')
        def run(function):
            events.clear()
            try:function(4,Value())
            except LookupError as error:
                tb=error.__traceback__.tb_next
                assert tb.tb_frame.f_code is choose.__code__
                position=tb.tb_lasti
                del tb
            else:raise AssertionError('missing exception')
            return list(events),position
        expected=run(source);actual=run(choose)
        assert actual==expected and actual[0][-1]=='free',(actual,expected)
        assert body.native_calls==0
        handle.close()
    ''')


def test_backward_edges_and_incompatible_stack_joins_fail_closed():
    from recompyler.copy_patch_tier import classify,Unsupported
    def loop(a,b):
        while a:a=b
        return b
    with pytest.raises(Unsupported):classify(loop)


@pytest.mark.slow
def test_forward_joins_none_identity_inversion_and_live_attribute_globals():
    child(r'''
        import types
        from recompyler.copy_patch_tier import compile_function
        sources=[
            'def f(a,b):return a if a is not b else b',
            'def f(a,b):return a if a is not None else b',
            'def f(a,b):return a if not b else b',
            'def f(a,b):return (a if b else 7)+1',
            'def f(a,b):return a if a<0 else b if b<0 else 0',
        ]
        for text in sources:
            namespace={};exec(text,namespace);f=namespace['f']
            source=types.FunctionType(f.__code__,{})
            body=compile_function(f,counted=True)
            with body.install(f):
                for a,b in ((-3,4),(4,-3),(4,4),(0,0),(1,None),(None,0)):
                    try:expected=source(a,b)
                    except TypeError:
                        try:f(a,b)
                        except TypeError:pass
                        else:raise AssertionError('missing source error')
                    else:
                        actual=f(a,b);assert type(actual) is type(expected) and actual==expected,(text,a,b)
                assert body.native_calls>0,text
        class Box:pass
        box=Box();box.value=10
        def template(a):return chosen.value if a else alternate.value
        namespace={'chosen':box,'alternate':box,'__builtins__':{}}
        f=types.FunctionType(template.__code__,namespace)
        body=compile_function(f,counted=True)
        with body.install(f):
            for flag in (0,1,0,1):
                before=body.native_calls;assert f(flag)==box.value
                assert body.native_calls==before+1
                box.value+=1
            replacement=Box();replacement.value=55;namespace['chosen']=replacement
            assert f(True)==55 and f(False)==box.value
        assert body.native_calls==6
    ''')


@pytest.mark.parametrize('defect',['target_cache','target_outside','stack_join','cache'])
def test_malformed_forward_control_flow_declines_before_native_emission(defect):
    import dis,types
    from recompyler.copy_patch_tier import classify,Unsupported
    def f(a,b):return a+1 if a<b else b-1
    instructions=list(dis.get_instructions(f,show_caches=True))
    branch=next(i for i in instructions if i.opname=='POP_JUMP_IF_FALSE')
    body=bytearray(f.__code__.co_code)
    if defect=='target_cache':
        target=next(i.offset+2 for i in instructions if i.opname=='BINARY_OP' and i.offset>branch.offset+4)
        body[branch.offset+1]=(target-branch.offset-4)//2
    elif defect=='target_outside':body[branch.offset+1]=255
    elif defect=='stack_join':
        target=next(i.offset for i in instructions if i.opname=='RETURN_VALUE')
        body[branch.offset+1]=(target-branch.offset-4)//2
    else:body=body[:branch.offset+2]
    with pytest.raises(Unsupported):classify(types.FunctionType(f.__code__.replace(co_code=bytes(body)),{}))


@pytest.mark.parametrize('count',[1,16,64,256])
def test_complete_large_forward_plans_count_every_instruction(count):
    import dis
    from recompyler.copy_patch_tier import classify
    namespace={}
    text='def f(a,b):\n'+''.join(f' if a<{i}:return b\n' for i in range(count))+' return a\n'
    exec(text,namespace);function=namespace['f'];plan=classify(function)
    assert plan.bytecodes==len(list(dis.get_instructions(function)))
    assert len([step for step in plan.operations if step.target is not None])==count
    assert len({step.label for step in plan.operations if step.label is not None})==plan.bytecodes-1


@pytest.mark.slow
def test_large_forward_body_links_all_targets_in_one_patch_pass():
    child(r''' 
        from recompyler.copy_patch_tier import compile_function
        namespace={}
        exec('def f(a,b):\n'+''.join(f' if a<{i}:return b\n' for i in range(256))+' return a\n',namespace)
        function=namespace['f'];body=compile_function(function,counted=True);marker=object()
        with body.install(function):
            for number in (-10,0,100,254):assert function(number,marker) is marker
            for number in (255,256,1000):assert function(number,marker)==number
        assert body.native_calls==7
        assert body.executable.image.operations==len(body.plan.operations)
    ''')
