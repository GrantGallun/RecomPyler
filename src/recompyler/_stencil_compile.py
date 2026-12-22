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
import builtins
import math
import _struct as struct
import sys

from ._instruction_stream import bind_arguments, has_defaults, instructions, opcode
from ._stencil_ops import (
    ST_HELPER_LOCAL_APPEND,
    ST_NATIVE_ROW_EDITS, _REDUCERS, ST_NATIVE_ITERATORS, _MATH_1_IDS, NATIVE_MATH, NATIVE_MATH_CONSTANTS,
    ARRAY_MODULE, ARRAY_CTOR, STENCIL_MAX_FIELDS,
    STENCIL_MAX_LOCAL_ARRS, T_BOOL, T_NUMBER, T_NUMBERS, T_F64_ARR_RO, T_F64_ARR_LOCAL,
    T_I64_ARR_RO, T_I64_ARR_LOCAL, T_BOOL_ARR_LOCAL, T_BOOL_ARR_RO, T_SHA256_HEX,
    T_SORTED_COUNTS, T_WIDE_INTEGER, T_REPEAT_LIST, T_SEQ_SLICE, T_ROWS,
    FunctionType, ST_CONST_I64, ST_CONST_F64, ST_MOV, ST_I64_TO_F64, ST_I64_TO_F64_EXACT, ST_IADD,
    ST_ISUB, ST_IMUL, ST_IFLOORDIV, ST_IMOD, ST_IAND, ST_IOR, ST_IXOR, ST_ILSHIFT, ST_IRSHIFT,
    ST_INEG, ST_IABS, ST_FADD, ST_FSUB, ST_FMUL, ST_FDIV, ST_FNEG, ST_FABS, ST_FSQRT, ST_BR_ILT,
    ST_BR_ILE, ST_BR_IEQ, ST_BR_INE, ST_BR_IGT, ST_BR_IGE, ST_BR_FLT, ST_BR_FLE, ST_BR_FEQ,
    ST_BR_FNE, ST_BR_FGT, ST_BR_FGE, ST_JMP, ST_POLL_BREAKER, ST_RANGE_NEXT, ST_STR_NEXT,
    ST_SEQ_NEXT, ST_ARR_LOAD, ST_ARR_STORE, ST_INIT_RANGE, ST_INIT_FILL, ST_OBJ_ELEM, ST_FIELD_LOAD,
    ST_FIELD_STORE, ST_CALL_F64_1, ST_FSUM_ACC, ST_FSUM_FIN, ST_FMAX_ACC, ST_FMIN_ACC, ST_IMAX_ACC,
    ST_IMIN_ACC, ST_RET_I64, ST_RET_F64, ST_RET_NONE, ST_RET_I64_PAIR, ST_RET_BOOL, ST_DEOPT,
    ST_FISINT, ST_FPOW_HALF, ST_FPOW_SQ, ST_ISQRT, ST_RANGE_STEP_NEXT, ST_SET_HAS_I64,
    ST_ISINSTANCE_EXACT, ST_CALL_HELPER, ST_PYOBJ_LEN16, ST_PYOBJ_SUBSCR_I64, ST_SET_OSR_ID,
    ST_RET_PYOBJ, ST_IMUL_ADD_MASK, ST_IMUL_SUB_MASK, ST_IADD_MASK, ST_ISUB_MASK, ST_IMUL_MASK,
    ST_ILSHIFT_MASK, ST_RET_ARG, ST_ARG_I64, ST_ARG_F64, STENCIL_MAX_SLOTS, STENCIL_MAX_INSTS, STENCIL_MAX_CODE,
    T_I64, T_F64, _I_BINOPS, _F_BINOPS, _INT_ONLY_OPS, _TRUEDIV_OPS, _emit_float_binary, _I_CMP,
    _emit_integer_binary, ST_HELPER_INT_POW, ST_NATIVE_FLOAT_MOD,
    _eligible_stencil_code, _PURE_UNARY, _PURE_BINARY,
    _I_CMP_NEG, _F_CMP, _f64_bits, _i64_bits, _expand_bytecode, _stack_origin,
    ST_ARG_ASCII_STR, ST_ARG_F64_SEQ_RO, ST_ARG_F64_SEQ_RW, ST_ARG_I64_SEQ_RO, ST_ARG_I64_SEQ_RW,
    ST_ARG_OBJ_F64_LIST, ST_ARG_CALLABLE, ST_ARG_INT_SET, ST_ARG_PYOBJ_LIST, ST_ARG_EXACT_TYPE,
    ST_ARG_DICT, ST_ARG_PY_LIST, ST_ARG_PYOBJ, ST_ARG_I64_ROWS, ST_ARG_NUMERIC_SEQ_RO,
    ST_ARG_REF_SEQ_RO, ST_ARG_REF_INDEX_RO, ST_ARG_RECEIVER, ST_ARG_RANGE,
    ST_GUARD_RANGE, ST_HELPER_RANGE_SUM, _fuse_masked_arithmetic, compile_range_regions,
    _relocate, _is_inlineable_fn, _inspect_vobj_class_stencil, _StencilPlan,
)
from ._stencil_analysis import _BodyAnalysis, _analyze_usage, _source_closure, _raise_exits, _slice_assignment

# Avoid importing types just to identify these four exact CPython types.
BuiltinFunctionType = type(len)
CodeType = type(instructions.__code__)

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
ST_LOCAL_REPEAT = -10


def _column_fill(items, constants):
    """Choose a filled prefix, indexed corrections and an appended suffix.

    For each prefix, filling with a slot saves every store of that slot
    plus its index load when the ordinal is not already interned. Count
    the prefix length load too. Prefer fewer appends on ties.
    """
    savings = {}
    best = None
    saved = stores = 0
    for i, (_, slot) in enumerate(items):
        weight = 1 + ((T_I64, i) not in constants)
        stores += weight
        savings[slot] = savings.get(slot, 0) + weight
        if savings[slot] > saved:
            saved, seed = savings[slot], slot
        length = i + 1
        cost = stores - saved + ((T_I64, length) not in constants) + len(items) - length
        if best is None or cost <= best:
            best, prefix, fill = cost, length, seed
    return prefix, fill


def _counter_branch(ops, i, offsets, slots, mapping, key):
    """Match both arms of if k in d: d[k] = d[k] + n / else: d[k] = n."""
    end = i + 16
    if end >= len(ops):
        return None
    block = ops[i:end]
    if tuple(row[1] for row in block) != (
            "CONTAINS_OP", "POP_JUMP_IF_FALSE", "NOP",
            "LOAD_FAST", "LOAD_FAST", "BINARY_OP", "LOAD_CONST", "BINARY_OP",
            "LOAD_FAST", "LOAD_FAST", "STORE_SUBSCR", "JUMP_FORWARD",
            "LOAD_CONST", "LOAD_FAST", "LOAD_FAST", "STORE_SUBSCR"):
        return None
    delta = block[6][3]
    if (block[0][2] or block[5][2] != 26 or block[7][2] != 0
            or offsets.get(block[1][3]) != i + 12 or offsets.get(block[11][3]) != end
            or type(delta) is not int or not -(1 << 63) <= delta < (1 << 63)
            or type(block[12][3]) is not int or block[12][3] != delta):
        return None
    for j in (3, 8, 13):
        if slots.get(block[j][3]) != mapping or slots.get(block[j+1][3]) != key:
            return None
    # No other edge may enter the skipped instructions.
    for j, (_, op, _, target) in enumerate(ops):
        if j != i + 1 and ("JUMP" in op or op == "FOR_ITER") and i < offsets.get(target, -1) < end:
            return None
    return end, delta


def _hoist_range_invariants(body, budget, targets=None, headers=None):
    """Move stable guarded reads and arithmetic out of simple counted loops."""
    if headers is None:
        headers = [pc for pc, row in enumerate(body) if row[0] == ST_RANGE_NEXT]
    if budget <= 0 or not headers:
        return
    from ._stencil_graph import reads as inputs_of
    from ._element_graph import LoopGraph
    if targets is None:
        targets = {row[5] for row in body if row[5] >= 0}
    # Visit from the end so an insertion never shifts an unvisited header.
    for i in reversed(headers):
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
            targets.clear()
            targets.update(row[5] for row in body if row[5] >= 0)
            budget -= 1
            if not budget:
                return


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
# Python BINARY_OP argument -> exact builtin operation in STENCIL_HELPERS.
_REF_BINARY = {
    0: 106,  # Add
    1: 107,  # And
    2: 108,  # FloorDivide
    3: 109,  # Lshift
    5: 110,  # Multiply
    6: 111,  # Remainder
    7: 112,  # Or
    9: 113,  # Rshift
    10: 114,  # Subtract
    11: 115,  # TrueDivide
    12: 116,  # Xor
}
ST_HELPER_REF_TUPLE = 117
ST_HELPER_REF_INT = 118
ST_HELPER_REF_FLOAT = 119
ST_HELPER_REF_HOLD = 120
_REF_COMPARE = {"<": 121, "<=": 122, "==": 123, "!=": 124, ">": 125, ">=": 126}
# Separate from the shared helper table, including private array copies.
ST_NATIVE_CALL = 256  # four arities, with or without a read-only array
ST_NATIVE_REPEAT = ST_NATIVE_CALL + 8
ST_NATIVE_BIND = 300  # Rebind A to B's current allocation.
ST_NATIVE_SAME = 301  # Store owner identity in D.
ST_NATIVE_ROW_EDIT = 302  # Owned row ends, data, and a four-word request.
ST_NATIVE_INT_FLOAT = 303  # Exact order of an integer relative to a double.
ST_NATIVE_TUPLE_INT = 304
ST_NATIVE_TUPLE_NESTED = 305
ST_NATIVE_TUPLE_FINISH = 306
ST_NATIVE_ROTATE = 307  # A owns the list, B holds [lo, hi), D is the split.
ST_NATIVE_SCALAR_HELPERS = frozenset((ST_HELPER_INT_POW, ST_NATIVE_INT_FLOAT, ST_NATIVE_FLOAT_MOD,
                                     ST_NATIVE_TUPLE_INT, ST_NATIVE_TUPLE_NESTED, ST_NATIVE_TUPLE_FINISH))
_SCAN_TABLES = {
    (kind, strided): {name: ST_NATIVE_REPEAT + 1 + group * len(_REDUCERS) + i
                      for i, name in enumerate(_REDUCERS)}
    for group, (kind, strided) in enumerate((
        (ST_ARG_I64_SEQ_RW, False), (ST_ARG_F64_SEQ_RW, False),
        (ST_ARG_I64_SEQ_RW, True), (ST_ARG_F64_SEQ_RW, True)))
}
ST_NATIVE_REDUCTIONS = _SCAN_TABLES[ST_ARG_I64_SEQ_RW, False]
ST_NATIVE_FLOAT_REDUCTIONS = _SCAN_TABLES[ST_ARG_F64_SEQ_RW, False]
ST_NATIVE_STRIDED_REDUCTIONS = _SCAN_TABLES[ST_ARG_I64_SEQ_RW, True]
ST_NATIVE_STRIDED_FLOAT_REDUCTIONS = _SCAN_TABLES[ST_ARG_F64_SEQ_RW, True]
ST_NATIVE_SCANS = {helper: (kind, 3 if strided else 2)
                   for (kind, strided), table in _SCAN_TABLES.items() for helper in table.values()}

# OSR value kinds (sync with _typed_stencil_rt.h)
ST_OSR_I64 = 0
ST_OSR_F64 = 1
ST_OSR_BOOL = 2
ST_OSR_PYOBJ = 3
ST_OSR_RANGE_ITER = 4
ST_OSR_LIST_ITER = 5

# Guard flags (sync with _typed_stencil_rt.h)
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
ST_GUARD_BOUNDED_FLOAT = 2097152
ST_GUARD_LINKED = 4194304
ST_RESUME_PAIR = 524288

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
_MATH_MOD_ATTRS = frozenset(_MATH_BUILTIN_BY_OBJ.values())

STENCIL_MAX_GGUARDS = 16

# Internal static types
_NUMBER_TAGS = {T_I64: 0, T_BOOL: 1, T_F64: 2}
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
T_F64_ARR_RW = "f64_arr_rw"
T_I64_ARR_RW = "i64_arr_rw"
T_I64_ROWS = "i64_rows"
T_OBJ_LIST = "obj_list"
T_OBJ_PTR = "obj_ptr"
T_SINGLE_LIST = "single_list"
T_EMPTY_LOCAL = "empty_local"
T_I64_PAIR = "i64_pair"
T_VTUP = "vtup"
T_UNPACK_CALL = "unpack_call"
T_PRODUCT = "fixed_product"
T_TOKEN = "identity_token"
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
# Float output codes 0 and 1..18 mean repr and fixed 0..17 places.
_PRINT_FLOAT_HEX = 19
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
T_MODULE = "module"
T_FLOAT_ISINT = "float_isint"
T_FLOAT_FROMHEX = "float_fromhex"
T_FLOAT_HEX = "float_hex"
T_HEX_VALUE = "hex_value"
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
T_SLICE_ARGS = "slice_args"
T_LIST_COPY = "list_copy"
T_REVERSE_SLICE = "reverse_slice"
T_REVERSE_PREFIX = "reverse_prefix"
T_JOINED_SLICES = "joined_slices"
T_SEQ_SLICE_ITER = "seq_slice_iter"
T_VSTR = "vstr"
T_VBYTES = "vbytes"
T_OCTETS = "octet_column"
T_CONST_VSTR = "const_vstr"
_PRIVATE_TEXT = (T_CONST_VSTR, T_TEXT_INPUT, T_TEXT_REPEAT)
T_CONST_VBYTES = "const_vbytes"
T_VSTR_SPLIT_STREAM = "vstr_split_stream"
T_VSTR_SPLIT_ITER = "vstr_split_iter"
T_DICT_VIEW = "dict_view"
T_DICT_ITER = "dict_iter"
T_SET_ITER = "set_iter"
T_ROW_REPEAT = "repeated_rows"
T_FIELD_ROW = "field_row"
T_FIELD_LIST = "field_list"
_ROW_WINDOWS = (T_SEQ_SLICE, T_FIELD_ROW)
T_ROW_BUILDER = "row_builder"
T_KEY = "string_key"
T_KEY_ARR = "string_key_array"
T_VDICT = "vdict"
T_VSET = "vset"
T_VDICT_VIEW = "vdict_view"
T_VDICT_ITER = "vdict_iter"
T_CONST_KWNAMES = "const_kwnames"
T_INTERPOLATION = "interpolation"
T_TEMPLATE = "template"
T_VOBJ_CLS = "vobj_cls"
T_VOBJ = "vobj"
T_SELF_FN = "self_fn"
T_RECEIVER = "receiver"
T_DIRECT_FN = "direct_fn"


def _len_local(ops, pos):
    """Return the local in a direct len(local) expression at a CALL site."""
    if (pos >= 2 and ops[pos][2] == 1 and ops[pos-2][1] == "LOAD_GLOBAL"
            and ops[pos-2][3] == "len" and ops[pos-1][1] == "LOAD_FAST"):
        return ops[pos-1][3]
    return None


class ClosedRecord:
    """A source-checked class layout used only by the closed script planner."""

    __slots__ = ("fields", "methods", "deleted")

    def __init__(self, fields, methods, deleted=frozenset()):
        self.deleted = deleted
        self.fields = fields
        self.methods = methods


class _InlineReturns:
    """Return edges belong to a function, even across nested loop bodies."""
    __slots__ = ("kind", "owner", "moves", "jumps")

    def __init__(self):
        self.kind = self.owner = None
        self.moves = []
        self.jumps = []

    def guard_none_edges(self, body):
        """A standalone helper reached a number after earlier None exits."""
        # These jumps still belong exclusively to None. A real None must
        # replay the script before any caller can read a numeric result.
        if not self.jumps or any(body[j][0] != ST_JMP or body[j][5] != -1 for j in self.jumps):
            return False
        for j in self.jumps:
            body[j][0] = ST_DEOPT
        self.jumps.clear()
        self.kind = None
        return True


class _RecordFields(list):
    """Keep the allocation site even when every field becomes a reference."""

    __slots__ = ("owner", "presence")

    def __init__(self, base, fields):
        self.presence = None
        self.owner = base
        super().__init__((None, base + i) for i in range(len(fields)))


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


def _slice_reads_safe(rows, births, reads, live_rows=()):
    """Every path to a borrowed read must reach its snapshot before a write.

    Run after inlining and fixing up jumps. A write after a read can reach
    the next iteration of that same read. A fresh slice on the way resets
    the proof, even when both sites are inside a larger loop.
    """
    if not reads:
        return True
    incoming = [[] for _ in rows]
    # Inlined helper calls and local rebindings can associate several
    # descriptors with the same allocation. Include all possible aliases
    # when checking writes, even if the bind occurs on a loop backedge.
    aliases = {}
    terminal = (ST_JMP, ST_DEOPT, ST_RET_NONE, ST_RET_BOOL, ST_RET_I64, ST_RET_F64, ST_RET_I64_PAIR)
    for pc, (op, a, b, _, imm, target) in enumerate(rows):
        if op == ST_CALL_HELPER and imm == ST_NATIVE_BIND:
            group = aliases.get(a, {a}) | aliases.get(b, {b})
            for slot in group:
                aliases[slot] = group
        if 0 <= target < len(rows):
            incoming[target].append(pc)
        if pc + 1 < len(rows) and op not in terminal:
            incoming[pc + 1].append(pc)
    for view, uses in reads.items():
        birth = births.get(view)
        if birth is None:
            return False
        base = view[1] * 8
        possible = aliases.get(base, {base})
        pending = list(uses)
        seen = {birth}
        while pending:
            pc = pending.pop()
            if pc in seen:
                continue
            seen.add(pc)
            op, a, b, _, imm, _ = rows[pc]
            if op == ST_CALL_HELPER and imm == ST_NATIVE_ROW_EDIT and b in possible and view not in live_rows:
                return False
            # Row projections are live references. Replacing an element does
            # not invalidate their bounds. Snapshots still require stability.
            if (a in possible and ((op < 0 and (op != ST_LOCAL_APPEND or view not in live_rows)) or op in (ST_INIT_FILL, ST_INIT_RANGE)
                                   or (op == ST_ARR_STORE and view not in live_rows)
                                   or (op == ST_CALL_HELPER and imm != ST_NATIVE_SAME
                                       and imm not in ST_NATIVE_SCANS))):
                return False
            if pc == 0:
                return False
            pending.extend(incoming[pc])
    return True


def _repeated_site(ops, index, end):
    """An enclosing loop can execute this allocation or call more than once."""
    offset = ops[index][0]
    return any(op.startswith("JUMP_BACKWARD") and target <= offset
               for _, op, _, target in ops[index:end])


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
        return _complete_loop(ops, start + 2, nested_indices)
    return _straight_line_consumer(ops, start)


def _complete_loop(ops, head, indices):
    """Branches may not skip the remaining outer iterations."""
    end = indices[ops[head][3]]
    backedge = False
    for _, op, _, value in ops[head + 1:end]:
        if op in ("RETURN_VALUE", "RAISE_VARARGS", "RERAISE", "STORE_ATTR", "STORE_SUBSCR"):
            return False
        target = indices.get(value, -1) if "JUMP" in op or op == "FOR_ITER" else None
        if target is not None and not head <= target < end:
            return False
        backedge = op == "JUMP_BACKWARD" and target == head
    return backedge


def _requires_full_traversal(item):
    """An eager comprehension must still raise errors past a lazy consumer's cutoff."""
    kind, state = item
    while kind in (T_MAP_STREAM, T_FILTER_STREAM, T_ENUM_STREAM, T_GENEXPR):
        kind, state = state[0 if kind == T_ENUM_STREAM else 1]
    return kind == T_LISTCOMP_STREAM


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

_MAX_STREAM_DEPTH = 8
_STREAM_TYPES = (
    T_GENEXPR, T_LISTCOMP_STREAM, T_ZIP_STREAM,
    T_ENUM_STREAM, T_MAP_STREAM, T_FILTER_STREAM,
)

_F64_ARRS = (T_F64_ARR_RO, T_F64_ARR_RW, T_F64_ARR_LOCAL)
_I64_ARRS = (T_I64_ARR_RO, T_I64_ARR_RW, T_I64_ARR_LOCAL)
# Logical element types survive copies and indexing. Only storage and
# scan dispatch share the integer layout for canonical zero/one values.
_BOOL_ARRS = (T_BOOL_ARR_RO, T_BOOL_ARR_LOCAL)
_ALL_ARRS = _F64_ARRS + _I64_ARRS + _BOOL_ARRS + (T_OCTETS,)
_LIST_KIND = {T_F64: T_F64_ARR_LOCAL, T_I64: T_I64_ARR_LOCAL, T_BOOL: T_BOOL_ARR_LOCAL}
_TUPLE_KIND = {T_F64: T_F64_ARR_RO, T_I64: T_I64_ARR_RO, T_BOOL: T_BOOL_ARR_RO}
_READONLY_ARRS = tuple(_TUPLE_KIND.values())
_LOCAL_ARRS = tuple(_LIST_KIND.values())
_WRITABLE_ARRS = (T_F64_ARR_RW, T_I64_ARR_RW) + _LOCAL_ARRS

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


def _prepare_stencil(code, require_loop, plan, *, map_comprehensions=False):
    """Recheck eligibility even when the instruction stream is available."""
    if not _eligible_stencil_code(code):
        return None

    if plan is not None and plan.code_ref() is not code:
        plan = None
    body = plan.body if plan is not None else None
    if body is None:
        decoded = plan.decode(code, _expand_bytecode) if plan is not None else _expand_bytecode(code)
        if not decoded[0] or decoded[2] is None:
            return None
        body = _BodyAnalysis(code, *decoded)
        if plan is not None:
            plan.body = body
    # These checks depend on the caller's policy, even for a cached body.
    if code.co_exceptiontable:
        if "LIST_APPEND" not in body.kinds and not (map_comprehensions and not body.kinds.isdisjoint(("MAP_ADD", "SET_ADD"))):
            return None
        if not body.kinds.isdisjoint(("PUSH_EXC_INFO", "CHECK_EXC_MATCH", "BEFORE_WITH",
                                      "WITH_EXCEPT_START", "SETUP_FINALLY")):
            return None
    return body if not require_loop or body.loop else None


_BORROWED_OPS = _PURE_BINARY | _PURE_UNARY | frozenset((
    ST_SEQ_NEXT, ST_RANGE_NEXT, ST_PYOBJ_SUBSCR_I64, ST_INIT_FILL, ST_JMP,
    ST_POLL_BREAKER, ST_RET_PYOBJ, ST_RET_BOOL, ST_RET_I64, ST_RET_F64,
    ST_RET_NONE, *_I_CMP.values(), *_F_CMP.values(),
))
_BORROWED_HELPERS = frozenset((
    ST_HELPER_REF_I64, ST_HELPER_REF_F64, ST_HELPER_LOCAL_APPEND, ST_HELPER_BOX_REFS,
    ST_HELPER_REF_GET, ST_HELPER_REF_FIELD, ST_HELPER_REF_INDIRECT, ST_HELPER_REF_ITEM,
    ST_HELPER_TO_BOOL_PYOBJ, *_REF_COMPARE.values(),
))
_BOXED_HELPERS = _BORROWED_HELPERS | frozenset((
    ST_HELPER_REF_TUPLE, ST_HELPER_REF_INT, ST_HELPER_REF_FLOAT,
    ST_HELPER_REF_HOLD, *_REF_BINARY.values(),
))


def _returns_selection(body, selected):
    """A numeric return would rebox an object selected by min or max."""
    # Slot reuse and control-flow joins can only enlarge the set. Follow
    # copies to a fixed point, including loop-carried values and inlining.
    copies = {}
    returns = set()
    for op, a, b, dest, _, _ in body:
        if op == ST_MOV:
            copies.setdefault(dest, []).append(a)
        elif op in (ST_RET_I64, ST_RET_F64):
            returns.add(a)
        elif op == ST_RET_I64_PAIR:
            returns.update((a, b))
    return not _source_closure(returns, copies).isdisjoint(selected)


def _borrowed_accesses(body, specs, *, boxed, boxed_loop):
    """Prove borrowed lifetimes before changing any guards or reference holds."""
    allowed = _BOXED_HELPERS if boxed else _BORROWED_HELPERS
    indexed, direct = set(), set()
    items, holds = set(), []
    for row in body:
        op, src, _, dst, helper, _ = row
        if op == ST_CALL_HELPER:
            if helper not in allowed:
                return False
            if helper == ST_HELPER_REF_GET:
                indexed.add(src)
            elif boxed_loop and helper == ST_HELPER_REF_HOLD:
                holds.append(row)
        elif op not in _BORROWED_OPS:
            return False
        elif op == ST_SEQ_NEXT:
            direct.add(src)
            items.add(dst)
        elif op == ST_PYOBJ_SUBSCR_I64:
            direct.add(src)

    # The guard may accept a dictionary only when all accesses go through
    # the owner slot. A direct read needs contiguous sequence storage.
    for i, kind, slot in specs:
        if kind == ST_ARG_REF_SEQ_RO and (slot + 2) * 8 in indexed and slot * 8 not in direct:
            specs[i] = i, ST_ARG_REF_INDEX_RO, slot
    if holds:
        # Sequence elements stay alive through the input. A destination
        # that can also own a temporary must retain every reference hold.
        owned = {row[3] for row in holds if row[1] not in items}
        for row in holds:
            if row[3] not in owned:
                row[0], row[4] = ST_MOV, 0
    return True


def _update_codes(code, guards):
    """Record helper identities in the same order the adapter validates."""
    helpers = tuple(v.__code__ for _, v in guards if type(v) is FunctionType)
    return (code, *helpers) if helpers else (code, None)


# Optional compiler audit hook. No instrumentation in the generated program.
_direct_site = None


