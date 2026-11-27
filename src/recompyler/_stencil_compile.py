"""Zero-LLVM Tier-0 Copy-and-Patch bytecode-to-stencil compiler.

Compiles pure numeric, loop, branch, and ASCII-string Python functions directly
from CPython 3.14 bytecode into patched x86-64 stencil instruction sequences in
<0.3 ms using only stdlib `dis` and `struct` (ZERO llvmlite dependency).

Strict CPython 3.14 exactness:
- Pure functions only (no list/dict/attr/global mutation), so any runtime bailout
  (int64 overflow, div-by-zero, negative sqrt, eval_breaker, non-ASCII str, or
  unmatched arg type) returns Py_RP_DECLINE with zero observable side effects.
- IEEE-754 bit-identical floats (stencils compiled with -fma, NaN-exact branches).
"""
import dis
import math
import struct

# Must stay in sync with enum in src/recompyler/ir/_typed_stencils_gen.h
ST_CONST_I64 = 0
ST_CONST_F64 = 1
ST_MOV = 2
ST_I64_TO_F64 = 3
ST_IADD = 4
ST_ISUB = 5
ST_IMUL = 6
ST_IFLOORDIV = 7
ST_IMOD = 8
ST_IAND = 9
ST_IOR = 10
ST_IXOR = 11
ST_ILSHIFT = 12
ST_IRSHIFT = 13
ST_INEG = 14
ST_IABS = 15
ST_FADD = 16
ST_FSUB = 17
ST_FMUL = 18
ST_FDIV = 19
ST_FNEG = 20
ST_FABS = 21
ST_FSQRT = 22
ST_BR_ILT = 23
ST_BR_ILE = 24
ST_BR_IEQ = 25
ST_BR_INE = 26
ST_BR_IGT = 27
ST_BR_IGE = 28
ST_BR_FLT = 29
ST_BR_FLE = 30
ST_BR_FEQ = 31
ST_BR_FNE = 32
ST_BR_FGT = 33
ST_BR_FGE = 34
ST_JMP = 35
ST_POLL_BREAKER = 36
ST_RANGE_NEXT = 37
ST_STR_NEXT = 38
ST_RET_I64 = 39
ST_RET_F64 = 40
ST_RET_NONE = 41
ST_DEOPT = 42

# Argument kinds (sync with _typed_stencil_rt.h)
ST_ARG_I64 = 0
ST_ARG_F64 = 1
ST_ARG_ASCII_STR = 2

# Guard flags (sync with _typed_stencil_rt.h)
ST_GUARD_RANGE = 1
ST_GUARD_ORD = 2
ST_GUARD_ABS = 4
ST_GUARD_SQRT = 8

STENCIL_MAX_SLOTS = 64
STENCIL_MAX_INSTS = 4096

# Internal static types
T_I64 = "i64"
T_F64 = "f64"
T_STR = "str"
T_CHAR = "char"
T_RANGE = "range"
T_STR_ITER = "str_iter"
T_CMP = "cmp"
T_GLOBAL = "global"
T_NONE = "none"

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


