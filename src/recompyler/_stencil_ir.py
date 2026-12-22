"""Shared same-index data flow for Tier-0 loop interchange and SIMD.

Keep the stitcher's compact rows. Only build a value graph for a candidate
element update. Never infer purity or independence for an unknown operation.
"""
from . import _stencil_compile as st
from ._element_graph import FloatGraph


_FP = {st.ST_FADD: "add", st.ST_FSUB: "subtract",
       st.ST_FMUL: "multiply", st.ST_FDIV: "divide"}
_UNARY = {st.ST_FNEG: "negative", st.ST_FABS: "absolute", st.ST_FSQRT: "sqrt"}


def element_graph(rows, arrays, scalars, index, target, result, fixed):
    """Prove one straight-line element expression before its terminal store.

    Inputs use their canonical byte offsets. ~j identifies operation j.
    Copies share a value, overwrites create a new one. Keep operation order,
    even for unused arithmetic that could force a Python restart.
    """
    values = scalars.copy()
    loads = {}
    graph = FloatGraph(carried=(target,), uniform=scalars.values())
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
            values[dst] = graph.emit(_FP[op], (values[a], values[b]))
        elif op in _UNARY:
            if a not in values:
                return None
            values[dst] = graph.emit(_UNARY[op], (values[a],))
        else:
            return None
    if result not in values:
        return None
    return tuple(loads), graph, values[result]


def vector_plan(spec):
    """Bind one writable array, any read arrays and uniform float64 inputs.

    Argument positions are nonnegative. A negative binding ~s names a
    ST_CONST_F64 in stencil slot s. The native verifier reads its bits
    directly from that instruction, including the sign of zero.
    """
    if spec is None:
        return None
    args, _, code, flags, _, extra = spec
    if ((flags & ~st.ST_GUARD_ABS) != (st.ST_GUARD_RANGE | st.ST_GUARD_LEN)
            or any(extra[i] for i in (1, 2, 3, 5, 7)) or len(code) < 7
            or tuple(row[0] for row in code[-4:]) !=
            (st.ST_ARR_STORE, st.ST_POLL_BREAKER, st.ST_JMP, st.ST_RET_NONE)):
        return None
    outputs, sources, params = {}, {}, {}
    classes = {st.ST_ARG_F64_SEQ_RW: outputs, st.ST_ARG_F64_SEQ_RO: sources, st.ST_ARG_F64: params}
    for pos, kind, slot in args:
        if kind not in classes:
            return None
        classes[kind][slot * 8] = pos
    if len(outputs) != 1:
        return None
    target = next(iter(outputs))
    arrays = outputs.keys() | sources.keys()
    lengths = {slot + 8 for slot in arrays}
    zeros = set()
    fixed = arrays | lengths | params.keys()
    scalars = {slot: slot for slot in params}
    literals = {}
    for pc, (op, a, b, dst, imm, end) in enumerate(code):
        if dst in fixed:
            return None
        fixed.add(dst)
        if op == st.ST_RANGE_NEXT:
            break
        if (op == st.ST_CONST_I64 and imm == 0) or (op == st.ST_MOV and a in zeros):
            zeros.add(dst)
        elif op == st.ST_CONST_F64:
            literals[dst] = ~(dst // 8)
            scalars[dst] = dst
        elif op == st.ST_MOV and a in lengths:
            lengths.add(dst)
        elif op == st.ST_MOV and a in scalars:
            scalars[dst] = scalars[a]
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
    parsed = element_graph(code[start:-4], arrays, scalars, index, target, result, fixed)
    if parsed is None:
        return None
    _, graph, root = parsed
    n = len(graph.nodes)
    bindings = {**outputs, **params, **sources, **literals}
    if (not 1 <= n <= 32 or root != -n or len(bindings) + n - 1 > 64
            or any(node < 0 for node in graph.uniform)):
        return None
    slots = {value: i for i, value in enumerate(bindings)}
    schedule, _ = graph.schedule(slots, target, len(slots), recycle=False)
    return schedule, tuple(bindings.values())
