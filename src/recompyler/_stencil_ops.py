"""Shared instruction encoding, decoding and scalar arithmetic for Tier 0.

The regional emitters only need the stencil ABI and these operations.
Keep whole-function analysis and lowering out of the regional import path.
"""
import math
import _struct as struct

from ._instruction_stream import _RangePlan, _expand_bytecode, _range_inputs, instructions, opcode

FunctionType = type(instructions)
CodeType = type(instructions.__code__)
MemberDescriptorType = type(type(instructions.__code__).co_argcount)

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
ST_HELPER_INT_POW = 59
ST_HELPER_LOCAL_APPEND = 82
ST_NATIVE_FLOAT_MOD = 308
ST_DEC_CONTEXT, ST_DEC_INT, ST_DEC_COPY, ST_DEC_COMPARE = range(309, 313)
ST_DEC_ADD, ST_DEC_SUB, ST_DEC_MUL, ST_DEC_DIV = range(313, 317)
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

ST_GUARD_RANGE = 1
ST_HELPER_RANGE_SUM = 127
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
ST_ARG_RECEIVER = 19
ST_ARG_RANGE = 20

# Shared by source admission and whole-function lowering. Keep the names,
# table indices and sentinel identities independent of the lowering module.
ST_NATIVE_ROW_EDITS = {"append": 0, "insert": 1, "pop": 2, "clear": 3}
_REDUCERS = ("sum", "min", "max", "any", "all")
ST_NATIVE_ITERATORS = ("range", "reversed", "enumerate", "zip", "map", "filter")
# C math table IDs (sync with _typed_stencil_rt.h)
_MATH_1_IDS = {
    "exp": (0, math.exp),
    "sin": (1, math.sin),
    "cos": (2, math.cos),
    "log": (3, math.log),
}
NATIVE_MATH_CONSTANTS = frozenset(("pi", "e", "tau"))
NATIVE_MATH = frozenset(("sqrt", "fabs", "isqrt", *_MATH_1_IDS, *NATIVE_MATH_CONSTANTS))
ARRAY_MODULE, ARRAY_CTOR = object(), object()
STENCIL_MAX_FIELDS = 16
STENCIL_MAX_LOCAL_ARRS = 8
NATIVE_OUTPUT_FIELDS = 12  # Numeric fields accepted by rc_output in native_run.h.
STENCIL_MAX_SLOTS = 128
STENCIL_MAX_INSTS = 4096
STENCIL_MAX_CODE = 2048

# Shared by instruction producers and the standalone output encoder.
T_I64 = "i64"
T_F64 = "f64"
T_BOOL = "bool"
T_NUMBER = "numeric_choice"
T_NUMBERS = "numeric_choices"
T_F64_ARR_RO = "f64_arr_ro"
T_F64_ARR_LOCAL = "f64_arr_local"
T_I64_ARR_RO = "i64_arr_ro"
T_I64_ARR_LOCAL = "i64_arr_local"
T_BOOL_ARR_LOCAL = "bool_arr_local"
T_BOOL_ARR_RO = "bool_arr_ro"
T_SHA256_HEX = "sha256_hex"
T_SORTED_COUNTS = "sorted_counts"
T_DECIMAL = "decimal"
T_WIDE_INTEGER = "wide_integer"
T_REPEAT_LIST = "repeat_list"
T_SEQ_SLICE = "seq_slice"
T_ROWS = "private_rows"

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
_POWER_OPS = (8, 21)  # ** and **=


_PURE_UNARY = frozenset((ST_MOV, ST_I64_TO_F64, ST_I64_TO_F64_EXACT, ST_INEG, ST_IABS,
                         ST_FNEG, ST_FABS, ST_FSQRT))
_PURE_BINARY = frozenset((ST_IADD, ST_ISUB, ST_IMUL, ST_IFLOORDIV, ST_IMOD, ST_IAND, ST_IOR,
                          ST_IXOR, ST_ILSHIFT, ST_IRSHIFT, ST_FADD, ST_FSUB, ST_FMUL, ST_FDIV))


def _power_of_two_division(op, divisor):
    """Arithmetic right shift floors signed integers. Low bits give the remainder."""
    if divisor > 0 and not divisor & (divisor - 1):
        if op == ST_IFLOORDIV:
            return ST_IRSHIFT, divisor.bit_length() - 1
        if op == ST_IMOD:
            return ST_IAND, divisor - 1


def _emit_integer_binary(op, left, right, dst, emit, integers=None, constant=None):
    """Select checked integer rows for whole functions and scalar regions."""
    if op in _POWER_OPS:
        emit(ST_CALL_HELPER, sa=left, sb=right, sd=dst, imm=ST_HELPER_INT_POW)
        return True
    instruction = _I_BINOPS.get(op)
    if instruction is None:
        return False
    if integers and instruction in (ST_IFLOORDIV, ST_IMOD):
        if reduced := _power_of_two_division(instruction, integers.get(right, 0)):
            replacement = constant(T_I64, reduced[1])
            if replacement is not None:
                instruction, right = reduced[0], replacement
    emit(instruction, sa=left, sb=right, sd=dst)
    return True