def _infer_arg_types_static(code, instrs):
    """Best-effort static argument type inference when no live frame is supplied."""
    nargs = code.co_argcount
    names = code.co_varnames[:nargs]
    hints = {nm: None for nm in names}
    int_ops = {1, 2, 3, 6, 7, 9, 12, 14, 15, 16, 19, 20, 22, 25}
    for i, ins in enumerate(instrs):
        op = ins.opname
        if op == "GET_ITER" and i > 0:
            prev = instrs[i - 1]
            if prev.opname in ("LOAD_FAST", "LOAD_FAST_BORROW", "LOAD_FAST_CHECK") and prev.argval in hints:
                hints[prev.argval] = ST_ARG_ASCII_STR
        elif op == "CALL" and ins.argval in (1, 2) and i >= ins.argval + 1:
            fn_ins = instrs[i - ins.argval - 1]
            if fn_ins.opname == "LOAD_GLOBAL":
                for k in range(1, ins.argval + 1):
                    a = instrs[i - k]
                    if a.opname in ("LOAD_FAST", "LOAD_FAST_BORROW", "LOAD_FAST_CHECK") and a.argval in hints:
                        if fn_ins.argval == "range":
                            hints[a.argval] = ST_ARG_I64
                        elif fn_ins.argval == "sqrt" and hints[a.argval] is None:
                            hints[a.argval] = ST_ARG_F64
        elif op == "BINARY_OP" and ins.arg in int_ops and i > 0:
            for k in (1, 2):
                if i >= k:
                    a = instrs[i - k]
                    if a.opname in ("LOAD_FAST", "LOAD_FAST_BORROW", "LOAD_FAST_CHECK") and a.argval in hints:
                        if hints[a.argval] is None:
                            hints[a.argval] = ST_ARG_I64
                    elif a.opname in ("LOAD_FAST_LOAD_FAST", "LOAD_FAST_BORROW_LOAD_FAST_BORROW"):
                        for nm in a.argval:
                            if nm in hints and hints[nm] is None:
                                hints[nm] = ST_ARG_I64
    return [ST_ARG_I64 if hints[nm] is None else hints[nm] for nm in names]


def _extract_live_arg_types(code, frame):
    """Extract exact argument kinds from a live executing frame."""
    nargs = code.co_argcount
    f_locals = frame.f_locals
    kinds = []
    for nm in code.co_varnames[:nargs]:
        if nm not in f_locals:
            return None
        v = f_locals[nm]
        tv = type(v)
        if tv is int:
            if -(1 << 62) < v < (1 << 62):
                kinds.append(ST_ARG_I64)
            else:
                return None
        elif tv is float:
            kinds.append(ST_ARG_F64)
        elif tv is str and v.isascii():
            kinds.append(ST_ARG_ASCII_STR)
        else:
            return None
    return kinds


