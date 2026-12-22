"""Shared dependency and data flow invariants, independent of the native ABI."""
from recompyler import _stencil_compile as st
from recompyler._stencil_graph import reads
from recompyler._stencil_ir import element_graph, vector_plan


def row(op, a, b, d):
    return op, a, b, d, 0, -1


def test_effect_boundaries_and_implicit_dependencies():
    assert reads(row(st.ST_ARR_LOAD, 8, 24, 32)) == (8, 16, 24)
    assert reads(row(st.ST_MOV, 0, 0, 8)) == (0,)
    assert reads(row(st.ST_FADD, 0, 8, 16)) == (0, 8)
    for op in (st.ST_ARR_STORE, st.ST_FIELD_STORE, st.ST_CALL_HELPER, st.ST_JMP, -1):
        assert reads(row(op, 8, 24, 32)) is None


def test_loop_versions_distinguish_scratch_reuse_from_backedges():
    from recompyler._element_graph import LoopGraph

    ops = [("sin", (1,), 2), ("mul", (2, 3), 4),
           ("mul", (0, 3), 2), ("add", (2, 4), 0)]
    graph, exits = LoopGraph.from_slots(ops)
    assert exits == {0: ~3, 2: ~2, 4: ~1}
    assert graph.phases() == ([0, 1], [2, 3])
    assert graph.nodes[-1][1] == (~2, ~1)
    # A byte-offset stencil cannot move the first write of a reused slot.
    fixed, _ = LoopGraph.from_slots(ops, preserve_slots=True)
    assert fixed.phases() == ([], [0, 1, 2, 3])


def test_phase_split_preserves_an_input_overwritten_by_an_invariant():
    from recompyler._array_program import Program, split_steps

    # The first step uses old x, while all subsequent steps use sin(z).
    program = Program(("y", "x"), (), (), (("add", (0, 1), 0), ("sin", (2,), 1)), 0)
    assert split_steps(program) is None


def test_plain_stencil_hoists_only_stable_dependencies():
    code = [row(st.ST_RANGE_NEXT, 0, 8, 16)[:-1] + (7,),
            row(st.ST_FMUL, 24, 32, 40), row(st.ST_FADD, 40, 32, 48),
            row(st.ST_FADD, 56, 48, 56), row(st.ST_MOV, 16, 0, 64),
            row(st.ST_POLL_BREAKER, 0, 0, 0), row(st.ST_JMP, 0, 0, 0)[:-1] + (0,),
            row(st.ST_RET_NONE, 0, 0, 0)]
    body = [list(r) for r in code]
    st._hoist_range_invariants(body, 1)
    assert [r[0] for r in body[:4]] == [st.ST_BR_IGE, st.ST_FMUL, st.ST_FADD, st.ST_RANGE_NEXT]
    assert body[0][-1] == body[3][-1] == 8
    assert body[7][-1] == 3
    assert body[4:6] == [list(r) for r in code[3:5]]


def test_pure_planning_skips_unloaded_fork_on_stock_python(monkeypatch):
    import sys
    monkeypatch.delitem(sys.modules, "_recompyler_fork", raising=False)
    monkeypatch.setattr(sys, "builtin_module_names", ())
    assert st._native_planner_adapter() is None
    assert not st._supports_reordering()


def graph(rows):
    return element_graph(rows, {0, 16}, {32: 32, 40: 32}, 48, 16, 56, set(range(0, 56, 8)))


def test_overwrites_keep_the_original_value_and_operand_order():
    rows = [row(st.ST_ARR_LOAD, 0, 48, 56), row(st.ST_FMUL, 40, 56, 56),
            row(st.ST_MOV, 56, 0, 64), row(st.ST_ARR_LOAD, 16, 48, 56),
            row(st.ST_FSUB, 56, 64, 56)]
    loads, values, root = graph(rows)
    assert loads == (0, 16) and root == ~1
    assert values.nodes == [("multiply", (32, 0)), ("subtract", (16, ~0))]
    assert values.carried == {16, ~1}
    assert values.uniform == {32}
    for bad in (row(st.ST_MOV, 80, 0, 56), row(st.ST_MOV, 32, 0, 48),
                row(st.ST_ARR_STORE, 16, 48, 56), row(st.ST_ARR_LOAD, 0, 32, 56),
                row(st.ST_ARR_LOAD, 24, 48, 56), row(st.ST_IADD, 32, 32, 56)):
        assert graph(rows + [bad]) is None


def test_vector_order_and_unproven_loops():
    def update(y, factor, x):
        for i in range(len(y)):
            y[i] = (y[i] - x[i]) * factor

    def shifted(y, factor, x):
        for i in range(len(y)):
            y[i] = (y[i] - x[i - 1]) * factor

    kinds = (st.ST_ARG_F64_SEQ_RW, st.ST_ARG_F64, st.ST_ARG_F64_SEQ_RO)
    spec = st.compile_stencil(update, arg_kinds=kinds)
    assert vector_plan(spec) == ((("subtract", (0, 2), 3), ("multiply", (3, 1), 0)), (0, 1, 2))
    assert vector_plan(st.compile_stencil(shifted, arg_kinds=kinds)) is None
    assert vector_plan((*spec[:3], 0, *spec[4:])) is None
    assert vector_plan(None) is None


def test_shared_graph_never_recycles_a_value_with_future_reads():
    from recompyler._element_graph import FloatGraph

    values = FloatGraph(carried=(0,), uniform=(1, 2))
    factor = values.emit("multiply", (1, 2))
    scaled = values.emit("multiply", (factor, 0))
    squared = values.emit("multiply", (scaled, scaled))
    result = values.emit("add", (squared, scaled))
    assert values.uniform == {1, 2, factor}
    assert values.carried == {0, scaled, squared, result}
    assert values.last_read[scaled] == 3
    steps, scratch = values.schedule({0: 0, 1: 1, 2: 2}, 0, 3, recycle=True)
    assert scratch == 1
    assert steps == (("multiply", (1, 2), 3), ("multiply", (3, 0), 0),
                     ("multiply", (0, 0), 3), ("add", (3, 0), 0))