def _emit_float_binary(op, lt, left, rt, right, dst, emit, scratch, *, standalone=False):
    """One promotion rule for whole functions and partial loops."""
    instruction = _F_BINOPS.get(op)
    remainder = standalone and op in (6, 19) and T_F64 in (lt, rt)
    if instruction is None and not remainder:
        return False
    # int / int needs exact conversion to match long_true_divide. A
    # floating operand already implies Python's normal rounding of ints.
    convert = ST_I64_TO_F64_EXACT if lt == rt == T_I64 else ST_I64_TO_F64
    if lt == T_I64:
        temp = scratch("mod" if remainder else "cl")
        if temp is None:
            return False
        emit(convert, sa=left, sd=temp)
        left = temp
    if rt == T_I64:
        temp = scratch("mod" if remainder else "cr")
        if temp is None:
            return False
        emit(convert, sa=right, sd=temp)
        right = temp
    if remainder:
        emit(ST_CALL_HELPER, sa=left, sb=right, sd=dst, imm=ST_NATIVE_FLOAT_MOD)
    else:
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


def _stack_origin(ops, end, depth, *, global_callee=False, producer=False):
    """Trace one stack operand backwards through straight-line expressions.

    This is a selection hint only. Runtime guards check storage or the live
    iterator. For call discovery, count Python values without NULL call
    markers and stop at physical stack shuffles. Bound work per query.
    """
    for j in range(end - 1, max(-1, end - 49), -1):
        _, op, arg, value = ops[j]
        if producer and depth == 1 and op in ("LOAD_FAST", "LOAD_CONST", "LOAD_FAST_CHECK",
                                               "COMPARE_OP", "IS_OP", "UNARY_NOT", "UNARY_NEGATIVE",
                                               "BINARY_OP", "CALL", "LOAD_ATTR"):
            return j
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


def _fuse_masked_arithmetic(body, nonnegative_constants, targets=None):
    if targets is None:
        targets = {row[5] for row in body if row[5] >= 0}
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


def _relocate(prologue, body):
    """Convert local jump labels to instruction offsets after the constants."""
    shift = len(prologue)
    if shift + len(body) > STENCIL_MAX_INSTS:
        return None
    return tuple(prologue) + tuple(
        (op, a, b, dst, imm, target + shift if target >= 0 else 0)
        for op, a, b, dst, imm, target in body
    )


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


