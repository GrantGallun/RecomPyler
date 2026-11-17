"""Own-IR raw heap kernels: no source installation or semantic admission."""
import ctypes
from pathlib import Path
import struct
import pytest
from llvmlite import binding

ROOT=Path(__file__).resolve().parents[1]


def lower(source, entry='run'):
    from recompyler.ir.heap_buffers import lower_buffer_kernel
    return lower_buffer_kernel(source, entry)


def invoke(kernel, slots=4096, *, before_call=None):
    from recompyler import _rploader
    binding.initialize_native_target();binding.initialize_native_asmprinter()
    machine=binding.Target.from_default_triple().create_target_machine(opt=3)
    from recompyler.ir.llvm_semantics import optimize_module
    native=binding.parse_assembly(str(kernel.module));optimize_module(native,machine)
    engine=binding.create_mcjit_compiler(binding.parse_assembly(''),machine)
    engine.add_module(native);engine.finalize_object()
    word=ctypes.c_int64;double=ctypes.c_double;byte=ctypes.c_uint8
    call=ctypes.PYFUNCTYPE(word,ctypes.POINTER(double),word,ctypes.POINTER(word),word,
                          ctypes.POINTER(word),word,ctypes.POINTER(byte),word)(engine.get_function_address(kernel.symbol))
    F,I,top,st=_rploader.heap_buffers(slots)
    arrays=[(kind*len(view)).from_buffer(view) for kind,view in [(double,F),(word,I),(word,top),(byte,st)]]
    if before_call is not None:before_call()
    result=call(*[part for pair in zip(arrays,map(len,(F,I,top,st))) for part in pair])
    return result,F,I,top,st


def test_raw_kernel_preserves_arena_alias_and_reachable_direct_calls():
    kernel=lower('''
def unused():
    raise RuntimeError('must not compile unused library functions')
def write(F, I, top, st, at):
    F[at] = (1.25 + 2.5) * -3.0
    return I[at]
def run(F, I, top, st):
    return write(F, I, top, st, 0)
''')
    result,F,I,top,st=invoke(kernel)
    assert struct.pack('=q',result)==struct.pack('=d',-11.25)
    assert F[0]==-11.25 and st[0]==0
    assert kernel.function_count==2
    assert 'unused' not in str(kernel.module)
    assert 'noalias' not in str(kernel.module)
    assert 'PyNumber' not in str(kernel.module)


def test_negative_index_is_normalized_and_out_of_bounds_sets_status_before_access():
    good=lower('''
def run(F, I, top, st):
    I[-1] = 27
    return I[len(I)-1]
''')
    assert invoke(good,8)[0]==27
    bad=lower('''
def run(F, I, top, st):
    I[len(I)] = 99
    return 7
''')
    result,F,I,top,st=invoke(bad,8)
    assert result==-1 and st[0]==1 and list(I)==[0]*8


def test_short_circuit_does_not_read_invalid_right_operand():
    kernel=lower('''
def run(F, I, top, st):
    if len(I) == 8 or I[len(I)] == 0:
        return 31
    return 32
''')
    result,F,I,top,st=invoke(kernel,8)
    assert result==31 and st[0]==0


@pytest.mark.parametrize('body',[
    'return unknown(F)', 'return F[0:2]', 'return (lambda: 0)()',
    'if I[0]:\n        x = 1\n    return x',
    'for i in range(0):\n        x = 1\n    return x',
    'F = I\n    return F[0]',
    'I[0] += 1\n    return 0',
    'x = 1\n    x = 1.0\n    return x',
    'return 9223372036854775808',
    'return np.uint64(-1) < 1',
])
def test_unproved_raw_source_declines(body):
    from recompyler.ir.heap_buffers import UnsupportedBufferKernel
    with pytest.raises(UnsupportedBufferKernel):
        lower('def run(F, I, top, st):\n    '+body+'\n')


@pytest.fixture(scope='module')
def nbody_kernel():
    from bench.libs.programs import manifest
    from recompyler import heap
    fn=manifest('train')['nbody'].prepare()
    class SourceOnly(dict):
        def __bool__(self):return True
        def get(self,*args):return True
    program=heap._Program(fn)
    program.compile(SourceOnly())
    assert program.ahead_of_time
    return fn,lower(program.source,program.entry.name)


