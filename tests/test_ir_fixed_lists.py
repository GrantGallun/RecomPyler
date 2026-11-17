"""Fixed matrix representation proofs; explicit raw backend only."""
import ast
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
    with pytest.raises(IndexError):bad_column()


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
    native=binding.parse_assembly(str(kernel.module));optimize_module(native,machine)
    assembly=machine.emit_assembly(native)
    names=[function.name for function in native.functions if not function.is_declaration and function.name!=kernel.symbol]
    assert len(names)==1
    body=assembly.split(names[0]+':',1)[1].split('.Lfunc_end',1)[0]
    # The public ABI wrapper may call the private native body. No helper/runtime
    # call is allowed anywhere in that body, including cold branches.
    assert not re.search(r'^\s*call\w*\s',body,re.M)
    assert not re.search(r'^\s*\w*(?:fmadd|fmsub|fnmadd)\w*\b',assembly,re.M)
    assert not re.search(r'^\s*i?div[qwl]?\b',assembly,re.M)
