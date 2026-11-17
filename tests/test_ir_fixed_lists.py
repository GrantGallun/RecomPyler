"""Fixed matrix representation proofs; explicit raw backend only."""
import ast
import re
import struct
import pytest
from test_ir_heap_buffers import invoke


def program(fn):
    from recompyler import heap
    class SourceOnly(dict):
        def __bool__(self):return True
        def get(self,*args):return True
    result=heap._Program(fn);result.compile(SourceOnly());return result


def bits(rows):return [[struct.pack('=d',value) for value in row] for row in rows]


def plain_matrix():
    rows=[[i*0.25, -0.0, 1.0] for i in range(4)]
    for step in range(3):
        for i,a in enumerate(rows):
            for b in rows[i+1:]:
                a[-1] += b[0]
                b[1] -= a[0]*0.125
    return rows


def clipped_matrix():
    rows=[[i*0.25, -0.0] for i in range(5)]
    for a in rows[-99:99]:
        for b in rows[-3:-1]:
            a[1] += b[0]
    return rows


def negative_matrix_index():
    rows=[[i*0.25, -0.0] for i in range(3)]
    rows[-1][-2] += rows[0][0]+0.5
    return rows


def empty_matrix_slice():
    rows=[[i*0.25, -0.0] for i in range(3)]
    for b in rows[2:0]:
        b[0] += 1.0
    return rows


@pytest.mark.parametrize('fn',[plain_matrix,clipped_matrix,negative_matrix_index,empty_matrix_slice])
def test_fixed_matrix_preserves_exact_values_types_and_avoids_heap_helpers(fn):
    from recompyler import _rploader
    from recompyler.ir.heap_buffers import lower_heap_program
    kernel=lower_heap_program(program(fn))
    assert kernel.representation=='fixed-float-matrix-v1'
    assert kernel.function_count==1
    assert 'list_slice' not in str(kernel.module) and 'list_room' not in str(kernel.module)
    handle,F,I,top,st=invoke(kernel,4096)
    assert st[0]==0
    result=_rploader.materialize_heap(F,I,handle,('list',('list','f')))
    assert bits(result)==bits(fn())
    assert all(type(row) is list and all(type(v) is float for v in row) for row in result)
    assert top[0]==3+len(result)+sum(3+len(row) for row in result)
    assert invoke(kernel,8)[-1][0]==2


def resize_matrix():
    rows=[[i*0.25,0.0] for i in range(3)]
    for a in rows:
        rows.append([1.0,2.0])
        break
    return rows


def replace_row():
    rows=[[i*0.25,0.0] for i in range(3)]
    rows[0]=[4.0,5.0]
    return rows


def escaped_row_alias():
    rows=[[i*0.25,0.0] for i in range(3)]
    a=rows[0]
    a[0]+=1.0
    return rows


@pytest.mark.parametrize('fn',[resize_matrix,replace_row,escaped_row_alias])
def test_unproved_matrix_mutations_and_alias_bindings_use_checked_heap(fn):
    from recompyler.ir.heap_buffers import lower_heap_program
    kernel=lower_heap_program(program(fn))
    assert kernel.representation=='checked-heap-v1'


def bad_column():
    rows=[[i*0.25,0.0] for i in range(3)]
    for a in rows:
        a[2]+=1.0
    return rows


def test_fixed_matrix_retains_invalid_index_exit():
    from recompyler.ir.heap_buffers import lower_heap_program
    kernel=lower_heap_program(program(bad_column))
    assert kernel.representation=='fixed-float-matrix-v1'
    handle,F,I,top,st=invoke(kernel)
    assert handle==-1 and st[0]==1
    assert 'raw.boolean.next' in str(kernel.module)
    with pytest.raises(IndexError):bad_column()


def loop_indexed_matrix():
    rows=[[i*0.25,-0.0,0.5] for i in range(4)]
    for i,a in enumerate(rows):
        for j in range(3):
            a[-(j+1)] += rows[i][j]
        for j in range(-1,2):
            a[j] *= 0.125
    return rows