def test_canonical_nbody_own_ir_exact_bits_and_arena_growth_exit(nbody_kernel):
    fn,kernel=nbody_kernel
    result,F,I,top,st=invoke(kernel,1<<18)
    assert st[0]==0 and result>=0
    actual=[]
    for index in range(I[result]):
        child=I[I[result+2]+index]
        start=I[child+2]
        actual.append([struct.pack('=d',v) for v in F[start:start+I[child]]])
    assert actual==[[struct.pack('=d',v) for v in row] for row in fn()]
    assert invoke(kernel,8)[-1][0]==2
    assert kernel.function_count==7

@pytest.fixture(scope='module')
def nbody_dll(nbody_kernel,tmp_path_factory):
    from recompyler.libraries.native_dll import build_native_dll
    _,kernel=nbody_kernel
    folder=tmp_path_factory.mktemp('own-ir-nbody')
    path=folder/'nbody.dll'
    report=build_native_dll({},path,buffer_kernels=(kernel,))
    assert report['entries']==0 and report['functions']=={}
    assert report['buffer_kernels'][kernel.symbol]['source_digest']==kernel.source_digest
    return path,kernel.symbol


def test_nbody_raw_dll_runs_fresh_with_only_native_loader_buffers(nbody_dll,nbody_kernel):
    import json,os,subprocess,sys,textwrap
    path,symbol=nbody_dll;fn,_=nbody_kernel
    expected=[[struct.pack('=d',v).hex() for v in row] for row in fn()]
    script=textwrap.dedent('''
        import ctypes,json,struct,sys
        sys.path.insert(0,sys.argv[1])
        forbidden={'numpy','numba','llvmlite','recompyler.heap','recompyler.lift','recompyler.ir'}
        class Block:
            def find_spec(self,name,path=None,target=None):
                assert name not in forbidden and name.split('.')[0] not in forbidden,name
        sys.meta_path.insert(0,Block())
        compiles=[]
        def audit(event,args):
            if event=='compile':compiles.append(str(args[1]))
        sys.addaudithook(audit)
        from recompyler import _rploader
        library=ctypes.PyDLL(sys.argv[2]);call=getattr(library,sys.argv[3])
        word=ctypes.c_int64;double=ctypes.c_double;byte=ctypes.c_uint8
        call.argtypes=[ctypes.POINTER(double),word,ctypes.POINTER(word),word,ctypes.POINTER(word),word,ctypes.POINTER(byte),word]
        call.restype=word
        expected=json.loads(sys.argv[4])
        complete=0
        for count in (8,1<<18,1<<18,1<<18):
            F,I,top,st=_rploader.heap_buffers(count)
            arrays=[(kind*len(view)).from_buffer(view) for kind,view in [(double,F),(word,I),(word,top),(byte,st)]]
            handle=call(*[part for pair in zip(arrays,map(len,(F,I,top,st))) for part in pair])
            if count==8:
                assert st[0]==2;continue
            assert st[0]==0 and handle>=0
            rows=_rploader.materialize_heap(F,I,handle,('list',('list','f')))
            assert type(rows) is list and all(type(row) is list for row in rows)
            assert all(type(value) is float for row in rows for value in row)
            actual=[[struct.pack('=d',v).hex() for v in row] for row in rows]
            assert actual==expected
            complete+=1
        assert not compiles,compiles
        assert not forbidden.intersection(sys.modules)
        print(json.dumps(dict(native_completions=complete,compile_calls=0,forbidden_imports=[])))
    ''')
    child=subprocess.run([sys.executable,'-I','-S','-c',script,str(ROOT/'src'),str(path),symbol,json.dumps(expected)],capture_output=True,text=True,timeout=30,creationflags=0x08004000 if os.name=='nt' else 0)
    assert child.returncode==0,child.stdout+child.stderr
    assert json.loads(child.stdout)==dict(native_completions=3,compile_calls=0,forbidden_imports=[])