def _compile_stencil_impl(fn, code, decoded, frame, signature, allow_vdict, batch=None, *,
                          pack_records=(), direct_calls=None, private_lists=False, standalone=False, builders=None,
                          unpacked=(), widen=True, numeric_input=False, boxed=False, loop_joins=None, private_names=None):
    """Each attempt owns its type information and emitted instructions."""
    ops, offset_to_idx, ret_pc = decoded.ops, decoded.offsets, decoded.ret_pc

    def closed_locals(body, rows):
        if not standalone or not body.co_cellvars:
            return rows
        from ._stencil_liveness import stable_cells
        return stable_cells(rows, body.co_cellvars, body.co_varnames[:body.co_argcount])

    ops = closed_locals(code, ops)
    if not ops:
        return None
    typed_lists = private_lists or direct_calls is not None
    inline_codes = {} if private_lists else None
    # Nested calls are confined to a closed program. The hosted guards
    # currently account for just one missing Python frame.
    inline_limit = 8 if standalone else (1 if private_lists else 2)
    active_helpers = set() if standalone else None
    private_containers = _LOCAL_ARRS + (T_EMPTY_LOCAL,)
    if standalone:
        from . import _stencil_products as products
        from ._native_driver import (CAPTURE_OUTPUT, ROW_INTRINSICS, ROW_COPIES, SHA256_HEX,
                                     SORTED_COUNTS, TUPLE_INTRINSICS)
        # A resolved function stays in the compiler. Its call still goes
        # through guard_helper, including the active-call and namespace checks.
        private_containers += (T_USER_FN,)
        private_containers += (T_PRODUCT, T_TOKEN, T_NONE, T_VTUP, T_NUMBER, T_NUMBERS, T_OCTETS)
        private_containers += (T_VDICT, T_VSET, T_VOBJ, T_RECORDS, T_KEY_ARR, T_ROWS,
                               T_ROW_REPEAT, T_RANGE, T_RANGE_STEP) + _ROW_WINDOWS + _PRIVATE_TEXT + _READONLY_ARRS
    arg_names = tuple(unpacked) or code.co_varnames[:code.co_argcount]
    nargs = len(arg_names)
    has_heap_writes = decoded.heap_writes

    arg_kinds, field_names, callable_map = signature
    boxed_loop = boxed and not unpacked
    references = boxed or ST_ARG_REF_SEQ_RO in arg_kinds
    layouts = field_names if isinstance(field_names, dict) else {}
    visible = decoded.caller_writes(arg_kinds, arg_names, references=references, layouts=len(layouts))
    if visible is None or (references and typed_lists):
        return None
    if references:
        layouts = {}
        fields = dict.fromkeys(value for _, op, arg, value in ops
                               if op == "LOAD_ATTR" and not arg & 1)
        if "any" in code.co_names or "all" in code.co_names:
            for child, _ in decoded.nested(code):
                fields.update(dict.fromkeys(child.co_names))
        field_names = tuple(fields)
    none_slot = None
    obj_sources = {}
    pair_masks = set()
    if layouts:
        field_names = tuple(name for fields, _ in layouts.values() for name in fields)
    if len(field_names) > STENCIL_MAX_FIELDS:
        return None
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
        elif kind == ST_ARG_RANGE:
            s = alloc_slot(3)
            if s is None:
                return None
            local_slot[nm] = (s, s + 2)
            local_type[nm] = T_RANGE_STEP
            arg_specs.append((i, kind, s))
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
        elif kind in (ST_ARG_PYOBJ, ST_ARG_RECEIVER):
            s = alloc_slot(1)
            if s is None:
                return None
            local_slot[nm] = s
            local_type[nm] = T_RECEIVER if kind == ST_ARG_RECEIVER else T_REF if references else T_PYOBJ
            arg_specs.append((i, kind, s))
        else:
            return None

    has_caller_mut = bool(visible)
    caller_mut_slots = {arg_specs[i][2] for i in visible} if visible else ()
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
    resume_pc = decoded.resume_pc

    # Constant pool: (typ, bits) -> slot (initialized once in prologue!)
    const_slots = {}
    const_inits = []
    boxed_constants = {} if references else None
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
                elif st_t in (T_COMPLEX, T_I64_PAIR, T_NUMBER):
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
    linked = {}
    plain_records = set()
    deferred_lists = []
    dirty_field_mask = 0
    local_arr_slots = []
    join_tags = {}
    boxed_returns = []
    boxed_appends = set()
    widened = []
    # A first append can happen through another local or an inlined
    # parameter. All such names refer to the same descriptor slot.
    empty_list_types = {} if typed_lists else None
    record_lists = {} if standalone else None
    # array.array shares a numeric buffer with lists but has a different repr.
    array_objects = set() if standalone else None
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

    # Bindable pairs are logical descriptors, distinct from constructor sites.
    # Initialize each once per invocation even if its first store is conditional.
    alias_slots = {} if standalone else None
    # A selected numeric owner can hold compact words or tagged pairs.
    # Keep this metadata with its binding across inlined calls.
    owner_tags = {}
    paired = len(_NUMBER_TAGS)
    carried_numbers = {}

    def add_local_array(slot, element):
        # The hosted adapter needs just the base slot. The standalone linker
        # also verifies the element type at each borrowed call boundary.
        if not typed_lists:
            local_arr_slots.append(slot)
        else:
            kind = ST_ARG_F64_SEQ_RW if element == T_F64 else ST_ARG_I64_SEQ_RW
            local_arr_slots.append((slot, kind))

    synth_fb = {}
    extra_fbs = {}
    synth_calls = {}  # bytecode_offset -> callable obj (for Tier-2 higher-order specialization)
    seq_subscrs = []  # (bytecode_offset, py_arg_slot, is_store)
    slot_to_py_arg = {st_s: py_s for py_s, kind, st_s in arg_specs
                      if kind in (ST_ARG_F64_SEQ_RO, ST_ARG_F64_SEQ_RW, ST_ARG_I64_SEQ_RO, ST_ARG_I64_SEQ_RW, ST_ARG_OBJ_F64_LIST, ST_ARG_PYOBJ_LIST)}
    row_sources = {slot: source for source, kind, slot in arg_specs if kind == ST_ARG_I64_ROWS}
    selected_scalars = []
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

    def inline_target(target, budget):
        if target is fn:
            return False
        if (standalone and type(target) is FunctionType
                and (target.__code__.co_exceptiontable or target.__code__.co_cellvars)):
            # The closed planner has excluded user handlers. Apply the
            # entry compiler's PEP 709 cleanup checks to helpers as well.
            body = target.__code__
            return (target.__globals__ is fn_globals
                    and len(body.co_code) <= budget and _prepare_stencil(body, False, None, map_comprehensions=True) is not None)
        if not _is_inlineable_fn(target, budget):
            return False
        if target.__globals__ is fn_globals:
            return True
        # A foreign body must never resolve globals in the caller's namespace.
        # Private or writable plans carry a different dependency contract.
        if standalone or typed_lists or has_caller_mut or batch is not None:
            return False
        body = target.__code__
        if any(type(value) is type(body) for value in body.co_consts):
            return False
        linked.setdefault(target, (target, body, target.__defaults__))
        return True

    def add_gguard(name, obj):
        prev = global_guards.get(name)
        if prev is not None:
            return prev is obj
        if len(global_guards) >= STENCIL_MAX_GGUARDS:
            return False
        global_guards[name] = obj
        return True

    def _const_to_typed(dv):
        if standalone and dv is None:
            return T_NONE, -1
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

    def _bind_args(pnames, defs, args_list, kwn, posonly=0):
        # The caller already owns an ordered list of evaluated arguments.
        count = len(pnames)
        if kwn is None and len(args_list) == count:
            return args_list
        if defs is None:
            defs = ()
        elif type(defs) is not tuple:
            # CPython reads tuple storage directly, bypassing user hooks.
            defs = tuple.__getitem__(defs, slice(-count, None))
        # Defaults align from the right even after __defaults__ is replaced.
        defaults = dict(zip(reversed(pnames), reversed(defs))) if defs else {}
        keywords = ()
        if kwn:
            split = len(args_list) - len(kwn)
            keywords = zip(kwn, args_list[split:])
            args_list = args_list[:split]
        bound = bind_arguments(pnames, count, posonly, defaults, args_list, keywords,
                               varargs=False, varkw=False, convert_default=_const_to_typed)
        if bound is None:
            return None
        return [bound[0][name] for name in pnames]

    def guard_helper(name, target, recursive=None):
        """Direct calls and stream callbacks must prove the same binding."""
        if name is not None and not add_gguard(name, target):
            return False
        if not private_lists:
            return True
        return ((name is not None or standalone)
                and not (standalone and target in active_helpers and recursive is None)
                and target.__builtins__ is fn.__builtins__
                and (target.__defaults__ is None or standalone and name is None)
                and target.__kwdefaults__ is None
                and (name is None or inline_codes.setdefault(name, target.__code__) is target.__code__))

    def add_mguard(mod, attr, obj):
        key = (mod, attr)
        prev = mguards.get(key)
        if prev is not None:
            return prev is obj
        if len(mguards) >= STENCIL_MAX_GGUARDS:
            return False
        mguards[key] = obj
        return True

    # Live helpers can change between attempts using the same plan. Share
    # only their raw decode within this lowering, before binding any globals.
    helper_bodies = []

    def inline_body(target, body):
        """Resolve foreign globals against their owning module on a private copy."""
        for code_obj, raw in helper_bodies:
            if code_obj is body:
                break
        else:
            raw = decoded.inline(body)
            # Allow alternating helpers without retaining every callee.
            if len(helper_bodies) == 2:
                del helper_bodies[0]
            helper_bodies.append((body, raw))
        rows, offsets, ret = raw
        rows = closed_locals(body, rows)
        if not rows or target not in linked or opcode.opmap["LOAD_GLOBAL"] not in body.co_code[::2]:
            return rows, offsets, ret
        name = target.__module__
        module = sys.modules.get(name) if type(name) is str else None
        if (type(module) is not type(sys) or vars(module) is not target.__globals__
                or any(type(key) is not str for key in vars(module))):
            return None, None, None
        rows = list(rows)
        for i, (off, op, arg, name) in enumerate(rows):
            if op != "LOAD_GLOBAL":
                continue
            value = vars(module).get(name)
            if type(value) is int or type(value) is float:
                kind = "LOAD_CONST"
            elif type(value) is FunctionType or type(value) is type(sys):
                kind = "LOAD_IMPORTED"
            else:
                # Unresolved names and builtins need their own namespace guards.
                return None, None, None
            if not add_mguard(module, name, value):
                return None, None, None
            rows[i] = off, kind, arg, value
        return rows, offsets, ret

    body_ir = []
    vobj_mutated_slots = set()
    vobj_aliased_slots = set()
    private = decoded.local_uses() if allow_vdict and not has_caller_mut and not standalone else None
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
        if kind == T_TEXT_INPUT:
            return T_CHAR
        if kind == T_REF_SEQ:
            return T_REF
        if kind == T_KEY_ARR:
            return T_KEY
        if kind in _BOOL_ARRS:
            return T_BOOL
        return T_F64 if kind in _F64_ARRS else T_I64

    has_float_ctx_outer = any(type(c) is float for c in code.co_consts)
    # Integer counter writes stay integral even in a floating context.
    object_key_writes = {local_slot[name] for name in decoded.local_uses().writes
                         if local_type.get(name) == T_PY_DICT} if has_caller_mut else ()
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

    slice_starts = {}
    slice_reads = {}
    row_snapshots = set()
    # Exclusive end offsets plus one typed column. Equal offsets encode
    # empty rows. Descriptors are private to the current invocation.
    row_layouts = {}
    tuple_rows = set()
    live_rows = {}  # view -> row ordinal, distinct even for adjacent empty rows
    row_owners = {}
    resized_rows = set()
    row_refreshes = {}
    row_cursors = []

    def row_bounds(base, pos, start, stop, zero, one, end):
        # Relative ordinals survive edits of earlier rows. Only the first
        # row lacks an immediately preceding end offset.
        return [
            [ST_ARR_LOAD, base*8, pos*8, stop*8, 0, -1],
            [ST_MOV, zero*8, 0, start*8, 0, -1],
            [ST_BR_IEQ, pos*8, zero*8, 0, 0, end],
            [ST_ISUB, pos*8, one*8, start*8, 0, -1],
            [ST_ARR_LOAD, base*8, start*8, start*8, 0, -1],
        ]

    def use_bounds(view):
        # Defer refresh insertion until all inlined writes and backedges
        # are known. Read-only owners pay no extra runtime instructions.
        if view in live_rows and view[0] in _LOCAL_ARRS:
            row_refreshes.setdefault(len(body_ir), []).append(view)

    def observe_slice(view, pc):
        # An immutable tuple's descriptor can still be rebound.
        if standalone:
            slice_reads.setdefault(view, []).append(pc)

    range_inputs = ST_ARG_RANGE in arg_kinds
    range_types = (T_RANGE, T_RANGE_STEP) if standalone or range_inputs else (T_RANGE,)
    nested_sources = (T_ROWS, T_RECORDS, T_ROW_REPEAT, T_PRODUCT) if standalone else ()
    stream_sources = range_types + _STREAM_TYPES + nested_sources + ((T_SEQ_SLICE_ITER, T_NUMBERS) if standalone else ())
    iter_sources = stream_sources + (T_STR_ITER, T_SEQ_ITER, T_OBJ_ITER)

    body_cleanups = []

    def finish_child(result):
        # A yielding child can call into its parent during lowering.
        # Once it returns, keep only the enclosing emitters alive.
        release = body_cleanups.pop()
        release()
        return result

    def compile_body(c_ops, c_off_to_idx, c_local_slot, c_local_type, *,
                     depth=0, fb_dict=None, record_be=True, inline_ret_slot=None,
                     yield_cb=None, freevars=None,
                     idx_start=0, idx_end=None, init_stack=(), scope_start=None,
                     continue_op=None, outer_jump_cb=None, returns=None,
                     is_genexpr=False, truth_only=False, row_builders=None, recursive=None, scope_code=code):
        nonlocal guard_flags, dirty_field_mask, ret_pc

        def release_body():
            # One cell per recursive helper group breaks the cycles that
            # otherwise keep this attempt's guards and inputs alive.
            nonlocal retain_source, constant_fields, condition, scalar_cast, select_fields, emit_iterable_reduce
            retain_source = constant_fields = condition = scalar_cast = select_fields = emit_iterable_reduce = None

        body_cleanups.append(release_body)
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
        owns_returns = returns is None
        if owns_returns:
            returns = _InlineReturns()
        owner_joins = {}
        stack = None

        hosted_lists = private_lists and not standalone
        fresh_lists = {}
        fresh_column = None
        repeated_owners = {} if standalone else None
        bindings = {} if standalone else None
        alias_locals = {}
        guards = {}
        guard_slots = {}
        rebound = set()
        whole_body = idx_start == 0 and idx_end == len(c_ops)
        namespace = private_names if private_names and not depth and whole_body else ()
        module_result = None
        writes = {}
        if standalone and whole_body:
            scope_start = len(body_ir)
            rebound, writes = products.layout_hints(c_ops, c_local_type, fn_globals, inline_limit - depth)
            from ._stencil_liveness import assignment_guards, share_checked_exit
            c_ops = share_checked_exit(c_ops, c_off_to_idx)
            guards = assignment_guards(c_ops, c_off_to_idx, c_local_slot, namespace)
            if guards is None:
                return False, None

        def add_sequence(slot, element):
            add_local_array(slot, element)
            if standalone and _repeated_site(c_ops, idx, idx_end):
                repeated_owners[slot] = idx

        def private_map_target(idx, *, is_set=False):
            if idx + 1 >= idx_end or c_ops[idx + 1][1] not in ("STORE_FAST", "STORE_NAME", "STORE_GLOBAL", "STORE_DEREF"):
                return False
            # Closed programs can share a handle but cannot publish a map
            # or expose the iteration order of a set.
            name = c_ops[idx + 1][3]
            return standalone or (depth == 0 and private is not None and name in private.private_maps
                                  and not (is_set and name in private.iterated))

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

        def copy_scalar(source):
            dest = alloc_slot()
            if dest is not None:
                emit(ST_MOV, sa=source, sd=dest)
            return dest

        def require_nonzero(slot):
            zero = get_const_slot(T_I64, 0)
            if zero is None:
                return False
            ready = emit(ST_BR_INE, sa=slot, sb=zero)
            emit(ST_DEOPT)
            body_ir[ready][5] = len(body_ir)
            return True

        def alias_pair(kind):
            if len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                return None
            base = alloc_slot(2)
            zero = get_const_slot(T_I64, 0)
            if base is None or zero is None:
                return None
            add_local_array(base, element_kind(kind))
            alias_slots[base] = zero
            return base

        def retain_owner(kind, slot):
            if not alias_slots or slot not in alias_slots:
                return slot
            saved = alias_pair(kind)
            if saved is not None:
                emit(ST_CALL_HELPER, sa=saved, sb=slot, imm=ST_NATIVE_BIND)
                if slot in owner_tags:
                    tag, mixed = owner_tags[slot]
                    code = copy_scalar(tag)
                    if code is None:
                        return None
                    owner_tags[saved] = code, mixed
            return saved

        def retain_source(item, level=0):
            # An iterator owns the object selected at construction. Keep
            # mutations visible when its original variable is later rebound.
            # Adapters nest independently of the user-function inline budget.
            if level >= _MAX_STREAM_DEPTH:
                return None
            kind, value = item
            if kind == T_RANGE_STEP:
                # range validates step on construction, even if a later
                # branch skips consumption or an earlier zip input is empty.
                step = value[1]
                if not i64_const_val.get(step) and (not standalone or not require_nonzero(step)):
                    return None
            if kind in _ALL_ARRS + (T_NUMBERS,):
                value = retain_owner(kind, value)
                return None if value is None else (kind, value)
            if kind == T_SEQ_ITER:
                typ, slot, cursor = value
                slot = retain_owner(typ, slot)
                return None if slot is None else (kind, (typ, slot, cursor))
            if kind in (T_MAP_STREAM, T_FILTER_STREAM, T_ENUM_STREAM):
                source = retain_source(value[0 if kind == T_ENUM_STREAM else 1], level + 1)
                if source is None:
                    return None
                if kind == T_ENUM_STREAM:
                    start = copy_scalar(value[1])
                    return None if start is None else (kind, (source, start))
                return kind, (value[0], source)
            if kind == T_ZIP_STREAM:
                inputs = tuple(retain_source(v, level + 1) for v in value)
                return None if None in inputs else (kind, inputs)
            if kind == T_GENEXPR:
                source = retain_source(value[1], level + 1)
                if source is None:
                    return None
                value[1] = source
            return item

        def previous_binding(name):
            # A read can precede its first textual store on the next
            # traversal of a loop. Infer only the layout from a chain of
            # direct assignments. The guard proves existence at runtime
            # and every actual store must still agree with that layout.
            seen = set()
            pending = [name]
            while pending:
                candidate = pending.pop()
                if candidate in seen:
                    continue
                seen.add(candidate)
                kind = c_local_type.get(candidate)
                if kind in (T_I64, T_F64, T_BOOL):
                    dest = alloc_slot()
                    if dest is None:
                        return False
                    c_local_slot[name], c_local_type[name] = dest, kind
                    return True
                if kind in _LOCAL_ARRS + _READONLY_ARRS:
                    dest = alias_pair(kind)
                    if dest is None:
                        return False
                    c_local_slot[name] = alias_locals[name] = dest
                    c_local_type[name] = kind
                    return True
                for pc in range(idx + 1, idx_end):
                    if (c_ops[pc][1] == "STORE_FAST" and c_ops[pc][3] == candidate
                            and c_ops[pc - 1][1] in ("LOAD_FAST", "LOAD_FAST_CHECK")):
                        pending.append(c_ops[pc - 1][3])
            return False

        def choice_slot(variable=True):
            dest = alias_pair(T_NUMBERS)
            tag = alloc_slot()
            if dest is None or tag is None:
                return None
            owner_tags[dest] = tag, variable
            return dest

        def bind_owner(dest, kind, source):
            # Every incoming edge updates identity and layout together.
            if dest in owner_tags:
                if kind not in _LOCAL_ARRS + (T_NUMBERS,) or source in array_objects:
                    return False
                tag = owner_tags[dest][0]
                if source in owner_tags:
                    emit(ST_MOV, sa=owner_tags[source][0], sd=tag)
                else:
                    code = paired if kind == T_NUMBERS else _NUMBER_TAGS[element_kind(kind)]
                    emit(ST_CONST_I64, sd=tag, imm=code)
            emit(ST_CALL_HELPER, sa=dest, sb=source, imm=ST_NATIVE_BIND)
            return True

        def bind_sequence(name, kind, source):
            # Store the object, not the location of a variable that may
            # subsequently refer to a different generation.
            if source in array_objects:
                return False
            dest = alias_locals.get(name)
            if dest is None:
                if name in c_local_slot:
                    return False
                # For a branch-local binding, inspect the other known
                # sources before fixing the representation of the join.
                dynamic = kind == T_NUMBERS or (kind in _LOCAL_ARRS and name in rebound and any(
                    c_ops[i-1][1] == "LOAD_FAST"
                    and c_local_type.get(c_ops[i-1][3]) in _LOCAL_ARRS + (T_NUMBERS,)
                    and c_local_type[c_ops[i-1][3]] != kind
                    for i in range(idx+1, idx_end) if c_ops[i][1] == "STORE_FAST" and c_ops[i][3] == name))
                if loop_joins and kind in _LOCAL_ARRS and (T_NUMBERS, scope_code, name) in loop_joins:
                    dynamic = True
                dest = choice_slot() if dynamic else alias_pair(kind)
                if dest is None:
                    return False
                alias_locals[name] = dest
                c_local_slot[name], c_local_type[name] = dest, T_NUMBERS if dynamic else kind
            elif ((dest not in owner_tags and c_local_type.get(name) != kind)
                  or c_local_slot.get(name) != dest):
                # A call on a backedge may produce a different numeric
                # layout from its seed. Retry from the beginning so even
                # the first read observes the tag of the current owner.
                if (loop_joins is not None and whole_body and name in rebound
                        and c_local_type.get(name) in _LOCAL_ARRS and kind in _LOCAL_ARRS + (T_NUMBERS,)
                        and _repeated_site(c_ops, idx, idx_end)):
                    loop_joins.add((T_NUMBERS, scope_code, name))
                return False
            if dest == source:
                return True
            # A later assignment target can still need the old object,
            # as in a simultaneous swap. Never redirect an active cursor.
            saved = None
            for j, (t, v) in enumerate(stack):
                if t in _ALL_ARRS + (T_NUMBERS,):
                    if v == dest:
                        if saved is None:
                            saved = retain_owner(t, dest)
                            if saved is None:
                                return False
                        stack[j] = t, saved
                elif t not in (T_RANGE, T_RANGE_STEP, T_I64, T_F64, T_BOOL,
                               T_LISTCOMP_BUILD, T_NONE) + nested_sources:
                    return False
            return bind_owner(dest, kind, source)

        def fixed_product(items, mutable):
            # A construction inside a backedge could overwrite surviving
            # fields from a previous iteration of the same allocation site.
            if _repeated_site(c_ops, idx, idx_end):
                return None
            if alias_slots and not (idx + 1 < idx_end and c_ops[idx + 1][1] == "RETURN_VALUE"
                                    and not depth):
                # A later rebinding of a variable must not update an
                # already constructed tuple or list containing its value.
                captured = []
                for t, v in items:
                    if t in _ALL_ARRS + (T_NUMBERS,):
                        v = retain_owner(t, v)
                        if v is None:
                            return None
                    captured.append((t, v))
                items = captured
            fields = products.snapshot(items, copy_scalar)
            if fields is None:
                return None
            return T_PRODUCT, products.Product(mutable, fields)

        def product_slice(product, slots):
            if any(s is not None and s not in i64_const_val for s in slots):
                return None
            bounds = slice(*(i64_const_val.get(s) for s in slots))
            if bounds.step == 0:
                return None
            return fixed_product(product.fields[bounds], product.mutable)

        def constant_fields(values):
            # CPython folds literal rows into a single nested constant.
            # Immutable fields may point directly at the constant slots.
            fields = []
            for x in values:
                if x is None:
                    fields.append((T_NONE, -1))
                elif type(x) is tuple and 0 < len(x) <= STENCIL_MAX_FIELDS:
                    row = constant_fields(x)
                    if row is None:
                        return None
                    fields.append((T_PRODUCT, products.Product(False, row)))
                else:
                    if type(x) not in (int, float, bool) or type(x) is int and not -(1 << 63) <= x < (1 << 63):
                        return None
                    kind = T_F64 if type(x) is float else T_BOOL if type(x) is bool else T_I64
                    slot = (get_const_slot(T_F64, _f64_bits(x)) if kind == T_F64
                            else get_const_slot(T_I64, _i64_bits(x)))
                    if slot is None:
                        return None
                    fields.append((kind, slot))
            return tuple(fields)

        def needs_tags(element, target=None):
            # Select a layout at construction, before any aliases escape.
            # Hints do not authorize a store or change a payload's type.
            if element == T_NUMBER:
                return True
            pc = idx + 1 if target is None else target
            if not writes or pc >= idx_end or c_ops[pc][1] != "STORE_FAST":
                return False
            kinds = writes.get(c_ops[pc][3])
            return bool(kinds and (len(kinds) != 1 or element not in kinds))

        def numeric_words(item):
            if item is None:
                return alloc_slot(), alloc_slot()
            kind, value = item
            if kind == T_NUMBER:
                return value
            if kind in _NUMBER_TAGS:
                return value, get_const_slot(T_I64, _NUMBER_TAGS[kind])
            return None, None

        def append_number(base, item):
            raw, tag = numeric_words(item)
            if None in (raw, tag):
                return False
            emit(ST_LOCAL_APPEND, sa=base, sb=tag)
            emit(ST_LOCAL_APPEND, sa=base, sb=raw)
            return True

        def copy_sequence(kind, base, copies=None):
            if kind == T_NUMBERS and base in owner_tags:
                # Only a copy may change representation after aliases escape.
                packed = pack_stream((kind, base), tagged=True)
                if packed is None:
                    return None
                base = packed[1]
                if copies is None:
                    return base
            if len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                return None
            dest = alloc_slot(2)
            zero = get_const_slot(T_I64, 0)
            if dest is None or zero is None:
                return None
            add_sequence(dest, T_I64 if kind == T_NUMBERS else element_kind(kind))
            emit(ST_INIT_FILL, sa=dest, sb=zero, sd=zero)
            if copies is None:
                emit(ST_LOCAL_COPY, sa=dest, sb=base)
            else:
                emit(ST_LOCAL_REPEAT, sa=dest, sb=base, sd=copies)
            return dest

        def convert_sequence(kind, base, mutable, *, transfer=False):
            # A shallow copy owns scalar fields but keeps nested owners.
            # A named mutable input must never lend storage to a snapshot.
            if mutable and kind in _ALL_ARRS and needs_tags(element_kind(kind)):
                return pack_stream((kind, base), tagged=True)
            if kind == T_PRODUCT:
                if mutable and needs_tags(None) and all(t in _NUMBER_TAGS for t, _ in base.fields):
                    return numeric_list(base.fields)
                if not base.mutable and not mutable:
                    return kind, base
                return fixed_product(base.fields, mutable)
            if not mutable and kind in _READONLY_ARRS:
                return kind, base
            if not transfer or base in array_objects:
                base = copy_sequence(kind, base)
                if base is None:
                    return None
            if kind == T_NUMBERS:
                return (kind, base) if mutable else None
            return (_LIST_KIND if mutable else _TUPLE_KIND)[element_kind(kind)], base

        def mixed_owner():
            # A fixed product supports static slices, tuple conversion and
            # unpacking without a heap descriptor. Retain it for those
            # consumers unless a write requires variable element types.
            if needs_tags(None):
                return True
            if len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                return False

            def fixed_use(i):
                _, op, _, value = c_ops[i + 1]
                return (op == "UNPACK_SEQUENCE" or op == "LOAD_CONST" and isinstance(value, slice)
                        or i + 4 < idx_end and c_ops[i+4][1:3] == ("BUILD_SLICE", 3)
                        or op == "CALL" and i and c_ops[i-1][1::2] == ("LOAD_GLOBAL", "tuple"))

            if idx + 1 >= idx_end or c_ops[idx+1][1] != "STORE_FAST":
                return idx + 1 >= idx_end or not fixed_use(idx)
            name = c_ops[idx+1][3]
            return not any(c_ops[i][1] in ("LOAD_FAST", "LOAD_FAST_CHECK") and c_ops[i][3] == name
                           and fixed_use(i) for i in range(idx + 2, idx_end - 1))

        def array_seed_call():
            # After popping a literal, only the resolved constructor and
            # typecode may intervene before its immediate consumption.
            return (len(stack) >= 2 and stack[-2] == (T_GLOBAL, "array")
                    and idx + 1 < idx_end and c_ops[idx + 1][1:3] == ("CALL", 2))

        def literal_list(items):
            if array_seed_call():
                return T_FIELD_LIST, items
            return numeric_list(items)

        def numeric_list(items):
            # CPython builds a literal either from evaluated operands or by
            # extending a fresh list with a constant tuple. Use one owner
            # for both forms and never coerce the individual element types.
            kind = items[0][0]
            uniform = kind in _LIST_KIND and all(t == kind for t, _ in items)
            if not uniform and all(t in _LIST_KIND for t, _ in items):
                # Rows consumed by an enclosing append already have a
                # column layout. They never need independent descriptors.
                if (idx + 1 < idx_end and (c_ops[idx + 1][1] == "LIST_APPEND"
                                          or (c_ops[idx + 1][1:3] == ("CALL", 1)
                                              and _repeated_site(c_ops, idx, idx_end)))):
                    return T_FIELD_LIST, tuple(items)
                # A mutable numeric list can be selected or returned by
                # reference. Give it one owner before any aliases escape.
                if not mixed_owner():
                    return fixed_product(items, True)
                kind = T_NUMBER
            if (needs_tags(kind) or any(t == T_NUMBER for t, _ in items)) and all(
                    t in _NUMBER_TAGS or t == T_NUMBER for t, _ in items):
                if len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                    return None
                base = alloc_slot(2)
                zero = get_const_slot(T_I64, 0)
                if base is None or zero is None:
                    return None
                add_sequence(base, T_I64)
                emit(ST_INIT_FILL, sa=base, sb=zero, sd=zero)
                if not all(append_number(base, item) for item in items):
                    return None
                return T_NUMBERS, base
            if not uniform:
                return fixed_product(items, True)
            return numeric_column(kind, items)

        def numeric_column(kind, items):
            if (len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS
                    or len(body_ir) + len(items) >= STENCIL_MAX_INSTS):
                return None
            base = alloc_slot(2)
            length = len(items)
            # All operands have already been evaluated. Compare slot
            # identities so +0.0 and -0.0 remain distinct. Avoid a planning
            # pass when even a separate ordinal per item fits physically.
            if private_lists and length and next_slot + length > STENCIL_MAX_SLOTS:
                length, first = _column_fill(items, const_slots)
            else:
                first = items[0][1] if items else None
            count = get_const_slot(T_I64, length)
            if base is None or count is None:
                return None
            add_sequence(base, kind)
            emit(ST_INIT_FILL, sa=base, sb=count, sd=count if first is None else first)
            for position, (_, value) in enumerate(items):
                if position >= length:
                    emit(ST_LOCAL_APPEND, sa=base, sb=value)
                elif value != first:
                    ordinal = get_const_slot(T_I64, position)
                    if ordinal is None:
                        return None
                    emit(ST_ARR_STORE, sa=base, sb=ordinal, sd=value)
            return _LIST_KIND[kind], base

        def array_constructor(args):
            if args[0][0] != T_CONST_VSTR:
                return None
            element = {"d": T_F64, "q": T_I64}.get(args[0][1])
            if element is None:
                return None
            # Comprehensions and repeated lists already own storage. Only
            # an exact layout can transfer without another traversal.
            if len(args) == 2 and args[1][0] != T_FIELD_LIST:
                return args[1] if args[1][0] == _LIST_KIND[element] else None
            # A literal has evaluated every field, in order. Convert into
            # independent slots before allocating its sole numeric owner.
            fields = []
            for kind, slot in args[1][1] if len(args) == 2 else ():
                if kind not in (T_I64, T_BOOL, T_F64) or (element == T_I64 and kind == T_F64):
                    return None
                if kind != element:
                    _, slot = scalar_cast("float" if element == T_F64 else "int", kind, slot, callback=True)
                    if slot is None:
                        return None
                fields.append((element, slot))
            return numeric_column(element, fields)

        def last_ordinal(start, step):
            """Last zero-based index of a stepped range. Negative means empty."""
            zero, one, ordinal = get_const_slot(T_I64, 0), get_const_slot(T_I64, 1), alloc_slot()
            if None in (zero, one, ordinal):
                return None
            emit(ST_ISUB, sa=start + 1, sb=start, sd=ordinal)
            negative = emit(ST_BR_ILT, sa=step, sb=zero)
            emit(ST_ISUB, sa=ordinal, sb=one, sd=ordinal)
            divide = emit(ST_JMP)
            body_ir[negative][5] = len(body_ir)
            emit(ST_IADD, sa=ordinal, sb=one, sd=ordinal)
            body_ir[divide][5] = len(body_ir)
            emit(ST_IFLOORDIV, sa=ordinal, sb=step, sd=ordinal)
            return ordinal

        def range_length(kind, bounds):
            # Checked arithmetic retries in Python when len() does not fit
            # Py_ssize_t or a signed intermediate overflows.
            zero, count = get_const_slot(T_I64, 0), alloc_slot()
            if None in (zero, count):
                return None
            if kind == T_RANGE:
                emit(ST_ISUB, sa=bounds[1], sb=bounds[0], sd=count)
            else:
                one = get_const_slot(T_I64, 1)
                ordinal = last_ordinal(*bounds)
                if None in (one, ordinal):
                    return None
                emit(ST_IADD, sa=ordinal, sb=one, sd=count)
            positive = emit(ST_BR_ILT, sa=zero, sb=count)
            emit(ST_MOV, sa=zero, sd=count)
            body_ir[positive][5] = len(body_ir)
            return count

        def reverse_range(kind, bounds):
            # The last value need not be stop - step. Find its ordinal
            # using signed floor division, then count back past start.
            # Checked operations retry in Python on overflow or zero step.
            start = bounds[0]
            one = get_const_slot(T_I64, 1)
            cur = alloc_slot(2)
            if None in (one, cur):
                return None
            if kind == T_RANGE:
                step = get_const_slot(T_I64, _i64_bits(-1))
                if step is None:
                    return None
                emit(ST_ISUB, sa=bounds[1], sb=one, sd=cur)
                emit(ST_ISUB, sa=start, sb=one, sd=cur + 1)
                return T_RANGE_STEP, (cur, step)
            zero = get_const_slot(T_I64, 0)
            stride = alloc_slot()
            if None in (zero, stride):
                return None
            step = bounds[1]
            emit(ST_ISUB, sa=zero, sb=step, sd=stride)
            emit(ST_ISUB, sa=start, sb=step, sd=cur + 1)
            emit(ST_MOV, sa=cur + 1, sd=cur)
            ordinal = last_ordinal(start, step)
            if ordinal is None:
                return None
            empty = emit(ST_BR_ILT, sa=ordinal, sb=zero)
            emit(ST_IMUL, sa=ordinal, sb=step, sd=ordinal)
            emit(ST_IADD, sa=start, sb=ordinal, sd=cur)
            body_ir[empty][5] = len(body_ir)
            return T_RANGE_STEP, (cur, stride)

        def reverse_view(kind, value):
            # A reverse cursor can borrow the same span as a full negative
            # slice if no write reaches a read. For an existing window the
            # proof must start at the original snapshot, not this reversal.
            birth = len(body_ir)
            window = kind == T_SEQ_SLICE
            zero = get_const_slot(T_I64, 0)
            one = get_const_slot(T_I64, 1)
            first, count = alloc_slot(), alloc_slot()
            if None in (zero, one, first, count):
                return None
            if window:
                kind, base, lo, hi = value[:4]
                if standalone:
                    birth = slice_starts[value]
            else:
                base, lo, hi = value, zero, value + 1
            emit(ST_ISUB, sa=hi, sb=lo, sd=count)
            emit(ST_ISUB, sa=hi, sb=one, sd=first)
            if window and len(value) == 6:
                stride = alloc_slot()
                if stride is None:
                    return None
                emit(ST_IMUL, sa=first, sb=value[5], sd=first)
                emit(ST_IADD, sa=value[4], sb=first, sd=first)
                emit(ST_ISUB, sa=zero, sb=value[5], sd=stride)
            else:
                stride = get_const_slot(T_I64, _i64_bits(-1))
                if stride is None:
                    return None
            view = kind, base, zero, count, first, stride
            if standalone:
                slice_starts[view] = birth
            return T_SEQ_SLICE, view

        def numeric_slice(kind, base, start, stop, step):
            # Contiguous slices use absolute half-open bounds. Strided
            # slices use [0, count) plus the transform first + index * step.
            # The same cursors then serve loops, zip and scalar reductions.
            if standalone and kind == T_SEQ_SLICE:
                # Row references can be edited through aliases after slicing.
                # Freeze the selected bounds now. A strided source first needs
                # its own coordinate transform, which we do not compose here.
                if len(base) != 4 or base not in live_rows:
                    return None
                use_bounds(base)
                kind, base, origin, end = base
                size = alloc_slot()
                if size is None:
                    return None
                emit(ST_ISUB, sa=end, sb=origin, sd=size)
            else:
                origin = None
                size = base + 1
            if standalone and origin is None and start is stop is None and i64_const_val.get(step) == -1:
                return reverse_view(kind, base)
            zero = get_const_slot(T_I64, 0)
            lo, hi = alloc_slot(), alloc_slot()
            if None in (lo, hi, zero):
                return None
            unit = step is None or i64_const_val.get(step) == 1
            birth = len(body_ir)

            def bound(src, default, dst, lower, upper):
                if src is None:
                    emit(ST_MOV, sa=default, sd=dst)
                    return
                emit(ST_MOV, sa=src, sd=dst)
                nonnegative = emit(ST_BR_IGE, sa=dst, sb=zero)
                emit(ST_IADD, sa=dst, sb=size, sd=dst)
                within = emit(ST_BR_IGE, sa=dst, sb=lower)
                emit(ST_MOV, sa=lower, sd=dst)
                body_ir[within][5] = body_ir[nonnegative][5] = len(body_ir)
                within = emit(ST_BR_ILE, sa=dst, sb=upper)
                emit(ST_MOV, sa=upper, sd=dst)
                body_ir[within][5] = len(body_ir)

            if unit:
                bound(start, zero, lo, zero, size)
                bound(stop, size, hi, zero, size)
                valid = emit(ST_BR_IGE, sa=hi, sb=lo)
                emit(ST_MOV, sa=lo, sd=hi)
                body_ir[valid][5] = len(body_ir)
                if origin is not None:
                    emit(ST_IADD, sa=lo, sb=origin, sd=lo)
                    emit(ST_IADD, sa=hi, sb=origin, sd=hi)
                view = kind, base, lo, hi
            else:
                one = get_const_slot(T_I64, 1)
                minus_one = get_const_slot(T_I64, _i64_bits(-1))
                count, stride, last = alloc_slot(), alloc_slot(), alloc_slot()
                if None in (one, minus_one, count, stride, last):
                    return None
                emit(ST_MOV, sa=step, sd=stride)
                valid = emit(ST_BR_INE, sa=stride, sb=zero)
                emit(ST_DEOPT)
                body_ir[valid][5] = len(body_ir)
                emit(ST_MOV, sa=zero, sd=count)
                backwards = emit(ST_BR_ILT, sa=stride, sb=zero)
                bound(start, zero, lo, zero, size)
                bound(stop, size, hi, zero, size)
                empty = emit(ST_BR_ILE, sa=hi, sb=lo)
                emit(ST_ISUB, sa=hi, sb=one, sd=hi)
                divide = emit(ST_JMP)
                body_ir[backwards][5] = len(body_ir)
                emit(ST_ISUB, sa=size, sb=one, sd=last)
                bound(start, last, lo, minus_one, last)
                bound(stop, minus_one, hi, minus_one, last)
                reverse_empty = emit(ST_BR_IGE, sa=hi, sb=lo)
                emit(ST_IADD, sa=hi, sb=one, sd=hi)
                body_ir[divide][5] = len(body_ir)
                # Divide a signed distance by the signed stride. Negating
                # the minimum machine integer would overflow.
                emit(ST_ISUB, sa=hi, sb=lo, sd=count)
                emit(ST_IFLOORDIV, sa=count, sb=stride, sd=count)
                emit(ST_IADD, sa=count, sb=one, sd=count)
                body_ir[empty][5] = body_ir[reverse_empty][5] = len(body_ir)
                if origin is not None:
                    emit(ST_IADD, sa=lo, sb=origin, sd=lo)
                view = kind, base, zero, count, lo, stride
            if standalone:
                slice_starts[view] = birth
            return T_SEQ_SLICE, view

        def push_slice(item):
            # Only an immediately consumed slice can transfer its elements
            # into a row. A saved result or a row reference may have aliases.
            # Record the proof here, before a comprehension calls back into
            # its enclosing frame to store the row.
            if standalone and idx + 1 < idx_end:
                following = c_ops[idx + 1]
                if (following[1] == "LIST_APPEND" or (
                        following[1:3] == ("CALL", 1) and stack and stack[-1][0] == T_BOUND_METHOD
                        and stack[-1][1][2] == "append")):
                    row_snapshots.add(item[1])
            stack.append(item)

        def constant_bounds(bounds):
            result = []
            for value in bounds:
                slot = None if value is None else get_const_slot(T_I64, _i64_bits(value))
                if value is not None and slot is None:
                    return None
                result.append(slot)
            return result

        def store_private_slice(kind, base, start, stop, typ, value):
            if kind not in _LOCAL_ARRS:
                return False
            if typ == T_REVERSE_PREFIX:
                if base != value[0] or start is not None:
                    return False
                if stop is None:
                    stop = copy_scalar(base + 1) if standalone else base + 1
                if stop is None:
                    return False
                emit(ST_LOCAL_REVERSE_PREFIX, sa=base, sb=value[1], sd=stop)
                return True
            if not standalone or typ != T_JOINED_SLICES or base in array_objects:
                return False
            right, left = value
            if any(view[:2] != (kind, base) or len(view) != 4 or view in live_rows
                   for view in value):
                return False
            dest = numeric_slice(kind, base, start, stop, None)
            if dest is None:
                return False
            # Both slices are snapshots. Prove there was no intervening
            # write through any alias, then check the clipped partition
            # before mutating the owner. Mismatches replay in Python.
            observe_slice(left, len(body_ir))
            observe_slice(right, len(body_ir))
            lo, hi = dest[1][2:]
            for a, b in ((lo, left[2]), (left[3], right[2]), (right[3], hi)):
                match = emit(ST_BR_IEQ, sa=a, sb=b)
                emit(ST_DEOPT)
                body_ir[match][5] = len(body_ir)
            # Reuse the destination's bound pair without packing the source
            # slices again. The split is an input even in the D operand.
            if hi != lo + 1:
                return False
            emit(ST_CALL_HELPER, sa=base, sb=lo, sd=right[2], imm=ST_NATIVE_ROTATE)
            return True

        def load_slice(view, index, dst):
            if len(view) == 6:
                # The logical index has already been checked against count.
                emit(ST_IMUL, sa=index, sb=view[5], sd=index)
                emit(ST_IADD, sa=index, sb=view[4], sd=index)
            observe_slice(view, emit(ST_ARR_LOAD, sa=view[1], sb=index, sd=dst))

        def preserve_stack(dst):
            # Both function stencils and standalone loops borrow the local's
            # slot on LOAD_FAST. In a multiple assignment another target
            # can overwrite that slot before the last RHS
            # value is consumed. Save only live words on this path. Existing
            # join checks reject inconsistent stack layouts on other paths.
            saved = None
            for i, (kind, value) in enumerate(stack):
                if kind in (T_I64, T_F64, T_BOOL, T_CHAR, T_KEY, T_HEX_VALUE):
                    if value != dst:
                        continue
                elif kind in (T_I64_PAIR, T_COMPLEX, T_CMP, T_SINGLE_LIST):
                    if dst not in value:
                        continue
                elif kind == T_VTUP:
                    if not any(slot == dst for _, slot in value):
                        continue
                else:
                    continue
                if saved is None:
                    saved = copy_scalar(dst)
                    if saved is None:
                        return False
                if kind == T_VTUP:
                    value = tuple((t, saved if s == dst else s) for t, s in value)
                elif kind in (T_I64_PAIR, T_COMPLEX, T_CMP, T_SINGLE_LIST):
                    value = tuple(saved if s == dst else s for s in value)
                else:
                    value = saved
                stack[i] = kind, value
            return True

        def copy_fields(destinations, sources):
            # Tuple assignment is simultaneous. Preserve a source before
            # the first overlapping write, including rotations and repeats.
            moves = [(d, s) for d, s in zip(destinations, sources) if d != s]
            saved = {}
            for i, (dst, src) in enumerate(moves):
                if stack and not preserve_stack(dst):
                    return False
                if any(s == dst for _, s in moves[i + 1:]):
                    temp = alloc_slot(1)
                    if temp is None:
                        return False
                    emit(ST_MOV, sa=dst, sd=temp)
                    saved[dst] = temp
                emit(ST_MOV, sa=saved.get(src, src), sd=dst)
            return True

        def record_target_stack(target_idx, stack_tuple):
            prev = entry_stacks.get(target_idx)
            if prev is None:
                entry_stacks[target_idx] = stack_tuple
                return True
            return prev == stack_tuple

        pattern_cleanup = set()

        def emit_jump(st_id, target_idx, stack_tuple, sa=0, sb=0, sd=0, imm=0):
            # Failed sequence patterns share POP_TOP cleanup even when
            # they discard different operands. Join after the dead values.
            if standalone and op in ("POP_JUMP_IF_FALSE", "MATCH_KEYS") and target_idx in pattern_cleanup:
                while (stack_tuple and idx < target_idx < idx_end - 1
                       and c_ops[target_idx][1] == "POP_TOP" and not need_osr_after_pop):
                    target_idx += 1
                    stack_tuple = stack_tuple[:-1]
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

        def boxed_constant(kind, src):
            # Box each numeric literal once, before the first iteration.
            if src is None or kind not in (T_I64, T_F64) or src not in const_slots.values():
                return None
            if src not in boxed_constants:
                dest = alloc_slot(1)
                if dest is None:
                    return None
                helper = ST_HELPER_REF_INT if kind == T_I64 else ST_HELPER_REF_FLOAT
                boxed_constants[src] = (dest, helper)
            return boxed_constants[src][0]

        def output_parts(parts):
            # The output protocol consumes tagged pairs, never a borrowed
            # owner whose width depends on the current selection.
            if not parts or not owner_tags:
                return parts
            result = []
            for part in parts:
                if isinstance(part, tuple) and part[0] == T_NUMBERS and part[1] in owner_tags:
                    base = copy_sequence(T_NUMBERS, part[1])
                    if base is None:
                        return None
                    part = T_NUMBERS, base, part[2]
                result.append(part)
            return tuple(result)

        def snapshot_field(typ, src):
            if typ in products.SCALARS:
                return copy_scalar(src)
            if typ in _ALL_ARRS or typ == T_NUMBERS:
                return copy_sequence(typ, src)

        def condition(kind, value):
            """Keep a comparison deferred until a branch or a value needs it."""
            if kind == T_CMP:
                return value
            if kind == T_NUMBER:
                result = numeric_cases(((kind, value),), truth_value, T_BOOL)
                if result is None:
                    return None
                kind, value = result
            if kind in (T_REF, T_PYOBJ):
                kind, value = truth_value(kind, value)
            if standalone and kind in _ROW_WINDOWS:
                use_bounds(value)
                return "!=", value[3], value[2], T_I64
            if standalone and kind in _PRIVATE_TEXT:
                value = value[2] if kind == T_TEXT_REPEAT else text_width(value)
                kind = T_I64
            if standalone and kind in (T_NONE, T_TOKEN, T_VOBJ):
                kind, value = T_BOOL, get_const_slot(T_I64, int(kind != T_NONE))
            if standalone and kind in nested_sources:
                kind, value = T_I64, nested_length(kind, value)
            if kind in (T_VSTR, T_VBYTES) or (standalone and kind in _ALL_ARRS + (T_EMPTY_LOCAL, T_NUMBERS)):
                kind, value = T_I64, value + 1
            if kind not in (T_BOOL, T_I64, T_F64) or value is None:
                return None
            typ = T_F64 if kind == T_F64 else T_I64
            zero = get_const_slot(typ, 0)
            if zero is not None:
                return "!=", value, zero, typ

        def truth_value(kind, value):
            if kind == T_BOOL:
                return kind, value
            if kind == T_NONE:
                return T_BOOL, get_const_slot(T_I64, 0)
            dst = alloc_slot(1)
            if dst is None:
                return T_BOOL, None
            if kind in (T_REF, T_PYOBJ):
                emit(ST_CALL_HELPER, sa=value, sd=dst, imm=ST_HELPER_TO_BOOL_PYOBJ)
            else:
                test = condition(kind, value)
                zero = get_const_slot(T_I64, 0)
                one = get_const_slot(T_I64, 1)
                if test is None or zero is None or one is None:
                    return T_BOOL, None
                cmp, left, right, typ = test
                emit(ST_MOV, sa=one, sd=dst)
                hit = emit((_I_CMP if typ == T_I64 else _F_CMP)[cmp], sa=left, sb=right)
                emit(ST_MOV, sa=zero, sd=dst)
                body_ir[hit][5] = len(body_ir)
            return T_BOOL, dst

        def emit_truthy_jump(kind, value, is_true, target_idx, stack_tuple, out_jumps=None):
            test = condition(kind, value)
            if test is None:
                return False
            cmp, left, right, typ = test
            if typ == T_I64:
                st = (_I_CMP if is_true else _I_CMP_NEG)[cmp]
            else:
                st = _F_CMP[cmp]
                if not is_true:
                    # Inverting an ordered comparison would lose unordered NaNs.
                    hit = emit(st, sa=left, sb=right)
                    body_ir[hit][5] = hit + 2
                    st, left, right = ST_JMP, 0, 0
            if out_jumps is not None:
                out_jumps.append(emit(st, sa=left, sb=right))
                return True
            return emit_jump(st, target_idx, stack_tuple, sa=left, sb=right)

        def emit_truthy_raw(kind, value, is_true, out_jumps):
            return emit_truthy_jump(kind, value, is_true, None, None, out_jumps)

        def run_genexpr(gen_info, on_yield, truth_only=False):
            if depth >= 6 or gen_info[3]:
                return False
            gen_info[3] = True
            gen_code, iter_item, fv_map, _ = gen_info
            g_ops, g_o2i, g_ret = decoded.inline(gen_code, is_genexpr=True)
            g_ops = closed_locals(gen_code, g_ops)
            if not g_ops or g_ret is None:
                return False
            g_lslot = {".0": iter_item[1]}
            g_ltype = {".0": iter_item[0]}
            ok_g, _ = finish_child(compile_body(
                g_ops, g_o2i, g_lslot, g_ltype,
                depth=depth + 1, fb_dict=None, record_be=False,
                inline_ret_slot=inline_ret_slot,
                yield_cb=on_yield, freevars=fv_map, is_genexpr=True, truth_only=truth_only,
            ))
            return ok_g

        def numeric_cases(inputs, operation, fixed=None):
            """Specialize a scalar consumer on the runtime numeric representation.

            A bool is an integer for these operations. Preserve the original
            tag on the input itself, including across repeated reads.
            """
            raw = alloc_slot()
            tag = None if fixed else alloc_slot()
            two = get_const_slot(T_I64, _NUMBER_TAGS[T_F64])
            if raw is None or two is None or (not fixed and tag is None):
                return None

            def visit(i, operands):
                if i == len(inputs):
                    kind, src = operation(*operands)
                    if kind is None:
                        emit(ST_DEOPT)
                        return True
                    if src is None or (fixed and kind != fixed):
                        return False
                    emit(ST_MOV, sa=src, sd=raw)
                    if not fixed:
                        code = get_const_slot(T_I64, _NUMBER_TAGS[kind])
                        if code is None:
                            return False
                        emit(ST_MOV, sa=code, sd=tag)
                    return True
                kind, value = inputs[i]
                if kind in _NUMBER_TAGS:
                    return visit(i + 1, operands + (T_I64 if kind == T_BOOL else kind, value))
                if kind != T_NUMBER:
                    return False
                word, code = value
                floating = emit(ST_BR_IEQ, sa=code, sb=two)
                if not visit(i + 1, operands + (T_I64, word)):
                    return False
                done = emit(ST_JMP)
                body_ir[floating][5] = len(body_ir)
                if not visit(i + 1, operands + (T_F64, word)):
                    return False
                body_ir[done][5] = len(body_ir)
                return True

            if visit(0, ()):
                return (fixed, raw) if fixed else (T_NUMBER, (raw, tag))

        def comparison(op, a, left, b, right):
            if a == b:
                return op, left, right, a
            if standalone:
                # Compare integer and fractional parts without coercing a
                # potentially wider integer to the precision of a double.
                order, zero = alloc_slot(), get_const_slot(T_I64, 0)
                if None in (order, zero):
                    return None
                integer, floating = (left, right) if a == T_I64 else (right, left)
                emit(ST_CALL_HELPER, sa=integer, sb=floating, sd=order, imm=ST_NATIVE_INT_FLOAT)
                return (op, order, zero, T_I64) if a == T_I64 else (op, zero, order, T_I64)
            side = "cl" if a == T_I64 else "cr"
            temp = get_temp_slot((side, depth, len(stack)), stack)
            if temp is None:
                return None
            emit(ST_I64_TO_F64_EXACT, sa=left if a == T_I64 else right, sd=temp)
            return op, temp if a == T_I64 else left, temp if b == T_I64 else right, T_F64

        def numeric_compare(op, left, right):
            def compare(*args):
                test = comparison(op, *args)
                return truth_value(T_CMP, test) if test else (T_BOOL, None)

            return numeric_cases((left, right), compare, T_BOOL)

        def numeric_unary(value, int_op, float_op):
            def apply(kind, src):
                dst = alloc_slot()
                if dst is not None:
                    emit(float_op if kind == T_F64 else int_op, sa=src, sd=dst)
                return kind, dst
            return numeric_cases(((T_NUMBER, value),), apply)

        def scalar_cast(name, kind, slot, *, callback=False):
            """Use identical numeric conversion rules for calls and streams."""
            if name == "bool":
                return truth_value(kind, slot)
            if kind == T_NUMBER:
                return numeric_cases(((kind, slot),), lambda t, v: scalar_cast(name, t, v, callback=True),
                                     T_I64 if name == "int" else T_F64) or (None, None)
            if kind in (T_I64, T_BOOL):
                if name == "int":
                    return T_I64, slot
                dst = alloc_slot(1) if callback else get_temp_slot(("pf", depth, len(stack)), stack)
                if dst is not None:
                    emit(ST_I64_TO_F64, sa=slot, sd=dst)
                return T_F64, dst
            if name == "float" and kind == T_F64:
                return kind, slot
            return None, None

        def check_sum_integer(raw, plain, one):
            # CPython uses PyLong_AsLongAndOverflow for each integer and
            # the start, but Py_ssize_t for the running subtotal. On LLP64
            # a wide operand leaves the fast path for the rest of this sum.
            if struct.calcsize("l") < 8:
                lower = get_const_slot(T_I64, _i64_bits(-(1 << 31)))
                upper = get_const_slot(T_I64, (1 << 31) - 1)
                if None in (lower, upper):
                    return False
                below = emit(ST_BR_ILT, sa=raw, sb=lower)
                valid = emit(ST_BR_ILE, sa=raw, sb=upper)
                body_ir[below][5] = len(body_ir)
                emit(ST_MOV, sa=one, sd=plain)
                body_ir[valid][5] = len(body_ir)
            return True

        def add_number(acc, mode, item, seed, plain):
            """Match the transition from integer addition to CPython's cs_add."""
            raw, tag = numeric_words(item)
            zero = get_const_slot(T_I64, _NUMBER_TAGS[T_I64])
            one = get_const_slot(T_I64, _NUMBER_TAGS[T_BOOL])
            two = get_const_slot(T_I64, _NUMBER_TAGS[T_F64])
            temp = alloc_slot()
            if None in (raw, tag, temp, zero, one, two):
                return False
            floating = emit(ST_BR_IEQ, sa=mode, sb=two)
            promote = emit(ST_BR_IEQ, sa=tag, sb=two)
            if seed not in (T_BOOL, T_F64) and not check_sum_integer(raw, plain, one):
                return False
            emit(ST_IADD, sa=acc, sb=raw, sd=acc)
            emit(ST_MOV, sa=zero, sd=mode)
            integer_done = emit(ST_JMP)

            # The first float rounds against the entire integer subtotal
            # before compensation starts, even with an explicit int start.
            body_ir[promote][5] = len(body_ir)
            emit(ST_I64_TO_F64, sa=acc, sd=temp)
            emit(ST_FADD, sa=temp, sb=raw, sd=acc)
            emit(ST_MOV, sa=two, sd=mode)
            promoted = emit(ST_JMP)

            body_ir[floating][5] = len(body_ir)
            emit(ST_MOV, sa=raw, sd=temp)
            ready = emit(ST_BR_IEQ, sa=tag, sb=two)
            emit(ST_I64_TO_F64, sa=raw, sd=temp)
            body_ir[ready][5] = len(body_ir)
            if seed == T_BOOL:
                emit(ST_FADD, sa=acc, sb=temp, sd=acc)
            elif plain is None:
                emit(ST_FSUM_ACC, sa=acc, sb=temp)
            else:
                ordinary = emit(ST_BR_INE, sa=plain, sb=zero)
                emit(ST_FSUM_ACC, sa=acc, sb=temp)
                compensated = emit(ST_JMP)
                body_ir[ordinary][5] = len(body_ir)
                emit(ST_FADD, sa=acc, sb=temp, sd=acc)
                body_ir[compensated][5] = len(body_ir)
            body_ir[integer_done][5] = body_ir[promoted][5] = len(body_ir)
            return True

        def reduce_sum(source, start):
            nonlocal guard_flags
            guard_flags |= ST_GUARD_SUM
            acc, mode = alloc_slot(2), alloc_slot()
            zero, one = get_const_slot(T_I64, 0), get_const_slot(T_I64, 1)
            seed = start[0] if start else None
            if seed not in (None, T_I64, T_F64) and not (standalone and seed in (T_BOOL, T_NUMBER)):
                return None
            initial, seed_tag = numeric_words(start or (T_I64, zero))
            if None in (acc, mode, zero, one, initial, seed_tag):
                return None
            init = emit(ST_MOV, sa=initial, sd=acc)
            emit(ST_MOV, sa=zero, sd=acc + 1)
            emit(ST_MOV, sa=seed_tag, sd=mode)
            plain = None
            if standalone and (seed == T_NUMBER or
                               (seed in (None, T_I64) and struct.calcsize("l") < 8)):
                plain = alloc_slot()
                if plain is None:
                    return None
                emit(ST_MOV, sa=zero, sd=plain)
                if seed == T_NUMBER:
                    # A Boolean start skips both exact-type fast paths.
                    two = get_const_slot(T_I64, _NUMBER_TAGS[T_F64])
                    if two is None:
                        return None
                    floating = emit(ST_BR_IEQ, sa=mode, sb=two)
                    emit(ST_MOV, sa=mode, sd=plain)
                if seed is not None and not check_sum_integer(initial, plain, one):
                    return None
                if seed == T_NUMBER:
                    body_ir[floating][5] = len(body_ir)
            result = None

            def add(kind, value):
                nonlocal result
                if kind not in _NUMBER_TAGS and kind != T_NUMBER:
                    return False
                if standalone and (kind == T_NUMBER or seed in (T_NUMBER, T_BOOL)
                                   or (seed == T_I64 and kind == T_F64)):
                    if result not in (None, T_NUMBER):
                        return False
                    result = T_NUMBER
                    return add_number(acc, mode, (kind, value), seed, plain)
                if kind == T_BOOL:
                    kind = T_I64
                if kind == T_NUMBER or result == T_NUMBER:
                    return False
                if result is None:
                    result = T_F64 if seed == T_F64 else kind
                    if kind == T_F64 and seed == T_I64:
                        body_ir[init][0] = ST_I64_TO_F64_EXACT
                if result == T_F64:
                    if kind == T_I64:
                        temp = alloc_slot()
                        if temp is None:
                            return False
                        emit(ST_I64_TO_F64 if standalone else ST_I64_TO_F64_EXACT, sa=value, sd=temp)
                        value = temp
                    emit(ST_FSUM_ACC, sa=acc, sb=value)
                    if seed != T_F64:
                        emit(ST_MOV, sa=one, sd=mode)
                elif kind == T_I64:
                    emit(ST_IADD, sa=acc, sb=value, sd=acc)
                else:
                    return False
                return True

            if not emit_iterable_reduce(source, add) or result is None:
                return None
            if result == T_I64:
                return T_I64, acc
            if result == T_NUMBER:
                two = get_const_slot(T_I64, _NUMBER_TAGS[T_F64])
                raw = copy_scalar(acc)
                if None in (raw, two):
                    return None
                integer = emit(ST_BR_INE, sa=mode, sb=two)
                emit(ST_FSUM_FIN, sa=acc, sd=raw)
                body_ir[integer][5] = len(body_ir)
                return (T_F64, raw) if seed == T_F64 else (T_NUMBER, (raw, mode))
            if seed != T_F64:
                # An empty homogeneous float stream would return an integer.
                check_layout(mode, one)
            dst = alloc_slot()
            if dst is None:
                return None
            emit(ST_FSUM_FIN, sa=acc, sd=dst)
            return T_F64, dst

        def reduce_extreme(name, source, *, operands=None):
            nonlocal guard_flags
            is_max = name == "max"
            guard_flags |= ST_GUARD_MAX if is_max else ST_GUARD_MIN
            acc = alloc_slot(2)
            zero = get_const_slot(T_I64, 0)
            if None in (acc, zero):
                return None
            emit(ST_MOV, sa=zero, sd=acc + 1)
            result = tag = None

            def choose(kind, value):
                nonlocal result, tag
                if result is None:
                    result = kind
                if kind != result:
                    return False
                if kind == T_NUMBER and standalone:
                    if tag is None:
                        tag = alloc_slot()
                    one = get_const_slot(T_I64, 1)
                    if tag is None or one is None:
                        return False
                    first = emit(ST_BR_IEQ, sa=acc + 1, sb=zero)
                    better = numeric_compare(">" if is_max else "<",
                                             (kind, value), (kind, (acc, tag)))
                    if better is None:
                        return False
                    keep = emit(ST_BR_IEQ, sa=better[1], sb=zero)
                    # Strict comparison keeps the first object's type and
                    # the sign of its zero on a tie.
                    body_ir[first][5] = len(body_ir)
                    emit(ST_MOV, sa=value[0], sd=acc)
                    emit(ST_MOV, sa=value[1], sd=tag)
                    emit(ST_MOV, sa=one, sd=acc + 1)
                    body_ir[keep][5] = len(body_ir)
                elif kind == T_F64:
                    emit(ST_FMAX_ACC if is_max else ST_FMIN_ACC, sa=acc, sb=value)
                elif kind in (T_I64, T_BOOL):
                    emit(ST_IMAX_ACC if is_max else ST_IMIN_ACC, sa=acc, sb=value)
                else:
                    return False
                return True

            if operands is not None:
                # Arguments have already been evaluated in Python order.
                # Share the strict tie and NaN policy with iterable extrema.
                if standalone and any(t != operands[0][0] for t, _ in operands):
                    if len(operands) > STENCIL_MAX_FIELDS:
                        return None
                    for item in operands:
                        words = numeric_words(item)
                        if None in words or not choose(T_NUMBER, words):
                            return None
                elif not all(choose(*item) for item in operands):
                    return None
                if not standalone and result in (T_I64, T_F64):
                    selected_scalars.append(acc * 8)
                return result, (acc, tag) if result == T_NUMBER else acc
            if not emit_iterable_reduce(source, choose) or result is None:
                return None
            present = emit(ST_BR_INE, sa=acc + 1, sb=zero)
            emit(ST_DEOPT)
            body_ir[present][5] = len(body_ir)
            return result, (acc, tag) if result == T_NUMBER else acc

        def numeric_scan(name, kind, value):
            """Use one checked span for direct calls, row scans and callbacks."""
            window = kind == T_SEQ_SLICE
            if window:
                use_bounds(value)
                kind, base, lo, hi = value[:4]
            else:
                base = value
                lo, hi = get_const_slot(T_I64, 0), base + 1
            if name == "len":
                length = alloc_slot()
                if length is None or lo is None:
                    return None
                emit(ST_ISUB, sa=hi, sb=lo, sd=length)
                return T_I64, length
            strided = window and len(value) == 6
            span = (value[4], hi, value[5]) if strided else (lo, hi)
            elem = element_kind(kind)
            layout = ST_ARG_F64_SEQ_RW if elem == T_F64 else ST_ARG_I64_SEQ_RW
            helper = _SCAN_TABLES[layout, strided][name]
            bounds, result = alloc_slot(len(span)), alloc_slot()
            if None in (lo, bounds, result):
                return None
            for offset, slot in enumerate(span):
                emit(ST_MOV, sa=slot, sd=bounds + offset)
            pc = emit(ST_CALL_HELPER, sa=base, sb=bounds, sd=result, imm=helper)
            if window:
                observe_slice(value, pc)
            if name == "sum" and elem == T_BOOL:
                elem = T_I64
            return (T_BOOL if name in ("any", "all") else elem), result

        def apply_unary_callable(fn_item, arg_t, arg_v, *, for_predicate=False):
            nonlocal guard_flags
            ft, fv = fn_item
            if ft == T_NONE and for_predicate:
                return (arg_t, arg_v)
            if ft == T_GLOBAL:
                if (standalone and (arg_t in _ALL_ARRS + (T_SEQ_SLICE,)
                                    or (arg_t == T_FIELD_ROW and fv == "len"))
                        and (fv == "len" or fv in ST_NATIVE_REDUCTIONS)):
                    return numeric_scan(fv, arg_t, arg_v)
                if standalone and arg_t in (T_NUMBERS, T_PRODUCT, T_FIELD_ROW, T_VTUP):
                    if fv == "sum":
                        return reduce_sum((arg_t, arg_v), None)
                    if fv in ("min", "max"):
                        return reduce_extreme(fv, (arg_t, arg_v))
                if standalone and fv in ("bool", "int", "float"):
                    kind, slot = scalar_cast(fv, arg_t, arg_v, callback=True)
                    return None if slot is None else (kind, slot)
                if fv == "abs":
                    if arg_t == T_NUMBER:
                        guard_flags |= ST_GUARD_ABS
                        return numeric_unary(arg_v, ST_IABS, ST_FABS)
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
                    if not guard_helper(cname, cfn):
                        return None
                    fv_map = None
                else:
                    ccode, citems = fv
                    fv_map = {nm: citems[k] for k, nm in enumerate(ccode.co_freevars)}
                if (ccode.co_argcount != 1 or ccode.co_kwonlyargcount
                        or arg_t not in (T_I64, T_F64, T_BOOL, T_CHAR, T_OBJ_PTR) + (
                            _ROW_WINDOWS + _ALL_ARRS if standalone else ())):
                    return None
                in_ops, in_o2i, in_ret = inline_body(cfn if ft == T_USER_FN else None, ccode)
                if not in_ops or in_ret is None:
                    return None
                if arg_t in _ALL_ARRS + _ROW_WINDOWS:
                    ps = arg_v
                else:
                    ps = copy_scalar(arg_v)
                    if ps is None:
                        return None
                anm = ccode.co_varnames[0]
                in_lslot = {anm: ps}
                in_ltype = {anm: arg_t}
                if for_predicate:
                    ok_p, pred_res = finish_child(compile_body(
                        in_ops, in_o2i, in_lslot, in_ltype,
                        depth=depth + 1, fb_dict=None, record_be=False,
                        inline_ret_slot="PREDICATE", freevars=fv_map,
                    ))
                    if not ok_p or pred_res is None:
                        return None
                    return pred_res
                ret_slot = alloc_slot(1)
                if ret_slot is None:
                    return None
                ok_m, rtype = finish_child(compile_body(
                    in_ops, in_o2i, in_lslot, in_ltype,
                    depth=depth + 1, fb_dict=None, record_be=False,
                    inline_ret_slot=ret_slot, freevars=fv_map,
                ))
                if not ok_m or rtype not in (T_I64, T_F64, T_BOOL):
                    return None
                return (rtype, ret_slot)
            return None

        # A top-level closed helper can use the larger entry budget. The
        # same total slot, instruction and recursion limits still apply.
        writable = not depth and not typed_lists and any(
            k in (ST_ARG_I64_SEQ_RW, ST_ARG_F64_SEQ_RW) for k in arg_kinds)
        helper_budget = STENCIL_MAX_CODE if standalone and not depth else (512 if writable else 256)
        # A standalone request owns its lists and buffers all output.
        # A failed precondition can therefore restart the full script.
        exits = () if (typed_lists and not standalone) or has_caller_mut else (
            decoded.raise_exits if c_ops is ops else _raise_exits(c_ops))
        if standalone and exits:
            # A second predicate can jump past CPython's NOT_TAKEN marker
            # directly to the exception constructor. Guard the common entry.
            exits = {next((j for j in range(i, len(c_ops)) if c_ops[j][1] != "NOP"), i)
                     for i in exits}

        def has_byte_literals():
            if c_ops is ops:
                return decoded.byte_literals
            return any(o == "LOAD_CONST" and type(v) is bytes for _, o, _, v in c_ops)

        # An initialized reference field never changes its binding. Its
        # referent can still be mutated through any alias.
        record_refs = products.REFERENCES + (T_VOBJ, T_ROWS, T_RECORDS, T_ROW_REPEAT) if standalone else ()
        fresh_record = None
        literal_records = {}

        def record_owner(record):
            # A projection borrows the row slot. A direct instance owns
            # the slots allocated before entering its constructor.
            fields = record[2]
            return fields.owner if isinstance(fields, _RecordFields) else fields[0][1][1]

        def record_dependencies(record):
            """Find all storage sites reachable through immutable field bindings."""
            owners, pending = set(), [record]
            while pending:
                value = pending.pop()
                owner = record_owner(value)
                if owner in owners:
                    continue
                owners.add(owner)
                fields = value[2]
                if isinstance(fields, tuple):
                    owners.add(fields[0][1][0])
                    continue
                for kind, field in fields:
                    if kind == T_VOBJ:
                        pending.append(field)
                    elif kind in _ALL_ARRS + (T_EMPTY_LOCAL, T_ROWS):
                        owners.add(field)
                    elif kind in (T_RECORDS, T_ROW_REPEAT):
                        owners.add(nested_owner(kind, field))
            return frozenset(owners.intersection(repeated_owners))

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
                        if typ not in products.SCALARS:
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

        def checked_position(index, length):
            # Normalize against the logical extent once, before projecting
            # into a larger backing allocation.
            pos = copy_scalar(index)
            zero = get_const_slot(T_I64, 0)
            if None in (pos, zero, length):
                return None
            nonnegative = emit(ST_BR_IGE, sa=pos, sb=zero)
            emit(ST_IADD, sa=pos, sb=length, sd=pos)
            valid = emit(ST_BR_IGE, sa=pos, sb=zero)
            emit(ST_DEOPT)
            body_ir[valid][5] = body_ir[nonnegative][5] = len(body_ir)
            valid = emit(ST_BR_ILT, sa=pos, sb=length)
            emit(ST_DEOPT)
            body_ir[valid][5] = len(body_ir)
            return pos

        def select_field(fields, pos, visit):
            # The caller has normalized and checked the index. A single
            # dispatch shape covers scalar fields and borrowed owners.
            exits = []
            for i, field in enumerate(fields):
                if i + 1 < len(fields):
                    item = get_const_slot(T_I64, i)
                    if item is None:
                        return False
                    skip = emit(ST_BR_INE, sa=pos, sb=item)
                if not visit(field):
                    return False
                if i + 1 < len(fields):
                    exits.append(emit(ST_JMP))
                    body_ir[skip][5] = len(body_ir)
            for pc in exits:
                body_ir[pc][5] = len(body_ir)
            return True

        def fixed_scalar_field(fields, index, *, in_bounds=False):
            kind = fields[0][0]
            if kind not in _NUMBER_TAGS or any(t != kind for t, _ in fields):
                return None
            pos = index if in_bounds else checked_position(index, get_const_slot(T_I64, len(fields)))
            dst = alloc_slot()
            if None in (pos, dst):
                return None

            def project(item):
                emit(ST_MOV, sa=item[1], sd=dst)
                return True

            if select_field(fields, pos, project):
                return kind, dst

        def numeric_field(fields, index, *, view=None, store=None, in_bounds=False):
            # Project exactly once. The tag and raw word travel together
            # even if a later operand mutates the source before consumption.
            if not fields or any(kind not in _NUMBER_TAGS and kind != T_NUMBER for kind, _ in fields):
                return None
            # A homogeneous product has a statically known result type.
            # Keep the scalar available to typed consumers such as bounds.
            if (view is None and store is None and fields[0][0] != T_NUMBER
                    and all(t == fields[0][0] for t, _ in fields)):
                return fixed_scalar_field(fields, index, in_bounds=in_bounds)
            pos = index if in_bounds else checked_position(index, get_const_slot(T_I64, len(fields)))
            if pos is None:
                return None
            address = None
            if view is not None:
                address = alloc_slot()
                if address is None:
                    return None
                emit(ST_IADD, sa=view[2], sb=pos, sd=address)
            raw, tag = numeric_words(store)
            if None in (raw, tag):
                return None

            def project(field):
                if store is not None and field[0] == T_NUMBER:
                    return False
                slot, actual = numeric_words(field)
                if actual is None:
                    return False
                if store is None:
                    emit(ST_MOV, sa=actual, sd=tag)
                    if view is None:
                        emit(ST_MOV, sa=slot, sd=raw)
                else:
                    # A type-changing write needs the original Python list.
                    check_layout(tag, actual)
                    if view is None:
                        emit(ST_MOV, sa=raw, sd=slot)
                return True

            if not select_field(fields, pos, project):
                return None
            if view is not None:
                if store is None:
                    load_slice(view, address, raw)
                else:
                    observe_slice(view, emit(ST_ARR_STORE, sa=view[1], sb=address, sd=raw))
            return T_NUMBER, (raw, tag)

        def select_fields(fields, index, *, in_bounds=False, memo=None):
            if not fields:
                return None
            pos = index if in_bounds else checked_position(index, get_const_slot(T_I64, len(fields)))
            if pos is None:
                return None
            if fields[0][0] in _NUMBER_TAGS or fields[0][0] == T_NUMBER:
                return numeric_field(fields, pos, in_bounds=True)
            if fields[0][0] != T_PRODUCT:
                return select_column(fields, pos)
            # Immutable products can share subtrees. Project each group
            # of rows once per ordinal, even for repeated references.
            if memo is None:
                memo = {}
            rows = tuple(row for _, row in fields)
            if rows in memo:
                return memo[rows]
            if len(memo) >= STENCIL_MAX_SLOTS:
                return None
            memo[rows] = None
            # Each immutable row uses the same checked ordinal. Numeric
            # columns are values, while list columns borrow the actual owner.
            width = len(fields[0][1].fields)
            if not width or any(t != T_PRODUCT or row.mutable or len(row.fields) != width
                                for t, row in fields):
                return None
            columns = []
            for column in zip(*(row.fields for row in rows)):
                selected = select_fields(column, pos, in_bounds=True, memo=memo)
                if selected is None:
                    return None
                columns.append(selected)
            row = products.Product(False, tuple(columns))
            if _repeated_site(c_ops, idx, idx_end):
                repeated_owners[row] = idx
            memo[rows] = T_PRODUCT, row
            return memo[rows]

        def select_column(fields, pos):
            kind = fields[0][0]
            if any(t not in _ALL_ARRS + (T_NUMBERS,) or slot in array_objects for t, slot in fields):
                return None
            if all(field == fields[0] for field in fields):
                return fields[0]
            dynamic = any(t != kind or slot in owner_tags for t, slot in fields)
            if dynamic:
                if any(t not in _LOCAL_ARRS + (T_NUMBERS,) for t, _ in fields):
                    return None
                kind = T_NUMBERS
            dest = choice_slot(any(t == T_NUMBERS for t, _ in fields)) if dynamic else alias_pair(kind)
            if dest is None:
                return None
            if select_field(fields, pos, lambda field: bind_owner(dest, *field)):
                return kind, dest

        def numeric_layout(base, compact, packed):
            """Dispatch once per operation. A resize keeps the same layout."""
            if base not in owner_tags:
                return packed()
            tag, variable = owner_tags[base]
            if not variable:
                return compact(tag)
            code = get_const_slot(T_I64, paired)
            if code is None:
                return False
            pair = emit(ST_BR_IEQ, sa=tag, sb=code)
            if not compact(tag):
                return False
            done = emit(ST_JMP)
            body_ir[pair][5] = len(body_ir)
            if not packed():
                return False
            body_ir[done][5] = len(body_ir)
            return True

        def check_layout(actual, expected):
            same = emit(ST_BR_IEQ, sa=actual, sb=expected)
            emit(ST_DEOPT)
            body_ir[same][5] = len(body_ir)

        def tagged_item(base, pos, store=None):
            raw, tag = numeric_words(store)
            if None in (raw, tag):
                return None
            operation = ST_ARR_LOAD if store is None else ST_ARR_STORE

            def compact(code):
                if store is None:
                    emit(ST_MOV, sa=code, sd=tag)
                else:
                    check_layout(tag, code)
                emit(operation, sa=base, sb=pos, sd=raw)
                return True

            def packed():
                address = alloc_slot()
                one = get_const_slot(T_I64, 1)
                if address is None or one is None:
                    return False
                emit(ST_IADD, sa=pos, sb=pos, sd=address)
                emit(operation, sa=base, sb=address, sd=tag)
                emit(ST_IADD, sa=address, sb=one, sd=address)
                emit(operation, sa=base, sb=address, sd=raw)
                return True

            if numeric_layout(base, compact, packed):
                return T_NUMBER, (raw, tag)

        def edit_numbers(base, method, args):
            if base not in owner_tags or method == "clear":
                return edit_pairs(base, method, args)
            pop = method == "pop"
            if not ((method == "append" and len(args) == 1)
                    or (method == "insert" and len(args) == 2)
                    or (pop and len(args) <= 1)):
                return None
            if method != "append" and args and args[0][0] not in (T_I64, T_BOOL):
                return None
            raw, tag = numeric_words(None if pop else args[-1])
            if None in (raw, tag):
                return None

            def compact(code):
                if pop:
                    index = args[0][1] if args else get_const_slot(T_I64, _i64_bits(-1))
                    if index is None:
                        return False
                    emit(ST_LOCAL_POP, sa=base, sb=index, sd=raw)
                    emit(ST_MOV, sa=code, sd=tag)
                else:
                    check_layout(tag, code)
                    if method == "append":
                        emit(ST_LOCAL_APPEND, sa=base, sb=raw)
                    else:
                        emit(ST_LOCAL_INSERT, sa=base, sb=args[0][1], sd=raw)
                return True

            def packed():
                result = edit_pairs(base, method, args)
                if result is None:
                    return False
                if pop:
                    emit(ST_MOV, sa=result[1][0], sd=raw)
                    emit(ST_MOV, sa=result[1][1], sd=tag)
                return True

            if numeric_layout(base, compact, packed):
                return (T_NUMBER, (raw, tag)) if pop else (T_NONE, -1)

        def edit_pairs(base, method, args):
            if method == "append" and len(args) == 1:
                return (T_NONE, -1) if append_number(base, args[0]) else None
            if method == "clear" and not args:
                emit(ST_LOCAL_CLEAR, sa=base)
                return T_NONE, -1
            if args and args[0][0] not in (T_I64, T_BOOL):
                return None
            length = nested_length(T_NUMBERS, base)
            address = alloc_slot()
            if None in (length, address):
                return None
            if method == "pop" and len(args) <= 1:
                index = args[0][1] if args else get_const_slot(T_I64, _i64_bits(-1))
                if index is None:
                    return None
                pos = checked_position(index, length)
                raw, tag = numeric_words(None)
                if None in (pos, raw, tag):
                    return None
                emit(ST_IADD, sa=pos, sb=pos, sd=address)
                # Removing the tag shifts the corresponding raw value left.
                emit(ST_LOCAL_POP, sa=base, sb=address, sd=tag)
                emit(ST_LOCAL_POP, sa=base, sb=address, sd=raw)
                return T_NUMBER, (raw, tag)
            if method == "insert" and len(args) == 2:
                raw, tag = numeric_words(args[1])
                pos = copy_scalar(args[0][1])
                zero = get_const_slot(T_I64, 0)
                if None in (raw, tag, pos, zero):
                    return None
                nonnegative = emit(ST_BR_IGE, sa=pos, sb=zero)
                emit(ST_IADD, sa=pos, sb=length, sd=pos)
                fits = emit(ST_BR_IGE, sa=pos, sb=zero)
                emit(ST_MOV, sa=zero, sd=pos)
                body_ir[nonnegative][5] = body_ir[fits][5] = len(body_ir)
                fits = emit(ST_BR_ILE, sa=pos, sb=length)
                emit(ST_MOV, sa=length, sd=pos)
                body_ir[fits][5] = len(body_ir)
                emit(ST_IADD, sa=pos, sb=pos, sd=address)
                emit(ST_LOCAL_INSERT, sa=base, sb=address, sd=raw)
                emit(ST_LOCAL_INSERT, sa=base, sb=address, sd=tag)
                return T_NONE, -1
            return None

        def nested_length(kind, value):
            if kind == T_NUMBERS:
                length = alloc_slot()
                one = get_const_slot(T_I64, 1)
                if length is None or one is None:
                    return None
                def compact(code):
                    emit(ST_MOV, sa=value + 1, sd=length)
                    return True

                def packed():
                    emit(ST_IRSHIFT, sa=value + 1, sb=one, sd=length)
                    return True

                return length if numeric_layout(value, compact, packed) else None
            if kind == T_RECORDS:
                return value[2][0][1] + 1
            if kind == T_ROWS:
                return value + 1
            if kind == T_ROW_REPEAT:
                return value[2]
            return get_const_slot(T_I64, len(value.fields))

        def nested_owner(kind, value):
            if kind == T_ROW_REPEAT:
                kind, value = value[0]
            return nested_length(kind, value) - 1

        def nested_item(kind, value, pos):
            if kind == T_PRODUCT:
                return select_fields(value.fields, pos, in_bounds=True)
            if kind == T_ROW_REPEAT:
                # The outer list owns a snapshot of row references. A later
                # append to the original list must not extend this period.
                (kind, value), period, _, _ = value
                ordinal = alloc_slot()
                if ordinal is None:
                    return None
                emit(ST_IMOD, sa=pos, sb=period, sd=ordinal)
                pos = ordinal
            if kind == T_NUMBERS:
                return tagged_item(value, pos)
            if kind == T_RECORDS:
                return record_view(value, pos)
            return row_view(value, pos)

        def row_view(base, pos):
            """Read an in-bounds row as an ordinary checked numeric window."""
            kind, data = row_layouts[base]
            zero, one = get_const_slot(T_I64, 0), get_const_slot(T_I64, 1)
            start = alloc_slot(2)
            if None in (start, zero, one):
                return None
            view = kind, data, start, start + 1
            slice_starts[view] = len(body_ir)
            body_ir.extend(row_bounds(base, pos, start, start + 1, zero, one, len(body_ir) + 5))
            live_rows[view] = pos
            return (T_FIELD_ROW if isinstance(kind, tuple) else T_SEQ_SLICE), view

        def writable_row(view):
            layout = view[0]
            return view in live_rows and (layout[0] if isinstance(layout, tuple) else layout) in _LOCAL_ARRS

        def edit_row(view, method, args):
            kind, data, _, _ = view
            elem = element_kind(kind)
            if method == "pop":
                if len(args) > 1 or (args and args[0][0] not in (T_I64, T_BOOL)):
                    return None
            elif method == "clear":
                if args:
                    return None
            elif (len(args) != (2 if method == "insert" else 1) or args[-1][0] != elem
                  or (method == "insert" and args[0][0] not in (T_I64, T_BOOL))):
                return None
            request = alloc_slot(4)
            action = get_const_slot(T_I64, ST_NATIVE_ROW_EDITS[method])
            index = (args[0][1] if args else get_const_slot(T_I64, _i64_bits(-1)))
            if None in (request, action, index):
                return None
            value = args[-1][1] if args else action
            for i, src in enumerate((live_rows[view], action, index, value)):
                emit(ST_MOV, sa=src, sd=request + i)
            resized_rows.add(data)
            emit(ST_CALL_HELPER, sa=row_owners[data], sb=data, sd=request, imm=ST_NATIVE_ROW_EDIT)
            return (elem, request + 3) if method == "pop" else (T_NONE, -1)

        def unpack_window(view, count):
            use_bounds(view)
            layout, _, start, stop = view
            mixed = isinstance(layout, tuple)
            if mixed and count != len(layout):
                return None
            index = alloc_slot()
            if index is None:
                return None
            if not mixed:
                size, length = get_const_slot(T_I64, count), alloc_slot()
                if None in (length, size):
                    return None
                emit(ST_ISUB, sa=stop, sb=start, sd=length)
                ready = emit(ST_BR_IEQ, sa=length, sb=size)
                emit(ST_DEOPT)
                body_ir[ready][5] = len(body_ir)
            fields = []
            for i in range(count):
                offset, dst = get_const_slot(T_I64, i), alloc_slot()
                if None in (offset, dst):
                    return None
                emit(ST_IADD, sa=start, sb=offset, sd=index)
                load_slice(view, index, dst)
                fields.append((element_kind(layout[i] if mixed else layout), dst))
            return fields

        def copy_row(kind, view, mutable):
            # Copy at the constructor. A later write via the original
            # reference or the new list must not affect its counterpart.
            if kind == T_FIELD_ROW:
                fields = unpack_window(view, len(view[0]))
                if fields is None:
                    return None
                if not mutable:
                    return T_VTUP, tuple(fields)
                return numeric_list(fields)
            item = pack_stream((kind, view))
            if item is None:
                return None
            return convert_sequence(*item, mutable, transfer=True)

        def row_position(view, index, constant):
            use_bounds(view)
            layout, _, start, stop = view[:4]
            if isinstance(layout, tuple):
                # Only a statically known field has a single Python type.
                if constant is None or not -len(layout) <= constant < len(layout):
                    return None
                field = constant % len(layout)
                layout = layout[field]
                pos = alloc_slot()
                offset = get_const_slot(T_I64, field)
                if None in (pos, offset):
                    return None
                emit(ST_IADD, sa=start, sb=offset, sd=pos)
            else:
                length = alloc_slot()
                if length is None:
                    return None
                emit(ST_ISUB, sa=stop, sb=start, sd=length)
                pos = checked_position(index, length)
                if pos is None:
                    return None
                emit(ST_IADD, sa=pos, sb=start, sd=pos)
            return layout, pos

        def append_row(base, kind, value, *, fresh=False):
            if kind == T_OCTETS:
                return False  # No byte-string row formatter.
            # A borrowed mutable list must never become a snapshot.
            if kind in _LOCAL_ARRS and (not fresh or value in alias_slots or value in array_objects):
                return False
            immutable = kind in _READONLY_ARRS or kind == T_VTUP
            if kind == T_SEQ_SLICE:
                layout, source = value[:2]
                if (value not in row_snapshots or value in live_rows
                        or layout not in _LOCAL_ARRS + _READONLY_ARRS
                        or source in array_objects or row_owners.get(source) == base):
                    return False
                immutable = layout in _READONLY_ARRS

            if base in tuple_rows:
                return False
            kinds = _TUPLE_KIND if immutable else _LIST_KIND

            def reserve(layout, storage):
                if base not in row_layouts:
                    if len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                        return None
                    data = alloc_slot(2)
                    if data is None:
                        return None
                    add_local_array(data, storage)
                    row_layouts[base] = layout, data
                    row_owners[data] = base
                expected, data = row_layouts[base]
                return data if expected == layout else None

            def store(elem, src):
                if elem not in kinds:
                    return False
                data = reserve(kinds[elem], elem)
                if data is None:
                    return False
                emit(ST_LOCAL_APPEND, sa=data, sb=src)
                return True

            if kind in (T_VTUP, T_SINGLE_LIST, T_FIELD_LIST):
                fields = (value,) if kind == T_SINGLE_LIST else value
                if not fields or any(t not in kinds for t, _ in fields):
                    return False
                if any(t != fields[0][0] for t, _ in fields):
                    # All fields occupy one word. Preserve field types in
                    # the layout, without promoting integers to floats.
                    data = reserve(tuple(kinds[t] for t, _ in fields), T_I64)
                    if data is None:
                        return False
                    for _, src in fields:
                        emit(ST_LOCAL_APPEND, sa=data, sb=src)
                elif not all(store(*field) for field in fields):
                    return False
            elif not emit_iterable_reduce((kind, value), store):
                return False
            if base not in row_layouts:
                return False
            emit(ST_LOCAL_APPEND, sa=base, sb=row_layouts[base][1] + 1)
            return True

        def pack_stream(item, *, octets=False, tagged=False, target=None, numeric=False):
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
                # Only a direct comprehension has a known indexing relation
                # between the source cursor and destination. All other streams
                # use the same checked, growing owner as explicit append.
                producer = item[1] if item[0] == T_LISTCOMP_STREAM else None
                source, value = producer.source if producer else (None, None)
                if source == T_SEQ_ITER:
                    _, seq, cursor = value
                    stop, from_zero = seq + 1, True
                elif source == T_RANGE:
                    cursor, stop, from_zero = value
                else:
                    from_zero = False
                if from_zero:
                    emit(ST_MOV, sa=zero, sd=cursor)
                hdr = len(body_ir)
                stores = []
                first_owner = len(local_arr_slots)

                def append_item(kind, value):
                    if octets:
                        limit = get_const_slot(T_I64, 255)
                        if kind not in (T_I64, T_BOOL) or limit is None:
                            return False
                        for op, bound in ((ST_BR_IGE, zero), (ST_BR_ILE, limit)):
                            fits = emit(op, sa=value, sb=bound)
                            emit(ST_DEOPT)
                            body_ir[fits][5] = len(body_ir)
                        kind = T_I64
                    first = len(body_ir)
                    if columns or len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                        return False
                    if kind in _ALL_ARRS + (T_VTUP, T_SINGLE_LIST, T_FIELD_LIST, T_LISTCOMP_STREAM, T_SEQ_SLICE):
                        fresh = any(slot == value for slot, _ in local_arr_slots[first_owner:])
                        add_sequence(base, T_I64)
                        if not append_row(base, kind, value, fresh=fresh):
                            return False
                        columns.append((T_ROWS, base))
                    elif kind == T_NUMBER or (not octets and kind in _LIST_KIND and
                                              (tagged or needs_tags(kind, target))):
                        add_sequence(base, T_I64)
                        if not append_number(base, (kind, value)):
                            return False
                        columns.append((T_NUMBERS, base))
                    elif producer is None and kind not in _LIST_KIND:
                        return False
                    elif kind == T_VOBJ:
                        add_sequence(base, T_I64)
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
                    elif kind in _LIST_KIND:
                        add_sequence(base, kind)
                        emit(ST_LOCAL_APPEND, sa=base, sb=value)
                        columns.append((_LIST_KIND[kind], base))
                    else:
                        return False
                    stores.extend(range(first, len(body_ir)))
                    return True

                if not emit_iterable_reduce(item, append_item) or not columns:
                    return None
                # range(stop) without a filter has an exact extent and
                # supplies the destination index. Use the same checked
                # fill and store operations as an explicit sized list.
                # Any control flow that can skip an append keeps growth.
                # Sequence iteration observes the current length at each
                # header. If the body resizes the source, grow the result.
                stable = source != T_SEQ_ITER or not any(
                    row[0] in (ST_LOCAL_APPEND, ST_LOCAL_POP, ST_LOCAL_CLEAR, ST_LOCAL_INSERT,
                               ST_LOCAL_REVERSE_PREFIX)
                    and row[1] != base * 8 and (alias_slots or row[1] == seq * 8)
                    for row in body_ir[hdr:])
                if (from_zero and stable and columns[0][0] not in (T_ROWS, T_NUMBERS)
                        and body_ir[hdr][0] == ST_RANGE_NEXT and stores
                        and all(body_ir[j][0] == ST_LOCAL_APPEND for j in stores)
                        and all("JUMP" not in op and op != "FOR_ITER"
                                for _, op, _, _ in producer.ops[producer.start:producer.end - 1])):
                    body_ir[init][2] = stop * 8
                    for j in stores:
                        _, dest, item, _, _, _ = body_ir[j]
                        body_ir[j] = [ST_ARR_STORE, dest, body_ir[hdr][3], item, 0, 0]
                return columns[0]

            def append_record(kind, record):
                if numeric:
                    if kind not in (T_I64, T_F64) or columns or len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                        return False
                    base = alloc_slot(2)
                    if base is None:
                        return False
                    add_local_array(base, kind)
                    emit(ST_CALL_HELPER, sa=base, sb=record, imm=ST_HELPER_LOCAL_APPEND)
                    columns.append((_LIST_KIND[kind], base))
                    return True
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

            if not emit_iterable_reduce(item, append_record) or not columns:
                return None
            return columns[0] if numeric else (T_RECORDS, columns[0])

        def next_number(base, cursor, tag, exits):
            # Use the live word count on every advance, even after edits
            # through another reference. zip and direct iteration agree.
            raw = alloc_slot()
            if raw is None:
                return None

            def compact(code):
                exits.append(emit(ST_SEQ_NEXT, sa=base, sb=cursor, sd=raw))
                emit(ST_MOV, sa=code, sd=tag)
                return True

            def packed():
                exits.append(emit(ST_SEQ_NEXT, sa=base, sb=cursor, sd=tag))
                exits.append(emit(ST_SEQ_NEXT, sa=base, sb=cursor, sd=raw))
                return True

            if numeric_layout(base, compact, packed):
                return T_NUMBER, (raw, tag)

        def append_python_list(dest, kind, value):
            if kind == T_I64:
                helper = ST_HELPER_LIST_APPEND_I64
            elif kind == T_F64:
                helper = ST_HELPER_LIST_APPEND_F64
            elif kind in (T_PYOBJ, T_PY_LIST, T_PY_DICT, T_PY_SET):
                helper = ST_HELPER_LIST_APPEND_OBJ
            else:
                return False
            emit(ST_CALL_HELPER, sa=dest, sb=value, imm=helper)
            return True

        def unpack_array(kind, base, before, after=None):
            # Check length and snapshot all items before any target store.
            # The starred capture always owns an independent mutable list.
            minimum = before + (after or 0)
            if minimum > STENCIL_MAX_SLOTS:
                return
            limit = get_const_slot(T_I64, minimum)
            if limit is None:
                return
            valid = emit(ST_BR_IEQ if after is None else ST_BR_IGE, sa=base + 1, sb=limit)
            emit(ST_DEOPT)
            body_ir[valid][5] = len(body_ir)
            result = []
            for pos in range(minimum):
                offset = pos if pos < before else pos - minimum
                index = get_const_slot(T_I64, _i64_bits(offset))
                value = alloc_slot()
                if None in (index, value):
                    return
                emit(ST_ARR_LOAD, sa=base, sb=index, sd=value)
                result.append((element_kind(kind), value))
            if after is not None:
                bounds = constant_bounds((before, -after if after else None))
                if bounds is None:
                    return
                view = numeric_slice(kind, base, *bounds, None)
                if view is None or (middle := pack_stream(view)) is None:
                    return
                result.insert(before, middle)
            return result

        def merge_mapping(target, source, keywords):
            # Copy a snapshot of the private map in insertion order. The
            # display form overwrites values. The call form must reject a
            # duplicate immediately, before evaluating later arguments.
            if source == target:
                return False
            domain = dict_key_type.setdefault(source, T_KEY if keywords else dict_key_type.get(target, T_I64))
            kind = dict_val_type.setdefault(source, dict_val_type.get(target, T_I64))
            if ((keywords and domain != T_KEY) or dict_key_type.setdefault(target, domain) != domain
                    or dict_val_type.setdefault(target, kind) != kind):
                return False
            state, key, value = alloc_slot(4), alloc_slot(), alloc_slot()
            zero = get_const_slot(T_I64, 0)
            if None in (state, key, value, zero):
                return False
            emit(ST_CALL_HELPER, sa=source, sd=state, imm=ST_HELPER_VDICT_ITER_INIT)
            head = emit(ST_CALL_HELPER, sa=state, sb=value, sd=key, imm=ST_HELPER_VDICT_NEXT_ITEM)
            done = emit(ST_BR_INE, sa=state + 3, sb=zero)
            if keywords:
                present = alloc_slot()
                if present is None:
                    return False
                emit(ST_CALL_HELPER, sa=target, sb=key, sd=present, imm=ST_HELPER_VDICT_HAS)
                absent = emit(ST_BR_IEQ, sa=present, sb=zero)
                emit(ST_DEOPT)
                body_ir[absent][5] = len(body_ir)
            emit(ST_CALL_HELPER, sa=target, sb=key, sd=value, imm=ST_HELPER_VDICT_SET)
            body_ir[emit(ST_JMP)][5] = head
            body_ir[done][5] = len(body_ir)
            return True

        def expanded_call(stack, previous):
            # PUSH_NULL is normally elided. Here it distinguishes a call
            # with positional arguments alone from one with a keyword map.
            keywords = None
            if previous == "DICT_MERGE" and stack and stack[-1][0] == T_VDICT:
                keywords = stack.pop()[1]
            elif previous != "PUSH_NULL":
                return
            if len(stack) < 2 or stack[-2][0] != T_USER_FN:
                return
            typ, args = stack.pop()
            if typ == T_PRODUCT and not args.mutable:
                args = args.fields
            elif typ != T_VTUP:
                return
            fn = stack[-1][1][1]
            sig = fn.__code__
            if (sig.co_flags & 12 or sig.co_kwonlyargcount or len(args) > sig.co_argcount
                    or any(t not in (T_I64, T_BOOL, T_F64) for t, _ in args)):
                return
            stack.extend(args)
            if keywords is None:
                return len(args)
            if len(args) < sig.co_posonlyargcount or dict_key_type.get(keywords) != T_KEY:
                return
            # Every remaining parameter must be present, and there must
            # be no extra keys. A failed lookup retries on the Python path.
            names = sig.co_varnames[len(args):sig.co_argcount]
            count, expected = alloc_slot(), get_const_slot(T_I64, len(names))
            if None in (count, expected):
                return
            emit(ST_CALL_HELPER, sa=keywords, sd=count, imm=ST_HELPER_VDICT_LEN)
            exact = emit(ST_BR_IEQ, sa=count, sb=expected)
            emit(ST_DEOPT)
            body_ir[exact][5] = len(body_ir)
            for name in names:
                key, value = string_key(T_CONST_VSTR, name), alloc_slot()
                if None in (key, value):
                    return
                emit(ST_CALL_HELPER, sa=keywords, sb=key, sd=value, imm=ST_HELPER_VDICT_GETITEM)
                stack.append((dict_val_type[keywords], value))
            return sig.co_argcount

        def set_key(base, kind, value):
            # Iteration yields code points, not interned string ids. Don't
            # mix domains, even when their machine words happen to coincide.
            if kind == T_CHAR:
                return value if dict_key_type.setdefault(base, T_CHAR) == T_CHAR else None
            if kind == T_CONST_VSTR and len(value) == 1 and dict_key_type.get(base) == T_CHAR:
                return get_const_slot(T_I64, ord(value))
            return map_key(base, T_I64 if kind == T_BOOL else kind, value)

        def set_element(base, kind, value):
            # Reuse dict key encoding, including its per-container domain
            # guard. True and 1 are the same Python set key.
            value = set_key(base, kind, value)
            if value is None:
                return False
            emit(ST_CALL_HELPER, sa=base, sb=value, imm=ST_HELPER_VSET_ADD)
            return True

        def set_algebra(left, right, intersection):
            # Iterate the private key arrays only to fill another private
            # set. Iteration order remains inaccessible to the application.
            domain = dict_key_type.setdefault(left, dict_key_type.get(right, T_I64))
            if dict_key_type.setdefault(right, domain) != domain:
                return
            result, state, key = alloc_slot(), alloc_slot(4), alloc_slot()
            zero = get_const_slot(T_I64, 0)
            if None in (result, state, key, zero):
                return
            dict_key_type[result] = domain
            emit(ST_CALL_HELPER, sd=result, imm=ST_HELPER_VSET_NEW)
            for source in ((left,) if intersection else (left, right)):
                emit(ST_CALL_HELPER, sa=source, sd=state, imm=ST_HELPER_VDICT_ITER_INIT)
                head = emit(ST_CALL_HELPER, sa=state, sd=key, imm=ST_HELPER_VDICT_NEXT_KEY)
                done = emit(ST_BR_INE, sa=state + 3, sb=zero)
                if intersection:
                    present = alloc_slot()
                    if present is None:
                        return
                    emit(ST_CALL_HELPER, sa=right, sb=key, sd=present, imm=ST_HELPER_VDICT_HAS)
                    body_ir[emit(ST_BR_IEQ, sa=present, sb=zero)][5] = head
                emit(ST_CALL_HELPER, sa=result, sb=key, imm=ST_HELPER_VSET_ADD)
                body_ir[emit(ST_JMP)][5] = head
                body_ir[done][5] = len(body_ir)
            return result

        def set_update(base, source):
            if source[0] == T_VTUP:
                return all(set_element(base, *item) for item in source[1])
            return emit_iterable_reduce(source, lambda t, v: set_element(base, t, v))

        def emit_iterable_reduce(iter_item, on_elem, *, truth_only=False):
            if depth >= _MAX_STREAM_DEPTH:
                return False
            it_t, it_v = iter_item
            if standalone and it_t == T_VTUP and it_v and all(
                    t in _NUMBER_TAGS or t == T_NUMBER for t, _ in it_v):
                it_t, it_v = T_PRODUCT, products.Product(False, it_v)
            if it_t in nested_sources or standalone and it_t == T_FIELD_ROW:
                zero = get_const_slot(T_I64, 0)
                cursor = alloc_slot()
                if it_t == T_FIELD_ROW:
                    use_bounds(it_v)
                    fields = [(element_kind(t), None) for t in it_v[0]]
                    stop = get_const_slot(T_I64, len(fields))
                else:
                    stop = nested_length(it_t, it_v)
                if None in (zero, cursor, stop):
                    return False
                emit(ST_MOV, sa=zero, sd=cursor)

                def visit_row(_, pos):
                    view = (numeric_field(fields, pos, view=it_v, in_bounds=True)
                            if it_t == T_FIELD_ROW else nested_item(it_t, it_v, pos))
                    return view is not None and on_elem(*view)

                return emit_iterable_reduce((T_RANGE, (cursor, stop, True)), visit_row)
            if standalone and it_t == T_SEQ_SLICE_ITER:
                return emit_iterable_reduce((T_SEQ_SLICE, it_v[0]), on_elem)
            if it_t == T_GENEXPR:
                return run_genexpr(it_v, on_elem, truth_only)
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
                    ok_lc, _ = finish_child(compile_body(
                        it_v.ops, it_v.indices, dict(it_v.slots), dict(it_v.types),
                        depth=depth + 1, fb_dict=None, record_be=False,
                        inline_ret_slot=inline_ret_slot,
                        yield_cb=on_elem, freevars=it_v.freevars,
                        idx_start=it_v.start, idx_end=it_v.end,
                        init_stack=((T_LISTCOMP_BUILD, None), (T_NONE, -1), (et, es)),
                        continue_op=it_v.header,
                    ))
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
                    if st in _ALL_ARRS or st in (T_REF_SEQ, T_NUMBERS):
                        cs = alloc_slot(1)
                        if cs is None:
                            return False
                        emit(ST_MOV, sa=zero_s, sd=cs)
                        prep.append(("numbers" if st == T_NUMBERS else "seq", sv, cs, es, element_kind(st)))
                    elif standalone and st == T_SEQ_SLICE:
                        use_bounds(sv)
                        cursor = alloc_slot(1)
                        index = alloc_slot(1)
                        if cursor is None or index is None:
                            return False
                        emit(ST_MOV, sa=sv[2], sd=cursor)
                        prep.append(("slice", sv, cursor, es, index))
                    elif st == T_SEQ_ITER:
                        arr_t, arr_s, cs = sv
                        emit(ST_MOV, sa=zero_s, sd=cs)
                        prep.append(("seq", arr_s, cs, es, element_kind(arr_t)))
                    elif st in range_types:
                        prep.append((st, sv[0], sv[1], es, T_I64))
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
                    elif kind == "numbers":
                        item = next_number(a_s, b_s, e_s, exits)
                        if item is None:
                            return False
                        vtup_elems.append(item)
                    elif kind == "slice":
                        exits.append(emit(ST_RANGE_NEXT, sa=b_s, sb=a_s[3], sd=extra))
                        row_cursors.append((a_s[1], hdr, exits[-1]))
                        load_slice(a_s, extra, e_s)
                        vtup_elems.append((element_kind(a_s[0]), e_s))
                    elif kind in range_types:
                        exits.append(emit(ST_RANGE_NEXT if kind == T_RANGE else ST_RANGE_STEP_NEXT,
                                          sa=a_s, sb=b_s, sd=e_s))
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
            if standalone and it_t == T_SEQ_SLICE:
                owner, base, lo, hi = it_v[:4]
                value = alloc_slot(1)
                cursor = alloc_slot(1)
                if value is None or cursor is None:
                    return False
                use_bounds(it_v)
                emit(ST_MOV, sa=lo, sd=cursor)
                start_pc = len(body_ir)

                def read_index(_, index):
                    load_slice(it_v, index, value)
                    return on_elem(element_kind(owner), value)

                ok = emit_iterable_reduce((T_RANGE, (cursor, hi, False)), read_index)
                if ok:
                    row_cursors.append((base, start_pc, start_pc))
                return ok
            if it_t in _ALL_ARRS or it_t in (T_SEQ_ITER, T_KEY_ARR, T_REF_SEQ, T_NUMBERS):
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
                exits = []
                if arr_t == T_NUMBERS:
                    item = next_number(arr_s, cur_s, elem_s, exits)
                else:
                    exits.append(emit(ST_SEQ_NEXT, sa=arr_s, sb=cur_s, sd=elem_s))
                    item = element_kind(arr_t), elem_s
                if item is None or not on_elem(*item):
                    return False
                emit(ST_POLL_BREAKER)
                j_back = emit(ST_JMP)
                body_ir[j_back][5] = hdr
                for branch in exits:
                    body_ir[branch][5] = len(body_ir)
                return True
            if it_t in range_types:
                s_cur, bound = it_v[:2]
                elem_s = alloc_slot(1)
                if elem_s is None:
                    return False
                hdr = len(body_ir)
                br_exit = emit(ST_RANGE_NEXT if it_t == T_RANGE else ST_RANGE_STEP_NEXT,
                               sa=s_cur, sb=bound, sd=elem_s)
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
        join_moves = {}
        need_osr_after_store = False
        need_osr_after_pop = False

        # A helper may be inlined inside a loop. Reset the flags on
        # entry to this body, outside its own loop backedges.
        for name in dict.fromkeys(guards.values()):
            flag = alloc_slot(1)
            if flag is None:
                return False, None
            guard_slots[name] = flag
            emit(ST_CONST_I64, sd=flag, imm=int(name in c_local_slot))

        for idx in range(idx_start, idx_end):
            off, op, arg, argval = c_ops[idx]
            # Freeze compared operands on the producing edge. Branch consumers
            # can still use the original comparison without a temporary.
            if (standalone and stack and stack[-1][0] == T_CMP
                    and op not in ("POP_JUMP_IF_TRUE", "POP_JUMP_IF_FALSE")
                    and not (op == "RETURN_VALUE" and inline_ret_slot in (None, "PREDICATE"))
                    and not (op == "YIELD_VALUE" and truth_only and idx not in join_slots)):
                stack[-1] = truth_value(*stack[-1])
                if stack[-1][1] is None:
                    return False, None
            op_to_ir_start[idx] = len(body_ir)

            if idx in entry_stacks:
                if stack is None:
                    stack = list(entry_stacks[idx])
                elif tuple(stack) != entry_stacks[idx]:
                    incoming = entry_stacks[idx]
                    if truth_only and op == "YIELD_VALUE" and idx in join_slots and stack:
                        stack[-1] = truth_value(*stack[-1])
                        if stack[-1][1] is None:
                            return False, None
                    if (idx not in join_slots and idx not in owner_joins) or not stack or tuple(stack[:-1]) != incoming[:-1]:
                        return False, None
                    if idx in owner_joins:
                        if not bind_owner(owner_joins[idx], *stack[-1]):
                            return False, None
                    else:
                        kind, value = stack[-1]
                        prior, dest = incoming[-1]
                        if kind != prior:
                            # Preserve the Python type on both edges of a scalar
                            # choice. Add the first tag during final edge relocation
                            # so homogeneous joins still cost just a move.
                            if (not standalone or idx not in join_moves or kind not in _NUMBER_TAGS
                                    or prior not in _NUMBER_TAGS or sum(t == idx for _, t in pending_jumps) != 1):
                                return False, None
                            tag = alloc_slot()
                            if tag is None:
                                return False, None
                            # An empty-loop guard may still be inserted before
                            # this edge. Keep the actual move until relocation.
                            move = join_moves[idx]
                            join_tags[id(move)] = move, tag, _NUMBER_TAGS[prior]
                            emit(ST_CONST_I64, sd=tag, imm=_NUMBER_TAGS[kind])
                            incoming = (*incoming[:-1], (T_NUMBER, (dest, tag)))
                        # Only the fallthrough edge executes this copy.
                        emit(ST_MOV, sa=value, sd=dest)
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
                        if boxed_loop:
                            cs = boxed_constant(T_I64, cs)
                            if cs is None:
                                return False, None
                        stack.append((T_REF if boxed_loop else T_I64, cs))
                    else:
                        return False, None
                elif tv is float:
                    cs = get_const_slot(T_F64, _f64_bits(argval))
                    if cs is None:
                        return False, None
                    if boxed_loop:
                        cs = boxed_constant(T_F64, cs)
                        if cs is None:
                            return False, None
                    stack.append((T_REF if boxed_loop else T_F64, cs))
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
                elif (standalone and tv is tuple and not argval and idx + 1 < idx_end
                      and c_ops[idx + 1][1] in ("BUILD_MAP", "PUSH_NULL", "MATCH_CLASS")):
                    stack.append((T_VTUP, ()))
                elif (standalone and tv is frozenset and idx + 1 < idx_end
                      and c_ops[idx + 1][1:3] == ("SET_UPDATE", 1)):
                    # The compiler folds constant displays into a frozenset.
                    # Its order cannot escape the immediately consuming update.
                    if len(argval) >= STENCIL_MAX_INSTS:
                        return False, None
                    if all(type(k) is str for k in argval):
                        fields = tuple((T_CONST_VSTR, k) for k in sorted(argval))
                    elif (fields := constant_fields(argval)) is None:
                        return False, None
                    stack.append((T_VTUP, fields))
                elif (standalone and tv is slice and type(argval.step) is int
                      and all(x is None or type(x) is int for x in (argval.start, argval.stop))):
                    slots = []
                    for x in (argval.start, argval.stop, argval.step):
                        if x is None:
                            slots.append(None)
                            continue
                        slot = get_const_slot(T_I64, _i64_bits(max(-sys.maxsize, min(sys.maxsize, x))))
                        if slot is None:
                            return False, None
                        slots.append(slot)
                    stack.append((T_SLICE_ARGS, tuple(slots)))
                elif (tv is slice and argval.step is None
                      and (argval.start is None or type(argval.start) is int)
                      and (argval.stop is None or type(argval.stop) is int)):
                    # CPython saturates slice bounds to Py_ssize_t. Wrapping
                    # before clipping to the array length can change the sign.
                    bounds = tuple(None if value is None else max(-sys.maxsize - 1, min(sys.maxsize, value))
                                   for value in (argval.start, argval.stop))
                    stack.append((T_CONST_SLICE, bounds))
                elif argval is None:
                    stack.append((T_REF, none_slot) if references and none_slot is not None else (T_NONE, -1))
                elif (standalone and tv is tuple and argval
                      and (len(argval) <= STENCIL_MAX_FIELDS or (len(argval) < STENCIL_MAX_INSTS and idx + 1 < idx_end
                                                                 and c_ops[idx + 1][1] == "LIST_EXTEND"))
                      and (fields := constant_fields(argval)) is not None):
                    # CPython also folds a list in a for-loop into a
                    # constant tuple. Iterate it with the product cursor
                    # regardless of the arity used for tuple unpacking.
                    if ((len(fields) > 4 or any(t in (T_NONE, T_PRODUCT) for t, _ in fields)
                         or (idx + 1 < idx_end and c_ops[idx + 1][1] == "GET_ITER"))
                            and not (idx + 1 < idx_end and c_ops[idx + 1][1] == "LIST_EXTEND")):
                        product = fixed_product(fields, False)
                        if product is None:
                            return False, None
                        stack.append(product)
                    else:
                        stack.append((T_VTUP, fields))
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

            elif (op == "LOAD_FAST" or standalone and (op == "LOAD_FAST_CHECK"
                    or op in ("LOAD_NAME", "LOAD_GLOBAL") and argval in namespace)):
                nm = argval
                if op != "LOAD_FAST":
                    if op == "LOAD_NAME" and _direct_site:
                        _direct_site(op)
                    if not whole_body or any(t == T_SAVED_LOCAL and v[0] == nm for t, v in stack):
                        return False, None
                    if idx in guards:
                        if nm not in c_local_slot and not previous_binding(nm):
                            return False, None
                        if not require_nonzero(guard_slots[nm]):
                            return False, None
                if nm not in c_local_slot:
                    return False, None
                typ, slot = c_local_type[nm], c_local_slot[nm]
                if standalone and typ == T_NUMBER and slot in carried_numbers:
                    slot = tuple(copy_scalar(word) for word in slot)
                    if None in slot:
                        return False, None
                if (standalone and typ in range_types) or (range_inputs and typ == T_RANGE_STEP):
                    # Reusable range values never donate their own cursor.
                    cursor = alloc_slot(2)
                    if cursor is None:
                        return False, None
                    emit(ST_MOV, sa=slot[0], sd=cursor)
                    emit(ST_MOV, sa=slot[0] + 1, sd=cursor + 1)
                    slot = (cursor, slot[1]) if typ == T_RANGE_STEP else (cursor, cursor + 1, slot[2])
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

            elif standalone and op in ("DELETE_FAST", "DELETE_DEREF", "DELETE_GLOBAL", "DELETE_NAME"):
                if op == "DELETE_DEREF" and (argval not in scope_code.co_cellvars or freevars or is_genexpr):
                    return False, None
                if op in ("DELETE_GLOBAL", "DELETE_NAME") and argval not in namespace:
                    return False, None
                if _direct_site:
                    _direct_site(op)
                # Slots hold unboxed values. Invalidation must still raise
                # on an unbound path, including a second deletion.
                if (not whole_body or argval not in c_local_slot
                        or c_local_type[argval] not in (T_I64, T_BOOL, T_F64, T_NONE)):
                    return False, None
                if idx in guards and not require_nonzero(guard_slots[argval]):
                    return False, None
                if argval in guard_slots:
                    emit(ST_CONST_I64, sd=guard_slots[argval], imm=0)

            elif op == "STORE_FAST" or standalone and op in ("STORE_DEREF", "STORE_GLOBAL", "STORE_NAME"):
                if not stack:
                    return False, None
                if op == "STORE_DEREF" and (argval not in scope_code.co_cellvars or freevars or is_genexpr):
                    return False, None
                if op in ("STORE_NAME", "STORE_GLOBAL") and argval not in namespace:
                    return False, None
                if op != "STORE_FAST" and _direct_site:
                    _direct_site(op)
                if op == "STORE_NAME" and argval == ".result":
                    if idx != idx_end - 3 or len(stack) != 1:
                        return False, None
                    module_result = stack.pop()
                    continue
                typ, val = stack.pop()
                nm = argval
                if (nm in guard_slots and typ != T_SAVED_LOCAL
                        and not any(t == T_SAVED_LOCAL and v[0] == nm for t, v in stack)):
                    # A presence flag cannot preserve the contents of a
                    # reused virtual record, stream or other transient value.
                    if typ not in (T_I64, T_F64, T_BOOL, T_NUMBERS) + _LOCAL_ARRS + _READONLY_ARRS:
                        return False, None
                    emit(ST_CONST_I64, sd=guard_slots[nm], imm=1)
                if standalone and typ == T_PRINT_PARTS:
                    if not nm.startswith(".output_") or nm in c_local_slot:
                        return False, None
                    c_local_type[nm], c_local_slot[nm] = typ, val
                    continue
                if typ == T_LIST_COPY:
                    # Reuse storage only for an unaliased binding. Nothing can
                    # observe the old allocation across the assignment.
                    kind, src = val
                    if depth or any(t not in (T_RANGE, T_RANGE_STEP) for t, _ in stack):
                        return False, None
                    repeated = any(o == "JUMP_BACKWARD" and target <= off
                                   for _, o, _, target in c_ops[idx:])
                    if (nm in c_local_slot or repeated) and (
                            c_ops is not ops or not decoded.local_uses().reusable_copy(nm)):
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
                        add_local_array(dst, element_kind(kind))
                        emit(ST_INIT_FILL, sa=dst, sb=zero, sd=zero)
                        c_local_slot[nm] = fresh_lists[nm] = dst
                        c_local_type[nm] = kind
                    emit(ST_LOCAL_COPY, sa=dst, sb=src)
                    continue
                if (private_lists and typ == T_BOUND_METHOD and val[0] in _LOCAL_ARRS
                        and val[2] in ("insert", "pop", "reverse", "clear", "append")):
                    if ((depth and not standalone) or nm in c_local_slot or c_ops[idx-1][1] != "LOAD_ATTR"
                            or any("JUMP" in op0 or op0 == "FOR_ITER" for _, op0, _, _ in c_ops[:idx])):
                        return False, None
                    if standalone:
                        # Like an iterator, a bound method owns the receiver
                        # selected at lookup even across a later rebinding.
                        kind, owner, method = val
                        if not whole_body or owner in array_objects or _repeated_site(c_ops, idx, idx_end):
                            return False, None
                        saved = retain_owner(kind, owner)
                        if saved is None:
                            return False, None
                        val = kind, saved, method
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
                if standalone and typ in _ROW_WINDOWS and len(val) == 4 and val[1] in row_owners:
                    # A selection may be evaluated again on a backedge while
                    # an earlier binding still refers to the previous row.
                    frozen = (*val[:2], copy_scalar(val[2]), copy_scalar(val[3]))
                    if None in frozen:
                        return False, None
                    slice_starts[frozen] = slice_starts[val]
                    if val in live_rows:
                        ordinal = copy_scalar(live_rows[val])
                        if ordinal is None:
                            return False, None
                        live_rows[frozen] = ordinal
                    val = frozen
                if (standalone and (typ in _LOCAL_ARRS + _READONLY_ARRS
                                    or typ == T_NUMBERS and (nm in rebound or nm in alias_locals))
                        and (nm in rebound or nm in guard_slots or val in alias_slots)):
                    if not bind_sequence(nm, typ, val):
                        return False, None
                    continue
                if (standalone and c_local_type.get(nm) == T_NUMBER
                        and carried_numbers.get(c_local_slot[nm]) is c_local_slot):
                    words = numeric_words((typ, val))
                    if None in words or not copy_fields(c_local_slot[nm], words):
                        return False, None
                    continue
                if standalone and typ == T_NUMBER:
                    if nm in c_local_slot:
                        # Indexed reads reveal their numeric tags only in
                        # the loop body. Retry with a tagged seed at entry.
                        if (loop_joins is not None and whole_body and c_local_type[nm] == T_I64
                                and _repeated_site(c_ops, idx, idx_end)):
                            loop_joins.add((T_NUMBER, scope_code, idx, nm))
                        return False, None
                    saved = copy_scalar(val[0]), copy_scalar(val[1])
                    if None in saved:
                        return False, None
                    c_local_slot[nm] = saved
                    c_local_type[nm] = typ
                    continue
                if typ == T_SINGLE_LIST:
                    if nm in c_local_slot or len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                        return False, None
                    et, es = val
                    arr_slot = alloc_slot(2)
                    one = get_const_slot(T_I64, 1)
                    if arr_slot is None or one is None:
                        return False, None
                    add_sequence(arr_slot, et)
                    if repeated_owners and arr_slot in repeated_owners:
                        bindings[idx] = arr_slot
                    emit(ST_INIT_FILL, sa=arr_slot, sb=one, sd=es)
                    c_local_slot[nm] = arr_slot
                    c_local_type[nm] = _LIST_KIND[et]
                elif typ == T_I64_ARR_RO and ST_ARG_I64_ROWS in arg_kinds:
                    if nm in c_local_slot:
                        return False, None
                    # Capture the pair before another row selection can change it.
                    dst = alloc_slot(2)
                    if dst is None:
                        return False, None
                    if val in row_sources:
                        row_sources[dst] = row_sources[val]
                    emit(ST_MOV, sa=val, sd=dst)
                    emit(ST_MOV, sa=val + 1, sd=dst + 1)
                    c_local_slot[nm] = dst
                    c_local_type[nm] = typ
                elif (typ in _LOCAL_ARRS or typ in _STREAM_TYPES or typ in (T_RECORDS, T_EMPTY_LOCAL, T_KEY_ARR, T_ROWS, T_ROW_BUILDER, T_NUMBERS)
                      or (standalone and (typ in _PRIVATE_TEXT or typ in _READONLY_ARRS
                                          or typ in _ROW_WINDOWS + (T_PRODUCT, T_TOKEN, T_NONE, T_ROW_REPEAT, T_RANGE, T_RANGE_STEP, T_OCTETS)))
                      or (direct_calls is not None and typ in _WRITABLE_ARRS)):
                    if typ in _STREAM_TYPES and typ != T_LISTCOMP_STREAM:
                        # Both engines initialize these cursors at consumption.
                        # A single load in a loop can replay an exhausted iterator.
                        reads = [pos for pos, (_, op0, _, name) in enumerate(c_ops)
                                 if op0 in ("LOAD_FAST", "LOAD_FAST_CHECK") and name == nm]
                        if (not whole_body or len(reads) != 1
                                or _repeated_site(c_ops, idx, idx_end)
                                or _repeated_site(c_ops, reads[0], idx_end)):
                            return False, None
                        saved = retain_source((typ, val))
                        if saved is None:
                            return False, None
                        typ, val = saved
                    if nm in c_local_slot:
                        return False, None
                    if standalone and typ == T_NUMBERS and val in alias_slots:
                        val = retain_owner(typ, val)
                        if val is None:
                            return False, None
                    if repeated_owners:
                        # Descriptor aliases survive inlining and shallow
                        # views. A deferred stream may hold any of them.
                        if typ in _STREAM_TYPES:
                            bindings[idx] = None
                        elif typ == T_PRODUCT and val in repeated_owners:
                            bindings[idx] = val
                        elif typ in (T_RECORDS, T_ROW_REPEAT):
                            owner = nested_owner(typ, val)
                            if owner in repeated_owners:
                                bindings[idx] = owner
                        elif typ in _ALL_ARRS + _ROW_WINDOWS + (T_EMPTY_LOCAL, T_ROWS, T_NUMBERS):
                            owner = row_owners.get(val[1], val[1]) if typ in _ROW_WINDOWS else val
                            if owner in repeated_owners:
                                bindings[idx] = owner
                    c_local_slot[nm] = val
                    c_local_type[nm] = typ
                elif typ in (T_REF_BUILDER, T_REF_SEQ):
                    if nm in c_local_slot:
                        return False, None
                    c_local_slot[nm] = val
                    c_local_type[nm] = typ
                elif typ in (T_PY_LIST, T_PY_DICT, T_PY_SET, T_VDICT, T_VSET):
                    if (standalone and typ in (T_VDICT, T_VSET)
                            and c_ops[idx - 1][1] not in ("BUILD_MAP", "CALL", "POP_ITER", "BUILD_SET", "SET_UPDATE", "SET_ADD", "DICT_UPDATE")
                            and (c_ops[idx - 1][1] != "LOAD_FAST" or _repeated_site(c_ops, idx, idx_end))):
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
                    if standalone:
                        if not copy_fields((dst_re, dst_im), val):
                            return False, None
                    else:
                        if val[0] != dst_re:
                            emit(ST_MOV, sa=val[0], sd=dst_re)
                        if val[1] != dst_im:
                            emit(ST_MOV, sa=val[1], sd=dst_im)
                elif typ == T_VTUP:
                    if standalone and any(t not in (T_I64, T_F64, T_BOOL) for t, _ in val):
                        return False, None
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
                    if not copy_fields((s for _, s in dst_elems), (s for _, s in val)):
                        return False, None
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
                    if not copy_fields((d0, d1), val):
                        return False, None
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
                        if repeated_owners and (owners := record_dependencies(val)):
                            bindings[idx] = owners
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
                            if not widen or typ != T_F64 or c_local_type[nm] != T_I64:
                                return False, None
                            if standalone:
                                # An inlined scope owns its scalar locals. A
                                # fused consumer shares the enclosing scope.
                                if (scope_start is None or is_genexpr or recursive
                                        or any(t not in iter_sources for t, _ in stack)):
                                    return False, None
                            elif (c_ops is not ops or c_local_type is not local_type
                                  or direct_calls is not None or private_lists
                                  or nm in init_arg_slots or has_heap_writes):
                                return False, None
                            from ._stencil_graph import promote_zero
                            header = promote_zero(body_ir, const_inits, dst, val, start=scope_start or 0)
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
                        if stack and not preserve_stack(dst):
                            return False, None
                        if boxed_loop and typ == T_REF:
                            # Results reuse their owner slot next iteration.
                            # A local copy may outlive that result.
                            emit(ST_CALL_HELPER, sa=val, sd=dst, imm=ST_HELPER_REF_HOLD)
                        else:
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

            elif op == "LOAD_IMPORTED":
                if depth >= inline_limit:
                    return False, None
                if type(argval) is type(sys):
                    stack.append((T_MODULE, argval))
                elif inline_target(argval, helper_budget):
                    stack.append((T_USER_FN, (None, argval)))
                else:
                    return False, None

            elif op == "LOAD_GLOBAL" or op == "LOAD_NAME" and namespace:
                name = argval
                if direct_calls is not None and name in direct_calls:
                    stack.append((T_DIRECT_FN, name))
                elif name in ("range", "ord", "abs", "len", "list", "sum", "max", "min", "any", "all",
                            "zip", "enumerate", "map", "filter", "isinstance", "set", "dict"):
                    stack.append((T_GLOBAL, name))
                elif (standalone and name in ("tuple", "bytes", "bytearray", "reversed", "object", "bool", "int", "float", "hash") and name not in fn_globals
                      and type(fn.__builtins__) is dict and fn.__builtins__.get(name) is getattr(builtins, name)):
                    stack.append((T_GLOBAL, name))
                elif standalone and (name in TUPLE_INTRINSICS or name in ROW_INTRINSICS
                                     or not depth and name in (CAPTURE_OUTPUT, SHA256_HEX, *SORTED_COUNTS)):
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
                elif not standalone and name == "float" and fn_globals.get("float", float) is float:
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
                elif (standalone and name in fn_globals and (alias := next((
                        key for key in (*_MATH_1_IDS, "sqrt", "fabs", "isqrt")
                        if key != name and fn_globals[name] is vars(math)[key]), None))):
                    # The driver admits only direct uses of aliased math functions.
                    stack.append((T_GLOBAL, alias))
                elif (standalone and name in NATIVE_MATH_CONSTANTS
                      and type(fn_globals.get(name)) is float and fn_globals[name] is vars(math).get(name)):
                    slot = get_const_slot(T_F64, _f64_bits(fn_globals[name]))
                    if slot is None:
                        return False, None
                    stack.append((T_F64, slot))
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
                    if not standalone and not add_gguard("isqrt", math.isqrt):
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
                    if standalone and recursive is not None and cand is recursive[0]:
                        # A self-call jumps to the already admitted body. It
                        # does not inline another copy at this nesting depth.
                        budget = STENCIL_MAX_CODE
                    if depth < inline_limit and inline_target(cand, budget):
                        stack.append((T_USER_FN, (name, cand)))
                    elif (not standalone and depth < inline_limit and type(cand) is type(sys)
                          and add_gguard(name, cand)):
                        stack.append((T_MODULE, cand))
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
                elif standalone and cc_obj is tuple:
                    stack.append((T_COMMON_CONST, "tuple"))
                else:
                    return False, None

            elif op == "IS_OP":
                if len(stack) < 2:
                    return False, None
                rt, rv = stack.pop()
                lt, lv = stack.pop()
                if argval == 0 and lt == T_GLOBAL and rt == T_COMMON_CONST and lv == rv:
                    if standalone and (lv in fn_globals or type(fn.__builtins__) is not dict
                                       or fn.__builtins__.get(lv) is not getattr(builtins, lv)):
                        return False, None
                    # Select CPython's ordinary call arm for tuple(genexpr).
                    # The shared materializer handles the entire stream.
                    if lv != "tuple":
                        guard_flags |= ST_GUARD_ANY if lv == "any" else ST_GUARD_ALL
                    stack.append((T_CONST_BOOL, lv != "tuple"))
                    continue
                if standalone:
                    if lt in _ROW_WINDOWS and rt in _ROW_WINDOWS:
                        if not writable_row(lv) or not writable_row(rv):
                            return False, None
                        if lv[1] == rv[1]:
                            stack.append((T_CMP, ("!=" if arg else "==",
                                                  live_rows[lv], live_rows[rv], T_I64)))
                        else:
                            different = get_const_slot(T_I64, int(bool(arg)))
                            if different is None:
                                return False, None
                            stack.append((T_BOOL, different))
                        continue
                    if lt == rt == T_BOOL:
                        stack.append((T_CMP, ("!=" if arg else "==", lv, rv, T_I64)))
                        continue
                    if (lt in products.LISTS and rt in products.LISTS
                            and (lv in alias_slots or rv in alias_slots)):
                        dest = alloc_slot(1)
                        if dest is None:
                            return False, None
                        emit(ST_CALL_HELPER, sa=lv, sb=rv, sd=dest, imm=ST_NATIVE_SAME)
                        if arg:
                            one = get_const_slot(T_I64, 1)
                            if one is None:
                                return False, None
                            emit(ST_IXOR, sa=dest, sb=one, sd=dest)
                        stack.append((T_BOOL, dest))
                        continue
                    if lt == rt == T_VOBJ and isinstance(lv[2], tuple) and isinstance(rv[2], tuple):
                        # Column identity is the allocation and the normalized
                        # ordinal, including references from shallow repeats.
                        left, i = lv[2][0][1]
                        right, j = rv[2][0][1]
                        if left == right:
                            stack.append((T_CMP, ("!=" if arg else "==", i, j, T_I64)))
                            continue
                    if T_VOBJ in (lt, rt):
                        same = lt == rt and lv is rv
                    else:
                        same = products.identity(lt, lv, rt, rv)
                    if same is None:
                        return False, None
                    dest = get_const_slot(T_I64, int(same != bool(arg)))
                    if dest is None:
                        return False, None
                    stack.append((T_BOOL, dest))
                    continue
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

            elif standalone and op == "LIST_EXTEND":
                if (argval != 1 or len(stack) < 2 or stack[-2][0] != T_LISTCOMP_BUILD
                        or stack[-1][0] != T_VTUP or not stack[-1][1]):
                    return False, None
                items = stack.pop()[1]
                stack.pop()
                result = literal_list(items)
                if result is None:
                    return False, None
                stack.append(result)

            elif op == "BUILD_LIST":
                if argval == 0:
                    if standalone and array_seed_call():
                        stack.append((T_FIELD_LIST, ()))
                        continue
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
                    if ((typed_lists and nxt_op == "STORE_FAST")
                            or (standalone and nxt_op in ("RETURN_VALUE", "CALL", "CALL_KW", "LOAD_FAST"))):
                        name = c_ops[idx + 1][3] if nxt_op == "STORE_FAST" else None
                        if row_builders and name in row_builders:
                            base = alloc_slot(4)
                            zero = get_const_slot(T_I64, 0)
                            if None in (base, zero) or len(local_arr_slots) + 2 > STENCIL_MAX_LOCAL_ARRS:
                                return False, None
                            add_sequence(base, T_I64)
                            add_local_array(base + 2, T_I64)
                            emit(ST_INIT_FILL, sa=base, sb=zero, sd=zero)
                            row_layouts[base] = T_I64_ARR_LOCAL, base + 2
                            row_owners[base + 2] = base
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
                        add_sequence(arr_slot, T_I64)
                        emit(ST_INIT_FILL, sa=arr_slot, sb=zero, sd=zero)
                        # All aliases must see the same layout, including
                        # on paths that skip the first append.
                        kinds = writes.get(name, ())
                        tagged = len(kinds) > 1 or T_NUMBER in kinds
                        stack.append((T_NUMBERS if tagged else T_EMPTY_LOCAL, arr_slot))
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
                    add_sequence(base, T_I64)
                    emit(ST_INIT_FILL, sa=base, sb=zero, sd=zero)
                    for _, value in stack[-argval:]:
                        if not append_fresh_record(base, value):
                            return False, None
                    del stack[-argval:]
                    stack.append((T_RECORDS, record_lists[base]))
                elif (standalone and len(stack) >= argval and (argval > 1 or (
                        idx + 1 < idx_end and c_ops[idx + 1][1] in (
                            "STORE_FAST", "CALL", "GET_ITER", "RETURN_VALUE", "MATCH_SEQUENCE", "MATCH_MAPPING")))):
                    items = stack[-argval:]
                    del stack[-argval:]
                    result = literal_list(items)
                    if result is None:
                        return False, None
                    stack.append(result)
                elif (not standalone and c_ops is decoded.ops and idx in decoded.indexed_tables
                      and len(stack) >= argval and all(t in _NUMBER_TAGS for t, _ in stack[-argval:])):
                    fields = tuple(stack[-argval:])
                    del stack[-argval:]
                    stack.append((T_VTUP, fields))
                elif argval == 1 and stack:
                    et, es = stack.pop()
                    if et not in (T_I64, T_F64) and not (standalone and et == T_BOOL):
                        return False, None
                    stack.append((T_SINGLE_LIST, (et, es)))
                else:
                    return False, None

            elif standalone and op == "BUILD_SET":
                base = alloc_slot()
                if base is None or arg > len(stack):
                    return False, None
                emit(ST_CALL_HELPER, sd=base, imm=ST_HELPER_VSET_NEW)
                start = len(stack) - arg
                if not all(set_element(base, *item) for item in stack[start:]):
                    return False, None
                del stack[start:]
                stack.append((T_VSET, base))

            elif standalone and op in ("SET_ADD", "SET_UPDATE"):
                # The depth is relative to the stack after popping the item.
                # A comprehension may have multiple live loop iterators.
                if not 1 <= arg < len(stack) or stack[-arg-1][0] != T_VSET:
                    return False, None
                item = stack.pop()
                base = stack[-arg][1]
                if op == "SET_ADD":
                    if not set_element(base, *item):
                        return False, None
                elif not set_update(base, item):
                    return False, None

            elif standalone and op in ("DICT_MERGE", "DICT_UPDATE"):
                if arg != 1 or len(stack) < 2 or stack[-1][0] != T_VDICT or stack[-2][0] != T_VDICT:
                    return False, None
                source = stack.pop()[1]
                if not merge_mapping(stack[-1][1], source, op == "DICT_MERGE"):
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
                virtual = standalone or private_map_target(idx)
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

            elif standalone and op == "MATCH_CLASS":
                # Builtin "match self" classes bind the subject itself. No
                # user-defined instance checks or attribute lookup.
                if (len(stack) < 3 or arg not in (0, 1) or stack.pop() != (T_VTUP, ())
                        or stack[-1][0] != T_GLOBAL):
                    return False, None
                cls = stack.pop()[1]
                subject = stack.pop()
                kinds = {"int": (T_I64, T_BOOL), "bool": (T_BOOL,), "float": (T_F64,),
                         "set": (T_VSET,), "dict": (T_VDICT,)}
                if cls not in kinds or subject[0] not in (T_BOOL, T_I64, T_F64, T_VSET, T_VDICT):
                    return False, None
                if subject[0] in kinds[cls]:
                    stack.append((T_VTUP, (subject,) if arg else ()))
                else:
                    stack.append((T_NONE, -1))

            elif standalone and op == "MATCH_KEYS":
                # CPython tests the optional tuple immediately. Branch on
                # missing keys before any value load, preserving the next case.
                if (len(stack) < 2 or stack[-2][0] != T_VDICT or idx + 2 >= idx_end
                        or c_ops[idx+1][1:3] != ("COPY", 1)
                        or c_ops[idx+2][1] != "POP_JUMP_IF_NONE"):
                    return False, None
                target = c_off_to_idx.get(c_ops[idx+2][3])
                base = stack[-2][1]
                kind, keys = stack[-1]
                if kind == T_CONST_KWNAMES:
                    keys = tuple((T_CONST_VSTR, key) for key in keys)
                elif kind != T_VTUP:
                    return False, None
                if target is None or not keys or base not in dict_val_type:
                    return False, None
                pattern_cleanup.add(target)
                zero, found = get_const_slot(T_I64, 0), alloc_slot()
                fields = []
                for typ, slot in keys:
                    key, dest = map_key(base, typ, slot), alloc_slot()
                    if None in (zero, found, key, dest):
                        return False, None
                    emit(ST_CALL_HELPER, sa=base, sb=key, sd=found, imm=ST_HELPER_VDICT_HAS)
                    if not emit_jump(ST_BR_IEQ, target, (*stack, (T_NONE, -1)), sa=found, sb=zero):
                        return False, None
                    emit(ST_CALL_HELPER, sa=base, sb=key, sd=dest, imm=ST_HELPER_VDICT_GETITEM)
                    fields.append((dict_val_type[base], dest))
                stack.append((T_VTUP, tuple(fields)))

            elif standalone and op in ("MATCH_SEQUENCE", "MATCH_MAPPING", "GET_LEN"):
                if not stack:
                    return False, None
                kind, value = stack[-1]
                if kind not in _LOCAL_ARRS + _READONLY_ARRS + (T_PRODUCT, T_VTUP, T_I64_PAIR, T_VDICT):
                    return False, None
                if op != "GET_LEN":
                    if idx + 1 < idx_end and c_ops[idx+1][1] == "POP_JUMP_IF_FALSE":
                        pattern_cleanup.add(c_off_to_idx.get(c_ops[idx+1][3]))
                    stack.append((T_CONST_BOOL, (op == "MATCH_MAPPING") == (kind == T_VDICT)))
                else:
                    if kind == T_VDICT:
                        size = alloc_slot()
                        if size is None:
                            return False, None
                        emit(ST_CALL_HELPER, sa=value, sd=size, imm=ST_HELPER_VDICT_LEN)
                    elif kind in _LOCAL_ARRS + _READONLY_ARRS:
                        size = copy_scalar(value + 1)
                    else:
                        size = get_const_slot(T_I64, len(value.fields if kind == T_PRODUCT else value))
                    if size is None:
                        return False, None
                    stack.append((T_I64, size))

            elif standalone and op == "UNPACK_EX":
                if not stack:
                    return False, None
                before, after = arg & 255, arg >> 8
                kind, value = stack.pop()
                if kind in _LOCAL_ARRS + _READONLY_ARRS:
                    elems = unpack_array(kind, value, before, after)
                    if elems is None:
                        return False, None
                elif kind in (T_PRODUCT, T_VTUP, T_I64_PAIR):
                    fields = (value.fields if kind == T_PRODUCT else value if kind == T_VTUP
                              else tuple((T_I64, slot) for slot in value))
                    if len(fields) < before + after or any(t not in _LIST_KIND for t, _ in fields):
                        return False, None
                    elems = products.snapshot(fields, copy_scalar)
                    if elems is None:
                        return False, None
                    end = len(elems) - after
                    captured = elems[before:end]
                    middle = numeric_list(captured) if captured else numeric_column(T_I64, ())
                    if middle is None:
                        return False, None
                    elems = [*elems[:before], middle, *elems[end:]]
                else:
                    return False, None
                stack.extend(reversed(elems))

            elif op == "UNPACK_SEQUENCE":
                cnt = argval
                if not stack:
                    return False, None
                ut, uv = stack[-1]
                if standalone and ut in _LOCAL_ARRS + _READONLY_ARRS:
                    stack.pop()
                    elems = unpack_array(ut, uv, cnt)
                    if elems is None:
                        return False, None
                elif standalone and ut == T_PRODUCT:
                    stack.pop()
                    elems = products.snapshot(uv.fields, copy_scalar)
                    if elems is None:
                        return False, None
                elif standalone and ut in _ROW_WINDOWS and len(uv) == 4:
                    stack.pop()
                    elems = unpack_window(uv, cnt)
                    if elems is None:
                        return False, None
                elif ut == T_VTUP:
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
                if (standalone and argval == 1 and len(stack) >= 2
                        and stack[-2][0] == T_LISTCOMP_BUILD):
                    # Large literals use BUILD_LIST 0 and a run of depth-one
                    # appends. Keep only consecutive constant operands. Each
                    # load still passes through normal type and range checks.
                    if (idx < idx_start + 2 or c_ops[idx - 1][1] != "LOAD_CONST"
                            or idx in entry_stacks or idx - 1 in entry_stacks
                            or stack[-1][0] not in _NUMBER_TAGS):
                        return False, None
                    item = stack.pop()
                    _, items = stack.pop()
                    if items is None:
                        if c_ops[idx - 2][1:3] != ("BUILD_LIST", 0):
                            return False, None
                        items = []
                    items.append(item)
                    if (idx + 2 < idx_end and c_ops[idx + 1][1] == "LOAD_CONST"
                            and c_ops[idx + 2][1:3] == ("LIST_APPEND", 1)):
                        stack.append((T_LISTCOMP_BUILD, items))
                    else:
                        result = literal_list(tuple(items))
                        if result is None:
                            return False, None
                        stack.append(result)
                    continue
                if references and argval == 2 and len(stack) >= 3 and stack[-3][0] == T_REF_BUILDER:
                    typ, value = stack.pop()
                    if typ not in (T_REF, T_REF_SEQ):
                        return False, None
                    emit(ST_CALL_HELPER, sa=stack[-2][1], sb=reference_slot(typ, value),
                         imm=ST_HELPER_LOCAL_APPEND)
                    continue
                if (yield_cb is None or not stack or (argval != 2 and not (
                        standalone and 2 < argval < len(stack) and stack[-1-argval][0] == T_LISTCOMP_BUILD))):
                    return False, None
                yt, yv = stack.pop()
                if (standalone and yt == T_VOBJ and (fresh_record is None
                        or fresh_record[0] != idx or fresh_record[1] is not yv)):
                    return False, None
                if not yield_cb(yt, yv):
                    return False, None

            elif standalone and op == "BUILD_INTERPOLATION":
                # Formatting and conversion are metadata, never evaluated by
                # the constructor. All expression values have already run.
                if arg & 1 and (not stack or stack.pop()[0] != T_CONST_VSTR):
                    return False, None
                if (len(stack) < 2 or stack[-1][0] != T_CONST_VSTR
                        or stack[-2][0] not in (T_I64, T_F64, T_BOOL)):
                    return False, None
                expr = stack.pop()
                kind, value = stack.pop()
                snapshot = copy_scalar(value)
                if snapshot is None:
                    return False, None
                stack.append((T_INTERPOLATION, ((kind, snapshot), expr)))

            elif standalone and op == "BUILD_TEMPLATE":
                if len(stack) < 2 or stack[-2][0] != T_CONST_KWNAMES or stack[-1][0] != T_VTUP:
                    return False, None
                fields, strings = stack.pop()[1], stack.pop()[1]
                if len(strings) != len(fields) + 1 or any(t != T_INTERPOLATION for t, _ in fields):
                    return False, None
                stack.append((T_TEMPLATE, (strings, fields)))

            elif op == "BUILD_TUPLE":
                cnt = argval
                if cnt < 1 or len(stack) < cnt:
                    return False, None
                items = [stack.pop() for _ in range(cnt)]
                items.reverse()
                if standalone and idx + 1 < idx_end and c_ops[idx+1][1] == "BUILD_TEMPLATE":
                    stack.append((T_VTUP, tuple(items)))
                    continue
                # In a direct unary call the leading unpack can bind the
                # evaluated fields as parameters. No tuple or new list owner
                # needs to survive a backedge. Use the hosted projection proof.
                if (standalone and idx + 1 < idx_end and c_ops[idx + 1][1:3] == ("CALL", 1)
                        and stack and stack[-1][0] == T_USER_FN
                        and any(t in _ALL_ARRS + (T_NUMBERS,) for t, _ in items)
                        and all(t in products.SCALARS + _ALL_ARRS + (T_NUMBERS,) for t, _ in items)):
                    target = stack[-1][1][1]
                    entry = target.__code__
                    if entry.co_argcount == 1 and (target.__defaults__ is None
                                                  or not tuple.__len__(target.__defaults__)):
                        projection = _project_inputs(entry, decoded.inline(entry)[0])
                        if projection and len(projection[0]) == cnt:
                            stack.append((T_UNPACK_CALL, (target, projection, items)))
                            continue
                # A direct constant projection needs no common storage
                # type. All operands have already been evaluated in order.
                if (idx + 2 < idx_end and c_ops[idx+1][1] == "LOAD_CONST"
                        and type(c_ops[idx+1][3]) is int
                        and c_ops[idx+2][1:3] == ("BINARY_OP", 26)
                        and -cnt <= c_ops[idx+1][3] < cnt
                        and items[c_ops[idx+1][3]][0] in (T_I64, T_F64, T_BOOL, T_CHAR)
                        and all(t in (T_I64, T_F64, T_BOOL, T_CHAR, T_PY_LIST) + _ALL_ARRS
                                for t, _ in items)):
                    stack.append((T_VTUP, tuple(items)))
                elif boxed and all(t == T_REF for t, _ in items):
                    stack.append((T_VTUP, tuple(items)))
                elif not standalone and cnt == 2 and items[0][0] == T_I64 and items[1][0] == T_I64:
                    stack.append((T_I64_PAIR, (items[0][1], items[1][1])))
                elif standalone and cnt <= 4 and all(t == T_ROWS for t, _ in items):
                    stack.append((T_VTUP, tuple(items)))
                elif ((cnt <= 4 or (not standalone and c_ops is decoded.ops and idx in decoded.indexed_tables))
                      and all(t in (T_I64, T_F64, T_BOOL, T_CHAR) for t, _ in items)):
                    stack.append((T_VTUP, tuple(items)))
                elif standalone and not (idx + 1 < idx_end and c_ops[idx + 1][1] == "LOAD_CONST"
                                         and isinstance(c_ops[idx + 1][3], CodeType)):
                    product = fixed_product(items, False)
                    if product is None:
                        return False, None
                    stack.append(product)
                elif all(t in (T_I64, T_F64, T_BOOL, T_STR, T_OBJ_LIST) + _ALL_ARRS
                         or standalone and t in _ROW_WINDOWS + (T_RECORDS, T_VOBJ) for t, _ in items):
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
                if standalone and not arg & 1 and ot == T_TEMPLATE:
                    strings, fields = os
                    if argval == "interpolations":
                        stack.append((T_VTUP, fields))
                    elif argval == "values":
                        stack.append((T_VTUP, tuple(value for _, (value, _) in fields)))
                    elif argval == "strings":
                        stack.append((T_VTUP, tuple((T_CONST_VSTR, s) for s in strings)))
                    else:
                        return False, None
                    continue
                if standalone and not arg & 1 and ot == T_INTERPOLATION:
                    if argval not in ("value", "expression"):
                        return False, None
                    stack.append(os[argval == "expression"])
                    continue
                if arg & 1 and ot == T_GLOBAL and os == "float" and argval == "fromhex":
                    stack.append((T_FLOAT_FROMHEX, None))
                    continue
                if standalone and ot == T_NUMBER and arg & 1 and argval == "hex":
                    floating = get_const_slot(T_I64, _NUMBER_TAGS[T_F64])
                    if floating is None:
                        return False, None
                    check_layout(os[1], floating)
                    ot, os = T_F64, os[0]
                if (ot == T_F64 and arg & 1 and argval == "hex"
                        and (standalone or (stack and stack[-1][0] == T_FLOAT_FROMHEX))):
                    stack.append((T_FLOAT_HEX, os))
                    continue
                if ot == T_RECEIVER:
                    if depth or not arg & 1 or argval != code.co_name:
                        return False, None
                    stack.append((T_SELF_FN, nargs - 1))
                    continue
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
                if ot == T_MODULE:
                    if any(type(key) is not str for key in vars(os)):
                        return False, None
                    target = vars(os).get(argval)
                    if type(target) is type(sys) and add_mguard(os, argval, target):
                        stack.append((T_MODULE, target))
                    elif inline_target(target, helper_budget) and add_mguard(os, argval, target):
                        # The module and each attribute already have identity guards.
                        stack.append((T_USER_FN, (None, target)))
                    else:
                        return False, None
                    continue
                if (ot == T_MATH_MOD and type(vars(math).get(argval)) is float
                        and (not standalone or argval in NATIVE_MATH_CONSTANTS)):
                    value = vars(math)[argval]
                    slot = get_const_slot(T_F64, _f64_bits(value))
                    if slot is None or not standalone and not add_mguard(math, argval, value):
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
                        if standalone and argval in _vcls.deleted:
                            if (not isinstance(velems, _RecordFields)
                                    or not require_nonzero(velems.presence[argval])):
                                return False, None
                        field = velems[vflds.index(argval)]
                        if standalone:
                            if field[0] in record_refs:
                                ft, fs = field
                                if ft == T_EMPTY_LOCAL:
                                    ft = empty_list_types.get(fs, ft)
                                    if ft == T_RECORDS:
                                        fs = record_lists[fs]
                                stack.append((ft, fs))
                                continue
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
                if standalone and ((ot == T_CHAR and argval == "isalpha")
                                   or (ot == T_CONST_VSTR and argval in ("lower", "upper"))):
                    stack.append((T_BOUND_METHOD, (ot, os, argval)))
                    continue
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
                if (standalone and ot == T_SEQ_SLICE and writable_row(os)
                        and argval in ST_NATIVE_ROW_EDITS and arg & 1):
                    stack.append((T_BOUND_METHOD, (ot, os, argval)))
                    continue
                if standalone and argval == "copy" and (
                        ot == T_NUMBERS or (ot == T_PRODUCT and os.mutable) or (ot in _LOCAL_ARRS and os not in array_objects)
                        or (ot in _ROW_WINDOWS and writable_row(os))):
                    stack.append((T_BOUND_METHOD, (ot, os, argval)))
                    continue
                if ((ot in _LOCAL_ARRS or ot == T_EMPTY_LOCAL)
                        and (argval == "append" or (private_lists and argval in ("pop", "clear", "reverse", "insert")))
                        or standalone and ot == T_NUMBERS and argval in ("append", "clear", "pop", "insert")):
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
                if ot == T_VSET and argval in ("add", "union", "intersection"):
                    stack.append((T_BOUND_METHOD, (T_VSET, os, argval)))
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

            elif standalone and op == "DELETE_ATTR":
                if not stack or stack[-1][0] != T_VOBJ:
                    return False, None
                cls, names, fields = stack.pop()[1]
                if (argval not in cls.deleted or not isinstance(fields, _RecordFields)
                        or fields[names.index(argval)][0] not in (T_I64, T_F64, T_BOOL)):
                    return False, None
                flag = fields.presence[argval]
                if not require_nonzero(flag):
                    return False, None
                emit(ST_CONST_I64, sd=flag, imm=0)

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
                    if standalone and argval in _vcls.deleted:
                        if not isinstance(velems, _RecordFields):
                            return False, None
                        emit(ST_CONST_I64, sd=velems.presence[argval], imm=1)
                    if standalone and vt in record_refs:
                        if ft is not None or (vt == T_VOBJ and vs is os):
                            return False, None
                        if vt in _LOCAL_ARRS:
                            vs = retain_owner(vt, vs)
                            if vs is None:
                                return False, None
                        velems[field] = vt, vs
                        continue
                    if standalone and ft is None and vt in products.SCALARS:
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
                # Packed fields can materialize a fresh arithmetic result.
                # Copies, constants and integer assignments require the
                # original object or type. Reject alternate paths entering
                # between the producer and the store.
                if (ot != T_OBJ_PTR or argval not in field_index or vt != T_F64
                        or idx < idx_start + 2 or c_ops[idx - 2][1] != "BINARY_OP"
                        or c_ops[idx - 1][1] not in ("LOAD_FAST", "SWAP")
                        or idx in entry_stacks or idx - 1 in entry_stacks
                        or not body_ir or body_ir[-1][0] not in (ST_FADD, ST_FSUB, ST_FMUL, ST_FDIV)
                        or body_ir[-1][3] != vs * 8):
                    return False, None
                marker = get_const_slot(T_I64, 1)
                if marker is None:
                    return False, None
                fidx = field_index[argval]
                dirty_field_mask |= (1 << fidx)
                emit(ST_FIELD_STORE, sa=os, sb=vs, imm=fidx * 8)
                emit(ST_FIELD_STORE, sa=os, sb=marker, imm=(len(field_names) + fidx) * 8)
                if fb_dict is not None:
                    fb_dict[off] = "STORE_ATTR_INSTANCE_VALUE"

            elif standalone and op == "DELETE_SUBSCR":
                if len(stack) < 2:
                    return False, None
                index_kind, index = stack.pop()
                kind, base = stack.pop()
                if kind not in _LOCAL_ARRS or base in array_objects or index_kind != T_I64:
                    return False, None
                discard = alloc_slot()
                if discard is None:
                    return False, None
                emit(ST_LOCAL_POP, sa=base, sb=index, sd=discard)

            elif op == "STORE_SUBSCR":
                if len(stack) < 3:
                    return False, None
                it, islot = stack.pop()
                ct, cslot = stack.pop()
                vt, vslot = stack.pop()
                if standalone and ct == T_NUMBERS and it in (T_I64, T_BOOL):
                    pos = checked_position(islot, nested_length(ct, cslot))
                    if pos is None or tagged_item(cslot, pos, (vt, vslot)) is None:
                        return False, None
                    continue
                if standalone and ct in _ROW_WINDOWS:
                    if not writable_row(cslot) or it not in (T_I64, T_BOOL):
                        return False, None
                    if ct == T_FIELD_ROW and islot not in i64_const_val:
                        fields = [(element_kind(t), None) for t in cslot[0]]
                        if numeric_field(fields, islot, view=cslot, store=(vt, vslot)) is None:
                            return False, None
                        continue
                    cell = row_position(cslot, islot, i64_const_val.get(islot))
                    if cell is None or element_kind(cell[0]) != vt:
                        return False, None
                    observe_slice(cslot, emit(ST_ARR_STORE, sa=cslot[1], sb=cell[1], sd=vslot))
                    continue
                if standalone and ct == T_PRODUCT:
                    pos = i64_const_val.get(islot) if it == T_I64 else None
                    if cslot.mutable and pos is None and it in (T_I64, T_BOOL):
                        if numeric_field(cslot.fields, islot, store=(vt, vslot)) is None:
                            return False, None
                        continue
                    if (not cslot.mutable or pos is None or not -len(cslot.fields) <= pos < len(cslot.fields)
                            or vt not in products.SCALARS or cslot.fields[pos][0] != vt):
                        return False, None
                    emit(ST_MOV, sa=vslot, sd=cslot.fields[pos][1])
                    continue
                if private_lists and vt in (T_REVERSE_PREFIX, T_JOINED_SLICES):
                    bounds = constant_bounds(islot) if it == T_CONST_SLICE else None
                    if bounds is None or not store_private_slice(ct, cslot, *bounds, vt, vslot):
                        return False, None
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
                elif vt != element_kind(ct):
                    return False, None
                emit(ST_ARR_STORE, sa=cslot, sb=islot, sd=vslot)
                if fb_dict is not None:
                    if ct in _LOCAL_ARRS:
                        fb_dict[off] = "STORE_SUBSCR_LIST_INT"
                    elif cslot in slot_to_py_arg:
                        seq_subscrs.append((off, slot_to_py_arg[cslot], True))

            elif op == "TO_BOOL":
                if not stack:
                    return False, None
                stack[-1] = truth_value(*stack[-1])
                if stack[-1][1] is None:
                    return False, None

            elif (references or standalone) and op == "UNARY_NOT":
                if not stack:
                    return False, None
                kind, source = truth_value(*stack.pop())
                one = get_const_slot(T_I64, 1)
                dest = alloc_slot(1)
                if kind != T_BOOL or None in (source, one, dest):
                    return False, None
                emit(ST_IXOR, sa=source, sb=one, sd=dest)
                stack.append((T_BOOL, dest))

            elif standalone and op == "CALL_INTRINSIC_1" and arg == 5:  # INTRINSIC_UNARY_POSITIVE
                if not stack or stack[-1][0] not in (T_I64, T_BOOL, T_F64):
                    return False, None
                if stack[-1][0] == T_BOOL:
                    stack[-1] = (T_I64, stack[-1][1])

            elif standalone and op == "UNARY_INVERT":
                # Exact signed 64-bit values stay in range. bool inversion
                # emits a deprecation warning and must be left to Python.
                if not stack or stack[-1][0] != T_I64:
                    return False, None
                source = stack.pop()[1]
                mask = get_const_slot(T_I64, _i64_bits(-1))
                dst = get_temp_slot(("invert", depth, len(stack)), stack)
                if mask is None or dst is None:
                    return False, None
                emit(ST_IXOR, sa=source, sb=mask, sd=dst)
                stack.append((T_I64, dst))

            elif op == "UNARY_NEGATIVE":
                if not stack:
                    return False, None
                typ, val = stack.pop()
                if typ == T_NUMBER:
                    result = numeric_unary(val, ST_INEG, ST_FNEG)
                    if result is None:
                        return False, None
                    stack.append(result)
                    continue
                dst = get_temp_slot(("u", depth, len(stack)), stack)
                if dst is None:
                    return False, None
                if typ == T_I64 or (standalone and typ == T_BOOL):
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
                if boxed:
                    # In-place arithmetic on exact immutable numbers has
                    # the same result as its non-mutating counterpart.
                    helper = _REF_BINARY.get(bop - 13 if 13 <= bop < 26 else bop)
                    if helper is None:
                        return False, None
                    inputs = []
                    for kind, slot in ((lt, ls), (rt, rs)):
                        if kind in (T_I64, T_F64):
                            slot = boxed_constant(kind, slot)
                            if slot is None:
                                return False, None
                        elif kind != T_REF:
                            return False, None
                        inputs.append(slot)
                    dst = alloc_slot(1)
                    if dst is None:
                        return False, None
                    emit(ST_CALL_HELPER, sa=inputs[0], sb=inputs[1], sd=dst, imm=helper)
                    stack.append((T_REF, dst))
                    continue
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

                if standalone and bop == 0 and lt == rt == T_SEQ_SLICE:
                    # Defer concatenation only through the plain local
                    # target and its bounds, never into another expression.
                    if not _slice_assignment(c_ops, idx+1):
                        return False, None
                    stack.append((T_JOINED_SLICES, (ls, rs)))
                    continue
                if standalone and bop == 5 and (
                        lt in (T_ROWS, T_RECORDS, T_CONST_VSTR, T_TEXT_INPUT) and rt == T_I64
                        or rt in (T_ROWS, T_RECORDS, T_CONST_VSTR, T_TEXT_INPUT) and lt == T_I64):
                    kind, source, count = (rt, rs, ls) if lt == T_I64 else (lt, ls, rs)
                    # Capture at the multiplication, before count can change.
                    zero = get_const_slot(T_I64, 0)
                    width = copy_scalar(nested_length(kind, source)) if kind in nested_sources else text_width(source)
                    times = alloc_slot(2)
                    if None in (zero, width, times):
                        return False, None
                    emit(ST_MOV, sa=count, sd=times)
                    skip = emit(ST_BR_IGE, sa=times, sb=zero)
                    emit(ST_MOV, sa=zero, sd=times)
                    body_ir[skip][5] = len(body_ir)
                    emit(ST_IMUL, sa=times, sb=width, sd=times + 1)
                    if kind in nested_sources:
                        # Avoid virtualizing an arbitrarily large allocation.
                        limit = get_const_slot(T_I64, (1 << 31) - 1)
                        if limit is None:
                            return False, None
                        valid = emit(ST_BR_ILE, sa=times + 1, sb=limit)
                        emit(ST_DEOPT)
                        body_ir[valid][5] = len(body_ir)
                        stack.append((T_ROW_REPEAT, ((kind, source), width, times + 1, times)))
                    else:
                        stack.append((T_TEXT_REPEAT, (source, times, times + 1)))
                    continue

                # Subscript: arr[i], arr[const_slice], vtup[const_i], or obj_list[i]
                if bop == 26:
                    if standalone and lt == T_PRODUCT:
                        if rt in (T_CONST_SLICE, T_SLICE_ARGS):
                            result = (fixed_product(ls.fields[slice(*rs)], ls.mutable)
                                      if rt == T_CONST_SLICE else product_slice(ls, rs))
                            if result is None:
                                return False, None
                            stack.append(result)
                            continue
                        pos = i64_const_val.get(rs) if rt == T_I64 else None
                        if pos is None and rt in (T_I64, T_BOOL):
                            selected = select_fields(ls.fields, rs)
                            if selected is None:
                                return False, None
                            stack.append(selected)
                            continue
                        if pos is None or not -len(ls.fields) <= pos < len(ls.fields):
                            return False, None
                        kind, value = ls.fields[pos]
                        if kind in products.SCALARS and ls.mutable:
                            value = copy_scalar(value)
                            if value is None:
                                return False, None
                        if kind == T_EMPTY_LOCAL:
                            kind = empty_list_types.get(value, kind)
                            if kind == T_RECORDS:
                                return False, None
                        stack.append((kind, value))
                        continue
                    if standalone and lt in (T_ROWS, T_RECORDS, T_ROW_REPEAT, T_NUMBERS) and rt in (T_I64, T_BOOL):
                        pos = checked_position(rs, nested_length(lt, ls))
                        view = nested_item(lt, ls, pos) if pos is not None else None
                        if view is None:
                            return False, None
                        if view[0] == T_VOBJ and _repeated_site(c_ops, idx, idx_end):
                            repeated_owners[record_owner(view[1])] = idx
                        stack.append(view)
                        continue
                    if (standalone and lt in (T_FIELD_ROW, T_VTUP) and rt in (T_I64, T_BOOL)
                            and rs not in i64_const_val):
                        if lt == T_FIELD_ROW:
                            selected = numeric_field([(element_kind(t), None) for t in ls[0]], rs, view=ls)
                        else:
                            selected = numeric_field(ls, rs)
                        if selected is None:
                            return False, None
                        stack.append(selected)
                        continue
                    if standalone and lt in _ROW_WINDOWS and rt in (T_I64, T_BOOL):
                        cell = row_position(ls, rs, i64_const_val.get(rs))
                        dst = get_temp_slot(("row_item", depth, len(stack)), stack)
                        if cell is None or dst is None:
                            return False, None
                        load_slice(ls, cell[1], dst)
                        stack.append((element_kind(cell[0]), dst))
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
                    if lt in (T_VTUP, T_I64_PAIR) and rt in (T_I64, T_BOOL):
                        elems = ls if lt == T_VTUP else ((T_I64, ls[0]), (T_I64, ls[1]))
                        if rs not in i64_const_val:
                            selected = fixed_scalar_field(elems, rs)
                            if selected is None:
                                return False, None
                            stack.append(selected)
                            continue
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
                    if private_lists and lt in _LOCAL_ARRS and (not standalone or ls not in array_objects):
                        if rt == T_CONST_SLICE and rs == (None, None) and idx+1 < idx_end and c_ops[idx+1][1] == "STORE_FAST":
                            # Standalone .copy() and [:] construct the same
                            # owner, tracked by the usual loop liveness pass.
                            result = convert_sequence(lt, ls, True) if standalone else (T_LIST_COPY, (lt, ls))
                            if result is None:
                                return False, None
                            stack.append(result)
                            continue
                        if (standalone and rt == T_SLICE_ARGS and rs[1] is None
                                and i64_const_val.get(rs[2]) == -1 and _slice_assignment(c_ops, idx+1, prefix=True)):
                            rt, rs = T_REVERSE_SLICE, rs[0] if rs[0] is not None else rs[2]
                        if rt == T_REVERSE_SLICE:
                            # Keep the index live while evaluating the LHS.
                            saved = copy_scalar(rs)
                            if saved is None:
                                return False, None
                            stack.append((T_REVERSE_PREFIX, (ls, saved)))
                            continue
                    if (lt in _ALL_ARRS or standalone and lt == T_SEQ_SLICE) and rt in (T_CONST_SLICE, T_SLICE_ARGS):
                        if rt == T_CONST_SLICE:
                            args = constant_bounds(rs)
                            if args is None:
                                return False, None
                            args.append(None)
                        else:
                            args = rs
                        view = numeric_slice(lt, ls, *args)
                        if view is None:
                            return False, None
                        push_slice(view)
                        continue
                    if rt != T_I64:
                        return False, None
                    if lt == T_I64_ROWS:
                        dst = alloc_slot(2)
                        if dst is None:
                            return False, None
                        emit(ST_CALL_HELPER, sa=ls, sb=rs, sd=dst, imm=ST_HELPER_I64_ROW)
                        if fb_dict is not None and depth == 0 and ls in row_sources:
                            row_sources[dst] = row_sources[ls]
                            seq_subscrs.append((off, row_sources[ls], False))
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
                            elif depth == 0 and ls in row_sources:
                                seq_subscrs.append((off, row_sources[ls], False))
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

                if standalone and bop == 5 and T_I64 in (lt, rt):
                    kind, base, copies = (lt, ls, rs) if rt == T_I64 else (rt, rs, ls)
                    if kind in _LOCAL_ARRS + _READONLY_ARRS + (T_NUMBERS,):
                        if kind in _LOCAL_ARRS and base not in array_objects and needs_tags(element_kind(kind)):
                            packed = pack_stream((kind, base), tagged=True)
                            if packed is None:
                                return False, None
                            kind, base = packed
                        dest = copy_sequence(kind, base, copies)
                        if dest is None:
                            return False, None
                        if base in array_objects:
                            array_objects.add(dest)
                        stack.append((kind, dest))
                        continue

                # Local list repetition: [0] * n or n * [0]
                if bop == 5 and ((lt == T_SINGLE_LIST and rt == T_I64) or (lt == T_I64 and rt == T_SINGLE_LIST)):
                    if len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                        return False, None
                    (et, es), n_slot = (ls, rs) if lt == T_SINGLE_LIST else (rs, ls)
                    if standalone and needs_tags(et):
                        # Repeat one tagged pair, without building an extra
                        # length-n untagged list or looping over it again.
                        seed = numeric_list([(et, es)])
                        if seed is None or seed[0] != T_NUMBERS:
                            return False, None
                        dest = copy_sequence(*seed, n_slot)
                        if dest is None:
                            return False, None
                        stack.append((T_NUMBERS, dest))
                        continue
                    arr_slot = alloc_slot(2)
                    if arr_slot is None:
                        return False, None
                    add_sequence(arr_slot, et)
                    if typed_lists or i64_const_val.get(n_slot, 1025) <= 1024:
                        emit(ST_INIT_FILL, sa=arr_slot, sb=n_slot, sd=es)
                    else:
                        emit(ST_CALL_HELPER, sa=arr_slot, sb=n_slot, sd=es, imm=ST_HELPER_LOCAL_FILL)
                    stack.append((_LIST_KIND[et], arr_slot))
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

                if T_NUMBER in (lt, rt):
                    if bop not in _F_BINOPS and (_I_BINOPS.get(bop) in (None, ST_IAND, ST_IOR, ST_IXOR)):
                        return False, None

                    def binary(a, left, b, right):
                        dst = alloc_slot()
                        if dst is None:
                            return T_I64, None
                        if a == b == T_I64 and bop in _I_BINOPS:
                            emit(_I_BINOPS[bop], sa=left, sb=right, sd=dst)
                            return T_I64, dst
                        if bop not in _F_BINOPS:
                            return None, None
                        ok = _emit_float_binary(bop, a, left, b, right, dst, emit, lambda _: alloc_slot())
                        return T_F64, dst if ok else None

                    # Any successful operation with a float operand yields
                    # a float here, even when the other tag varies per item.
                    fixed = T_F64 if T_F64 in (lt, rt) else None
                    result = numeric_cases(((lt, ls), (rt, rs)), binary, fixed)
                    if result is None:
                        return False, None
                    stack.append(result)
                    continue

                bool_bits = lt == rt == T_BOOL and _I_BINOPS.get(bop) in (ST_IAND, ST_IOR, ST_IXOR)
                if standalone and (T_BOOL in (lt, rt)):
                    # Only bitwise operations on two bools retain the bool type.
                    if lt == T_BOOL:
                        lt = T_I64
                    if rt == T_BOOL:
                        rt = T_I64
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
                elif lt == rt == T_I64 and bop not in _TRUEDIV_OPS:
                    if not _emit_integer_binary(bop, ls, rs, dst, emit, i64_const_val, get_const_slot):
                        return False, None
                    if fb_dict is not None:
                        if bop in (0, 13):
                            fb_dict[off] = "BINARY_OP_ADD_INT"
                        elif bop in (10, 23):
                            fb_dict[off] = "BINARY_OP_SUBTRACT_INT"
                        elif bop in (5, 18):
                            fb_dict[off] = "BINARY_OP_MULTIPLY_INT"
                    stack.append((T_BOOL if bool_bits else T_I64, dst))
                else:
                    both_f = lt == rt == T_F64
                    if not _emit_float_binary(bop, lt, ls, rt, rs, dst, emit,
                                              lambda side: get_temp_slot((side, depth, len(stack)), stack),
                                              standalone=standalone):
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
                elif rt in (T_VDICT, T_VSET):
                    ls = (set_key if rt == T_VSET else map_key)(rs, lt, ls)
                    if ls is None:
                        return False, None
                    emit(ST_CALL_HELPER, sa=rs, sb=ls, sd=dst, imm=ST_HELPER_VDICT_HAS)
                elif rt == T_PY_DICT and lt in (T_PYOBJ, T_I64):
                    if (depth == 0 and c_ops is ops and rs in caller_mut_slots
                            and dict_val_type.get(rs, T_I64) == T_I64):
                        branch = _counter_branch(ops, idx, offset_to_idx, c_local_slot, rs, ls)
                        if branch is not None and branch[0] < idx_end:
                            join, delta = branch
                            source = get_const_slot(T_I64, _i64_bits(delta))
                            # A failed increment resumes before the test. After success
                            # deopt must continue after BOTH stores, never replay one.
                            after = add_deopt(resume_pc(join), c_local_slot, c_local_type, stack)
                            if source is None or after is None or not record_target_stack(join, tuple(stack)):
                                return False, None
                            hid = ST_HELPER_DICT_INC_OBJ if lt == T_PYOBJ else ST_HELPER_DICT_INC_I64
                            emit(ST_CALL_HELPER, sa=rs, sb=ls, sd=source, imm=hid)
                            emit(ST_SET_OSR_ID, imm=after)
                            dict_val_type[rs] = T_I64
                            stack = None
                            continue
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
                if standalone:
                    if lt == T_BOOL:
                        lt = T_I64
                    if rt == T_BOOL:
                        rt = T_I64
                if references and T_REF in (lt, rt):
                    left = ls if lt == T_REF else boxed_constant(lt, ls)
                    right = rs if rt == T_REF else boxed_constant(rt, rs)
                    dst = alloc_slot(1)
                    if None in (left, right, dst) or cmp_str not in _REF_COMPARE:
                        return False, None
                    emit(ST_CALL_HELPER, sa=left, sb=right, sd=dst, imm=_REF_COMPARE[cmp_str])
                    stack.append((T_BOOL, dst))
                    continue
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
                if cmp_str not in _I_CMP:
                    return False, None

                if T_NUMBER in (lt, rt):
                    result = numeric_compare(cmp_str, (lt, ls), (rt, rs))
                    if result is None:
                        return False, None
                    stack.append(result)
                else:
                    if lt not in (T_I64, T_F64) or rt not in (T_I64, T_F64):
                        return False, None
                    test = comparison(cmp_str, lt, ls, rt, rs)
                    if test is None:
                        return False, None
                    if fb_dict is not None and lt == rt:
                        fb_dict[off] = "COMPARE_OP_INT" if lt == T_I64 else "COMPARE_OP_FLOAT"
                    stack.append((T_CMP, test))

            elif op in ("POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE"):
                if standalone and stack and stack[-1][0] in products.SCALARS + record_refs + (T_VTUP,):
                    kind, _ = stack.pop()
                    if (kind == T_NONE) == (op == "POP_JUMP_IF_NONE"):
                        target_idx = c_off_to_idx.get(argval)
                        if target_idx is None or not emit_jump(ST_JMP, target_idx, tuple(stack)):
                            return False, None
                        stack = None
                    continue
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
                if (idx < target_idx < idx_end
                        and stack and stack[-1] == (top_t, top_v)
                        and ((truth_only and c_ops[target_idx][1] == "YIELD_VALUE")
                             or (standalone and top_t in (T_BOOL, T_I64, T_F64)))):
                    # Preserve the selected operand. Only a consumer that
                    # observes truth alone may merge unlike operand types.
                    if truth_only and c_ops[target_idx][1] == "YIELD_VALUE":
                        top_t, top_v = truth_value(top_t, top_v)
                    if top_v is None:
                        return False, None
                    if target_idx not in join_slots:
                        slot = alloc_slot(1)
                        if slot is None:
                            return False, None
                        join_slots[target_idx] = slot
                    dest = join_slots[target_idx]
                    emit(ST_MOV, sa=top_v, sd=dest)
                    taken = (*stack[:-1], (top_t, dest))
                else:
                    taken = tuple(stack)
                if not emit_truthy_jump(top_t, top_v, is_true, target_idx, taken):
                    return False, None

            elif op == "JUMP_FORWARD":
                target_idx = c_off_to_idx.get(argval)
                if target_idx is None:
                    return False, None
                if (standalone and stack and stack[-1][0] in _LOCAL_ARRS + (T_NUMBERS,)
                        and idx < target_idx < idx_end and target_idx not in entry_stacks
                        and c_ops[idx-1][1] in ("LOAD_FAST", "LOAD_FAST_CHECK")):
                    dst = choice_slot()
                    if dst is None or not bind_owner(dst, *stack[-1]):
                        return False, None
                    owner_joins[target_idx] = dst
                    stack[-1] = T_NUMBERS, dst
                elif (stack and stack[-1][0] in (T_I64, T_F64, T_BOOL, T_REF)
                        and idx < target_idx < idx_end
                        and (c_ops[target_idx][1] == "STORE_FAST" or
                             (standalone and c_ops[target_idx][1] in ("RETURN_VALUE", "YIELD_VALUE", "LIST_APPEND",
                                                                    "LOAD_FAST", "LOAD_FAST_CHECK", "LOAD_CONST",
                                                                    "CALL", "BUILD_LIST")) or
                             (stack[-1][0] == T_REF and c_ops[target_idx][1] == "LIST_APPEND"))
                        and target_idx not in entry_stacks):
                    # A conditional expression can select different source slots.
                    # Keep the inputs intact and merge into a fresh destination.
                    dst = alloc_slot(1)
                    if dst is None:
                        return False, None
                    join_slots[target_idx] = dst
                    move = emit(ST_MOV, sa=stack[-1][1], sd=dst)
                    join_moves[target_idx] = body_ir[move]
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

            elif standalone and op == "BUILD_SLICE" and arg == 3:
                if (len(stack) < 4 or stack[-4][0] not in _ALL_ARRS + (T_PRODUCT, T_SEQ_SLICE)
                        or any(t not in (T_I64, T_NONE) for t, _ in stack[-3:])
                        or idx + 1 >= idx_end or c_ops[idx + 1][1:3] != ("BINARY_OP", 26)):
                    return False, None
                args = tuple(v if t == T_I64 else None for t, v in stack[-3:])
                stack[-3:] = [(T_SLICE_ARGS, args)]

            elif hosted_lists and op == "BUILD_SLICE" and arg == 3:
                if (len(stack) < 4 or stack[-3][0] not in (T_I64, T_NONE) or stack[-2][0] != T_NONE
                        or c_ops[idx-1][1] != "LOAD_CONST" or type(c_ops[idx-1][3]) is not int
                        or c_ops[idx-1][3] != -1 or idx+1 >= idx_end
                        or c_ops[idx+1][1:3] != ("BINARY_OP", 26) or not _slice_assignment(c_ops, idx+2, prefix=True)):
                    return False, None
                start = stack[-3][1] if stack[-3][0] == T_I64 else stack[-1][1]
                stack[-3:] = [(T_REVERSE_SLICE, start)]

            elif private_lists and op == "STORE_SLICE":
                if len(stack) < 4:
                    return False, None
                (vt, value), (ct, base), (lo, start), (hi, stop) = stack[-4:]
                if (lo not in (T_NONE, T_I64) or hi not in (T_NONE, T_I64)
                        or not store_private_slice(ct, base, start if lo == T_I64 else None,
                                                   stop if hi == T_I64 else None, vt, value)):
                    return False, None
                del stack[-4:]

            elif op == "BINARY_SLICE":
                if len(stack) < 3:
                    return False, None
                et, es = stack.pop()
                st, ss = stack.pop()
                ct, cs = stack.pop()
                if standalone and ct == T_PRODUCT and st in (T_I64, T_NONE) and et in (T_I64, T_NONE):
                    result = product_slice(cs, (ss if st == T_I64 else None, es if et == T_I64 else None))
                    if result is None:
                        return False, None
                    stack.append(result)
                    continue
                if ((ct not in _ALL_ARRS and not (standalone and ct == T_SEQ_SLICE))
                        or st not in (T_I64, T_NONE) or et not in (T_I64, T_NONE)):
                    return False, None
                view = numeric_slice(ct, cs, ss if st == T_I64 else None, es if et == T_I64 else None, None)
                if view is None:
                    return False, None
                push_slice(view)

            elif op in ("CALL", "CALL_KW") or standalone and op == "CALL_FUNCTION_EX":
                argc = argval
                if op == "CALL_FUNCTION_EX":
                    argc = expanded_call(stack, c_ops[idx - 1][1])
                    if argc is None:
                        return False, None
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
                    if len(citems) != len(gen_code.co_freevars) or iter_arg[0] not in iter_sources:
                        return False, None
                    fv_map = {nm: citems[k] for k, nm in enumerate(gen_code.co_freevars)}
                    stack.append((T_GENEXPR, [gen_code, iter_arg, fv_map, False]))
                    continue

                if len(stack) < argc + 1:
                    return False, None
                call_args = [stack.pop() for _ in range(argc)]
                call_args.reverse()
                callee_t, callee_v = stack.pop()

                if callee_t == T_DIRECT_FN:
                    params, positional, kinds, result = direct_calls[callee_v]
                    bound = _bind_args(params, (), call_args, kw_names, positional)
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
                            or any(t not in products.SCALARS + record_refs for t, _ in call_args)):
                        return False, None
                    base = alloc_slot(len(callee_v.fields))
                    if base is None:
                        return False, None
                    fields = _RecordFields(base, callee_v.fields)
                    if callee_v.deleted:
                        # Bind presence to the owner so aliases and method
                        # receivers always see the same deletion status.
                        fields.presence = {}
                        for field in sorted(callee_v.deleted):
                            flag = alloc_slot()
                            if flag is None:
                                return False, None
                            fields.presence[field] = flag
                            emit(ST_CONST_I64, sd=flag, imm=0)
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

                if callee_t == T_FLOAT_HEX:
                    if argc or idx + 1 >= idx_end:
                        return False, None
                    if standalone and not (stack and stack[-1][0] == T_FLOAT_FROMHEX):
                        # No string exists inside the stencil. Only the output
                        # boundary can render these exact binary64 bits.
                        if (c_ops[idx + 1][1] not in ("RETURN_VALUE", "FORMAT_SIMPLE")
                                and (T_GLOBAL, CAPTURE_OUTPUT) not in stack):
                            return False, None
                    elif c_ops[idx + 1][1:3] != ("CALL", 1):
                        return False, None
                    stack.append((T_HEX_VALUE, callee_v))
                    continue
                if callee_t == T_FLOAT_FROMHEX:
                    if argc != 1 or call_args[0][0] != T_HEX_VALUE:
                        return False, None
                    # Exact float.hex and the guarded builtin inverse round
                    # trip signed zero and infinities. Python canonicalizes NaNs.
                    value = call_args[0][1]
                    ordered = emit(ST_BR_FEQ, sa=value, sb=value)
                    emit(ST_DEOPT)
                    body_ir[ordered][5] = len(body_ir)
                    dst = alloc_slot(1)
                    if dst is None:
                        return False, None
                    emit(ST_MOV, sa=value, sd=dst)
                    stack.append((T_F64, dst))
                    continue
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
                    if standalone and recv_t == T_CONST_VSTR and argc == 0 and mname in ("lower", "upper"):
                        text = recv_s.lower() if mname == "lower" else recv_s.upper()
                        stack.append((T_CONST_VSTR, text))
                        continue
                    if standalone and recv_t == T_CHAR and argc == 0 and mname == "isalpha":
                        # Unicode classification outside ASCII belongs to
                        # the interpreter. Retry before exposing any output.
                        out = alloc_slot()
                        zero, one, limit, mask, lo, hi = (
                            get_const_slot(T_I64, x) for x in (0, 1, 128, 32, 97, 122))
                        if None in (out, zero, one, limit, mask, lo, hi):
                            return False, None
                        ascii_ok = emit(ST_BR_ILT, sa=recv_s, sb=limit)
                        emit(ST_DEOPT)
                        body_ir[ascii_ok][5] = len(body_ir)
                        emit(ST_IOR, sa=recv_s, sb=mask, sd=out)
                        low = emit(ST_BR_ILT, sa=out, sb=lo)
                        high = emit(ST_BR_IGT, sa=out, sb=hi)
                        emit(ST_MOV, sa=one, sd=out)
                        done = emit(ST_JMP)
                        body_ir[low][5] = body_ir[high][5] = len(body_ir)
                        emit(ST_MOV, sa=zero, sd=out)
                        body_ir[done][5] = len(body_ir)
                        stack.append((T_BOOL, out))
                        continue
                    if standalone and recv_t == T_SEQ_SLICE and mname in ST_NATIVE_ROW_EDITS:
                        result = None if kw_names else edit_row(recv_s, mname, call_args)
                        if result is None:
                            return False, None
                        stack.append(result)
                        continue
                    if standalone and mname == "copy" and argc == 0:
                        result = (copy_row(recv_t, recv_s, True) if recv_t in _ROW_WINDOWS
                                  else convert_sequence(recv_t, recv_s, True))
                        if result is None:
                            return False, None
                        stack.append(result)
                        continue
                    if recv_t == T_REF_BUILDER:
                        if (mname != "append" or argc != 1 or kw_names
                                or call_args[0][0] not in (T_REF, T_REF_SEQ)):
                            return False, None
                        emit(ST_CALL_HELPER, sa=recv_s, sb=reference_slot(*call_args[0]),
                             imm=ST_HELPER_LOCAL_APPEND)
                        stack.append((T_REF, none_slot))
                        continue
                    if (standalone and recv_t in (T_EMPTY_LOCAL, T_ROWS)
                            and mname == "append" and argc == 1
                            and call_args[0][0] in _ALL_ARRS + (T_VTUP, T_SINGLE_LIST, T_FIELD_LIST, T_SEQ_SLICE)):
                        kind, value = call_args[0]
                        fresh = (c_ops[idx - 1][1] == "BUILD_LIST" or fresh_column == (idx, value))
                        if (empty_list_types.setdefault(recv_s, T_ROWS) != T_ROWS
                                or not append_row(recv_s, kind, value, fresh=fresh)):
                            return False, None
                        stack.append((T_NONE, -1))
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
                    if (standalone and recv_t == T_EMPTY_LOCAL and mname == "append"
                            and argc == 1 and call_args[0][0] == T_NUMBER):
                        if empty_list_types.setdefault(recv_s, T_NUMBERS) != T_NUMBERS:
                            return False, None
                        recv_t = T_NUMBERS
                    if standalone and recv_t == T_NUMBERS:
                        result = None if kw_names else edit_numbers(recv_s, mname, call_args)
                        if result is None:
                            return False, None
                        stack.append(result)
                        continue
                    if recv_t == T_EMPTY_LOCAL and ((mname == "append" and argc == 1)
                                                   or (standalone and mname == "insert" and argc == 2)):
                        elem = call_args[-1][0]
                        if elem not in (T_I64, T_F64) and not (standalone and elem == T_BOOL):
                            return False, None
                        recv_t = _LIST_KIND[elem]
                        if empty_list_types.setdefault(recv_s, recv_t) != recv_t:
                            return False, None
                        if elem == T_F64 and (recv_s, ST_ARG_I64_SEQ_RW) in local_arr_slots:
                            pos = local_arr_slots.index((recv_s, ST_ARG_I64_SEQ_RW))
                            local_arr_slots[pos] = (recv_s, ST_ARG_F64_SEQ_RW)
                    if recv_t in _LOCAL_ARRS and mname == "append" and argc == 1:
                        at, av = call_args[0]
                        if at != element_kind(recv_t):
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
                        if mname == "insert" and recv_t in _LOCAL_ARRS and argc == 2:
                            if (kw_names or call_args[0][0] != T_I64 or
                                    call_args[1][0] != element_kind(recv_t)):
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
                            stack.append((element_kind(recv_t), dst))
                            continue
                    if has_caller_mut and mname in ("append", "add"):
                        # Every container mutation needs an exact resume checkpoint right after its POP_TOP.
                        if depth > 0 or idx + 1 >= idx_end or c_ops[idx + 1][1] != "POP_TOP":
                            return False, None
                        need_osr_after_pop = True
                    if recv_t == T_PY_LIST and mname == "append" and argc == 1:
                        at, av = call_args[0]
                        if not append_python_list(recv_s, at, av):
                            return False, None
                        stack.append((T_NONE, -1))
                        continue
                    if recv_t == T_VSET and argc == 1:
                        at, av = call_args[0]
                        if mname == "add" and set_element(recv_s, at, av):
                            stack.append((T_NONE, -1))
                        elif mname in ("union", "intersection") and at == T_VSET:
                            result = set_algebra(recv_s, av, mname == "intersection")
                            if result is None:
                                return False, None
                            stack.append((T_VSET, result))
                        else:
                            return False, None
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
                        has_b_ctx = has_byte_literals()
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
                        init_defs = getattr(init_fn, "__defaults__", None)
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
                        if standalone and depth >= inline_limit and recursive is None:
                            return False, None
                        if not guard_helper(cname, cfn, recursive):
                            return False, None
                    else:
                        cfn = callee_v
                        if depth == 0:
                            synth_calls[off] = cfn
                    ccode = cfn.__code__
                    if cfn.__globals__ is not fn_globals and cfn not in linked:
                        return False, None
                    c_pnames = ccode.co_varnames[:ccode.co_argcount]
                    skip_unpack = 0
                    if standalone:
                        if len(call_args) == 1 and call_args[0][0] == T_UNPACK_CALL:
                            target, (sources, skip_unpack), fields = call_args[0][1]
                            if target is not cfn or kw_names is not None or recursive is not None:
                                return False, None
                            c_pnames = tuple(sources)
                            call_args = fields
                        # Immutable scalar products cross a call by value.
                        # Never admit descriptors, rows or references here.
                        for k, (at, av) in enumerate(call_args):
                            if at not in (T_I64_PAIR, T_VTUP):
                                continue
                            fields = av if at == T_VTUP else tuple((T_I64, s) for s in av)
                            if any(t not in (T_I64, T_F64, T_BOOL) for t, _ in fields):
                                return False, None
                            base = alloc_slot(len(fields))
                            if base is None:
                                return False, None
                            for j, (_, s) in enumerate(fields):
                                emit(ST_MOV, sa=s, sd=base + j)
                            call_args[k] = T_VTUP, tuple((t, base + j) for j, (t, _) in enumerate(fields))
                    if private_lists:
                        if (callee_t != T_USER_FN
                                or any(t not in (T_I64, T_F64, T_BOOL) + private_containers
                                       for t, _ in call_args)):
                            return False, None
                    bound_args = _bind_args(c_pnames, cfn.__defaults__, call_args, kw_names,
                                            ccode.co_posonlyargcount)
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
                    seen_vobj_slots = None
                    for at, av in call_args:
                        if at == T_VOBJ and not standalone:
                            if seen_vobj_slots is None:
                                seen_vobj_slots = set()
                            for _et, es in av[2]:
                                if es in seen_vobj_slots:
                                    vobj_aliased_slots.add(es)
                                seen_vobj_slots.add(es)
                    in_ops, in_o2i, in_ret = inline_body(cfn, ccode)
                    if not in_ops or in_ret is None:
                        return False, None
                    if skip_unpack:
                        in_ops = _skip_projection(in_ops, skip_unpack)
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
                        anm = c_pnames[k]
                        if at in borrowed or at in (T_LISTCOMP_STREAM, T_RECORDS, T_VOBJ):
                            # Forward the whole descriptor, including any tag.
                            # The caller owns it for the duration of the call.
                            in_lslot[anm] = av
                            in_ltype[anm] = at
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
                        first_owner = len(local_arr_slots)
                        first_slot = next_slot
                        active_helpers.add(cfn)
                    ok, rtype = finish_child(compile_body(
                        in_ops, in_o2i, in_lslot, in_ltype,
                        depth=depth + 1, fb_dict=callee_fb, record_be=False, inline_ret_slot=ret_slot,
                        recursive=child, scope_code=ccode,
                        row_builders=builders.get(ccode.co_name) if builders and fn_globals.get(ccode.co_name) is cfn else None,
                    ))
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
                        if _repeated_site(c_ops, idx, idx_end):
                            repeated_owners[record_owner(constructing)] = idx
                        fresh_record = (idx + 1, constructing)
                        stack.append((T_VOBJ, constructing))
                        if standalone:
                            literal_records[len(stack) - 1] = stack[-1]
                    elif standalone and isinstance(rtype, tuple) and rtype[0] in (T_PRODUCT, T_TOKEN):
                        if _repeated_site(c_ops, idx, idx_end):
                            return False, None
                        stack.append(rtype)
                    elif standalone and isinstance(rtype, tuple) and rtype[0] in _ALL_ARRS + (T_EMPTY_LOCAL,):
                        # A closed helper can only write scalars through
                        # caller-owned containers. Its sole sequence result
                        # is the only escape for a newly allocated owner.
                        # A forwarded argument keeps its original site.
                        fresh = any(base == rtype[1] for base, _ in local_arr_slots[first_owner:])
                        if fresh and _repeated_site(c_ops, idx, idx_end):
                            repeated_owners[rtype[1]] = idx
                        if (fresh and rtype[0] in _LOCAL_ARRS and rtype[1] not in array_objects
                                and rtype[1] not in alias_slots
                                and idx + 1 < idx_end and c_ops[idx + 1][1:3] == ("CALL", 1)):
                            fresh_column = idx + 1, rtype[1]
                        if (fresh and rtype[0] in _LOCAL_ARRS and rtype[1] not in array_objects
                                and rtype[1] not in alias_slots and needs_tags(element_kind(rtype[0]))):
                            rtype = pack_stream(rtype, tagged=True)
                            if rtype is None:
                                return False, None
                        stack.append(rtype)
                    elif standalone and isinstance(rtype, tuple) and rtype[0] in _ROW_WINDOWS:
                        if rtype[1] not in live_rows:
                            return False, None
                        if _repeated_site(c_ops, idx, idx_end):
                            owner = row_owners.get(rtype[1][1])
                            if owner is None or any(slot == owner for slot, _ in local_arr_slots[first_owner:]):
                                return False, None
                        stack.append(rtype)
                    elif standalone and isinstance(rtype, tuple) and rtype[0] in (T_NUMBER, T_NUMBERS):
                        if rtype[0] == T_NUMBERS and _repeated_site(c_ops, idx, idx_end):
                            if (rtype[1] in owner_tags
                                    or not any(base == rtype[1] for base, _ in local_arr_slots[first_owner:])):
                                return False, None
                            repeated_owners[rtype[1]] = idx
                        stack.append(rtype)
                    elif standalone and isinstance(rtype, tuple) and rtype[0] == T_ROWS:
                        if _repeated_site(c_ops, idx, idx_end):
                            repeated_owners[rtype[1]] = idx
                        stack.append(rtype)
                    elif isinstance(rtype, tuple) and rtype[0] in (T_VTUP, T_I64_PAIR, T_COMPLEX, T_VOBJ, T_RECORDS):
                        if standalone and rtype[0] in (T_VOBJ, T_RECORDS) and _repeated_site(c_ops, idx, idx_end):
                            # Returning an argument or a field is not a
                            # reset. Only a slot allocated by this call can
                            # invalidate aliases when the call repeats.
                            owner = record_owner(rtype[1]) if rtype[0] == T_VOBJ else nested_owner(*rtype)
                            if owner >= first_slot:
                                repeated_owners[owner] = idx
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
                if standalone and (callee_nm in ST_NATIVE_ITERATORS or callee_nm in ST_NATIVE_REDUCTIONS
                                   or callee_nm in ("list", "tuple", "bytes", "bytearray", "set")):
                    if (callee_nm in fn_globals or type(fn.__builtins__) is not dict
                            or fn.__builtins__.get(callee_nm) is not getattr(builtins, callee_nm)):
                        return False, None
                if standalone and callee_nm in ROW_INTRINSICS:
                    if argc != 1 or kw_names is not None:
                        return False, None
                    kind, rows = call_args[0]
                    if kind != T_ROW_REPEAT:
                        # An eager sequence is already its own complete period.
                        if callee_nm == ROW_COPIES:
                            one = get_const_slot(T_I64, 1)
                            if one is None:
                                return False, None
                            stack.append((T_I64, one))
                        else:
                            stack.append(call_args[0])
                        continue
                    source, width, total, copies = rows
                    if callee_nm == ROW_COPIES:
                        stack.append((T_I64, copies))
                        continue
                    # Retain the captured extent even if a later argument
                    # grew the owner. Zero copies must never read a row.
                    zero = get_const_slot(T_I64, 0)
                    stop = copy_scalar(total)
                    if zero is None or stop is None:
                        return False, None
                    empty = emit(ST_BR_IEQ, sa=total, sb=zero)
                    emit(ST_MOV, sa=width, sd=stop)
                    body_ir[empty][5] = len(body_ir)
                    stack.append((T_ROW_REPEAT, (source, width, stop, copies)))
                    continue
                if standalone and (callee_nm == "hash" or callee_nm in TUPLE_INTRINSICS):
                    from ._native_hashes import lower
                    result = lower(callee_nm, call_args, alloc_slot, get_const_slot, emit, emit_iterable_reduce)
                    if result is None or kw_names is not None:
                        return False, None
                    stack.append(result)
                    continue
                if standalone and (callee_nm == SHA256_HEX or callee_nm in SORTED_COUNTS):
                    # Read the descriptor in the output sink only when the
                    # observation is the last operation on this return path.
                    if (depth or argc != 1 or kw_names is not None or idx + 1 >= idx_end
                            or c_ops[idx + 1][1] != "RETURN_VALUE" or stack):
                        return False, None
                    kind, slot = call_args[0][:2]
                    if callee_nm == SHA256_HEX:
                        if kind not in (T_I64_ARR_LOCAL, T_F64_ARR_LOCAL) or slot not in array_objects:
                            return False, None
                        part = T_SHA256_HEX, slot, 0
                    else:
                        if (kind != T_I64_ARR_LOCAL or (slot, ST_ARG_I64_SEQ_RW) not in local_arr_slots
                                or slot in array_objects):
                            return False, None
                        part = T_SORTED_COUNTS, slot, SORTED_COUNTS.index(callee_nm)
                    stack.append((T_PRINT_PARTS, (part,)))
                    continue
                if standalone and callee_nm == CAPTURE_OUTPUT:
                    captured = products.capture(call_args, snapshot_field, truth_value, local_arr_slots,
                                                array_objects, empty_list_types)
                    if captured is None:
                        return False, None
                    stack.append((T_PRINT_PARTS, captured))
                    continue
                if standalone and callee_nm == "object" and argc == 0 and kw_names is None:
                    if _repeated_site(c_ops, idx, idx_end):
                        return False, None
                    stack.append((T_TOKEN, object()))
                    continue
                if (standalone and callee_nm in ("list", "tuple") and argc == 1
                        and kw_names is None and call_args[0][0] in _ROW_WINDOWS):
                    kind, view = call_args[0]
                    item = call_args[0]
                    if view in live_rows:
                        item = copy_row(kind, view, callee_nm == "list")
                        if item is None:
                            return False, None
                        if idx + 1 < idx_end and c_ops[idx + 1][1:3] == ("CALL", 1):
                            fresh_column = idx + 1, item[1]
                    stack.append(item)
                    continue
                if kw_names is not None:
                    if standalone and callee_nm == "sum" and argc == 2 and kw_names == ("start",):
                        kw_names = None
                    elif callee_nm == "complex":
                        bound_c = _bind_args(("real", "imag"), (0.0, 0.0), call_args, kw_names)
                        if bound_c is None:
                            return False, None
                        call_args = bound_c
                        argc = 2
                    else:
                        return False, None
                if standalone and callee_nm == "reversed" and argc == 1:
                    # Do not give a one-shot iterator sequence operations
                    # (e.g. len, indexing), or allow it to be saved or reused.
                    if idx + 1 >= idx_end:
                        return False, None
                    following = c_ops[idx + 1]
                    if following[1] != "GET_ITER" and not (
                            following[1:3] == ("CALL", 1) and stack and stack[-1][0] == T_GLOBAL
                            and stack[-1][1] in ST_NATIVE_REDUCTIONS):
                        return False, None
                    kind, value = call_args[0]
                    if kind in (T_RANGE, T_RANGE_STEP):
                        cursor = reverse_range(kind, value)
                    elif kind in _ALL_ARRS or kind == T_SEQ_SLICE:
                        cursor = reverse_view(kind, value)
                    else:
                        return False, None
                    if cursor is None:
                        return False, None
                    stack.append(cursor)
                    continue
                if (standalone and argc == 1 and callee_nm in ST_NATIVE_REDUCTIONS
                        and call_args[0][0] in _ALL_ARRS + (T_SEQ_SLICE,)):
                    result = numeric_scan(callee_nm, *call_args[0])
                    if result is None:
                        return False, None
                    stack.append(result)
                    continue
                if (standalone and callee_nm in ("tuple", "list") and argc == 1
                        and (call_args[0][0] in _ALL_ARRS + (T_PRODUCT, T_NUMBERS) + _STREAM_TYPES
                             or (call_args[0][0] == T_ROWS and fresh_column == (idx, call_args[0][1])))):
                    item = call_args[0]
                    fresh = item[0] in _STREAM_TYPES
                    if fresh:
                        item = pack_stream(item)
                        if item is None:
                            return False, None
                    kind, base = item
                    # A direct len of a fresh list or tuple only observes
                    # the source extent. Streams above still run eagerly.
                    if (kind in _ALL_ARRS + (T_NUMBERS,) and stack and stack[-1] == (T_GLOBAL, "len")
                            and idx + 1 < idx_end and c_ops[idx + 1][1:3] == ("CALL", 1)):
                        stack.append(item)
                        continue
                    if kind == T_ROWS:
                        if callee_nm == "tuple":
                            tuple_rows.add(base)
                        stack.append(item)
                        continue
                    result = convert_sequence(kind, base, callee_nm == "list",
                                              transfer=fresh or fresh_column == (idx, base))
                    if result is None:
                        return False, None
                    stack.append(result)
                    continue
                if (standalone and callee_nm in ("bytes", "bytearray") and argc == 1
                        and kw_names is None and call_args[0][0] in _STREAM_TYPES + range_types + _ALL_ARRS):
                    # A byte container shares integer reads and scans. It
                    # cannot publish tuple output or expose list operations.
                    item = pack_stream(call_args[0], octets=True)
                    if item is None:
                        return False, None
                    stack.append((T_OCTETS, item[1]))
                    continue
                if standalone and callee_nm == "array" and argc in (1, 2) and not kw_names:
                    result = array_constructor(call_args)
                    if result is None:
                        return False, None
                    array_objects.add(result[1])
                    stack.append(result)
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
                        if standalone and not i64_const_val.get(call_args[2][1]) and not require_nonzero(s_step):
                            return False, None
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
                    result = reduce_sum(call_args[0], call_args[1] if argc == 2 else None)
                    if result is None:
                        return False, None
                    stack.append(result)
                elif callee_nm in ("max", "min") and argc:
                    result = reduce_extreme(callee_nm, call_args[0],
                                            operands=call_args if argc > 1 else None)
                    if result is None:
                        return False, None
                    stack.append(result)
                elif callee_nm in ("any", "all") and argc == 1:
                    iter_arg = call_args[0]
                    if _requires_full_traversal(iter_arg):
                        return False, None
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

                    if not emit_iterable_reduce(iter_arg, _on_bool_elem, truth_only=True):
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
                elif callee_nm == "set" and (argc == 0 or standalone and argc == 1):
                    guard_flags |= ST_GUARD_SET
                    dst = alloc_slot(1)
                    if dst is None:
                        return False, None
                    if argc or private_map_target(idx, is_set=True):
                        emit(ST_CALL_HELPER, sd=dst, imm=ST_HELPER_VSET_NEW)
                        if argc and not set_update(dst, call_args[0]):
                            return False, None
                        stack.append((T_VSET, dst))
                    else:
                        emit(ST_CALL_HELPER, sd=dst, imm=ST_HELPER_SET_NEW)
                        stack.append((T_PY_SET, dst))
                elif argc == 1 and (callee_nm == "list" or (standalone and callee_nm == "tuple")):
                    at, av = call_args[0]
                    if at not in (T_RANGE, T_RANGE_STEP):
                        return False, None
                    if not private_lists and (at != T_RANGE or not av[2]):
                        return False, None
                    if len(local_arr_slots) >= STENCIL_MAX_LOCAL_ARRS:
                        return False, None
                    immutable = callee_nm == "tuple"
                    if immutable:
                        if "range" in fn_globals or fn.__builtins__.get("range") is not range:
                            return False, None
                    elif standalone and needs_tags(T_I64):
                        item = pack_stream((at, av), tagged=True)
                        if item is None:
                            return False, None
                        stack.append(item)
                        continue
                    else:
                        guard_flags |= ST_GUARD_LIST
                    arr_slot = alloc_slot(2)
                    if arr_slot is None:
                        return False, None
                    add_sequence(arr_slot, T_I64)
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
                    # The runtime owns the allocation for this invocation.
                    # The value and all aliases expose only read operations.
                    stack.append((T_I64_ARR_RO if immutable else T_I64_ARR_LOCAL, arr_slot))
                    if standalone:
                        fresh_column = idx + 1, arr_slot
                elif callee_nm == "zip" and (argc in (2, 3) or (standalone and 1 <= argc <= 4)):
                    if standalone:
                        if any(t not in _ALL_ARRS + (T_RANGE, T_SEQ_SLICE, T_NUMBERS) for t, _ in call_args):
                            return False, None
                    else:
                        if any(t not in (_ALL_ARRS + range_types + (T_STR, T_OBJ_LIST, T_SEQ_ITER, T_STR_ITER, T_REF_SEQ))
                               for t, _ in call_args):
                            return False, None
                        guard_flags |= ST_GUARD_ZIP
                    stack.append((T_ZIP_STREAM, tuple(call_args)))
                elif callee_nm == "enumerate" and argc in (1, 2):
                    seq_item = call_args[0]
                    if standalone and seq_item[0] in (T_CONST_VSTR, T_TEXT_INPUT):
                        base = text_column(seq_item[1])
                        cursor = alloc_slot()
                        if base is None or cursor is None:
                            return False, None
                        seq_item = T_SEQ_ITER, (T_TEXT_INPUT, base, cursor)
                    elif seq_item[0] not in _ALL_ARRS + (T_STR, T_OBJ_LIST, T_KEY_ARR, T_REF_SEQ) + stream_sources:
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
                elif callee_nm in ("map", "filter") and argc == 2:
                    fn_item, seq_item = call_args
                    mapping = callee_nm == "map"
                    if (fn_item[0] not in (T_GLOBAL if mapping else T_NONE, T_USER_FN, T_LAMBDA)
                            and not (standalone and fn_item[0] == T_GLOBAL
                                     and fn_item[1] in ("bool", "int", "float"))):
                        return False, None
                    if seq_item[0] not in _ALL_ARRS + (T_STR, T_OBJ_LIST) + stream_sources:
                        return False, None
                    if not standalone:
                        guard_flags |= ST_GUARD_MAP if mapping else ST_GUARD_FILTER
                    stack.append((T_MAP_STREAM if mapping else T_FILTER_STREAM, (fn_item, seq_item)))
                elif callee_nm == "len" and argc == 1:
                    at, av = call_args[0]
                    guard_flags |= ST_GUARD_LEN
                    if (standalone and at in range_types) or (range_inputs and at == T_RANGE_STEP):
                        length = range_length(at, av)
                        if length is None:
                            return False, None
                        stack.append((T_I64, length))
                        continue
                    if standalone and at in (T_PRODUCT, T_VTUP, T_I64_PAIR):
                        slot = get_const_slot(T_I64, len(av.fields if at == T_PRODUCT else av))
                        if slot is None:
                            return False, None
                        stack.append((T_I64, slot))
                        continue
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
                    elif standalone and at in _ROW_WINDOWS:
                        result = numeric_scan("len", at, av)
                        if result is None:
                            return False, None
                        stack.append(result)
                    elif standalone and at == T_NUMBERS:
                        dst = nested_length(at, av)
                        if dst is None:
                            return False, None
                        stack.append((T_I64, dst))
                    elif standalone and at in (T_ROWS, T_RECORDS, T_ROW_REPEAT):
                        dst = copy_scalar(nested_length(at, av))
                        if dst is None:
                            return False, None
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
                    if standalone and ct == T_GLOBAL:
                        kinds = {"int": (T_I64, T_BOOL), "float": (T_F64,), "bool": (T_BOOL,),
                                 "set": (T_VSET,), "dict": (T_VDICT,)}
                        if cv not in kinds or xt not in (T_I64, T_BOOL, T_F64, T_VSET, T_VDICT):
                            return False, None
                        nxt = idx + 1
                        while nxt < idx_end and c_ops[nxt][1] == "NOP":
                            nxt += 1
                        if nxt < idx_end and c_ops[nxt][1] in ("POP_JUMP_IF_TRUE", "POP_JUMP_IF_FALSE"):
                            stack.append((T_CONST_BOOL, xt in kinds[cv]))
                            continue
                        slot = get_const_slot(T_I64, int(xt in kinds[cv]))
                        if slot is None:
                            return False, None
                        stack.append((T_BOOL, slot))
                        continue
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
                    if at == T_NUMBER:
                        result = numeric_unary(av, ST_IABS, ST_FABS)
                        if result is None:
                            return False, None
                        stack.append(result)
                        continue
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
                elif (argc == 1 and (standalone and callee_nm == "bool"
                        or callee_nm in ("int", "float") and call_args[0][0] in (T_I64, T_BOOL, T_F64, T_NUMBER))):
                    kind, slot = scalar_cast(callee_nm, *call_args[0])
                    if slot is None:
                        return False, None
                    stack.append((kind, slot))
                elif callee_nm in ("int", "float") and argc == 1 and not standalone:
                    at, av = call_args[0]
                    integer = callee_nm == "int"
                    if at in (T_VSTR, T_VBYTES, T_STR, T_PYOBJ):
                        dst = get_temp_slot(("pi" if integer else "pf", depth, len(stack)), stack)
                        if dst is None:
                            return False, None
                        is_b = (at == T_VBYTES) or (
                            at == T_PYOBJ and has_byte_literals()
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
                        if integer:
                            helper = ST_HELPER_VSTR_PARSE_INT_BYTES if is_b else ST_HELPER_VSTR_PARSE_INT_STR
                        else:
                            helper = ST_HELPER_VSTR_PARSE_FLOAT_BYTES if is_b else ST_HELPER_VSTR_PARSE_FLOAT_STR
                        emit(ST_CALL_HELPER, sa=vs, sd=dst, imm=helper)
                        stack.append((T_I64 if integer else T_F64, dst))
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
                if it_t in (T_RANGE, T_RANGE_STEP, T_NUMBERS) + nested_sources or it_t in _STREAM_TYPES:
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
                    lo_s = it_v[2]
                    cur_s = iter_alloc.get(idx)
                    if cur_s is None:
                        cur_s = alloc_slot(1)
                        if cur_s is None:
                            return False, None
                        iter_alloc[idx] = cur_s
                    use_bounds(it_v)
                    emit(ST_MOV, sa=lo_s, sd=cur_s)
                    stack.append((T_SEQ_SLICE_ITER, (it_v, cur_s)))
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
                        and it_t in iter_sources):
                    has_append = False
                    lc_ok = True
                    for sub_i in range(idx + 1, target_idx):
                        _, sop, _, sav = c_ops[sub_i]
                        if sop == "LIST_APPEND":
                            if sav != 2 and not standalone:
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
                        # A row used immediately by its enclosing append
                        # can emit into the final data column. Only the
                        # variable restoration may intervene.
                        cleanup = (standalone and target_idx + 4 < idx_end
                                   and [op for _, op, _, _ in c_ops[target_idx:target_idx+4]]
                                   == ["NOP", "POP_ITER", "SWAP", "STORE_FAST"]
                                   and c_ops[target_idx+2][2] == 2)
                        if ((cleanup and yield_cb is not None and c_ops[target_idx+4][1] == "LIST_APPEND")
                                or (standalone and not depth and not guard_slots and not alias_slots
                                    and _private_stream_consumer(producer))):
                            deferred_lists.append(producer)
                            lc_stream = (T_LISTCOMP_STREAM, producer)
                        elif standalone or (pack_records and not depth and idx in pack_records):
                            if it_t != T_RANGE and not (standalone and it_t in (T_SEQ_ITER,) + stream_sources):
                                return False, None
                            lc_stream = pack_stream((T_LISTCOMP_STREAM, producer),
                                                    target=target_idx + (4 if cleanup else 2))
                            if lc_stream is None:
                                return False, None
                            if (cleanup and lc_stream[0] in _LOCAL_ARRS + (T_ROWS,)
                                    and c_ops[target_idx+4][1] == "CALL"):
                                fresh_column = target_idx + 4, lc_stream[1]
                        elif (not depth and not typed_lists and it_t in (T_RANGE, T_SEQ_ITER)
                              and c_ops is decoded.ops and target_idx + 3 < idx_end
                              and c_ops[target_idx + 2][1] == "STORE_FAST"
                              and c_ops[target_idx + 3][1] == c_ops[producer.start][1] == "STORE_FAST"
                              and c_ops[target_idx + 3][3] == c_ops[producer.start][3]
                              and decoded.local_uses().repeated_traversals(c_ops[target_idx + 2][3], target_idx + 2)
                              and not _repeated_site(c_ops, target_idx, idx_end)):
                            lc_stream = pack_stream((T_LISTCOMP_STREAM, producer), numeric=True)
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

                # Both streams and indexed loops need the original integer
                # seed on zero trips. Initialize its tag once, only at a
                # header that dominates all subsequent uses.
                indexed = bool(loop_joins) and it_t in range_types
                if (standalone and whole_body and not is_genexpr and len(stack) == 1
                        and (indexed or it_t == T_NUMBERS
                             or it_t == T_ZIP_STREAM and any(t == T_NUMBERS for t, _ in it_v)
                             or it_t == T_ENUM_STREAM and it_v[0][0] == T_NUMBERS)
                        and not any(target > idx or indexed and target == idx for _, target in pending_jumps)
                        and not any(op0.startswith("JUMP_BACKWARD") and off0 < c_ops[idx][0]
                                    for _, op0, _, off0 in c_ops[target_idx:idx_end])):
                    for site in range(idx + 1, target_idx):
                        _, store, _, name = c_ops[site]
                        if (store != "STORE_FAST" or c_local_type.get(name) != T_I64
                                or indexed and (T_NUMBER, scope_code, site, name) not in loop_joins):
                            continue
                        raw = copy_scalar(c_local_slot[name])
                        tag = alloc_slot()
                        if raw is None or tag is None:
                            return False, None
                        emit(ST_CONST_I64, sd=tag, imm=_NUMBER_TAGS[T_I64])
                        carried_numbers[raw, tag] = c_local_slot
                        c_local_type[name], c_local_slot[name] = T_NUMBER, (raw, tag)
                        if indexed:
                            # Continue and backedges must skip initialization.
                            op_to_ir_start[idx] = len(body_ir)

                if it_t in _STREAM_TYPES + nested_sources + (T_NUMBERS,):
                    if (_requires_full_traversal((it_t, it_v))
                            and not _complete_loop(c_ops, idx, c_off_to_idx)):
                        return False, None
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
                        ok_sub, _ = finish_child(compile_body(
                            c_ops, c_off_to_idx, c_local_slot, c_local_type,
                            depth=depth + 1, fb_dict=None, record_be=False,
                            inline_ret_slot=inline_ret_slot,
                            yield_cb=yield_cb, freevars=freevars,
                            idx_start=idx + 1, idx_end=target_idx, scope_start=scope_start,
                            init_stack=saved_stack + ((yt, yv),),
                            continue_op=idx, outer_jump_cb=_outer_brk, returns=returns,
                            is_genexpr=is_genexpr, truth_only=truth_only,
                            scope_code=scope_code,
                        ))
                        return ok_sub

                    # CPython 3.14 may inline any/all as FOR_ITER followed
                    # by a truth test which consumes the yielded operand.
                    test = (it_t == T_GENEXPR and idx + 2 < target_idx
                            and c_ops[idx + 1][1] == "NOP"
                            and c_ops[idx + 2][1] in ("POP_JUMP_IF_TRUE", "POP_JUMP_IF_FALSE"))
                    if not emit_iterable_reduce((it_t, it_v), _on_for_yield, truth_only=test):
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
                    view, cur_s = it_v
                    arr_t, hi_s = view[0], view[3]
                    idx_s = for_idx_slot.get(idx)
                    if idx_s is None:
                        idx_s = alloc_slot(1)
                        if idx_s is None:
                            return False, None
                        for_idx_slot[idx] = idx_s
                    hdr = emit(ST_RANGE_NEXT, sa=cur_s, sb=hi_s, sd=idx_s, target_op=target_idx)
                    row_cursors.append((view[1], hdr, hdr))
                    load_slice(view, idx_s, item_s)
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
                if not stack or stack[-1][0] not in ((T_RANGE, T_RANGE_STEP, T_TEXT_ITER, T_STR_ITER, T_SEQ_ITER, T_SEQ_SLICE_ITER, T_VSTR_SPLIT_ITER, T_DICT_ITER, T_VDICT_ITER, T_SET_ITER, T_PYOBJ_ITER, T_OBJ_ITER, T_RECORD_ITER, T_NONE) + _STREAM_TYPES + nested_sources + (T_NUMBERS,)):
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

            elif standalone and op == "CONVERT_VALUE":
                # Exact scalar str, repr and ascii all use the same ASCII
                # representation. Let the following FORMAT_SIMPLE take the
                # normal snapshot. A format spec would observe a string.
                if (arg not in (1, 2, 3) or not stack or stack[-1][0] not in (T_I64, T_F64, T_BOOL)
                        or idx + 1 >= idx_end or c_ops[idx + 1][1] != "FORMAT_SIMPLE"):
                    return False, None

            elif standalone and op in ("FORMAT_SIMPLE", "FORMAT_WITH_SPEC"):
                if op == "FORMAT_SIMPLE" and stack and stack[-1][0] == T_PRINT_PARTS:
                    continue
                precision = 0
                if op == "FORMAT_WITH_SPEC":
                    if len(stack) < 2 or stack[-1][0] != T_CONST_VSTR or stack[-2][0] != T_F64:
                        return False, None
                    spec = stack.pop()[1]
                    if (not 3 <= len(spec) <= 4 or spec[0] != "." or spec[-1] != "f"
                            or not spec[1:-1].isdecimal() or int(spec[1:-1]) > 17):
                        return False, None
                    precision = int(spec[1:-1]) + 1
                if not stack or stack[-1][0] not in (T_I64, T_F64, T_BOOL, T_HEX_VALUE):
                    return False, None
                kind, src = stack.pop()
                if kind == T_HEX_VALUE:
                    kind, precision = T_F64, _PRINT_FLOAT_HEX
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
                if module_result is not None:
                    if rt != T_NONE or idx != idx_end - 1 or stack:
                        return False, None
                    rt, rv = module_result
                early = not owns_returns or idx < idx_end - 1
                if is_genexpr:
                    if rt != T_NONE and not (rt == T_REF and rv == none_slot):
                        return False, None
                    if early:
                        returns.jumps.append(emit(ST_JMP))
                elif inline_ret_slot == "PREDICATE":
                    if rt not in (T_CMP, T_BOOL, T_I64, T_F64) or returns.kind is not None or early:
                        return False, None
                    returns.kind = (rt, rv)
                elif inline_ret_slot is not None:
                    # Composite references can only be forwarded from a
                    # single final return. A loop exit needs a real join.
                    if not owns_returns and rt not in (T_I64, T_F64, T_BOOL, T_NONE, T_I64_PAIR, T_VTUP):
                        return False, None
                    if (standalone and rt in _LOCAL_ARRS + (T_NUMBERS,)
                            and (returns.owner is not None or any(op0 == "RETURN_VALUE" for _, op0, _, _ in c_ops[idx+1:idx_end]))):
                        if returns.owner is None:
                            if returns.kind is not None:
                                return False, None
                            returns.owner = choice_slot()
                            if returns.owner is None:
                                return False, None
                            returns.kind = T_NUMBERS, returns.owner
                        if not bind_owner(returns.owner, rt, rv):
                            return False, None
                        if early:
                            returns.jumps.append(emit(ST_JMP))
                    elif standalone and (rt in _ALL_ARRS + _ROW_WINDOWS + (T_EMPTY_LOCAL, T_ROWS, T_PRODUCT, T_TOKEN, T_NUMBER, T_NUMBERS)
                                       or (rt == T_VTUP and all(t == T_ROWS for t, _ in rv))):
                        # PEP 709 leaves unreachable cleanup blocks after the
                        # final return. Keep their bytecode for jump checks.
                        if not owns_returns or returns.kind is not None or any(
                                op not in ("SWAP", "POP_TOP", "STORE_FAST", "RERAISE")
                                for _, op, _, _ in c_ops[idx + 1:idx_end]):
                            return False, None
                        returns.kind = rt, rv
                    elif standalone and rt in (T_VTUP, T_I64_PAIR):
                        # Different return paths must agree on the shape and
                        # write into the same fresh slots before the join.
                        fields = rv if rt == T_VTUP else tuple((T_I64, v) for v in rv)
                        kinds = tuple(t for t, _ in fields)
                        if any(t not in (T_I64, T_F64, T_BOOL) for t in kinds):
                            return False, None
                        if returns.kind is None:
                            base = alloc_slot(len(fields))
                            if base is None:
                                return False, None
                            returns.kind = T_VTUP, tuple((t, base + i) for i, t in enumerate(kinds))
                        if (returns.kind[0] != T_VTUP
                                or tuple(t for t, _ in returns.kind[1]) != kinds):
                            return False, None
                        for (_, src), (_, dst) in zip(fields, returns.kind[1]):
                            emit(ST_MOV, sa=src, sd=dst)
                        if early:
                            returns.jumps.append(emit(ST_JMP))
                    elif rt in (T_VTUP, T_I64_PAIR, T_COMPLEX, T_VOBJ) or (standalone and rt == T_RECORDS):
                        if returns.kind is not None or early:
                            return False, None
                        returns.kind = (rt, rv)
                    elif rt in (T_I64, T_F64, T_BOOL):
                        if standalone and returns.kind == T_NONE and not returns.guard_none_edges(body_ir):
                            return False, None
                        if returns.kind is None:
                            returns.kind = rt
                        elif returns.kind != rt:
                            # Multiple return edges are another scalar join.
                            # Delay the extra tag until the first mismatch.
                            if not standalone:
                                return False, None
                            if isinstance(returns.kind, tuple) and returns.kind[0] == T_NUMBER:
                                tag = returns.kind[1][1]
                            elif returns.kind in (T_I64, T_F64, T_BOOL) and returns.moves:
                                tag = alloc_slot()
                                if tag is None:
                                    return False, None
                                for move in returns.moves:
                                    join_tags[id(move)] = move, tag, _NUMBER_TAGS[returns.kind]
                                returns.kind = T_NUMBER, (inline_ret_slot, tag)
                            else:
                                return False, None
                            emit(ST_CONST_I64, sd=tag, imm=_NUMBER_TAGS[rt])
                        if rv != inline_ret_slot or standalone:
                            move = emit(ST_MOV, sa=rv, sd=inline_ret_slot)
                            returns.moves.append(body_ir[move])
                        if early:
                            returns.jumps.append(emit(ST_JMP))
                    elif rt == T_NONE:
                        if standalone and returns.moves:
                            # Both single-kind and tagged numeric joins have
                            # moves. Never forward the last value on a miss.
                            emit(ST_DEOPT)
                        else:
                            if returns.kind is None:
                                returns.kind = T_NONE
                            elif returns.kind != T_NONE:
                                return False, None
                            if early:
                                returns.jumps.append(emit(ST_JMP))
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
                    elif standalone and rt == T_HEX_VALUE:
                        emit(ST_RET_NONE, imm=((T_F64, rv, _PRINT_FLOAT_HEX),))
                    elif standalone and rt == T_PRINT_PARTS:
                        # RET_NONE leaves the complete slot vector in place.
                        # The launcher validates the typed output before print.
                        emit(ST_RET_NONE, imm=rv)
                    elif standalone and rt == T_NUMBER:
                        raw, tag = rv
                        for kind, ret in ((T_F64, ST_RET_F64), (T_BOOL, ST_RET_BOOL)):
                            choice = get_const_slot(T_I64, _NUMBER_TAGS[kind])
                            if choice is None:
                                return False, None
                            skip = emit(ST_BR_INE, sa=tag, sb=choice)
                            emit(ret, sa=raw)
                            body_ir[skip][5] = len(body_ir)
                        emit(ST_RET_I64, sa=raw)
                    elif standalone and rt == T_NUMBERS:
                        parts = output_parts(((T_NUMBERS, rv, 0),))
                        if not parts:
                            return False, None
                        emit(ST_RET_NONE, imm=parts)
                    elif standalone and rt == T_ROWS:
                        layout, data = row_layouts[rv]
                        emit(ST_RET_NONE, imm=((T_ROWS, rv, int(rv in tuple_rows)), (layout, data, 0)))
                    elif standalone and rt in _ROW_WINDOWS and len(rv) == 4 and rv[1] in row_owners:
                        layout, data, start, stop = rv
                        use_bounds(rv)
                        observe_slice(rv, emit(ST_RET_NONE, imm=(
                            (T_SEQ_SLICE, data, 0), (layout, data, 0),
                            (T_I64, start, 0), (T_I64, stop, 0))))
                    elif standalone and rt in _ALL_ARRS + (T_EMPTY_LOCAL, T_PRODUCT):
                        parts = output_parts(products.output(rt, rv, local_arr_slots, array_objects, empty_list_types))
                        if not parts:
                            return False, None
                        emit(ST_RET_NONE, imm=parts)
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
                    elif boxed and rt == T_VTUP and all(t == T_REF for t, _ in rv):
                        base = alloc_slot(len(rv) + 1)
                        if base is None:
                            return False, None
                        for i, (_, source) in enumerate(rv):
                            emit(ST_MOV, sa=source, sd=base + i)
                        out = base + len(rv)
                        emit(ST_CALL_HELPER, sa=base, sb=out - 1, sd=out, imm=ST_HELPER_REF_TUPLE)
                        emit(ST_RET_PYOBJ, sa=out)
                    elif rt == T_VTUP and len(rv) == 2 and all(t in (T_I64, T_F64) for t, _ in rv):
                        pair_masks.add(sum(1 << k for k, (t, _) in enumerate(rv) if t == T_F64))
                        emit(ST_RET_I64_PAIR, sa=rv[0][1], sb=rv[1][1])
                    elif rt == T_LISTCOMP_STREAM and not standalone:
                        # A direct comprehension owns a private result until
                        # RETURN_VALUE. Restarting discards the partial list.
                        if (rv.ops is not c_ops or rv.end + 4 != idx or has_heap_writes
                                or any(k not in (ST_ARG_I64, ST_ARG_F64, ST_ARG_I64_SEQ_RO,
                                                 ST_ARG_F64_SEQ_RO) for k in arg_kinds)):
                            return False, None
                        from ._stencil_graph import fresh_numeric_ops
                        out = alloc_slot()
                        if out is None:
                            return False, None
                        emit(ST_CALL_HELPER, sd=out, imm=ST_HELPER_LIST_NEW)

                        def append_result(kind, value):
                            # An input, constant or selected operand must keep
                            # its identity. Require a new arithmetic definition
                            # on every path reaching the append.
                            last = body_ir[-1]
                            if (kind not in (T_I64, T_F64) or last[3] != value * 8
                                    or last[0] not in fresh_numeric_ops(kind == T_I64)):
                                return False
                            boxed_appends.add(len(body_ir))
                            return append_python_list(out, kind, value)

                        if not emit_iterable_reduce((rt, rv), append_result):
                            return False, None
                        emit(ST_RET_PYOBJ, sa=out)
                    elif rt in _LOCAL_ARRS and boxed_appends and not typed_lists:
                        # Other paths may return a repeated or borrowed value.
                        # Re-enter Python there to preserve object identity.
                        emit(ST_DEOPT)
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

        if bindings:
            from ._stencil_liveness import dead_before_reuse
            if not dead_before_reuse(c_ops, c_off_to_idx, repeated_owners, bindings):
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

        # A yielded loop body ends at its backedge. Only the enclosing
        # function or generator knows where a return must resume.
        if owns_returns:
            for j_idx in returns.jumps:
                body_ir[j_idx][5] = end_pos

        return True, returns.kind

    try:
        ok, _ = compile_body(ops, offset_to_idx, local_slot, local_type, depth=0, fb_dict=synth_fb, record_be=True)
    finally:
        # Recursive lowering captures itself and the source function. End
        # that cycle on success, refusal and exceptions alike.
        del compile_body
        # Exceptions can unwind several active bodies at once.
        while body_cleanups:
            release = body_cleanups.pop()
            release()
    if any(not stream.consumed for stream in deferred_lists):
        # A discarded eager comprehension can still raise or run user code.
        return None
    if local_arr_slots and any(op == ST_CALL_HELPER and imm in (
        ST_HELPER_SELF_CALL_I64_1, ST_HELPER_SELF_CALL_I64_2
    ) for op, _, _, _, imm, _ in body_ir):
        return None
    if len(pair_masks) > 1 or (layouts and None in obj_sources.values()):
        return None
    if not ok or not body_ir or not vobj_mutated_slots.isdisjoint(vobj_aliased_slots):
        return None
    if selected_scalars and _returns_selection(body_ir, selected_scalars):
        return None

    if standalone and not _slice_reads_safe(body_ir, slice_starts, slice_reads, live_rows):
        return None

    if dirty_field_mask:
        if (deopts or arg_kinds.count(ST_ARG_OBJ_F64_LIST) != 1
                or any(k not in (ST_ARG_OBJ_F64_LIST, ST_ARG_I64, ST_ARG_F64) for k in arg_kinds)
                or any(row[0] in (ST_RET_I64_PAIR, ST_RET_PYOBJ, ST_RET_ARG) for row in body_ir)):
            return None
        # Each packed row carries one executed-store marker per field.
        # The format bit distinguishes pre-marker cached plans.
        dirty_field_mask |= 1 << 31
        for row in body_ir:
            if row[0] == ST_OBJ_ELEM:
                row[4] *= 2

    if references and (deopts or not _borrowed_accesses(
            body_ir, arg_specs, boxed=boxed, boxed_loop=boxed_loop)):
        return None

    if (unpacked or numeric_input) and not deopts and ST_ARG_I64_SEQ_RO in arg_kinds:
        from ._stencil_graph import float_only_iteration
        for i, kind, slot in arg_specs:
            if (unpacked or i == 0) and kind == ST_ARG_I64_SEQ_RO and float_only_iteration(body_ir, slot * 8):
                arg_specs[i] = i, ST_ARG_NUMERIC_SEQ_RO, slot
                break

    if widened:
        if deopts or resized_rows:
            return None
        from ._stencil_graph import guard_nonempty
        # Inlined calls can have independent reductions. Guard each loop
        # once, inserting from the end so earlier header indices stay valid.
        boundary = len(body_ir)
        for headers in sorted(set(widened), reverse=True):
            if body_ir[headers[0]][5] > boundary or not guard_nonempty(body_ir, headers):
                return None
            boundary = headers[0]

    if boxed_appends and (deopts or any(row[5] in boxed_appends for row in body_ir)):
        # Jumps are resolved after nested producer lowering. No join may
        # bypass the arithmetic definition immediately before an append.
        return None

    if boxed_returns:
        from ._stencil_graph import boxable_list
        constants = {slot * 8: bits for kind, slot, bits in const_inits if kind == ST_CONST_I64}
        if (len(boxed_returns) != 1 or deopts or record_lists or text_columns
                or not boxable_list(body_ir, local_arr_slots, constants)):
            return None

    if resized_rows:
        # A cursor into the flattened data is valid only while its active
        # traversal cannot reshape that owner. Iterating the outer list
        # uses ordinals and remains valid when its rows grow or shrink.
        if any(v[1] in resized_rows and len(v) != 4 for v in slice_starts):
            return None
        for data, begin, branch in row_cursors:
            if data not in resized_rows:
                continue
            stop = body_ir[branch][5]
            if stop <= begin or any(op == ST_CALL_HELPER and imm == ST_NATIVE_ROW_EDIT and b == data*8
                                    for op, _, b, _, imm, _ in body_ir[begin:stop]):
                return None

    if record_lists or row_layouts or join_tags:
        # Expand at the original [] site, even inside a loop or when a
        # branch skips every append. Retarget edges once after expansion.
        offsets = []
        expanded = []
        original = []
        for pc, row in enumerate(body_ir):
            offsets.append(len(expanded))
            if resized_rows:
                for view in row_refreshes.get(pc, ()):
                    _, data, start, stop = view
                    if data in resized_rows:
                        expanded.extend(row_bounds(row_owners[data], live_rows[view], start, stop,
                                                   const_slots[T_I64, 0], const_slots[T_I64, 1],
                                                   len(expanded) + 5))
            if join_tags and (write := join_tags.pop(id(row), None)):
                move, tag, value = write
                if row is not move or row[0] != ST_MOV:
                    return None
                expanded.append([ST_CONST_I64, 0, 0, tag * 8, value, 0])
            expanded.append(row)
            if row[5] >= 0:
                original.append(row)
            owner = row[1] // 8
            if owner in row_layouts:
                if row[0] == ST_INIT_FILL:
                    expanded.append([ST_INIT_FILL, row_layouts[owner][1] * 8, *row[2:]])
                elif row[0] in (ST_LOCAL_CLEAR, ST_LOCAL_REVERSE, ST_ARR_STORE):
                    return None
            if owner not in record_lists:
                continue
            if row[0] in (ST_LOCAL_CLEAR, ST_LOCAL_REVERSE):
                return None  # Existing element references would become stale.
            if row[0] == ST_INIT_FILL:
                for _, base in record_lists[row[1] // 8][2][1:]:
                    expanded.append([ST_INIT_FILL, base * 8, *row[2:]])
        if join_tags:
            return None
        offsets.append(len(expanded))
        for row in original:
            row[5] = offsets[row[5]]
        body_ir = expanded

    prologue = [
        (st_id, 0, 0, slot * 8, bits, 0)
        for st_id, slot, bits in const_inits
    ]
    if alias_slots:
        prologue.extend((ST_INIT_FILL, base * 8, zero * 8, zero * 8, 0, 0)
                        for base, zero in alias_slots.items())
    if boxed_constants:
        prologue.extend((ST_CALL_HELPER, src * 8, 0, dest * 8, helper, 0)
                        for src, (dest, helper) in boxed_constants.items())
    if text_columns:
        for text, (base, zero, char) in text_columns.items():
            prologue.append((ST_INIT_FILL, base * 8, zero * 8, zero * 8, 0, 0))
            for c in text:
                prologue.append((ST_CONST_I64, 0, 0, char * 8, ord(c), 0))
                prologue.append((ST_LOCAL_APPEND, base * 8, char * 8, 0, 0, 0))
    # Only fuse within whole-function restart programs until partial resume
    # metadata also certifies the lifetime of intermediate slots.
    if not deopts and not alias_slots:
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
        if len(body_ir) >= 2:
            from ._stencil_graph import optimize
            optimize(body_ir, budget=STENCIL_MAX_INSTS - len(prologue) - len(body_ir),
                     constants=nonnegative_constants)
        if len(body_ir) >= 3:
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
        (tuple((slot, T_NUMBERS if slot in owner_tags else kind) for slot, kind in local_arr_slots)
         if owner_tags else tuple(local_arr_slots)),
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
    if linked:
        if guard_flags & (ST_GUARD_BATCH_BUFFERS | ST_GUARD_DISJOINT):
            return None
        guard_flags |= ST_GUARD_LINKED
        if len(extra) == 8:
            extra += ((), 0)
        extra += ((code, *linked.values()),)
    elif guard_flags & (ST_GUARD_BATCH_BUFFERS | ST_GUARD_DISJOINT):
        if len(extra) == 8:
            extra += ((), 0)
        extra += ((code, batch) if batch is not None else _update_codes(code, extra[0]),)
    if unpacked:
        if deopts or len(arg_specs) != nargs or len(extra) != 8:
            return None
        arg_specs = [(unpacked[arg_names[i]], kind, slot) for i, kind, slot in arg_specs]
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
    ops = decoded.ops
    candidates = set(code.co_varnames[:code.co_argcount]) - usage[1]
    if not candidates or not any(
            op == "STORE_SUBSCR" and _stack_origin(ops, i, 2) in candidates
            for i, (_, op, _, _) in enumerate(ops)):
        return None
    if not _supports_reordering():
        return None
    traced = _analyze_usage(code, decoded, trace_stores=True)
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
        for candidate, _ in _numeric_signatures(kinds, fn, decoded):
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


def _project_inputs(code, ops):
    """Replace leading tuple destructuring with exact entry guards.

    Map each virtual parameter to its original frame slot or tuple field.
    Keep instruction indices stable for branches and feedback.
    """
    args = code.co_varnames[:code.co_argcount]
    if code.co_cellvars or not ops or ops[0][1] != "NOP":
        return
    sources = dict(zip(args, range(len(args))))
    stop = 1
    while stop + 1 < len(ops) and ops[stop + 1][1] == "UNPACK_SEQUENCE":
        _, op, _, name = ops[stop]
        width = ops[stop + 1][2]
        if (op != "LOAD_FAST" or name not in args or name not in sources
                or not 2 <= width <= 16 or len(sources) + width - 1 > 16):
            return
        slot = sources.pop(name)
        stop += 2
        if stop + width >= len(ops):
            return
        for index, (_, store, _, local) in enumerate(ops[stop:stop + width]):
            if store != "STORE_FAST" or local in args or local in sources:
                return
            sources[local] = (slot, index, width)
        stop += width
    if stop == 1:
        return
    removed = set(args) - sources.keys()
    if any(op in ("STORE_SUBSCR", "STORE_ATTR", "DELETE_SUBSCR", "MAKE_FUNCTION")
           or ("FAST" in op and name in removed)
           or ("JUMP" in op and name < ops[stop][0])
           for _, op, _, name in ops[stop:]):
        return
    return sources, stop


def _skip_projection(ops, stop):
    """Leave all branch and feedback indices in their original positions."""
    return [(r[0], "NOP", 0, None) for r in ops[:stop]] + ops[stop:]


def _unpack_inputs(fn, code, decoded, sample):
    ops, offsets, pc = decoded.ops, decoded.offsets, decoded.ret_pc
    projection = _project_inputs(code, ops)
    if not projection:
        return
    sources, stop = projection
    lowered = _skip_projection(ops, stop)
    body = ops[stop:]
    if (any(op == "BINARY_OP" for _, op, _, _ in body)
            and all(op in ("NOP", "LOAD_FAST", "LOAD_CONST", "BINARY_OP", "STORE_FAST",
                           "BUILD_TUPLE", "RETURN_VALUE") for _, op, _, _ in body)):
        # Immutable inputs and fresh temporaries only. Keep arbitrary precision
        # and mixed types through the return, including tuple construction.
        seen = set(sources)
        for _, op, _, name in body:
            if op == "STORE_FAST":
                if name in seen:
                    return
                seen.add(name)
        kinds = [ST_ARG_PYOBJ] * len(sources)
        return _compile_stencil_impl(fn, code, _BodyAnalysis(code, lowered, offsets, pc), None,
                                     (kinds, (), {}), False, unpacked=sources, boxed=True)
    if code.co_argcount != 1 or type(sample) is not tuple or len(sample) != len(sources):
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
    return _compile_stencil_impl(fn, code, _BodyAnalysis(code, lowered, offsets, pc), None,
                                 (kinds, (), {}), False, unpacked=sources)


def _reference_signature(code, body, usage):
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
    truth = "any" in code.co_names or "all" in code.co_names
    if (body.methods or ("MAKE_FUNCTION" in body.kinds and not truth)
            or not body.globals.issubset(("len", "range", "enumerate", "zip", "any", "all"))
            or not body.kinds.isdisjoint(("STORE_ATTR", "STORE_SUBSCR", "STORE_SLICE",
                                          "CALL_FUNCTION_EX", "CALL_KW"))):
        return
    if body.arithmetic and body.kinds.isdisjoint(("IS_OP", "POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE")):
        return
    return [ST_ARG_REF_SEQ_RO if name in sequences else ST_ARG_PYOBJ
            for name in code.co_varnames[:code.co_argcount]]


def _compile_stencil_auto(fn, frame=None, arg_kinds=None, *, require_loop=False, arg0=None, _plan=None):
    code = getattr(fn, "__code__", None)
    decoded = _prepare_stencil(code, require_loop, _plan)
    # MAP_ADD needs a closed program. A simultaneous LIST_APPEND may
    # admit the exception table but cannot make that map operation legal.
    # Keep this decision local to whole-function attempts: regions and
    # independently compiled callees are still eligible.
    if decoded is None or "MAP_ADD" in decoded.kinds:
        return None
    ops = decoded.ops
    # A receiver used only to dispatch back to this implementation is
    # invariant across recursive frames. Entry verifies the actual binding.
    if (arg_kinds is None and code.co_argcount in (2, 3) and code.co_name in code.co_names
            and code.co_name in decoded.attributes):
        receiver = code.co_varnames[0]
        if all(op not in ("LOAD_GLOBAL", "STORE_ATTR", "STORE_SUBSCR") and
               (name != receiver or op == "LOAD_FAST" and i + 1 < len(ops)
                and ops[i + 1][1] == "LOAD_ATTR" and ops[i + 1][3] == code.co_name)
               for i, (_, op, _, name) in enumerate(ops)):
            kinds = [ST_ARG_RECEIVER] + [ST_ARG_I64] * (code.co_argcount - 1)
            result = _compile_stencil_impl(fn, code, decoded, frame, (kinds, (), {}), False)
            if result is not None:
                return result
    if arg_kinds is None and code.co_argcount and len(ops) > 3 and ops[2][1] == "UNPACK_SEQUENCE":
        sample = frame.f_locals.get(code.co_varnames[0]) if frame is not None else arg0
        projected = _unpack_inputs(fn, code, decoded, sample)
        if projected is not None or (code.co_argcount == 1 and type(sample) is tuple):
            return projected
    if decoded.usage is None:
        decoded.usage = _analyze_usage(code, decoded)
    usage = decoded.usage
    if arg_kinds is None and ("any" in code.co_names or "all" in code.co_names
                              or "FOR_ITER" in decoded.kinds):
        ref_kinds = _reference_signature(code, decoded, usage)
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
                unused = decoded.unused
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
    has_containers = "BUILD_MAP" in decoded.kinds or not decoded.globals.isdisjoint(("dict", "set"))
    modes = (True, False) if has_containers and decoded.local_uses().private_maps else (False,)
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
    if arg_kinds is None and "STORE_SUBSCR" in decoded.kinds:
        res = _retry_buffer_stores(fn, code, decoded, frame, usage, arg0)
        if res is not None:
            return res
    # Retry closed list operations after ordinary lowering fails.
    if (type(fn) is FunctionType and type(fn.__globals__) is dict
            and all(k in (ST_ARG_I64, ST_ARG_F64) for k in kinds)
            and (("list" in code.co_names and "range" in code.co_names)
                 or decoded.small_list)
            and not decoded.kinds.isdisjoint(("FOR_ITER", "JUMP_BACKWARD"))
            and (("range" in code.co_names and "list" in code.co_names)
                 or any(name in ("insert", "pop", "reverse", "clear") for name in code.co_names)
                 or decoded.slices
                 or any(type(fn.__globals__.get(name)) is FunctionType for name in code.co_names))):
        res = _compile_stencil_impl(fn, code, decoded, frame, signature, False, private_lists=True)
        if res is not None:
            return res
    if (all(k in (ST_ARG_I64, ST_ARG_F64) for k in kinds)
            and "LIST_APPEND" in decoded.kinds
            and any(type(fn.__globals__.get(name)) is type for name in code.co_names)
            and not decoded.heap_writes):
        headers = _record_columns(ops, decoded.offsets, fn.__globals__)
        if headers:
            return _compile_stencil_impl(fn, code, decoded, frame, signature, False, pack_records=headers)
    row_candidates = (ST_ARG_I64_SEQ_RO, ST_ARG_F64_SEQ_RO, ST_ARG_PYOBJ_LIST)
    if arg_kinds is None and decoded.subscripts >= 2 and any(k in row_candidates for k in kinds):
        # Keep nested rows behind the original shape guards.
        rows = decoded.local_uses().rows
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


def compile_print_entry(fn, kinds, *, comprehensions=False, builders=None, private_names=None, plan=None):
    """Lower a terminal print in a statically closed namespace."""
    code = fn.__code__
    decoded = _prepare_stencil(code, False, plan, map_comprehensions=comprehensions)
    if (decoded is None or len(kinds) != code.co_argcount
            or (code.co_exceptiontable and not comprehensions)
            or any(k not in (ST_ARG_I64, ST_ARG_F64, ST_ARG_I64_SEQ_RO) for k in kinds)):
        return None
    joins = set()
    result = _compile_stencil_impl(fn, code, decoded, None, (kinds, (), {}), False,
                                   private_lists=True, standalone=True, builders=builders, loop_joins=joins, private_names=private_names)
    if result is None and joins:
        return _compile_stencil_impl(fn, code, decoded, None, (kinds, (), {}), False,
                                     private_lists=True, standalone=True, builders=builders, loop_joins=joins, private_names=private_names)
    return result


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


def _scalar_buffer_layout(kinds):
    return (len(kinds) <= 4 and ST_ARG_F64_SEQ_RW in kinds and
            all(k in (ST_ARG_I64, ST_ARG_F64, ST_ARG_F64_SEQ_RW) for k in kinds))


def _numeric_signature(spec, *, ranges=False):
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
    # Linked read-only bodies carry binding guards and an installation
    # snapshot. Each layout independently checks its complete dependency set.
    if flags & ST_GUARD_LINKED:
        if len(extra) != 11 or not extra[10] or any(extra[i] for i in (1, 2, 3, 5, 7, 8, 9)):
            return
    elif len(extra) != 8 or any(extra[i] for i in (0, 1, 2, 3, 5, 6, 7)):
        return
    traversal = (ST_RANGE_STEP_NEXT,) if ranges else (ST_SEQ_NEXT, ST_ARR_LOAD)
    if (not 1 <= len(args) <= 4 or not rows or len(rows) > 96
            or rows[-1][0] not in (ST_RET_I64, ST_RET_F64)
            or not any(row[0] in traversal for row in rows)):
        return
    kinds = []
    allowed = (ST_ARG_I64, ST_ARG_F64, ST_ARG_I64_SEQ_RO, ST_ARG_F64_SEQ_RO, ST_ARG_PYOBJ)
    if ranges:
        allowed += (ST_ARG_RANGE,)
    for i, (src, kind, _) in enumerate(args):
        if src != i or kind not in allowed:
            return
        kinds.append(kind)
    if ST_ARG_I64_SEQ_RO in kinds or ST_ARG_F64_SEQ_RO in kinds or ST_ARG_RANGE in kinds:
        return tuple(kinds)


def _numeric_signatures(kinds, fn=None, body=None):
    """Bounded candidate order shared by initial lowering and dispatch."""
    # Leave mask ordering and the dispatch budget intact. Skip impossible
    # float bounds before either a buffer retry or a new layout is lowered.
    fixed = ()
    if (body is not None and "range" in body.globals and type(fn) is FunctionType
            and type(fn.__globals__) is dict and "range" not in fn.__globals__):
        fixed = body.range_parameters(fn.__code__)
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
        if fixed and mask != initial and any(signature[i] == ST_ARG_F64 for i in fixed):
            continue
        yield signature, mask in (initial, 0, full)


def _boxed_reduction(fn, kinds, plan):
    """A final layout for columns with no lossless fixed representation.

    Reuse the ordinary iterator, zip, local and operator lowering. Keep the
    loop restartable: one traversal, exact operands, no callbacks, mutation,
    containers or arbitrary control flow. Locals own their references.
    """
    code = fn.__code__
    if code.co_cellvars or any(k not in (ST_ARG_I64_SEQ_RO, ST_ARG_F64_SEQ_RO,
                                        ST_ARG_PYOBJ) for k in kinds):
        return
    decoded = _prepare_stencil(code, True, plan)
    if decoded is None:
        return
    ops = decoded.ops
    loops = 0
    for _, op, arg, value in ops:
        if op == "FOR_ITER":
            loops += 1
        elif op == "BINARY_OP":
            if arg not in (0, 5, 10, 13, 18, 23):
                return
        elif op == "LOAD_GLOBAL" and value == "zip":
            continue
        elif op not in ("NOP", "LOAD_FAST", "STORE_FAST", "LOAD_CONST", "CALL",
                        "GET_ITER", "UNPACK_SEQUENCE", "JUMP_BACKWARD", "POP_ITER",
                        "RETURN_VALUE"):
            return
    if loops != 1:
        return
    args = [ST_ARG_PYOBJ if k == ST_ARG_PYOBJ else ST_ARG_REF_SEQ_RO for k in kinds]
    result = _compile_stencil_impl(fn, code, decoded, None, (args, (), {}), False, boxed=True)
    if result is not None and result[0][2][-1][0] == ST_RET_PYOBJ:
        return result[0]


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
    if plan is None or plan.code_ref() is not fn.__code__:
        plan = _StencilPlan(fn.__code__)
    for signature, uniform in _numeric_signatures(kinds, fn, plan.body):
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
        if primary[3] & ST_GUARD_LINKED:
            continue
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
    if primary[3] & ST_GUARD_LINKED:
        # The caller's bytecode alone cannot prove widening inside a helper.
        return strict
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
        variants = (keep + compact)[:8]
    else:
        variants, redundant = strict + broad, []
    if broad and all(k in (ST_ARG_NUMERIC_SEQ_RO, ST_ARG_PYOBJ) for _, k, _ in broad[0][0]):
        # Every column is converted before use. Keep integer tuple caching,
        # then pack once even if an apparently float column changes type late.
        # Buffers still skip numeric layouts and reach their strict variants.
        variants.sort(key=lambda v: any(k == ST_ARG_F64_SEQ_RO for _, k, _ in v[0]))
    elif len(variants) < 8:
        dynamic = _boxed_reduction(fn, kinds, plan)
        if dynamic is not None and dynamic[3:5] == primary[3:5]:
            choices = (variants + redundant)[:7] + [dynamic]
            # Reuse the existing float body only when dispatch would otherwise
            # need boxed arithmetic. Preserve all strict and fallback layouts.
            from ._stencil_graph import bounded_float_reduction
            if (all(k in (ST_ARG_I64_SEQ_RO, ST_ARG_F64_SEQ_RO) for k in kinds) and
                    any(all(a[1] == ST_ARG_F64_SEQ_RO for a in v[0]) for v in choices) and
                    bounded_float_reduction(_prepare_stencil(fn.__code__, True, plan).ops,
                                            fn.__code__.co_varnames[:len(kinds)])):
                return [(*v[:3], v[3] | ST_GUARD_BOUNDED_FLOAT, *v[4:]) for v in choices]
            return choices
    return (variants + redundant)[:8]


def _add_range_layouts(fn, variants, plan):
    """Give a read-only sequence traversal an exact range alternative.

    Lower again from the shared instructions. An integer sequence may have
    indexing or other uses incompatible with a range cursor. Never substitute
    a range descriptor for array data in an already compiled body.
    """
    excluded = ST_GUARD_DISJOINT | ST_GUARD_LINKED | ST_GUARD_BOUNDED_FLOAT
    if not variants or len(variants) >= 8 or variants[0][3] & excluded:
        return
    primary = variants[0]
    reads = {row[1] for row in primary[2] if row[0] == ST_SEQ_NEXT}
    columns = [i for i, k, slot in primary[0]
               if k in (ST_ARG_I64_SEQ_RO, ST_ARG_F64_SEQ_RO) and slot * 8 in reads]
    if not columns:
        return
    # Try the integer columns first, covering both operand orders before
    # mixed arithmetic. Only use slots left over by existing layouts.
    candidates = {}
    subsets = [columns]
    if len(columns) > 1:
        subsets.extend((i,) for i in columns)
    for layout in sorted(variants, key=lambda spec: sum(
            k != ST_ARG_I64_SEQ_RO for i, k, _ in spec[0] if i in columns)):
        for subset in subsets:
            signature = tuple(ST_ARG_RANGE if i in subset else k for i, k, _ in layout[0])
            if ST_ARG_REF_SEQ_RO not in signature and ST_ARG_NUMERIC_SEQ_RO not in signature:
                candidates[signature] = None
    tail = any(k == ST_ARG_REF_SEQ_RO for _, k, _ in variants[-1][0])
    for signature in list(candidates)[:8 - len(variants)]:
        result = _compile_stencil_auto(fn, arg_kinds=signature, require_loop=True, _plan=plan)
        if not result:
            continue
        spec = result[0]
        if spec[3:5] != primary[3:5] or _numeric_signature(spec, ranges=True) != signature:
            continue
        variants.insert(len(variants) - int(tail), spec)


def install_numeric_variants(adapter, fn, spec, plan=None, *, cache=None):
    """Install a guarded set of numeric layouts or keep the primary body."""
    install = getattr(adapter, "install_stencil_variants", None)
    kinds = _numeric_signature(spec)
    if install is not None and kinds and len(kinds) == fn.__code__.co_argcount:
        try:
            if plan is None or plan.code_ref() is not fn.__code__:
                plan = _StencilPlan(fn.__code__)
            variants = _numeric_layouts(fn, spec, kinds, plan)
            _add_range_layouts(fn, variants, plan)
            if len(variants) > 1:
                handle = install(*((fn, *variant) for variant in variants))
                if cache is not None and handle is not None:
                    cache.stage(fn, handle, variants)
                return handle
        except (ValueError, TypeError, OverflowError, MemoryError):
            # A failed optional layout must not evict a working first one.
            pass
    handle = adapter.install_stencil(fn, *spec)
    if cache is not None and handle is not None:
        cache.stage(fn, handle, (spec,))
    return handle