def test_fixed_matrix_checks_physical_capacity_once_for_loop_accesses():
    from recompyler import _rploader
    from recompyler.ir.heap_buffers import lower_heap_program
    kernel=lower_heap_program(program(loop_indexed_matrix))
    assert kernel.representation=='fixed-float-matrix-v1'
    ir = str(kernel.module)
    assert not re.search(r'extractvalue \{double\*, i64\} [^\n]+, 1', ir)
    assert len(re.findall(r'extractvalue \{i64\*, i64\} [^\n]+, 1', ir)) == 1  # top, not I
    assert len(re.findall(r'^matrix\.arena\.ready:', ir, re.M)) == 1
    assert 'raw.boolean.next' in ir  # Python's per-row/per-column bounds still apply.
    capacity = 3 + 4 + 4 * (3 + 3)
    handle,F,I,top,st=invoke(kernel,capacity)
    assert st[0]==0
    assert bits(_rploader.materialize_heap(F,I,handle,('list',('list','f'))))==bits(loop_indexed_matrix())
    handle,F,I,top,st=invoke(kernel,capacity-1)
    assert handle==-1 and st[0]==2 and list(I)==[0]*len(I)
    handle,F,I,top,st=invoke(kernel,capacity,separate_index_buffer=True)
    assert handle==-1 and st[0]==0 and not any(F) and not any(I)


def test_nbody_uses_fixed_matrix_shape_without_names_or_helper_calls():
    from bench.libs.programs import manifest
    from recompyler.ir.heap_buffers import lower_heap_program
    kernel=lower_heap_program(program(manifest('train')['nbody'].prepare()))
    assert kernel.representation=='fixed-float-matrix-v1' and kernel.function_count==1
    assert kernel.result_schema_code=='LLf'


def test_empty_range_retains_prior_index_bounds_for_overflow_proof():
    from types import SimpleNamespace
    from recompyler.ir.fixed_lists import lower_fixed_float_matrix
    from recompyler.ir.heap_buffers import UnsupportedBufferKernel
    source='''
def run():
    rows=[[j*0.25,0.0] for j in range(3)]
    i=9223372036854775807
    for i in range(0):
        rows[0][0] += 0.0
    rows[0][0] += i+1
    return rows
'''
    with pytest.raises(UnsupportedBufferKernel):
        lower_fixed_float_matrix(SimpleNamespace(entry=SimpleNamespace(node=ast.parse(source).body[0])))


def test_matrix_float_results_follow_all_hardware_rounding_modes():
    import ctypes
    from recompyler import _rploader
    from recompyler.ir.heap_buffers import lower_heap_program
    mode=ctypes.CDLL('ucrtbase')._controlfp_s
    mode.argtypes=[ctypes.POINTER(ctypes.c_uint),ctypes.c_uint,ctypes.c_uint];mode.restype=ctypes.c_int
    old=ctypes.c_uint();current=ctypes.c_uint();assert mode(ctypes.byref(old),0,0)==0
    try:
        for fn in (plain_matrix,clipped_matrix):
            kernel=lower_heap_program(program(fn))
            for rounding in (0,0x100,0x200,0x300):
                def before_call():assert mode(ctypes.byref(current),rounding,0x300)==0
                handle,F,I,top,st=invoke(kernel,before_call=before_call)
                assert st[0]==0
                result=_rploader.materialize_heap(F,I,handle,('list',('list','f')))
                assert bits(result)==bits(fn())
                assert mode(ctypes.byref(current),old.value,0x300)==0
    finally:assert mode(ctypes.byref(current),old.value,0x300)==0