@pytest.mark.parametrize('values', [(0.0,0.0),(-0.0,0.0),(5e-324,0.0),(float('nan'),0.0),(float('inf'),1.0)])
def test_raw_float_comparison_preserves_cpython_predicates(values):
    from recompyler.ir.numeric_ops import FloatOps
    from llvmlite import ir
    double=ir.DoubleType();word=ir.IntType(64)
    module=ir.Module();function=ir.Function(module,ir.FunctionType(word,[double,double]),'compare')
    builder=ir.IRBuilder(function.append_basic_block('entry'))
    provider=FloatOps();answer=ir.Constant(word,0)
    miss=function.append_basic_block('decline')
    operations=['==','!=','<','<=','>','>=']
    for index,op in enumerate(operations):
        value=provider.emit_unboxed_compare(builder,op,*function.args,miss)
        answer=builder.or_(answer,builder.shl(builder.zext(value,word),ir.Constant(word,index)))
    builder.ret(answer)
    builder.position_at_end(miss);builder.ret(ir.Constant(word,256))
    binding.initialize_native_target();binding.initialize_native_asmprinter()
    machine=binding.Target.from_default_triple().create_target_machine(opt=3)
    from recompyler.ir.llvm_semantics import optimize_module
    native=binding.parse_assembly(str(module));optimize_module(native,machine)
    engine=binding.create_mcjit_compiler(binding.parse_assembly(''),machine);engine.add_module(native);engine.finalize_object()
    call=ctypes.PYFUNCTYPE(ctypes.c_int64,ctypes.c_double,ctypes.c_double)(engine.get_function_address('compare'))
    a,b=values
    declined=any(0<abs(v)<2**-1022 for v in values)
    runtime=ctypes.CDLL('ucrtbase');clear=runtime._clearfp;status=runtime._statusfp
    clear.restype=status.restype=ctypes.c_uint
    try:
        clear()
        expected=sum(int(result)<<index for index,result in enumerate([a==b,a!=b,a<b,a<=b,a>b,a>=b]))
        wanted_flags=status()
        clear();actual=call(a,b);actual_flags=status()
        assert actual==(256 if declined else expected)
        if not declined:assert actual_flags==wanted_flags
    finally:clear()


def test_inexact_raw_integer_to_double_declines_instead_of_changing_rounding():
    kernel=lower('''
def run(F, I, top, st):
    F[0] = float(9007199254740993)
    return 0
''')
    assert invoke(kernel)[-1][0]==1

@pytest.mark.parametrize('case',['constant_arithmetic','subnormal_compare'])
def test_raw_fp_result_matches_cpython_in_child_rounding_and_denormal_modes(case):
    import os,subprocess,sys,textwrap
    script=textwrap.dedent(r'''
        import ctypes,struct,sys
        from test_ir_heap_buffers import lower,invoke
        mode=ctypes.CDLL('ucrtbase')._controlfp_s
        mode.argtypes=[ctypes.POINTER(ctypes.c_uint),ctypes.c_uint,ctypes.c_uint];mode.restype=ctypes.c_int
        prior=ctypes.c_uint();current=ctypes.c_uint()
        assert mode(ctypes.byref(prior),0,0)==0
        if sys.argv[1]=='constant_arithmetic':
            source='def run(F,I,top,st):\\n    a=0.1\\n    b=0.2\\n    F[0]=((a+b)*1.0)/1.0\\n    return 0\\n'
            def expected(a,b):return ((a+b)*1.0)/1.0
            arguments=(0.1,0.2)
        else:
            source='def run(F,I,top,st):\\n    a=5e-324\\n    b=0.0\\n    return 1 if a==b else 0\\n'
            def expected(a,b):return int(a==b)
            arguments=(5e-324,0.0)
        kernel=lower(source.replace('\\n','\n'))
        try:
            for setting in (0,0x100,0x200,0x300,0x02000000,0x01000000,0x03000000):
                def before_call():assert mode(ctypes.byref(current),setting,0x03000300)==0
                handle,F,I,top,st=invoke(kernel,before_call=before_call)
                if sys.argv[1]=='subnormal_compare':
                    assert st[0]==1,(setting,st.tolist())
                    assert mode(ctypes.byref(current),prior.value,0x03000300)==0
                    continue
                assert st[0]==0,(setting,st.tolist())
                want=expected(*arguments)
                actual=F[0] if sys.argv[1]=='constant_arithmetic' else handle
                if sys.argv[1]=='constant_arithmetic':
                    actual,want=struct.pack('=d',actual),struct.pack('=d',want)
                assert actual==want,(sys.argv[1],setting,actual,want)
                assert mode(ctypes.byref(current),prior.value,0x03000300)==0
        finally:assert mode(ctypes.byref(current),prior.value,0x03000300)==0
        print('child-fenv-exact')
    ''')
    child=subprocess.run([sys.executable,'-P','-c',script,case],capture_output=True,text=True,timeout=45,creationflags=0x08004000 if os.name=='nt' else 0,
                         env=dict(os.environ,PYTHONPATH=os.pathsep.join(map(str,[ROOT/'src',ROOT/'tests',ROOT]))))
    assert child.returncode==0,child.stdout+child.stderr
    assert 'child-fenv-exact' in child.stdout