def _range_candidates(code, ops, offset_to_idx, var_to_py):
    """Yield only the scalar bodies accepted by the range emitter."""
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
            if (not _direct_range(ops, fi) or target == var_nm or var_nm not in var_to_py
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
        if all(row[1] in ("LOAD_FAST", "LOAD_CONST", "BINARY_OP", "UNARY_NEGATIVE")
               for row in body_ops):
            yield fi, exit_idx, var_nm, target, reduction, body_ops


def _requires_python(fn, arg, ops):
    """Check live dependencies that whole-function stencils cannot lower.

    A plain global scalar needs a value guard. A heap constructor needs a
    virtual record layout. An incoming receiver supports self recursion,
    but a call to another Python method requires a virtual receiver.
    Never cache these decisions across jobs.
    """
    code = fn.__code__
    scope = fn.__globals__
    if type(scope) is not dict or any(type(k) is not str for k in scope):
        return False
    cls = type(arg)
    receiver = None
    if code.co_argcount and type(cls) is type and cls.__flags__ & (1 << 9):
        namespace = vars(cls)
        if all(type(k) is str for k in namespace):
            receiver = code.co_varnames[0]
    for i, (_, op, flags, name) in enumerate(ops):
        if op == "LOAD_GLOBAL":
            value = scope.get(name)
            if flags & 1:
                if (type(value) is type and value.__flags__ & (1 << 9)
                        and all(type(k) is str for k in vars(value))
                        and _inspect_vobj_class_stencil(value) is None):
                    return True
            elif type(value) is int or type(value) is float:
                return True
        elif receiver is not None:
            if op == "STORE_FAST" and name == receiver:
                receiver = None
            elif (op == "LOAD_ATTR" and flags & 1 and name != code.co_name and i
                  and ops[i-1][1] == "LOAD_FAST" and ops[i-1][3] == receiver
                  and type(namespace.get(name)) is FunctionType):
                return True
    return False


def _eligible_stencil_code(code):
    # No variadic, generator, coroutine or async-generator frames.
    return (code is not None and len(code.co_code) <= STENCIL_MAX_CODE
            and not code.co_flags & 0x2AC and not code.co_kwonlyargcount
            and not code.co_freevars and code.co_argcount <= 16)


_SCALAR_ENTRY_OPS = frozenset(("NOP", "LOAD_FAST", "STORE_FAST", "LOAD_CONST",
                               "BINARY_OP", "UNARY_NEGATIVE", "RETURN_VALUE"))


class _StencilPlan(_RangePlan):
    """Extend the shared instruction and bound analysis with lowering state."""
    __slots__ = ("_ranges", "_regions", "leaf")

    def __init__(self, code, raw=None, *, initial=None):
        super().__init__(code, raw)
        if initial is not None and initial.code_ref() is code:
            self.decoded = initial.decoded
            self._bounds = initial._bounds
        self._ranges = self._regions = self.leaf = None

    def training_sample(self, code, arg, budget, obs):
        from ._native_discovery import _FunctionAnalysis
        if self._bounds is None:
            self._bounds = self._range_bounds(code)
        return _FunctionAnalysis.range_sample(self._bounds, arg, budget, obs)

    @staticmethod
    def _iterated_argument(spec, kinds):
        for index, (_, kind, slot) in enumerate(spec[0]):
            if kind in kinds and any(op[0] == ST_SEQ_NEXT and op[1] == slot * 8
                                     for op in spec[2]):
                return index
        return None

    def numeric_iteration(self, spec):
        return self._iterated_argument(spec, (ST_ARG_I64_SEQ_RO, ST_ARG_F64_SEQ_RO,
                                              ST_ARG_NUMERIC_SEQ_RO)) is not None

    def list_sample(self, spec, obs):
        """Track an exact object list used directly as a loop input."""
        if len(obs) == 8:
            index = self._iterated_argument(spec, (ST_ARG_PYOBJ_LIST,))
            if index is not None and index < 254:
                from ._native_discovery import _observe_extent
                _observe_extent(obs, index + 2)
                return True
        return False

    def wrapper_only(self, fn, arg):
        code = fn.__code__
        # Protect exception paths, including inlined comprehensions, and
        # leave nested code to the generator and helper analysis.
        if (code.co_exceptiontable or code.co_cellvars or code.co_freevars
                or len(code.co_code) > STENCIL_MAX_CODE * 2):
            return False
        raw = self.raw
        if not code.co_names:
            from ._native_discovery import _local_wrapper
            return _local_wrapper(code, raw)
        if (opcode.opmap["RAISE_VARARGS"] in raw or opcode.opmap["MAKE_FUNCTION"] in raw
                or opcode.opmap["LOAD_GLOBAL"] not in raw and opcode.opmap["LOAD_ATTR"] not in raw):
            return False
        ops, _, _ = self.decode(code)
        if not _requires_python(fn, arg, ops):
            return False
        # A Python prologue never rules out a native inner region.
        return not self.ranges(code)

    def ranges(self, code):
        """Share structural loop proofs. Each emitter still selects its legal subset."""
        if self._ranges is None:
            ops, offsets, _ = self.decode(code)
            self._ranges = tuple(_range_candidates(code, ops, offsets, code.co_varnames))
        return self._ranges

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
        if check_closed_form and prefer_closed_form(self.raw, self.regions(fn)):
            from ._stencil_ranges import _closed_range_entry
            return _closed_range_entry(fn.__code__, self), True
        from ._stencil_compile import compile_stencil_with_feedback
        return compile_stencil_with_feedback(
            fn, frame=frame, require_loop=True, arg0=arg0, _plan=self), False

    def scalar_entry(self, code, kinds):
        """Share the decode on a miss, but never cache argument-dependent decisions."""
        if (self.code_ref() is not code or not _eligible_stencil_code(code)
                or code.co_names or code.co_exceptiontable or code.co_cellvars
                or len(kinds) != code.co_argcount or any(k not in (ST_ARG_I64, ST_ARG_F64) for k in kinds)):
            return
        ops, _, ret = self.decode(code)
        if ret is None:
            return
        for _, op, arg, value in ops:
            if (op not in _SCALAR_ENTRY_OPS
                    or op == "BINARY_OP" and arg not in _I_BINOPS and arg not in _F_BINOPS and arg not in _POWER_OPS
                    or op == "LOAD_CONST" and type(value) not in (int, float)):
                return
        from ._scalar_region import _compile_scalar_entry
        return _compile_scalar_entry(code, kinds, ops)


def prefer_closed_form(raw, loops):
    """Do not sacrifice another loop's full-function compilation."""
    return (loops and all(len(loop) == 10 for loop in loops)
            and raw.count(opcode.opmap["JUMP_BACKWARD"]) == len(loops))


def compile_range_regions(fn, *, _plan=None, reductions=True):
    """Compile a region independently of the Python prologue and epilogue.

    A reduction updates the index and one exact integer or float local. The
    native dispatcher starts at a backedge after one interpreted iteration.
    """
    code = getattr(fn, "__code__", fn if type(fn) is CodeType else None)
    if code is None or len(code.co_code) > STENCIL_MAX_CODE * 2:
        return None
    if _plan is not None and _plan.code_ref() is not code:
        _plan = None
    raw = _plan.raw if _plan is not None else code.co_code[::2]
    if opcode.opmap["LIST_APPEND"] not in raw and not (
            reductions and opcode.opmap["FOR_ITER"] in raw and opcode.opmap["BINARY_OP"] in raw):
        return None
    plan = _plan or _StencilPlan(code, raw)
    candidates = plan.ranges(code)
    if not candidates:
        return None
    from ._stencil_ranges import emit_ranges
    return emit_ranges(code, plan.decoded[0], candidates, reductions)
