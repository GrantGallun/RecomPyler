"""Emit proven range bodies and lift a complete polynomial reduction.

Both forms consume the same structural proof from the stencil plan.
Keep this emitter independent of whole-function type inference.
"""
from ._stencil_ops import (
    STENCIL_MAX_SLOTS, ST_ARG_F64, ST_ARG_I64, ST_ARR_STORE, ST_BR_IGE,
    ST_CALL_HELPER, ST_CONST_F64, ST_CONST_I64, ST_FNEG, ST_GUARD_RANGE,
    ST_HELPER_RANGE_SUM, ST_IADD, ST_INEG, ST_JMP, ST_MOV, ST_POLL_BREAKER,
    ST_RET_NONE, ST_RET_PYOBJ, T_F64, T_I64, _I_BINOPS, _TRUEDIV_OPS,
    _emit_float_binary, _f64_bits, _fuse_masked_arithmetic, _i64_bits, _relocate,
)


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


def _closed_range_entry(code, plan):
    """Lift a proven polynomial region when it is the entire computation.

    Check the operations on either side of the region. Argument binding,
    including keyword-only arguments, has already populated fast locals.
    """
    if len(plan._regions) != 1 or code.co_cellvars:
        return None
    loop, = plan._regions
    ops, offsets, ret_pc = plan.decode(code)
    if ret_pc is None:
        return None
    acc = code.co_varnames[loop[7]]
    tail = [(op, v) for _, op, _, v in ops[offsets[loop[1]]:]
            if op not in ("NOP", "END_FOR", "POP_ITER")]
    if code.co_exceptiontable:
        # An empty finally only reraises. A guard failure still transfers
        # to the untouched Python frame, including its exception table.
        if tail[2:] != [("PUSH_EXC_INFO", None), ("RERAISE", 0), ("COPY", 3),
                        ("POP_EXCEPT", None), ("RERAISE", 1)]:
            return None
        tail = tail[:2]
    if tail != [("LOAD_FAST", acc), ("RETURN_VALUE", None)]:
        return None
    header = next(i for i, row in enumerate(ops) if row[1] == "FOR_ITER")
    head = [row for row in ops[:header] if row[1] != "NOP"]
    if (not 6 <= len(head) <= 8 or head[1][1::2] != ("STORE_FAST", acc)
            or head[2][1::2] != ("LOAD_GLOBAL", "range")
            or head[-2][1::2] != ("CALL", len(head) - 5) or head[-1][1] != "GET_ITER"):
        return None
    bounds = head[3:-2]
    if any(row[1] == "LOAD_FAST" and row[3] == acc for row in bounds):
        return None  # the accumulator may have overwritten an input

    def const(n):
        return (0, "LOAD_CONST", 0, n)

    if len(bounds) == 1:
        bounds.insert(0, const(0))
    if len(bounds) == 2:
        bounds.append(const(1))
    args = code.co_varnames[:code.co_argcount + code.co_kwonlyargcount]
    inputs, rows = {}, []
    for slot, (_, op, raw, value) in enumerate([*bounds, head[0], *map(const, loop[9])]):
        if op == "LOAD_CONST" and type(value) is int and -(1 << 63) <= value < 1 << 63:
            rows.append((ST_CONST_I64, 0, 0, slot * 8, value & ((1 << 64) - 1), 0))
        elif ((op == "LOAD_FAST" and value in args) or
              (op == "LOAD_DEREF" and value in code.co_freevars and raw < 256)):
            # A closure is a live input. Never put the current value into
            # the cached formula shared by functions with the same code.
            src = inputs.setdefault(raw if op == "LOAD_DEREF" else args.index(value), slot)
            if src != slot:
                rows.append((ST_MOV, src * 8, 0, slot * 8, 0, 0))
        else:
            return None
    rows.extend(((ST_CALL_HELPER, 0, 48, 56, ST_HELPER_RANGE_SUM, 0),
                 (ST_RET_PYOBJ, 56, 0, 0, 0, 0)))
    specs = tuple((py, ST_ARG_I64, slot) for py, slot in inputs.items())
    obs = bytearray(8)
    obs[1] = 1
    extra = ((), (), 0, (), obs, (), (), ())
    spec = specs, 8, tuple(rows), ST_GUARD_RANGE, ret_pc, extra
    return spec, (), (), {}, obs, (), {}


def emit_ranges(code, ops, candidates, reductions):
    var_to_py = {nm: i for i, nm in enumerate(code.co_varnames)}
    loops = []
    for fi, exit_idx, var_nm, target, reduction, body_ops in candidates:
        if reduction and not reductions:
            continue
        exit_pc = ops[fi][3]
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
