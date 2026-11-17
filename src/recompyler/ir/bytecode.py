"""CPython 3.14.4 bytecode facts independent of mutable dis/opcode tables.

Numeric names/cache spans are pinned from CPython's Include/opcode_ids.h
and Include/internal/pycore_opcode_metadata.h. Decode only actual code-owned
bytes/tuples; never call repr on an application constant. This is offline
compiler machinery, not a per-call check or a second execution backend.
"""
from collections import namedtuple
from types import CodeType, FunctionType
import sys
from _opcode import stack_effect
from .semantics import UnsupportedBytecode

_NAMES = (
    'CACHE', 'BINARY_SLICE', 'BUILD_TEMPLATE', 'BINARY_OP_INPLACE_ADD_UNICODE', 'CALL_FUNCTION_EX', 'CHECK_EG_MATCH', 'CHECK_EXC_MATCH', 'CLEANUP_THROW',
    'DELETE_SUBSCR', 'END_FOR', 'END_SEND', 'EXIT_INIT_CHECK', 'FORMAT_SIMPLE', 'FORMAT_WITH_SPEC', 'GET_AITER', 'GET_ANEXT',
    'GET_ITER', 'RESERVED', 'GET_LEN', 'GET_YIELD_FROM_ITER', 'INTERPRETER_EXIT', 'LOAD_BUILD_CLASS', 'LOAD_LOCALS', 'MAKE_FUNCTION',
    'MATCH_KEYS', 'MATCH_MAPPING', 'MATCH_SEQUENCE', 'NOP', 'NOT_TAKEN', 'POP_EXCEPT', 'POP_ITER', 'POP_TOP',
    'PUSH_EXC_INFO', 'PUSH_NULL', 'RETURN_GENERATOR', 'RETURN_VALUE', 'SETUP_ANNOTATIONS', 'STORE_SLICE', 'STORE_SUBSCR', 'TO_BOOL',
    'UNARY_INVERT', 'UNARY_NEGATIVE', 'UNARY_NOT', 'WITH_EXCEPT_START', 'BINARY_OP', 'BUILD_INTERPOLATION', 'BUILD_LIST', 'BUILD_MAP',
    'BUILD_SET', 'BUILD_SLICE', 'BUILD_STRING', 'BUILD_TUPLE', 'CALL', 'CALL_INTRINSIC_1', 'CALL_INTRINSIC_2', 'CALL_KW',
    'COMPARE_OP', 'CONTAINS_OP', 'CONVERT_VALUE', 'COPY', 'COPY_FREE_VARS', 'DELETE_ATTR', 'DELETE_DEREF', 'DELETE_FAST',
    'DELETE_GLOBAL', 'DELETE_NAME', 'DICT_MERGE', 'DICT_UPDATE', 'END_ASYNC_FOR', 'EXTENDED_ARG', 'FOR_ITER', 'GET_AWAITABLE',
    'IMPORT_FROM', 'IMPORT_NAME', 'IS_OP', 'JUMP_BACKWARD', 'JUMP_BACKWARD_NO_INTERRUPT', 'JUMP_FORWARD', 'LIST_APPEND', 'LIST_EXTEND',
    'LOAD_ATTR', 'LOAD_COMMON_CONSTANT', 'LOAD_CONST', 'LOAD_DEREF', 'LOAD_FAST', 'LOAD_FAST_AND_CLEAR', 'LOAD_FAST_BORROW', 'LOAD_FAST_BORROW_LOAD_FAST_BORROW',
    'LOAD_FAST_CHECK', 'LOAD_FAST_LOAD_FAST', 'LOAD_FROM_DICT_OR_DEREF', 'LOAD_FROM_DICT_OR_GLOBALS', 'LOAD_GLOBAL', 'LOAD_NAME', 'LOAD_SMALL_INT', 'LOAD_SPECIAL',
    'LOAD_SUPER_ATTR', 'MAKE_CELL', 'MAP_ADD', 'MATCH_CLASS', 'POP_JUMP_IF_FALSE', 'POP_JUMP_IF_NONE', 'POP_JUMP_IF_NOT_NONE', 'POP_JUMP_IF_TRUE',
    'RAISE_VARARGS', 'RERAISE', 'SEND', 'SET_ADD', 'SET_FUNCTION_ATTRIBUTE', 'SET_UPDATE', 'STORE_ATTR', 'STORE_DEREF',
    'STORE_FAST', 'STORE_FAST_LOAD_FAST', 'STORE_FAST_STORE_FAST', 'STORE_GLOBAL', 'STORE_NAME', 'SWAP', 'UNPACK_EX', 'UNPACK_SEQUENCE',
    'YIELD_VALUE', None, None, None, None, None, None, None,
    'RESUME', 'BINARY_OP_ADD_FLOAT', 'BINARY_OP_ADD_INT', 'BINARY_OP_ADD_UNICODE', 'BINARY_OP_EXTEND', 'BINARY_OP_MULTIPLY_FLOAT', 'BINARY_OP_MULTIPLY_INT', 'BINARY_OP_SUBSCR_DICT',
    'BINARY_OP_SUBSCR_GETITEM', 'BINARY_OP_SUBSCR_LIST_INT', 'BINARY_OP_SUBSCR_LIST_SLICE', 'BINARY_OP_SUBSCR_STR_INT', 'BINARY_OP_SUBSCR_TUPLE_INT', 'BINARY_OP_SUBTRACT_FLOAT', 'BINARY_OP_SUBTRACT_INT', 'CALL_ALLOC_AND_ENTER_INIT',
    'CALL_BOUND_METHOD_EXACT_ARGS', 'CALL_BOUND_METHOD_GENERAL', 'CALL_BUILTIN_CLASS', 'CALL_BUILTIN_FAST', 'CALL_BUILTIN_FAST_WITH_KEYWORDS', 'CALL_BUILTIN_O', 'CALL_ISINSTANCE', 'CALL_KW_BOUND_METHOD',
    'CALL_KW_NON_PY', 'CALL_KW_PY', 'CALL_LEN', 'CALL_LIST_APPEND', 'CALL_METHOD_DESCRIPTOR_FAST', 'CALL_METHOD_DESCRIPTOR_FAST_WITH_KEYWORDS', 'CALL_METHOD_DESCRIPTOR_NOARGS', 'CALL_METHOD_DESCRIPTOR_O',
    'CALL_NON_PY_GENERAL', 'CALL_PY_EXACT_ARGS', 'CALL_PY_GENERAL', 'CALL_STR_1', 'CALL_TUPLE_1', 'CALL_TYPE_1', 'COMPARE_OP_FLOAT', 'COMPARE_OP_INT',
    'COMPARE_OP_STR', 'CONTAINS_OP_DICT', 'CONTAINS_OP_SET', 'FOR_ITER_GEN', 'FOR_ITER_LIST', 'FOR_ITER_RANGE', 'FOR_ITER_TUPLE', 'JUMP_BACKWARD_JIT',
    'JUMP_BACKWARD_NO_JIT', 'LOAD_ATTR_CLASS', 'LOAD_ATTR_CLASS_WITH_METACLASS_CHECK', 'LOAD_ATTR_GETATTRIBUTE_OVERRIDDEN', 'LOAD_ATTR_INSTANCE_VALUE', 'LOAD_ATTR_METHOD_LAZY_DICT', 'LOAD_ATTR_METHOD_NO_DICT', 'LOAD_ATTR_METHOD_WITH_VALUES',
    'LOAD_ATTR_MODULE', 'LOAD_ATTR_NONDESCRIPTOR_NO_DICT', 'LOAD_ATTR_NONDESCRIPTOR_WITH_VALUES', 'LOAD_ATTR_PROPERTY', 'LOAD_ATTR_SLOT', 'LOAD_ATTR_WITH_HINT', 'LOAD_CONST_IMMORTAL', 'LOAD_CONST_MORTAL',
    'LOAD_GLOBAL_BUILTIN', 'LOAD_GLOBAL_MODULE', 'LOAD_SUPER_ATTR_ATTR', 'LOAD_SUPER_ATTR_METHOD', 'RESUME_CHECK', 'SEND_GEN', 'STORE_ATTR_INSTANCE_VALUE', 'STORE_ATTR_SLOT',
    'STORE_ATTR_WITH_HINT', 'STORE_SUBSCR_DICT', 'STORE_SUBSCR_LIST_INT', 'TO_BOOL_ALWAYS_TRUE', 'TO_BOOL_BOOL', 'TO_BOOL_INT', 'TO_BOOL_LIST', 'TO_BOOL_NONE',
    'TO_BOOL_STR', 'UNPACK_SEQUENCE_LIST', 'UNPACK_SEQUENCE_TUPLE', 'UNPACK_SEQUENCE_TWO_TUPLE', None, None, None, None,
    None, None, None, None, None, None, None, None,
    None, None, None, None, None, None, None, None,
    None, None, 'INSTRUMENTED_END_FOR', 'INSTRUMENTED_POP_ITER', 'INSTRUMENTED_END_SEND', 'INSTRUMENTED_FOR_ITER', 'INSTRUMENTED_INSTRUCTION', 'INSTRUMENTED_JUMP_FORWARD',
    'INSTRUMENTED_NOT_TAKEN', 'INSTRUMENTED_POP_JUMP_IF_TRUE', 'INSTRUMENTED_POP_JUMP_IF_FALSE', 'INSTRUMENTED_POP_JUMP_IF_NONE', 'INSTRUMENTED_POP_JUMP_IF_NOT_NONE', 'INSTRUMENTED_RESUME', 'INSTRUMENTED_RETURN_VALUE', 'INSTRUMENTED_YIELD_VALUE',
    'INSTRUMENTED_END_ASYNC_FOR', 'INSTRUMENTED_LOAD_SUPER_ATTR', 'INSTRUMENTED_CALL', 'INSTRUMENTED_CALL_KW', 'INSTRUMENTED_CALL_FUNCTION_EX', 'INSTRUMENTED_JUMP_BACKWARD', 'INSTRUMENTED_LINE', 'ENTER_EXECUTOR',
)
_CACHES = {'TO_BOOL': 3, 'STORE_SUBSCR': 1, 'SEND': 1, 'UNPACK_SEQUENCE': 1, 'STORE_ATTR': 4, 'LOAD_GLOBAL': 4, 'LOAD_SUPER_ATTR': 1, 'LOAD_ATTR': 9, 'COMPARE_OP': 1, 'CONTAINS_OP': 1, 'JUMP_BACKWARD': 1, 'POP_JUMP_IF_TRUE': 1, 'POP_JUMP_IF_FALSE': 1, 'POP_JUMP_IF_NONE': 1, 'POP_JUMP_IF_NOT_NONE': 1, 'FOR_ITER': 1, 'CALL': 3, 'CALL_KW': 3, 'BINARY_OP': 5}
_NAME_ARGS = frozenset(('DELETE_ATTR','DELETE_GLOBAL','DELETE_NAME','IMPORT_FROM',
    'IMPORT_NAME','LOAD_ATTR','LOAD_FROM_DICT_OR_GLOBALS','LOAD_GLOBAL','LOAD_NAME',
    'LOAD_SUPER_ATTR','STORE_ATTR','STORE_GLOBAL','STORE_NAME'))
