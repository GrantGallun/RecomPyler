"""Zero-LLVM Tier-0 bytecode pattern matcher for instant cold-run native kernels.

Inspects plain CPython 3.14 bytecode in <0.1 ms (no llvmlite import) and
matches common numeric/buffer reduction and elementwise kernels to pre-compiled
MSVC /O2 strict-IEEE C dispatchers inside _recompyler_fork.
"""
from ._instruction_stream import instructions

TIER0_SUM_INT = 1
TIER0_SUM_FLOAT = 2
TIER0_DOT_FLOAT = 3
TIER0_SAXPY_D = 4
TIER0_ELEM_ADD_D = 5
TIER0_ELEM_SUB_D = 6
TIER0_ELEM_MUL_D = 7

_LOAD_FAST = {"LOAD_FAST", "LOAD_FAST_BORROW", "LOAD_FAST_CHECK"}
_LOAD_PAIR = {"LOAD_FAST_LOAD_FAST", "LOAD_FAST_BORROW_LOAD_FAST_BORROW"}


def _flatten(code, out):
    """Flatten LOAD_FAST_LOAD_FAST pairs and strip RESUME/NOP/NOT_TAKEN/CACHE."""
    for off, name, _, argval in instructions(code):
        if name in ("RESUME", "NOP", "NOT_TAKEN", "CACHE", "END_FOR", "POP_ITER", "EXTENDED_ARG"):
            continue
        if name in _LOAD_PAIR:
            n1, n2 = argval
            out.append(("LOAD_FAST", n1, off))
            out.append(("LOAD_FAST", n2, off))
        elif name in _LOAD_FAST:
            out.append(("LOAD_FAST", argval, off))
        elif name == "STORE_FAST_LOAD_FAST":
            s, l = argval
            out.append(("STORE_FAST", s, off))
            out.append(("LOAD_FAST", l, off))
        elif name == "STORE_FAST_STORE_FAST":
            s1, s2 = argval
            out.append(("STORE_FAST", s1, off))
            out.append(("STORE_FAST", s2, off))
        elif name == "LOAD_SMALL_INT":
            out.append(("LOAD_CONST", argval, off))
        else:
            out.append((name, argval, off))


def _is_range_len_header(ops, pos, arg_names):
    """Match LOAD_GLOBAL range, LOAD_GLOBAL len, LOAD_FAST <seq>, CALL 1, CALL 1, GET_ITER, FOR_ITER, STORE_FAST <i>."""
    if pos + 7 >= len(ops):
        return None
    if (ops[pos][0] == "LOAD_GLOBAL" and ops[pos][1] == "range"
            and ops[pos + 1][0] == "LOAD_GLOBAL" and ops[pos + 1][1] == "len"
            and ops[pos + 2][0] == "LOAD_FAST" and ops[pos + 2][1] in arg_names
            and ops[pos + 3][0] == "CALL" and ops[pos + 3][1] == 1
            and ops[pos + 4][0] == "CALL" and ops[pos + 4][1] == 1
            and ops[pos + 5][0] == "GET_ITER"
            and ops[pos + 6][0] == "FOR_ITER"
            and ops[pos + 7][0] == "STORE_FAST"
            and ops[pos + 7][1] not in arg_names):
        return ops[pos + 2][1], ops[pos + 7][1], pos + 8
    return None


def _is_subscr(ops, pos, seq_name, idx_name):
    return (pos + 2 < len(ops)
            and ops[pos][0] == "LOAD_FAST" and ops[pos][1] == seq_name
            and ops[pos + 1][0] == "LOAD_FAST" and ops[pos + 1][1] == idx_name
            and ops[pos + 2][0] == "BINARY_OP" and ops[pos + 2][1] == 26)  # []


def _positive_float_zero(value):
    # The C accumulators start at +0.0, including for an empty sequence.
    return type(value) is float and value.hex() == "0x0.0p+0"