def test_nbody_native_body_has_no_helper_calls_or_fused_arithmetic():
    import re
    from bench.libs.programs import manifest
    from llvmlite import binding
    from recompyler.ir.heap_buffers import lower_heap_program
    from recompyler.ir.llvm_semantics import optimize_module
    kernel=lower_heap_program(program(manifest('train')['nbody'].prepare()))
    binding.initialize_native_target();binding.initialize_native_asmprinter()
    machine=binding.Target.from_default_triple().create_target_machine(opt=3)
    native=binding.parse_assembly(str(kernel.module));native.triple=binding.get_process_triple();native.data_layout=str(machine.target_data);optimize_module(native,machine)
    assembly=machine.emit_assembly(native)
    names=[function.name for function in native.functions if not function.is_declaration and function.name!=kernel.symbol]
    assert len(names)==1
    body=re.split(r'(?m)^\s*(?:\.Lfunc_end|\.seh_endproc)',assembly.split(names[0]+':',1)[1],maxsplit=1)[0]
    # The public ABI wrapper may call the private native body. No helper/runtime
    # call is allowed anywhere in that body, including cold branches.
    assert not re.search(r'^\s*call\w*\s',body,re.M)
    from bench.libs.instruction_account import analyze_assembly,check_budget
    account=analyze_assembly(assembly,names[0])
    assert any(row['inner'] and row['totals']['fp_div'] for row in account['loops'])
    assert check_budget(account,max_loop_calls=0,max_inner_instructions=34)['passed'],account
    assert not re.search(r'^\s*\w*(?:fmadd|fmsub|fnmadd)\w*\b',assembly,re.M)
    assert not re.search(r'^\s*i?div[qwl]?\b',assembly,re.M)


def overflow_matrix():
    rows=[[1e308+i*0.0,0.0] for i in range(2)]
    for a in rows:
        a[0] *= 1e308
    return rows


def zero_divisor_matrix():
    rows=[[i*0.25,0.0] for i in range(2)]
    for a in rows:
        a[0] /= a[1]
    return rows


def subnormal_divisor_matrix():
    rows=[[i*0.25,5e-324] for i in range(2)]
    for a in rows:
        a[0] /= a[1]
    return rows


@pytest.mark.parametrize('fn',[overflow_matrix,zero_divisor_matrix,subnormal_divisor_matrix])
def test_exceptional_float_domains_keep_runtime_checks(fn):
    from recompyler.ir.heap_buffers import lower_heap_program
    kernel=lower_heap_program(program(fn))
    assert kernel.representation=='fixed-float-matrix-v1'
    assert kernel.float_domain_proved is False
    assert 'numeric.float.finite' in str(kernel.module)


def test_nbody_float_domain_is_proved_before_redundant_guards_are_removed():
    from bench.libs.programs import manifest
    from recompyler.ir.heap_buffers import lower_heap_program
    kernel=lower_heap_program(program(manifest('train')['nbody'].prepare()))
    assert kernel.float_domain_proved is True
    assert 'numeric.float.finite' not in str(kernel.module)
    assert 'llvm.experimental.constrained.fdiv.f64' in str(kernel.module)
    assert 'fast ' not in str(kernel.module)


def test_proved_nbody_matches_results_and_fp_flags_in_all_modes():
    import ctypes
    from bench.libs.programs import manifest
    from recompyler import _rploader
    from recompyler.ir.heap_buffers import lower_heap_program
    fn=manifest('train')['nbody'].prepare();kernel=lower_heap_program(program(fn))
    assert kernel.float_domain_proved
    runtime=ctypes.CDLL('ucrtbase');mode=runtime._controlfp_s
    mode.argtypes=[ctypes.POINTER(ctypes.c_uint),ctypes.c_uint,ctypes.c_uint];mode.restype=ctypes.c_int
    clear=runtime._clearfp;status=runtime._statusfp;clear.restype=status.restype=ctypes.c_uint
    old=ctypes.c_uint();current=ctypes.c_uint();mask=0x03000300
    assert mode(ctypes.byref(old),0,0)==0
    try:
        for rounding in (0,0x100,0x200,0x300):
            for denormal in (0,0x01000000,0x02000000,0x03000000):
                setting=rounding|denormal
                def before_call():
                    assert mode(ctypes.byref(current),setting,mask)==0
                    clear()
                handle,F,I,top,st=invoke(kernel,4096,before_call=before_call)
                actual_flags=status();assert st[0]==0
                actual=_rploader.materialize_heap(F,I,handle,('list',('list','f')))
                clear();expected=fn();expected_flags=status()
                assert actual_flags==expected_flags,(setting,actual_flags,expected_flags)
                assert bits(actual)==bits(expected),setting
                assert mode(ctypes.byref(current),old.value,mask)==0
    finally:
        assert mode(ctypes.byref(current),old.value,mask)==0
        clear()


