"""Interchange independent dense FP updates in restartable slot programs.

The caller must enforce disjoint writable arguments, hold the GIL and commit
writes through shadows. No partial resume map may observe reordered slots.
"""
from . import _stencil_compile as st
from ._stencil_ir import element_graph


def interchange_ranges(body, arg_specs, const_inits, budget, next_slot):
    """Replace a proven nest in place. Return the number of new slots or zero."""
    # Require two zero-based ranges, one terminal store, and no other code.
    mov, loop, poll, jump = st.ST_MOV, st.ST_RANGE_NEXT, st.ST_POLL_BREAKER, st.ST_JMP
    if (len(body) < 6 or [row[0] for row in body[-6:]] !=
            [st.ST_ARR_STORE, poll, jump, poll, jump, st.ST_RET_NONE]):
        return 0
    outer, inner = body[-2][5], body[-4][5]
    if not 0 <= outer < inner < len(body) - 6:
        return 0

    ints, zeros, lengths, arrays, outputs = set(), set(), set(), set(), set()
    floats = set()
    for _, kind, slot in arg_specs:
        offset = slot * 8
        if kind == st.ST_ARG_I64:
            ints.add(offset)
        elif kind == st.ST_ARG_F64:
            floats.add(offset)
        elif kind in (st.ST_ARG_F64_SEQ_RO, st.ST_ARG_F64_SEQ_RW):
            arrays.add(offset)
            lengths.add(offset + 8)
            if kind == st.ST_ARG_F64_SEQ_RW:
                outputs.add(offset)
        else:
            return 0
    for kind, slot, bits in const_inits:
        if kind == st.ST_CONST_F64:
            floats.add(slot * 8)
        elif kind == st.ST_CONST_I64:
            ints.add(slot * 8)
            if bits == 0:
                zeros.add(slot * 8)
        else:
            return 0

    # Follow copies (including helper arguments and cached lengths) back to
    # their original inputs. Each range must initialize its own cursor and
    # bound in fresh slots, so the slow path can safely reuse the slots.
    origin = {s: s for s in ints | floats | lengths}
    for start, pc, exit_pc, limits in ((0, outer, len(body) - 1, ints),
                                      (outer + 1, inner, len(body) - 3, lengths)):
        initialized = set()
        for op, src, _, dst, _, _ in body[start:pc]:
            if op != mov or src not in origin or dst in origin or dst in arrays:
                return 0
            origin[dst] = origin[src]
            initialized.add(dst)
        op, counter, bound, item, _, end = body[pc]
        if (op != loop or end != exit_pc or counter == bound
                or counter not in initialized or bound not in initialized
                or origin[counter] not in zeros or origin[bound] not in limits
                or item in origin or item in arrays):
            return 0
        # RANGE_NEXT advances the counter. Neither it nor its yielded index
        # may subsequently serve as a constant or a stable range bound.
        origin[counter] = counter
        origin[item] = item

    step, threshold, step_index = body[outer][1:4]
    cursor, stop, element = body[inner][1:4]
    zero, count, length = next(iter(zeros)), origin[threshold], origin[stop]
    _, target, index, result, _, _ = body[-6]
    if outputs != {target}:
        return 0
    start = inner + 1
    while index not in origin and start < len(body) - 6:
        op, src, _, dst, _, _ = body[start]
        if op != mov or origin.get(src) != element or dst in origin or dst in arrays:
            return 0
        origin[dst] = element
        start += 1
    if origin.get(index) != element:
        return 0

    scalars = {slot: src for slot, src in origin.items() if src in floats}
    graph = element_graph(body[start:-6], arrays, scalars, index, target, result,
                          arrays | origin.keys())
    if graph is None:
        return 0
    loads, values, root = graph
    if target not in loads or root >= 0 or root not in values.carried:
        return 0

    # Independent expressions move before the step loop, dependent ones
    # retain their exact FP operand order, evaluation count and rounding.
    used = len(loads) + len(values.nodes)
    if next_slot + used > st.STENCIL_MAX_SLOTS:
        return 0
    slots = {base: (next_slot + j) * 8 for j, base in enumerate(loads)}
    slots.update(scalars)
    once, repeat = values.phases()
    rows = []
    binary = {"add": st.ST_FADD, "subtract": st.ST_FSUB, "multiply": st.ST_FMUL}
    unary = {"negative": st.ST_FNEG, "absolute": st.ST_FABS}
    for j, (name, operands) in enumerate(values.nodes):
        if name in binary:
            op, right = binary[name], slots[operands[1]]
        elif name in unary:
            op, right = unary[name], 0
        else:
            return 0
        dest = slots[~j] = (next_slot + len(loads) + j) * 8
        rows.append([op, slots[operands[0]], right, dest, 0, -1])

    # The old counters and induction variables are dead on return. The
    # predicate requires at least as many outer breaker polls as before.
    # Empty ranges and short runs keep the untouched original loop nest.
    fast = [
        [st.ST_CONST_I64, 0, 0, threshold, 16, -1],
        [st.ST_BR_ILT, count, threshold, 0, 0, -1],
        [st.ST_BR_ILT, length, count, 0, 0, -1],
    ]
    # If any accessed array is short, preserve the first failing iteration
    # of the original nest and its regular transactional decline.
    fast.extend([st.ST_BR_ILT, base + 8, length, 0, 0, -1]
                for base in loads if base + 8 != length)
    fast.append([mov, zero, 0, cursor, 0, -1])
    outer = len(fast)
    fast.append([loop, cursor, length, element, 0, -1])
    fast.extend([st.ST_ARR_LOAD, base, element, slots[base], 0, -1] for base in loads)
    fast.extend(rows[j] for j in once)
    fast.append([mov, zero, 0, step, 0, -1])
    inner = len(fast)
    fast.append([loop, step, count, step_index, 0, -1])
    fast.extend(rows[j] for j in repeat)
    fast.extend([[mov, slots[root], 0, slots[target], 0, -1],
                 [poll, 0, 0, 0, 0, -1], [jump, 0, 0, 0, 0, inner]])
    fast[inner][5] = len(fast)
    fast.extend([[st.ST_ARR_STORE, target, element, slots[target], 0, -1],
                 [poll, 0, 0, 0, 0, -1], [jump, 0, 0, 0, 0, outer]])
    fast[outer][5] = len(fast)
    fast.append([st.ST_RET_NONE, 0, 0, 0, 0, -1])
    if len(fast) + len(body) > budget:
        return 0
    for row in fast[1:outer - 1]:
        row[5] = len(fast)
    for row in body:
        if row[5] >= 0:
            row[5] += len(fast)
    body[:0] = fast
    return used
