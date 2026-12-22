"""Zero-LLVM Tier-0 Copy-and-Patch bytecode-to-stencil compiler.

Compiles numeric, loop, branch, ASCII-string, 1D typed buffer/list, local array,
pure helper-inlined, and homogeneous object-list float-attribute Python functions
directly from CPython 3.14 bytecode into patched x86-64 stencil sequences in
<1.5 ms using only stdlib `opcode` and `struct` (ZERO llvmlite dependency).

Strict CPython 3.14 exactness:
- Transactional execution: writable buffers, lists, and object attributes run on
  shadow buffers and only commit on normal return. Any runtime bailout (int64
  overflow, div-by-zero, OOB index, non-finite math, eval_breaker, non-ASCII str,
  or unmatched arg type) returns Py_RP_DECLINE with zero observable side effects.
- IEEE-754 bit-identical floats (stencils compiled with -fma, NaN-exact branches).
"""
import math
import _struct as struct
import sys
from _weakref import ref

from ._instruction_stream import instructions, opcode

# Avoid importing types just to identify these four exact CPython types.
BuiltinFunctionType = type(len)
FunctionType = type(instructions)
CodeType = type(instructions.__code__)
MemberDescriptorType = type(CodeType.co_argcount)

# Must stay in sync with enum in src/recompyler/ir/_typed_stencils_gen.h
ST_CONST_I64 = 0
ST_CONST_F64 = 1
ST_MOV = 2
ST_I64_TO_F64 = 3
ST_I64_TO_F64_EXACT = 4
ST_IADD = 5
ST_ISUB = 6
ST_IMUL = 7
ST_IFLOORDIV = 8
ST_IMOD = 9
ST_IAND = 10
ST_IOR = 11
ST_IXOR = 12
ST_ILSHIFT = 13
ST_IRSHIFT = 14
ST_INEG = 15
ST_IABS = 16
ST_FADD = 17
ST_FSUB = 18
ST_FMUL = 19
ST_FDIV = 20
ST_FNEG = 21
ST_FABS = 22
ST_FSQRT = 23
ST_BR_ILT = 24
ST_BR_ILE = 25
ST_BR_IEQ = 26
ST_BR_INE = 27
ST_BR_IGT = 28
ST_BR_IGE = 29
ST_BR_FLT = 30
ST_BR_FLE = 31
ST_BR_FEQ = 32
ST_BR_FNE = 33
ST_BR_FGT = 34
ST_BR_FGE = 35
ST_JMP = 36
ST_POLL_BREAKER = 37
ST_RANGE_NEXT = 38
ST_STR_NEXT = 39
ST_SEQ_NEXT = 40
ST_ARR_LOAD = 41
ST_ARR_STORE = 42
ST_INIT_RANGE = 43
ST_INIT_FILL = 44
ST_OBJ_ELEM = 45
ST_FIELD_LOAD = 46
ST_FIELD_STORE = 47
ST_CALL_F64_1 = 48
ST_FSUM_ACC = 49
ST_FSUM_FIN = 50
ST_FMAX_ACC = 51
ST_FMIN_ACC = 52
ST_IMAX_ACC = 53
ST_IMIN_ACC = 54
ST_RET_I64 = 55
ST_RET_F64 = 56
ST_RET_NONE = 57
ST_RET_I64_PAIR = 58
ST_RET_BOOL = 59
ST_DEOPT = 60
ST_FISINT = 61
ST_FPOW_HALF = 62
ST_FPOW_SQ = 63
ST_ISQRT = 64
ST_RANGE_STEP_NEXT = 65
ST_SET_HAS_I64 = 66
ST_ISINSTANCE_EXACT = 67
ST_CALL_HELPER = 68
ST_PYOBJ_LEN16 = 69
ST_PYOBJ_SUBSCR_I64 = 70
ST_SET_OSR_ID = 71
ST_RET_PYOBJ = 72
ST_IMUL_ADD_MASK = 73
ST_IMUL_SUB_MASK = 74
ST_IADD_MASK = 75
ST_ISUB_MASK = 76
ST_IMUL_MASK = 77
ST_ILSHIFT_MASK = 78
ST_RET_ARG = 79
# Link-time operation only. Never assign it a hosted stencil table index.
ST_DIRECT_CALL = -1
ST_LOCAL_APPEND = -2
ST_LOCAL_RANGE = -3
ST_LOCAL_POP = -4
ST_LOCAL_CLEAR = -5
ST_LOCAL_REVERSE = -6
ST_LOCAL_INSERT = -7
ST_LOCAL_COPY = -8
ST_LOCAL_REVERSE_PREFIX = -9

# (producer, consumer, truncation) -> (native template, commutative consumer).
_MASKED_RULES = {
    (ST_IMUL, ST_IADD, ST_IAND): (ST_IMUL_ADD_MASK, True),
    (ST_IMUL, ST_ISUB, ST_IAND): (ST_IMUL_SUB_MASK, False),
}
_MASKED_BINARY = {ST_IADD: ST_IADD_MASK, ST_ISUB: ST_ISUB_MASK, ST_IMUL: ST_IMUL_MASK,
                  ST_ILSHIFT: ST_ILSHIFT_MASK}


def _other_operand(inst, result, commutative):
    if inst[1] == result and inst[2] != result:
        return inst[2]
    if commutative and inst[2] == result and inst[1] != result:
        return inst[1]
    return None


_PURE_UNARY = frozenset((ST_MOV, ST_I64_TO_F64, ST_I64_TO_F64_EXACT, ST_INEG, ST_IABS,
                         ST_FNEG, ST_FABS, ST_FSQRT))
_PURE_BINARY = frozenset((ST_IADD, ST_ISUB, ST_IMUL, ST_IFLOORDIV, ST_IMOD, ST_IAND, ST_IOR,
                          ST_IXOR, ST_ILSHIFT, ST_IRSHIFT, ST_FADD, ST_FSUB, ST_FMUL, ST_FDIV))


def _hoist_range_invariants(body, budget):
    """Move stable guarded reads and arithmetic out of simple counted loops."""
    if budget <= 0 or not any(row[0] == ST_RANGE_NEXT for row in body):
        return
    from ._stencil_graph import reads as inputs_of
    from ._element_graph import LoopGraph
    targets = {row[5] for row in body if row[5] >= 0}
    # Visit from the end so an insertion never shifts an unvisited header.
    for i in range(len(body) - 1, -1, -1):
        op, cur, stop, index, _, end = body[i]
        if (op != ST_RANGE_NEXT or not i + 4 <= end <= len(body)
                or body[end - 2][0] != ST_POLL_BREAKER
                or body[end - 1][0] != ST_JMP or body[end - 1][5] != i
                or any(j in targets for j in range(i + 1, end))):
            continue
        # All accepted instructions write exactly one slot. No intervening
        # store, helper, control transfer or other visible effect is allowed.
        rows = body[i + 1:end - 2]
        operations = []
        for row in rows:
            kind, a, b, d, _, _ = row
            reads = inputs_of(row)
            if reads is None or kind == ST_FIELD_LOAD:
                break
            operations.append((kind, reads, d))
        else:
            changing = (cur, index, stop) if any(d == stop for _, _, d in operations) else (cur, index)
            graph, _ = LoopGraph.from_slots(operations, changing=changing, preserve_slots=True)
            once, repeat = graph.phases()
            lifted = [rows[j] for j in once]
            if not any(row[0] != ST_MOV for row in lifted):
                continue
            # Skip all speculative work for an empty range (invalid index,
            # divide by zero, etc.). External entries still visit this guard.
            kept = [rows[j] for j in repeat]
            body[i:end - 2] = [[ST_BR_IGE, cur, stop, 0, 0, end], *lifted, body[i], *kept]
            for row in body:
                if row[5] > i:
                    row[5] += 1
            body[end][5] = i + 1 + len(lifted)
            budget -= 1
            if not budget:
                return
            targets = {row[5] for row in body if row[5] >= 0}


def _fuse_masked_arithmetic(body, nonnegative_constants):
    if not nonnegative_constants or not any(inst[0] == ST_IAND for inst in body):
        return body
    targets = {inst[5] for inst in body if inst[5] >= 0}
    rewritten = []
    old_to_new = [0] * (len(body) + 1)
    i = 0
    while i < len(body):
        first = body[i]
        old_to_new[i] = len(rewritten)
        if i + 2 < len(body) and i + 1 not in targets and i + 2 not in targets:
            second, last = body[i + 1], body[i + 2]
            rule = _MASKED_RULES.get((first[0], second[0], last[0]))
            dest = first[3]
            if rule is not None and dest == second[3] == last[3]:
                opcode, commutative = rule
                addend = _other_operand(second, dest, commutative)
                mask = _other_operand(last, dest, True)
                if addend is not None and mask in nonnegative_constants:
                    # Only the masked value survives. Low 64 bits of add, subtract
                    # and multiply agree with Python even on intermediate overflow.
                    rewritten.append([opcode, first[1], first[2], dest, (mask << 32) | addend, -1])
                    i += 3
                    continue
        if i + 1 < len(body) and i + 1 not in targets:
            last = body[i + 1]
            opcode = _MASKED_BINARY.get(first[0])
            if first[0] == ST_ILSHIFT and nonnegative_constants.get(first[2], 64) >= 64:
                opcode = None
            if opcode is not None and last[0] == ST_IAND and last[3] == first[3]:
                mask = _other_operand(last, first[3], True)
                if mask in nonnegative_constants:
                    rewritten.append([opcode, first[1], first[2], first[3], mask << 32, -1])
                    i += 2
                    continue
        rewritten.append(first)
        i += 1
    if len(rewritten) == len(body):
        return body
    old_to_new[len(body)] = len(rewritten)
    for inst in rewritten:
        if inst[5] >= 0:
            inst[5] = old_to_new[inst[5]]
    return rewritten


# Helper table IDs (sync with _typed_stencil_rt.h)
ST_HELPER_LIST_NEW = 0
ST_HELPER_DICT_NEW = 1
ST_HELPER_SET_NEW = 2
ST_HELPER_LIST_APPEND_I64 = 3
ST_HELPER_LIST_APPEND_F64 = 4
ST_HELPER_LIST_APPEND_OBJ = 5
ST_HELPER_SET_ADD_I64 = 6
ST_HELPER_SET_ADD_OBJ = 7
ST_HELPER_DICT_GET_OBJ_I64 = 8
ST_HELPER_DICT_GET_I64_I64 = 9
ST_HELPER_DICT_SET_OBJ_I64 = 10
ST_HELPER_DICT_SET_I64_I64 = 11
ST_HELPER_DICT_INC_OBJ = 12
ST_HELPER_DICT_HAS_OBJ = 13
ST_HELPER_DICT_HAS_I64 = 14
ST_HELPER_SELF_CALL_I64_1 = 15
ST_HELPER_SELF_CALL_I64_2 = 16
ST_HELPER_CALL_PY_OBJ_1 = 17
ST_HELPER_VOBJ_NEW = 18
ST_HELPER_VSTR_FROM_STR = 19
ST_HELPER_VSTR_FROM_BYTES = 20
ST_HELPER_VSTR_STRIP_STR = 21
ST_HELPER_VSTR_STRIP_BYTES = 22
ST_HELPER_VSTR_STARTSWITH = 23
ST_HELPER_VSTR_ENDSWITH = 24
ST_HELPER_VSTR_FIND = 25
ST_HELPER_VSTR_EQ = 26
ST_HELPER_TO_BOOL_PYOBJ = 27
ST_HELPER_DICT_GETITEM_I64 = 28
ST_HELPER_DICT_INC_I64 = 29
ST_HELPER_VSTR_LSTRIP_STR = 30
ST_HELPER_VSTR_LSTRIP_BYTES = 31
ST_HELPER_VSTR_RSTRIP_STR = 32
ST_HELPER_VSTR_RSTRIP_BYTES = 33
ST_HELPER_VSTR_COUNT = 34
ST_HELPER_VSTR_LOWER = 35
ST_HELPER_VSTR_UPPER = 36
ST_HELPER_VSTR_SPLIT_NEXT = 37
ST_HELPER_VSTR_WS_SPLIT_STR = 38
ST_HELPER_VSTR_WS_SPLIT_BYTES = 39
ST_HELPER_VSTR_UNPACK_CHECK = 40
ST_HELPER_VSTR_PARSE_INT_STR = 41
ST_HELPER_VSTR_PARSE_INT_BYTES = 42
ST_HELPER_VSTR_PARSE_FLOAT_STR = 43
ST_HELPER_VSTR_PARSE_FLOAT_BYTES = 44
ST_HELPER_DICT_GET_I64_F64 = 45
ST_HELPER_DICT_SET_I64_F64 = 46
ST_HELPER_DICT_INC_I64_F64 = 47
ST_HELPER_DICT_GETITEM_I64_F64 = 48
ST_HELPER_DICT_ITER_INIT = 49
ST_HELPER_DICT_NEXT_KEY_I64 = 50
ST_HELPER_DICT_NEXT_VAL_I64 = 51
ST_HELPER_DICT_NEXT_VAL_F64 = 52
ST_HELPER_DICT_NEXT_ITEM_I64 = 53
ST_HELPER_DICT_NEXT_ITEM_F64 = 54
ST_HELPER_SET_ITER_INIT = 55
ST_HELPER_SET_NEXT_I64 = 56
ST_HELPER_COMPLEX_DIV = 57
ST_HELPER_COMPLEX_ABS = 58
ST_HELPER_INT_POW = 59
ST_HELPER_MATH_FLOOR = 60
ST_HELPER_MATH_CEIL = 61
ST_HELPER_MATH_TRUNC = 62
ST_HELPER_MATH_ATAN2 = 63
ST_HELPER_VDICT_NEW = 64
ST_HELPER_VSET_NEW = 65
ST_HELPER_VSET_ADD = 66
ST_HELPER_VDICT_HAS = 67
ST_HELPER_VDICT_LEN = 68
ST_HELPER_VDICT_GET = 69
ST_HELPER_VDICT_SET = 70
ST_HELPER_VDICT_GETITEM = 71
ST_HELPER_VDICT_INC_I64 = 72
ST_HELPER_VDICT_INC_F64 = 73
ST_HELPER_VDICT_ITER_INIT = 74
ST_HELPER_VDICT_NEXT_KEY = 75
ST_HELPER_VDICT_NEXT_VAL = 76
ST_HELPER_VDICT_NEXT_ITEM = 77
ST_HELPER_SET_LEN = 78
ST_HELPER_DICT_GETITEM_OBJ_I64 = 79
ST_HELPER_DICT_GETITEM_OBJ_F64 = 80
ST_HELPER_LOCAL_FILL = 81
ST_HELPER_LOCAL_APPEND = 82
ST_HELPER_I64_ROW = 83
ST_HELPER_LOCAL_RANGE = 84
ST_HELPER_LOCAL_POP = 85
ST_HELPER_LOCAL_CLEAR = 86
ST_HELPER_LOCAL_REVERSE = 87
ST_HELPER_CHECK_SIZE = 88
ST_HELPER_CHECK_WINDOW = 89
ST_HELPER_BOX_INTS = 90
ST_HELPER_BOX_FLOATS = 91
ST_HELPER_LOCAL_INSERT = 92
ST_HELPER_LOCAL_COPY = 93
ST_HELPER_LOCAL_REVERSE_PREFIX = 94
ST_HELPER_REF_I64 = 95
ST_HELPER_REF_F64 = 96
ST_HELPER_BOX_REFS = 97
ST_HELPER_REF_GET = 98
ST_HELPER_REF_GATHER = 99
ST_HELPER_REF_FIELD = 100
ST_HELPER_REF_INDIRECT = 101
ST_HELPER_REF_ITEM = 102
ST_HELPER_BATCH_GET = 103
ST_HELPER_BATCH_FIELD = 104
ST_HELPER_BATCH_ITEM = 105
ST_NATIVE_CALL = 90  # four arities, with or without a read-only array

# OSR value kinds (sync with _typed_stencil_rt.h)
ST_OSR_I64 = 0
ST_OSR_F64 = 1
ST_OSR_BOOL = 2
ST_OSR_PYOBJ = 3
ST_OSR_RANGE_ITER = 4
ST_OSR_LIST_ITER = 5

# Argument kinds (sync with _typed_stencil_rt.h)
ST_ARG_I64 = 0
ST_ARG_F64 = 1
ST_ARG_ASCII_STR = 2
ST_ARG_F64_SEQ_RO = 3
ST_ARG_F64_SEQ_RW = 4
ST_ARG_I64_SEQ_RO = 5
ST_ARG_I64_SEQ_RW = 6
ST_ARG_OBJ_F64_LIST = 7
ST_ARG_CALLABLE = 8
ST_ARG_INT_SET = 9
ST_ARG_PYOBJ_LIST = 10
ST_ARG_EXACT_TYPE = 11
ST_ARG_DICT = 12
ST_ARG_PY_LIST = 13
ST_ARG_PYOBJ = 14
ST_ARG_I64_ROWS = 15
ST_ARG_NUMERIC_SEQ_RO = 16
ST_ARG_REF_SEQ_RO = 17
ST_ARG_REF_INDEX_RO = 18

# Guard flags (sync with _typed_stencil_rt.h)
ST_GUARD_RANGE = 1
ST_GUARD_ORD = 2
ST_GUARD_ABS = 4
ST_GUARD_LEN = 8
ST_GUARD_LIST = 16
ST_GUARD_SUM = 32
ST_GUARD_MAX = 64
ST_GUARD_MIN = 128
ST_GUARD_ANY = 256
ST_GUARD_ALL = 512
ST_GUARD_ZIP = 1024
ST_GUARD_ENUMERATE = 2048
ST_GUARD_MAP = 4096
ST_GUARD_FILTER = 8192
ST_GUARD_ISINSTANCE = 16384
ST_GUARD_SET = 32768
ST_GUARD_DICT = 65536
ST_GUARD_BATCH_BUFFERS = 131072
ST_GUARD_DISJOINT = 262144
ST_GUARD_PRIVATE_LISTS = 1048576
ST_RESUME_PAIR = 524288

# C math table IDs (sync with _typed_stencil_rt.h)
_MATH_1_IDS = {
    "exp": (0, math.exp),
    "sin": (1, math.sin),
    "cos": (2, math.cos),
    "log": (3, math.log),
}
NATIVE_MATH = frozenset(("sqrt", "fabs", *_MATH_1_IDS))
ARRAY_MODULE, ARRAY_CTOR = object(), object()
_MATH_BUILTIN_BY_OBJ = {
    math.sqrt: "sqrt",
    math.exp: "exp",
    math.sin: "sin",
    math.cos: "cos",
    math.log: "log",
    math.fabs: "fabs",
    math.isqrt: "isqrt",
    math.floor: "floor",
    math.ceil: "ceil",
    math.trunc: "trunc",
    math.atan2: "atan2",
}
_MATH_MOD_ATTRS = frozenset(("sqrt", "exp", "sin", "cos", "log", "fabs", "isqrt", "floor", "ceil", "trunc", "atan2"))

STENCIL_MAX_SLOTS = 128
STENCIL_MAX_INSTS = 4096
STENCIL_MAX_CODE = 2048
STENCIL_MAX_FIELDS = 16
STENCIL_MAX_LOCAL_ARRS = 8
STENCIL_MAX_GGUARDS = 16

# Internal static types
T_I64 = "i64"
T_F64 = "f64"
T_BOOL = "bool"
T_CONST_BOOL = "const_bool"
T_COMMON_CONST = "common_const"
T_STR = "str"
T_CHAR = "char"
T_RANGE = "range"
T_STR_ITER = "str_iter"
T_SEQ_ITER = "seq_iter"
T_OBJ_ITER = "obj_iter"
T_RECORDS = "records"
T_RECORD_ITER = "record_iter"
T_F64_ARR_RO = "f64_arr_ro"
T_F64_ARR_RW = "f64_arr_rw"
T_F64_ARR_LOCAL = "f64_arr_local"
T_I64_ARR_RO = "i64_arr_ro"
T_I64_ARR_RW = "i64_arr_rw"
T_I64_ARR_LOCAL = "i64_arr_local"
T_I64_ROWS = "i64_rows"
T_OBJ_LIST = "obj_list"
T_OBJ_PTR = "obj_ptr"
T_SINGLE_LIST = "single_list"
T_EMPTY_LOCAL = "empty_local"
T_I64_PAIR = "i64_pair"
T_VTUP = "vtup"
T_CMP = "cmp"
T_GLOBAL = "global"
T_USER_FN = "user_fn"
T_CODE = "code"
T_CLOSURE = "closure"
T_GEN_FN = "gen_fn"
T_LAMBDA = "lambda"
T_GENEXPR = "genexpr"
T_LISTCOMP_BUILD = "listcomp_build"
T_LISTCOMP_STREAM = "listcomp_stream"
T_SAVED_LOCAL = "saved_local"
T_PRINT_PARTS = "print_parts"
T_TEXT_INPUT = "text_input"
T_TEXT_REPEAT = "text_repeat"
T_TEXT_ITER = "text_iter"
T_ZIP_STREAM = "zip_stream"
T_ENUM_STREAM = "enum_stream"
T_MAP_STREAM = "map_stream"
T_FILTER_STREAM = "filter_stream"
T_NONE = "none"
T_RANGE_STEP = "range_step"
T_MATH_MOD = "math_mod"
T_FLOAT_ISINT = "float_isint"
T_PARAM_FN = "param_fn"
T_INT_SET = "int_set"
T_PYOBJ_LIST = "pyobj_list"
T_REF_SEQ = "borrowed_sequence"
T_REF = "borrowed_reference"
T_REF_BUILDER = "reference_builder"
T_PYOBJ_ITER = "pyobj_iter"
T_PYOBJ = "pyobj"
T_EXACT_TYPE = "exact_type"
T_EXACT_TYPE_SLOT = "exact_type_slot"
T_PY_LIST = "py_list"
T_PY_DICT = "py_dict"
T_PY_SET = "py_set"

_OSR_VALUES = {T_I64: ST_OSR_I64, T_F64: ST_OSR_F64, T_BOOL: ST_OSR_BOOL,
               T_PYOBJ: ST_OSR_PYOBJ, T_PY_LIST: ST_OSR_PYOBJ,
               T_PY_DICT: ST_OSR_PYOBJ, T_PY_SET: ST_OSR_PYOBJ}
T_BOUND_METHOD = "bound_method"
T_COMPLEX = "complex"
T_CONST_SLICE = "const_slice"
T_LIST_COPY = "list_copy"
T_REVERSE_SLICE = "reverse_slice"
T_REVERSE_PREFIX = "reverse_prefix"
T_SEQ_SLICE = "seq_slice"
T_SEQ_SLICE_ITER = "seq_slice_iter"
T_VSTR = "vstr"
T_VBYTES = "vbytes"
T_CONST_VSTR = "const_vstr"
_PRIVATE_TEXT = (T_CONST_VSTR, T_TEXT_INPUT, T_TEXT_REPEAT)
T_CONST_VBYTES = "const_vbytes"
T_VSTR_SPLIT_STREAM = "vstr_split_stream"
T_VSTR_SPLIT_ITER = "vstr_split_iter"
T_DICT_VIEW = "dict_view"
T_DICT_ITER = "dict_iter"
T_SET_ITER = "set_iter"
T_ROWS = "private_rows"
T_ROW_BUILDER = "row_builder"
T_ROW_VIEW = "row_view"
T_KEY = "string_key"
T_KEY_ARR = "string_key_array"
T_VDICT = "vdict"
T_VSET = "vset"
T_VDICT_VIEW = "vdict_view"
T_VDICT_ITER = "vdict_iter"
T_CONST_KWNAMES = "const_kwnames"
T_VOBJ_CLS = "vobj_cls"
T_VOBJ = "vobj"
T_SELF_FN = "self_fn"
T_DIRECT_FN = "direct_fn"


def _len_local(ops, pos):
    """Return the local in a direct len(local) expression at a CALL site."""
    if (pos >= 2 and ops[pos][2] == 1 and ops[pos-2][1] == "LOAD_GLOBAL"
            and ops[pos-2][3] == "len" and ops[pos-1][1] == "LOAD_FAST"):
        return ops[pos-1][3]
    return None


def _is_inlineable_fn(obj, limit=256):
    return (
        type(obj) is FunctionType
        and len(obj.__code__.co_code) <= limit
        and not (obj.__code__.co_flags & 0x2AC)
        and not obj.__code__.co_kwonlyargcount
        and not obj.__code__.co_cellvars
        and not obj.__code__.co_freevars
        and not obj.__code__.co_exceptiontable
    )


class ClosedRecord:
    """A source-checked class layout used only by the closed script planner."""

    __slots__ = ("fields", "methods")

    def __init__(self, fields, methods):
        self.fields = fields
        self.methods = methods


def _inspect_vobj_class_stencil(cls):
    """Map simple field assignments to parameters or binary numeric expressions."""
    if type(cls) is not type or len(cls.__bases__) != 1 or cls.__base__ is not object:
        return None
    namespace = cls.__dict__
    if any(name in namespace for name in (
            "__new__", "__getattribute__", "__getattr__", "__setattr__", "__del__",
            "__abstractmethods__")):
        return None
    slotted = "__slots__" in namespace
    if slotted and (cls.__dictoffset__ or cls.__weakrefoffset__):
        return None
    init = namespace.get("__init__")
    if not _is_inlineable_fn(init):
        return None
    code = init.__code__
    nargs = code.co_argcount - 1
    if not 1 <= nargs <= 4 or code.co_posonlyargcount > 1:
        return None
    # Use the planner's normalized instructions, including fused fast loads.
    ops, _, _ = _expand_bytecode(code)
    if not ops:
        return None
    body = [(op, value) for _, op, _, value in ops if op != "NOP"]
    if (len(body) < 5 or body[-2][0] != "LOAD_CONST"
            or body[-2][1] is not None or body[-1][0] != "RETURN_VALUE"):
        return None
    params = code.co_varnames[1:nargs + 1]
    fields = {}
    i = 0
    while i < len(body) - 2:
        if i + 3 > len(body) - 2 or len(fields) >= 4:
            return None
        load, param = body[i]
        if load != "LOAD_FAST" or param not in params:
            return None
        value = (params.index(param),)
        if not slotted and body[i + 2][0] == "BINARY_OP":
            rhs, op = body[i + 1], body[i + 2][1]
            if (i + 5 > len(body) - 2 or rhs[0] != "LOAD_FAST" or rhs[1] not in params
                    or op not in (0, 5, 10)):
                return None
            value = (params.index(param), op, params.index(rhs[1]))
            i += 2
        receiver, (store, attr) = body[i + 1:i + 3]
        i += 3
        if (receiver != ("LOAD_FAST", code.co_varnames[0]) or store != "STORE_ATTR"
                or attr in fields or attr.startswith("__")):
            return None
        if slotted:
            desc = namespace.get(attr)
            if (type(desc) is not MemberDescriptorType or desc.__objclass__ is not cls
                    or desc.__name__ != attr):
                return None
        elif attr in namespace or attr in object.__dict__:
            return None
        fields[attr] = value
    if slotted:
        # Escaping slotted records are reconstructed in constructor order.
        ordered = {expr[0]: name for name, expr in fields.items()}
        if len(ordered) != nargs or len(fields) != nargs:
            return None
        return params, tuple(ordered[j] for j in range(nargs)), tuple((j,) for j in range(nargs))
    return params, tuple(fields), tuple(fields.values())


class _ListComprehension:
    """A deferred producer may be lowered once, with its original locals."""

    __slots__ = ("source", "ops", "indices", "start", "end", "header", "slots", "types",
                 "freevars", "consumed")

    def __init__(self, source, ops, indices, header, end, slots, types, freevars):
        self.source, self.ops, self.indices = source, ops, indices
        self.start, self.end, self.header = header + 1, end, header
        self.slots, self.types = dict(slots), dict(types)
        self.freevars = freevars
        self.consumed = False


def _formatted_pair_tail(ops, index):
    """Only the two newly unpacked scalars may be live in the Python tail."""
    if index + 3 >= len(ops) or ops[index - 1][1] != "CALL":
        return False
    # Every successful return in the stencil shares one resume PC.
    if any(op == "RETURN_VALUE" or ("JUMP" in op and op != "JUMP_BACKWARD")
           for _, op, _, _ in ops[:index]):
        return False
    outputs = ops[index + 1:index + 3]
    if any(op != "STORE_FAST" for _, op, _, _ in outputs):
        return False
    names = {row[3] for row in outputs}
    formatted = False
    for _, op, _, value in ops[index + 3:]:
        if op == "RETURN_VALUE":
            return formatted
        if op == "LOAD_FAST" and value in names:
            continue
        if op in ("FORMAT_SIMPLE", "FORMAT_WITH_SPEC"):
            formatted = True
        elif op not in ("LOAD_CONST", "BUILD_STRING", "NOP"):
            return False
    return False


def _straight_line_consumer(ops, start):
    """Do not delay an eager producer across a branch or partial traversal."""
    loop = None
    for offset, op, _, value in ops[start:]:
        if op == "RETURN_VALUE":
            return loop is None
        if op == "FOR_ITER" and loop is None:
            loop = offset
        elif op == "JUMP_BACKWARD" and value == loop:
            loop = None
        elif "JUMP" in op or op in ("FOR_ITER", "RAISE_VARARGS", "RERAISE"):
            return False
    return False


def _single_stream_loop(ops, param, *, nested_indices=None):
    """The helper must consume the list once in an unconditional for loop."""
    uses = [i for i, (_, op, _, name) in enumerate(ops)
            if op in ("LOAD_FAST", "STORE_FAST", "LOAD_FAST_AND_CLEAR") and name == param]
    if len(uses) != 1:
        return False
    start = uses[0]
    if [row[1] for row in ops[start:start + 3]] != ["LOAD_FAST", "GET_ITER", "FOR_ITER"]:
        return False
    if any(op not in ("NOP", "LOAD_CONST", "STORE_FAST") for _, op, _, _ in ops[:start]):
        return False
    if nested_indices is not None:
        # Branches and inner loops are fine if no edge can skip the
        # remaining outer iterations, even when the inner list is empty.
        head = start + 2
        end = nested_indices[ops[head][3]]
        backedge = False
        for _, op, _, value in ops[head + 1:end]:
            if op in ("RETURN_VALUE", "RAISE_VARARGS", "RERAISE", "STORE_ATTR", "STORE_SUBSCR"):
                return False
            target = nested_indices.get(value, -1) if "JUMP" in op or op == "FOR_ITER" else None
            if target is not None and not head <= target < end:
                return False
            backedge = op == "JUMP_BACKWARD" and target == head
        return backedge
    return _straight_line_consumer(ops, start)


def _private_stream_consumer(producer):
    """Prove that a numeric list transform can feed one complete traversal."""
    ops, stop = producer.ops, producer.end
    if producer.source[0] != T_SEQ_ITER or stop + 4 >= len(ops):
        return False
    # PEP 709 stores the result, then restores the shadowed loop variable.
    start = producer.start
    if (ops[start][1] != "STORE_FAST" or ops[stop - 2][1] != "LIST_APPEND"
            or ops[stop + 2][1] != "STORE_FAST" or ops[stop + 3][1] != "STORE_FAST"
            or ops[stop + 3][3] != ops[start][3]):
        return False
    dest = ops[stop + 2][3]
    tail = ops[stop + 4:]
    if (not _single_stream_loop(tail, dest)
            or any(op == "LOAD_FAST_CHECK" and name == dest for _, op, _, name in tail)):
        return False
    use = next(i for i, row in enumerate(tail) if row[1] == "LOAD_FAST" and row[3] == dest)
    consumer_end = producer.indices[tail[use + 2][3]]
    # Neither side can call user code, mutate any container or branch.
    # A checked arithmetic failure restarts the original script before print.
    expression = ops[start + 1:stop - 2]
    captures = {name for _, op, _, name in expression if op == "LOAD_FAST"}
    captures.discard(ops[start][3])
    if any(producer.types.get(name) not in (T_I64, T_F64) for name in captures):
        return False
    pure = {"LOAD_FAST", "LOAD_CONST", "BINARY_OP", "UNARY_NEGATIVE", "NOP"}
    for _, op, _, name in expression:
        if op not in pure and not (op == "LOAD_GLOBAL" and name == "abs" or op == "CALL" and name == 1):
            return False
    for _, op, _, name in ops[stop + 4:consumer_end - 1]:
        if op == "STORE_FAST" and name in captures:
            return False
        if op not in pure and op not in ("STORE_FAST", "GET_ITER", "FOR_ITER"):
            return False
    return True


def _record_columns(ops, indices, namespace):
    """Select eager storage only for wrappers with reusable record lists."""
    producers = {}
    for i, (offset, op, _, end) in enumerate(ops):
        if op != "FOR_ITER":
            continue
        stop = indices.get(end)
        if stop is None or stop < i + 5 or ops[stop - 2][1] != "LIST_APPEND":
            continue
        if (ops[i + 2][1] != "LOAD_GLOBAL" or type(namespace.get(ops[i + 2][3])) is not type
                or stop + 2 >= len(ops) or ops[stop + 2][1] != "STORE_FAST"
                or any(kind == "FOR_ITER" and target > offset for _, kind, _, target in ops[:i])
                or any("JUMP" in kind and target <= offset for _, kind, _, target in ops[stop:])):
            return ()
        name = ops[stop + 2][3]
        uses = [j for j in range(stop + 3, len(ops)) if ops[j][1] == "LOAD_FAST" and ops[j][3] == name]
        if not uses:
            return ()
        producers[i] = uses
    if not producers:
        return ()
    # Preserve the single-pass path for a producer feeding a helper's
    # outermost loop. Only the repeatedly visited inputs need storage.
    packed = set(producers)
    for header, uses in producers.items():
        if len(uses) != 1:
            continue
        pos = uses[0]
        start = pos - 1
        while start >= 0 and ops[start][1] == "LOAD_FAST":
            start -= 1
        if start < 0 or ops[start][1] != "LOAD_GLOBAL":
            continue
        helper = namespace.get(ops[start][3])
        if not _is_inlineable_fn(helper, 1024):
            continue
        code = helper.__code__
        arg = pos - start - 1
        inner, jumps, _ = _expand_bytecode(code)
        if not inner or arg >= code.co_argcount:
            continue
        if len(packed) > 1 and _single_stream_loop(inner, code.co_varnames[arg], nested_indices=jumps):
            packed.remove(header)
            break
        if sum(kind == "FOR_ITER" for _, kind, _, _ in inner) > 1:
            return packed
    if (len(producers) == 1 and len(next(iter(producers.values()))) == 1
            and sum(kind == "FOR_ITER" for _, kind, _, _ in ops) < 3):
        return ()
    return packed

_STREAM_TYPES = (
    T_GENEXPR, T_LISTCOMP_STREAM, T_ZIP_STREAM,
    T_ENUM_STREAM, T_MAP_STREAM, T_FILTER_STREAM,
)

_F64_ARRS = (T_F64_ARR_RO, T_F64_ARR_RW, T_F64_ARR_LOCAL)
_I64_ARRS = (T_I64_ARR_RO, T_I64_ARR_RW, T_I64_ARR_LOCAL)
_ALL_ARRS = _F64_ARRS + _I64_ARRS
_WRITABLE_ARRS = (T_F64_ARR_RW, T_F64_ARR_LOCAL, T_I64_ARR_RW, T_I64_ARR_LOCAL)
_LOCAL_ARRS = (T_F64_ARR_LOCAL, T_I64_ARR_LOCAL)

_I_BINOPS = {
    0: ST_IADD, 13: ST_IADD,
    10: ST_ISUB, 23: ST_ISUB,
    5: ST_IMUL, 18: ST_IMUL,
    2: ST_IFLOORDIV, 15: ST_IFLOORDIV,
    6: ST_IMOD, 19: ST_IMOD,
    1: ST_IAND, 14: ST_IAND,
    7: ST_IOR, 20: ST_IOR,
    12: ST_IXOR, 25: ST_IXOR,
    3: ST_ILSHIFT, 16: ST_ILSHIFT,
    9: ST_IRSHIFT, 22: ST_IRSHIFT,
}
_F_BINOPS = {
    0: ST_FADD, 13: ST_FADD,
    10: ST_FSUB, 23: ST_FSUB,
    5: ST_FMUL, 18: ST_FMUL,
    11: ST_FDIV, 24: ST_FDIV,
}
_INT_ONLY_OPS = {1, 2, 3, 6, 7, 9, 12, 14, 15, 16, 19, 20, 22, 25}
_TRUEDIV_OPS = {11, 24}


def _emit_float_binary(op, lt, left, rt, right, dst, emit, scratch):
    """One promotion rule for whole functions and partial loops."""
    instruction = _F_BINOPS.get(op)
    if instruction is None:
        return False
    # int / int needs exact conversion to match long_true_divide. A
    # floating operand already implies Python's normal rounding of ints.
    convert = ST_I64_TO_F64_EXACT if lt == rt == T_I64 else ST_I64_TO_F64
    if lt == T_I64:
        temp = scratch("cl")
        if temp is None:
            return False
        emit(convert, sa=left, sd=temp)
        left = temp
    if rt == T_I64:
        temp = scratch("cr")
        if temp is None:
            return False
        emit(convert, sa=right, sd=temp)
        right = temp
    emit(instruction, sa=left, sb=right, sd=dst)
    return True


_I_CMP = {
    "<": ST_BR_ILT, "<=": ST_BR_ILE, "==": ST_BR_IEQ,
    "!=": ST_BR_INE, ">": ST_BR_IGT, ">=": ST_BR_IGE,
}
_I_CMP_NEG = {
    "<": ST_BR_IGE, "<=": ST_BR_IGT, "==": ST_BR_INE,
    "!=": ST_BR_IEQ, ">": ST_BR_ILE, ">=": ST_BR_ILT,
}
_F_CMP = {
    "<": ST_BR_FLT, "<=": ST_BR_FLE, "==": ST_BR_FEQ,
    "!=": ST_BR_FNE, ">": ST_BR_FGT, ">=": ST_BR_FGE,
}


def _f64_bits(val: float) -> int:
    return struct.unpack("<Q", struct.pack("<d", float(val)))[0]


def _i64_bits(val: int) -> int:
    return val & 0xFFFFFFFFFFFFFFFF


def _expand_bytecode(code, *, is_genexpr=False):
    """Return (ops, offset_to_idx, ret_pc) with paired loads/stores expanded."""
    ops = []
    offset_to_idx = {}
    ret_pc = None
    skip_next_pop = False
    for off, op, arg, argval in instructions(code):
        if op == "CACHE":
            continue
        if is_genexpr and op in ("PUSH_EXC_INFO", "CHECK_EXC_MATCH", "YIELD_FROM", "SEND"):
            return [], {}, None
        offset_to_idx[off] = len(ops)
        if op == "EXTENDED_ARG":
            continue
        if is_genexpr and op == "RETURN_GENERATOR":
            ops.append((off, "NOP", 0, None))
            skip_next_pop = True
            continue
        if skip_next_pop and op == "POP_TOP":
            ops.append((off, "NOP", 0, None))
            skip_next_pop = False
            continue
        skip_next_pop = False
        if op in ("LOAD_FAST_LOAD_FAST", "LOAD_FAST_BORROW_LOAD_FAST_BORROW"):
            n1, n2 = argval
            ops.append((off, "LOAD_FAST", 0, n1))
            ops.append((off, "LOAD_FAST", 0, n2))
        elif op == "STORE_FAST_LOAD_FAST":
            s, l = argval
            ops.append((off, "STORE_FAST", 0, s))
            ops.append((off, "LOAD_FAST", 0, l))
        elif op == "STORE_FAST_STORE_FAST":
            s1, s2 = argval
            ops.append((off, "STORE_FAST", 0, s1))
            ops.append((off, "STORE_FAST", 0, s2))
        # LOAD_FAST_CHECK can raise on a path that skipped the assignment.
        # Keep it distinct until native slots carry a definite-initialization proof.
        elif op in ("LOAD_FAST", "LOAD_FAST_BORROW"):
            ops.append((off, "LOAD_FAST", 0, argval))
        elif op == "LOAD_SMALL_INT":
            ops.append((off, "LOAD_CONST", 0, argval))
        elif op in ("RESUME", "NOP", "NOT_TAKEN", "END_FOR", "TO_BOOL", "MAKE_CELL", "COPY_FREE_VARS"):
            ops.append((off, "NOP", 0, None))
        else:
            if op == "RETURN_VALUE" and ret_pc is None:
                ret_pc = off
            ops.append((off, op, arg or 0, argval))
            if is_genexpr and op == "RETURN_VALUE":
                # Stop before PEP 479 trailing CALL_INTRINSIC_1 / RERAISE block.
                break
    return ops, offset_to_idx, ret_pc


def _collect_genexpr_codes(code, out, depth=0):
    if depth > 4:
        return
    for c in code.co_consts:
        if type(c) is CodeType and (
            ((c.co_flags & 0x20) and c.co_name == "<genexpr>")
            or (not (c.co_flags & 0x2AC) and c.co_name == "<lambda>")
        ):
            out.append(c)
            _collect_genexpr_codes(c, out, depth + 1)


def _stack_origin(ops, end, depth, *, global_callee=False):
    """Trace one stack operand backwards through straight-line expressions.

    This is a selection hint only. Runtime guards check storage or the live
    iterator. For call discovery, count Python values without NULL call
    markers and stop at physical stack shuffles. Bound work per query.
    """
    for j in range(end - 1, max(-1, end - 49), -1):
        _, op, arg, value = ops[j]
        if op in ("LOAD_FAST", "LOAD_CONST") or (
                global_callee and op in ("LOAD_GLOBAL", "LOAD_DEREF", "LOAD_FAST_CHECK")):
            if depth == 1:
                expected = "LOAD_GLOBAL" if global_callee else "LOAD_FAST"
                return value if op == expected else None
            depth -= 1
        elif global_callee and op == "PUSH_NULL":
            continue
        elif global_callee and op == "CALL":
            if depth == 1:
                return None
            depth += arg  # pop the result, restore the callable and arguments
        elif global_callee and op in ("COPY", "SWAP"):
            return None
        elif op == "COPY":
            depth = arg if depth == 1 else depth - 1
        elif op == "SWAP":
            if depth == 1:
                depth = arg
            elif depth == arg:
                depth = 1
        elif op in ("BINARY_OP", "COMPARE_OP"):
            if depth == 1:
                return None
            depth += 1
        elif op in ("UNARY_NEGATIVE", "UNARY_INVERT", "UNARY_NOT"):
            if depth == 1:
                return None
        else:
            return None
    return None


def _analyze_usage(code, ops, *, trace_stores=False):
    """Statically analyze parameter usage: subscripted, mutated, iterated, object fields, scalar hints."""
    nargs = code.co_argcount
    arg_names = set(code.co_varnames[:nargs])
    subscr_read = set()
    subscr_write = set()
    iterated = set()
    int_args = set()
    float_hint_args = set()
    set_args = set()
    callable_args = set()
    pyobj_list_args = set()
    str_args = set()
    type_args = set()
    dict_args = set()
    py_list_args = set()
    pyobj_elem_candidates = set()
    keyed_reads = []
    numeric_vars = set()
    int_seq_args = set()
    obj_vars = {}   # local_name -> source_arg_name
    obj_fields = {} # source_arg_name -> set of field names

    child_codes = []
    _collect_genexpr_codes(code, child_codes)
    all_codes = [code] + child_codes
    all_op_lists = [ops]
    for cc in child_codes:
        cops, _, _ = _expand_bytecode(cc, is_genexpr=bool(cc.co_flags & 0x20))
        all_op_lists.append(cops)

    has_float_context = any(type(c) is float for ac in all_codes for c in ac.co_consts)
    uses_ord = False
    has_int_elem_ops = False
    for olist in all_op_lists:
        for _, op, arg, argval in olist:
            if op == "BINARY_OP" and (arg in _TRUEDIV_OPS or arg == 8):
                has_float_context = True
            elif op == "BINARY_OP" and arg in _INT_ONLY_OPS:
                has_int_elem_ops = True
            elif op == "LOAD_GLOBAL" and argval in ("sqrt", "exp", "sin", "cos", "log", "fabs", "floor", "ceil", "trunc", "atan2"):
                has_float_context = True
            elif op == "LOAD_ATTR" and argval in ("sqrt", "exp", "sin", "cos", "log", "fabs", "is_integer", "floor", "ceil", "trunc", "atan2"):
                has_float_context = True
            elif op == "LOAD_GLOBAL" and argval == "ord":
                uses_ord = True

    # Map <genexpr> code objects to their outer iterated argument when visible.
    gen_iter_arg = {}
    n = len(ops)
    for i, (_, op, arg, argval) in enumerate(ops):
        if op == "GET_ITER" and i > 0 and ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
            src_arg = ops[i - 1][3]
            iterated.add(src_arg)
            # Direct `for v in seq:`
            if i + 2 < n and ops[i + 1][1] == "FOR_ITER" and ops[i + 2][1] == "STORE_FAST":
                obj_vars[ops[i + 2][3]] = src_arg
            # Generator expression: LOAD_CONST <gen>; MAKE_FUNCTION; [SET_FUNC_ATTR]; LOAD_FAST a; GET_ITER; CALL 0
            for back in (2, 3):
                if i - back >= 1 and ops[i - back][1] == "MAKE_FUNCTION" and ops[i - back - 1][1] == "LOAD_CONST":
                    gc = ops[i - back - 1][3]
                    if type(gc) is CodeType:
                        gen_iter_arg[gc] = src_arg
        elif op == "BINARY_SLICE" and i >= 3 and ops[i - 3][1] == "LOAD_FAST" and ops[i - 3][3] in arg_names:
            subscr_read.add(ops[i - 3][3])
        elif (op == "BINARY_OP" and arg == 26 and i >= 2
              and ops[i - 2][1] == "LOAD_FAST" and ops[i - 2][3] in arg_names
              and ops[i - 1][1] == "LOAD_CONST" and type(ops[i - 1][3]) is slice):
            subscr_read.add(ops[i - 2][3])

        elif op == "LOAD_ATTR" and argval in ("keys", "values", "items"):
            if i > 0 and ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                dict_args.add(ops[i - 1][3])
        elif op == "LOAD_ATTR" and argval in ("strip", "lstrip", "rstrip", "lower", "upper",
                                              "startswith", "endswith", "find", "count", "split"):
            if i > 0 and ops[i - 1][1] == "LOAD_FAST":
                prev_nm = ops[i - 1][3]
                if prev_nm in obj_vars:
                    pyobj_list_args.add(obj_vars[prev_nm])
                elif prev_nm in arg_names:
                    str_args.add(prev_nm)
        elif op in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE") and i >= 2:
            if ops[i - 1][1] == "NOP" and ops[i - 2][1] == "LOAD_FAST" and ops[i - 2][3] in obj_vars:
                pyobj_list_args.add(obj_vars[ops[i - 2][3]])
        elif op == "CONTAINS_OP":
            if i >= 2 and ops[i - 2][1] == "LOAD_FAST" and ops[i - 2][3] in obj_vars:
                pyobj_elem_candidates.add(ops[i - 2][3])
                if ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                    dict_args.add(ops[i - 1][3])
            elif i > 0 and ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                set_args.add(ops[i - 1][3])

        elif op == "PUSH_NULL":
            if i > 0 and ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                callable_args.add(ops[i - 1][3])

        elif op == "CALL" and argval in (1, 2, 3):
            if i >= argval + 1 and ops[i - argval - 1][1] == "LOAD_ATTR" and ops[i - argval - 1][3] in ("get", "append", "add"):
                _m_attr = ops[i - argval - 1][3]
                for k in range(1, argval + 1):
                    if ops[i - k][1] == "LOAD_FAST" and ops[i - k][3] in obj_vars:
                        _anm = ops[i - k][3]
                        pyobj_elem_candidates.add(_anm)
                        if (_m_attr == "get" and k == argval) or _m_attr == "add":
                            int_seq_args.add(obj_vars[_anm])
            if i >= argval + 1 and ops[i - argval - 1][1] == "LOAD_GLOBAL":
                gname = ops[i - argval - 1][3]
                if gname == "range":
                    for k in range(1, argval + 1):
                        if ops[i - k][1] == "LOAD_FAST" and ops[i - k][3] in arg_names:
                            int_args.add(ops[i - k][3])
                elif gname == "isinstance" and argval == 2:
                    if ops[i - 2][1] == "LOAD_FAST":
                        src_arg = obj_vars.get(ops[i - 2][3])
                        if src_arg is not None:
                            pyobj_list_args.add(src_arg)
                    if ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                        type_args.add(ops[i - 1][3])
                elif gname in ("sqrt", "exp", "sin", "cos", "log") and argval == 1:
                    if ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                        float_hint_args.add(ops[i - 1][3])
                elif gname in ("sum", "max", "min", "any", "all"):
                    if ops[i - argval][1] == "LOAD_FAST" and ops[i - argval][3] in arg_names:
                        iterated.add(ops[i - argval][3])
                elif gname == "zip":
                    for k in range(1, argval + 1):
                        if ops[i - k][1] == "LOAD_FAST" and ops[i - k][3] in arg_names:
                            iterated.add(ops[i - k][3])
                elif gname == "enumerate":
                    if ops[i - argval][1] == "LOAD_FAST" and ops[i - argval][3] in arg_names:
                        iterated.add(ops[i - argval][3])
                    if argval == 2 and ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                        int_args.add(ops[i - 1][3])
                elif gname in ("map", "filter") and argval == 2:
                    if ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                        iterated.add(ops[i - 1][3])
            elif i >= 1 and ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in arg_names:
                # e.g. map(lambda ..., a) / filter(lambda ..., a) where lambda spans multiple ops before arg
                for back in range(2, min(i + 1, 10)):
                    if ops[i - back][1] == "LOAD_GLOBAL" and ops[i - back][3] in ("map", "filter"):
                        iterated.add(ops[i - 1][3])
                        break

        elif op == "BINARY_OP" and arg == 26:  # []
            seq_nm = None
            if i and ops[i-1][1] == "LOAD_FAST" and ops[i-1][3] in arg_names:
                int_args.add(ops[i-1][3])
            if i >= 2 and ops[i - 2][1] == "LOAD_FAST" and ops[i - 2][3] in arg_names:
                seq_nm = ops[i - 2][3]
            elif i >= 4 and ops[i - 4][1] == "LOAD_FAST" and ops[i - 4][3] in arg_names and ops[i - 1][1] == "BINARY_OP":
                seq_nm = ops[i - 4][3]
            if seq_nm is not None:
                subscr_read.add(seq_nm)
                if ops[i-1][1] == "LOAD_FAST" and ops[i-1][3] in obj_vars:
                    keyed_reads.append((seq_nm, ops[i-1][3]))
                if i + 1 < n and ops[i + 1][1] == "STORE_FAST":
                    obj_vars[ops[i + 1][3]] = seq_nm

        elif op == "STORE_SUBSCR":
            if trace_stores:
                owner = _stack_origin(ops, i, 2)
                if owner in arg_names:
                    subscr_write.add(owner)
                    index = _stack_origin(ops, i, 1)
                    if index in arg_names:
                        int_args.add(index)
            if i >= 2 and ops[i - 2][1] == "LOAD_FAST":
                target_nm = ops[i - 2][3]
                idx_is_obj = (ops[i - 1][1] == "LOAD_FAST" and ops[i - 1][3] in obj_vars)
                if idx_is_obj:
                    pyobj_elem_candidates.add(ops[i - 1][3])
                    if target_nm in arg_names:
                        dict_args.add(target_nm)
                elif target_nm in arg_names:
                    subscr_write.add(target_nm)

        elif op in ("LOAD_ATTR", "STORE_ATTR") and i > 0 and ops[i - 1][1] == "LOAD_FAST":
            v = ops[i - 1][3]
            if op == "LOAD_ATTR" and v in arg_names:
                if argval == "append":
                    py_list_args.add(v)
                elif argval == "get":
                    dict_args.add(v)
            src_arg = obj_vars.get(v)
            if src_arg is not None:
                obj_fields.setdefault(src_arg, set()).add(argval)

        elif op in ("BINARY_OP", "COMPARE_OP"):
            # For an immediately preceding subscript, the previous LOAD_FAST
            # supplied its key, not an arithmetic operand.
            operands = (1,) if i and ops[i-1][1:3] == ("BINARY_OP", 26) else (1, 2)
            if op == "BINARY_OP" and arg != 26:
                for k in operands:
                    if i >= k and ops[i - k][1] == "LOAD_FAST":
                        numeric_vars.add(ops[i - k][3])
                if arg in _INT_ONLY_OPS:
                    for k in (1, 2):
                        if i >= k and ops[i - k][1] == "LOAD_FAST" and ops[i - k][3] in arg_names:
                            int_args.add(ops[i - k][3])
            elif op == "COMPARE_OP":
                for k in operands:
                    if i >= k and ops[i - k][1] == "LOAD_FAST":
                        numeric_vars.add(ops[i - k][3])

    for v in pyobj_elem_candidates:
        if v not in numeric_vars:
            src_arg = obj_vars.get(v)
            if src_arg is not None and src_arg not in obj_fields:
                pyobj_list_args.add(src_arg)

    # A key already used in a membership test or mapping write may
    # index other mappings too. Leave ordinary integer gathers alone.
    for mapping, key in keyed_reads:
        if key in pyobj_elem_candidates and obj_vars.get(key) in pyobj_list_args:
            dict_args.add(mapping)

    # Inspect child <genexpr> code objects for captured arg usage (nested loops, int ops, obj attrs).
    for gc, cops in zip(child_codes, all_op_lists[1:]):
        g_obj_vars = {}
        gn = len(cops)
        src_dot0 = gen_iter_arg.get(gc)
        for i, (_, op, arg, argval) in enumerate(cops):
            if op == "GET_ITER" and i > 0 and cops[i - 1][1] == "LOAD_DEREF" and cops[i - 1][3] in arg_names:
                src_arg = cops[i - 1][3]
                iterated.add(src_arg)
                if i + 2 < gn and cops[i + 1][1] == "FOR_ITER" and cops[i + 2][1] == "STORE_FAST":
                    g_obj_vars[cops[i + 2][3]] = src_arg
            elif op == "FOR_ITER" and i > 0 and cops[i - 1][1] == "LOAD_FAST" and cops[i - 1][3] == ".0":
                if src_dot0 is not None and i + 1 < gn and cops[i + 1][1] == "STORE_FAST":
                    g_obj_vars[cops[i + 1][3]] = src_dot0
            elif op in ("LOAD_ATTR", "STORE_ATTR") and i > 0 and cops[i - 1][1] == "LOAD_FAST":
                src_arg = g_obj_vars.get(cops[i - 1][3])
                if src_arg is not None:
                    obj_fields.setdefault(src_arg, set()).add(argval)
            elif op == "BINARY_OP" and arg in _INT_ONLY_OPS:
                for k in (1, 2):
                    if i >= k and cops[i - k][1] == "LOAD_DEREF" and cops[i - k][3] in arg_names:
                        int_args.add(cops[i - k][3])
            elif op == "CALL" and argval in (1, 2) and i >= argval + 1 and cops[i - argval - 1][1] == "LOAD_GLOBAL":
                gname = cops[i - argval - 1][3]
                if gname == "range":
                    for k in range(1, argval + 1):
                        if cops[i - k][1] == "LOAD_DEREF" and cops[i - k][3] in arg_names:
                            int_args.add(cops[i - k][3])

    # Identify scalar args used with sequences/attrs/callables in float context.
    seq_args = subscr_read | subscr_write | (set() if uses_ord else iterated)
    seq_is_float = has_float_context or (bool(seq_args - pyobj_list_args - py_list_args - dict_args) and not has_int_elem_ops)
    if (seq_args or obj_fields or callable_args) and seq_is_float:
        for nm in arg_names:
            if (nm not in seq_args and nm not in iterated and nm not in int_args
                    and nm not in set_args and nm not in callable_args and nm not in type_args
                    and nm not in dict_args and nm not in py_list_args):
                float_hint_args.add(nm)

    return (subscr_read, subscr_write, iterated, int_args, float_hint_args, obj_fields,
            seq_is_float, uses_ord, set_args, callable_args, pyobj_list_args, type_args,
            dict_args, py_list_args, str_args, int_seq_args)


def _infer_arg_types_static(code, usage, arg0=None):
    """Statically infer (arg_kinds, obj_field_names, callable_map) when no live frame is supplied."""
    nargs = code.co_argcount
    names = code.co_varnames[:nargs]
    (subscr_read, subscr_write, iterated, int_args, float_hint_args, obj_fields,
     has_float_ctx, uses_ord, set_args, callable_args, pyobj_list_args, type_args,
     dict_args, py_list_args, str_args, int_seq_args) = usage
    has_bytes_const = any(type(c) is bytes for c in code.co_consts)

    field_names = tuple(sorted(next(iter(obj_fields.values())))) if len(obj_fields) == 1 else ()

    kinds = []
    callable_map = {}
    for idx, nm in enumerate(names):
        if nm in callable_args:
            if idx == 0 and arg0 is not None and (
                _is_inlineable_fn(arg0)
                or (type(arg0) is BuiltinFunctionType and arg0 in _MATH_BUILTIN_BY_OBJ)
            ):
                kinds.append(ST_ARG_CALLABLE)
                callable_map[0] = arg0
            else:
                return None, (), {}
        elif nm in dict_args:
            kinds.append(ST_ARG_DICT)
        elif nm in py_list_args:
            kinds.append(ST_ARG_PY_LIST)
        elif nm in set_args:
            kinds.append(ST_ARG_INT_SET)
        elif nm in type_args:
            kinds.append(ST_ARG_EXACT_TYPE)
        elif nm in pyobj_list_args:
            kinds.append(ST_ARG_PYOBJ_LIST)
        elif nm in str_args:
            kinds.append(ST_ARG_PYOBJ if has_bytes_const else ST_ARG_ASCII_STR)
        elif nm in obj_fields:
            kinds.append(ST_ARG_OBJ_F64_LIST)
        elif nm in subscr_write:
            kinds.append(ST_ARG_I64_SEQ_RW if (nm in int_seq_args or not has_float_ctx) else ST_ARG_F64_SEQ_RW)
        elif nm in subscr_read:
            kinds.append(ST_ARG_I64_SEQ_RO if (nm in int_seq_args or not has_float_ctx) else ST_ARG_F64_SEQ_RO)
        elif nm in iterated:
            if uses_ord:
                kinds.append(ST_ARG_ASCII_STR)
            else:
                kinds.append(ST_ARG_F64_SEQ_RO if has_float_ctx else ST_ARG_I64_SEQ_RO)
        elif nm in int_args:
            kinds.append(ST_ARG_I64)
        elif nm in float_hint_args:
            kinds.append(ST_ARG_F64)
        else:
            kinds.append(ST_ARG_I64)
    return kinds, field_names, callable_map


def _extract_live_arg_types(code, usage, frame):
    """Extract exact (arg_kinds, obj_field_names, callable_map) from a live executing frame."""
    nargs = code.co_argcount
    f_locals = frame.f_locals
    (_, subscr_write, _, _, _, obj_fields, _, _, set_args, callable_args, pyobj_list_args, type_args,
     dict_args, py_list_args, _str_args, _int_seq_args) = usage
    field_names = tuple(sorted(next(iter(obj_fields.values())))) if len(obj_fields) == 1 else ()

    kinds = []
    callable_map = {}
    for idx, nm in enumerate(code.co_varnames[:nargs]):
        if nm not in f_locals:
            return None, (), {}
        v = f_locals[nm]
        tv = type(v)
        if tv is int:
            if -(1 << 62) < v < (1 << 62):
                kinds.append(ST_ARG_I64)
            else:
                return None, (), {}
        elif tv is float:
            kinds.append(ST_ARG_F64)
        elif tv is str and v.isascii():
            kinds.append(ST_ARG_ASCII_STR)
        elif tv is bytes:
            kinds.append(ST_ARG_PYOBJ)
        elif tv is dict:
            kinds.append(ST_ARG_DICT)
        elif tv is set or tv is frozenset:
            kinds.append(ST_ARG_INT_SET)
        elif tv is type:
            kinds.append(ST_ARG_EXACT_TYPE)
        elif _is_inlineable_fn(v) or (tv is BuiltinFunctionType and v in _MATH_BUILTIN_BY_OBJ):
            kinds.append(ST_ARG_CALLABLE)
            callable_map[idx] = v
        elif nm in py_list_args and tv is list:
            kinds.append(ST_ARG_PY_LIST)
        elif nm in obj_fields and tv is list and len(v) > 0:
            kinds.append(ST_ARG_OBJ_F64_LIST)
        elif nm in pyobj_list_args and tv is list:
            kinds.append(ST_ARG_PYOBJ_LIST)
        elif tv is list:
            if len(v) == 0:
                return None, (), {}
            rw = nm in subscr_write
            t0 = type(v[0])
            if t0 is float:
                kinds.append(ST_ARG_F64_SEQ_RW if rw else ST_ARG_F64_SEQ_RO)
            elif t0 is int:
                kinds.append(ST_ARG_I64_SEQ_RW if rw else ST_ARG_I64_SEQ_RO)
            else:
                kinds.append(ST_ARG_PYOBJ_LIST)
        elif tv is tuple:
            if len(v) == 0 or nm in subscr_write:
                return None, (), {}
            t0 = type(v[0])
            if t0 is float:
                kinds.append(ST_ARG_F64_SEQ_RO)
            elif t0 is int:
                kinds.append(ST_ARG_I64_SEQ_RO)
            else:
                return None, (), {}
        else:
            # Match tier0_get_1d_buf. Probing a user-defined buffer here
            # could execute __buffer__ even when compilation later declines.
            if tv is not memoryview:
                module = sys.modules.get("array")
                if type(module) is not type(sys) or tv is not vars(module).get("array"):
                    return None, (), {}
            rw = nm in subscr_write
            try:
                mv = memoryview(v)
                fmt = mv.format.removeprefix("@")
                ndim = mv.ndim
                c_contig = mv.c_contiguous
                mv.release()
            except TypeError:
                return None, (), {}
            if ndim != 1 or not c_contig:
                return None, (), {}
            if fmt == "d":
                kinds.append(ST_ARG_F64_SEQ_RW if rw else ST_ARG_F64_SEQ_RO)
            elif fmt == "q":
                kinds.append(ST_ARG_I64_SEQ_RW if rw else ST_ARG_I64_SEQ_RO)
            else:
                return None, (), {}
    return kinds, field_names, callable_map


class _StencilPlan:
    """Read-only bytecode facts shared by one failed probe and its retry."""
    __slots__ = ("code_ref", "decoded", "usage", "_regions")
    LIMIT = 16

    def __init__(self, code):
        self.code_ref = ref(code)
        self.decoded = None
        self.usage = None
        self._regions = None

    def regions(self, fn):
        """Cache bytecode-only schedules, including an empty result."""
        if self._regions is None:
            self._regions = compile_range_regions(fn, _plan=self) or ()
        return self._regions

    def entry(self, fn, arg0, *, frame=None, check_closed_form=True):
        """Prefer a complete closed form, then try whole-function lowering.

        The caller owns installation and can still use regions on a miss.
        Never cache a binding-dependent specification across jobs.
        """
        if check_closed_form and prefer_closed_form(fn.__code__, self.regions(fn)):
            return None, True
        return compile_stencil_with_feedback(
            fn, frame=frame, require_loop=True, arg0=arg0, _plan=self), False

    @classmethod
    def for_attempt(cls, code, pending, *, retry):
        if retry:
            plan = pending.pop(id(code), None)
            if plan is not None and plan.code_ref() is code:
                return plan
        return cls(code)

    def remember(self, pending):
        code = self.code_ref()
        if code is None or self.decoded is None:
            return
        if len(pending) >= self.LIMIT:
            del pending[next(iter(pending))]
        pending[id(code)] = self

    def decode(self, code):
        if self.decoded is None:
            self.decoded = _expand_bytecode(code)
        return self.decoded


def _prepare_stencil(code, require_loop, plan, *, map_comprehensions=False):
    """Recheck eligibility even when the instruction stream is available."""
    if code is None or len(code.co_code) > STENCIL_MAX_CODE:
        return None
    # Reject *args (0x04), **kwargs (0x08), generator (0x20), coroutine (0x80), async gen (0x200).
    if code.co_flags & 0x2AC:
        return None
    if code.co_kwonlyargcount or code.co_freevars:
        return None
    if code.co_argcount > 16:
        return None

    ops, offset_to_idx, ret_pc = plan.decode(code) if plan is not None else _expand_bytecode(code)
    if not ops or ret_pc is None:
        return None
    if code.co_exceptiontable:
        # Allow PEP 709 comprehension cleanup only.
        if not any(op == "LIST_APPEND" or (map_comprehensions and op == "MAP_ADD")
                   for _, op, _, _ in ops):
            return None
        if any(op in ("PUSH_EXC_INFO", "CHECK_EXC_MATCH", "BEFORE_WITH", "WITH_EXCEPT_START", "SETUP_FINALLY")
               for _, op, _, _ in ops):
            return None
    if require_loop and not any(
        op in ("FOR_ITER", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT", "MAKE_FUNCTION")
        or (op == "LOAD_GLOBAL" and (
            argval in ("sum", "max", "min", "any", "all", "zip", "enumerate", "map", "filter")
            or (argval and argval == code.co_name)
        ))
        for _, op, _, argval in ops
    ):
        return None
    return ops, offset_to_idx, ret_pc


def _raise_exits(ops):
    """Find conditional fall-through blocks ending in an explicit raise."""
    if not any(op == "RAISE_VARARGS" for _, op, _, _ in ops):
        return ()
    exits = set()
    start = None
    for i, (_, op, _, target) in enumerate(ops):
        if (op == "RAISE_VARARGS" and start is not None and i + 1 < len(ops)
                and ops[start - 1][3] == ops[i + 1][0]):
            exits.add(start)
        if op.startswith("POP_JUMP"):
            start = i + 1
        elif "JUMP" in op or op in ("RETURN_VALUE", "FOR_ITER", "RAISE_VARARGS"):
            start = None
    return exits


def _prefix_assignment(ops, i):
    """Check the entire destination before deferring a reversed slice."""
    # Only a local, an omitted lower bound and a pure integer expression.
    if (i+2 < len(ops) and ops[i][1] == "LOAD_FAST" and ops[i+1][1] == "LOAD_CONST"
            and type(ops[i+1][3]) is slice and ops[i+2][1] == "STORE_SUBSCR"):
        return True
    if (i+3 >= len(ops) or ops[i][1] != "LOAD_FAST" or ops[i+1][1] != "LOAD_CONST"
            or ops[i+1][3] is not None or ops[i+2][1] not in ("LOAD_FAST", "LOAD_CONST")):
        return False
    return ops[i+3][1] == "STORE_SLICE" or (
        i+5 < len(ops) and ops[i+3][1] in ("LOAD_FAST", "LOAD_CONST")
        and ops[i+4][1:3] in (("BINARY_OP", 0), ("BINARY_OP", 10))
        and ops[i+5][1] == "STORE_SLICE")


def _private_copy_target(ops, name):
    """Only allow uses which cannot save a reference to the old list."""
    for i, (_, op, _, nm) in enumerate(ops):
        if nm != name or op == "STORE_FAST":
            continue
        if op != "LOAD_FAST" or i + 2 >= len(ops) or ops[i+1][1] not in ("LOAD_FAST", "LOAD_CONST"):
            return False
        if ops[i+2][1:3] == ("BINARY_OP", 26) or ops[i+2][1] == "STORE_SUBSCR":
            continue
        if (i + 5 < len(ops) and ops[i+2][1] == "LOAD_CONST" and ops[i+2][3] is None
                and ops[i+4][1] == "BUILD_SLICE" and ops[i+5][1:3] == ("BINARY_OP", 26)):
            continue
        if _prefix_assignment(ops, i):
            continue
        return False
    return True


def _relocate(prologue, body):
    """Convert local jump labels to instruction offsets after the constants."""
    shift = len(prologue)
    if shift + len(body) > STENCIL_MAX_INSTS:
        return None
    return tuple(prologue) + tuple(
        (op, a, b, dst, imm, target + shift if target >= 0 else 0)
        for op, a, b, dst, imm, target in body
    )


def _update_codes(code, guards):
    """Record helper identities in the same order the adapter validates."""
    helpers = tuple(v.__code__ for _, v in guards if type(v) is FunctionType)
    return (code, *helpers) if helpers else (code, None)


def _compile_stencil_impl(fn, code, decoded, frame, signature, allow_vdict, batch=None, *,
                          pack_records=(), direct_calls=None, private_lists=False, standalone=False, builders=None,
                          unpacked=(), widen=True, numeric_input=False):
    """Each attempt owns its type information and emitted instructions."""
    ops, offset_to_idx, ret_pc = decoded
    typed_lists = private_lists or direct_calls is not None
    inline_codes = {} if private_lists else None
    # Nested calls are confined to a closed program. The hosted guards
    # currently account for just one missing Python frame.
    inline_limit = 8 if standalone else (1 if private_lists else 2)
    active_helpers = set() if standalone else None
    private_containers = _LOCAL_ARRS + (T_EMPTY_LOCAL,)
    if standalone:
        private_containers += (T_VDICT, T_VSET, T_VOBJ, T_RECORDS, T_KEY_ARR, T_ROWS) + _PRIVATE_TEXT
    arg_names = unpacked or code.co_varnames[:code.co_argcount]
    nargs = len(arg_names)
    has_heap_writes = any(op in ("STORE_SUBSCR", "STORE_ATTR") for _, op, _, _ in ops)

    arg_kinds, field_names, callable_map = signature
    references = ST_ARG_REF_SEQ_RO in arg_kinds
    if references:
        if typed_lists or has_heap_writes or any(
                k not in (ST_ARG_REF_SEQ_RO, ST_ARG_PYOBJ) for k in arg_kinds):
            return None
        field_names = tuple(dict.fromkeys(value for _, op, arg, value in ops
                                          if op == "LOAD_ATTR" and not arg & 1))
        # Overwriting the frame's last reference to an argument can run
        # __del__ in the middle of an otherwise read-only traversal.
        if any(op in ("STORE_FAST", "DELETE_FAST", "LOAD_FAST_AND_CLEAR") and name in arg_names
               for _, op, _, name in ops):
            return None
    none_slot = None
    layouts = field_names if isinstance(field_names, dict) else {}
    obj_sources = {}
    pair_masks = set()
    if layouts:
        field_names = tuple(name for fields, _ in layouts.values() for name in fields)
        if len(layouts) > 1 and any(op == "STORE_ATTR" for _, op, _, _ in ops):
            return None  # separately packed lists can alias a writable object
    if len(field_names) > STENCIL_MAX_FIELDS:
        return None
    if ST_ARG_I64_ROWS in arg_kinds and any(
        k in (ST_ARG_I64_SEQ_RW, ST_ARG_F64_SEQ_RW, ST_ARG_PY_LIST, ST_ARG_DICT,
              ST_ARG_OBJ_F64_LIST) for k in arg_kinds
    ):
        return None  # a row might also be passed as a mutable argument
    field_index = {nm: idx for idx, nm in enumerate(field_names)}
    fn_globals = getattr(fn, "__globals__", None) or {}
    math_sqrt = math.sqrt

    next_slot = 0

    # Closed launcher plans can reuse dead slots after all branches have
    # been resolved. Keep hosted frames and their deopt locations unchanged.
    virtual_limit = STENCIL_MAX_SLOTS * (4 if standalone else 1)

    def alloc_slot(count=1):
        nonlocal next_slot
        if next_slot + count > virtual_limit:
            return None
        s = next_slot
        next_slot += count
        return s

    local_slot = {}
    local_type = {}
    arg_specs = []

    arg_guards = []

    for i in range(nargs):
        nm = arg_names[i]
        kind = arg_kinds[i]
        if kind == ST_ARG_I64:
            s = alloc_slot(1)
            if s is None:
                return None
            local_slot[nm] = s
            local_type[nm] = T_I64
            arg_specs.append((i, ST_ARG_I64, s))
        elif kind == ST_ARG_F64:
            s = alloc_slot(1)
            if s is None:
                return None
            local_slot[nm] = s
            local_type[nm] = T_F64
            arg_specs.append((i, ST_ARG_F64, s))
        elif kind == ST_ARG_ASCII_STR:
            s = alloc_slot(3)
            if s is None:
                return None
            local_slot[nm] = s
            local_type[nm] = T_STR
            arg_specs.append((i, ST_ARG_ASCII_STR, s))
        elif kind in (ST_ARG_F64_SEQ_RO, ST_ARG_F64_SEQ_RW, ST_ARG_I64_SEQ_RO, ST_ARG_I64_SEQ_RW):
            s = alloc_slot(2)
            if s is None:
                return None
            local_slot[nm] = s
            tmap = {
                ST_ARG_F64_SEQ_RO: T_F64_ARR_RO,
                ST_ARG_F64_SEQ_RW: T_F64_ARR_RW,
                ST_ARG_I64_SEQ_RO: T_I64_ARR_RO,
                ST_ARG_I64_SEQ_RW: T_I64_ARR_RW,
            }
            # The closed launcher decodes a Windows text argument to a
            # read-only column of Python code points, including non-BMP text.
            local_type[nm] = T_TEXT_INPUT if standalone and kind == ST_ARG_I64_SEQ_RO else tmap[kind]
            arg_specs.append((i, kind, s))
        elif kind == ST_ARG_I64_ROWS:
            s = alloc_slot(2)
            if s is None:
                return None
            local_slot[nm] = s
            local_type[nm] = T_I64_ROWS
            arg_specs.append((i, kind, s))
        elif kind == ST_ARG_OBJ_F64_LIST:
            if not field_names:
                return None
            s = alloc_slot(2)
            if s is None:
                return None
            local_slot[nm] = s
            local_type[nm] = T_OBJ_LIST
            obj_sources[s] = i
            arg_specs.append((i, ST_ARG_OBJ_F64_LIST, s))
        elif kind == ST_ARG_CALLABLE:
            cfn = callable_map.get(i)
            if cfn is None:
                return None
            s = alloc_slot(1)
            if s is None:
                return None
            if cfn in _MATH_BUILTIN_BY_OBJ:
                local_slot[nm] = _MATH_BUILTIN_BY_OBJ[cfn]
                local_type[nm] = T_GLOBAL
            else:
                local_slot[nm] = cfn
                local_type[nm] = T_PARAM_FN
            arg_guards.append((len(arg_specs), cfn))
            arg_specs.append((i, ST_ARG_CALLABLE, s))
        elif kind == ST_ARG_INT_SET:
            s = alloc_slot(3)
            if s is None:
                return None
            local_slot[nm] = s
            local_type[nm] = T_INT_SET
            arg_specs.append((i, ST_ARG_INT_SET, s))
        elif kind == ST_ARG_REF_SEQ_RO:
            # Data pointer, checked extent, original owner and Py_None.
            s = alloc_slot(4)
            if s is None:
                return None
            none_slot = s + 3
            local_slot[nm] = s
            local_type[nm] = T_REF_SEQ
            arg_specs.append((i, kind, s))
        elif kind == ST_ARG_PYOBJ_LIST:
            s = alloc_slot(2)
            if s is None:
                return None
            local_slot[nm] = s
            local_type[nm] = T_PYOBJ_LIST
            arg_specs.append((i, ST_ARG_PYOBJ_LIST, s))
        elif kind == ST_ARG_EXACT_TYPE:
            s = alloc_slot(1)
            if s is None:
                return None
            local_slot[nm] = s
            local_type[nm] = T_EXACT_TYPE_SLOT
            arg_specs.append((i, ST_ARG_EXACT_TYPE, s))
        elif kind == ST_ARG_DICT:
            s = alloc_slot(1)
            if s is None:
                return None
            local_slot[nm] = s
            local_type[nm] = T_PY_DICT
            arg_specs.append((i, ST_ARG_DICT, s))
        elif kind == ST_ARG_PY_LIST:
            s = alloc_slot(1)
            if s is None:
                return None
            local_slot[nm] = s
            local_type[nm] = T_PY_LIST
            arg_specs.append((i, ST_ARG_PY_LIST, s))
        elif kind == ST_ARG_PYOBJ:
            s = alloc_slot(1)
            if s is None:
                return None
            local_slot[nm] = s
            local_type[nm] = T_REF if references else T_PYOBJ
            arg_specs.append((i, ST_ARG_PYOBJ, s))
        else:
            return None

    _may_mut_dict = any(op == "STORE_SUBSCR" for _, op, _, _ in ops)
    _may_mut_list = any((op == "LOAD_ATTR" and av == "append") or op == "STORE_SUBSCR" for _, op, _, av in ops)
    caller_mut_slots = {
        st_s for _, kind, st_s in arg_specs
        if (kind == ST_ARG_DICT and _may_mut_dict) or (kind == ST_ARG_PY_LIST and _may_mut_list)
    }
    has_caller_mut = bool(caller_mut_slots)
    # Partial OSR resumes after visible container mutations. Shadow writes
    # commit only on native return and cannot be carried across that resume.
    if has_caller_mut and any(
        kind in (ST_ARG_F64_SEQ_RW, ST_ARG_I64_SEQ_RW, ST_ARG_OBJ_F64_LIST)
        for _, kind, _ in arg_specs
    ):
        return None
    var_to_py_slot = {nm: idx for idx, nm in enumerate(code.co_varnames)}
    init_arg_slots = dict(local_slot)
    scalar_origins = None
    borrowed_scalars = {}

    def original_scalar(slot):
        """A scalar slot alone is insufficient evidence of Python identity.

        STORE_FAST can reuse the argument's slot, even for an equal value.
        Only rely on the original object when no path rebinds the name.
        """
        nonlocal scalar_origins
        if scalar_origins is None:
            rebound = {name for _, op, _, name in ops
                       if op in ("STORE_FAST", "DELETE_FAST", "LOAD_FAST_AND_CLEAR")}
            scalar_origins = {s: py for py, kind, s in arg_specs
                              if kind in (ST_ARG_I64, ST_ARG_F64)
                              and arg_names[py] not in rebound}
        return scalar_origins.get(slot)

    def borrow_scalar(slot, py):
        # A separate read-only binding is needed only on a resume stack.
        if slot not in borrowed_scalars:
            obj = alloc_slot()
            if obj is None or len(arg_specs) >= 16:
                return None
            arg_specs.append((py, ST_ARG_PYOBJ, obj))
            borrowed_scalars[slot] = obj
        return borrowed_scalars[slot]

    deopts = []  # (pc, locs_tuple, stks_tuple)
    loop_hdr_osr = {}  # for_iter_idx -> deopt_id
    all_args_i64 = (not unpacked and nargs in (1, 2) and all(k == ST_ARG_I64 for k in arg_kinds))
    # Interpreter resume PC for each top-level op (includes EXTENDED_ARG prefixes; None for split halves).
    idx_start_pc = {}
    for _o, _j in offset_to_idx.items():
        if _j not in idx_start_pc or _o < idx_start_pc[_j]:
            idx_start_pc[_j] = _o

    def resume_pc(i):
        if i < 0 or i >= len(ops):
            return None
        if i > 0 and ops[i][0] == ops[i - 1][0]:
            return None
        return idx_start_pc.get(i)

    # Constant pool: (typ, bits) -> slot (initialized once in prologue!)
    const_slots = {}
    const_inits = []
    f64_const_val = {}
    i64_const_val = {}
    vlit_slots = {}
    # Observation byte 1 certifies that no constant embeds an address.
    # This is opt-in and independent of per-call result feedback.
    obs_buf = bytearray(8)
    obs_buf[1] = 1

    def get_vlit_slot(obj):
        key = (type(obj), id(obj))
        s = vlit_slots.get(key)
        if s is not None:
            return s
        s = alloc_slot(2)
        if s is None:
            return None
        obs_buf[1] = 0
        ptr = id(obj) + (40 if type(obj) is str else 32)
        const_inits.append((ST_CONST_I64, s, _i64_bits(ptr)))
        const_inits.append((ST_CONST_I64, s + 1, _i64_bits(len(obj))))
        vlit_slots[key] = s
        return s

    def get_const_slot(typ, bits):
        key = (typ, bits)
        s = const_slots.get(key)
        if s is not None:
            return s
        s = alloc_slot(1)
        if s is None:
            return None
        const_slots[key] = s
        const_inits.append((ST_CONST_I64 if typ == T_I64 else ST_CONST_F64, s, bits))
        if typ == T_F64:
            f64_const_val[s] = struct.unpack("<d", struct.pack("<Q", bits))[0]
        elif typ == T_I64:
            i64_const_val[s] = struct.unpack("<q", struct.pack("<Q", bits & 0xFFFFFFFFFFFFFFFF))[0]
        return s

    temp_slots = {}

    def get_temp_slot(key, live_stack=None):
        live = set()
        if live_stack:
            for st_t, st_v in live_stack:
                if st_t in (T_I64, T_F64, T_CHAR, T_KEY, T_OBJ_PTR, T_PYOBJ, T_BOOL, T_REF):
                    live.add(st_v)
                elif st_t in (T_COMPLEX, T_I64_PAIR):
                    live.add(st_v[0])
                    live.add(st_v[1])
                elif st_t == T_VTUP:
                    for _et, _ev in st_v:
                        if _et in (T_I64, T_F64, T_BOOL, T_CHAR, T_REF):
                            live.add(_ev)
                elif st_t == T_SEQ_SLICE:
                    live.add(st_v[2])
                    live.add(st_v[3])
                elif st_t in (T_VSTR, T_VBYTES):
                    live.add(st_v)
                    live.add(st_v + 1)
                elif st_t == T_VOBJ:
                    for _et, _ev in st_v[2]:
                        if _et in (T_I64, T_F64, T_BOOL, T_CHAR, T_REF):
                            live.add(_ev)
        k = key
        n = 0
        while True:
            s = temp_slots.get(k)
            if s is None:
                s = alloc_slot(1)
                if s is None:
                    return None
                temp_slots[k] = s
                return s
            if s not in live:
                return s
            n += 1
            k = (key, n)

    guard_flags = ST_GUARD_BATCH_BUFFERS if batch is not None else 0
    global_guards = {}  # name -> expected obj
    mguards = {}        # (mod, attr_name) -> expected obj
    constructor_guards = {}
    plain_records = set()
    deferred_lists = []
    dirty_field_mask = 0
    local_arr_slots = []
    boxed_returns = []
    widened = []
    # A first append can happen through another local or an inlined
    # parameter. All such names refer to the same descriptor slot.
    empty_list_types = {} if typed_lists else None
    record_lists = {} if standalone else None
    text_columns = {} if standalone else None

    def text_width(text):
        return text + 1 if isinstance(text, int) else get_const_slot(T_I64, len(text))

    def text_column(text):
        # A private array of code points is shared across all copies and
        # all traversals. Each iterator has its own cursor and repeat count.
        if isinstance(text, int):
            return text  # pre-bound argv descriptor
        if text not in text_columns:
            if len(text) > 512 or len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                return None
            base = alloc_slot(2)
            zero = get_const_slot(T_I64, 0)
            char = alloc_slot(1)
            if base is None or zero is None or char is None:
                return None
            add_local_array(base, T_I64)
            text_columns[text] = base, zero, char
        return text_columns[text][0]

    def add_local_array(slot, element):
        # The hosted adapter needs just the base slot. The standalone linker
        # also verifies the element type at each borrowed call boundary.
        if not typed_lists:
            local_arr_slots.append(slot)
        else:
            kind = ST_ARG_I64_SEQ_RW if element == T_I64 else ST_ARG_F64_SEQ_RW
            local_arr_slots.append((slot, kind))

    synth_fb = {}
    extra_fbs = {}
    synth_calls = {}  # bytecode_offset -> callable obj (for Tier-2 higher-order specialization)
    seq_subscrs = []  # (bytecode_offset, py_arg_slot, is_store)
    slot_to_py_arg = {st_s: py_s for py_s, kind, st_s in arg_specs
                      if kind in (ST_ARG_F64_SEQ_RO, ST_ARG_F64_SEQ_RW, ST_ARG_I64_SEQ_RO, ST_ARG_I64_SEQ_RW, ST_ARG_OBJ_F64_LIST, ST_ARG_PYOBJ_LIST)}
    backedges = []

    def add_deopt(pc, c_lslot, c_ltype, stk_items):
        if pc is None or len(deopts) >= 16:
            return None
        locs = []
        for nm, st_s in c_lslot.items():
            py_s = var_to_py_slot.get(nm)
            if py_s is None:
                continue
            # Unmodified argument slots are already intact in frame->localsplus.
            if nm in init_arg_slots and init_arg_slots[nm] == st_s and c_ltype.get(nm) in (
                T_F64_ARR_RO, T_I64_ARR_RO, T_PYOBJ_LIST, T_PY_LIST, T_PY_DICT, T_INT_SET, T_STR, T_OBJ_LIST,
                T_EXACT_TYPE_SLOT, T_PARAM_FN, T_GLOBAL,
            ):
                continue
            lt = c_ltype.get(nm)
            if lt in (T_I64, T_F64) and original_scalar(st_s) == py_s:
                continue
            if lt not in _OSR_VALUES:
                return None
            locs.append((py_s, st_s, _OSR_VALUES[lt]))
        if len(locs) > 16:
            return None
        stks = []
        for st_t, st_v in stk_items:
            if st_t in _OSR_VALUES:
                kind = _OSR_VALUES[st_t]
                py = original_scalar(st_v) if st_t in (T_I64, T_F64) else None
                if py is not None:
                    st_v = borrow_scalar(st_v, py)
                    if st_v is None:
                        return None
                    kind = ST_OSR_PYOBJ
                stks.append((kind, st_v, 0, 0))
            elif st_t == T_RANGE:
                s_cur, s_stop, _ = st_v
                stks.append((ST_OSR_RANGE_ITER, s_cur, s_stop, 255))
            elif st_t == T_RANGE_STEP:
                s_cs, s_step = st_v
                stks.append((ST_OSR_RANGE_ITER, s_cs, s_cs + 1, s_step))
            elif st_t == T_PYOBJ_ITER:
                arr_s, cur_s = st_v
                py_s = slot_to_py_arg.get(arr_s)
                if py_s is None:
                    return None
                stks.append((ST_OSR_LIST_ITER, py_s, cur_s, 0))
            else:
                return None
        if len(stks) > 4:
            return None
        did = len(deopts)
        deopts.append((pc, tuple(locs), tuple(stks)))
        return did

    def add_gguard(name, obj):
        prev = global_guards.get(name)
        if prev is not None:
            return prev is obj
        if len(global_guards) >= STENCIL_MAX_GGUARDS:
            return False
        global_guards[name] = obj
        return True

    def add_mguard(mod, attr, obj):
        key = (mod, attr)
        prev = mguards.get(key)
        if prev is not None:
            return prev is obj
        if len(mguards) >= STENCIL_MAX_GGUARDS:
            return False
        mguards[key] = obj
        return True

    body_ir = []
    vobj_mutated_slots = set()
    vobj_aliased_slots = set()
    vdict_safe_locals = set()
    iterated_locals = set()
    if allow_vdict and not has_caller_mut:
        _created_dc = set()
        _escaped_dc = set()
        _nops = len(ops)
        for _i, (_, _op, _arg, _av) in enumerate(ops):
            if _op == "BUILD_MAP" and _i + 1 < _nops and ops[_i + 1][1] == "STORE_FAST":
                _created_dc.add(ops[_i + 1][3])
            elif (_op == "CALL" and _arg == 0 and _i >= 1 and ops[_i - 1][1] == "LOAD_GLOBAL"
                  and ops[_i - 1][3] in ("dict", "set") and _i + 1 < _nops and ops[_i + 1][1] == "STORE_FAST"):
                _created_dc.add(ops[_i + 1][3])
        if _created_dc:
            for _i, (_, _op, _arg, _av) in enumerate(ops):
                if _op == "LOAD_FAST" and _av in _created_dc:
                    _nxt = ops[_i + 1][1] if _i + 1 < _nops else None
                    if _nxt == "GET_ITER":
                        iterated_locals.add(_av)
                    elif _nxt in ("RETURN_VALUE", "STORE_FAST", "BUILD_TUPLE", "BUILD_LIST"):
                        _escaped_dc.add(_av)
                    elif _nxt in ("CALL", "CALL_KW"):
                        _is_len = (_i >= 1 and ops[_i - 1][1] == "LOAD_GLOBAL" and ops[_i - 1][3] == "len"
                                   and ops[_i + 1][2] == 1)
                        if not _is_len:
                            _escaped_dc.add(_av)
                    elif _nxt == "STORE_SUBSCR" and _i >= 2 and ops[_i - 2][1] == "LOAD_FAST" and ops[_i - 2][3] != _av:
                        _escaped_dc.add(_av)
            _cand = sorted(_created_dc - _escaped_dc)
            if len(_cand) <= 4:
                vdict_safe_locals.update(_cand)
    dict_val_type = {}
    dict_key_type = {}
    key_pattern = None
    literal_keys = {}

    def string_key(kind, value):
        # A fixed prefix and suffix around one canonical decimal field
        # give an injective encoding. Do not expose it as a Python number.
        nonlocal key_pattern
        if kind == T_KEY:
            return value
        if kind == T_PRINT_PARTS:
            fields = [i for i, p in enumerate(value) if isinstance(p, tuple)]
            if len(fields) != 1 or literal_keys:
                return None
            i = fields[0]
            typ, slot, precision = value[i]
            pattern = ("".join(value[:i]), "".join(value[i + 1:]))
            if typ != T_I64 or precision or key_pattern not in (None, pattern):
                return None
            key_pattern = pattern
            return slot
        if kind != T_CONST_VSTR:
            return None
        if key_pattern is None:
            return get_const_slot(T_I64, literal_keys.setdefault(value, len(literal_keys)))
        prefix, suffix = key_pattern
        if not value.startswith(prefix) or not value.endswith(suffix):
            return None
        digits = value[len(prefix):len(value) - len(suffix)]
        if not 1 <= len(digits) <= 20:
            return None
        try:
            number = int(digits)
        except ValueError:
            return None
        if str(number) != digits or not -(1 << 63) <= number < (1 << 63):
            return None
        return get_const_slot(T_I64, _i64_bits(number))

    def map_key(base, kind, value):
        if not standalone:
            return value if kind == T_I64 else None
        domain = T_I64 if kind == T_I64 else T_KEY
        if dict_key_type.setdefault(base, domain) != domain:
            return None
        return value if domain == T_I64 else string_key(kind, value)

    def reference_slot(kind, slot):
        # A view's data pointer and its Python owner are distinct words.
        return slot + 2 if kind == T_REF_SEQ else slot

    def element_kind(kind):
        if kind == T_REF_SEQ:
            return T_REF
        if kind == T_KEY_ARR:
            return T_KEY
        return T_F64 if kind in _F64_ARRS else T_I64

    has_float_ctx_outer = any(type(c) is float for c in code.co_consts)
    object_key_writes = set()
    if has_caller_mut:
        # Object-key stores currently accept only integer values. A float
        # accumulator elsewhere must not change a counter read to a float.
        for j, (_, op, _, _) in enumerate(ops):
            if j >= 2 and op == "STORE_SUBSCR" and ops[j-2][1] == "LOAD_FAST":
                target = ops[j-2][3]
                if local_type.get(target) == T_PY_DICT:
                    object_key_writes.add(local_slot[target])
    if frame is not None:
        _fl = frame.f_locals
        for _i, _nm in enumerate(code.co_varnames[:nargs]):
            if _i < len(arg_kinds) and arg_kinds[_i] == ST_ARG_DICT and _nm in _fl:
                _dv = _fl[_nm]
                if type(_dv) is dict and len(_dv) > 0:
                    _v0 = next(iter(_dv.values()))
                    if type(_v0) is float:
                        dict_val_type[local_slot[_nm]] = T_F64
                    elif type(_v0) is int:
                        dict_val_type[local_slot[_nm]] = T_I64

    def compile_body(c_ops, c_off_to_idx, c_local_slot, c_local_type, *,
                     depth=0, fb_dict=None, record_be=True, inline_ret_slot=None,
                     yield_cb=None, freevars=None,
                     idx_start=0, idx_end=None, init_stack=(),
                     continue_op=None, outer_jump_cb=None,
                     is_genexpr=False, row_builders=None, recursive=None):
        nonlocal guard_flags, dirty_field_mask, ret_pc
        if idx_end is None:
            idx_end = len(c_ops)
        range_alloc = {}
        iter_alloc = {}
        for_item_slot = {}
        for_idx_slot = {}
        record_loop_locals = {}
        ephemeral_vstr_slots = set()
        op_to_ir_start = {}
        entry_stacks = {idx_start: tuple(init_stack)}
        pending_jumps = []
        continue_jumps = []
        inline_ret_jumps = []
        inline_ret_type = None
        stack = None

        hosted_lists = private_lists and not standalone
        fresh_lists = {}

        def private_map_target(idx, *, is_set=False):
            if idx + 1 >= idx_end or c_ops[idx + 1][1] != "STORE_FAST":
                return False
            # Closed programs can only borrow handles across inlined calls.
            # They cannot return a map, save an alias or iterate a set.
            name = c_ops[idx + 1][3]
            return standalone or (depth == 0 and name in vdict_safe_locals
                                  and not (is_set and name in iterated_locals))

        def emit(st_id, sa=0, sb=0, sd=0, imm=0, target_op=None):
            idx_ir = len(body_ir)
            if st_id == ST_OBJ_ELEM and layouts:
                source = obj_sources.get(sa)
                if source not in layouts or obj_sources.setdefault(sd, source) != source:
                    # A reused pointer slot cannot name two different layouts.
                    obj_sources[sd] = None
                else:
                    imm = len(layouts[source][0]) * 8
            body_ir.append([st_id, sa * 8, sb * 8, sd * 8, imm, -1])
            if target_op is not None:
                pending_jumps.append((idx_ir, target_op))
            return idx_ir

        def record_target_stack(target_idx, stack_tuple):
            prev = entry_stacks.get(target_idx)
            if prev is None:
                entry_stacks[target_idx] = stack_tuple
                return True
            return prev == stack_tuple

        def emit_jump(st_id, target_idx, stack_tuple, sa=0, sb=0, sd=0, imm=0):
            if continue_op is not None and target_idx == continue_op:
                ir_idx = emit(st_id, sa=sa, sb=sb, sd=sd, imm=imm)
                continue_jumps.append(ir_idx)
                return True
            if idx_start <= target_idx < idx_end:
                if not record_target_stack(target_idx, stack_tuple):
                    return False
                emit(st_id, sa=sa, sb=sb, sd=sd, imm=imm, target_op=target_idx)
                return True
            if outer_jump_cb is not None and target_idx >= idx_end:
                ir_idx = emit(st_id, sa=sa, sb=sb, sd=sd, imm=imm)
                return outer_jump_cb(ir_idx, target_idx, stack_tuple)
            return False

        def emit_truthy_jump(top_t, top_v, is_true, target_idx, stack_tuple):
            if top_t == T_CMP:
                cmp_str, ls, rs, etyp = top_v
                if etyp == T_I64:
                    st = _I_CMP[cmp_str] if is_true else _I_CMP_NEG[cmp_str]
                    return emit_jump(st, target_idx, stack_tuple, sa=ls, sb=rs)
                st = _F_CMP[cmp_str]
                if is_true:
                    return emit_jump(st, target_idx, stack_tuple, sa=ls, sb=rs)
                br_idx = len(body_ir)
                body_ir.append([st, ls * 8, rs * 8, 0, 0, br_idx + 2])
                return emit_jump(ST_JMP, target_idx, stack_tuple)
            if top_t in (T_I64, T_BOOL):
                zero_s = get_const_slot(T_I64, 0)
                if zero_s is None:
                    return False
                st = ST_BR_INE if is_true else ST_BR_IEQ
                return emit_jump(st, target_idx, stack_tuple, sa=top_v, sb=zero_s)
            if top_t == T_F64:
                fzero_s = get_const_slot(T_F64, 0)
                if fzero_s is None:
                    return False
                st = ST_BR_FNE if is_true else ST_BR_FEQ
                return emit_jump(st, target_idx, stack_tuple, sa=top_v, sb=fzero_s)
            if top_t in (T_VSTR, T_VBYTES):
                zero_s = get_const_slot(T_I64, 0)
                if zero_s is None:
                    return False
                st = ST_BR_INE if is_true else ST_BR_IEQ
                return emit_jump(st, target_idx, stack_tuple, sa=top_v + 1, sb=zero_s)
            if top_t == T_PYOBJ:
                zero_s = get_const_slot(T_I64, 0)
                bs = get_temp_slot(("tb", depth, len(stack_tuple)), stack_tuple)
                if zero_s is None or bs is None:
                    return False
                emit(ST_CALL_HELPER, sa=top_v, sd=bs, imm=ST_HELPER_TO_BOOL_PYOBJ)
                st = ST_BR_INE if is_true else ST_BR_IEQ
                return emit_jump(st, target_idx, stack_tuple, sa=bs, sb=zero_s)
            return False

        def emit_truthy_raw(top_t, top_v, is_true, out_jumps):
            if top_t == T_CMP:
                cmp_str, ls, rs, etyp = top_v
                if etyp == T_I64:
                    st = _I_CMP[cmp_str] if is_true else _I_CMP_NEG[cmp_str]
                    out_jumps.append(emit(st, sa=ls, sb=rs))
                    return True
                st = _F_CMP[cmp_str]
                if is_true:
                    out_jumps.append(emit(st, sa=ls, sb=rs))
                    return True
                br_idx = len(body_ir)
                body_ir.append([st, ls * 8, rs * 8, 0, 0, br_idx + 2])
                out_jumps.append(emit(ST_JMP))
                return True
            if top_t in (T_I64, T_BOOL):
                zero_s = get_const_slot(T_I64, 0)
                if zero_s is None:
                    return False
                st = ST_BR_INE if is_true else ST_BR_IEQ
                out_jumps.append(emit(st, sa=top_v, sb=zero_s))
                return True
            if top_t == T_F64:
                fzero_s = get_const_slot(T_F64, 0)
                if fzero_s is None:
                    return False
                st = ST_BR_FNE if is_true else ST_BR_FEQ
                out_jumps.append(emit(st, sa=top_v, sb=fzero_s))
                return True
            return False

        def run_genexpr(gen_info, on_yield):
            if depth >= 6 or gen_info[3]:
                return False
            gen_info[3] = True
            gen_code, iter_item, fv_map, _ = gen_info
            g_ops, g_o2i, g_ret = _expand_bytecode(gen_code, is_genexpr=True)
            if not g_ops or g_ret is None:
                return False
            g_lslot = {".0": iter_item[1]}
            g_ltype = {".0": iter_item[0]}
            ok_g, _ = compile_body(
                g_ops, g_o2i, g_lslot, g_ltype,
                depth=depth + 1, fb_dict=None, record_be=False,
                inline_ret_slot=inline_ret_slot,
                yield_cb=on_yield, freevars=fv_map, is_genexpr=True,
            )
            return ok_g

        def apply_unary_callable(fn_item, arg_t, arg_v, *, for_predicate=False):
            nonlocal guard_flags
            ft, fv = fn_item
            if ft == T_NONE and for_predicate:
                return (arg_t, arg_v)
            if ft == T_GLOBAL:
                if fv == "abs":
                    if arg_t not in (T_I64, T_F64):
                        return None
                    dst = alloc_slot(1)
                    if dst is None:
                        return None
                    guard_flags |= ST_GUARD_ABS
                    emit(ST_IABS if arg_t == T_I64 else ST_FABS, sa=arg_v, sd=dst)
                    return (arg_t, dst)
                if fv == "ord":
                    if arg_t != T_CHAR:
                        return None
                    guard_flags |= ST_GUARD_ORD
                    return (T_I64, arg_v)
                if fv == "sqrt" or fv in _MATH_1_IDS:
                    if arg_t not in (T_I64, T_F64):
                        return None
                    dst = alloc_slot(1)
                    if dst is None:
                        return None
                    src = arg_v
                    if arg_t == T_I64:
                        conv = alloc_slot(1)
                        if conv is None:
                            return None
                        emit(ST_I64_TO_F64, sa=arg_v, sd=conv)
                        src = conv
                    if fv == "sqrt":
                        emit(ST_FSQRT, sa=src, sd=dst)
                    else:
                        emit(ST_CALL_F64_1, sa=src, sd=dst, imm=_MATH_1_IDS[fv][0])
                    return (T_F64, dst)
                return None
            if ft in (T_LAMBDA, T_USER_FN):
                if ft == T_USER_FN:
                    cname, cfn = fv
                    ccode = cfn.__code__
                    if not add_gguard(cname, cfn):
                        return None
                    fv_map = None
                else:
                    ccode, citems = fv
                    fv_map = {nm: citems[k] for k, nm in enumerate(ccode.co_freevars)}
                if ccode.co_argcount != 1 or arg_t not in (T_I64, T_F64, T_BOOL, T_CHAR, T_OBJ_PTR):
                    return None
                in_ops, in_o2i, in_ret = _expand_bytecode(ccode)
                if not in_ops or in_ret is None:
                    return None
                ps = alloc_slot(1)
                if ps is None:
                    return None
                emit(ST_MOV, sa=arg_v, sd=ps)
                anm = ccode.co_varnames[0]
                in_lslot = {anm: ps}
                in_ltype = {anm: arg_t}
                if for_predicate:
                    ok_p, pred_res = compile_body(
                        in_ops, in_o2i, in_lslot, in_ltype,
                        depth=depth + 1, fb_dict=None, record_be=False,
                        inline_ret_slot="PREDICATE", freevars=fv_map,
                    )
                    if not ok_p or pred_res is None:
                        return None
                    return pred_res
                ret_slot = alloc_slot(1)
                if ret_slot is None:
                    return None
                ok_m, rtype = compile_body(
                    in_ops, in_o2i, in_lslot, in_ltype,
                    depth=depth + 1, fb_dict=None, record_be=False,
                    inline_ret_slot=ret_slot, freevars=fv_map,
                )
                if not ok_m or rtype not in (T_I64, T_F64, T_BOOL):
                    return None
                return (rtype, ret_slot)
            return None

        # A top-level closed helper can use the larger entry budget. The
        # same total slot, instruction and recursion limits still apply.
        writable = not depth and not typed_lists and any(
            k in (ST_ARG_I64_SEQ_RW, ST_ARG_F64_SEQ_RW) for k in arg_kinds)
        helper_budget = STENCIL_MAX_CODE if standalone and not depth else (512 if writable else 256)
        exits = () if typed_lists or has_caller_mut else _raise_exits(c_ops)
        fresh_record = None
        literal_records = {}

        def record_view(records, row):
            # Use column/row locations instead of copying fields. A nested
            # loop or independent subscript may refer to this same element.
            cls, fields, arrays = records
            return T_VOBJ, (cls, fields, tuple((typ, (base, row)) for typ, base in arrays))

        def append_fresh_record(records, record):
            cls, fields, values = record
            if isinstance(records, int):
                # The first append specializes the empty descriptor. Keep
                # its first column in place so all existing aliases agree.
                slot = records
                if slot not in record_lists:
                    if (slot in empty_list_types
                            or len(local_arr_slots) + len(fields) - 1 > STENCIL_MAX_LOCAL_ARRS):
                        return False
                    arrays = []
                    for i, (typ, _) in enumerate(values):
                        if typ not in (T_I64, T_F64):
                            return False
                        if i == 0:
                            base = slot
                            if typ == T_F64:
                                pos = local_arr_slots.index((slot, ST_ARG_I64_SEQ_RW))
                                local_arr_slots[pos] = (slot, ST_ARG_F64_SEQ_RW)
                        else:
                            base = alloc_slot(2)
                            if base is None:
                                return False
                            add_local_array(base, typ)
                        arrays.append((typ, base))
                    record_lists[slot] = (cls, fields, tuple(arrays))
                    empty_list_types[slot] = T_RECORDS
                records = record_lists[slot]
            if records[0] is not cls:
                return False
            for (expected, base), (typ, value) in zip(records[2], values):
                if expected != typ or isinstance(value, tuple):
                    return False
                emit(ST_LOCAL_APPEND, sa=base, sb=value)
            return True

        def pack_comprehension(producer):
            # The standalone path builds eagerly, including empty ranges.
            # A fresh record uses the same descriptor expansion as append.
            columns = []
            if standalone:
                if len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                    return None
                base = alloc_slot(2)
                zero = get_const_slot(T_I64, 0)
                if base is None or zero is None:
                    return None
                init = emit(ST_INIT_FILL, sa=base, sb=zero, sd=zero)
                source, value = producer.source
                if source == T_SEQ_ITER:
                    _, seq, cursor = value
                    stop, from_zero = seq + 1, True
                else:
                    cursor, stop, from_zero = value
                if from_zero:
                    emit(ST_MOV, sa=zero, sd=cursor)
                hdr = len(body_ir)
                stores = []

                def append_item(kind, value):
                    first = len(body_ir)
                    if columns or len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                        return False
                    if kind == T_VOBJ:
                        add_local_array(base, T_I64)
                        if not append_fresh_record(base, value):
                            return False
                        columns.append((T_RECORDS, record_lists[base]))
                    elif kind in (T_PRINT_PARTS, T_KEY, T_CONST_VSTR):
                        slot = string_key(kind, value)
                        if slot is None:
                            return False
                        add_local_array(base, T_I64)
                        emit(ST_LOCAL_APPEND, sa=base, sb=slot)
                        columns.append((T_KEY_ARR, base))
                    elif kind in (T_I64, T_F64):
                        add_local_array(base, kind)
                        emit(ST_LOCAL_APPEND, sa=base, sb=value)
                        columns.append((T_I64_ARR_LOCAL if kind == T_I64 else T_F64_ARR_LOCAL, base))
                    else:
                        return False
                    stores.extend(range(first, len(body_ir)))
                    return True

                if not emit_iterable_reduce((T_LISTCOMP_STREAM, producer), append_item) or not columns:
                    return None
                # range(stop) without a filter has an exact extent and
                # supplies the destination index. Use the same checked
                # fill and store operations as an explicit sized list.
                # Any control flow that can skip an append keeps growth.
                # Sequence iteration observes the current length at each
                # header. If the body resizes the source, grow the result.
                stable = source == T_RANGE or not any(
                    row[0] in (ST_LOCAL_APPEND, ST_LOCAL_POP, ST_LOCAL_CLEAR)
                    and row[1] == seq * 8 for row in body_ir[hdr:])
                if (from_zero and stable and body_ir[hdr][0] == ST_RANGE_NEXT and stores
                        and all(body_ir[j][0] == ST_LOCAL_APPEND for j in stores)
                        and all("JUMP" not in op and op != "FOR_ITER"
                                for _, op, _, _ in producer.ops[producer.start:producer.end - 1])):
                    body_ir[init][2] = stop * 8
                    for j in stores:
                        _, dest, item, _, _, _ = body_ir[j]
                        body_ir[j] = [ST_ARR_STORE, dest, body_ir[hdr][3], item, 0, 0]
                return columns[0]

            def append_record(kind, record):
                if kind != T_VOBJ or columns:
                    return False
                cls, fields, values = record
                if len(local_arr_slots) + len(fields) > STENCIL_MAX_LOCAL_ARRS:
                    return False
                if cls not in plain_records:
                    return False
                arrays = []
                for typ, value in values:
                    base = alloc_slot(2)
                    if base is None:
                        return False
                    add_local_array(base, typ)
                    arrays.append((typ, base))
                    emit(ST_CALL_HELPER, sa=base, sb=value, imm=ST_HELPER_LOCAL_APPEND)
                columns.append((cls, fields, tuple(arrays)))
                return True

            if not emit_iterable_reduce((T_LISTCOMP_STREAM, producer), append_record) or not columns:
                return None
            return T_RECORDS, columns[0]

        def emit_iterable_reduce(iter_item, on_elem):
            if depth >= 8:
                return False
            it_t, it_v = iter_item
            if it_t == T_GENEXPR:
                return run_genexpr(it_v, on_elem)
            if it_t == T_LISTCOMP_STREAM:
                if it_v.consumed:
                    return False
                it_v.consumed = True

                indexed = standalone and it_v.source[0] == T_SEQ_ITER

                def _on_lc_elem(et, es):
                    if indexed:
                        array_t, array_s, _ = it_v.source[1]
                        elem = alloc_slot(1)
                        if elem is None:
                            return False
                        emit(ST_ARR_LOAD, sa=array_s, sb=es, sd=elem)
                        et, es = element_kind(array_t), elem
                    ok_lc, _ = compile_body(
                        it_v.ops, it_v.indices, dict(it_v.slots), dict(it_v.types),
                        depth=depth + 1, fb_dict=None, record_be=False,
                        inline_ret_slot=inline_ret_slot,
                        yield_cb=on_elem, freevars=it_v.freevars,
                        idx_start=it_v.start, idx_end=it_v.end,
                        init_stack=((T_LISTCOMP_BUILD, None), (T_NONE, -1), (et, es)),
                        continue_op=it_v.header,
                    )
                    return ok_lc

                if indexed:
                    _, array_s, cursor = it_v.source[1]
                    source = T_RANGE, (cursor, array_s + 1, True)
                    return emit_iterable_reduce(source, _on_lc_elem)
                return emit_iterable_reduce(it_v.source, _on_lc_elem)
            if it_t == T_ENUM_STREAM:
                inner_iter, start_s = it_v
                idx_s = alloc_slot(1)
                one_s = get_const_slot(T_I64, 1)
                if idx_s is None or one_s is None:
                    return False
                emit(ST_MOV, sa=start_s, sd=idx_s)

                def _on_enum_elem(et, es):
                    if not on_elem(T_VTUP, ((T_I64, idx_s), (et, es))):
                        return False
                    emit(ST_IADD, sa=idx_s, sb=one_s, sd=idx_s)
                    return True

                return emit_iterable_reduce(inner_iter, _on_enum_elem)
            if it_t == T_MAP_STREAM:
                fn_item, inner_iter = it_v

                def _on_map_elem(et, es):
                    mapped = apply_unary_callable(fn_item, et, es, for_predicate=False)
                    if mapped is None:
                        return False
                    return on_elem(mapped[0], mapped[1])

                return emit_iterable_reduce(inner_iter, _on_map_elem)
            if it_t == T_FILTER_STREAM:
                fn_item, inner_iter = it_v

                def _on_filter_elem(et, es):
                    pred = apply_unary_callable(fn_item, et, es, for_predicate=True)
                    if pred is None:
                        return False
                    skip_jumps = []
                    if not emit_truthy_raw(pred[0], pred[1], False, skip_jumps):
                        return False
                    if not on_elem(et, es):
                        return False
                    after_pos = len(body_ir)
                    for sj in skip_jumps:
                        body_ir[sj][5] = after_pos
                    return True

                return emit_iterable_reduce(inner_iter, _on_filter_elem)
            if it_t == T_ZIP_STREAM:
                srcs = it_v
                zero_s = get_const_slot(T_I64, 0)
                if zero_s is None:
                    return False
                # Prepare cursor & elem slots for each zipped sequence/range/str/obj_list
                prep = []
                for st, sv in srcs:
                    es = alloc_slot(1)
                    if es is None:
                        return False
                    if st in _ALL_ARRS or st == T_REF_SEQ:
                        cs = alloc_slot(1)
                        if cs is None:
                            return False
                        emit(ST_MOV, sa=zero_s, sd=cs)
                        prep.append(("seq", sv, cs, es, element_kind(st)))
                    elif st == T_SEQ_ITER:
                        arr_t, arr_s, cs = sv
                        emit(ST_MOV, sa=zero_s, sd=cs)
                        prep.append(("seq", arr_s, cs, es, element_kind(arr_t)))
                    elif st == T_RANGE:
                        s_cur, s_stop, _ = sv
                        prep.append(("range", s_cur, s_stop, es, T_I64))
                    elif st == T_STR:
                        emit(ST_MOV, sa=zero_s, sd=sv + 1)
                        prep.append(("str", sv, sv + 2, es, T_CHAR))
                    elif st == T_STR_ITER:
                        emit(ST_MOV, sa=zero_s, sd=sv + 1)
                        prep.append(("str", sv, sv + 2, es, T_CHAR))
                    elif st == T_OBJ_LIST:
                        cs = alloc_slot(1)
                        ix = alloc_slot(1)
                        if cs is None or ix is None:
                            return False
                        emit(ST_MOV, sa=zero_s, sd=cs)
                        prep.append(("obj", sv, cs, es, ix))
                    else:
                        return False
                hdr = len(body_ir)
                exits = []
                vtup_elems = []
                for kind, a_s, b_s, e_s, extra in prep:
                    if kind == "seq":
                        exits.append(emit(ST_SEQ_NEXT, sa=a_s, sb=b_s, sd=e_s))
                        vtup_elems.append((extra, e_s))
                    elif kind == "range":
                        exits.append(emit(ST_RANGE_NEXT, sa=a_s, sb=b_s, sd=e_s))
                        vtup_elems.append((T_I64, e_s))
                    elif kind == "str":
                        exits.append(emit(ST_STR_NEXT, sa=a_s, sb=b_s, sd=e_s))
                        vtup_elems.append((T_CHAR, e_s))
                    elif kind == "obj":
                        exits.append(emit(ST_RANGE_NEXT, sa=b_s, sb=a_s + 1, sd=extra))
                        emit(ST_OBJ_ELEM, sa=a_s, sb=extra, sd=e_s, imm=len(field_names) * 8)
                        vtup_elems.append((T_OBJ_PTR, e_s))
                if not on_elem(T_VTUP, tuple(vtup_elems)):
                    return False
                emit(ST_POLL_BREAKER)
                j_back = emit(ST_JMP)
                body_ir[j_back][5] = hdr
                end_pos = len(body_ir)
                for ex in exits:
                    body_ir[ex][5] = end_pos
                return True
            if it_t in _ALL_ARRS or it_t in (T_SEQ_ITER, T_KEY_ARR, T_REF_SEQ):
                if it_t == T_SEQ_ITER:
                    arr_t, arr_s, cur_s = it_v
                else:
                    arr_t, arr_s = it_t, it_v
                    cur_s = alloc_slot(1)
                elem_s = alloc_slot(1)
                zero_s = get_const_slot(T_I64, 0)
                if cur_s is None or elem_s is None or zero_s is None:
                    return False
                emit(ST_MOV, sa=zero_s, sd=cur_s)
                hdr = len(body_ir)
                br_exit = emit(ST_SEQ_NEXT, sa=arr_s, sb=cur_s, sd=elem_s)
                elem_t = element_kind(arr_t)
                if not on_elem(elem_t, elem_s):
                    return False
                emit(ST_POLL_BREAKER)
                j_back = emit(ST_JMP)
                body_ir[j_back][5] = hdr
                body_ir[br_exit][5] = len(body_ir)
                return True
            if it_t == T_RANGE:
                s_cur, s_stop, _ = it_v
                elem_s = alloc_slot(1)
                if elem_s is None:
                    return False
                hdr = len(body_ir)
                br_exit = emit(ST_RANGE_NEXT, sa=s_cur, sb=s_stop, sd=elem_s)
                if not on_elem(T_I64, elem_s):
                    return False
                emit(ST_POLL_BREAKER)
                j_back = emit(ST_JMP)
                body_ir[j_back][5] = hdr
                body_ir[br_exit][5] = len(body_ir)
                return True
            if it_t in (T_STR, T_STR_ITER):
                elem_s = alloc_slot(1)
                zero_s = get_const_slot(T_I64, 0)
                if elem_s is None or zero_s is None:
                    return False
                emit(ST_MOV, sa=zero_s, sd=it_v + 1)
                hdr = len(body_ir)
                br_exit = emit(ST_STR_NEXT, sa=it_v, sb=it_v + 2, sd=elem_s)
                if not on_elem(T_CHAR, elem_s):
                    return False
                emit(ST_POLL_BREAKER)
                j_back = emit(ST_JMP)
                body_ir[j_back][5] = hdr
                body_ir[br_exit][5] = len(body_ir)
                return True
            if it_t in (T_OBJ_LIST, T_OBJ_ITER):
                if it_t == T_OBJ_ITER:
                    list_s, cur_s = it_v
                else:
                    list_s = it_v
                    cur_s = alloc_slot(1)
                idx_s = alloc_slot(1)
                elem_s = alloc_slot(1)
                zero_s = get_const_slot(T_I64, 0)
                if cur_s is None or idx_s is None or elem_s is None or zero_s is None:
                    return False
                emit(ST_MOV, sa=zero_s, sd=cur_s)
                hdr = len(body_ir)
                br_exit = emit(ST_RANGE_NEXT, sa=cur_s, sb=list_s + 1, sd=idx_s)
                emit(ST_OBJ_ELEM, sa=list_s, sb=idx_s, sd=elem_s, imm=len(field_names) * 8)
                if not on_elem(T_OBJ_PTR, elem_s):
                    return False
                emit(ST_POLL_BREAKER)
                j_back = emit(ST_JMP)
                body_ir[j_back][5] = hdr
                body_ir[br_exit][5] = len(body_ir)
                return True
            return False

        frozen_lc_vars = set()
        join_slots = {}
        need_osr_after_store = False
        need_osr_after_pop = False

        for idx in range(idx_start, idx_end):
            off, op, arg, argval = c_ops[idx]
            op_to_ir_start[idx] = len(body_ir)

            if idx in entry_stacks:
                if stack is None:
                    stack = list(entry_stacks[idx])
                elif tuple(stack) != entry_stacks[idx]:
                    incoming = entry_stacks[idx]
                    if (idx not in join_slots or not stack or tuple(stack[:-1]) != incoming[:-1]
                            or stack[-1][0] != incoming[-1][0]):
                        return False, None
                    # Only the fallthrough edge executes this copy.
                    emit(ST_MOV, sa=stack[-1][1], sd=join_slots[idx])
                    op_to_ir_start[idx] = len(body_ir)
                    stack = list(incoming)
            elif stack is None:
                continue

            if idx in exits:
                # Exit before constructing the exception. Python executes
                # the entire branch, including arguments with side effects.
                emit(ST_DEOPT)
                stack = None
                continue

            if literal_records:
                # A packed row may only consume a constructor that has never
                # left its original stack position or acquired another owner.
                if idx in entry_stacks or op in ("COPY", "SWAP"):
                    literal_records.clear()
                else:
                    literal_records = {i: v for i, v in literal_records.items()
                                       if i < len(stack) and stack[i] is v}

            if len(body_ir) >= STENCIL_MAX_INSTS - 32:
                return False, None

            if op in ("NOP", "PUSH_NULL"):
                continue

            elif op == "LOAD_CONST":
                tv = type(argval)
                if tv is int:
                    if -(1 << 63) <= argval < (1 << 63):
                        cs = get_const_slot(T_I64, _i64_bits(argval))
                        if cs is None:
                            return False, None
                        stack.append((T_I64, cs))
                    else:
                        return False, None
                elif tv is float:
                    cs = get_const_slot(T_F64, _f64_bits(argval))
                    if cs is None:
                        return False, None
                    stack.append((T_F64, cs))
                elif tv is bool:
                    cs = get_const_slot(T_I64, 1 if argval else 0)
                    if cs is None:
                        return False, None
                    stack.append((T_BOOL, cs))
                elif tv is complex:
                    re_s = get_const_slot(T_F64, _f64_bits(argval.real))
                    im_s = get_const_slot(T_F64, _f64_bits(argval.imag))
                    if re_s is None or im_s is None:
                        return False, None
                    stack.append((T_COMPLEX, (re_s, im_s)))
                elif tv is str and (standalone or argval.isascii()):
                    stack.append((T_CONST_VSTR, argval))
                elif tv is bytes:
                    stack.append((T_CONST_VBYTES, argval))
                elif (tv is slice and argval.step is None
                      and (argval.start is None or type(argval.start) is int)
                      and (argval.stop is None or type(argval.stop) is int)):
                    stack.append((T_CONST_SLICE, (argval.start, argval.stop)))
                elif argval is None:
                    stack.append((T_REF, none_slot) if references else (T_NONE, -1))
                elif standalone and tv is tuple and 1 <= len(argval) <= 4 and all(
                        type(x) in (int, float) for x in argval):
                    fields = []
                    for x in argval:
                        if type(x) is int and not -(1 << 63) <= x < (1 << 63):
                            return False, None
                        kind = T_I64 if type(x) is int else T_F64
                        slot = get_const_slot(kind, _i64_bits(x) if kind == T_I64 else _f64_bits(x))
                        if slot is None:
                            return False, None
                        fields.append((kind, slot))
                    stack.append((T_VTUP, tuple(fields)))
                elif tv is tuple and len(argval) > 0 and all(type(x) is str for x in argval):
                    stack.append((T_CONST_KWNAMES, argval))
                elif (tv is CodeType and (
                      ((argval.co_flags & 0x20) and argval.co_name == "<genexpr>"
                       and not (argval.co_flags & 0x28C) and not argval.co_kwonlyargcount)
                      or (argval.co_name == "<lambda>" and not (argval.co_flags & 0x2AC)
                          and argval.co_argcount == 1 and not argval.co_kwonlyargcount
                          and not argval.co_exceptiontable)
                      ) and len(argval.co_code) <= STENCIL_MAX_CODE):
                    stack.append((T_CODE, argval))
                else:
                    return False, None

            elif op == "LOAD_FAST" or (standalone and depth == 0 and op == "LOAD_FAST_CHECK"):
                nm = argval
                if op == "LOAD_FAST_CHECK":
                    # After PEP 709 restores a shadowed local, CPython can
                    # still request a checked read. Only accept a definite
                    # binding in the entry block. A loop may run zero times.
                    bound = nm in code.co_varnames[:code.co_argcount]
                    for _, prev, _, name in c_ops[:idx]:
                        if "JUMP" in prev or prev in ("FOR_ITER", "LOAD_FAST_AND_CLEAR"):
                            break
                        if prev == "STORE_FAST" and name == nm:
                            bound = True
                    if not bound or any(prev == "DELETE_FAST" and name == nm
                                        for _, prev, _, name in c_ops[:idx]):
                        return False, None
                if nm not in c_local_slot:
                    return False, None
                typ, slot = c_local_type[nm], c_local_slot[nm]
                if typ == T_EMPTY_LOCAL:
                    typ = empty_list_types.get(slot, typ)
                    if typ == T_RECORDS:
                        slot = record_lists[slot]
                stack.append((typ, slot))

            elif op == "LOAD_FAST_AND_CLEAR":
                nm = argval
                if nm in c_local_slot:
                    prev_entry = (c_local_type[nm], c_local_slot[nm])
                    del c_local_slot[nm]
                    del c_local_type[nm]
                else:
                    prev_entry = None
                stack.append((T_SAVED_LOCAL, (nm, prev_entry)))

            elif op == "LOAD_DEREF":
                nm = argval
                if freevars is not None and nm in freevars:
                    stack.append(freevars[nm])
                elif nm in c_local_slot:
                    stack.append((c_local_type[nm], c_local_slot[nm]))
                else:
                    return False, None

            elif op == "STORE_FAST":
                if not stack:
                    return False, None
                typ, val = stack.pop()
                nm = argval
                if typ == T_LIST_COPY:
                    # Reuse storage only for an unaliased binding. Nothing can
                    # observe the old allocation across the assignment.
                    kind, src = val
                    if depth or any(t not in (T_RANGE, T_RANGE_STEP) for t, _ in stack):
                        return False, None
                    repeated = any(o == "JUMP_BACKWARD" and target <= off
                                   for _, o, _, target in c_ops[idx:])
                    if (nm in c_local_slot or repeated) and not _private_copy_target(c_ops, nm):
                        return False, None
                    if nm in c_local_slot:
                        dst = c_local_slot[nm]
                        if fresh_lists.get(nm) != dst or c_local_type[nm] != kind or dst == src:
                            return False, None
                    else:
                        if len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                            return False, None
                        dst = alloc_slot(2)
                        zero = get_const_slot(T_I64, 0)
                        if dst is None or zero is None:
                            return False, None
                        add_local_array(dst, T_I64 if kind == T_I64_ARR_LOCAL else T_F64)
                        emit(ST_INIT_FILL, sa=dst, sb=zero, sd=zero)
                        c_local_slot[nm] = fresh_lists[nm] = dst
                        c_local_type[nm] = kind
                    emit(ST_LOCAL_COPY, sa=dst, sb=src)
                    continue
                if (hosted_lists and typ == T_BOUND_METHOD and val[0] in _LOCAL_ARRS
                        and val[2] in ("insert", "pop", "reverse", "clear", "append")):
                    if (depth or nm in c_local_slot or c_ops[idx-1][1] != "LOAD_ATTR"
                            or any("JUMP" in op0 or op0 == "FOR_ITER" for _, op0, _, _ in c_ops[:idx])):
                        return False, None
                    c_local_slot[nm] = val
                    c_local_type[nm] = typ
                    continue
                if typ == T_SAVED_LOCAL:
                    saved_nm, prev_entry = val
                    if saved_nm != nm:
                        return False, None
                    if prev_entry is None:
                        c_local_slot.pop(nm, None)
                        c_local_type.pop(nm, None)
                    else:
                        c_local_type[nm], c_local_slot[nm] = prev_entry
                    continue
                if nm in frozen_lc_vars:
                    return False, None
                if typ == T_SINGLE_LIST:
                    if nm in c_local_slot or len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                        return False, None
                    et, es = val
                    arr_slot = alloc_slot(2)
                    one = get_const_slot(T_I64, 1)
                    if arr_slot is None or one is None:
                        return False, None
                    add_local_array(arr_slot, et)
                    emit(ST_INIT_FILL, sa=arr_slot, sb=one, sd=es)
                    c_local_slot[nm] = arr_slot
                    c_local_type[nm] = T_I64_ARR_LOCAL if et == T_I64 else T_F64_ARR_LOCAL
                elif typ == T_I64_ARR_RO and ST_ARG_I64_ROWS in arg_kinds:
                    if nm in c_local_slot:
                        return False, None
                    # Capture the pair before another row selection can change it.
                    dst = alloc_slot(2)
                    if dst is None:
                        return False, None
                    emit(ST_MOV, sa=val, sd=dst)
                    emit(ST_MOV, sa=val + 1, sd=dst + 1)
                    c_local_slot[nm] = dst
                    c_local_type[nm] = typ
                elif (typ in _LOCAL_ARRS or typ in _STREAM_TYPES or typ in (T_RECORDS, T_EMPTY_LOCAL, T_KEY_ARR, T_ROWS, T_ROW_VIEW, T_ROW_BUILDER)
                      or (standalone and typ in _PRIVATE_TEXT)
                      or (direct_calls is not None and typ in _WRITABLE_ARRS)):
                    if nm in c_local_slot:
                        return False, None
                    c_local_slot[nm] = val
                    c_local_type[nm] = typ
                elif typ in (T_REF_BUILDER, T_REF_SEQ):
                    if nm in c_local_slot:
                        return False, None
                    c_local_slot[nm] = val
                    c_local_type[nm] = typ
                elif typ in (T_PY_LIST, T_PY_DICT, T_PY_SET, T_VDICT, T_VSET):
                    if (standalone and typ in (T_VDICT, T_VSET)
                            and c_ops[idx - 1][1] not in ("BUILD_MAP", "CALL", "POP_ITER")):
                        return False, None
                    if nm in c_local_slot:
                        return False, None
                    c_local_slot[nm] = val
                    c_local_type[nm] = typ
                elif typ == T_COMPLEX:
                    if nm in c_local_slot:
                        if c_local_type[nm] != T_COMPLEX:
                            return False, None
                        dst_re, dst_im = c_local_slot[nm]
                    else:
                        dst_re = alloc_slot(1)
                        dst_im = alloc_slot(1)
                        if dst_re is None or dst_im is None:
                            return False, None
                        c_local_slot[nm] = (dst_re, dst_im)
                        c_local_type[nm] = T_COMPLEX
                    if val[0] != dst_re:
                        emit(ST_MOV, sa=val[0], sd=dst_re)
                    if val[1] != dst_im:
                        emit(ST_MOV, sa=val[1], sd=dst_im)
                elif typ == T_VTUP:
                    if nm in c_local_slot:
                        if c_local_type[nm] != T_VTUP:
                            return False, None
                        dst_elems = c_local_slot[nm]
                        if len(dst_elems) != len(val) or any(d[0] != v[0] for d, v in zip(dst_elems, val)):
                            return False, None
                    else:
                        dst_elems = []
                        for et, _ev in val:
                            ds = alloc_slot(1)
                            if ds is None:
                                return False, None
                            dst_elems.append((et, ds))
                        dst_elems = tuple(dst_elems)
                        c_local_slot[nm] = dst_elems
                        c_local_type[nm] = T_VTUP
                    for (_dt, ds), (_vt, vs) in zip(dst_elems, val):
                        if vs != ds:
                            emit(ST_MOV, sa=vs, sd=ds)
                elif typ == T_I64_PAIR:
                    if nm in c_local_slot:
                        if c_local_type[nm] != T_I64_PAIR:
                            return False, None
                        d0, d1 = c_local_slot[nm]
                    else:
                        d0 = alloc_slot(1)
                        d1 = alloc_slot(1)
                        if d0 is None or d1 is None:
                            return False, None
                        c_local_slot[nm] = (d0, d1)
                        c_local_type[nm] = T_I64_PAIR
                    if val[0] != d0:
                        emit(ST_MOV, sa=val[0], sd=d0)
                    if val[1] != d1:
                        emit(ST_MOV, sa=val[1], sd=d1)
                elif typ in (T_VSTR, T_VBYTES):
                    if val in ephemeral_vstr_slots and any(
                        k != nm and v == val for k, v in c_local_slot.items()
                    ):
                        return False, None
                    if nm in c_local_slot:
                        if c_local_type[nm] != typ:
                            return False, None
                        dst = c_local_slot[nm]
                    else:
                        dst = alloc_slot(2)
                        if dst is None:
                            return False, None
                        c_local_slot[nm] = dst
                        c_local_type[nm] = typ
                    if val != dst:
                        emit(ST_MOV, sa=val, sd=dst)
                        emit(ST_MOV, sa=val + 1, sd=dst + 1)
                    if val in ephemeral_vstr_slots:
                        ephemeral_vstr_slots.add(dst)
                elif typ == T_VOBJ:
                    if standalone:
                        # Closed records own slots from construction. A binding
                        # aliases those slots, including across inlined calls.
                        if nm in c_local_slot:
                            return False, None
                        c_local_type[nm], c_local_slot[nm] = typ, val
                        continue
                    cls_o, flds_o, elems_o = val
                    src_slots = tuple(es for _et, es in elems_o)
                    is_alias_copy = any(
                        k != nm and c_local_type.get(k) == T_VOBJ
                        and tuple(es for _et, es in c_local_slot[k][2]) == src_slots
                        for k in c_local_slot
                    )
                    if nm in c_local_slot:
                        if c_local_type[nm] != T_VOBJ or cls_o in plain_records:
                            return False, None
                        d_cls, d_flds, d_elems = c_local_slot[nm]
                        if d_cls is not cls_o or d_flds != flds_o or any(d[0] != v[0] for d, v in zip(d_elems, elems_o)):
                            return False, None
                    else:
                        d_elems = []
                        for et, _ev in elems_o:
                            ds = alloc_slot(1)
                            if ds is None:
                                return False, None
                            d_elems.append((et, ds))
                        d_elems = tuple(d_elems)
                        c_local_slot[nm] = (cls_o, flds_o, d_elems)
                        c_local_type[nm] = T_VOBJ
                    if is_alias_copy:
                        vobj_aliased_slots.update(src_slots)
                        vobj_aliased_slots.update(ds for _dt, ds in d_elems)
                    for (_dt, ds), (_vt, vs) in zip(d_elems, elems_o):
                        if vs != ds:
                            emit(ST_MOV, sa=vs, sd=ds)
                elif typ in (T_I64, T_F64, T_BOOL, T_CHAR, T_KEY, T_OBJ_PTR, T_PYOBJ, T_REF):
                    if nm in c_local_slot:
                        dst = c_local_slot[nm]
                        if c_local_type[nm] != typ:
                            if (not widen or c_ops is not ops or c_local_type is not local_type
                                    or standalone or direct_calls is not None or private_lists
                                    or typ != T_F64 or c_local_type[nm] != T_I64
                                    or nm in init_arg_slots or has_heap_writes):
                                return False, None
                            from ._stencil_graph import promote_zero
                            header = promote_zero(body_ir, const_inits, dst, val)
                            if header is None:
                                return False, None
                            widened.append(header)
                            c_local_type[nm] = typ
                    else:
                        dst = alloc_slot(1)
                        if dst is None:
                            return False, None
                        c_local_slot[nm] = dst
                        c_local_type[nm] = typ
                    if typ == T_OBJ_PTR and layouts:
                        source = obj_sources.get(val)
                        if source not in layouts or obj_sources.setdefault(dst, source) != source:
                            return False, None
                    if val != dst:
                        emit(ST_MOV, sa=val, sd=dst)
                else:
                    return False, None
                if need_osr_after_store:
                    need_osr_after_store = False
                    if idx + 1 < idx_end:
                        dp_body = add_deopt(resume_pc(idx + 1), c_local_slot, c_local_type, stack)
                        if dp_body is None:
                            return False, None
                        emit(ST_SET_OSR_ID, imm=dp_body)

            elif op == "LOAD_GLOBAL":
                name = argval
                if direct_calls is not None and name in direct_calls:
                    stack.append((T_DIRECT_FN, name))
                elif name in ("range", "ord", "abs", "len", "list", "sum", "max", "min", "any", "all",
                            "zip", "enumerate", "map", "filter", "isinstance", "set", "dict"):
                    stack.append((T_GLOBAL, name))
                elif standalone and not depth and name == "str" and "str" not in fn_globals:
                    stack.append((T_GLOBAL, name))
                elif name == "complex" and fn_globals.get("complex", complex) is complex:
                    if not add_gguard("complex", complex):
                        return False, None
                    stack.append((T_GLOBAL, "complex"))
                elif name == "int" and fn_globals.get("int", int) is int:
                    if not add_gguard("int", int):
                        return False, None
                    stack.append((T_GLOBAL, "int"))
                elif name == "float" and fn_globals.get("float", float) is float:
                    if not add_gguard("float", float):
                        return False, None
                    stack.append((T_GLOBAL, "float"))
                elif depth == 0 and all_args_i64 and name == code.co_name and fn_globals.get(name) is fn:
                    if not add_gguard(name, fn):
                        return False, None
                    stack.append((T_SELF_FN, nargs))
                elif standalone and fn_globals.get(name) is ARRAY_MODULE:
                    stack.append((ARRAY_MODULE, None))
                elif standalone and fn_globals.get(name) is ARRAY_CTOR:
                    stack.append((T_GLOBAL, "array"))
                elif fn_globals.get(name) is math:
                    if not standalone and not add_gguard(name, math):
                        return False, None
                    stack.append((T_MATH_MOD, name))
                elif name == "sqrt" and fn_globals.get("sqrt") is math_sqrt:
                    if not standalone and not add_gguard("sqrt", math_sqrt):
                        return False, None
                    stack.append((T_GLOBAL, "sqrt"))
                elif name == "fabs" and fn_globals.get("fabs") is math.fabs:
                    if not standalone and not add_gguard("fabs", math.fabs):
                        return False, None
                    stack.append((T_GLOBAL, "fabs"))
                elif name == "isqrt" and fn_globals.get("isqrt") is math.isqrt:
                    if not add_gguard("isqrt", math.isqrt):
                        return False, None
                    stack.append((T_GLOBAL, "isqrt"))
                elif name in ("floor", "ceil", "trunc", "atan2") and fn_globals.get(name) is getattr(math, name):
                    if not add_gguard(name, getattr(math, name)):
                        return False, None
                    stack.append((T_GLOBAL, name))
                elif name in _MATH_1_IDS and fn_globals.get(name) is _MATH_1_IDS[name][1]:
                    if not standalone and not add_gguard(name, _MATH_1_IDS[name][1]):
                        return False, None
                    stack.append((T_GLOBAL, name))
                else:
                    cand = fn_globals.get(name)
                    budget = 1024 if pack_records and not depth and not standalone else helper_budget
                    if (depth < inline_limit and cand is not fn and _is_inlineable_fn(cand, budget)
                            and cand.__globals__ is fn_globals):
                        stack.append((T_USER_FN, (name, cand)))
                    elif standalone and type(cand) is ClosedRecord and depth < inline_limit:
                        stack.append((T_VOBJ_CLS, cand))
                    elif not standalone and type(cand) is type:
                        if not add_gguard(name, cand):
                            return False, None
                        stack.append((T_EXACT_TYPE, cand))
                    else:
                        return False, None

            elif op == "LOAD_COMMON_CONSTANT":
                cc_table = getattr(opcode, "_common_constants", ())
                cc_obj = cc_table[arg] if 0 <= arg < len(cc_table) else argval
                if cc_obj is any:
                    stack.append((T_COMMON_CONST, "any"))
                elif cc_obj is all:
                    stack.append((T_COMMON_CONST, "all"))
                else:
                    return False, None

            elif op == "IS_OP":
                if len(stack) < 2:
                    return False, None
                rt, rv = stack.pop()
                lt, lv = stack.pop()
                if references and lt in (T_REF, T_REF_SEQ) and rt in (T_REF, T_REF_SEQ):
                    left = reference_slot(lt, lv)
                    right = reference_slot(rt, rv)
                    cmp = "!=" if arg else "=="
                    if idx + 1 < idx_end and c_ops[idx + 1][1] in ("POP_JUMP_IF_TRUE", "POP_JUMP_IF_FALSE"):
                        stack.append((T_CMP, (cmp, left, right, T_I64)))
                    else:
                        dst = alloc_slot(1)
                        zero = get_const_slot(T_I64, 0)
                        one = get_const_slot(T_I64, 1)
                        if None in (dst, zero, one):
                            return False, None
                        emit(ST_MOV, sa=zero, sd=dst)
                        skip = emit(_I_CMP_NEG[cmp], sa=left, sb=right)
                        emit(ST_MOV, sa=one, sd=dst)
                        body_ir[skip][5] = len(body_ir)
                        stack.append((T_BOOL, dst))
                elif argval == 0 and lt == T_GLOBAL and rt == T_COMMON_CONST and lv == rv:
                    if lv == "any":
                        guard_flags |= ST_GUARD_ANY
                    elif lv == "all":
                        guard_flags |= ST_GUARD_ALL
                    stack.append((T_CONST_BOOL, True))
                else:
                    return False, None

            elif op == "POP_TOP":
                if not stack:
                    return False, None
                stack.pop()
                if need_osr_after_pop:
                    need_osr_after_pop = False
                    if idx + 1 < idx_end:
                        dp_after = add_deopt(resume_pc(idx + 1), c_local_slot, c_local_type, stack)
                        if dp_after is None:
                            return False, None
                        emit(ST_SET_OSR_ID, imm=dp_after)

            elif op == "COPY":
                d = argval
                if d < 1 or d > len(stack):
                    return False, None
                stack.append(stack[-d])

            elif op == "SWAP":
                d = argval
                if d < 2 or d > len(stack):
                    return False, None
                stack[-1], stack[-d] = stack[-d], stack[-1]

            elif op == "BUILD_LIST":
                if argval == 0:
                    nxt_op = c_ops[idx + 1][1] if idx + 1 < idx_end else ""
                    if references:
                        if local_arr_slots:
                            return False, None
                        base = alloc_slot(2)
                        zero = get_const_slot(T_I64, 0)
                        if base is None or zero is None:
                            return False, None
                        add_local_array(base, T_REF)
                        emit(ST_INIT_FILL, sa=base, sb=zero, sd=zero)
                        stack.append((T_REF_BUILDER, base))
                        continue
                    if typed_lists and nxt_op == "STORE_FAST":
                        name = c_ops[idx + 1][3]
                        if row_builders and name in row_builders:
                            # Prefix offsets start at zero. Publishing each
                            # completed row appends the current data length.
                            base = alloc_slot(4)
                            zero = get_const_slot(T_I64, 0)
                            one = get_const_slot(T_I64, 1)
                            if None in (base, zero, one) or len(local_arr_slots) + 2 > STENCIL_MAX_LOCAL_ARRS:
                                return False, None
                            add_local_array(base, T_I64)
                            add_local_array(base + 2, T_I64)
                            emit(ST_INIT_FILL, sa=base, sb=one, sd=zero)
                            emit(ST_INIT_FILL, sa=base + 2, sb=zero, sd=zero)
                            stack.append((T_ROWS, base))
                            continue
                        if row_builders and name in row_builders.values():
                            owner = next(k for k, v in row_builders.items() if v == name)
                            if c_local_type.get(owner) != T_ROWS:
                                return False, None
                            stack.append((T_ROW_BUILDER, c_local_slot[owner]))
                            continue
                        if len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                            return False, None
                        arr_slot = alloc_slot(2)
                        zero = get_const_slot(T_I64, 0)
                        if arr_slot is None or zero is None:
                            return False, None
                        # An empty list has no observable element type until
                        # its first append.
                        add_local_array(arr_slot, T_I64)
                        emit(ST_INIT_FILL, sa=arr_slot, sb=zero, sd=zero)
                        stack.append((T_EMPTY_LOCAL, arr_slot))
                    elif nxt_op in ("STORE_FAST", "RETURN_VALUE"):
                        dst = alloc_slot(1)
                        if dst is None:
                            return False, None
                        emit(ST_CALL_HELPER, sd=dst, imm=ST_HELPER_LIST_NEW)
                        stack.append((T_PY_LIST, dst))
                    else:
                        stack.append((T_LISTCOMP_BUILD, None))
                elif (standalone and len(stack) >= argval
                      and all(literal_records.get(i) is stack[i]
                              for i in range(len(stack) - argval, len(stack)))):
                    if len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                        return False, None
                    base = alloc_slot(2)
                    zero = get_const_slot(T_I64, 0)
                    if base is None or zero is None:
                        return False, None
                    add_local_array(base, T_I64)
                    emit(ST_INIT_FILL, sa=base, sb=zero, sd=zero)
                    for _, value in stack[-argval:]:
                        if not append_fresh_record(base, value):
                            return False, None
                    del stack[-argval:]
                    stack.append((T_RECORDS, record_lists[base]))
                elif argval == 1 and stack:
                    et, es = stack.pop()
                    if et not in (T_I64, T_F64):
                        return False, None
                    stack.append((T_SINGLE_LIST, (et, es)))
                else:
                    return False, None

            elif standalone and op == "MAP_ADD":
                if argval != 2 or len(stack) < 4 or stack[-4][0] != T_VDICT:
                    return False, None
                vt, value = stack.pop()
                kt, key = stack.pop()
                base = stack[-2][1]
                key = map_key(base, kt, key)
                if key is None or vt not in (T_I64, T_F64) or dict_val_type.setdefault(base, vt) != vt:
                    return False, None
                emit(ST_CALL_HELPER, sa=base, sb=key, sd=value, imm=ST_HELPER_VDICT_SET)

            elif op == "BUILD_MAP":
                virtual = private_map_target(idx) or (standalone and not argval
                          and idx + 2 < idx_end and c_ops[idx + 1][1] == "SWAP"
                          and c_ops[idx + 2][1] == "FOR_ITER")
                dst = alloc_slot(1)
                if dst is None:
                    return False, None
                if virtual:
                    emit(ST_CALL_HELPER, sd=dst, imm=ST_HELPER_VDICT_NEW)
                    # BUILD_MAP consumes already evaluated pairs in source
                    # order. Overwriting a duplicate keeps its first position.
                    if len(stack) < 2 * argval:
                        return False, None
                    start = len(stack) - 2 * argval
                    for pos in range(start, len(stack), 2):
                        kt, key = stack[pos]
                        vt, value = stack[pos + 1]
                        key = map_key(dst, kt, key)
                        if (key is None or vt not in (T_I64, T_F64)
                                or dict_val_type.setdefault(dst, vt) != vt):
                            return False, None
                        emit(ST_CALL_HELPER, sa=dst, sb=key, sd=value, imm=ST_HELPER_VDICT_SET)
                    del stack[start:]
                    stack.append((T_VDICT, dst))
                elif argval == 0:
                    emit(ST_CALL_HELPER, sd=dst, imm=ST_HELPER_DICT_NEW)
                    stack.append((T_PY_DICT, dst))
                else:
                    return False, None

            elif op == "UNPACK_SEQUENCE":
                cnt = argval
                if not stack:
                    return False, None
                ut, uv = stack[-1]
                if ut == T_VTUP:
                    stack.pop()
                    elems = uv
                elif ut == T_I64_PAIR:
                    stack.pop()
                    elems = ((T_I64, uv[0]), (T_I64, uv[1]))
                elif ut == T_VSTR_SPLIT_STREAM and cnt >= 1:
                    stack.pop()
                    is_b, src_v, sep_s = uv
                    state_s = alloc_slot(3)
                    extra_s = alloc_slot(2)
                    zero_s = get_const_slot(T_I64, 0)
                    if state_s is None or extra_s is None or zero_s is None:
                        return False, None
                    tok_slots = []
                    for _ in range(cnt):
                        ts = alloc_slot(2)
                        if ts is None:
                            return False, None
                        tok_slots.append(ts)
                    emit(ST_MOV, sa=src_v, sd=state_s)
                    emit(ST_MOV, sa=src_v + 1, sd=state_s + 1)
                    emit(ST_MOV, sa=zero_s, sd=state_s + 2)
                    hid = (ST_HELPER_VSTR_SPLIT_NEXT if sep_s is not None
                           else (ST_HELPER_VSTR_WS_SPLIT_BYTES if is_b else ST_HELPER_VSTR_WS_SPLIT_STR))
                    sb_arg = sep_s if sep_s is not None else 0
                    for ts in tok_slots:
                        emit(ST_CALL_HELPER, sa=state_s, sb=sb_arg, sd=ts, imm=hid)
                    emit(ST_CALL_HELPER, sa=state_s, sb=sb_arg, sd=extra_s, imm=hid)
                    emit(ST_CALL_HELPER, sa=tok_slots[-1] + 1, sb=extra_s + 1, imm=ST_HELPER_VSTR_UNPACK_CHECK)
                    vt = T_VBYTES if is_b else T_VSTR
                    elems = tuple((vt, ts) for ts in tok_slots)
                else:
                    return False, None
                if len(elems) != cnt:
                    return False, None
                if (pack_records and not depth and cnt == 2 and not stack
                        and all(t in (T_I64, T_F64) for t, _ in elems)
                        and _formatted_pair_tail(c_ops, idx)
                        and getattr(_native_planner_adapter(), "STENCIL_RESUME_PAIR", None) == ST_RESUME_PAIR):
                    ret_pc = off
                    guard_flags |= ST_RESUME_PAIR
                    pair_masks.add(sum(1 << k for k, (t, _) in enumerate(elems) if t == T_F64))
                    emit(ST_RET_I64_PAIR, sa=elems[0][1], sb=elems[1][1])
                    stack = None
                    continue
                # CPython UNPACK_SEQUENCE pushes elems in reverse so elems[0] is TOS
                stack.extend(reversed(elems))

            elif op == "LIST_APPEND":
                if references and argval == 2 and len(stack) >= 3 and stack[-3][0] == T_REF_BUILDER:
                    typ, value = stack.pop()
                    if typ not in (T_REF, T_REF_SEQ):
                        return False, None
                    emit(ST_CALL_HELPER, sa=stack[-2][1], sb=reference_slot(typ, value),
                         imm=ST_HELPER_LOCAL_APPEND)
                    continue
                if yield_cb is None or argval != 2 or not stack:
                    return False, None
                yt, yv = stack.pop()
                if (standalone and yt == T_VOBJ and (fresh_record is None
                        or fresh_record[0] != idx or fresh_record[1] is not yv)):
                    return False, None
                if not yield_cb(yt, yv):
                    return False, None

            elif op == "BUILD_TUPLE":
                cnt = argval
                if cnt < 1 or len(stack) < cnt:
                    return False, None
                items = [stack.pop() for _ in range(cnt)]
                items.reverse()
                if cnt == 2 and items[0][0] == T_I64 and items[1][0] == T_I64:
                    stack.append((T_I64_PAIR, (items[0][1], items[1][1])))
                elif standalone and cnt <= 4 and all(t == T_ROWS for t, _ in items):
                    stack.append((T_VTUP, tuple(items)))
                elif cnt <= 4 and all(t in (T_I64, T_F64, T_BOOL, T_CHAR) for t, _ in items):
                    stack.append((T_VTUP, tuple(items)))
                elif all(t in (T_I64, T_F64, T_BOOL, T_STR, T_OBJ_LIST) + _ALL_ARRS for t, _ in items):
                    stack.append((T_CLOSURE, tuple(items)))
                else:
                    return False, None

            elif op == "MAKE_FUNCTION":
                if not stack:
                    return False, None
                ct, cv = stack.pop()
                if ct != T_CODE:
                    return False, None
                if cv.co_flags & 0x20:
                    stack.append((T_GEN_FN, (cv, ())))
                else:
                    stack.append((T_LAMBDA, (cv, ())))

            elif op == "SET_FUNCTION_ATTRIBUTE":
                if arg != 8 or len(stack) < 2:
                    return False, None
                ft, fv = stack.pop()
                ct, cv = stack.pop()
                if ft not in (T_GEN_FN, T_LAMBDA):
                    return False, None
                if ct == T_CLOSURE:
                    citems = cv
                elif ct == T_VTUP:
                    citems = cv
                elif ct == T_I64_PAIR:
                    citems = ((T_I64, cv[0]), (T_I64, cv[1]))
                else:
                    return False, None
                fn_code, _ = fv
                if len(citems) != len(fn_code.co_freevars):
                    return False, None
                stack.append((ft, (fn_code, citems)))

            elif op == "LOAD_ATTR":
                if not stack:
                    return False, None
                ot, os = stack.pop()
                if references and ot == T_REF and not arg & 1:
                    field = get_const_slot(T_I64, field_index[argval])
                    target = alloc_slot(1)
                    if field is None or target is None:
                        return False, None
                    emit(ST_CALL_HELPER, sa=os, sb=field, sd=target, imm=ST_HELPER_REF_FIELD)
                    stack.append((T_REF, target))
                    continue
                if standalone and ot is ARRAY_MODULE and argval == "array":
                    stack.append((T_GLOBAL, "array"))
                    continue
                if ot == T_MATH_MOD and not standalone and type(vars(math).get(argval)) is float:
                    value = vars(math)[argval]
                    slot = get_const_slot(T_F64, _f64_bits(value))
                    if slot is None or not add_mguard(math, argval, value):
                        return False, None
                    stack.append((T_F64, slot))
                    continue
                if ot == T_MATH_MOD and argval in _MATH_MOD_ATTRS:
                    mfn = getattr(math, argval)
                    if standalone and argval not in NATIVE_MATH:
                        return False, None
                    if not standalone and not add_mguard(math, argval, mfn):
                        return False, None
                    stack.append((T_GLOBAL, argval))
                    continue
                if ot == T_COMPLEX and argval in ("real", "imag"):
                    stack.append((T_F64, os[0] if argval == "real" else os[1]))
                    continue
                if ot == T_VOBJ:
                    _vcls, vflds, velems = os
                    if argval in vflds:
                        field = velems[vflds.index(argval)]
                        if standalone:
                            # An expression can read a field, call a mutating
                            # method and still need the value from before it.
                            temp = get_temp_slot(("field", depth, len(stack)), stack)
                            if field[0] is None or temp is None:
                                return False, None
                            if isinstance(field[1], tuple):
                                base, row = field[1]
                                emit(ST_ARR_LOAD, sa=base, sb=row, sd=temp)
                            else:
                                emit(ST_MOV, sa=field[1], sd=temp)
                            field = (field[0], temp)
                        stack.append(field)
                        continue
                    if standalone:
                        mfn = _vcls.methods.get(argval)
                        if argval == "__init__" or depth >= inline_limit or not _is_inlineable_fn(mfn):
                            return False, None
                        stack.append((T_BOUND_METHOD, (T_VOBJ, os, mfn)))
                        continue
                    mfn = _vcls.__dict__.get(argval)
                    if (depth < 3 and _is_inlineable_fn(mfn) and mfn.__globals__ is fn_globals
                            and mfn.__builtins__ is fn.__builtins__):
                        if not add_mguard(_vcls, argval, mfn):
                            return False, None
                        stack.append((T_BOUND_METHOD, (T_VOBJ, os, mfn)))
                        continue
                    return False, None
                if ot in (T_PYOBJ, T_STR, T_VSTR, T_VBYTES) and argval in (
                        "strip", "lstrip", "rstrip", "lower", "upper",
                        "startswith", "endswith", "find", "count", "split"):
                    stack.append((T_BOUND_METHOD, (ot, os, argval)))
                    continue
                if ot == T_F64 and argval == "is_integer":
                    stack.append((T_FLOAT_ISINT, os))
                    continue
                if standalone and ot in (T_RECORDS, T_ROWS, T_ROW_BUILDER) and argval == "append":
                    stack.append((T_BOUND_METHOD, (ot, os, argval)))
                    continue
                if ((ot in _LOCAL_ARRS or ot == T_EMPTY_LOCAL)
                        and (argval == "append" or (private_lists and argval in ("pop", "clear", "reverse"))
                             or (hosted_lists and argval == "insert"))):
                    stack.append((T_BOUND_METHOD, (ot, os, argval)))
                    continue
                if ot == T_REF_BUILDER and argval == "append":
                    stack.append((T_BOUND_METHOD, (ot, os, argval)))
                    continue
                if ot == T_PY_LIST and argval == "append":
                    stack.append((T_BOUND_METHOD, (T_PY_LIST, os, "append")))
                    continue
                if ot == T_PY_SET and argval == "add":
                    stack.append((T_BOUND_METHOD, (T_PY_SET, os, "add")))
                    continue
                if ot == T_VSET and argval == "add":
                    stack.append((T_BOUND_METHOD, (T_VSET, os, "add")))
                    continue
                if ot == T_PY_DICT and argval in ("get", "keys", "values", "items"):
                    stack.append((T_BOUND_METHOD, (T_PY_DICT, os, argval)))
                    continue
                if ot == T_VDICT and argval in ("get", "keys", "values", "items"):
                    stack.append((T_BOUND_METHOD, (T_VDICT, os, argval)))
                    continue
                if ot != T_OBJ_PTR:
                    return False, None
                fields = field_index
                if layouts:
                    source = obj_sources.get(os)
                    if source not in layouts:
                        return False, None
                    fields, methods = layouts[source]
                    if argval in methods:
                        cls, method = methods[argval]
                        if depth or not add_mguard(cls, argval, method):
                            return False, None
                        stack.append((T_BOUND_METHOD, (T_OBJ_PTR, os, method)))
                        continue
                if argval not in fields:
                    return False, None
                dst = get_temp_slot(("fl", depth, len(stack)), stack)
                if dst is None:
                    return False, None
                emit(ST_FIELD_LOAD, sa=os, sd=dst, imm=fields[argval] * 8)
                if fb_dict is not None:
                    fb_dict[off] = "LOAD_ATTR_INSTANCE_VALUE"
                stack.append((T_F64, dst))

            elif op == "STORE_ATTR":
                if len(stack) < 2:
                    return False, None
                ot, os = stack.pop()
                vt, vs = stack.pop()
                if ot == T_VOBJ:
                    _vcls, vflds, velems = os
                    if _vcls in plain_records or argval not in vflds:
                        return False, None
                    field = vflds.index(argval)
                    ft, fs = velems[field]
                    if standalone and ft is None and vt in (T_I64, T_F64, T_BOOL):
                        # Only the unconditional constructor stores encounter
                        # untyped fields. Later writes must keep this type.
                        velems[field] = (vt, fs)
                    elif vt != ft:
                        return False, None
                    if standalone and isinstance(fs, tuple):
                        base, row = fs
                        emit(ST_ARR_STORE, sa=base, sb=row, sd=vs)
                    elif vs != fs:
                        emit(ST_MOV, sa=vs, sd=fs)
                    if not standalone:
                        vobj_mutated_slots.add(fs)
                    continue
                if ot != T_OBJ_PTR or argval not in field_index or vt not in (T_I64, T_F64):
                    return False, None
                if vt == T_I64:
                    conv = get_temp_slot(("sa", depth, len(stack)), stack)
                    if conv is None:
                        return False, None
                    emit(ST_I64_TO_F64, sa=vs, sd=conv)
                    vs = conv
                fidx = field_index[argval]
                dirty_field_mask |= (1 << fidx)
                emit(ST_FIELD_STORE, sa=os, sb=vs, imm=fidx * 8)
                if fb_dict is not None:
                    fb_dict[off] = "STORE_ATTR_INSTANCE_VALUE"

            elif op == "STORE_SUBSCR":
                if len(stack) < 3:
                    return False, None
                it, islot = stack.pop()
                ct, cslot = stack.pop()
                vt, vslot = stack.pop()
                if hosted_lists and vt == T_REVERSE_PREFIX:
                    if (ct not in _LOCAL_ARRS or cslot != vslot[0]
                            or it != T_CONST_SLICE or islot[0] is not None):
                        return False, None
                    end = islot[1]
                    if end is not None and not -(1 << 63) <= end < (1 << 63):
                        return False, None
                    stop = cslot + 1 if end is None else get_const_slot(T_I64, _i64_bits(end))
                    if stop is None:
                        return False, None
                    emit(ST_LOCAL_REVERSE_PREFIX, sa=cslot, sb=vslot[1], sd=stop)
                    continue
                if ct == T_VDICT and vt in (T_I64, T_F64):
                    islot = map_key(cslot, it, islot)
                    if islot is None:
                        return False, None
                    prev_vt = dict_val_type.get(cslot)
                    if prev_vt is not None and prev_vt != vt:
                        return False, None
                    fused = False
                    if vt == T_I64:
                        zero_c = const_slots.get((T_I64, 0))
                        if zero_c is not None and len(body_ir) >= 3:
                            i_mov, i_get, i_add = body_ir[-3], body_ir[-2], body_ir[-1]
                            x8 = i_get[3]
                            if (i_add[0] == ST_IADD and i_add[3] == vslot * 8
                                    and i_get[0] == ST_CALL_HELPER and i_get[4] == ST_HELPER_VDICT_GET
                                    and i_get[1] == cslot * 8 and i_get[2] == islot * 8
                                    and i_mov[0] == ST_MOV and i_mov[3] == x8 and i_mov[1] == zero_c * 8
                                    and (i_add[1] == x8) != (i_add[2] == x8)):
                                delta8 = i_add[2] if i_add[1] == x8 else i_add[1]
                                del body_ir[-3:]
                                emit(ST_CALL_HELPER, sa=cslot, sb=islot, sd=delta8 // 8, imm=ST_HELPER_VDICT_INC_I64)
                                fused = True
                    else:
                        fzero_c = const_slots.get((T_F64, 0))
                        if fzero_c is not None and len(body_ir) >= 3:
                            i_mov, i_get, i_add = body_ir[-3], body_ir[-2], body_ir[-1]
                            x8 = i_get[3]
                            if (i_add[0] == ST_FADD and i_add[3] == vslot * 8
                                    and i_get[0] == ST_CALL_HELPER and i_get[4] == ST_HELPER_VDICT_GET
                                    and i_get[1] == cslot * 8 and i_get[2] == islot * 8
                                    and i_mov[0] == ST_MOV and i_mov[3] == x8 and i_mov[1] == fzero_c * 8
                                    and (i_add[1] == x8) != (i_add[2] == x8)):
                                delta8 = i_add[2] if i_add[1] == x8 else i_add[1]
                                del body_ir[-3:]
                                emit(ST_CALL_HELPER, sa=cslot, sb=islot, sd=delta8 // 8, imm=ST_HELPER_VDICT_INC_F64)
                                fused = True
                    if not fused:
                        emit(ST_CALL_HELPER, sa=cslot, sb=islot, sd=vslot, imm=ST_HELPER_VDICT_SET)
                    dict_val_type[cslot] = vt
                    continue
                if ct == T_PY_DICT and vt == T_I64 and it in (T_PYOBJ, T_I64):
                    if has_caller_mut and depth > 0:
                        return False, None
                    hid = ST_HELPER_DICT_SET_OBJ_I64 if it == T_PYOBJ else ST_HELPER_DICT_SET_I64_I64
                    # Peephole: d[k] = d.get(k, 0) + delta  ->  one lookup + known-hash store, no boxing.
                    zero_c = const_slots.get((T_I64, 0))
                    fused = False
                    if it in (T_PYOBJ, T_I64) and zero_c is not None and len(body_ir) >= 3:
                        i_mov, i_get, i_add = body_ir[-3], body_ir[-2], body_ir[-1]
                        x8 = i_get[3]
                        if (i_add[0] == ST_IADD and i_add[3] == vslot * 8
                                and i_get[0] == ST_CALL_HELPER
                                and i_get[4] in (ST_HELPER_DICT_GET_OBJ_I64, ST_HELPER_DICT_GET_I64_I64)
                                and i_get[1] == cslot * 8 and i_get[2] == islot * 8
                                and i_mov[0] == ST_MOV and i_mov[3] == x8 and i_mov[1] == zero_c * 8
                                and (i_add[1] == x8) != (i_add[2] == x8)):
                            delta8 = i_add[2] if i_add[1] == x8 else i_add[1]
                            inc_hid = (ST_HELPER_DICT_INC_OBJ if i_get[4] == ST_HELPER_DICT_GET_OBJ_I64
                                       else ST_HELPER_DICT_INC_I64)
                            del body_ir[-3:]
                            emit(ST_CALL_HELPER, sa=cslot, sb=islot, sd=delta8 // 8, imm=inc_hid)
                            fused = True
                    if not fused:
                        emit(ST_CALL_HELPER, sa=cslot, sb=islot, sd=vslot, imm=hid)
                    dict_val_type.setdefault(cslot, T_I64)
                    if has_caller_mut:
                        dp_after = add_deopt(resume_pc(idx + 1), c_local_slot, c_local_type, stack)
                        if dp_after is None:
                            return False, None
                        emit(ST_SET_OSR_ID, imm=dp_after)
                    continue
                if ct == T_PY_DICT and vt == T_F64 and it == T_I64:
                    if has_caller_mut and depth > 0:
                        return False, None
                    fzero_c = const_slots.get((T_F64, 0))
                    fused = False
                    if fzero_c is not None and len(body_ir) >= 3:
                        i_mov, i_get, i_add = body_ir[-3], body_ir[-2], body_ir[-1]
                        x8 = i_get[3]
                        if (i_add[0] == ST_FADD and i_add[3] == vslot * 8
                                and i_get[0] == ST_CALL_HELPER
                                and i_get[4] == ST_HELPER_DICT_GET_I64_F64
                                and i_get[1] == cslot * 8 and i_get[2] == islot * 8
                                and i_mov[0] == ST_MOV and i_mov[3] == x8 and i_mov[1] == fzero_c * 8
                                and (i_add[1] == x8) != (i_add[2] == x8)):
                            delta8 = i_add[2] if i_add[1] == x8 else i_add[1]
                            del body_ir[-3:]
                            emit(ST_CALL_HELPER, sa=cslot, sb=islot, sd=delta8 // 8, imm=ST_HELPER_DICT_INC_I64_F64)
                            fused = True
                    if not fused:
                        emit(ST_CALL_HELPER, sa=cslot, sb=islot, sd=vslot, imm=ST_HELPER_DICT_SET_I64_F64)
                    dict_val_type[cslot] = T_F64
                    if has_caller_mut:
                        dp_after = add_deopt(resume_pc(idx + 1), c_local_slot, c_local_type, stack)
                        if dp_after is None:
                            return False, None
                        emit(ST_SET_OSR_ID, imm=dp_after)
                    continue
                if it != T_I64 or ct not in _WRITABLE_ARRS:
                    return False, None
                if ct in _F64_ARRS:
                    if typed_lists and vt != T_F64:
                        return False, None  # Python list stores must preserve the element type.
                    if vt not in (T_I64, T_F64):
                        return False, None
                    if vt == T_I64:
                        conv = get_temp_slot(("ss", depth, len(stack)), stack)
                        if conv is None:
                            return False, None
                        emit(ST_I64_TO_F64, sa=vslot, sd=conv)
                        vslot = conv
                else:
                    if vt != T_I64:
                        return False, None
                emit(ST_ARR_STORE, sa=cslot, sb=islot, sd=vslot)
                if fb_dict is not None:
                    if ct in _LOCAL_ARRS:
                        fb_dict[off] = "STORE_SUBSCR_LIST_INT"
                    elif cslot in slot_to_py_arg:
                        seq_subscrs.append((off, slot_to_py_arg[cslot], True))

            elif op == "UNARY_NEGATIVE":
                if not stack:
                    return False, None
                typ, val = stack.pop()
                dst = get_temp_slot(("u", depth, len(stack)), stack)
                if dst is None:
                    return False, None
                if typ == T_I64:
                    emit(ST_INEG, sa=val, sd=dst)
                    stack.append((T_I64, dst))
                elif typ == T_F64:
                    emit(ST_FNEG, sa=val, sd=dst)
                    stack.append((T_F64, dst))
                elif typ == T_COMPLEX:
                    dst_im = get_temp_slot(("u_im", depth, len(stack)), stack + [(T_F64, dst)])
                    if dst_im is None:
                        return False, None
                    emit(ST_FNEG, sa=val[0], sd=dst)
                    emit(ST_FNEG, sa=val[1], sd=dst_im)
                    stack.append((T_COMPLEX, (dst, dst_im)))
                else:
                    return False, None

            elif op == "BINARY_OP":
                if len(stack) < 2:
                    return False, None
                rt, rs = stack.pop()
                lt, ls = stack.pop()
                bop = arg
                if references:
                    # Identity and selection never unbox. An index needs
                    # an exact integer. A known float operand permits the
                    # same int-to-double conversion Python would perform.
                    if lt == rt == T_BOOL and bop not in (0, 13):
                        return False, None
                    if lt == T_BOOL:
                        lt = T_I64
                    if rt == T_BOOL:
                        rt = T_I64
                    if bop == 26 and lt == T_REF and rt in (T_REF, T_I64):
                        target = alloc_slot(1)
                        if target is None:
                            return False, None
                        emit(ST_CALL_HELPER, sa=ls, sb=rs, sd=target,
                             imm=ST_HELPER_REF_INDIRECT if rt == T_REF else ST_HELPER_REF_ITEM)
                        stack.append((T_REF, target))
                        continue
                    if bop == 26 and lt == T_REF_SEQ and rt == T_REF:
                        target = alloc_slot(1)
                        if target is None:
                            return False, None
                        emit(ST_CALL_HELPER, sa=reference_slot(lt, ls), sb=rs,
                             sd=target, imm=ST_HELPER_REF_GET)
                        stack.append((T_REF, target))
                        continue
                    if bop != 26 and lt == T_REF:
                        target = alloc_slot(1)
                        if target is None:
                            return False, None
                        lt = T_F64 if rt == T_F64 else T_I64
                        emit(ST_CALL_HELPER, sa=ls, sd=target,
                             imm=ST_HELPER_REF_F64 if lt == T_F64 else ST_HELPER_REF_I64)
                        ls = target
                    if rt == T_REF:
                        target = alloc_slot(1)
                        if target is None:
                            return False, None
                        rt = T_F64 if bop != 26 and lt == T_F64 else T_I64
                        emit(ST_CALL_HELPER, sa=rs, sd=target,
                             imm=ST_HELPER_REF_F64 if rt == T_F64 else ST_HELPER_REF_I64)
                        rs = target

                if standalone and bop == 5 and (
                        lt in (T_CONST_VSTR, T_TEXT_INPUT) and rt == T_I64
                        or rt in (T_CONST_VSTR, T_TEXT_INPUT) and lt == T_I64):
                    text, count = (rs, ls) if lt == T_I64 else (ls, rs)
                    # Capture at the multiplication, before count can change.
                    zero = get_const_slot(T_I64, 0)
                    width = text_width(text)
                    times = alloc_slot(2)
                    if None in (zero, width, times):
                        return False, None
                    emit(ST_MOV, sa=count, sd=times)
                    skip = emit(ST_BR_IGE, sa=times, sb=zero)
                    emit(ST_MOV, sa=zero, sd=times)
                    body_ir[skip][5] = len(body_ir)
                    emit(ST_IMUL, sa=times, sb=width, sd=times + 1)
                    stack.append((T_TEXT_REPEAT, (text, times, times + 1)))
                    continue

                # Subscript: arr[i], arr[const_slice], vtup[const_i], or obj_list[i]
                if bop == 26:
                    if standalone and lt in (T_ROWS, T_ROW_VIEW) and rt == T_I64:
                        one = get_const_slot(T_I64, 1)
                        zero = get_const_slot(T_I64, 0)
                        pos = alloc_slot(1)
                        if None in (one, zero, pos):
                            return False, None
                        if lt == T_ROWS:
                            base = ls
                            start = alloc_slot(2)
                            if start is None:
                                return False, None
                            length = start + 1
                            emit(ST_ISUB, sa=base + 1, sb=one, sd=length)
                        else:
                            base, start, length = ls
                        # Normalize once against the logical extent. Never
                        # let an invalid index address the adjoining row.
                        emit(ST_MOV, sa=rs, sd=pos)
                        nonnegative = emit(ST_BR_IGE, sa=pos, sb=zero)
                        emit(ST_IADD, sa=pos, sb=length, sd=pos)
                        valid = emit(ST_BR_IGE, sa=pos, sb=zero)
                        emit(ST_DEOPT)
                        body_ir[valid][5] = body_ir[nonnegative][5] = len(body_ir)
                        valid = emit(ST_BR_ILT, sa=pos, sb=length)
                        emit(ST_DEOPT)
                        body_ir[valid][5] = len(body_ir)
                        if lt == T_ROWS:
                            emit(ST_ARR_LOAD, sa=base, sb=pos, sd=start)
                            emit(ST_IADD, sa=pos, sb=one, sd=pos)
                            emit(ST_ARR_LOAD, sa=base, sb=pos, sd=length)
                            emit(ST_ISUB, sa=length, sb=start, sd=length)
                            stack.append((T_ROW_VIEW, (base, start, length)))
                        else:
                            emit(ST_IADD, sa=pos, sb=start, sd=pos)
                            dst = get_temp_slot(("row_item", depth, len(stack)), stack)
                            if dst is None:
                                return False, None
                            emit(ST_ARR_LOAD, sa=base + 2, sb=pos, sd=dst)
                            stack.append((T_I64, dst))
                        continue
                    if standalone and lt in _PRIVATE_TEXT and rt == T_I64:
                        text = ls[0] if lt == T_TEXT_REPEAT else ls
                        width = text_width(text)
                        length = ls[2] if lt == T_TEXT_REPEAT else width
                        base = text_column(text)
                        pos = alloc_slot(1)
                        if None in (width, length, base, pos):
                            return False, None
                        # Check Python bounds against the full virtual text
                        # before wrapping into the single stored copy.
                        emit(ST_INEG, sa=length, sd=pos)
                        valid = emit(ST_BR_IGE, sa=rs, sb=pos)
                        emit(ST_DEOPT)
                        body_ir[valid][5] = len(body_ir)
                        valid = emit(ST_BR_ILT, sa=rs, sb=length)
                        emit(ST_DEOPT)
                        body_ir[valid][5] = len(body_ir)
                        emit(ST_IMOD, sa=rs, sb=width, sd=pos)
                        emit(ST_ARR_LOAD, sa=base, sb=pos, sd=pos)
                        stack.append((T_CHAR, pos))
                        continue
                    if standalone and lt == T_RECORDS and rt == T_I64:
                        # Capture the index even if its local is later rebound.
                        # The checked load must run even for a discarded result.
                        row = alloc_slot()
                        probe = get_temp_slot(("record_index", depth), stack)
                        if row is None or probe is None:
                            return False, None
                        emit(ST_MOV, sa=rs, sd=row)
                        first = ls[2][0][1]
                        emit(ST_ARR_LOAD, sa=first, sb=row, sd=probe)
                        # Normalize now: a later append must not retarget a
                        # reference obtained through a negative index.
                        if i64_const_val.get(rs, -1) < 0:
                            zero = get_const_slot(T_I64, 0)
                            if zero is None:
                                return False, None
                            skip = emit(ST_BR_IGE, sa=row, sb=zero)
                            emit(ST_IADD, sa=row, sb=first + 1, sd=row)
                            body_ir[skip][5] = len(body_ir)
                        stack.append(record_view(ls, row))
                        continue
                    if lt in (T_VTUP, T_I64_PAIR) and rt == T_I64 and rs in i64_const_val:
                        elems = ls if lt == T_VTUP else ((T_I64, ls[0]), (T_I64, ls[1]))
                        cidx = i64_const_val[rs]
                        if not (-len(elems) <= cidx < len(elems)):
                            return False, None
                        norm = cidx + len(elems) if cidx < 0 else cidx
                        stack.append(elems[norm])
                        continue
                    if lt in (T_VSTR, T_VBYTES) and rt == T_CONST_SLICE:
                        c_start, c_stop = rs
                        len_s = ls + 1
                        zero_s = get_const_slot(T_I64, 0)
                        lo_s = alloc_slot(1)
                        hi_s = alloc_slot(1)
                        dst_v = alloc_slot(2)
                        if zero_s is None or lo_s is None or hi_s is None or dst_v is None:
                            return False, None
                        def _emit_vstr_bound(cval, default_s, dst_s):
                            if cval is None:
                                emit(ST_MOV, sa=default_s, sd=dst_s)
                                return True
                            cs = get_const_slot(T_I64, _i64_bits(cval))
                            if cs is None:
                                return False
                            if cval < 0:
                                emit(ST_IADD, sa=cs, sb=len_s, sd=dst_s)
                                j_ge0 = emit(ST_BR_IGE, sa=dst_s, sb=zero_s)
                                emit(ST_MOV, sa=zero_s, sd=dst_s)
                                body_ir[j_ge0][5] = len(body_ir)
                            else:
                                emit(ST_MOV, sa=cs, sd=dst_s)
                            j_le = emit(ST_BR_ILE, sa=dst_s, sb=len_s)
                            emit(ST_MOV, sa=len_s, sd=dst_s)
                            body_ir[j_le][5] = len(body_ir)
                            return True
                        if not _emit_vstr_bound(c_start, zero_s, lo_s) or not _emit_vstr_bound(c_stop, len_s, hi_s):
                            return False, None
                        j_ok = emit(ST_BR_IGE, sa=hi_s, sb=lo_s)
                        emit(ST_MOV, sa=lo_s, sd=hi_s)
                        body_ir[j_ok][5] = len(body_ir)
                        emit(ST_IADD, sa=ls, sb=lo_s, sd=dst_v)
                        emit(ST_ISUB, sa=hi_s, sb=lo_s, sd=dst_v + 1)
                        stack.append((lt, dst_v))
                        continue
                    if lt == T_VDICT:
                        rs = map_key(ls, rt, rs)
                        if rs is None:
                            return False, None
                        dst = get_temp_slot(("vdgi", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        dvt = dict_val_type.setdefault(ls, T_I64)
                        emit(ST_CALL_HELPER, sa=ls, sb=rs, sd=dst, imm=ST_HELPER_VDICT_GETITEM)
                        stack.append((dvt, dst))
                        continue
                    if lt == T_PY_DICT and rt in (T_I64, T_PYOBJ):
                        dst = get_temp_slot(("dgi", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        counter = rt == T_PYOBJ and ls in object_key_writes
                        dvt = dict_val_type.get(ls, T_F64 if has_float_ctx_outer and not counter else T_I64)
                        if rt == T_PYOBJ:
                            hid = ST_HELPER_DICT_GETITEM_OBJ_F64 if dvt == T_F64 else ST_HELPER_DICT_GETITEM_OBJ_I64
                        else:
                            hid = ST_HELPER_DICT_GETITEM_I64_F64 if dvt == T_F64 else ST_HELPER_DICT_GETITEM_I64
                        emit(ST_CALL_HELPER, sa=ls, sb=rs, sd=dst, imm=hid)
                        stack.append((dvt, dst))
                        continue
                    if hosted_lists and lt in _LOCAL_ARRS:
                        if rt == T_CONST_SLICE and rs == (None, None) and idx+1 < idx_end and c_ops[idx+1][1] == "STORE_FAST":
                            stack.append((T_LIST_COPY, (lt, ls)))
                            continue
                        if rt == T_REVERSE_SLICE:
                            # Keep the index live while evaluating the LHS.
                            saved = alloc_slot(1)
                            if saved is None:
                                return False, None
                            emit(ST_MOV, sa=rs, sd=saved)
                            stack.append((T_REVERSE_PREFIX, (ls, saved)))
                            continue
                    if lt in _ALL_ARRS and rt == T_CONST_SLICE:
                        c_start, c_stop = rs
                        len_s = ls + 1
                        zero_s = get_const_slot(T_I64, 0)
                        lo_s = alloc_slot(1)
                        hi_s = alloc_slot(1)
                        if zero_s is None or lo_s is None or hi_s is None:
                            return False, None
                        def _emit_const_bound(cval, default_s, dst_s):
                            if cval is None:
                                emit(ST_MOV, sa=default_s, sd=dst_s)
                                return True
                            cs = get_const_slot(T_I64, _i64_bits(cval))
                            if cs is None:
                                return False
                            if cval < 0:
                                emit(ST_IADD, sa=cs, sb=len_s, sd=dst_s)
                                j_ge0 = emit(ST_BR_IGE, sa=dst_s, sb=zero_s)
                                emit(ST_MOV, sa=zero_s, sd=dst_s)
                                body_ir[j_ge0][5] = len(body_ir)
                            else:
                                emit(ST_MOV, sa=cs, sd=dst_s)
                            j_le = emit(ST_BR_ILE, sa=dst_s, sb=len_s)
                            emit(ST_MOV, sa=len_s, sd=dst_s)
                            body_ir[j_le][5] = len(body_ir)
                            return True
                        if not _emit_const_bound(c_start, zero_s, lo_s) or not _emit_const_bound(c_stop, len_s, hi_s):
                            return False, None
                        j_ok = emit(ST_BR_IGE, sa=hi_s, sb=lo_s)
                        emit(ST_MOV, sa=lo_s, sd=hi_s)
                        body_ir[j_ok][5] = len(body_ir)
                        stack.append((T_SEQ_SLICE, (lt, ls, lo_s, hi_s)))
                        continue
                    if rt != T_I64:
                        return False, None
                    if lt == T_I64_ROWS:
                        dst = alloc_slot(2)
                        if dst is None:
                            return False, None
                        emit(ST_CALL_HELPER, sa=ls, sb=rs, sd=dst, imm=ST_HELPER_I64_ROW)
                        stack.append((T_I64_ARR_RO, dst))
                        continue
                    if lt in _ALL_ARRS or lt == T_KEY_ARR:
                        dst = get_temp_slot(("al", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        emit(ST_ARR_LOAD, sa=ls, sb=rs, sd=dst)
                        if fb_dict is not None:
                            if lt in _LOCAL_ARRS:
                                fb_dict[off] = "BINARY_OP_SUBSCR_LIST_INT"
                            elif depth == 0 and ls in slot_to_py_arg:
                                seq_subscrs.append((off, slot_to_py_arg[ls], False))
                        stack.append((element_kind(lt), dst))
                        continue
                    if lt == T_OBJ_LIST:
                        dst = get_temp_slot(("ol", depth, len(stack), ls), stack)
                        if dst is None:
                            return False, None
                        emit(ST_OBJ_ELEM, sa=ls, sb=rs, sd=dst, imm=len(field_names) * 8)
                        if fb_dict is not None and ls in slot_to_py_arg:
                            seq_subscrs.append((off, slot_to_py_arg[ls], False))
                        stack.append((T_OBJ_PTR, dst))
                        continue
                    if lt in (T_PYOBJ_LIST, T_REF_SEQ):
                        dst = get_temp_slot(("pl", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        emit(ST_PYOBJ_SUBSCR_I64, sa=ls, sb=rs, sd=dst)
                        if fb_dict is not None and ls in slot_to_py_arg:
                            seq_subscrs.append((off, slot_to_py_arg[ls], False))
                        stack.append((T_REF if lt == T_REF_SEQ else T_PYOBJ, dst))
                        continue
                    return False, None

                # Local list repetition: [0] * n or n * [0]
                if bop == 5 and ((lt == T_SINGLE_LIST and rt == T_I64) or (lt == T_I64 and rt == T_SINGLE_LIST)):
                    if len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                        return False, None
                    (et, es), n_slot = (ls, rs) if lt == T_SINGLE_LIST else (rs, ls)
                    arr_slot = alloc_slot(2)
                    if arr_slot is None:
                        return False, None
                    add_local_array(arr_slot, et)
                    if typed_lists or i64_const_val.get(n_slot, 1025) <= 1024:
                        emit(ST_INIT_FILL, sa=arr_slot, sb=n_slot, sd=es)
                    else:
                        emit(ST_CALL_HELPER, sa=arr_slot, sb=n_slot, sd=es, imm=ST_HELPER_LOCAL_FILL)
                    stack.append((T_I64_ARR_LOCAL if et == T_I64 else T_F64_ARR_LOCAL, arr_slot))
                    continue

                # Complex arithmetic: +, -, *, / (complex with complex, float, or int)
                if (lt == T_COMPLEX or rt == T_COMPLEX) and bop in (0, 13, 10, 23, 5, 18, 11, 24):
                    fzero_s = get_const_slot(T_F64, 0)
                    if fzero_s is None:
                        return False, None
                    def _as_cplx(t, v, tag):
                        if t == T_COMPLEX:
                            return v[0], v[1]
                        if t == T_F64:
                            return v, fzero_s
                        if t == T_I64:
                            cv = get_temp_slot((tag, depth, len(stack)), stack)
                            if cv is None:
                                return None, None
                            emit(ST_I64_TO_F64, sa=v, sd=cv)
                            return cv, fzero_s
                        return None, None
                    a_re, a_im = _as_cplx(lt, ls, "clx_l")
                    b_re, b_im = _as_cplx(rt, rs, "clx_r")
                    if a_re is None or b_re is None:
                        return False, None
                    if bop in (11, 24):  # /
                        lp = alloc_slot(2)
                        rp = alloc_slot(2)
                        dp = alloc_slot(2)
                        if lp is None or rp is None or dp is None:
                            return False, None
                        emit(ST_MOV, sa=a_re, sd=lp)
                        emit(ST_MOV, sa=a_im, sd=lp + 1)
                        emit(ST_MOV, sa=b_re, sd=rp)
                        emit(ST_MOV, sa=b_im, sd=rp + 1)
                        emit(ST_CALL_HELPER, sa=lp, sb=rp, sd=dp, imm=ST_HELPER_COMPLEX_DIV)
                        stack.append((T_COMPLEX, (dp, dp + 1)))
                        continue
                    live_c = stack + [(T_F64, a_re), (T_F64, a_im), (T_F64, b_re), (T_F64, b_im)]
                    d_re = get_temp_slot(("cre", depth, len(stack)), live_c)
                    d_im = get_temp_slot(("cim", depth, len(stack)), live_c + [(T_F64, d_re)])
                    if d_re is None or d_im is None:
                        return False, None
                    if bop in (0, 13):  # +
                        emit(ST_FADD, sa=a_re, sb=b_re, sd=d_re)
                        emit(ST_FADD, sa=a_im, sb=b_im, sd=d_im)
                    elif bop in (10, 23):  # -
                        emit(ST_FSUB, sa=a_re, sb=b_re, sd=d_re)
                        emit(ST_FSUB, sa=a_im, sb=b_im, sd=d_im)
                    else:  # *
                        live_m = live_c + [(T_F64, d_re), (T_F64, d_im)]
                        t1 = get_temp_slot(("cm1", depth, len(stack)), live_m)
                        t2 = get_temp_slot(("cm2", depth, len(stack)), live_m + [(T_F64, t1)])
                        if t1 is None or t2 is None:
                            return False, None
                        emit(ST_FMUL, sa=a_re, sb=b_re, sd=t1)
                        emit(ST_FMUL, sa=a_im, sb=b_im, sd=t2)
                        emit(ST_FSUB, sa=t1, sb=t2, sd=d_re)
                        emit(ST_FMUL, sa=a_re, sb=b_im, sd=t1)
                        emit(ST_FMUL, sa=a_im, sb=b_re, sd=t2)
                        emit(ST_FADD, sa=t1, sb=t2, sd=d_im)
                    stack.append((T_COMPLEX, (d_re, d_im)))
                    continue

                if lt not in (T_I64, T_F64) or rt not in (T_I64, T_F64):
                    return False, None
                dst = get_temp_slot(("b", depth, len(stack)), stack)
                if dst is None:
                    return False, None
                if bop == 8 and rt == T_F64 and rs in f64_const_val and f64_const_val[rs] in (0.5, 2.0):
                    if lt == T_I64:
                        conv_l = get_temp_slot(("cl", depth, len(stack)), stack)
                        if conv_l is None:
                            return False, None
                        emit(ST_I64_TO_F64, sa=ls, sd=conv_l)
                        ls = conv_l
                    emit(ST_FPOW_HALF if f64_const_val[rs] == 0.5 else ST_FPOW_SQ, sa=ls, sd=dst)
                    stack.append((T_F64, dst))
                elif bop in (8, 21) and lt == T_I64 and rt == T_I64:
                    emit(ST_CALL_HELPER, sa=ls, sb=rs, sd=dst, imm=ST_HELPER_INT_POW)
                    stack.append((T_I64, dst))
                elif lt == rt == T_I64 and bop not in _TRUEDIV_OPS:
                    st = _I_BINOPS.get(bop)
                    if st is None:
                        return False, None
                    if st in (ST_IFLOORDIV, ST_IMOD):
                        divisor = i64_const_val.get(rs, 0)
                        if divisor > 0 and divisor & (divisor - 1) == 0:
                            # Arithmetic shift rounds down even for negative
                            # inputs. The low bits give Python's remainder.
                            shift = st == ST_IFLOORDIV
                            operand = divisor.bit_length() - 1 if shift else divisor - 1
                            replacement = get_const_slot(T_I64, operand)
                            if replacement is not None:
                                st = ST_IRSHIFT if shift else ST_IAND
                                rs = replacement
                    emit(st, sa=ls, sb=rs, sd=dst)
                    if fb_dict is not None:
                        if bop in (0, 13):
                            fb_dict[off] = "BINARY_OP_ADD_INT"
                        elif bop in (10, 23):
                            fb_dict[off] = "BINARY_OP_SUBTRACT_INT"
                        elif bop in (5, 18):
                            fb_dict[off] = "BINARY_OP_MULTIPLY_INT"
                    stack.append((T_I64, dst))
                else:
                    both_f = lt == rt == T_F64
                    if not _emit_float_binary(bop, lt, ls, rt, rs, dst, emit,
                                              lambda side: get_temp_slot((side, depth, len(stack)), stack)):
                        return False, None
                    if fb_dict is not None and both_f:
                        if bop in (0, 13):
                            fb_dict[off] = "BINARY_OP_ADD_FLOAT"
                        elif bop in (10, 23):
                            fb_dict[off] = "BINARY_OP_SUBTRACT_FLOAT"
                        elif bop in (5, 18):
                            fb_dict[off] = "BINARY_OP_MULTIPLY_FLOAT"
                    stack.append((T_F64, dst))

            elif op == "CONTAINS_OP":
                if len(stack) < 2:
                    return False, None
                rt, rs = stack.pop()
                lt, ls = stack.pop()
                dst = get_temp_slot(("sc", depth, len(stack)), stack)
                if dst is None:
                    return False, None
                if lt == T_I64 and rt == T_INT_SET:
                    emit(ST_SET_HAS_I64, sa=rs, sb=ls, sd=dst)
                    if fb_dict is not None:
                        fb_dict[off] = "CONTAINS_OP_SET"
                elif rt == T_VDICT or (rt == T_VSET and lt == T_I64):
                    ls = map_key(rs, lt, ls)
                    if ls is None:
                        return False, None
                    emit(ST_CALL_HELPER, sa=rs, sb=ls, sd=dst, imm=ST_HELPER_VDICT_HAS)
                elif rt == T_PY_DICT and lt in (T_PYOBJ, T_I64):
                    hid = ST_HELPER_DICT_HAS_OBJ if lt == T_PYOBJ else ST_HELPER_DICT_HAS_I64
                    emit(ST_CALL_HELPER, sa=rs, sb=ls, sd=dst, imm=hid)
                    if fb_dict is not None:
                        fb_dict[off] = "CONTAINS_OP_DICT"
                elif ((lt in (T_CONST_VSTR, T_VSTR) and rt == T_VSTR)
                      or (lt in (T_CONST_VBYTES, T_VBYTES) and rt == T_VBYTES)):
                    lit_s = get_vlit_slot(ls) if lt in (T_CONST_VSTR, T_CONST_VBYTES) else ls
                    zero_s = get_const_slot(T_I64, 0)
                    if lit_s is None or zero_s is None:
                        return False, None
                    emit(ST_CALL_HELPER, sa=rs, sb=lit_s, sd=dst, imm=ST_HELPER_VSTR_FIND)
                    cmp_op = "<" if argval == 1 else ">="
                    stack.append((T_CMP, (cmp_op, dst, zero_s, T_I64)))
                    continue
                else:
                    return False, None
                if argval == 1:
                    one_s = get_const_slot(T_I64, 1)
                    if one_s is None:
                        return False, None
                    emit(ST_IXOR, sa=dst, sb=one_s, sd=dst)
                stack.append((T_BOOL, dst))

            elif op == "COMPARE_OP":
                if len(stack) < 2:
                    return False, None
                rt, rs = stack.pop()
                lt, ls = stack.pop()
                cmp_str = argval
                if standalone and T_CHAR in (lt, rt):
                    # Single-character strings order by Unicode code point.
                    if lt == T_CONST_VSTR and len(ls) == 1:
                        lt, ls = T_CHAR, get_const_slot(T_I64, ord(ls))
                    if rt == T_CONST_VSTR and len(rs) == 1:
                        rt, rs = T_CHAR, get_const_slot(T_I64, ord(rs))
                    if lt != T_CHAR or rt != T_CHAR or ls is None or rs is None:
                        return False, None
                    lt = rt = T_I64
                if cmp_str in ("==", "!="):
                    if ((lt == T_VSTR and rt in (T_CONST_VSTR, T_VSTR))
                            or (lt == T_VBYTES and rt in (T_CONST_VBYTES, T_VBYTES))
                            or (rt == T_VSTR and lt == T_CONST_VSTR)
                            or (rt == T_VBYTES and lt == T_CONST_VBYTES)):
                        if lt in (T_VSTR, T_VBYTES) and rt in (T_VSTR, T_VBYTES):
                            v_s, lit_s = ls, rs
                        else:
                            v_s, lit_obj = (ls, rs) if lt in (T_VSTR, T_VBYTES) else (rs, ls)
                            lit_s = get_vlit_slot(lit_obj)
                        one_s = get_const_slot(T_I64, 1)
                        dst = get_temp_slot(("veq", depth, len(stack)), stack)
                        if lit_s is None or one_s is None or dst is None:
                            return False, None
                        emit(ST_CALL_HELPER, sa=v_s, sb=lit_s, sd=dst, imm=ST_HELPER_VSTR_EQ)
                        stack.append((T_CMP, (cmp_str, dst, one_s, T_I64)))
                        continue
                if lt not in (T_I64, T_F64) or rt not in (T_I64, T_F64):
                    return False, None
                if cmp_str not in _I_CMP:
                    return False, None
                if lt == T_I64 and rt == T_I64:
                    if fb_dict is not None:
                        fb_dict[off] = "COMPARE_OP_INT"
                    stack.append((T_CMP, (cmp_str, ls, rs, T_I64)))
                else:
                    both_f = (lt == T_F64 and rt == T_F64)
                    # Mixed int cmp float requires exact |i| <= 2^53 so (2^53+1) == float(2^53) stays False.
                    if lt == T_I64:
                        conv_l = get_temp_slot(("cl", depth, len(stack)), stack)
                        if conv_l is None:
                            return False, None
                        emit(ST_I64_TO_F64_EXACT, sa=ls, sd=conv_l)
                        ls = conv_l
                    if rt == T_I64:
                        conv_r = get_temp_slot(("cr", depth, len(stack)), stack)
                        if conv_r is None:
                            return False, None
                        emit(ST_I64_TO_F64_EXACT, sa=rs, sd=conv_r)
                        rs = conv_r
                    if fb_dict is not None and both_f:
                        fb_dict[off] = "COMPARE_OP_FLOAT"
                    stack.append((T_CMP, (cmp_str, ls, rs, T_F64)))

            elif op in ("POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE"):
                if not references or not stack or stack[-1][0] not in (T_REF, T_REF_SEQ):
                    return False, None
                typ, value = stack.pop()
                target_idx = c_off_to_idx.get(argval)
                branch = ST_BR_IEQ if op == "POP_JUMP_IF_NONE" else ST_BR_INE
                if target_idx is None or not emit_jump(
                        branch, target_idx, tuple(stack),
                        sa=reference_slot(typ, value), sb=none_slot):
                    return False, None

            elif op in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE"):
                if not stack:
                    return False, None
                top_t, top_v = stack.pop()
                target_idx = c_off_to_idx.get(argval)
                if target_idx is None:
                    return False, None
                is_true = (op == "POP_JUMP_IF_TRUE")
                if top_t == T_CONST_BOOL:
                    if (is_true and top_v) or (not is_true and not top_v):
                        if not emit_jump(ST_JMP, target_idx, tuple(stack)):
                            return False, None
                        stack = None
                    continue
                if not emit_truthy_jump(top_t, top_v, is_true, target_idx, tuple(stack)):
                    return False, None

            elif op == "JUMP_FORWARD":
                target_idx = c_off_to_idx.get(argval)
                if target_idx is None:
                    return False, None
                if (stack and stack[-1][0] in (T_I64, T_F64, T_BOOL, T_REF)
                        and idx < target_idx < idx_end
                        and (c_ops[target_idx][1] == "STORE_FAST" or
                             (stack[-1][0] == T_REF and c_ops[target_idx][1] == "LIST_APPEND"))
                        and target_idx not in entry_stacks):
                    # A conditional expression can select different source slots.
                    # Keep the inputs intact and merge into a fresh destination.
                    dst = alloc_slot(1)
                    if dst is None:
                        return False, None
                    join_slots[target_idx] = dst
                    emit(ST_MOV, sa=stack[-1][1], sd=dst)
                    stack[-1] = (stack[-1][0], dst)
                if not emit_jump(ST_JMP, target_idx, tuple(stack)):
                    return False, None
                stack = None

            elif op in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"):
                target_idx = c_off_to_idx.get(argval)
                if target_idx is None:
                    return False, None
                if record_be and continue_op is None:
                    backedges.append(off)
                if continue_op is not None and target_idx == continue_op:
                    # Handled by enclosing producer's backedge poll.
                    if not emit_jump(ST_JMP, target_idx, tuple(stack)):
                        return False, None
                else:
                    if has_caller_mut and depth == 0 and target_idx in loop_hdr_osr:
                        dp_be = add_deopt(resume_pc(target_idx), c_local_slot, c_local_type, stack)
                        if dp_be is None:
                            return False, None
                        emit(ST_SET_OSR_ID, imm=dp_be)
                    emit(ST_POLL_BREAKER)
                    if not emit_jump(ST_JMP, target_idx, tuple(stack)):
                        return False, None
                stack = None

            elif hosted_lists and op == "BUILD_SLICE" and arg == 3:
                if (len(stack) < 4 or stack[-3][0] not in (T_I64, T_NONE) or stack[-2][0] != T_NONE
                        or c_ops[idx-1][1] != "LOAD_CONST" or type(c_ops[idx-1][3]) is not int
                        or c_ops[idx-1][3] != -1 or idx+1 >= idx_end
                        or c_ops[idx+1][1:3] != ("BINARY_OP", 26) or not _prefix_assignment(c_ops, idx+2)):
                    return False, None
                start = stack[-3][1] if stack[-3][0] == T_I64 else stack[-1][1]
                stack[-3:] = [(T_REVERSE_SLICE, start)]

            elif hosted_lists and op == "STORE_SLICE":
                if len(stack) < 4:
                    return False, None
                (vt, value), (ct, base), (lo, _), (hi, stop) = stack[-4:]
                if (vt != T_REVERSE_PREFIX or ct not in _LOCAL_ARRS or base != value[0]
                        or lo != T_NONE or hi != T_I64):
                    return False, None
                emit(ST_LOCAL_REVERSE_PREFIX, sa=base, sb=value[1], sd=stop)
                del stack[-4:]

            elif op == "BINARY_SLICE":
                if len(stack) < 3:
                    return False, None
                et, es = stack.pop()
                st, ss = stack.pop()
                ct, cs = stack.pop()
                if ct not in _ALL_ARRS or st not in (T_I64, T_NONE) or et not in (T_I64, T_NONE):
                    return False, None
                len_s = cs + 1
                zero_s = get_const_slot(T_I64, 0)
                lo_s = alloc_slot(1)
                hi_s = alloc_slot(1)
                if zero_s is None or lo_s is None or hi_s is None:
                    return False, None
                def _emit_dyn_bound(bt, bs, default_s, dst_s):
                    if bt == T_NONE:
                        emit(ST_MOV, sa=default_s, sd=dst_s)
                        return
                    emit(ST_MOV, sa=bs, sd=dst_s)
                    j_nonneg = emit(ST_BR_IGE, sa=dst_s, sb=zero_s)
                    emit(ST_IADD, sa=dst_s, sb=len_s, sd=dst_s)
                    j_ge0 = emit(ST_BR_IGE, sa=dst_s, sb=zero_s)
                    emit(ST_MOV, sa=zero_s, sd=dst_s)
                    body_ir[j_ge0][5] = len(body_ir)
                    body_ir[j_nonneg][5] = len(body_ir)
                    j_le = emit(ST_BR_ILE, sa=dst_s, sb=len_s)
                    emit(ST_MOV, sa=len_s, sd=dst_s)
                    body_ir[j_le][5] = len(body_ir)
                _emit_dyn_bound(st, ss, zero_s, lo_s)
                _emit_dyn_bound(et, es, len_s, hi_s)
                j_ok = emit(ST_BR_IGE, sa=hi_s, sb=lo_s)
                emit(ST_MOV, sa=lo_s, sd=hi_s)
                body_ir[j_ok][5] = len(body_ir)
                stack.append((T_SEQ_SLICE, (ct, cs, lo_s, hi_s)))

            elif op in ("CALL", "CALL_KW"):
                argc = argval
                kw_names = None
                if op == "CALL_KW":
                    if not stack or stack[-1][0] != T_CONST_KWNAMES:
                        return False, None
                    _, kw_names = stack.pop()
                    if len(kw_names) > argc:
                        return False, None
                # CPython 3.14 generator expression invocation: [T_GEN_FN, iter] with CALL 0
                if op == "CALL" and argc == 0 and len(stack) >= 2 and stack[-2][0] == T_GEN_FN:
                    iter_arg = stack.pop()
                    _, (gen_code, citems) = stack.pop()
                    if (len(citems) != len(gen_code.co_freevars)
                            or iter_arg[0] not in ((T_RANGE, T_STR_ITER, T_SEQ_ITER, T_OBJ_ITER) + _STREAM_TYPES)):
                        return False, None
                    fv_map = {nm: citems[k] for k, nm in enumerate(gen_code.co_freevars)}
                    stack.append((T_GENEXPR, [gen_code, iter_arg, fv_map, False]))
                    continue

                if len(stack) < argc + 1:
                    return False, None
                call_args = [stack.pop() for _ in range(argc)]
                call_args.reverse()
                callee_t, callee_v = stack.pop()

                def _const_to_typed(dv):
                    tdv = type(dv)
                    if tdv is bool:
                        ds = get_const_slot(T_I64, 1 if dv else 0)
                        return None if ds is None else (T_BOOL, ds)
                    if tdv is int and -(1 << 62) < dv < (1 << 62):
                        ds = get_const_slot(T_I64, _i64_bits(dv))
                        return None if ds is None else (T_I64, ds)
                    if tdv is float:
                        ds = get_const_slot(T_F64, _f64_bits(dv))
                        return None if ds is None else (T_F64, ds)
                    if tdv is complex:
                        rs = get_const_slot(T_F64, _f64_bits(dv.real))
                        ims = get_const_slot(T_F64, _f64_bits(dv.imag))
                        return None if (rs is None or ims is None) else (T_COMPLEX, (rs, ims))
                    return None

                def _bind_args(pnames, defs, args_list, kwn):
                    n_params = len(pnames)
                    n_defs = len(defs) if defs else 0
                    bound = [None] * n_params
                    if kwn is not None:
                        n_kw = len(kwn)
                        n_pos = len(args_list) - n_kw
                        if n_pos > n_params:
                            return None
                        for pi in range(n_pos):
                            bound[pi] = args_list[pi]
                        for ki, knm in enumerate(kwn):
                            if knm not in pnames:
                                return None
                            pidx = pnames.index(knm)
                            if bound[pidx] is not None:
                                return None
                            bound[pidx] = args_list[n_pos + ki]
                    else:
                        if len(args_list) > n_params:
                            return None
                        for pi, av_item in enumerate(args_list):
                            bound[pi] = av_item
                    def_start = n_params - n_defs
                    for pi in range(n_params):
                        if bound[pi] is None:
                            if pi < def_start:
                                return None
                            cval = _const_to_typed(defs[pi - def_start])
                            if cval is None:
                                return None
                            bound[pi] = cval
                    return bound

                if callee_t == T_DIRECT_FN:
                    params, positional, kinds, result = direct_calls[callee_v]
                    if kw_names and any(k in params[:positional] for k in kw_names):
                        return False, None
                    bound = _bind_args(params, (), call_args, kw_names)
                    if bound is None or result not in (T_I64, T_F64, T_NONE):
                        return False, None
                    borrow = {T_I64_ARR_LOCAL: T_I64_ARR_RW, T_F64_ARR_LOCAL: T_F64_ARR_RW}
                    if tuple(borrow.get(t, t) for t, _ in bound) != kinds:
                        return False, None
                    dst = get_temp_slot(("direct", depth, len(stack)), stack)
                    if dst is None:
                        return False, None
                    # Keep every input live through this barrier. The linker
                    # copies them to an independent frame before writing dst.
                    emit(ST_DIRECT_CALL, sd=dst, imm=(callee_v, tuple(s for _, s in bound)))
                    stack.append((result, -1 if result == T_NONE else dst))
                    continue

                constructing = None
                if standalone and callee_t == T_VOBJ_CLS:
                    init = callee_v.methods["__init__"]
                    if (not _is_inlineable_fn(init)
                            or any(t not in (T_I64, T_F64, T_BOOL) for t, _ in call_args)):
                        return False, None
                    base = alloc_slot(len(callee_v.fields))
                    if base is None:
                        return False, None
                    fields = [(None, base + i) for i in range(len(callee_v.fields))]
                    constructing = (callee_v, callee_v.fields, fields)
                    callee_t, callee_v = T_BOUND_METHOD, (T_VOBJ, constructing, init)

                if callee_t == T_BOUND_METHOD and callee_v[0] in (T_VOBJ, T_OBJ_PTR):
                    _rt_v, recv_vobj, mfn = callee_v
                    callee_t = T_USER_FN
                    callee_v = (None, mfn)
                    call_args = [(_rt_v, recv_vobj)] + call_args
                    argc += 1

                if kw_names is not None and callee_t not in (T_USER_FN, T_PARAM_FN, T_EXACT_TYPE, T_GLOBAL):
                    return False, None

                if callee_t == T_FLOAT_ISINT:
                    if argc != 0:
                        return False, None
                    dst = get_temp_slot(("fi", depth, len(stack)), stack)
                    if dst is None:
                        return False, None
                    emit(ST_FISINT, sa=callee_v, sd=dst)
                    stack.append((T_BOOL, dst))
                    continue

                if callee_t == T_BOUND_METHOD:
                    recv_t, recv_s, mname = callee_v
                    if recv_t == T_REF_BUILDER:
                        if (mname != "append" or argc != 1 or kw_names
                                or call_args[0][0] not in (T_REF, T_REF_SEQ)):
                            return False, None
                        emit(ST_CALL_HELPER, sa=recv_s, sb=reference_slot(*call_args[0]),
                             imm=ST_HELPER_LOCAL_APPEND)
                        stack.append((T_REF, none_slot))
                        continue
                    if standalone and recv_t in (T_ROWS, T_ROW_BUILDER) and mname == "append" and argc == 1:
                        if recv_t == T_ROWS and call_args[0] == (T_ROW_BUILDER, recv_s):
                            emit(ST_LOCAL_APPEND, sa=recv_s, sb=recv_s + 3)
                        elif recv_t == T_ROW_BUILDER and call_args[0][0] == T_I64:
                            emit(ST_LOCAL_APPEND, sa=recv_s + 2, sb=call_args[0][1])
                        else:
                            return False, None
                        stack.append((T_NONE, -1))
                        continue
                    if (standalone and recv_t in (T_EMPTY_LOCAL, T_RECORDS) and mname == "append"
                            and argc == 1 and call_args[0][0] == T_VOBJ):
                        # A copied object could be observed through another
                        # reference. Accept only the immediately preceding
                        # constructor, never a variable or factory return.
                        value = call_args[0][1]
                        if (fresh_record is None or fresh_record[0] != idx or fresh_record[1] is not value
                                or not append_fresh_record(recv_s, value)):
                            return False, None
                        stack.append((T_NONE, -1))
                        continue
                    if recv_t == T_EMPTY_LOCAL and mname == "append" and argc == 1:
                        elem = call_args[0][0]
                        if elem not in (T_I64, T_F64):
                            return False, None
                        recv_t = T_I64_ARR_LOCAL if elem == T_I64 else T_F64_ARR_LOCAL
                        if empty_list_types.setdefault(recv_s, recv_t) != recv_t:
                            return False, None
                        if elem == T_F64 and (recv_s, ST_ARG_I64_SEQ_RW) in local_arr_slots:
                            pos = local_arr_slots.index((recv_s, ST_ARG_I64_SEQ_RW))
                            local_arr_slots[pos] = (recv_s, ST_ARG_F64_SEQ_RW)
                    if recv_t in _LOCAL_ARRS and mname == "append" and argc == 1:
                        at, av = call_args[0]
                        if at != (T_I64 if recv_t == T_I64_ARR_LOCAL else T_F64):
                            return False, None
                        if typed_lists:
                            emit(ST_LOCAL_APPEND, sa=recv_s, sb=av)
                        else:
                            emit(ST_CALL_HELPER, sa=recv_s, sb=av, imm=ST_HELPER_LOCAL_APPEND)
                        stack.append((T_NONE, -1))
                        continue
                    if private_lists and (recv_t in _LOCAL_ARRS or recv_t == T_EMPTY_LOCAL):
                        if mname in ("clear", "reverse") and argc == 0:
                            emit(ST_LOCAL_CLEAR if mname == "clear" else ST_LOCAL_REVERSE, sa=recv_s)
                            stack.append((T_NONE, -1))
                            continue
                        if hosted_lists and mname == "insert" and recv_t in _LOCAL_ARRS and argc == 2:
                            if (kw_names or call_args[0][0] != T_I64 or
                                    call_args[1][0] != (T_I64 if recv_t == T_I64_ARR_LOCAL else T_F64)):
                                return False, None
                            emit(ST_LOCAL_INSERT, sa=recv_s, sb=call_args[0][1], sd=call_args[1][1])
                            stack.append((T_NONE, -1))
                            continue
                        if mname == "pop" and recv_t in _LOCAL_ARRS and argc <= 1:
                            if argc and call_args[0][0] != T_I64:
                                return False, None
                            index = call_args[0][1] if argc else get_const_slot(T_I64, _i64_bits(-1))
                            dst = get_temp_slot(("pop", depth, len(stack)), stack)
                            if index is None or dst is None:
                                return False, None
                            emit(ST_LOCAL_POP, sa=recv_s, sb=index, sd=dst)
                            stack.append((T_I64 if recv_t == T_I64_ARR_LOCAL else T_F64, dst))
                            continue
                    if has_caller_mut and mname in ("append", "add"):
                        # Every container mutation needs an exact resume checkpoint right after its POP_TOP.
                        if depth > 0 or idx + 1 >= idx_end or c_ops[idx + 1][1] != "POP_TOP":
                            return False, None
                        need_osr_after_pop = True
                    if recv_t == T_PY_LIST and mname == "append" and argc == 1:
                        at, av = call_args[0]
                        if at == T_I64:
                            emit(ST_CALL_HELPER, sa=recv_s, sb=av, imm=ST_HELPER_LIST_APPEND_I64)
                        elif at == T_F64:
                            emit(ST_CALL_HELPER, sa=recv_s, sb=av, imm=ST_HELPER_LIST_APPEND_F64)
                        elif at in (T_PYOBJ, T_PY_LIST, T_PY_DICT, T_PY_SET):
                            emit(ST_CALL_HELPER, sa=recv_s, sb=av, imm=ST_HELPER_LIST_APPEND_OBJ)
                        else:
                            return False, None
                        stack.append((T_NONE, -1))
                        continue
                    if recv_t == T_VSET and mname == "add" and argc == 1:
                        at, av = call_args[0]
                        if at != T_I64:
                            return False, None
                        emit(ST_CALL_HELPER, sa=recv_s, sb=av, imm=ST_HELPER_VSET_ADD)
                        stack.append((T_NONE, -1))
                        continue
                    if recv_t == T_VDICT and mname == "get" and argc == 2:
                        (kt, kv), (dt, dv) = call_args
                        kv = map_key(recv_s, kt, kv)
                        if kv is None or dt not in (T_I64, T_F64):
                            return False, None
                        prev_vt = dict_val_type.get(recv_s)
                        if prev_vt is not None and prev_vt != dt:
                            return False, None
                        dst = get_temp_slot(("vdg", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        emit(ST_MOV, sa=dv, sd=dst)
                        emit(ST_CALL_HELPER, sa=recv_s, sb=kv, sd=dst, imm=ST_HELPER_VDICT_GET)
                        dict_val_type[recv_s] = dt
                        stack.append((dt, dst))
                        continue
                    if recv_t == T_VDICT and mname in ("keys", "values", "items") and argc == 0:
                        stack.append((T_VDICT_VIEW, (recv_s, mname)))
                        continue
                    if recv_t == T_PY_SET and mname == "add" and argc == 1:
                        at, av = call_args[0]
                        if at == T_I64:
                            emit(ST_CALL_HELPER, sa=recv_s, sb=av, imm=ST_HELPER_SET_ADD_I64)
                        elif at in (T_PYOBJ, T_PY_LIST, T_PY_DICT, T_PY_SET):
                            emit(ST_CALL_HELPER, sa=recv_s, sb=av, imm=ST_HELPER_SET_ADD_OBJ)
                        else:
                            return False, None
                        stack.append((T_NONE, -1))
                        continue
                    if recv_t == T_PY_DICT and mname == "get" and argc == 2:
                        (kt, kv), (dt, dv) = call_args
                        if dt == T_I64 and kt in (T_PYOBJ, T_I64):
                            dst = get_temp_slot(("dg", depth, len(stack)), stack)
                            if dst is None:
                                return False, None
                            emit(ST_MOV, sa=dv, sd=dst)
                            hid = ST_HELPER_DICT_GET_OBJ_I64 if kt == T_PYOBJ else ST_HELPER_DICT_GET_I64_I64
                            emit(ST_CALL_HELPER, sa=recv_s, sb=kv, sd=dst, imm=hid)
                            dict_val_type.setdefault(recv_s, T_I64)
                            stack.append((T_I64, dst))
                            continue
                        if dt == T_F64 and kt == T_I64:
                            dst = get_temp_slot(("dgf", depth, len(stack)), stack)
                            if dst is None:
                                return False, None
                            emit(ST_MOV, sa=dv, sd=dst)
                            emit(ST_CALL_HELPER, sa=recv_s, sb=kv, sd=dst, imm=ST_HELPER_DICT_GET_I64_F64)
                            dict_val_type[recv_s] = T_F64
                            stack.append((T_F64, dst))
                            continue
                        return False, None
                    if recv_t == T_PY_DICT and mname in ("keys", "values", "items") and argc == 0:
                        stack.append((T_DICT_VIEW, (recv_s, mname)))
                        continue
                    if recv_t in (T_PYOBJ, T_STR, T_VSTR, T_VBYTES) and mname in (
                            "strip", "lstrip", "rstrip", "lower", "upper",
                            "startswith", "endswith", "find", "count", "split"):
                        has_b_ctx = any(_op == "LOAD_CONST" and type(_av) is bytes for _, _op, _, _av in c_ops)
                        if recv_t == T_VBYTES:
                            is_b = True
                        elif recv_t in (T_VSTR, T_STR):
                            is_b = False
                        else:
                            if argc == 1 and call_args[0][0] in (T_CONST_VBYTES, T_VBYTES):
                                is_b = True
                            elif argc == 1 and call_args[0][0] in (T_CONST_VSTR, T_VSTR, T_STR):
                                is_b = False
                            else:
                                is_b = has_b_ctx
                        if recv_t in (T_VSTR, T_VBYTES):
                            src_v = recv_s
                        elif recv_t == T_STR:
                            src_v = alloc_slot(2)
                            if src_v is None:
                                return False, None
                            emit(ST_MOV, sa=recv_s, sd=src_v)
                            emit(ST_MOV, sa=recv_s + 2, sd=src_v + 1)
                        else:
                            src_v = alloc_slot(2)
                            if src_v is None:
                                return False, None
                            emit(ST_CALL_HELPER, sa=recv_s, sd=src_v,
                                 imm=ST_HELPER_VSTR_FROM_BYTES if is_b else ST_HELPER_VSTR_FROM_STR)
                        vt = T_VBYTES if is_b else T_VSTR
                        if mname in ("strip", "lstrip", "rstrip") and argc == 0:
                            dst_v = alloc_slot(2)
                            if dst_v is None:
                                return False, None
                            if mname == "strip":
                                hid = ST_HELPER_VSTR_STRIP_BYTES if is_b else ST_HELPER_VSTR_STRIP_STR
                            elif mname == "lstrip":
                                hid = ST_HELPER_VSTR_LSTRIP_BYTES if is_b else ST_HELPER_VSTR_LSTRIP_STR
                            else:
                                hid = ST_HELPER_VSTR_RSTRIP_BYTES if is_b else ST_HELPER_VSTR_RSTRIP_STR
                            emit(ST_CALL_HELPER, sa=src_v, sd=dst_v, imm=hid)
                            if src_v in ephemeral_vstr_slots:
                                ephemeral_vstr_slots.add(dst_v)
                            stack.append((vt, dst_v))
                            continue
                        if mname in ("lower", "upper") and argc == 0:
                            hold_s = alloc_slot(1)
                            dst_v = alloc_slot(2)
                            if hold_s is None or dst_v is None:
                                return False, None
                            hid = ST_HELPER_VSTR_LOWER if mname == "lower" else ST_HELPER_VSTR_UPPER
                            emit(ST_CALL_HELPER, sa=src_v, sb=hold_s, sd=dst_v, imm=hid)
                            ephemeral_vstr_slots.add(dst_v)
                            stack.append((vt, dst_v))
                            continue
                        if mname in ("startswith", "endswith", "find", "count") and argc == 1:
                            lt_a, lv_a = call_args[0]
                            if is_b:
                                if lt_a == T_CONST_VBYTES:
                                    lit_s = get_vlit_slot(lv_a)
                                elif lt_a == T_VBYTES:
                                    lit_s = lv_a
                                else:
                                    return False, None
                            else:
                                if lt_a == T_CONST_VSTR:
                                    lit_s = get_vlit_slot(lv_a)
                                elif lt_a == T_VSTR:
                                    lit_s = lv_a
                                elif lt_a == T_STR:
                                    lit_s = alloc_slot(2)
                                    if lit_s is None:
                                        return False, None
                                    emit(ST_MOV, sa=lv_a, sd=lit_s)
                                    emit(ST_MOV, sa=lv_a + 2, sd=lit_s + 1)
                                else:
                                    return False, None
                            dst = get_temp_slot(("vs", depth, len(stack)), stack)
                            if lit_s is None or dst is None:
                                return False, None
                            hid = (ST_HELPER_VSTR_STARTSWITH if mname == "startswith"
                                   else ST_HELPER_VSTR_ENDSWITH if mname == "endswith"
                                   else ST_HELPER_VSTR_FIND if mname == "find"
                                   else ST_HELPER_VSTR_COUNT)
                            emit(ST_CALL_HELPER, sa=src_v, sb=lit_s, sd=dst, imm=hid)
                            stack.append((T_I64 if mname in ("find", "count") else T_BOOL, dst))
                            continue
                        if mname == "split" and argc in (0, 1):
                            if argc == 0:
                                stack.append((T_VSTR_SPLIT_STREAM, (is_b, src_v, None)))
                                continue
                            lt_a, lv_a = call_args[0]
                            if is_b:
                                if lt_a == T_CONST_VBYTES and len(lv_a) > 0:
                                    sep_s = get_vlit_slot(lv_a)
                                elif lt_a == T_VBYTES:
                                    sep_s = lv_a
                                else:
                                    return False, None
                            else:
                                if lt_a == T_CONST_VSTR and len(lv_a) > 0:
                                    sep_s = get_vlit_slot(lv_a)
                                elif lt_a == T_VSTR:
                                    sep_s = lv_a
                                else:
                                    return False, None
                            if sep_s is None:
                                return False, None
                            stack.append((T_VSTR_SPLIT_STREAM, (is_b, src_v, sep_s)))
                            continue
                        return False, None
                    return False, None

                if callee_t == T_SELF_FN:
                    if argc != callee_v or any(t != T_I64 for t, _ in call_args):
                        return False, None
                    dst = get_temp_slot(("sc_self", depth, len(stack)), stack)
                    if dst is None:
                        return False, None
                    if argc == 1:
                        emit(ST_CALL_HELPER, sa=call_args[0][1], sd=dst, imm=ST_HELPER_SELF_CALL_I64_1)
                    else:
                        emit(ST_CALL_HELPER, sa=call_args[0][1], sb=call_args[1][1], sd=dst, imm=ST_HELPER_SELF_CALL_I64_2)
                    stack.append((T_I64, dst))
                    continue

                if callee_t == T_EXACT_TYPE:
                    adapter = _native_planner_adapter()
                    get_version = getattr(adapter, "stencil_type_version", None)
                    version = get_version(callee_v) if get_version else None
                    if get_version is not None and not version:
                        return False, None
                    plain = "__slots__" not in callee_v.__dict__
                    if plain and (not version or has_caller_mut or has_heap_writes
                                  or any(k not in (ST_ARG_I64, ST_ARG_F64) for k in arg_kinds)):
                        return False, None
                    constructor = _inspect_vobj_class_stencil(callee_v)
                    if constructor is not None:
                        init_pnames, vfields, expressions = constructor
                        init_fn = callee_v.__dict__.get("__init__")
                        init_defs = getattr(init_fn, "__defaults__", None) or ()
                        full_args = _bind_args(init_pnames, init_defs, call_args, kw_names)
                        if (full_args is not None
                                and all(t in (T_I64, T_F64, T_BOOL) for t, _ in full_args)
                                and add_mguard(callee_v, "__init__", init_fn)):
                            if version:
                                constructor_guards[callee_v, "__init__"] = version, init_fn.__code__
                            if plain:
                                plain_records.add(callee_v)
                            values = []
                            for expr in expressions:
                                typ, slot = full_args[expr[0]]
                                if len(expr) == 3:
                                    other, rhs = full_args[expr[2]]
                                    if typ != other or typ not in (T_I64, T_F64):
                                        return False, None
                                    ops_by_kind = ({0: ST_IADD, 5: ST_IMUL, 10: ST_ISUB} if typ == T_I64
                                                   else {0: ST_FADD, 5: ST_FMUL, 10: ST_FSUB})
                                    out = alloc_slot()
                                    if out is None:
                                        return False, None
                                    emit(ops_by_kind[expr[1]], sa=slot, sb=rhs, sd=out)
                                    slot = out
                                values.append((typ, slot))
                            stack.append((T_VOBJ, (callee_v, vfields, tuple(values))))
                            continue
                    return False, None

                if callee_t in (T_USER_FN, T_PARAM_FN):
                    if callee_t == T_USER_FN:
                        cname, cfn = callee_v
                        if cname is not None and not add_gguard(cname, cfn):
                            return False, None
                    else:
                        cfn = callee_v
                        if depth == 0:
                            synth_calls[off] = cfn
                    ccode = cfn.__code__
                    if cfn.__globals__ is not fn_globals:
                        return False, None
                    if private_lists:
                        if (callee_t != T_USER_FN or (cname is None and not standalone)
                                or (standalone and cfn in active_helpers and recursive is None)
                                or cfn.__builtins__ is not fn.__builtins__
                                or cfn.__defaults__ is not None or cfn.__kwdefaults__ is not None
                                or (cname is not None and inline_codes.setdefault(cname, ccode) is not ccode)
                                or any(t not in (T_I64, T_F64, T_BOOL) + private_containers
                                       for t, _ in call_args)):
                            return False, None
                    c_pnames = ccode.co_varnames[:ccode.co_argcount]
                    if kw_names and ccode.co_posonlyargcount and any(
                            name in c_pnames[:ccode.co_posonlyargcount] for name in kw_names):
                        return False, None
                    c_defs = getattr(cfn, "__defaults__", None) or ()
                    bound_args = _bind_args(c_pnames, c_defs, call_args, kw_names)
                    if bound_args is None:
                        return False, None
                    call_args = bound_args
                    if recursive is not None:
                        target_fn, signature_args, params, entry, helper = recursive
                        if cfn is not target_fn or len(call_args) != len(signature_args):
                            return False, None
                        skip_array = int(signature_args[0][0] == T_I64_ARR_LOCAL)
                        if skip_array and call_args[0] != signature_args[0]:
                            return False, None
                        scalars = call_args[skip_array:]
                        if any(t != T_I64 for t, _ in scalars):
                            return False, None
                        values = alloc_slot(len(scalars))
                        result = alloc_slot(1)
                        if values is None or result is None:
                            return False, None
                        for i, (_, slot) in enumerate(scalars):
                            emit(ST_MOV, sa=slot, sd=values + i)
                        call = emit(ST_CALL_HELPER, sa=values, sb=params, sd=result, imm=helper)
                        body_ir[call][5] = entry
                        stack.append((T_I64, result))
                        continue
                    has_records = any(t == T_RECORDS for t, _ in call_args)
                    if not has_records and len(ccode.co_code) > helper_budget:
                        return False, None
                    borrowed = (T_I64_ARR_RO, T_F64_ARR_RO, T_OBJ_PTR)
                    if private_lists:
                        # The caller owns the descriptor across this entire
                        # inlined call. No borrowed Python containers enter it.
                        borrowed = private_containers
                    streams = [p for p, (t, _) in zip(c_pnames, call_args) if t == T_LISTCOMP_STREAM]
                    if (streams or (has_records and not standalone)) and (
                                    len(streams) > 1 or depth or has_heap_writes or has_caller_mut
                                    or cfn.__builtins__ is not fn.__builtins__
                                    or any(v.source[0] != T_RANGE or not _straight_line_consumer(v.ops, v.end)
                                           for t, v in call_args if t == T_LISTCOMP_STREAM)
                                    or any(t not in (T_I64, T_F64, T_BOOL, T_LISTCOMP_STREAM, T_RECORDS)
                                           for t, _ in call_args)):
                        return False, None
                    batch_call = depth == 0 and batch is ccode
                    writes_buffer = writable and any(t in (T_I64_ARR_RW, T_F64_ARR_RW)
                                                     for t, _ in call_args)
                    if batch_call or writes_buffer:
                        borrowed += (T_I64_ARR_RW, T_F64_ARR_RW)
                    if any(t not in (T_I64, T_F64, T_BOOL, T_COMPLEX, T_VOBJ, T_LISTCOMP_STREAM, T_RECORDS) + borrowed
                           for t, _ in call_args):
                        return False, None
                    seen_vobj_slots = set()
                    for at, av in call_args:
                        if at == T_VOBJ:
                            for _et, es in av[2]:
                                if es in seen_vobj_slots:
                                    vobj_aliased_slots.add(es)
                                seen_vobj_slots.add(es)
                    in_ops, in_o2i, in_ret = _expand_bytecode(ccode)
                    if not in_ops or in_ret is None:
                        return False, None
                    if streams and not _single_stream_loop(in_ops, streams[0],
                                                           nested_indices=in_o2i if has_records else None):
                        return False, None
                    if writes_buffer and not batch_call:
                        from ._stencil_batch import can_share_update
                        if (not cname or idx + 1 >= idx_end or c_ops[idx+1][1] != "POP_TOP"
                                or not can_share_update(fn, cfn, in_ops, call_args, arg_kinds)):
                            return False, None
                        guard_flags |= ST_GUARD_DISJOINT
                    elif not private_lists and not batch_call and any(t in borrowed for t, _ in call_args):
                        # No stores or escaping aliases through a borrowed view.
                        views = {p for p, (t, _) in zip(c_pnames, call_args)
                                 if t in (T_I64_ARR_RO, T_F64_ARR_RO)}
                        for pos, (_, op, _, name) in enumerate(in_ops):
                            if (op in ("STORE_ATTR", "STORE_SUBSCR", "CALL_KW")
                                    or (op == "STORE_FAST" and name in c_pnames)):
                                return False, None
                            if op == "CALL":
                                # Guarded len(view) reads the adjacent length
                                # slot without calling Python or exposing it.
                                if (cfn.__builtins__ is not fn.__builtins__
                                        or _len_local(in_ops, pos) not in views):
                                    return False, None
                    in_lslot = {}
                    in_ltype = {}
                    for k, (at, av) in enumerate(call_args):
                        anm = ccode.co_varnames[k]
                        if at in (T_LISTCOMP_STREAM, T_RECORDS):
                            in_lslot[anm] = av
                            in_ltype[anm] = at
                        elif at in borrowed:
                            # Preserve the adjacent pointer/length slots. The
                            # parent owns all buffer lifetimes and type checks.
                            in_lslot[anm] = av
                            in_ltype[anm] = at
                        elif at == T_VOBJ:
                            in_lslot[anm] = av
                            in_ltype[anm] = T_VOBJ
                        elif at == T_COMPLEX:
                            pr = alloc_slot(1)
                            pi = alloc_slot(1)
                            if pr is None or pi is None:
                                return False, None
                            emit(ST_MOV, sa=av[0], sd=pr)
                            emit(ST_MOV, sa=av[1], sd=pi)
                            in_lslot[anm] = (pr, pi)
                            in_ltype[anm] = T_COMPLEX
                        else:
                            # Copy arg into dedicated inline param slot so callee writes can't alias caller.
                            ps = alloc_slot(1)
                            if ps is None:
                                return False, None
                            emit(ST_MOV, sa=av, sd=ps)
                            in_lslot[anm] = ps
                            in_ltype[anm] = at
                    ret_slot = get_temp_slot(("inret", depth, len(stack)), stack)
                    if ret_slot is None:
                        return False, None
                    child = None
                    if (standalone and cname and cname in ccode.co_names
                            and any(op == "LOAD_GLOBAL" and name == cname for _, op, _, name in in_ops)):
                        # Each call has its own scalar frame. An optional
                        # leading integer array is shared read-only. Exclude
                        # all mutation, other calls and implicit Python state.
                        if (not call_args or set(ccode.co_names) != {cname}
                                or any(op.startswith(("BUILD_", "STORE_SUBSCR", "STORE_ATTR", "JUMP_BACKWARD"))
                                       for _, op, _, _ in in_ops)):
                            return False, None
                        skip_array = int(call_args[0][0] == T_I64_ARR_LOCAL)
                        scalars = call_args[skip_array:]
                        if not 1 <= len(scalars) <= 4 or any(t != T_I64 for t, _ in scalars):
                            return False, None
                        params = in_lslot[c_pnames[skip_array]]
                        if any(in_lslot[p] != params + i for i, p in enumerate(c_pnames[skip_array:])):
                            return False, None
                        helper = ST_NATIVE_CALL + len(scalars) - 1 + 4 * skip_array
                        call = emit(ST_CALL_HELPER, sa=params, sb=params, sd=ret_slot, imm=helper)
                        skip = emit(ST_JMP)
                        entry = len(body_ir)
                        body_ir[call][5] = entry
                        child = (cfn, call_args, params, entry, helper)
                    callee_fb = extra_fbs.setdefault(id(ccode), {})
                    if standalone:
                        active_helpers.add(cfn)
                    ok, rtype = compile_body(
                        in_ops, in_o2i, in_lslot, in_ltype,
                        depth=depth + 1, fb_dict=callee_fb, record_be=False, inline_ret_slot=ret_slot,
                        recursive=child,
                        row_builders=builders.get(ccode.co_name) if builders and fn_globals.get(ccode.co_name) is cfn else None,
                    )
                    if standalone:
                        active_helpers.remove(cfn)
                    if not ok or rtype is None:
                        return False, None
                    if child is not None:
                        if rtype != T_I64:
                            return False, None
                        emit(ST_RET_I64, sa=ret_slot)
                        body_ir[skip][5] = len(body_ir)
                    if constructing is not None:
                        if rtype != T_NONE or any(t is None for t, _ in constructing[2]):
                            return False, None
                        fresh_record = (idx + 1, constructing)
                        stack.append((T_VOBJ, constructing))
                        if standalone:
                            literal_records[len(stack) - 1] = stack[-1]
                    elif isinstance(rtype, tuple) and rtype[0] in (T_VTUP, T_I64_PAIR, T_COMPLEX, T_VOBJ, T_RECORDS, T_ROWS):
                        stack.append(rtype)
                    elif rtype in (T_I64, T_F64, T_BOOL):
                        stack.append((rtype, ret_slot))
                    elif rtype == T_NONE:
                        stack.append((T_NONE, -1))
                    else:
                        return False, None
                    continue

                if callee_t != T_GLOBAL:
                    return False, None
                callee_nm = callee_v
                if kw_names is not None:
                    if callee_nm == "complex":
                        bound_c = _bind_args(("real", "imag"), (0.0, 0.0), call_args, kw_names)
                        if bound_c is None:
                            return False, None
                        call_args = bound_c
                        argc = 2
                    else:
                        return False, None
                if standalone and callee_nm == "array" and argc == 2:
                    # The closed planner certifies a fresh list expression.
                    # Its numeric column already has the target representation.
                    code_kind, typecode = call_args[0]
                    expected = {"d": T_F64_ARR_LOCAL, "q": T_I64_ARR_LOCAL}
                    if (code_kind != T_CONST_VSTR or typecode not in expected
                            or call_args[1][0] != expected[typecode]):
                        return False, None
                    stack.append(call_args[1])
                    continue
                if (standalone and not depth and callee_nm == "str" and argc == 1
                        and call_args[0][0] in (T_I64, T_F64, T_BOOL, T_CMP, T_NONE)
                        and idx + 1 < idx_end and c_ops[idx + 1][1] == "RETURN_VALUE"):
                    # The only observer of this entry result is print. It
                    # already applies Python's scalar string conversion.
                    stack.append(call_args[0])
                    continue
                if callee_nm == "complex" and argc in (0, 1, 2):
                    if any(t not in (T_I64, T_F64) for t, _ in call_args):
                        return False, None
                    fzero_s = get_const_slot(T_F64, 0)
                    if fzero_s is None:
                        return False, None
                    def _to_f64_s(at, av, tag):
                        if at == T_F64:
                            return av
                        cv = get_temp_slot((tag, depth, len(stack)), stack)
                        if cv is None:
                            return None
                        emit(ST_I64_TO_F64, sa=av, sd=cv)
                        return cv
                    re_s = fzero_s if argc == 0 else _to_f64_s(call_args[0][0], call_args[0][1], "cx_r")
                    im_s = fzero_s if argc < 2 else _to_f64_s(call_args[1][0], call_args[1][1], "cx_i")
                    if re_s is None or im_s is None:
                        return False, None
                    stack.append((T_COMPLEX, (re_s, im_s)))
                    continue
                if callee_nm == "range" and argc in (1, 2, 3):
                    if any(t != T_I64 for t, _ in call_args):
                        return False, None
                    guard_flags |= ST_GUARD_RANGE
                    if argc == 3:
                        triple = range_alloc.get(idx)
                        if triple is None:
                            s_cs = alloc_slot(2)
                            s_step = alloc_slot(1)
                            if s_cs is None or s_step is None:
                                return False, None
                            triple = (s_cs, s_step)
                            range_alloc[idx] = triple
                        s_cs, s_step = triple
                        emit(ST_MOV, sa=call_args[0][1], sd=s_cs)
                        emit(ST_MOV, sa=call_args[1][1], sd=s_cs + 1)
                        emit(ST_MOV, sa=call_args[2][1], sd=s_step)
                        stack.append((T_RANGE_STEP, (s_cs, s_step)))
                    else:
                        pair = range_alloc.get(idx)
                        if pair is None:
                            s_cur = alloc_slot(1)
                            s_stop = alloc_slot(1)
                            if s_cur is None or s_stop is None:
                                return False, None
                            pair = (s_cur, s_stop)
                            range_alloc[idx] = pair
                        s_cur, s_stop = pair
                        if argc == 1:
                            zero_s = get_const_slot(T_I64, 0)
                            if zero_s is None:
                                return False, None
                            emit(ST_MOV, sa=zero_s, sd=s_cur)
                            emit(ST_MOV, sa=call_args[0][1], sd=s_stop)
                            stack.append((T_RANGE, (s_cur, s_stop, True)))
                        else:
                            emit(ST_MOV, sa=call_args[0][1], sd=s_cur)
                            emit(ST_MOV, sa=call_args[1][1], sd=s_stop)
                            stack.append((T_RANGE, (s_cur, s_stop, False)))
                elif callee_nm == "sum" and argc in (1, 2):
                    iter_arg = call_args[0]
                    start_arg = call_args[1] if argc == 2 else None
                    if start_arg is not None and start_arg[0] not in (T_I64, T_F64):
                        return False, None
                    guard_flags |= ST_GUARD_SUM
                    acc_s = alloc_slot(2)
                    has_s = alloc_slot(1)
                    zero_s = get_const_slot(T_I64, 0)
                    one_s = get_const_slot(T_I64, 1)
                    if acc_s is None or has_s is None or zero_s is None or one_s is None:
                        return False, None
                    sum_mode = None
                    init_idx = None
                    if start_arg is None:
                        emit(ST_MOV, sa=zero_s, sd=acc_s)
                        emit(ST_MOV, sa=zero_s, sd=acc_s + 1)
                        emit(ST_MOV, sa=zero_s, sd=has_s)
                    elif start_arg[0] == T_F64:
                        sum_mode = T_F64
                        emit(ST_MOV, sa=start_arg[1], sd=acc_s)
                        emit(ST_MOV, sa=zero_s, sd=acc_s + 1)
                    else:
                        init_idx = emit(ST_MOV, sa=start_arg[1], sd=acc_s)
                        emit(ST_MOV, sa=zero_s, sd=acc_s + 1)
                        emit(ST_MOV, sa=zero_s, sd=has_s)

                    def _on_sum_elem(yt, yv):
                        nonlocal sum_mode
                        if yt not in (T_I64, T_F64):
                            return False
                        if sum_mode is None:
                            sum_mode = yt
                            if yt == T_F64 and init_idx is not None:
                                body_ir[init_idx][0] = ST_I64_TO_F64_EXACT
                        if sum_mode == T_F64:
                            if yt == T_I64:
                                conv = get_temp_slot(("sumc", depth, len(stack)), stack)
                                if conv is None:
                                    return False
                                emit(ST_I64_TO_F64_EXACT, sa=yv, sd=conv)
                                yv = conv
                            emit(ST_FSUM_ACC, sa=acc_s, sb=yv)
                            if start_arg is None or start_arg[0] == T_I64:
                                emit(ST_MOV, sa=one_s, sd=has_s)
                        else:
                            if yt != T_I64:
                                return False
                            emit(ST_IADD, sa=acc_s, sb=yv, sd=acc_s)
                        return True

                    if not emit_iterable_reduce(iter_arg, _on_sum_elem) or sum_mode is None:
                        return False, None
                    if sum_mode == T_F64:
                        if start_arg is None or start_arg[0] == T_I64:
                            br_ok = emit(ST_BR_INE, sa=has_s, sb=zero_s)
                            emit(ST_DEOPT)
                            body_ir[br_ok][5] = len(body_ir)
                        dst = get_temp_slot(("sumr", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        emit(ST_FSUM_FIN, sa=acc_s, sd=dst)
                        stack.append((T_F64, dst))
                    else:
                        stack.append((T_I64, acc_s))
                elif callee_nm in ("max", "min") and argc == 1:
                    iter_arg = call_args[0]
                    is_max = (callee_nm == "max")
                    guard_flags |= (ST_GUARD_MAX if is_max else ST_GUARD_MIN)
                    acc_s = alloc_slot(2)
                    zero_s = get_const_slot(T_I64, 0)
                    if acc_s is None or zero_s is None:
                        return False, None
                    emit(ST_MOV, sa=zero_s, sd=acc_s + 1)
                    mm_type = None

                    def _on_mm_elem(yt, yv):
                        nonlocal mm_type
                        if yt not in (T_I64, T_F64):
                            return False
                        if mm_type is None:
                            mm_type = yt
                        elif mm_type != yt:
                            return False
                        if yt == T_F64:
                            emit(ST_FMAX_ACC if is_max else ST_FMIN_ACC, sa=acc_s, sb=yv)
                        else:
                            emit(ST_IMAX_ACC if is_max else ST_IMIN_ACC, sa=acc_s, sb=yv)
                        return True

                    if not emit_iterable_reduce(iter_arg, _on_mm_elem) or mm_type is None:
                        return False, None
                    br_ok = emit(ST_BR_INE, sa=acc_s + 1, sb=zero_s)
                    emit(ST_DEOPT)
                    body_ir[br_ok][5] = len(body_ir)
                    stack.append((mm_type, acc_s))
                elif callee_nm in ("any", "all") and argc == 1:
                    iter_arg = call_args[0]
                    is_any = (callee_nm == "any")
                    guard_flags |= (ST_GUARD_ANY if is_any else ST_GUARD_ALL)
                    res_s = alloc_slot(1)
                    zero_s = get_const_slot(T_I64, 0)
                    one_s = get_const_slot(T_I64, 1)
                    if res_s is None or zero_s is None or one_s is None:
                        return False, None
                    emit(ST_MOV, sa=(zero_s if is_any else one_s), sd=res_s)
                    hit_jumps = []

                    def _on_bool_elem(yt, yv):
                        return emit_truthy_raw(yt, yv, is_any, hit_jumps)

                    if not emit_iterable_reduce(iter_arg, _on_bool_elem):
                        return False, None
                    j_done = emit(ST_JMP)
                    hit_pos = len(body_ir)
                    for hj in hit_jumps:
                        body_ir[hj][5] = hit_pos
                    emit(ST_MOV, sa=(one_s if is_any else zero_s), sd=res_s)
                    body_ir[j_done][5] = len(body_ir)
                    stack.append((T_BOOL, res_s))
                elif callee_nm == "list" and argc == 0:
                    guard_flags |= ST_GUARD_LIST
                    dst = alloc_slot(1)
                    if dst is None:
                        return False, None
                    emit(ST_CALL_HELPER, sd=dst, imm=ST_HELPER_LIST_NEW)
                    stack.append((T_PY_LIST, dst))
                elif callee_nm == "dict" and argc == 0:
                    guard_flags |= ST_GUARD_DICT
                    dst = alloc_slot(1)
                    if dst is None:
                        return False, None
                    if private_map_target(idx):
                        emit(ST_CALL_HELPER, sd=dst, imm=ST_HELPER_VDICT_NEW)
                        stack.append((T_VDICT, dst))
                    else:
                        emit(ST_CALL_HELPER, sd=dst, imm=ST_HELPER_DICT_NEW)
                        stack.append((T_PY_DICT, dst))
                elif callee_nm == "set" and argc == 0:
                    guard_flags |= ST_GUARD_SET
                    dst = alloc_slot(1)
                    if dst is None:
                        return False, None
                    if private_map_target(idx, is_set=True):
                        emit(ST_CALL_HELPER, sd=dst, imm=ST_HELPER_VSET_NEW)
                        stack.append((T_VSET, dst))
                    else:
                        emit(ST_CALL_HELPER, sd=dst, imm=ST_HELPER_SET_NEW)
                        stack.append((T_PY_SET, dst))
                elif callee_nm == "list" and argc == 1:
                    at, av = call_args[0]
                    if at not in (T_RANGE, T_RANGE_STEP):
                        return False, None
                    if not private_lists and (at != T_RANGE or not av[2]):
                        return False, None
                    if len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                        return False, None
                    guard_flags |= ST_GUARD_LIST
                    arr_slot = alloc_slot(2)
                    if arr_slot is None:
                        return False, None
                    add_local_array(arr_slot, T_I64)
                    if private_lists:
                        # Range lowering already owns adjacent start/stop slots.
                        step = av[1] if at == T_RANGE_STEP else get_const_slot(T_I64, 1)
                        if step is None:
                            return False, None
                        emit(ST_LOCAL_RANGE, sa=arr_slot, sb=av[0], sd=step)
                        if hosted_lists and not stack and idx+1 < idx_end and c_ops[idx+1][1] == "STORE_FAST":
                            fresh_lists[c_ops[idx+1][3]] = arr_slot
                    else:
                        emit(ST_INIT_RANGE, sa=arr_slot, sb=av[1])
                    stack.append((T_I64_ARR_LOCAL, arr_slot))
                elif callee_nm == "zip" and argc in (2, 3):
                    if any(t not in (_ALL_ARRS + (T_RANGE, T_STR, T_OBJ_LIST, T_SEQ_ITER, T_STR_ITER, T_REF_SEQ))
                           for t, _ in call_args):
                        return False, None
                    guard_flags |= ST_GUARD_ZIP
                    stack.append((T_ZIP_STREAM, tuple(call_args)))
                elif callee_nm == "enumerate" and argc in (1, 2):
                    seq_item = call_args[0]
                    if seq_item[0] not in (_ALL_ARRS + (T_RANGE, T_STR, T_OBJ_LIST, T_KEY_ARR, T_REF_SEQ) + _STREAM_TYPES):
                        return False, None
                    if argc == 2:
                        if call_args[1][0] != T_I64:
                            return False, None
                        start_s = call_args[1][1]
                    else:
                        start_s = get_const_slot(T_I64, 0)
                        if start_s is None:
                            return False, None
                    if not standalone:
                        guard_flags |= ST_GUARD_ENUMERATE
                    stack.append((T_ENUM_STREAM, (seq_item, start_s)))
                elif callee_nm == "map" and argc == 2:
                    fn_item, seq_item = call_args
                    if fn_item[0] not in (T_GLOBAL, T_USER_FN, T_LAMBDA):
                        return False, None
                    if seq_item[0] not in (_ALL_ARRS + (T_RANGE, T_STR, T_OBJ_LIST) + _STREAM_TYPES):
                        return False, None
                    guard_flags |= ST_GUARD_MAP
                    stack.append((T_MAP_STREAM, (fn_item, seq_item)))
                elif callee_nm == "filter" and argc == 2:
                    fn_item, seq_item = call_args
                    if fn_item[0] not in (T_NONE, T_USER_FN, T_LAMBDA):
                        return False, None
                    if seq_item[0] not in (_ALL_ARRS + (T_RANGE, T_STR, T_OBJ_LIST) + _STREAM_TYPES):
                        return False, None
                    guard_flags |= ST_GUARD_FILTER
                    stack.append((T_FILTER_STREAM, (fn_item, seq_item)))
                elif callee_nm == "len" and argc == 1:
                    at, av = call_args[0]
                    guard_flags |= ST_GUARD_LEN
                    if standalone and at in _PRIVATE_TEXT:
                        length = av[2] if at == T_TEXT_REPEAT else text_width(av)
                        if length is None:
                            return False, None
                        stack.append((T_I64, length))
                        continue
                    if at == T_LISTCOMP_STREAM:
                        cnt_s = alloc_slot(1)
                        zero_s = get_const_slot(T_I64, 0)
                        one_s = get_const_slot(T_I64, 1)
                        if cnt_s is None or zero_s is None or one_s is None:
                            return False, None
                        emit(ST_MOV, sa=zero_s, sd=cnt_s)

                        def _on_len_elem(yt, yv):
                            emit(ST_IADD, sa=cnt_s, sb=one_s, sd=cnt_s)
                            return True

                        if not emit_iterable_reduce((at, av), _on_len_elem):
                            return False, None
                        stack.append((T_I64, cnt_s))
                    elif standalone and at == T_ROW_VIEW:
                        stack.append((T_I64, av[2]))
                    elif standalone and at == T_ROWS:
                        one = get_const_slot(T_I64, 1)
                        dst = alloc_slot(1)
                        if one is None or dst is None:
                            return False, None
                        emit(ST_ISUB, sa=av + 1, sb=one, sd=dst)
                        stack.append((T_I64, dst))
                    elif standalone and at == T_RECORDS:
                        dst = get_temp_slot(("ln", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        emit(ST_MOV, sa=av[2][0][1] + 1, sd=dst)
                        stack.append((T_I64, dst))
                    elif at in _ALL_ARRS or at in (T_KEY_ARR, T_EMPTY_LOCAL, T_I64_ROWS, T_OBJ_LIST, T_PYOBJ_LIST, T_REF_SEQ, T_VSTR, T_VBYTES):
                        dst = get_temp_slot(("ln", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        emit(ST_MOV, sa=av + 1, sd=dst)
                        stack.append((T_I64, dst))
                    elif at in (T_STR, T_INT_SET):
                        dst = get_temp_slot(("ln", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        emit(ST_MOV, sa=av + 2, sd=dst)
                        stack.append((T_I64, dst))
                    elif at in (T_VDICT, T_VSET):
                        dst = get_temp_slot(("vln", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        emit(ST_CALL_HELPER, sa=av, sd=dst, imm=ST_HELPER_VDICT_LEN)
                        stack.append((T_I64, dst))
                    elif at == T_PY_SET:
                        dst = get_temp_slot(("ln", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        emit(ST_CALL_HELPER, sa=av, sd=dst, imm=ST_HELPER_SET_LEN)
                        stack.append((T_I64, dst))
                    elif at in (T_PY_LIST, T_PY_DICT):
                        dst = get_temp_slot(("ln", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        emit(ST_PYOBJ_LEN16, sa=av, sd=dst)
                        stack.append((T_I64, dst))
                    else:
                        return False, None
                elif callee_nm == "isinstance" and argc == 2:
                    xt, xv = call_args[0]
                    ct, cv = call_args[1]
                    if xt != T_PYOBJ or ct not in (T_EXACT_TYPE, T_EXACT_TYPE_SLOT):
                        return False, None
                    obs_buf[1] = 0
                    cls_slot = cv if ct == T_EXACT_TYPE_SLOT else get_const_slot(T_I64, id(cv))
                    dst = get_temp_slot(("ii", depth, len(stack)), stack)
                    if cls_slot is None or dst is None:
                        return False, None
                    guard_flags |= ST_GUARD_ISINSTANCE
                    emit(ST_ISINSTANCE_EXACT, sa=xv, sb=cls_slot, sd=dst)
                    stack.append((T_BOOL, dst))
                elif callee_nm == "ord" and argc == 1:
                    at, av = call_args[0]
                    if standalone and at == T_CONST_VSTR and len(av) == 1:
                        av = get_const_slot(T_I64, ord(av))
                        if av is None:
                            return False, None
                    elif at != T_CHAR:
                        return False, None
                    if not standalone:
                        guard_flags |= ST_GUARD_ORD
                    stack.append((T_I64, av))
                elif callee_nm == "abs" and argc == 1:
                    at, av = call_args[0]
                    dst = get_temp_slot(("a", depth, len(stack)), stack)
                    if dst is None:
                        return False, None
                    guard_flags |= ST_GUARD_ABS
                    if at == T_I64:
                        emit(ST_IABS, sa=av, sd=dst)
                        stack.append((T_I64, dst))
                    elif at == T_F64:
                        emit(ST_FABS, sa=av, sd=dst)
                        stack.append((T_F64, dst))
                    elif at == T_COMPLEX:
                        emit(ST_CALL_HELPER, sa=av[0], sb=av[1], sd=dst, imm=ST_HELPER_COMPLEX_ABS)
                        stack.append((T_F64, dst))
                    else:
                        return False, None
                elif callee_nm == "fabs" and argc == 1:
                    at, av = call_args[0]
                    if at not in (T_I64, T_F64):
                        return False, None
                    dst = get_temp_slot(("fa", depth, len(stack)), stack)
                    if dst is None:
                        return False, None
                    if at == T_I64:
                        conv = get_temp_slot(("fac", depth, len(stack)), stack)
                        if conv is None:
                            return False, None
                        emit(ST_I64_TO_F64, sa=av, sd=conv)
                        av = conv
                    emit(ST_FABS, sa=av, sd=dst)
                    stack.append((T_F64, dst))
                elif callee_nm == "isqrt" and argc == 1:
                    at, av = call_args[0]
                    if at != T_I64:
                        return False, None
                    dst = get_temp_slot(("iq", depth, len(stack)), stack)
                    if dst is None:
                        return False, None
                    emit(ST_ISQRT, sa=av, sd=dst)
                    stack.append((T_I64, dst))
                elif callee_nm == "sqrt" and argc == 1:
                    at, av = call_args[0]
                    if at not in (T_I64, T_F64):
                        return False, None
                    dst = get_temp_slot(("q", depth, len(stack)), stack)
                    if dst is None:
                        return False, None
                    if at == T_I64:
                        conv = get_temp_slot(("qc", depth, len(stack)), stack)
                        if conv is None:
                            return False, None
                        emit(ST_I64_TO_F64, sa=av, sd=conv)
                        av = conv
                    emit(ST_FSQRT, sa=av, sd=dst)
                    stack.append((T_F64, dst))
                elif callee_nm == "int" and argc == 1:
                    at, av = call_args[0]
                    if at in (T_I64, T_BOOL):
                        stack.append((T_I64, av))
                    elif at in (T_VSTR, T_VBYTES, T_STR, T_PYOBJ):
                        dst = get_temp_slot(("pi", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        is_b = (at == T_VBYTES) or (
                            at == T_PYOBJ and any(_op == "LOAD_CONST" and type(_av) is bytes for _, _op, _, _av in c_ops)
                        )
                        if at in (T_VSTR, T_VBYTES):
                            vs = av
                        elif at == T_STR:
                            vs = alloc_slot(2)
                            if vs is None:
                                return False, None
                            emit(ST_MOV, sa=av, sd=vs)
                            emit(ST_MOV, sa=av + 2, sd=vs + 1)
                        else:
                            vs = alloc_slot(2)
                            if vs is None:
                                return False, None
                            emit(ST_CALL_HELPER, sa=av, sd=vs,
                                 imm=ST_HELPER_VSTR_FROM_BYTES if is_b else ST_HELPER_VSTR_FROM_STR)
                        emit(ST_CALL_HELPER, sa=vs, sd=dst,
                             imm=ST_HELPER_VSTR_PARSE_INT_BYTES if is_b else ST_HELPER_VSTR_PARSE_INT_STR)
                        stack.append((T_I64, dst))
                    else:
                        return False, None
                elif callee_nm == "float" and argc == 1:
                    at, av = call_args[0]
                    if at == T_F64:
                        stack.append((T_F64, av))
                    elif at in (T_I64, T_BOOL):
                        dst = get_temp_slot(("pf", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        emit(ST_I64_TO_F64, sa=av, sd=dst)
                        stack.append((T_F64, dst))
                    elif at in (T_VSTR, T_VBYTES, T_STR, T_PYOBJ):
                        dst = get_temp_slot(("pf", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        is_b = (at == T_VBYTES) or (
                            at == T_PYOBJ and any(_op == "LOAD_CONST" and type(_av) is bytes for _, _op, _, _av in c_ops)
                        )
                        if at in (T_VSTR, T_VBYTES):
                            vs = av
                        elif at == T_STR:
                            vs = alloc_slot(2)
                            if vs is None:
                                return False, None
                            emit(ST_MOV, sa=av, sd=vs)
                            emit(ST_MOV, sa=av + 2, sd=vs + 1)
                        else:
                            vs = alloc_slot(2)
                            if vs is None:
                                return False, None
                            emit(ST_CALL_HELPER, sa=av, sd=vs,
                                 imm=ST_HELPER_VSTR_FROM_BYTES if is_b else ST_HELPER_VSTR_FROM_STR)
                        emit(ST_CALL_HELPER, sa=vs, sd=dst,
                             imm=ST_HELPER_VSTR_PARSE_FLOAT_BYTES if is_b else ST_HELPER_VSTR_PARSE_FLOAT_STR)
                        stack.append((T_F64, dst))
                    else:
                        return False, None
                elif callee_nm in ("floor", "ceil", "trunc") and argc == 1:
                    at, av = call_args[0]
                    if at == T_I64:
                        stack.append((T_I64, av))
                    elif at == T_F64:
                        dst = get_temp_slot(("mf", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        hid = (ST_HELPER_MATH_FLOOR if callee_nm == "floor"
                               else ST_HELPER_MATH_CEIL if callee_nm == "ceil"
                               else ST_HELPER_MATH_TRUNC)
                        emit(ST_CALL_HELPER, sa=av, sd=dst, imm=hid)
                        stack.append((T_I64, dst))
                    else:
                        return False, None
                elif callee_nm == "atan2" and argc == 2:
                    (yt, yv), (xt, xv) = call_args
                    if yt not in (T_I64, T_F64) or xt not in (T_I64, T_F64):
                        return False, None
                    if yt == T_I64:
                        cy = get_temp_slot(("ay", depth, len(stack)), stack)
                        if cy is None:
                            return False, None
                        emit(ST_I64_TO_F64, sa=yv, sd=cy)
                        yv = cy
                    if xt == T_I64:
                        cx = get_temp_slot(("ax", depth, len(stack)), stack + [(T_F64, yv)])
                        if cx is None:
                            return False, None
                        emit(ST_I64_TO_F64, sa=xv, sd=cx)
                        xv = cx
                    dst = get_temp_slot(("at2", depth, len(stack)), stack)
                    if dst is None:
                        return False, None
                    emit(ST_CALL_HELPER, sa=yv, sb=xv, sd=dst, imm=ST_HELPER_MATH_ATAN2)
                    stack.append((T_F64, dst))
                elif callee_nm in _MATH_1_IDS and argc == 1:
                    at, av = call_args[0]
                    if at not in (T_I64, T_F64):
                        return False, None
                    dst = get_temp_slot(("m", depth, len(stack)), stack)
                    if dst is None:
                        return False, None
                    if at == T_I64:
                        conv = get_temp_slot(("mc", depth, len(stack)), stack)
                        if conv is None:
                            return False, None
                        emit(ST_I64_TO_F64, sa=av, sd=conv)
                        av = conv
                    emit(ST_CALL_F64_1, sa=av, sd=dst, imm=_MATH_1_IDS[callee_nm][0])
                    stack.append((T_F64, dst))
                else:
                    return False, None

            elif op == "GET_ITER":
                if not stack:
                    return False, None
                it_t, it_v = stack.pop()
                if it_t in (T_RANGE, T_RANGE_STEP) or it_t in _STREAM_TYPES:
                    stack.append((it_t, it_v))
                elif standalone and it_t in _PRIVATE_TEXT:
                    text = it_v[0] if it_t == T_TEXT_REPEAT else it_v
                    base = text_column(text)
                    cursor = alloc_slot(2)
                    times = it_v[1] if it_t == T_TEXT_REPEAT else get_const_slot(T_I64, 1)
                    zero = get_const_slot(T_I64, 0)
                    if None in (base, cursor, times, zero):
                        return False, None
                    emit(ST_MOV, sa=base + 1, sd=cursor)
                    emit(ST_MOV, sa=zero, sd=cursor + 1)
                    stack.append((T_TEXT_ITER, (base, cursor, times, zero)))
                elif it_t == T_STR:
                    zero_s = get_const_slot(T_I64, 0)
                    if zero_s is None:
                        return False, None
                    emit(ST_MOV, sa=zero_s, sd=it_v + 1)
                    stack.append((T_STR_ITER, it_v))
                elif it_t in _ALL_ARRS or it_t in (T_PYOBJ_LIST, T_KEY_ARR, T_REF_SEQ):
                    cur_s = iter_alloc.get(idx)
                    if cur_s is None:
                        cur_s = alloc_slot(1)
                        if cur_s is None:
                            return False, None
                        iter_alloc[idx] = cur_s
                    zero_s = get_const_slot(T_I64, 0)
                    if zero_s is None:
                        return False, None
                    emit(ST_MOV, sa=zero_s, sd=cur_s)
                    if it_t == T_PYOBJ_LIST:
                        stack.append((T_PYOBJ_ITER, (it_v, cur_s)))
                    else:
                        stack.append((T_SEQ_ITER, (it_t, it_v, cur_s)))
                elif it_t == T_SEQ_SLICE:
                    arr_t, arr_s, lo_s, hi_s = it_v
                    cur_s = iter_alloc.get(idx)
                    if cur_s is None:
                        cur_s = alloc_slot(1)
                        if cur_s is None:
                            return False, None
                        iter_alloc[idx] = cur_s
                    emit(ST_MOV, sa=lo_s, sd=cur_s)
                    stack.append((T_SEQ_SLICE_ITER, (arr_t, arr_s, cur_s, hi_s)))
                elif it_t == T_VSTR_SPLIT_STREAM:
                    is_b, src_v, sep_s = it_v
                    state_s = iter_alloc.get(idx)
                    if state_s is None:
                        state_s = alloc_slot(3)
                        if state_s is None:
                            return False, None
                        iter_alloc[idx] = state_s
                    zero_s = get_const_slot(T_I64, 0)
                    if zero_s is None:
                        return False, None
                    emit(ST_MOV, sa=src_v, sd=state_s)
                    emit(ST_MOV, sa=src_v + 1, sd=state_s + 1)
                    emit(ST_MOV, sa=zero_s, sd=state_s + 2)
                    stack.append((T_VSTR_SPLIT_ITER, (is_b, state_s, sep_s)))
                elif it_t == T_VSET:
                    # The dense key array has insertion order. Retry with a
                    # real Python set if the local analysis missed an iterator.
                    return False, None
                elif it_t == T_VDICT:
                    if standalone and dict_key_type.setdefault(it_v, T_I64) != T_I64:
                        return False, None
                    state_s = iter_alloc.get(idx)
                    if state_s is None:
                        state_s = alloc_slot(4)
                        if state_s is None:
                            return False, None
                        iter_alloc[idx] = state_s
                    emit(ST_CALL_HELPER, sa=it_v, sd=state_s, imm=ST_HELPER_VDICT_ITER_INIT)
                    stack.append((T_VDICT_ITER, ("keys", state_s, T_I64)))
                elif it_t == T_VDICT_VIEW:
                    d_slot, vkind = it_v
                    if standalone and vkind != "values" and dict_key_type.setdefault(d_slot, T_I64) != T_I64:
                        return False, None
                    state_s = iter_alloc.get(idx)
                    if state_s is None:
                        state_s = alloc_slot(4)
                        if state_s is None:
                            return False, None
                        iter_alloc[idx] = state_s
                    emit(ST_CALL_HELPER, sa=d_slot, sd=state_s, imm=ST_HELPER_VDICT_ITER_INIT)
                    dvt = T_I64 if vkind == "keys" else dict_val_type.setdefault(d_slot, T_I64)
                    stack.append((T_VDICT_ITER, (vkind, state_s, dvt)))
                elif it_t == T_PY_DICT:
                    state_s = iter_alloc.get(idx)
                    if state_s is None:
                        state_s = alloc_slot(4)
                        if state_s is None:
                            return False, None
                        iter_alloc[idx] = state_s
                    emit(ST_CALL_HELPER, sa=it_v, sd=state_s, imm=ST_HELPER_DICT_ITER_INIT)
                    stack.append((T_DICT_ITER, ("keys", state_s, T_I64)))
                elif it_t == T_DICT_VIEW:
                    d_slot, vkind = it_v
                    if standalone and vkind != "values" and dict_key_type.setdefault(d_slot, T_I64) != T_I64:
                        return False, None
                    state_s = iter_alloc.get(idx)
                    if state_s is None:
                        state_s = alloc_slot(4)
                        if state_s is None:
                            return False, None
                        iter_alloc[idx] = state_s
                    emit(ST_CALL_HELPER, sa=d_slot, sd=state_s, imm=ST_HELPER_DICT_ITER_INIT)
                    dvt = dict_val_type.get(d_slot, T_F64 if has_float_ctx_outer else T_I64)
                    stack.append((T_DICT_ITER, (vkind, state_s, dvt)))
                elif it_t == T_PY_SET:
                    state_s = iter_alloc.get(idx)
                    if state_s is None:
                        state_s = alloc_slot(4)
                        if state_s is None:
                            return False, None
                        iter_alloc[idx] = state_s
                    emit(ST_CALL_HELPER, sa=it_v, sd=state_s, imm=ST_HELPER_SET_ITER_INIT)
                    stack.append((T_SET_ITER, state_s))
                elif it_t in (T_OBJ_LIST, T_RECORDS):
                    cur_s = iter_alloc.get(idx)
                    if cur_s is None:
                        cur_s = alloc_slot(1)
                        if cur_s is None:
                            return False, None
                        iter_alloc[idx] = cur_s
                    zero_s = get_const_slot(T_I64, 0)
                    if zero_s is None:
                        return False, None
                    emit(ST_MOV, sa=zero_s, sd=cur_s)
                    stack.append((T_RECORD_ITER if it_t == T_RECORDS else T_OBJ_ITER, (it_v, cur_s)))
                else:
                    return False, None

            elif op == "FOR_ITER":
                if not stack:
                    return False, None
                target_idx = c_off_to_idx.get(argval)
                if target_idx is None or target_idx <= idx or target_idx > idx_end:
                    return False, None
                it_t, it_v = stack[-1]

                # PEP 709 non-escaping list comprehension deforestation:
                # `[expr for x in src [if cond]]` -> virtual T_LISTCOMP_STREAM!
                if (len(stack) >= 2 and stack[-2][0] == T_LISTCOMP_BUILD
                        and (standalone or not has_heap_writes)
                        and it_t in ((T_RANGE, T_STR_ITER, T_SEQ_ITER, T_OBJ_ITER) + _STREAM_TYPES)):
                    has_append = False
                    lc_ok = True
                    for sub_i in range(idx + 1, target_idx):
                        _, sop, _, sav = c_ops[sub_i]
                        if sop == "LIST_APPEND":
                            if sav != 2:
                                lc_ok = False
                                break
                            has_append = True
                        elif sop == "RETURN_VALUE":
                            lc_ok = False
                            break
                        elif sop in ("JUMP_FORWARD", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT",
                                     "POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE"):
                            dst_i = c_off_to_idx.get(sav)
                            if dst_i is None or dst_i < idx or dst_i >= target_idx:
                                lc_ok = False
                                break
                    if has_append and lc_ok:
                        if (not pack_records and any(sop == "LOAD_GLOBAL" and type(fn_globals.get(sav)) is type
                                for _, sop, _, sav in c_ops[idx + 1:target_idx])
                                and not _straight_line_consumer(c_ops, target_idx)):
                            return False, None
                        src_iter = stack.pop()
                        stack.pop()  # T_LISTCOMP_BUILD
                        producer = _ListComprehension(src_iter, c_ops, c_off_to_idx, idx, target_idx,
                                                      c_local_slot, c_local_type, freevars)
                        if standalone and not depth and _private_stream_consumer(producer):
                            deferred_lists.append(producer)
                            lc_stream = (T_LISTCOMP_STREAM, producer)
                        elif standalone or (pack_records and not depth and idx in pack_records):
                            if standalone and depth:
                                return False, None
                            if it_t != T_RANGE and not (standalone and it_t == T_SEQ_ITER):
                                return False, None
                            lc_stream = pack_comprehension(producer)
                            if lc_stream is None:
                                return False, None
                        else:
                            # A deferred producer must keep the original values.
                            for _, sop, _, sav in c_ops[idx + 1:target_idx]:
                                if sop == "LOAD_FAST" and sav in c_local_slot:
                                    frozen_lc_vars.add(sav)
                            deferred_lists.append(producer)
                            lc_stream = (T_LISTCOMP_STREAM, producer)
                        # At L5 (`END_FOR; POP_ITER`), stack expects [..., listcomp_val, dummy_iter]
                        if not record_target_stack(target_idx, tuple(stack) + (lc_stream, (T_NONE, -1))):
                            return False, None
                        stack = None
                        continue

                if it_t in _STREAM_TYPES:
                    # Unified recursive stream deforestation (genexpr, listcomp, zip, enumerate, map, filter):
                    # Inline the consumer loop body directly at the producer's yield point!
                    if not record_target_stack(target_idx, tuple(stack)):
                        return False, None
                    saved_stack = tuple(stack)
                    pre_locals = set(c_local_slot.keys())

                    def _outer_brk(ir_idx, dst_op, dst_stk):
                        if idx_start <= dst_op < idx_end:
                            if not record_target_stack(dst_op, dst_stk):
                                return False
                            pending_jumps.append((ir_idx, dst_op))
                            return True
                        if outer_jump_cb is not None and dst_op >= idx_end:
                            return outer_jump_cb(ir_idx, dst_op, dst_stk)
                        return False

                    def _on_for_yield(yt, yv):
                        ok_sub, _ = compile_body(
                            c_ops, c_off_to_idx, c_local_slot, c_local_type,
                            depth=depth + 1, fb_dict=None, record_be=False,
                            inline_ret_slot=inline_ret_slot,
                            yield_cb=yield_cb, freevars=freevars,
                            idx_start=idx + 1, idx_end=target_idx,
                            init_stack=saved_stack + ((yt, yv),),
                            continue_op=idx, outer_jump_cb=_outer_brk,
                            is_genexpr=is_genexpr,
                        )
                        return ok_sub

                    if not emit_iterable_reduce((it_t, it_v), _on_for_yield):
                        return False, None
                    # Drop newly-introduced loop-body locals so post-loop reads can't see uninit slots on 0-iter.
                    for new_nm in list(c_local_slot.keys()):
                        if new_nm not in pre_locals:
                            del c_local_slot[new_nm]
                            del c_local_type[new_nm]
                    stack = None
                    continue

                if not record_target_stack(target_idx, tuple(stack)):
                    return False, None
                if has_caller_mut and depth == 0:
                    if it_t not in (T_RANGE, T_RANGE_STEP, T_PYOBJ_ITER):
                        return False, None
                    dp_hdr = add_deopt(resume_pc(idx), c_local_slot, c_local_type, stack)
                    if dp_hdr is None:
                        return False, None
                    loop_hdr_osr[idx] = dp_hdr
                    emit(ST_SET_OSR_ID, imm=dp_hdr)
                    # Back-edges land after this entry checkpoint and install their own richer one.
                    op_to_ir_start[idx] = len(body_ir)
                    need_osr_after_store = True
                item_s = for_item_slot.get(idx)
                if item_s is None:
                    item_s = alloc_slot(1)
                    if item_s is None:
                        return False, None
                    for_item_slot[idx] = item_s
                if it_t == T_RECORD_ITER:
                    (cls, fields, arrays), cur_s = it_v
                    record_loop_locals[cur_s] = set(c_local_slot)
                    emit(ST_RANGE_NEXT, sa=cur_s, sb=arrays[0][1] + 1, sd=item_s, target_op=target_idx)
                    if standalone:
                        stack.append(record_view(it_v[0], item_s))
                        continue
                    values = []
                    for typ, base in arrays:
                        value = alloc_slot()
                        if value is None:
                            return False, None
                        emit(ST_ARR_LOAD, sa=base, sb=item_s, sd=value)
                        values.append((typ, value))
                    stack.append((T_VOBJ, (cls, fields, tuple(values))))
                elif it_t == T_RANGE:
                    s_cur, s_stop, _ = it_v
                    if fb_dict is not None:
                        fb_dict[off] = "FOR_ITER_RANGE"
                    emit(ST_RANGE_NEXT, sa=s_cur, sb=s_stop, sd=item_s, target_op=target_idx)
                    stack.append((T_I64, item_s))
                elif it_t == T_RANGE_STEP:
                    s_cs, s_step = it_v
                    if fb_dict is not None:
                        fb_dict[off] = "FOR_ITER_RANGE"
                    emit(ST_RANGE_STEP_NEXT, sa=s_cs, sb=s_step, sd=item_s, target_op=target_idx)
                    stack.append((T_I64, item_s))
                elif it_t == T_TEXT_ITER:
                    base, cursor, times, zero = it_v
                    more = emit(ST_BR_ILT, sa=cursor, sb=base + 1)
                    emit(ST_RANGE_NEXT, sa=cursor + 1, sb=times, sd=item_s, target_op=target_idx)
                    emit(ST_MOV, sa=zero, sd=cursor)
                    body_ir[more][5] = len(body_ir)
                    emit(ST_SEQ_NEXT, sa=base, sb=cursor, sd=item_s, target_op=target_idx)
                    stack.append((T_CHAR, item_s))
                elif it_t == T_STR_ITER:
                    emit(ST_STR_NEXT, sa=it_v, sb=it_v + 2, sd=item_s, target_op=target_idx)
                    stack.append((T_CHAR, item_s))
                elif it_t == T_SEQ_ITER:
                    arr_t, arr_s, cur_s = it_v
                    emit(ST_SEQ_NEXT, sa=arr_s, sb=cur_s, sd=item_s, target_op=target_idx)
                    stack.append((element_kind(arr_t), item_s))
                elif it_t == T_PYOBJ_ITER:
                    arr_s, cur_s = it_v
                    if fb_dict is not None:
                        fb_dict[off] = "FOR_ITER_LIST"
                    emit(ST_SEQ_NEXT, sa=arr_s, sb=cur_s, sd=item_s, target_op=target_idx)
                    stack.append((T_PYOBJ, item_s))
                elif it_t == T_SEQ_SLICE_ITER:
                    arr_t, arr_s, cur_s, hi_s = it_v
                    idx_s = for_idx_slot.get(idx)
                    if idx_s is None:
                        idx_s = alloc_slot(1)
                        if idx_s is None:
                            return False, None
                        for_idx_slot[idx] = idx_s
                    emit(ST_RANGE_NEXT, sa=cur_s, sb=hi_s, sd=idx_s, target_op=target_idx)
                    emit(ST_ARR_LOAD, sa=arr_s, sb=idx_s, sd=item_s)
                    stack.append((element_kind(arr_t), item_s))
                elif it_t == T_VSTR_SPLIT_ITER:
                    is_b, state_s, sep_s = it_v
                    tok_s = for_idx_slot.get(idx)
                    if tok_s is None:
                        tok_s = alloc_slot(2)
                        if tok_s is None:
                            return False, None
                        for_idx_slot[idx] = tok_s
                    zero_s = get_const_slot(T_I64, 0)
                    if zero_s is None:
                        return False, None
                    hid = (ST_HELPER_VSTR_SPLIT_NEXT if sep_s is not None
                           else (ST_HELPER_VSTR_WS_SPLIT_BYTES if is_b else ST_HELPER_VSTR_WS_SPLIT_STR))
                    emit(ST_CALL_HELPER, sa=state_s, sb=(sep_s if sep_s is not None else 0), sd=tok_s, imm=hid)
                    emit(ST_BR_ILT, sa=tok_s + 1, sb=zero_s, target_op=target_idx)
                    stack.append((T_VBYTES if is_b else T_VSTR, tok_s))
                elif it_t == T_VDICT_ITER:
                    vkind, state_s, dvt = it_v
                    zero_s = get_const_slot(T_I64, 0)
                    if zero_s is None:
                        return False, None
                    if vkind == "keys":
                        emit(ST_CALL_HELPER, sa=state_s, sd=item_s, imm=ST_HELPER_VDICT_NEXT_KEY)
                        emit(ST_BR_INE, sa=state_s + 3, sb=zero_s, target_op=target_idx)
                        stack.append((T_I64, item_s))
                    elif vkind == "values":
                        emit(ST_CALL_HELPER, sa=state_s, sd=item_s, imm=ST_HELPER_VDICT_NEXT_VAL)
                        emit(ST_BR_INE, sa=state_s + 3, sb=zero_s, target_op=target_idx)
                        stack.append((dvt, item_s))
                    else:
                        val_s = for_idx_slot.get(idx)
                        if val_s is None:
                            val_s = alloc_slot(1)
                            if val_s is None:
                                return False, None
                            for_idx_slot[idx] = val_s
                        emit(ST_CALL_HELPER, sa=state_s, sb=val_s, sd=item_s, imm=ST_HELPER_VDICT_NEXT_ITEM)
                        emit(ST_BR_INE, sa=state_s + 3, sb=zero_s, target_op=target_idx)
                        if dvt == T_F64:
                            stack.append((T_VTUP, ((T_I64, item_s), (T_F64, val_s))))
                        else:
                            stack.append((T_I64_PAIR, (item_s, val_s)))
                elif it_t == T_DICT_ITER:
                    vkind, state_s, dvt = it_v
                    zero_s = get_const_slot(T_I64, 0)
                    if zero_s is None:
                        return False, None
                    if vkind == "keys":
                        emit(ST_CALL_HELPER, sa=state_s, sd=item_s, imm=ST_HELPER_DICT_NEXT_KEY_I64)
                        emit(ST_BR_INE, sa=state_s + 3, sb=zero_s, target_op=target_idx)
                        stack.append((T_I64, item_s))
                    elif vkind == "values":
                        hid = ST_HELPER_DICT_NEXT_VAL_F64 if dvt == T_F64 else ST_HELPER_DICT_NEXT_VAL_I64
                        emit(ST_CALL_HELPER, sa=state_s, sd=item_s, imm=hid)
                        emit(ST_BR_INE, sa=state_s + 3, sb=zero_s, target_op=target_idx)
                        stack.append((dvt, item_s))
                    else:
                        val_s = for_idx_slot.get(idx)
                        if val_s is None:
                            val_s = alloc_slot(1)
                            if val_s is None:
                                return False, None
                            for_idx_slot[idx] = val_s
                        hid = ST_HELPER_DICT_NEXT_ITEM_F64 if dvt == T_F64 else ST_HELPER_DICT_NEXT_ITEM_I64
                        emit(ST_CALL_HELPER, sa=state_s, sb=val_s, sd=item_s, imm=hid)
                        emit(ST_BR_INE, sa=state_s + 3, sb=zero_s, target_op=target_idx)
                        if dvt == T_F64:
                            stack.append((T_VTUP, ((T_I64, item_s), (T_F64, val_s))))
                        else:
                            stack.append((T_I64_PAIR, (item_s, val_s)))
                elif it_t == T_SET_ITER:
                    zero_s = get_const_slot(T_I64, 0)
                    if zero_s is None:
                        return False, None
                    emit(ST_CALL_HELPER, sa=it_v, sd=item_s, imm=ST_HELPER_SET_NEXT_I64)
                    emit(ST_BR_INE, sa=it_v + 3, sb=zero_s, target_op=target_idx)
                    stack.append((T_I64, item_s))
                elif it_t == T_OBJ_ITER:
                    list_s, cur_s = it_v
                    idx_s = for_idx_slot.get(idx)
                    if idx_s is None:
                        idx_s = alloc_slot(1)
                        if idx_s is None:
                            return False, None
                        for_idx_slot[idx] = idx_s
                    emit(ST_RANGE_NEXT, sa=cur_s, sb=list_s + 1, sd=idx_s, target_op=target_idx)
                    emit(ST_OBJ_ELEM, sa=list_s, sb=idx_s, sd=item_s, imm=len(field_names) * 8)
                    stack.append((T_OBJ_PTR, item_s))
                else:
                    return False, None

            elif op == "POP_ITER":
                if not stack or stack[-1][0] not in ((T_RANGE, T_RANGE_STEP, T_TEXT_ITER, T_STR_ITER, T_SEQ_ITER, T_SEQ_SLICE_ITER, T_VSTR_SPLIT_ITER, T_DICT_ITER, T_VDICT_ITER, T_SET_ITER, T_PYOBJ_ITER, T_OBJ_ITER, T_RECORD_ITER, T_NONE) + _STREAM_TYPES):
                    return False, None
                kind, state = stack.pop()
                if kind == T_RECORD_ITER:
                    # A new loop variable has no value on an empty traversal.
                    # Allow a later loop to bind the same name independently.
                    for name in c_local_slot.keys() - record_loop_locals[state[1]]:
                        del c_local_slot[name]
                        del c_local_type[name]
                if has_caller_mut and depth == 0 and idx + 1 < idx_end:
                    dp_post = add_deopt(resume_pc(idx + 1), c_local_slot, c_local_type, stack)
                    if dp_post is None:
                        return False, None
                    emit(ST_SET_OSR_ID, imm=dp_post)

            elif op == "YIELD_VALUE":
                if yield_cb is None or not stack:
                    return False, None
                yt, yv = stack.pop()
                if not yield_cb(yt, yv):
                    return False, None
                # CPython 3.14 always follows YIELD_VALUE with RESUME 5; POP_TOP.
                stack.append((T_NONE, -1))

            elif standalone and op in ("FORMAT_SIMPLE", "FORMAT_WITH_SPEC"):
                precision = 0
                if op == "FORMAT_WITH_SPEC":
                    if len(stack) < 2 or stack[-1][0] != T_CONST_VSTR or stack[-2][0] != T_F64:
                        return False, None
                    spec = stack.pop()[1]
                    if (not 3 <= len(spec) <= 4 or spec[0] != "." or spec[-1] != "f"
                            or not spec[1:-1].isdecimal() or int(spec[1:-1]) > 17):
                        return False, None
                    precision = int(spec[1:-1]) + 1
                if not stack or stack[-1][0] not in (T_I64, T_F64, T_BOOL):
                    return False, None
                kind, src = stack.pop()
                # Snapshot now. Subsequent fields can reuse temporaries or
                # call an inlined method which changes the source value.
                slot = alloc_slot(1)
                if slot is None:
                    return False, None
                emit(ST_MOV, sa=src, sd=slot)
                stack.append((T_PRINT_PARTS, ((kind, slot, precision),)))

            elif standalone and op == "BUILD_STRING":
                if not 1 <= argval <= len(stack):
                    return False, None
                parts = []
                for kind, value in stack[-argval:]:
                    if kind == T_CONST_VSTR:
                        parts.append(value)
                    elif kind == T_PRINT_PARTS:
                        parts.extend(value)
                    else:
                        return False, None
                del stack[-argval:]
                stack.append((T_PRINT_PARTS, tuple(parts)))

            elif op == "RETURN_VALUE":
                if not stack:
                    return False, None
                rt, rv = stack.pop()
                if is_genexpr:
                    if rt != T_NONE:
                        return False, None
                    if idx < idx_end - 1:
                        j_idx = len(body_ir)
                        body_ir.append([ST_JMP, 0, 0, 0, 0, -1])
                        inline_ret_jumps.append(j_idx)
                elif inline_ret_slot == "PREDICATE":
                    if rt not in (T_CMP, T_BOOL, T_I64, T_F64) or inline_ret_type is not None or idx < idx_end - 1:
                        return False, None
                    inline_ret_type = (rt, rv)
                elif inline_ret_slot is not None:
                    if standalone and (rt == T_ROWS or (rt == T_VTUP and all(t == T_ROWS for t, _ in rv))):
                        if inline_ret_type is not None or idx != idx_end - 1:
                            return False, None
                        inline_ret_type = rt, rv
                    elif standalone and rt in (T_VTUP, T_I64_PAIR):
                        # Different return paths must agree on the shape and
                        # write into the same fresh slots before the join.
                        fields = rv if rt == T_VTUP else tuple((T_I64, v) for v in rv)
                        kinds = tuple(t for t, _ in fields)
                        if any(t not in (T_I64, T_F64, T_BOOL) for t in kinds):
                            return False, None
                        if inline_ret_type is None:
                            base = alloc_slot(len(fields))
                            if base is None:
                                return False, None
                            inline_ret_type = T_VTUP, tuple((t, base + i) for i, t in enumerate(kinds))
                        if (inline_ret_type[0] != T_VTUP
                                or tuple(t for t, _ in inline_ret_type[1]) != kinds):
                            return False, None
                        for (_, src), (_, dst) in zip(fields, inline_ret_type[1]):
                            emit(ST_MOV, sa=src, sd=dst)
                        if idx < idx_end - 1:
                            inline_ret_jumps.append(emit(ST_JMP))
                    elif rt in (T_VTUP, T_I64_PAIR, T_COMPLEX, T_VOBJ) or (standalone and rt == T_RECORDS):
                        if inline_ret_type is not None or idx < idx_end - 1:
                            return False, None
                        inline_ret_type = (rt, rv)
                    elif rt in (T_I64, T_F64, T_BOOL):
                        if inline_ret_type is None:
                            inline_ret_type = rt
                        elif inline_ret_type != rt:
                            return False, None
                        if rv != inline_ret_slot:
                            emit(ST_MOV, sa=rv, sd=inline_ret_slot)
                        if idx < idx_end - 1:
                            j_idx = len(body_ir)
                            body_ir.append([ST_JMP, 0, 0, 0, 0, -1])
                            inline_ret_jumps.append(j_idx)
                    elif rt == T_NONE:
                        if inline_ret_type is None:
                            inline_ret_type = T_NONE
                        elif inline_ret_type != T_NONE:
                            return False, None
                        if idx < idx_end - 1:
                            j_idx = len(body_ir)
                            body_ir.append([ST_JMP, 0, 0, 0, 0, -1])
                            inline_ret_jumps.append(j_idx)
                    else:
                        return False, None
                else:
                    py = (original_scalar(rv) if rt in (T_I64, T_F64) and idx
                          and c_ops[idx - 1][1] == "LOAD_FAST"
                          and init_arg_slots.get(c_ops[idx - 1][3]) == rv else None)
                    if py is not None and c_ops[idx - 1][3] == arg_names[py]:
                        arg_index = next(i for i, (_, _, s) in enumerate(arg_specs) if s == rv)
                        emit(ST_RET_ARG, sa=rv, imm=arg_index)
                    elif rt == T_I64:
                        emit(ST_RET_I64, sa=rv)
                    elif rt == T_F64:
                        emit(ST_RET_F64, sa=rv)
                    elif standalone and rt == T_PRINT_PARTS:
                        # RET_NONE leaves the complete slot vector in place.
                        # The launcher validates the typed output before print.
                        emit(ST_RET_NONE, imm=rv)
                    elif standalone and rt in (T_VTUP, T_I64_PAIR):
                        fields = rv if rt == T_VTUP else tuple((T_I64, v) for v in rv)
                        parts = ["("]
                        for kind, slot in fields:
                            if kind not in (T_I64, T_F64, T_BOOL):
                                return False, None
                            if len(parts) > 1:
                                parts.append(", ")
                            parts.append((kind, slot, 0))
                        parts.append(",)" if len(fields) == 1 else ")")
                        emit(ST_RET_NONE, imm=tuple(parts))
                    elif standalone and rt == T_CMP:
                        # Materialize a comparison only at the output boundary.
                        cmp, left, right, kind = rv
                        zero = get_const_slot(T_I64, 0)
                        one = get_const_slot(T_I64, 1)
                        if zero is None or one is None:
                            return False, None
                        branch = emit((_I_CMP if kind == T_I64 else _F_CMP)[cmp], sa=left, sb=right)
                        emit(ST_RET_BOOL, sa=zero)
                        body_ir[branch][5] = len(body_ir)
                        emit(ST_RET_BOOL, sa=one)
                    elif rt == T_BOOL:
                        emit(ST_RET_BOOL, sa=rv)
                    elif rt == T_NONE:
                        emit(ST_RET_NONE)
                    elif rt == T_I64_PAIR:
                        pair_masks.add(0)
                        emit(ST_RET_I64_PAIR, sa=rv[0], sb=rv[1])
                    elif rt == T_VTUP and len(rv) == 2 and all(t in (T_I64, T_F64) for t, _ in rv):
                        pair_masks.add(sum(1 << k for k, (t, _) in enumerate(rv) if t == T_F64))
                        emit(ST_RET_I64_PAIR, sa=rv[0][1], sb=rv[1][1])
                    elif rt in _LOCAL_ARRS and not typed_lists:
                        out_s = alloc_slot(1)
                        if out_s is None or any(k not in (ST_ARG_I64, ST_ARG_F64) for k in arg_kinds):
                            return False, None
                        boxed_returns.append(rv)
                        helper = ST_HELPER_BOX_INTS if rt == T_I64_ARR_LOCAL else ST_HELPER_BOX_FLOATS
                        emit(ST_CALL_HELPER, sa=rv, sd=out_s, imm=helper)
                        emit(ST_RET_PYOBJ, sa=out_s)
                    elif rt == T_REF_BUILDER:
                        out = alloc_slot(1)
                        if out is None:
                            return False, None
                        emit(ST_CALL_HELPER, sa=rv, sd=out, imm=ST_HELPER_BOX_REFS)
                        emit(ST_RET_PYOBJ, sa=out)
                    elif rt == T_REF_SEQ:
                        emit(ST_RET_PYOBJ, sa=reference_slot(rt, rv))
                    elif rt in (T_PY_LIST, T_PY_DICT, T_PY_SET, T_PYOBJ, T_REF):
                        emit(ST_RET_PYOBJ, sa=rv)
                    elif rt == T_VOBJ:
                        vcls, _vflds, velems = rv
                        if standalone or vcls in plain_records:
                            return False, None
                        nv = len(velems)
                        base = alloc_slot(nv + 1)
                        out_s = alloc_slot(1)
                        obs_buf[1] = 0
                        cls_cs = get_const_slot(T_I64, _i64_bits(id(vcls)))
                        desc_val = nv << 8
                        for fi, (ft, _fs) in enumerate(velems):
                            ftag = 0 if ft == T_I64 else (1 if ft == T_F64 else 2)
                            desc_val |= (ftag << (2 * fi))
                        desc_cs = get_const_slot(T_I64, _i64_bits(desc_val))
                        if base is None or out_s is None or cls_cs is None or desc_cs is None:
                            return False, None
                        emit(ST_MOV, sa=cls_cs, sd=base)
                        for fi, (_ft, fs) in enumerate(velems):
                            emit(ST_MOV, sa=fs, sd=base + 1 + fi)
                        emit(ST_CALL_HELPER, sa=base, sb=desc_cs, sd=out_s, imm=ST_HELPER_VOBJ_NEW)
                        emit(ST_RET_PYOBJ, sa=out_s)
                    else:
                        return False, None
                stack = None

            else:
                return False, None

        # Resolve local jumps for this body
        end_pos = len(body_ir)
        for ir_idx, target_op in pending_jumps:
            ir_target = op_to_ir_start.get(target_op)
            if ir_target is None or ir_target > end_pos:
                return False, None
            body_ir[ir_idx][5] = ir_target

        for j_idx in continue_jumps:
            body_ir[j_idx][5] = end_pos

        # Resolve inline return / generator exhaustion jumps to the instruction immediately after this body
        for j_idx in inline_ret_jumps:
            body_ir[j_idx][5] = end_pos

        return True, inline_ret_type

    ok, _ = compile_body(ops, offset_to_idx, local_slot, local_type, depth=0, fb_dict=synth_fb, record_be=True)
    if any(not stream.consumed for stream in deferred_lists):
        # A discarded eager comprehension can still raise or run user code.
        return None
    if local_arr_slots and any(op == ST_CALL_HELPER and imm in (
        ST_HELPER_SELF_CALL_I64_1, ST_HELPER_SELF_CALL_I64_2
    ) for op, _, _, _, imm, _ in body_ir):
        return None
    if len(pair_masks) > 1 or (layouts and None in obj_sources.values()):
        return None
    if not ok or not body_ir or (vobj_mutated_slots & vobj_aliased_slots):
        return None

    if references:
        # A borrowed sequence cannot survive arbitrary Python calls or
        # changes to its backing store. Permit only restartable, pure rows.
        if (deopts or has_heap_writes or any(
                op not in _PURE_BINARY and op not in _PURE_UNARY
                and op not in (ST_SEQ_NEXT, ST_RANGE_NEXT, ST_PYOBJ_SUBSCR_I64, ST_INIT_FILL,
                               ST_JMP, ST_POLL_BREAKER, ST_RET_PYOBJ, ST_RET_BOOL,
                               ST_RET_I64, ST_RET_F64, ST_RET_NONE)
                and op not in _I_CMP.values() and op not in _F_CMP.values()
                and not (op == ST_CALL_HELPER and imm in (ST_HELPER_REF_I64, ST_HELPER_REF_F64,
                                                          ST_HELPER_LOCAL_APPEND, ST_HELPER_BOX_REFS,
                                                          ST_HELPER_REF_GET, ST_HELPER_REF_FIELD,
                                                          ST_HELPER_REF_INDIRECT, ST_HELPER_REF_ITEM))
                for op, _, _, _, imm, _ in body_ir)):
            return None

        # A view can accept dictionary storage only if every element
        # load goes through the original owner. Raw iteration, including
        # through aliases, requires a contiguous sequence.
        indexed = {a for op, a, _, _, imm, _ in body_ir
                   if op == ST_CALL_HELPER and imm == ST_HELPER_REF_GET}
        direct = {a for op, a, _, _, _, _ in body_ir
                  if op in (ST_SEQ_NEXT, ST_PYOBJ_SUBSCR_I64, ST_ARR_LOAD)}
        for i, kind, slot in arg_specs:
            if kind == ST_ARG_REF_SEQ_RO and (slot + 2) * 8 in indexed and slot * 8 not in direct:
                arg_specs[i] = i, ST_ARG_REF_INDEX_RO, slot

    if (unpacked or numeric_input) and not deopts and ST_ARG_I64_SEQ_RO in arg_kinds:
        from ._stencil_graph import float_only_iteration
        for i, kind, slot in arg_specs:
            if (unpacked or i == 0) and kind == ST_ARG_I64_SEQ_RO and float_only_iteration(body_ir, slot * 8):
                arg_specs[i] = i, ST_ARG_NUMERIC_SEQ_RO, slot
                break

    if widened:
        if deopts or len(set(widened)) != 1:
            return None
        from ._stencil_graph import guard_nonempty
        if not guard_nonempty(body_ir, widened[0]):
            return None

    if boxed_returns:
        from ._stencil_graph import boxable_list
        constants = {slot * 8: bits for kind, slot, bits in const_inits if kind == ST_CONST_I64}
        if (len(boxed_returns) != 1 or deopts or record_lists or text_columns
                or not boxable_list(body_ir, local_arr_slots, constants)):
            return None

    if record_lists:
        # Expand at the original [] site, even inside a loop or when a
        # branch skips every append. Retarget edges once after expansion.
        offsets = []
        expanded = []
        for row in body_ir:
            offsets.append(len(expanded))
            expanded.append(row)
            if row[1] // 8 not in record_lists:
                continue
            if row[0] in (ST_LOCAL_CLEAR, ST_LOCAL_REVERSE):
                return None  # Existing element references would become stale.
            if row[0] == ST_INIT_FILL:
                for _, base in record_lists[row[1] // 8][2][1:]:
                    expanded.append([ST_INIT_FILL, base * 8, *row[2:]])
        offsets.append(len(expanded))
        for row in expanded:
            if row[5] >= 0:
                row[5] = offsets[row[5]]
        body_ir = expanded

    prologue = [
        (st_id, 0, 0, slot * 8, bits, 0)
        for st_id, slot, bits in const_inits
    ]
    if text_columns:
        for text, (base, zero, char) in text_columns.items():
            prologue.append((ST_INIT_FILL, base * 8, zero * 8, zero * 8, 0, 0))
            for c in text:
                prologue.append((ST_CONST_I64, 0, 0, char * 8, ord(c), 0))
                prologue.append((ST_LOCAL_APPEND, base * 8, char * 8, 0, 0, 0))
    # Only fuse within whole-function restart programs until partial resume
    # metadata also certifies the lifetime of intermediate slots.
    if not deopts:
        nonnegative_constants = {slot * 8: bits for kind, slot, bits in const_inits
                                 if kind == ST_CONST_I64 and 0 <= bits < (1 << 63)}
        if (direct_calls is None and not local_arr_slots and ST_ARG_F64_SEQ_RW in arg_kinds
                and len(body_ir) >= 18
                and _supports_reordering()):
            from ._stencil_interchange import interchange_ranges
            added = interchange_ranges(body_ir, arg_specs, const_inits,
                                       STENCIL_MAX_INSTS - len(prologue), next_slot)
            if added:
                next_slot += added
                guard_flags |= ST_GUARD_DISJOINT
        _hoist_range_invariants(body_ir, STENCIL_MAX_INSTS - len(prologue) - len(body_ir))
        body_ir = _fuse_masked_arithmetic(body_ir, nonnegative_constants)
        if len(body_ir) >= 3:
            from ._stencil_graph import optimize
            optimize(body_ir)
            if references:
                from ._stencil_graph import reuse_reference_reads
                reuse_reference_reads(body_ir)
            if references and local_arr_slots:
                from ._stencil_graph import batch_reference_projection, fuse_reference_appends
                if not batch_reference_projection(body_ir, arg_specs, nonnegative_constants):
                    fuse_reference_appends(body_ir)
            if local_arr_slots and not typed_lists and not text_columns:
                from ._stencil_graph import virtualize_scratch
                negative = {slot * 8: (1 << 64) - bits for kind, slot, bits in const_inits
                            if kind == ST_CONST_I64 and bits >= 1 << 63}
                next_slot += virtualize_scratch(body_ir, local_arr_slots, nonnegative_constants,
                                                negative, next_slot, STENCIL_MAX_INSTS - len(prologue))
    if body_ir[-1][0] not in (ST_RET_I64, ST_RET_F64, ST_RET_NONE, ST_RET_I64_PAIR, ST_RET_BOOL, ST_RET_PYOBJ, ST_RET_ARG, ST_DEOPT, ST_JMP):
        body_ir.append([ST_DEOPT, 0, 0, 0, 0, -1])
    final_instrs = _relocate(prologue, body_ir)
    if final_instrs is None:
        return None
    extra = (
        tuple(global_guards.items()),
        tuple(field_names),
        dirty_field_mask,
        tuple(local_arr_slots),
        obs_buf,
        tuple(arg_guards),
        tuple((m, n, o, *constructor_guards.get((m, n), ())) for (m, n), o in mguards.items()),
        tuple(deopts),
    )
    if layouts or any(pair_masks):
        ranges = []
        base = 0
        for arg, (fields, methods) in layouts.items():
            guards = tuple(k for k, (cls, name) in enumerate(mguards)
                           if name in methods and methods[name][0] is cls)
            ranges.append((arg, base, len(fields), guards))
            base += len(fields)
        extra += (tuple(ranges), next(iter(pair_masks), 0))
    if guard_flags & (ST_GUARD_BATCH_BUFFERS | ST_GUARD_DISJOINT):
        if len(extra) == 8:
            extra += ((), 0)
        extra += ((code, batch) if batch is not None else _update_codes(code, extra[0]),)
    if unpacked:
        if deopts or len(arg_specs) != nargs or len(extra) != 8:
            return None
        arg_specs = [((0, i, nargs), kind, slot) for i, kind, slot in arg_specs]
        # A field is not a frame argument for the feedback compiler.
        seq_subscrs.clear()
    spec = (tuple(arg_specs), max(next_slot, 1), final_instrs, guard_flags, ret_pc, extra)
    if private_lists:
        from ._stencil_dependencies import hosted_list_spec
        spec = hosted_list_spec(spec, code, inline_codes, standalone=standalone)
        if standalone:
            return spec
        if spec is None:
            return None
    if (direct_calls is None and (guard_flags & ~ST_GUARD_ABS) == (ST_GUARD_RANGE | ST_GUARD_LEN)
            and ST_ARG_F64_SEQ_RW in arg_kinds and len(extra) == 8 and not deopts):
        spec = _with_vector_plan(spec)
    extra_fb_items = {cid: tuple(fb.items()) for cid, fb in extra_fbs.items() if fb}
    return spec, tuple(synth_fb.items()), tuple(backedges), extra_fb_items, obs_buf, tuple(seq_subscrs), synth_calls


def _native_planner_adapter():
    # Pure planning can run on stock Python. Loading a Windows extension
    # linked against the patched interpreter there triggers a loader error.
    if ("_recompyler_fork" not in sys.modules and
            "_recompyler_fork" not in sys.builtin_module_names):
        return None
    try:
        from _recompyler_adapter import adapter
    except ImportError:
        return None
    return adapter


def _with_vector_plan(spec):
    # Keep scalar specs usable with older portable runtimes.
    if getattr(_native_planner_adapter(), "STENCIL_SIMD_PLAN", None) != 2:
        return spec
    import os
    if os.environ.get("RECOMPYLER_STENCIL_SIMD") == "0":
        return spec
    from ._stencil_ir import vector_plan
    plan = vector_plan(spec)
    if plan is None:
        return spec
    return (*spec[:-1], spec[-1] + ((), 0, None, plan))


def _supports_reordering():
    # Older adapters would silently ignore the extra safety flags.
    mask = ST_GUARD_DISJOINT | ST_GUARD_BATCH_BUFFERS
    return getattr(_native_planner_adapter(), "STENCIL_GUARDED_UPDATES", None) == mask


def _batch_update(fn, ops):
    # Batchable wrappers discard the result of their only helper call.
    # Avoid importing the bytecode analyzer for unrelated loop bodies.
    # At least one argument must supply the target buffer.
    if (not fn.__code__.co_argcount or "range" not in fn.__code__.co_names or len(ops) < 13 or
            not any(row[1] == "POP_TOP" for row in ops)):
        return None
    from ._stencil_batch import batch_update
    return batch_update(fn, ops)


def _helper_inputs(fn, ops, usage, arg0):
    """Propagate indexed reads and field reads across direct script calls.

    Never store binding-dependent hints in the reusable decoding plan.
    All speculative input types still pass through the runtime guards.
    """
    code = fn.__code__
    args = code.co_varnames[:code.co_argcount]
    if not args or not code.co_names or type(fn.__globals__) is not dict:
        return usage
    reads, fields, ints = set(), {}, set()
    elements = {}
    sample = type(arg0[0]) if (type(arg0) is list or type(arg0) is tuple) and arg0 else None
    for i, (_, op, _, name) in enumerate(ops):
        if op == "GET_ITER" and i and i + 2 < len(ops):
            if (ops[i-1][1] == "LOAD_FAST" and ops[i-1][3] in args
                    and ops[i+1][1] == "FOR_ITER" and ops[i+2][1] == "STORE_FAST"):
                elements[ops[i+2][3]] = ops[i-1][3]
        if op != "CALL" or not 1 <= name <= 4 or i <= name:
            continue
        _, load, _, callee_name = ops[i-name-1]
        if load != "LOAD_GLOBAL":
            continue
        callee = fn.__globals__.get(callee_name)
        if (not _is_inlineable_fn(callee) or callee.__globals__ is not fn.__globals__
                or callee is fn or name > callee.__code__.co_argcount):
            continue
        actual = ops[i-name:i]
        if any(item[1] != "LOAD_FAST" for item in actual):
            continue
        child = callee.__code__
        mapping = dict(zip(child.co_varnames, (v[3] for v in actual)))
        inner = _expand_bytecode(child)[0]
        for j, (_, kind, operand, attr) in enumerate(inner):
            if kind == "LOAD_ATTR" and j and inner[j-1][1] == "LOAD_FAST":
                source = elements.get(mapping.get(inner[j-1][3]))
                if source is not None:
                    fields.setdefault(source, set()).add(attr)
            elif (kind == "CALL" or
                  (kind == "BINARY_OP" and operand == 26 and j >= 2 and inner[j-2][1] == "LOAD_FAST")):
                source = mapping.get(_len_local(inner, j) if kind == "CALL" else inner[j-2][3])
                if source in args:
                    reads.add(source)
                    if source == args[0] and sample is int:
                        ints.add(source)
    if not reads and not fields:
        return usage
    result = list(usage)
    result[0] = usage[0] | reads
    result[5] = {**usage[5], **{k: v.union(usage[5].get(k, ())) for k, v in fields.items()}}
    result[15] = usage[15] | ints
    if args[0] in reads and sample is float:
        result[6] = True
    return tuple(result)


def _object_layouts(code, kinds, usage, frame, arg0):
    """Resolve independent numeric fields and plain methods without calling descriptors."""
    layouts = {}
    for i, kind in enumerate(kinds):
        if kind != ST_ARG_OBJ_F64_LIST:
            continue
        name = code.co_varnames[i]
        names = set(usage[5].get(name, ()))
        sample = frame.f_locals.get(name) if frame is not None else arg0 if i == 0 else None
        methods = {}
        if type(sample) is list and sample:
            cls = type(sample[0])
            for attr in sorted(names):
                method = cls.__dict__.get(attr) if type(cls) is type else None
                if not _is_inlineable_fn(method):
                    continue
                inner = _expand_bytecode(method.__code__)[0]
                if not inner:
                    return None
                methods[attr] = (cls, method)
                names.remove(attr)
                names.update(value for _, op, _, value in inner if op == "LOAD_ATTR")
        if not names or len(names) > STENCIL_MAX_FIELDS:
            return None
        layouts[i] = ({field: j for j, field in enumerate(sorted(names))}, methods)
    return layouts


def _retry_buffer_stores(fn, code, decoded, frame, usage, arg0):
    """Resolve writes hidden by stack shuffles after ordinary lowering fails.

    Restrict new paths to guarded raw buffers. Reboxing a writable Python
    list could change the identity of elements that were never touched.
    """
    # Local list mutations cannot change the argument signature. Avoid a
    # second full usage scan (and adapter discovery) for such functions.
    ops = decoded[0]
    candidates = set(code.co_varnames[:code.co_argcount]) - usage[1]
    if not candidates or not any(
            op == "STORE_SUBSCR" and _stack_origin(ops, i, 2) in candidates
            for i, (_, op, _, _) in enumerate(ops)):
        return None
    if not _supports_reordering():
        return None
    traced = _analyze_usage(code, ops, trace_stores=True)
    added = traced[1] - usage[1]
    if not added:
        return None
    signature = (_extract_live_arg_types(code, traced, frame) if frame is not None
                 else _infer_arg_types_static(code, traced, arg0=arg0))
    if signature is None or signature[0] is None:
        return None
    kinds = signature[0]
    if any(kind not in (ST_ARG_F64, ST_ARG_I64, ST_ARG_I64_SEQ_RO, ST_ARG_I64_SEQ_RW,
                        ST_ARG_F64_SEQ_RO, ST_ARG_F64_SEQ_RW) for kind in kinds):
        return None
    if any(kind not in (ST_ARG_I64_SEQ_RW, ST_ARG_F64_SEQ_RW)
           for name, kind in zip(code.co_varnames, kinds) if name in added):
        return None
    result = _compile_stencil_impl(fn, code, decoded, frame, signature, False)
    if (result is None and frame is None and _scalar_buffer_layout(kinds)):
        # A scalar passed through a helper can be an integer bound even
        # when the surrounding buffer arithmetic inferred floats.
        for candidate, _ in _numeric_signatures(kinds):
            if candidate == tuple(kinds):
                continue
            result = _compile_stencil_impl(fn, code, decoded, None, (candidate, (), {}), False)
            if result is not None:
                break
    if result is None:
        return None
    spec = result[0]
    flags, pc, extra = spec[3:]
    if flags & ST_GUARD_DISJOINT:
        return result
    if len(extra) == 8:
        extra += ((), 0, _update_codes(code, extra[0]))
    elif len(extra) == 12 and extra[10] is None:
        extra = (*extra[:10], _update_codes(code, extra[0]), extra[11])
    else:
        return None
    return ((*spec[:3], flags | ST_GUARD_DISJOINT, pc, extra), *result[1:])


def _unpack_inputs(fn, code, decoded, sample):
    """Bind one leading exact tuple unpack as guarded, independent inputs.

    Preserve bytecode offsets, jump indices and the original function object.
    Every invocation checks the tuple and all fields before executing the body.
    """
    ops, offsets, pc = decoded
    width = len(sample)
    stop = 3 + width
    if (code.co_argcount != 1 or not 2 <= width <= 16 or len(ops) <= stop
            or ops[0][1] != "NOP" or ops[1][1] != "LOAD_FAST"
            or ops[1][3] != code.co_varnames[0] or ops[2][1] != "UNPACK_SEQUENCE"
            or ops[2][2] != width or any(r[1] != "STORE_FAST" for r in ops[3:stop])):
        return
    names = tuple(r[3] for r in ops[3:stop])
    if (len(set(names)) != width or code.co_varnames[0] in names or code.co_cellvars
            or any(op in ("STORE_SUBSCR", "STORE_ATTR", "DELETE_SUBSCR", "MAKE_FUNCTION")
                   or ("FAST" in op and name == code.co_varnames[0])
                   or ("JUMP" in op and name < ops[stop][0])
                   for _, op, _, name in ops[stop:])):
        return
    kinds = []
    for item in sample:
        if type(item) is int:
            kinds.append(ST_ARG_I64)
        elif type(item) is float:
            kinds.append(ST_ARG_F64)
        elif (type(item) is list or type(item) is tuple) and item:
            if type(item[0]) is int:
                kinds.append(ST_ARG_I64_SEQ_RO)
            elif type(item[0]) is float:
                kinds.append(ST_ARG_F64_SEQ_RO)
            else:
                return
        else:
            return
    lowered = [(r[0], "NOP", 0, None) for r in ops[:stop]] + ops[stop:]
    return _compile_stencil_impl(fn, code, (lowered, offsets, pc), None,
                                 (kinds, (), {}), False, unpacked=names)


def _reference_signature(code, ops, usage):
    """Use a borrowed word by default in read-only object traversals.

    Only a source of iteration or indexing needs a sequence view. A load
    preserves the original reference, regardless of the first element.
    Numeric consumers introduce their own exact checks when reached.
    """
    if code.co_cellvars or code.co_freevars:
        return
    reads, writes, iterated = usage[:3]
    sequences = reads | iterated
    if not sequences or writes:
        return
    identity = False
    move_only = True
    for _, op, arg, value in ops:
        if op in ("IS_OP", "POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE"):
            identity = True
        elif op == "BINARY_OP" and arg != 26:
            move_only = False
        elif op == "LOAD_GLOBAL":
            if value not in ("len", "range", "enumerate", "zip"):
                return
        elif op == "LOAD_ATTR" and (not arg & 1 or value == "append"):
            continue
        elif op in ("LOAD_ATTR", "STORE_ATTR", "STORE_SUBSCR", "STORE_SLICE",
                    "MAKE_FUNCTION", "CALL_FUNCTION_EX", "CALL_KW"):
            return
    if not identity and not move_only:
        return
    return [ST_ARG_REF_SEQ_RO if name in sequences else ST_ARG_PYOBJ
            for name in code.co_varnames[:code.co_argcount]]


def _compile_stencil_auto(fn, frame=None, arg_kinds=None, *, require_loop=False, arg0=None, _plan=None):
    code = getattr(fn, "__code__", None)
    if _plan is not None and _plan.code_ref() is not code:
        _plan = None
    decoded = _prepare_stencil(code, require_loop, _plan)
    if decoded is None:
        return None
    ops = decoded[0]
    if (arg_kinds is None and code.co_argcount == 1 and len(ops) > 3
            and ops[2][1] == "UNPACK_SEQUENCE"):
        sample = frame.f_locals.get(code.co_varnames[0]) if frame is not None else arg0
        if type(sample) is tuple:
            return _unpack_inputs(fn, code, decoded, sample)
    usage = _plan.usage if _plan is not None else None
    if usage is None:
        usage = _analyze_usage(code, ops)
        if _plan is not None:
            _plan.usage = usage
    if arg_kinds is None and any(op == "FOR_ITER" for _, op, _, _ in ops):
        ref_kinds = _reference_signature(code, ops, usage)
        if ref_kinds:
            result = _compile_stencil_impl(fn, code, decoded, frame, (ref_kinds, (), {}), False)
            if result is not None:
                return result
    # A retry can see a different callable, container or scalar type.
    # Rebuild the signature and all guards against the current bindings.
    if arg_kinds is None:
        if type(fn) is FunctionType and type(fn.__globals__) is dict and code.co_names and any(
                type(fn.__globals__.get(name)) is FunctionType for name in code.co_names):
            batch = _batch_update(fn, ops)
            if batch is not None:
                kinds, child = batch
                return _compile_stencil_impl(fn, code, decoded, frame, (kinds, (), {}), False, batch=child)
            usage = _helper_inputs(fn, ops, usage, arg0)
        signature = _extract_live_arg_types(code, usage, frame) if frame is not None else None
        if signature is None or signature[0] is None:
            signature = _infer_arg_types_static(code, usage, arg0=arg0)
            # A receiver or context parameter can be entirely absent from
            # the expanded operations. Keep its Python object opaque instead
            # of inventing a numeric guard. Count stores as uses too.
            if signature[0] and any(k in (ST_ARG_I64, ST_ARG_F64) for k in signature[0]):
                unused = set(code.co_varnames[:code.co_argcount])
                unused.difference_update(code.co_cellvars)
                for _, _, _, value in ops:
                    if type(value) is str:
                        unused.discard(value)
                        if not unused:
                            break
                for i, name in enumerate(code.co_varnames[:code.co_argcount]):
                    if name in unused and signature[0][i] in (ST_ARG_I64, ST_ARG_F64):
                        signature[0][i] = ST_ARG_PYOBJ
            # An unannotated reduction often has no floating constants.
            # An exact sequence sample selects a specialization only. The
            # entry path still checks every element on every invocation.
            if (signature[0] and signature[0][0] == ST_ARG_I64_SEQ_RO
                    and (type(arg0) is list or type(arg0) is tuple) and arg0
                    and type(arg0[0]) is float):
                signature[0][0] = ST_ARG_F64_SEQ_RO
            elif (signature[0] and (len(signature[0]) == 1 or "zip" in code.co_names)
                  and all(k == ST_ARG_F64_SEQ_RO for k in signature[0])
                  and (type(arg0) is list or type(arg0) is tuple) and arg0
                  and type(arg0[0]) is int):
                signature[0][:] = [ST_ARG_I64_SEQ_RO] * code.co_argcount
    else:
        fields = usage[5]
        names = tuple(sorted(next(iter(fields.values())))) if len(fields) == 1 else ()
        signature = arg_kinds, names, {}
    kinds, field_names, callable_map = signature
    if kinds is None or len(kinds) != code.co_argcount:
        return None
    if ST_ARG_OBJ_F64_LIST in kinds:
        layouts = _object_layouts(code, kinds, usage, frame, arg0)
        if not layouts:
            return None
        if len(layouts) > 1 or any(methods for _, methods in layouts.values()):
            field_names = layouts
            signature = (kinds, layouts, callable_map)
    # Avoid retrying identical work for functions without local containers.
    has_containers = any(op == "BUILD_MAP" or
                         op == "LOAD_GLOBAL" and name in ("dict", "set")
                         for _, op, arg, name in ops)
    modes = (True, False) if has_containers else (False,)
    sampled = (type(arg0) is list or type(arg0) is tuple) and bool(arg0)
    # Without evidence, float sequence inference is speculative. Keep the
    # established integer retry ahead of any *new* widened float variant.
    defer_widening = (arg_kinds is None and frame is None and ST_ARG_F64_SEQ_RO in kinds
                      and not (sampled and type(arg0[0]) is float))
    numeric_input = (sampled and arg_kinds is None and kinds == [ST_ARG_I64_SEQ_RO])
    for use_vd in modes:
        res = _compile_stencil_impl(fn, code, decoded, frame, signature, use_vd,
                                    widen=not defer_widening, numeric_input=numeric_input)
        if res is not None:
            return res
    if arg_kinds is None and any(op == "STORE_SUBSCR" for _, op, _, _ in ops):
        res = _retry_buffer_stores(fn, code, decoded, frame, usage, arg0)
        if res is not None:
            return res
    # Retry closed list operations after ordinary lowering fails.
    if (type(fn) is FunctionType and type(fn.__globals__) is dict
            and all(k in (ST_ARG_I64, ST_ARG_F64) for k in kinds)
            and (("list" in code.co_names and "range" in code.co_names)
                 or any(op == "BUILD_LIST" and n in (0, 1) for _, op, n, _ in ops))
            and any(op in ("FOR_ITER", "JUMP_BACKWARD") for _, op, _, _ in ops)
            and (("range" in code.co_names and "list" in code.co_names)
                 or any(name in ("insert", "pop", "reverse", "clear") for name in code.co_names)
                 or any(op == "STORE_SLICE" or (op == "LOAD_CONST" and type(v) is slice)
                        for _, op, _, v in ops)
                 or any(type(fn.__globals__.get(name)) is FunctionType for name in code.co_names))):
        res = _compile_stencil_impl(fn, code, decoded, frame, signature, False, private_lists=True)
        if res is not None:
            return res
    if (all(k in (ST_ARG_I64, ST_ARG_F64) for k in kinds)
            and any(op == "LIST_APPEND" for _, op, _, _ in ops)
            and any(type(fn.__globals__.get(name)) is type for name in code.co_names)
            and not any(op in ("STORE_ATTR", "STORE_SUBSCR") for _, op, _, _ in ops)):
        headers = _record_columns(ops, decoded[1], fn.__globals__)
        if headers:
            return _compile_stencil_impl(fn, code, decoded, frame, signature, False, pack_records=headers)
    row_candidates = (ST_ARG_I64_SEQ_RO, ST_ARG_F64_SEQ_RO, ST_ARG_PYOBJ_LIST)
    if arg_kinds is None and any(k in row_candidates for k in kinds):
        # Retry only after flat lowering fails. An assigned row that is
        # subscripted again is a candidate, subject to native shape guards.
        indexed = {ops[j-2][3] for j in range(2, len(ops))
                   if ops[j][1:3] == ("BINARY_OP", 26) and ops[j-2][1] == "LOAD_FAST"}
        rows = {ops[j-2][3] for j in range(2, len(ops)-1)
                if ops[j][1:3] == ("BINARY_OP", 26) and ops[j-2][1] == "LOAD_FAST"
                and ((ops[j+1][1] == "STORE_FAST" and ops[j+1][3] in indexed)
                     or (j+2 < len(ops) and ops[j+2][1:3] == ("BINARY_OP", 26)))}
        if rows:
            alt = [ST_ARG_I64_ROWS if k in row_candidates and code.co_varnames[j] in rows
                   else k for j, k in enumerate(kinds)]
            if alt != list(kinds):
                for use_vd in modes:
                    res = _compile_stencil_impl(fn, code, decoded, frame, (alt, field_names, callable_map), use_vd)
                    if res is not None:
                        return res
    if arg_kinds is not None or frame is not None:
        return None
    if not any(k in (ST_ARG_F64_SEQ_RO, ST_ARG_F64_SEQ_RW) for k in kinds):
        return None
    alt = [ST_ARG_I64_SEQ_RO if k == ST_ARG_F64_SEQ_RO else (ST_ARG_I64_SEQ_RW if k == ST_ARG_F64_SEQ_RW else k)
           for k in kinds]
    for use_vd in modes:
        res = _compile_stencil_impl(fn, code, decoded, None, (alt, field_names, callable_map), use_vd)
        if res is not None:
            return res
    if defer_widening:
        return _compile_stencil_impl(fn, code, decoded, None, signature, False)
    return None


def compile_print_entry(fn, kinds, *, comprehensions=False, builders=None):
    """Lower a scalar CLI entry in a statically closed namespace."""
    code = fn.__code__
    decoded = _prepare_stencil(code, False, None, map_comprehensions=comprehensions)
    if (decoded is None or len(kinds) != code.co_argcount
            or (code.co_exceptiontable and not comprehensions)
            or any(k not in (ST_ARG_I64, ST_ARG_F64, ST_ARG_I64_SEQ_RO) for k in kinds)):
        return None
    return _compile_stencil_impl(fn, code, decoded, None, (kinds, (), {}),
                                 False, private_lists=True, standalone=True, builders=builders)


def compile_linkable_stencil(fn, arg_kinds, direct_calls):
    """Build a closed scalar function for the AOT linker, without runtime probes."""
    code = fn.__code__
    decoded = _prepare_stencil(code, False, None)
    if decoded is None or len(arg_kinds) != code.co_argcount:
        return None
    result = _compile_stencil_impl(fn, code, decoded, None, (arg_kinds, (), {}), False,
                                   direct_calls=direct_calls)
    return None if result is None else result[0]


def compile_stencil(fn, frame=None, arg_kinds=None, *, require_loop=False, arg0=None):
    """Compile a Python function to a Tier-0 stencil specification."""
    res = _compile_stencil_auto(fn, frame=frame, arg_kinds=arg_kinds, require_loop=require_loop, arg0=arg0)
    return None if res is None else res[0]


def compile_stencil_with_feedback(fn, frame=None, arg_kinds=None, *, require_loop=False, arg0=None, _plan=None):
    """Compile to a Tier-0 stencil spec plus synthesized Tier-2 type feedback."""
    return _compile_stencil_auto(fn, frame=frame, arg_kinds=arg_kinds, require_loop=require_loop,
                                 arg0=arg0, _plan=_plan)


def compile_listcomp_loops(fn, *, _plan=None):
    """Compile inlined PEP-709 range list comprehensions inside `fn` to Py_RP_BACKEDGE stencils."""
    return compile_range_regions(fn, _plan=_plan, reductions=False)


def _range_polynomial(body, index, acc):
    """Recognize acc += c + b*i + a*i*i, including equivalent expression trees.

    Do not sample the loop or assume that an arbitrary expression is quadratic.
    Each stack item holds the integer coefficients in ascending degree order.
    """
    if (len(body) < 3 or body[0][1] != "LOAD_FAST" or body[0][3] != acc
            or body[-1][2] not in (0, 10, 13, 23)):
        return
    stack = []
    for _, op, arg, value in body[1:-1]:
        if op == "LOAD_FAST" and value == index:
            stack.append((0, 1, 0))
        elif op == "LOAD_CONST" and type(value) is int:
            stack.append((value, 0, 0))
        elif op == "UNARY_NEGATIVE" and stack:
            stack.append(tuple(-v for v in stack.pop()))
        elif op == "BINARY_OP" and arg in (0, 5, 10) and len(stack) >= 2:
            rhs, lhs = stack.pop(), stack.pop()
            if arg == 5:
                c, b, a = lhs
                z, y, x = rhs
                if a*x or a*y + b*x:
                    return
                stack.append((c*z, b*z + c*y, a*z + b*y + c*x))
            else:
                stack.append(tuple(u + v if arg == 0 else u - v for u, v in zip(lhs, rhs)))
        else:
            return
    if len(stack) == 1 and all(abs(v) < 2**30 for v in stack[0]):
        return tuple(-v for v in stack[0]) if body[-1][2] in (10, 23) else stack[0]


def _direct_range(ops, fi):
    """Avoid claiming a non-range iterator and blocking warm compilation."""
    if fi < 4 or ops[fi-1][1] != "GET_ITER" or ops[fi-2][1] != "CALL":
        return False
    argc = ops[fi-2][3]
    if argc not in (1, 2, 3):
        return False
    # Bounds have already run in Python before the backedge. Trace through
    # their expressions without re-evaluating them or assuming pure calls.
    return _stack_origin(ops, fi - 2, argc + 1, global_callee=True) == "range"


def prefer_closed_form(code, loops):
    """Do not sacrifice another loop's full-function compilation."""
    return (loops and all(len(loop) == 10 for loop in loops)
            and code.co_code[::2].count(opcode.opmap["JUMP_BACKWARD"]) == len(loops))


def compile_range_regions(fn, *, _plan=None, reductions=True):
    """Compile a region independently of the Python prologue and epilogue.

    A reduction updates the index and one exact integer or float local. The
    native dispatcher starts at a backedge after one interpreted iteration.
    """
    code = getattr(fn, "__code__", fn if type(fn) is CodeType else None)
    if code is None or len(code.co_code) > STENCIL_MAX_CODE * 2:
        return None
    raw = code.co_code[::2]
    if opcode.opmap["LIST_APPEND"] not in raw and not (
            reductions and opcode.opmap["FOR_ITER"] in raw and opcode.opmap["BINARY_OP"] in raw):
        return None
    if _plan is not None and _plan.code_ref() is code:
        ops, offset_to_idx, _ = _plan.decode(code)
    else:
        ops, offset_to_idx, _ = _expand_bytecode(code)
    if not ops:
        return None
    var_to_py = {nm: i for i, nm in enumerate(code.co_varnames)}
    loops = []
    n = len(ops)
    for fi, (hdr_pc, op, _arg, exit_pc) in enumerate(ops):
        if op != "FOR_ITER" or fi + 4 >= n:
            continue
        if ops[fi + 1][1] != "STORE_FAST":
            continue
        exit_idx = offset_to_idx.get(exit_pc)
        if exit_idx is None or exit_idx < fi + 4 or exit_idx >= n:
            continue
        if (ops[exit_idx][1] not in ("NOP", "POP_ITER", "END_FOR")
                or ops[exit_idx - 1][1] != "JUMP_BACKWARD"
                or ops[exit_idx - 1][3] != hdr_pc):
            continue
        var_nm = ops[fi + 1][3]
        _, store, depth, target = ops[exit_idx - 2]
        reduction = store == "STORE_FAST"
        if reduction:
            # Only fast slots participate. STORE_DEREF cannot match
            # either store above and LOAD_DEREF fails body lowering.
            # Cells used outside this loop stay on the Python frame.
            if (not reductions or not _direct_range(ops, fi) or target == var_nm or var_nm not in var_to_py
                    or target not in var_to_py or code.co_flags & 0x2a0
                    or code.co_nlocals > 255):
                continue
        elif store != "LIST_APPEND" or depth != 2:
            continue
        body_ops = ops[fi + 2:exit_idx - 2]
        if not body_ops:
            continue
        if reduction and body_ops[-1][1] != "BINARY_OP":
            continue
        if reduction:
            # The induction variable is an exact integer. Canonicalize i**2
            # without applying that rewrite to arbitrary Python operands.
            body_ops = list(body_ops)
            for k in range(2, len(body_ops)):
                if (body_ops[k][1:3] == ("BINARY_OP", 8)
                        and body_ops[k-1][1] == "LOAD_CONST" and type(body_ops[k-1][3]) is int
                        and body_ops[k-1][3] == 2 and body_ops[k-2][1] == "LOAD_FAST"
                        and body_ops[k-2][3] == var_nm):
                    body_ops[k-1] = body_ops[k-2]
                    body_ops[k] = (body_ops[k][0], "BINARY_OP", 5, 5)
        # Reboxing a repeated local or constant loses the original reference.
        # A range induction variable, in contrast, is produced afresh per step.
        if len(body_ops) == 1 and not (
                body_ops[0][1] == "LOAD_FAST" and body_ops[0][3] == var_nm):
            continue

        # A hint selects the accumulator layout. At entry the interpreter
        # has completed one iteration and we guard its actual result type.
        float_acc = reduction and (any(
            (op == "LOAD_CONST" and type(value) is float) or
            (op == "BINARY_OP" and arg in _TRUEDIV_OPS)
            for _, op, arg, value in body_ops) or any(
            op == "STORE_FAST" and name == target and j and ops[j-1][1] == "LOAD_CONST"
            and type(ops[j-1][3]) is float for j, (_, op, _, name) in enumerate(ops[:fi])))
        # Slots: 0=out_ptr, 1=rem, 2=cur(i), 3=step, 4=k
        next_s = 5
        const_slots = {}
        const_inits = []
        extra_slots = {}
        extra_specs = []
        body_ir = []

        def _alloc(cnt=1):
            nonlocal next_s
            if next_s + cnt > STENCIL_MAX_SLOTS:
                return None
            s = next_s
            next_s += cnt
            return s

        def _const(typ, bits):
            key = (typ, bits)
            s = const_slots.get(key)
            if s is not None:
                return s
            s = _alloc(1)
            if s is None:
                return None
            const_slots[key] = s
            const_inits.append((ST_CONST_I64 if typ == T_I64 else ST_CONST_F64, s, bits))
            return s

        def _emit(st_id, sa=0, sb=0, sd=0, imm=0, tgt=-1):
            idx_ir = len(body_ir)
            body_ir.append([st_id, sa * 8, sb * 8, sd * 8, imm, tgt])
            return idx_ir

        one_s = _const(T_I64, 1)
        if one_s is None:
            continue
        hdr_ir = len(body_ir)
        j_done = _emit(ST_BR_IGE, sa=4, sb=1)
        _emit(ST_POLL_BREAKER)

        stack = []
        ok = True
        for _, bop_nm, bop_arg, bop_val in body_ops:
            if bop_nm == "LOAD_CONST":
                tv = type(bop_val)
                if tv is int and -(1 << 62) < bop_val < (1 << 62):
                    cs = _const(T_I64, _i64_bits(bop_val))
                    if cs is None:
                        ok = False; break
                    stack.append((T_I64, cs))
                elif tv is float:
                    cs = _const(T_F64, _f64_bits(bop_val))
                    if cs is None:
                        ok = False; break
                    stack.append((T_F64, cs))
                else:
                    ok = False; break
            elif bop_nm == "LOAD_FAST":
                if bop_val == var_nm:
                    stack.append((T_I64, 2))
                elif bop_val in var_to_py:
                    es = extra_slots.get(bop_val)
                    if es is None:
                        es = _alloc(1)
                        if es is None or len(extra_specs) >= 16:
                            ok = False; break
                        extra_slots[bop_val] = es
                        kind = ST_ARG_F64 if float_acc and bop_val == target else ST_ARG_I64
                        extra_specs.append((var_to_py[bop_val], kind, es))
                    stack.append((T_F64 if float_acc and bop_val == target else T_I64, es))
                else:
                    ok = False; break
            elif bop_nm == "UNARY_NEGATIVE":
                if not stack:
                    ok = False; break
                vt, vs = stack.pop()
                ds = _alloc(1)
                if ds is None:
                    ok = False; break
                _emit(ST_INEG if vt == T_I64 else ST_FNEG, sa=vs, sd=ds)
                stack.append((vt, ds))
            elif bop_nm == "BINARY_OP":
                if len(stack) < 2:
                    ok = False; break
                rt, rs = stack.pop()
                lt, ls = stack.pop()
                ds = _alloc(1)
                if ds is None:
                    ok = False; break
                if lt == rt == T_I64 and bop_arg in _I_BINOPS:
                    _emit(_I_BINOPS[bop_arg], sa=ls, sb=rs, sd=ds)
                    stack.append((T_I64, ds))
                elif _emit_float_binary(bop_arg, lt, ls, rt, rs, ds, _emit, lambda _: _alloc()):
                    stack.append((T_F64, ds))
                else:
                    ok = False; break
            else:
                ok = False; break

        if not ok or len(stack) != 1 or stack[0][0] not in (T_I64, T_F64):
            continue
        res_t, res_s = stack[0]
        if reduction:
            if res_t != (T_F64 if float_acc else T_I64) or target not in extra_slots:
                continue
            _emit(ST_MOV, sa=res_s, sd=extra_slots[target])
        else:
            _emit(ST_ARR_STORE, sa=0, sb=4, sd=res_s)
        _emit(ST_IADD, sa=2, sb=3, sd=2)
        _emit(ST_IADD, sa=4, sb=one_s, sd=4)
        _emit(ST_JMP, tgt=hdr_ir)
        body_ir[j_done][5] = len(body_ir)
        _emit(ST_RET_NONE)

        nonneg = {s * 8: bits for kind, s, bits in const_inits
                  if kind == ST_CONST_I64 and 0 <= bits < (1 << 63)}
        body_ir = _fuse_masked_arithmetic(body_ir, nonneg)
        prologue = [(st_id, 0, 0, s * 8, bits, 0) for st_id, s, bits in const_inits]
        final_ir = _relocate(prologue, body_ir)
        if final_ir is None:
            continue
        backedge_pc = ops[exit_idx - 1][0]
        entry = (backedge_pc, exit_pc, int(res_t == T_F64), max(next_s, 5), tuple(extra_specs), final_ir)
        if reduction:
            entry += (var_to_py[var_nm], var_to_py[target], extra_slots[target])
            polynomial = None if float_acc else _range_polynomial(body_ops, var_nm, target)
            if polynomial is not None:
                entry += (polynomial,)
        loops.append(entry)
        if len(loops) >= 8:
            break
    return tuple(loops) if loops else None


def _scalar_buffer_layout(kinds):
    return (len(kinds) <= 4 and ST_ARG_F64_SEQ_RW in kinds and
            all(k in (ST_ARG_I64, ST_ARG_F64, ST_ARG_F64_SEQ_RW) for k in kinds))


def _numeric_signature(spec):
    """Return the ordered scalar/sequence kinds of a small restartable kernel."""
    args, _, rows, flags, _, extra = spec
    if flags & ST_GUARD_DISJOINT:
        # Keep writable buffer layouts fixed. Only vary scalar inputs.
        kinds = tuple(k for _, k, _ in args)
        if (not flags & ST_GUARD_BATCH_BUFFERS and _scalar_buffer_layout(kinds)
                and len(extra) >= 11 and extra[10] and extra[10][1] is not None
                and not extra[7] and all(i == src for i, (src, _, _) in enumerate(args))):
            return kinds
        return
    if (not 1 <= len(args) <= 4 or not rows or len(rows) > 96
            or len(extra) != 8 or any(extra[i] for i in (0, 1, 2, 3, 5, 6, 7))
            or rows[-1][0] not in (ST_RET_I64, ST_RET_F64)
            or not any(row[0] in (ST_SEQ_NEXT, ST_ARR_LOAD) for row in rows)):
        return
    kinds = []
    for i, (src, kind, _) in enumerate(args):
        if src != i or kind not in (ST_ARG_I64, ST_ARG_F64, ST_ARG_I64_SEQ_RO, ST_ARG_F64_SEQ_RO, ST_ARG_PYOBJ):
            return
        kinds.append(kind)
    if ST_ARG_I64_SEQ_RO in kinds or ST_ARG_F64_SEQ_RO in kinds:
        return tuple(kinds)


def _numeric_signatures(kinds):
    """Bounded candidate order shared by initial lowering and dispatch."""
    axes = [(i, (ST_ARG_I64, ST_ARG_F64) if k in (ST_ARG_I64, ST_ARG_F64)
             else (ST_ARG_I64_SEQ_RO, ST_ARG_F64_SEQ_RO))
            for i, k in enumerate(kinds) if k not in (ST_ARG_PYOBJ, ST_ARG_F64_SEQ_RW)]
    full = (1 << len(axes)) - 1
    initial = sum(1 << bit for bit, (i, pair) in enumerate(axes) if kinds[i] == pair[1])
    masks = [initial, 0, full]
    for i in range(len(axes)):
        masks.extend((1 << i, full ^ (1 << i)))
    for mask in list(dict.fromkeys(masks))[:8]:
        signature = list(kinds)
        for bit, (i, pair) in enumerate(axes):
            signature[i] = pair[(mask >> bit) & 1]
        signature = tuple(signature)
        yield signature, mask in (initial, 0, full)


def _numeric_layouts(fn, primary, kinds, plan):
    """Lower independent arguments with bounded compile and dispatch costs.

    A bit selects float vs integer. Preserve the original scalar/sequence
    role at each position. Try both uniform layouts before mixed ones.
    """
    from ._stencil_graph import float_only_iteration

    seen = set()
    broad = []
    strict = []
    retained = set()
    if plan is None:
        plan = _StencilPlan(fn.__code__)
    for signature, uniform in _numeric_signatures(kinds):
        if signature == kinds:
            spec = primary
        else:
            result = _compile_stencil_auto(fn, arg_kinds=signature, require_loop=True, _plan=plan)
            if result is None:
                continue
            spec = result[0]
            if spec[3:5] != primary[3:5] or _numeric_signature(spec) != signature:
                continue
        seen.add(signature)
        if uniform:
            retained.add(len(strict))
        strict.append(spec)
        if ST_ARG_I64_SEQ_RO not in signature or spec[2][-1][0] != ST_RET_F64:
            continue
        # Work on a copy. Strict variants retain their original packing,
        # buffer and overflow guards even when a mixed variant is available.
        args = list(spec[0])
        body = [list(row) for row in spec[2]]
        for i, kind, slot in args:
            if kind == ST_ARG_I64_SEQ_RO and float_only_iteration(body, slot * 8):
                args[i] = i, ST_ARG_NUMERIC_SEQ_RO, slot
        layout = tuple(kind for _, kind, _ in args)
        if layout not in seen:
            seen.add(layout)
            broad.append((tuple(args), spec[1], tuple(map(tuple, body)), *spec[3:]))
    # Prefer proofs covering several columns when the table is full.
    broad.sort(key=lambda s: sum(k == ST_ARG_NUMERIC_SEQ_RO for _, k, _ in s[0]), reverse=True)
    # Keep the primary and uniform layouts, including buffer support.
    # Fill remaining slots with mixed layouts before strict ones they cover.
    def covers(wider, exact):
        return all(a == b or (a == ST_ARG_NUMERIC_SEQ_RO and b in (ST_ARG_I64_SEQ_RO, ST_ARG_F64_SEQ_RO))
                   for (_, a, _), (_, b, _) in zip(wider[0], exact[0]))

    if len(strict) + len(broad) > 8:
        compact = []
        for spec in broad:
            if not any(covers(other, spec) for other in compact):
                compact.append(spec)
        keep, redundant = [], []
        for i, spec in enumerate(strict):
            if i in retained or not any(covers(other, spec) for other in compact):
                keep.append(spec)
            else:
                redundant.append(spec)
        return (keep + compact + redundant)[:8]
    return strict + broad


def install_numeric_variants(adapter, fn, spec, plan=None):
    """Install a guarded set of numeric layouts or keep the primary body."""
    install = getattr(adapter, "install_stencil_variants", None)
    kinds = _numeric_signature(spec)
    if install is not None and kinds and len(kinds) == fn.__code__.co_argcount:
        try:
            variants = _numeric_layouts(fn, spec, kinds, plan)
            if len(variants) > 1:
                return install(*((fn, *variant) for variant in variants))
        except (ValueError, TypeError, OverflowError, MemoryError):
            # A failed optional layout must not evict a working first one.
            pass
    return adapter.install_stencil(fn, *spec)