_LOCAL_ARGS = frozenset(('DELETE_FAST','LOAD_DEREF','LOAD_FAST','LOAD_FAST_AND_CLEAR',
    'LOAD_FAST_BORROW','LOAD_FAST_CHECK','STORE_FAST','DELETE_DEREF',
    'LOAD_FROM_DICT_OR_DEREF','MAKE_CELL','STORE_DEREF'))
_PAIR_ARGS = frozenset(('LOAD_FAST_LOAD_FAST','LOAD_FAST_BORROW_LOAD_FAST_BORROW',
    'STORE_FAST_LOAD_FAST','STORE_FAST_STORE_FAST'))
_JUMPS = frozenset(('END_ASYNC_FOR','FOR_ITER','JUMP_BACKWARD','JUMP_BACKWARD_NO_INTERRUPT',
    'JUMP_FORWARD','POP_JUMP_IF_FALSE','POP_JUMP_IF_NONE','POP_JUMP_IF_NOT_NONE',
    'POP_JUMP_IF_TRUE','SEND'))
hasjump = frozenset(i for i,name in enumerate(_NAMES) if name in _JUMPS)
Positions = namedtuple('Positions','lineno end_lineno col_offset end_col_offset')
Instruction = namedtuple('Instruction',
    'opname opcode arg argval offset start_offset jump_target positions cache_info')