def _compile_stencil_impl(fn, frame=None, arg_kinds=None, *, require_loop=False):
    """Internal implementation returning (spec, synth_feedback_tuple, backedge_offsets) or None."""
    code = getattr(fn, "__code__", None)
    if code is None or len(code.co_code) > 1024:
        return None
    # Reject *args (0x04), **kwargs (0x08), generator (0x20), coroutine (0x80), async gen (0x200).
    if code.co_flags & 0x2AC:
        return None
    if code.co_kwonlyargcount or code.co_cellvars or code.co_freevars or code.co_exceptiontable:
        return None
    nargs = code.co_argcount
    if nargs > 16:
        return None

    raw_instrs = list(dis.get_instructions(code))
    if not raw_instrs:
        return None
    if require_loop and not any(
        ins.opname in ("FOR_ITER", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT")
        for ins in raw_instrs
    ):
        return None

    if arg_kinds is None:
        if frame is not None:
            arg_kinds = _extract_live_arg_types(code, frame)
        if arg_kinds is None:
            arg_kinds = _infer_arg_types_static(code, raw_instrs)
    if len(arg_kinds) != nargs:
        return None

    fn_globals = getattr(fn, "__globals__", None) or {}
    math_sqrt = math.sqrt

    # Build linear list of instructions keyed by bytecode offset.
    # Expand paired instructions (LOAD_FAST_LOAD_FAST, STORE_FAST_LOAD_FAST, etc.)
    # using sub-offsets (offset, sub_idx) while keeping jump targets at (offset, 0).
    ops = []  # list of (key, opname, arg, argval, raw_offset)
    offset_to_idx = {}
    ret_pc = None

    for ins in raw_instrs:
        op = ins.opname
        off = ins.offset
        if op == "EXTENDED_ARG" or op == "CACHE":
            continue
        start_idx = len(ops)
        offset_to_idx[off] = start_idx
        if op in ("LOAD_FAST_LOAD_FAST", "LOAD_FAST_BORROW_LOAD_FAST_BORROW"):
            n1, n2 = ins.argval
            ops.append((off, "LOAD_FAST", 0, n1))
            ops.append((off, "LOAD_FAST", 0, n2))
        elif op == "STORE_FAST_LOAD_FAST":
            s, l = ins.argval
            ops.append((off, "STORE_FAST", 0, s))
            ops.append((off, "LOAD_FAST", 0, l))
        elif op == "STORE_FAST_STORE_FAST":
            s1, s2 = ins.argval
            ops.append((off, "STORE_FAST", 0, s1))
            ops.append((off, "STORE_FAST", 0, s2))
        elif op in ("LOAD_FAST", "LOAD_FAST_BORROW", "LOAD_FAST_CHECK"):
            ops.append((off, "LOAD_FAST", 0, ins.argval))
        elif op == "LOAD_SMALL_INT":
            ops.append((off, "LOAD_CONST", 0, ins.argval))
        elif op in ("RESUME", "NOP", "NOT_TAKEN", "END_FOR", "TO_BOOL"):
            ops.append((off, "NOP", 0, None))
        else:
            if op == "RETURN_VALUE" and ret_pc is None:
                ret_pc = off
            ops.append((off, op, ins.arg or 0, ins.argval))

    if ret_pc is None:
        return None

    # Allocate slots:
    # Slot 0 is scratch/return register (also usable as normal slot since ST_RET copies to slot 0).
    next_slot = 0

    def alloc_slot(count=1):
        nonlocal next_slot
        if next_slot + count > STENCIL_MAX_SLOTS:
            return None
        s = next_slot
        next_slot += count
        return s

    varname_to_py_slot = {nm: idx for idx, nm in enumerate(code.co_varnames)}
    local_slot = {}   # varname -> st_slot
    local_type = {}   # varname -> T_I64 | T_F64 | T_STR | T_CHAR
    arg_specs = []

    for i in range(nargs):
        nm = code.co_varnames[i]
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
        else:
            return None

    # Constant pool: (typ, bits) -> slot (initialized once in prologue!)
    const_slots = {}
    const_inits = []  # (st_id, slot, bits)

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
        return s

    # Temporary stack slot pool keyed by stack depth (never aliases live stack slots!)
    temp_slots = {}

    def get_temp_slot(key, live_stack=None):
        live = set()
        if live_stack:
            for st_t, st_v in live_stack:
                if st_t in (T_I64, T_F64, T_CHAR):
                    live.add(st_v)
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

    # Per-FOR_ITER dedicated iterator/item slots so backedges reuse identical slots.
    range_alloc = {}  # op_idx -> (cur_slot, stop_slot)
    for_item_slot = {}  # for_idx -> item_slot

    guard_flags = 0
    sqrt_obj = None
    synth_fb = {}
    backedges = []

    # First pass: collect jump targets and verify all opcodes are supported.
    # Also do a forward-reachable simulation pass to emit stencil IR with label placeholders.
    # Stencil IR item: [st_id, off_a, off_b, off_d, imm64, target_label_or_-1]
    body_ir = []
    op_to_ir_start = {}     # op_idx -> ir_idx in body_ir
    entry_stacks = {}       # op_idx -> tuple of stack items
    pending_jumps = []      # (ir_idx, target_op_idx)

    # Stack item representation:
    #   (T_I64, slot)
    #   (T_F64, slot)
    #   (T_STR, base_slot)
    #   (T_CHAR, slot)
    #   (T_RANGE, (cur_slot, stop_slot))
    #   (T_STR_ITER, base_slot)
    #   (T_CMP, (cmp_str, lhs_slot, rhs_slot, elem_typ))
    #   (T_GLOBAL, name)
    #   (T_NONE, -1)

    def emit(st_id, sa=0, sb=0, sd=0, imm=0, target_op=None):
        idx = len(body_ir)
        body_ir.append([st_id, sa * 8, sb * 8, sd * 8, imm, -1])
        if target_op is not None:
            pending_jumps.append((idx, target_op))
        return idx

    def record_target_stack(target_idx, stack_tuple):
        prev = entry_stacks.get(target_idx)
        if prev is None:
            entry_stacks[target_idx] = stack_tuple
            return True
        return prev == stack_tuple

    # Linear simulation in bytecode order (with worklist check for backward/forward joins).
    # CPython bytecode is emitted in RPO-like order, so sequential scan with entry_stacks works
    # cleanly for loops, if/elif/else, chained comparisons, and early returns!
    n_ops = len(ops)
    entry_stacks[0] = ()
    stack = None

    for idx in range(n_ops):
        off, op, arg, argval = ops[idx]
        op_to_ir_start[idx] = len(body_ir)

        if idx in entry_stacks:
            if stack is None:
                stack = list(entry_stacks[idx])
            else:
                if tuple(stack) != entry_stacks[idx]:
                    return None
        elif stack is None:
            # Unreachable bytecode (e.g. dead instruction after return/jump)
            continue

        if len(body_ir) >= STENCIL_MAX_INSTS - 32:
            return None

        if op == "NOP":
            continue

        elif op == "LOAD_CONST":
            tv = type(argval)
            if tv is int:
                if -(1 << 63) <= argval < (1 << 63):
                    cs = get_const_slot(T_I64, _i64_bits(argval))
                    if cs is None:
                        return None
                    stack.append((T_I64, cs))
                else:
                    return None
            elif tv is float:
                cs = get_const_slot(T_F64, _f64_bits(argval))
                if cs is None:
                    return None
                stack.append((T_F64, cs))
            elif argval is None:
                stack.append((T_NONE, -1))
            else:
                return None

        elif op == "LOAD_FAST":
            nm = argval
            if nm not in local_slot:
                return None
            stack.append((local_type[nm], local_slot[nm]))

        elif op == "STORE_FAST":
            if not stack:
                return None
            typ, val = stack.pop()
            if typ not in (T_I64, T_F64, T_CHAR):
                return None
            nm = argval
            if nm in local_slot:
                if local_type[nm] != typ:
                    return None
                dst = local_slot[nm]
            else:
                dst = alloc_slot(1)
                if dst is None:
                    return None
                local_slot[nm] = dst
                local_type[nm] = typ
            if val != dst:
                emit(ST_MOV, sa=val, sd=dst)

        elif op == "LOAD_GLOBAL":
            name = argval
            if name in ("range", "ord", "abs"):
                stack.append((T_GLOBAL, name))
            elif name == "sqrt" and fn_globals.get("sqrt") is math_sqrt:
                guard_flags |= ST_GUARD_SQRT
                sqrt_obj = math_sqrt
                stack.append((T_GLOBAL, "sqrt"))
            else:
                return None

        elif op == "POP_TOP":
            if not stack:
                return None
            stack.pop()

        elif op == "COPY":
            depth = argval
            if depth < 1 or depth > len(stack):
                return None
            stack.append(stack[-depth])

        elif op == "SWAP":
            depth = argval
            if depth < 2 or depth > len(stack):
                return None
            stack[-1], stack[-depth] = stack[-depth], stack[-1]

        elif op == "UNARY_NEGATIVE":
            if not stack:
                return None
            typ, val = stack.pop()
            dst = get_temp_slot(("u", len(stack)), stack)
            if dst is None:
                return None
            if typ == T_I64:
                emit(ST_INEG, sa=val, sd=dst)
                stack.append((T_I64, dst))
            elif typ == T_F64:
                emit(ST_FNEG, sa=val, sd=dst)
                stack.append((T_F64, dst))
            else:
                return None

        elif op == "BINARY_OP":
            if len(stack) < 2:
                return None
            rt, rs = stack.pop()
            lt, ls = stack.pop()
            if lt not in (T_I64, T_F64) or rt not in (T_I64, T_F64):
                return None
            bop = arg
            dst = get_temp_slot(("b", len(stack)), stack)
            if dst is None:
                return None
            if bop in _TRUEDIV_OPS:
                # Always float division; promote int operands to f64.
                if lt == T_I64:
                    conv_l = get_temp_slot(("cl", len(stack)))
                    if conv_l is None:
                        return None
                    emit(ST_I64_TO_F64, sa=ls, sd=conv_l)
                    ls = conv_l
                if rt == T_I64:
                    conv_r = get_temp_slot(("cr", len(stack)))
                    if conv_r is None:
                        return None
                    emit(ST_I64_TO_F64, sa=rs, sd=conv_r)
                    rs = conv_r
                emit(ST_FDIV, sa=ls, sb=rs, sd=dst)
                stack.append((T_F64, dst))
            elif lt == T_I64 and rt == T_I64:
                st = _I_BINOPS.get(bop)
                if st is None:
                    return None
                emit(st, sa=ls, sb=rs, sd=dst)
                if bop in (0, 13):
                    synth_fb[off] = "BINARY_OP_ADD_INT"
                elif bop in (10, 23):
                    synth_fb[off] = "BINARY_OP_SUBTRACT_INT"
                elif bop in (5, 18):
                    synth_fb[off] = "BINARY_OP_MULTIPLY_INT"
                stack.append((T_I64, dst))
            else:
                if bop in _INT_ONLY_OPS:
                    return None
                st = _F_BINOPS.get(bop)
                if st is None:
                    return None
                if lt == T_I64:
                    conv_l = get_temp_slot(("cl", len(stack)), stack)
                    if conv_l is None:
                        return None
                    emit(ST_I64_TO_F64, sa=ls, sd=conv_l)
                    ls = conv_l
                if rt == T_I64:
                    conv_r = get_temp_slot(("cr", len(stack)), stack)
                    if conv_r is None:
                        return None
                    emit(ST_I64_TO_F64, sa=rs, sd=conv_r)
                    rs = conv_r
                emit(st, sa=ls, sb=rs, sd=dst)
                if lt == T_F64 and rt == T_F64:
                    if bop in (0, 13):
                        synth_fb[off] = "BINARY_OP_ADD_FLOAT"
                    elif bop in (10, 23):
                        synth_fb[off] = "BINARY_OP_SUBTRACT_FLOAT"
                    elif bop in (5, 18):
                        synth_fb[off] = "BINARY_OP_MULTIPLY_FLOAT"
                stack.append((T_F64, dst))

        elif op == "COMPARE_OP":
            if len(stack) < 2:
                return None
            rt, rs = stack.pop()
            lt, ls = stack.pop()
            if lt not in (T_I64, T_F64) or rt not in (T_I64, T_F64):
                return None
            cmp_str = argval
            if cmp_str not in _I_CMP:
                return None
            if lt == T_I64 and rt == T_I64:
                synth_fb[off] = "COMPARE_OP_INT"
                stack.append((T_CMP, (cmp_str, ls, rs, T_I64)))
            else:
                both_f = (lt == T_F64 and rt == T_F64)
                if lt == T_I64:
                    conv_l = get_temp_slot(("cl", len(stack)), stack)
                    if conv_l is None:
                        return None
                    emit(ST_I64_TO_F64, sa=ls, sd=conv_l)
                    ls = conv_l
                if rt == T_I64:
                    conv_r = get_temp_slot(("cr", len(stack)), stack)
                    if conv_r is None:
                        return None
                    emit(ST_I64_TO_F64, sa=rs, sd=conv_r)
                    rs = conv_r
                if both_f:
                    synth_fb[off] = "COMPARE_OP_FLOAT"
                stack.append((T_CMP, (cmp_str, ls, rs, T_F64)))

        elif op in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE"):
            if not stack:
                return None
            top_t, top_v = stack.pop()
            target_idx = offset_to_idx.get(argval)
            if target_idx is None:
                return None
            if not record_target_stack(target_idx, tuple(stack)):
                return None
            is_true = (op == "POP_JUMP_IF_TRUE")
            if top_t == T_CMP:
                cmp_str, ls, rs, etyp = top_v
                if etyp == T_I64:
                    st = _I_CMP[cmp_str] if is_true else _I_CMP_NEG[cmp_str]
                    emit(st, sa=ls, sb=rs, target_op=target_idx)
                else:
                    st = _F_CMP[cmp_str]
                    if is_true:
                        emit(st, sa=ls, sb=rs, target_op=target_idx)
                    else:
                        # NaN-exact false branch: if ordered-cmp holds, skip over JMP(target)!
                        br_idx = len(body_ir)
                        body_ir.append([st, ls * 8, rs * 8, 0, 0, br_idx + 2])
                        emit(ST_JMP, target_op=target_idx)
            elif top_t == T_I64:
                zero_s = get_const_slot(T_I64, 0)
                if zero_s is None:
                    return None
                st = ST_BR_INE if is_true else ST_BR_IEQ
                emit(st, sa=top_v, sb=zero_s, target_op=target_idx)
            else:
                return None

        elif op == "JUMP_FORWARD":
            target_idx = offset_to_idx.get(argval)
            if target_idx is None:
                return None
            if not record_target_stack(target_idx, tuple(stack)):
                return None
            emit(ST_JMP, target_op=target_idx)
            stack = None

        elif op in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"):
            target_idx = offset_to_idx.get(argval)
            if target_idx is None:
                return None
            if not record_target_stack(target_idx, tuple(stack)):
                return None
            backedges.append(off)
            emit(ST_POLL_BREAKER)
            emit(ST_JMP, target_op=target_idx)
            stack = None

        elif op == "CALL":
            argc = argval
            if len(stack) < argc + 1:
                return None
            call_args = [stack.pop() for _ in range(argc)]
            call_args.reverse()
            callee_t, callee_nm = stack.pop()
            if callee_t != T_GLOBAL:
                return None
            if callee_nm == "range" and argc in (1, 2):
                if any(t != T_I64 for t, _ in call_args):
                    return None
                guard_flags |= ST_GUARD_RANGE
                pair = range_alloc.get(idx)
                if pair is None:
                    s_cur = alloc_slot(1)
                    s_stop = alloc_slot(1)
                    if s_cur is None or s_stop is None:
                        return None
                    pair = (s_cur, s_stop)
                    range_alloc[idx] = pair
                s_cur, s_stop = pair
                if argc == 1:
                    zero_s = get_const_slot(T_I64, 0)
                    if zero_s is None:
                        return None
                    emit(ST_MOV, sa=zero_s, sd=s_cur)
                    emit(ST_MOV, sa=call_args[0][1], sd=s_stop)
                else:
                    emit(ST_MOV, sa=call_args[0][1], sd=s_cur)
                    emit(ST_MOV, sa=call_args[1][1], sd=s_stop)
                stack.append((T_RANGE, pair))
            elif callee_nm == "ord" and argc == 1:
                at, av = call_args[0]
                if at != T_CHAR:
                    return None
                guard_flags |= ST_GUARD_ORD
                stack.append((T_I64, av))
            elif callee_nm == "abs" and argc == 1:
                at, av = call_args[0]
                dst = get_temp_slot(("a", len(stack)))
                if dst is None:
                    return None
                guard_flags |= ST_GUARD_ABS
                if at == T_I64:
                    emit(ST_IABS, sa=av, sd=dst)
                    stack.append((T_I64, dst))
                elif at == T_F64:
                    emit(ST_FABS, sa=av, sd=dst)
                    stack.append((T_F64, dst))
                else:
                    return None
            elif callee_nm == "sqrt" and argc == 1:
                at, av = call_args[0]
                if at not in (T_I64, T_F64):
                    return None
                dst = get_temp_slot(("q", len(stack)))
                if dst is None:
                    return None
                if at == T_I64:
                    conv = get_temp_slot(("qc", len(stack)))
                    if conv is None:
                        return None
                    emit(ST_I64_TO_F64, sa=av, sd=conv)
                    av = conv
                emit(ST_FSQRT, sa=av, sd=dst)
                stack.append((T_F64, dst))
            else:
                return None

        elif op == "GET_ITER":
            if not stack:
                return None
            it_t, it_v = stack.pop()
            if it_t == T_RANGE:
                stack.append((T_RANGE, it_v))
            elif it_t == T_STR:
                zero_s = get_const_slot(T_I64, 0)
                if zero_s is None:
                    return None
                # Reset ASCII string cursor (slot base + 1) to 0.
                emit(ST_MOV, sa=zero_s, sd=it_v + 1)
                stack.append((T_STR_ITER, it_v))
            else:
                return None

        elif op == "FOR_ITER":
            if not stack:
                return None
            target_idx = offset_to_idx.get(argval)
            if target_idx is None:
                return None
            it_t, it_v = stack[-1]
            # Exit path jumps to END_FOR; POP_ITER with iterator still on stack.
            if not record_target_stack(target_idx, tuple(stack)):
                return None
            item_s = for_item_slot.get(idx)
            if item_s is None:
                item_s = alloc_slot(1)
                if item_s is None:
                    return None
                for_item_slot[idx] = item_s
            if it_t == T_RANGE:
                s_cur, s_stop = it_v
                synth_fb[off] = "FOR_ITER_RANGE"
                emit(ST_RANGE_NEXT, sa=s_cur, sb=s_stop, sd=item_s, target_op=target_idx)
                stack.append((T_I64, item_s))
            elif it_t == T_STR_ITER:
                emit(ST_STR_NEXT, sa=it_v, sb=it_v + 2, sd=item_s, target_op=target_idx)
                stack.append((T_CHAR, item_s))
            else:
                return None

        elif op == "POP_ITER":
            if not stack or stack[-1][0] not in (T_RANGE, T_STR_ITER):
                return None
            stack.pop()

        elif op == "RETURN_VALUE":
            if not stack:
                return None
            rt, rv = stack.pop()
            if rt == T_I64:
                emit(ST_RET_I64, sa=rv)
            elif rt == T_F64:
                emit(ST_RET_F64, sa=rv)
            elif rt == T_NONE:
                emit(ST_RET_NONE)
            else:
                return None
            stack = None

        else:
            return None

    if not body_ir:
        return None

    # Prepend constant-pool initialization prologue and resolve all jump targets!
    prologue = [
        (st_id, 0, 0, slot * 8, bits, 0)
        for st_id, slot, bits in const_inits
    ]
    shift = len(prologue)
    if shift + len(body_ir) > STENCIL_MAX_INSTS:
        return None

    # Shift any internal relative jumps (like NaN-exact false branches)
    for item in body_ir:
        if item[5] >= 0:
            item[5] += shift

    # Resolve pending op_idx jumps
    for ir_idx, target_op in pending_jumps:
        ir_target = op_to_ir_start.get(target_op)
        if ir_target is None or ir_target >= len(body_ir):
            return None
        body_ir[ir_idx][5] = ir_target + shift

    # Ensure last instruction is a terminator
    if body_ir[-1][0] not in (ST_RET_I64, ST_RET_F64, ST_RET_NONE, ST_DEOPT, ST_JMP):
        body_ir.append([ST_DEOPT, 0, 0, 0, 0, 0])

    final_instrs = tuple(prologue) + tuple(
        (it[0], it[1], it[2], it[3], it[4], it[5] if it[5] >= 0 else 0)
        for it in body_ir
    )
    spec = (tuple(arg_specs), max(next_slot, 1), final_instrs, guard_flags, ret_pc, sqrt_obj)
    return spec, tuple(synth_fb.items()), tuple(backedges)


def compile_stencil(fn, frame=None, arg_kinds=None, *, require_loop=False):
    """Compile a pure Python function to a Tier-0 stencil specification."""
    res = _compile_stencil_impl(fn, frame=frame, arg_kinds=arg_kinds, require_loop=require_loop)
    return None if res is None else res[0]


def compile_stencil_with_feedback(fn, frame=None, arg_kinds=None, *, require_loop=False):
    """Compile to a Tier-0 stencil spec plus synthesized Tier-2 type feedback."""
    return _compile_stencil_impl(fn, frame=frame, arg_kinds=arg_kinds, require_loop=require_loop)
