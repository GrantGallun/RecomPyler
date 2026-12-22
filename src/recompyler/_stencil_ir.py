"""Shared same-index data flow for Tier-0 loop interchange and SIMD.

Keep the stitcher's compact rows. Only build a value graph for a candidate
element update. Never infer purity or independence for an unknown operation.
"""
from . import _stencil_compile as st


_FP = {st.ST_FADD: "add", st.ST_FSUB: "subtract",
       st.ST_FMUL: "multiply", st.ST_FDIV: "divide"}


def element_graph(rows, arrays, scalars, index, target, result, fixed):
    """Prove one straight-line element expression before its terminal store.

    Inputs use their canonical byte offsets. ~j identifies operation j.
    Copies share a value, overwrites create a new one. Keep operation order,
    even for unused arithmetic that could force a Python restart.
    """
    values = scalars.copy()
    loads = {}
    operations = []
    dependent = {target}
    for op, a, b, dst, _, _ in rows:
        if dst in fixed or dst == index:
            return None
        if op == st.ST_ARR_LOAD:
            if a not in arrays or b != index:
                return None
            loads[a] = None
            values[dst] = a
        elif op == st.ST_MOV:
            if a not in values:
                return None
            values[dst] = values[a]
        elif op in _FP:
            if a not in values or b not in values:
                return None
            left, right = values[a], values[b]
            depends = left in dependent or right in dependent
            node = ~len(operations)
            if depends:
                dependent.add(node)
            operations.append((op, left, right, depends))
            values[dst] = node
        else:
            return None
    if result not in values:
        return None
    return tuple(loads), operations, values[result]


def vector_plan(spec):
    """Lower one zero-based, full-length range to the array SIMD ABI."""
    if spec is None:
        return None
    args, _, code, flags, _, extra = spec
    if (len(args) != 3 or flags != (st.ST_GUARD_RANGE | st.ST_GUARD_LEN)
            or any(extra[i] for i in (0, 1, 2, 3, 5, 6, 7)) or len(code) < 8
            or tuple(row[0] for row in code[-4:]) !=
            (st.ST_ARR_STORE, st.ST_POLL_BREAKER, st.ST_JMP, st.ST_RET_NONE)):
        return None
    kinds = (st.ST_ARG_F64_SEQ_RW, st.ST_ARG_F64, st.ST_ARG_F64_SEQ_RO)
    by_kind = {kind: (pos, slot * 8) for pos, kind, slot in args}
    if not all(kind in by_kind for kind in kinds):
        return None
    order = tuple(by_kind[k][0] for k in kinds)
    target, scalar, source = (by_kind[k][1] for k in kinds)
    arrays = {target, source}
    lengths = {target + 8, source + 8}
    zeros = set()
    fixed = arrays | lengths | {scalar}
    for pc, (op, a, b, dst, imm, end) in enumerate(code):
        if dst in fixed:
            return None
        fixed.add(dst)
        if op == st.ST_RANGE_NEXT:
            break
        if (op == st.ST_CONST_I64 and imm == 0) or (op == st.ST_MOV and a in zeros):
            zeros.add(dst)
        elif op == st.ST_MOV and a in lengths:
            lengths.add(dst)
        else:
            return None
    else:
        return None
    if a not in zeros or b not in lengths or end != len(code) - 1 or code[-2][5] != pc:
        return None
    _, base, index, result, _, _ = code[-4]
    if base != target:
        return None
    start = pc + 1
    if index != dst:
        bind = code[start]
        if bind[0] != st.ST_MOV or bind[1] != dst or bind[3] != index or index in fixed:
            return None
        start += 1
    graph = element_graph(code[start:-4], arrays, {scalar: scalar}, index, target, result, fixed)
    if graph is None:
        return None
    _, operations, root = graph
    if not 1 <= len(operations) <= 32 or root != -len(operations):
        return None
    slots = {target: 0, scalar: 1, source: 2}
    schedule = []
    for j, (op, left, right, _) in enumerate(operations):
        out = 0 if ~j == root else 3 + j
        schedule.append((_FP[op], (slots[left], slots[right]), out))
        slots[~j] = out
    return tuple(schedule), order