def test_float_proof_is_bounded_and_does_not_reuse_stale_source_domains():
    from types import SimpleNamespace
    from recompyler.ir.fixed_lists import lower_fixed_float_matrix
    source='''
def run():
    rows=[[i*0.25,0.0] for i in range(2)]
    for step in range(2):
        for a in rows:
            a[0] += 1.0
    return rows
'''
    node=ast.parse(source).body[0];p=SimpleNamespace(entry=SimpleNamespace(node=node))
    first=lower_fixed_float_matrix(p);assert first.float_domain_proved
    node.body[1].iter.args[0].value=1000000000000
    other=lower_fixed_float_matrix(p)
    assert not other.float_domain_proved and other.source_digest!=first.source_digest


def test_dyadic_proof_encloses_hardware_results_in_all_modes():
    import ctypes,operator
    from fractions import Fraction
    from recompyler.ir.fixed_float_domain import _Interval,_operation,_Unproved,_Q
    runtime=ctypes.CDLL('ucrtbase');mode=runtime._controlfp_s
    mode.argtypes=[ctypes.POINTER(ctypes.c_uint),ctypes.c_uint,ctypes.c_uint];mode.restype=ctypes.c_int
    old=ctypes.c_uint();current=ctypes.c_uint();mask=0x03000300
    assert mode(ctypes.byref(old),0,0)==0
    pairs=[(0.1,0.2),(-3.5,0.125),(5e-324,0.5),(-5e-324,-0.25),(2.0**-1000,2.0**-100),
           (2.0**500,2.0**400),(1.0,-1.0),(2.0**900,2.0**-900)]
    operations=[(ast.Add(),operator.add),(ast.Sub(),operator.sub),(ast.Mult(),operator.mul),(ast.Div(),operator.truediv)]
    accepted=0
    try:
        for a,b in pairs:
            intervals=[]
            for value in (a,b):
                exact=Fraction.from_float(value)*_Q
                intervals.append(_Interval(exact.numerator//exact.denominator,-((-exact.numerator)//exact.denominator)))
            for op,calculate in operations:
                try:enclosure=_operation(op,*intervals)
                except _Unproved:continue
                accepted+=1
                for rounding in (0,0x100,0x200,0x300):
                    for denormal in (0,0x01000000,0x02000000,0x03000000):
                        assert mode(ctypes.byref(current),rounding|denormal,mask)==0
                        actual=calculate(a,b)
                        assert mode(ctypes.byref(current),old.value,mask)==0
                        exact=Fraction.from_float(actual)*_Q
                        assert enclosure.low<=exact<=enclosure.high,(op,a,b,rounding,denormal,actual,enclosure)
        assert accepted>=20
    finally:
        assert mode(ctypes.byref(current),old.value,mask)==0
        runtime._clearfp()


def source_folded_float_expression():
    rows=[[i*0.25,0.1+0.2] for i in range(2)]
    return rows


def test_source_constant_folding_requires_authoritative_bytecode_constants():
    from recompyler.ir.heap_buffers import lower_heap_program,UnsupportedBufferKernel
    # CPython has already folded 0.1+0.2 at definition time. Re-emitting it as
    # dynamic constrained arithmetic would change bits under other FP modes.
    with pytest.raises(UnsupportedBufferKernel,match='constant.fold'):
        lower_heap_program(program(source_folded_float_expression))