def test_raw_dll_rejects_invalid_buffer_headers_before_any_access(nbody_dll):
    from recompyler import _rploader
    path,symbol=nbody_dll
    library=ctypes.PyDLL(str(path));call=getattr(library,symbol)
    word=ctypes.c_int64;double=ctypes.c_double;byte=ctypes.c_uint8
    call.argtypes=[ctypes.POINTER(double),word,ctypes.POINTER(word),word,ctypes.POINTER(word),word,ctypes.POINTER(byte),word];call.restype=word
    F,I,top,st=_rploader.heap_buffers(8)
    buffers=[(kind*len(view)).from_buffer(view) for kind,view in [(double,F),(word,I),(word,top),(byte,st)]]
    arguments=[part for pair in zip(buffers,map(len,(F,I,top,st))) for part in pair]
    separate=(word*8)()
    for index,value in [(0,None),(2,None),(4,None),(6,None),(1,-1),(3,7),(5,3),(7,0),(2,separate)]:
        bad=list(arguments);bad[index]=value
        assert call(*bad)==-1
        assert list(I)==[0]*8 and list(top)==[0]*4 and st[0]==0


def test_own_ir_source_producer_never_imports_numpy_or_numba():
    import os,subprocess,sys,textwrap
    script=textwrap.dedent('''
        import sys
        class Block:
            def find_spec(self,name,path=None,target=None):
                assert name.split('.')[0] not in {'numpy','numba'},name
        sys.meta_path.insert(0,Block())
        from bench.libs.programs import manifest
        from recompyler import heap
        from recompyler.ir.heap_buffers import lower_buffer_kernel
        class SourceOnly(dict):
            def __bool__(self):return True
            def get(self,*args):return True
        program=heap._Program(manifest('train')['nbody'].prepare())
        program.compile(SourceOnly())
        result=lower_buffer_kernel(program.source,program.entry.name)
        assert result.function_count==7
        assert not {'numpy','numba'}.intersection(sys.modules)
        print('own-ir-no-numba')
    ''')
    child=subprocess.run([sys.executable,'-P','-c',script],capture_output=True,text=True,timeout=30,creationflags=0x08004000 if os.name=='nt' else 0,
                         env=dict(os.environ,PYTHONPATH=os.pathsep.join(map(str,[ROOT/'src',ROOT]))))
    assert child.returncode==0,child.stdout+child.stderr
    assert 'own-ir-no-numba' in child.stdout

@pytest.mark.parametrize('body',[
    'for i in range(np.uint64(-1)):\n        pass\n    return 4',
    'return (np.uint64(-1) or np.uint64(0)) < 1',
])
def test_unproved_unsigned_loop_and_boolean_representations_decline(body):
    from recompyler.ir.heap_buffers import UnsupportedBufferKernel
    with pytest.raises(UnsupportedBufferKernel):lower('def run(F,I,top,st):\n    '+body+'\n')


def test_raw_kernel_image_has_no_unproved_python_installation(nbody_dll,nbody_kernel):
    from recompyler import _rploader
    path,symbol=nbody_dll;fn,_=nbody_kernel
    assert _rploader.attach(fn,path,symbol) is None

@pytest.mark.parametrize('kernels',[[object()],(object(),)])
def test_native_image_requires_canonical_raw_kernel_records(tmp_path,kernels):
    from recompyler.libraries.native_dll import build_native_dll
    with pytest.raises(TypeError):build_native_dll({},tmp_path/'bad.dll',buffer_kernels=kernels)
    assert not (tmp_path/'bad.dll').exists()