ExceptionEntry = namedtuple('ExceptionEntry','start end target depth lasti')


def _code(value):
    if sys.implementation.name!='cpython' or sys.version_info[:3]!=(3,14,4):
        raise UnsupportedBytecode('IR bytecode ABI requires CPython 3.14.4')
    if type(value) is FunctionType:value=value.__code__
    if type(value) is not CodeType:raise TypeError('original code required')
    return value


def get_instructions(value, *, adaptive=False):
    code=_code(value)
    original=code.co_code
    active=code._co_code_adaptive if adaptive else original
    positions=tuple(code.co_positions())
    offset=0;extended=0;start=0
    while offset<len(original):
        opcode=original[offset]
        if opcode>128 or _NAMES[opcode] is None or opcode==0 or offset+1>=len(original):
            raise UnsupportedBytecode('invalid original opcode at '+str(offset))
        name=_NAMES[opcode];arg=(extended|original[offset+1]) if opcode>=44 else None
        count=_CACHES.get(name,0);end=offset+2+2*count
        if end>len(original):raise UnsupportedBytecode('truncated inline cache')
        target=None;argval=arg
        try:
            if name=='LOAD_CONST':argval=code.co_consts[arg]
            elif name in _NAME_ARGS:
                shift=2 if name=='LOAD_SUPER_ATTR' else 1 if name in ('LOAD_ATTR','LOAD_GLOBAL') else 0
                argval=code.co_names[arg>>shift]
            elif name in _LOCAL_ARGS:argval=code._varname_from_oparg(arg)
            elif name in _PAIR_ARGS:argval=(code._varname_from_oparg(arg>>4),code._varname_from_oparg(arg&15))
            elif name in _JUMPS:
                target=end+(-arg if 'BACKWARD' in name or name=='END_ASYNC_FOR' else arg)*2;argval=target
            elif name=='COMPARE_OP':argval=('<','<=','==','!=','>','>=')[arg>>5]
        except (IndexError,ValueError) as error:
            raise UnsupportedBytecode('invalid opcode argument at '+str(offset)) from error
        cache=None
        if adaptive:
            adaptive_opcode=active[offset]
            adaptive_name=_NAMES[adaptive_opcode]
            # Adaptive spellings select guarded feedback only; arguments and
            # boundaries always come from the original code's pinned ABI.
            if adaptive_name is not None:opcode=adaptive_opcode;name=adaptive_name
            if count:
                if _NAMES[original[offset]]=='LOAD_ATTR':
                    cache=[('counter',1,active[offset+2:offset+4]),
                           ('version',2,active[offset+4:offset+8]),
                           ('keys_version',2,active[offset+8:offset+12]),
                           ('descr',4,active[offset+12:end])]
                else:cache=[('cache',count,active[offset+2:end])]
        position=Positions(*positions[offset//2]) if offset//2<len(positions) else Positions(None,None,None,None)
        yield Instruction(name,opcode,arg,argval,offset,start,target,position,cache)
        if original[offset]==69:extended=arg<<8
        else:extended=0;start=end
        offset=end
    if extended:raise UnsupportedBytecode('unterminated extended argument')


def exception_entries(value):
    data=iter(_code(value).co_exceptiontable)
    def number(first=None):
        part=next(data) if first is None else first
        result=part&63
        while part&64:part=next(data);result=(result<<6)|(part&63)
        return result
    while True:
        first=next(data,None)
        if first is None:return
        try:
            start=number(first)*2;end=start+number()*2;target=number()*2;flags=number()
        except StopIteration as error:raise UnsupportedBytecode('truncated exception table') from error
        yield ExceptionEntry(start,end,target,flags>>1,bool(flags&1))


class Bytecode:
    def __init__(self,value):self.exception_entries=tuple(exception_entries(value))