def _match(fn, ops):
    code = getattr(fn, "__code__", None)
    if code is None or len(code.co_code) > 256:
        return None
    # Reject *args (0x04), **kwargs (0x08), generator (0x20), coroutine (0x80), async gen (0x200).
    if code.co_flags & 0x2AC:
        return None
    if code.co_kwonlyargcount or code.co_cellvars or code.co_freevars:
        return None
    if code.co_exceptiontable:
        return None
    nargs = code.co_argcount
    if nargs not in (1, 2, 3):
        return None
    arg_names = set(code.co_varnames[:nargs])
    slot_of = {name: idx for idx, name in enumerate(code.co_varnames[:nargs])}
    _flatten(code, ops)
    if len(ops) < 10 or ops[-1][0] != "RETURN_VALUE":
        return None
    ret_pc = ops[-1][2]

    # Pattern 1: sum_seq (1 arg): s = 0 (or 0.0); for i in range(len(a)): s += a[i]; return s
    if (nargs == 1 and ops[0][0] == "LOAD_CONST" and ops[1][0] == "STORE_FAST"):
        init_val = ops[0][1]
        acc = ops[1][1]
        if (type(init_val) is int and init_val == 0) or _positive_float_zero(init_val):
            hdr = _is_range_len_header(ops, 2, arg_names)
            if hdr is not None:
                seq, idx, p = hdr
                if acc == idx or acc in arg_names:
                    return None
                # Body: LOAD_FAST s, LOAD_FAST a, LOAD_FAST i, SUBSCR, BINARY_OP (+ or +=), STORE_FAST s, JUMP_BACKWARD, LOAD_FAST s, RETURN_VALUE
                if (p + 9 == len(ops)
                        and ops[p][0] == "LOAD_FAST" and ops[p][1] == acc
                        and _is_subscr(ops, p + 1, seq, idx)
                        and ops[p + 4][0] == "BINARY_OP" and ops[p + 4][1] in (0, 13)
                        and ops[p + 5][0] == "STORE_FAST" and ops[p + 5][1] == acc
                        and ops[p + 6][0].startswith("JUMP_BACKWARD")
                        and ops[p + 7][0] == "LOAD_FAST" and ops[p + 7][1] == acc):
                    kind = TIER0_SUM_INT if type(init_val) is int else TIER0_SUM_FLOAT
                    return (kind, slot_of[seq], 0, 0, 0, ret_pc)

    # Pattern 2: dot_seq (2 args): s = 0.0; for i in range(len(a)): s += a[i] * b[i]; return s
    if (nargs == 2 and ops[0][0] == "LOAD_CONST" and _positive_float_zero(ops[0][1])
            and ops[1][0] == "STORE_FAST"):
        acc = ops[1][1]
        hdr = _is_range_len_header(ops, 2, arg_names)
        if hdr is not None:
            seq_a, idx, p = hdr
            if acc == idx or acc in arg_names:
                return None
            other = (arg_names - {seq_a}).pop()
            # Body: LOAD s, a[i], b[i], *, +=, STORE s, JUMP_BACKWARD, LOAD s, RETURN
            if (p + 13 == len(ops)
                    and ops[p][0] == "LOAD_FAST" and ops[p][1] == acc
                    and _is_subscr(ops, p + 1, seq_a, idx)
                    and _is_subscr(ops, p + 4, other, idx)
                    and ops[p + 7][0] == "BINARY_OP" and ops[p + 7][1] == 5  # *
                    and ops[p + 8][0] == "BINARY_OP" and ops[p + 8][1] in (0, 13)  # + / +=
                    and ops[p + 9][0] == "STORE_FAST" and ops[p + 9][1] == acc
                    and ops[p + 10][0].startswith("JUMP_BACKWARD")
                    and ops[p + 11][0] == "LOAD_FAST" and ops[p + 11][1] == acc):
                return (TIER0_DOT_FLOAT, slot_of[seq_a], slot_of[other], 0, 0, ret_pc)

    # Pattern 3 (3 args): saxpy: for i in range(len(x)): y[i] = alpha * x[i] + y[i]
    # and elemwise: for i in range(len(x)): z[i] = x[i] op y[i]
    if nargs == 3:
        hdr = _is_range_len_header(ops, 0, arg_names)
        if hdr is not None:
            seq_x, idx, p = hdr
            # Check tail: JUMP_BACKWARD, (LOAD_CONST None | LOAD_FAST dst), RETURN_VALUE
            if len(ops) >= p + 10 and ops[-3][0].startswith("JUMP_BACKWARD"):
                ret_none = None
                ret_target = None
                if ops[-2][0] == "LOAD_CONST" and ops[-2][1] is None:
                    ret_none = 1
                elif ops[-2][0] == "LOAD_FAST" and ops[-2][1] in arg_names:
                    ret_none = 0
                    ret_target = ops[-2][1]
                if ret_none is not None:
                    body = ops[p:-3]
                    # saxpy: alpha, x[i], *, y[i], +, y, i, STORE_SUBSCR  (length 12)
                    if (len(body) == 12
                            and body[0][0] == "LOAD_FAST" and body[0][1] in arg_names
                            and _is_subscr(body, 1, seq_x, idx)
                            and body[4][0] == "BINARY_OP" and body[4][1] == 5
                            and body[5][0] == "LOAD_FAST" and body[5][1] in arg_names
                            and body[6][0] == "LOAD_FAST" and body[6][1] == idx
                            and body[7][0] == "BINARY_OP" and body[7][1] == 26
                            and body[8][0] == "BINARY_OP" and body[8][1] == 0
                            and body[9][0] == "LOAD_FAST" and body[9][1] == body[5][1]
                            and body[10][0] == "LOAD_FAST" and body[10][1] == idx
                            and body[11][0] == "STORE_SUBSCR"):
                        alpha, dst = body[0][1], body[5][1]
                        if len({alpha, seq_x, dst}) == 3 and (ret_none or ret_target == dst):
                            return (TIER0_SAXPY_D, slot_of[alpha], slot_of[seq_x], slot_of[dst], ret_none, ret_pc)
                    # elemwise: x[i], y[i], (+|-|*), z, i, STORE_SUBSCR (length 10)
                    if (len(body) == 10
                            and _is_subscr(body, 0, seq_x, idx)
                            and body[3][0] == "LOAD_FAST" and body[3][1] in arg_names
                            and body[4][0] == "LOAD_FAST" and body[4][1] == idx
                            and body[5][0] == "BINARY_OP" and body[5][1] == 26
                            and body[6][0] == "BINARY_OP" and body[6][1] in (0, 10, 5)
                            and body[7][0] == "LOAD_FAST" and body[7][1] in arg_names
                            and body[8][0] == "LOAD_FAST" and body[8][1] == idx
                            and body[9][0] == "STORE_SUBSCR"):
                        seq_y, dst = body[3][1], body[7][1]
                        op_map = {0: TIER0_ELEM_ADD_D, 10: TIER0_ELEM_SUB_D, 5: TIER0_ELEM_MUL_D}
                        if ret_none or ret_target == dst:
                            return (op_map[body[6][1]], slot_of[seq_x], slot_of[seq_y], slot_of[dst], ret_none, ret_pc)
    return None


def match_tier0(fn):
    """Return (kind, s0, s1, s2, ret_none, ret_pc) for a matching kernel."""
    return _match(fn, [])


def match_tier0_with_feedback(fn):
    """Return (spec, synth_feedback_items, backedge_offsets) or None."""
    ops = []
    spec = _match(fn, ops)
    if spec is None:
        return None
    kind = spec[0]
    is_int = (kind == TIER0_SUM_INT)
    fb = {}
    backedges = []
    for op, arg, off in ops:
        if op == "FOR_ITER":
            fb[off] = "FOR_ITER_RANGE"
        elif op.startswith("JUMP_BACKWARD"):
            backedges.append(off)
        elif op == "BINARY_OP":
            if arg in (0, 13):
                fb[off] = "BINARY_OP_ADD_INT" if is_int else "BINARY_OP_ADD_FLOAT"
            elif arg in (10, 23):
                fb[off] = "BINARY_OP_SUBTRACT_INT" if is_int else "BINARY_OP_SUBTRACT_FLOAT"
            elif arg in (5, 18):
                fb[off] = "BINARY_OP_MULTIPLY_INT" if is_int else "BINARY_OP_MULTIPLY_FLOAT"
    return spec, tuple(fb.items()), tuple(backedges)
