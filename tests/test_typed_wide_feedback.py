"""Integer width is a representation hint, independent of Python type specialization."""
import dis

import pytest

from recompyler.ir import typed

pytestmark = pytest.mark.skipif(not typed._on_fork(), reason="requires native frame fork")


def observed(fn, *wide):
    code = fn.__code__
    fb = {op.offset: op.opname for op in dis.get_instructions(fn, adaptive=True)}
    for name in wide:
        fb[~code.co_varnames.index(name)] = 'WIDE_INT'
    return {id(code): fb}


def test_exact_integer_samples_do_not_observe_user_objects():
    from recompyler.ir import _fork_entry_native as adapter

    class Pretend(int):
        def bit_length(self):
            raise AssertionError('unwanted callback')

    def check(value):
        unused = 1
        del unused
        return adapter.wide_locals(check.__code__)

    for value in (0, 1, True, (1 << 60) - 1, 1 - (1 << 60), Pretend(1 << 100), None):
        assert check(value) is None
    for value in (1 << 60, -(1 << 60), 1 << 500):
        assert check(value) == 1
    assert adapter.wide_locals(check.__code__) is None


def test_width_changes_training_identity_and_keeps_counter_unboxed():
    from recompyler.ir.typed_cache import _TrainingProfiles

    def total(rows, delta):
        result = 0
        count = 0
        for item in rows:
            result += item + delta
            count += 1
        return result, count

    rows = [1, 2, 3] * 20
    for _ in range(100):
        total(rows, 9)
    narrow = observed(total)
    wide = observed(total, 'result')
    code = total.__code__
    assert _TrainingProfiles(narrow).describe(total, code) != _TrainingProfiles(wide).describe(total, code)
    assert not typed.Plan(total, feedback=narrow).bigint_slots
    plan = typed.Plan(total, feedback=wide)
    slots = {code.co_varnames[s] for s in plan.bigint_slots}
    assert slots == {'result', 'item', 'delta'}
    assert plan.locals[code.co_varnames.index('count')] == typed.I64


@pytest.mark.parametrize('op', ['+', '-', '*'])
def test_wide_operations_and_reflected_misses(op):
    from recompyler.ir._fork_entry_native import runtime_stats

    scope = {}
    exec(f"def combine(x, y): return (x {op} y) + x", scope)
    combine = scope['combine']
    left, right = -(1 << 140), (1 << 95) + 17
    for _ in range(80):
        expected = combine(left, right)
    narrow = combine(6, 3)
    events = []

    class Other(int):
        def reflected(self, value):
            events.append(value)
            return 47

        __radd__ = __rsub__ = __rmul__ = reflected

    before = runtime_stats()
    entries = typed.compile_typed(combine, _feedback=observed(combine, 'x', 'y'))
    try:
        assert any(event == 1 for event, _, _ in entries)
        assert combine(left, right) == expected
        assert combine(6, 3) == narrow
        assert runtime_stats()['completions'] == before['completions'] + 2
        assert combine(left, Other(2)) == 47 + left
        assert events == [left]
    finally:
        typed._HANDLES.pop(combine).close()


@pytest.mark.parametrize('op', ['//', '%', '//=', '%='])
def test_wide_division_resumes_at_original_operator(op):
    from recompyler.ir._fork_entry_native import runtime_stats

    scope = {}
    body = f'x {op} y; return x' if op.endswith('=') else f'return x {op} y'
    exec(f'def calculate(x, y): {body}', scope)
    calculate = scope['calculate']
    x = (1 << 175) + 3
    limit = 1 << 30
    cases = [(a, d) for a in (x, -x, 7, -7, 0)
             for d in (1, -1, 17, -17, limit - 1, 1 - limit)]
    misses = [(x, d) for d in (limit, -limit, True, 2.5, 1 << 107)]
    misses.append((1 << 15200, 1 << 9100))
    expected = [calculate(*pair) for pair in cases]
    other = [calculate(*pair) for pair in misses]
    with pytest.raises(ZeroDivisionError) as original:
        calculate(x, 0)
    events = []

    class Other(int):
        def reflected(self, value):
            events.append(value)
            return 47

        __rfloordiv__ = __rmod__ = reflected

    typed.compile_typed(calculate, _feedback=observed(calculate, 'x'))
    try:
        before = runtime_stats()
        assert [calculate(*pair) for pair in cases] == expected
        assert runtime_stats()['completions'] == before['completions'] + len(cases)
        assert [calculate(*pair) for pair in misses] == other
        assert calculate(x, Other(3)) == 47
        assert events == [x]
        with pytest.raises(ZeroDivisionError) as resumed:
            calculate(x, 0)
        assert resumed.value.args == original.value.args
        assert runtime_stats()['deopts'] == before['deopts'] + len(misses) + 2
    finally:
        typed._HANDLES.pop(calculate).close()


@pytest.mark.parametrize('op', ['//', '%'])
def test_wide_division_checks_unboxed_divisors(op):
    from recompyler.ir._fork_entry_native import runtime_stats

    x = -(1 << 180) + 13
    for d in (0, (1 << 30) - 1, 1 - (1 << 30), 1 << 30, -(1 << 30)):
        scope = {}
        exec(f'def calculate(x): return x {op} ({d})', scope)
        calculate = scope['calculate']
        if d:
            expected = calculate(x)
        typed.compile_typed(calculate, _feedback=observed(calculate, 'x'))
        try:
            before = runtime_stats()
            if d:
                assert calculate(x) == expected
            else:
                with pytest.raises(ZeroDivisionError):
                    calculate(x)
            event = 'completions' if 0 < abs(d) < 1 << 30 else 'deopts'
            assert runtime_stats()[event] == before[event] + 1
        finally:
            typed._HANDLES.pop(calculate).close()


def test_unrelated_wide_local_does_not_widen_bounded_power_reduction():
    def reduce_cubes(x, stop):
        total = 0
        for i in range(stop):
            total += i ** 3 % 47
        return total, x

    for _ in range(50):
        reduce_cubes(1 << 91, 30)
    plan = typed.Plan(reduce_cubes, feedback=observed(reduce_cubes, 'x'))
    assert plan.locals[reduce_cubes.__code__.co_varnames.index('total')] == typed.I64


def test_multiplication_by_one_preserves_result_identity():
    from recompyler.ir._fork_entry_native import runtime_stats

    def multiply(x):
        return 1 * x

    x = 10**80 + 3
    for _ in range(80):
        expected = multiply(x)
    before = runtime_stats()
    typed.compile_typed(multiply, _feedback=observed(multiply, 'x'))
    try:
        answer = multiply(x)
        assert answer == expected
        assert (answer is x) == (expected is x)
        assert runtime_stats()['completions'] == before['completions'] + 1
    finally:
        typed._HANDLES.pop(multiply).close()


@pytest.mark.parametrize("include_loop", [False, True])
def test_trained_width_requires_a_real_loop_entry(tmp_path, include_loop):
    from recompyler.ir._fork_entry_native import runtime_stats

    def total(items, record):
        result = len(items)
        for value in items:
            record[0] += 1
            result += value
        return result

    data = list(range(30)) + [1 << 125] + list(range(20))
    for _ in range(80):
        expected = total(data, [0])
    jumps = {(4, op.offset) for op in dis.get_instructions(total) if op.opname == 'JUMP_BACKWARD'}
    assert len(jumps) == 1
    selected = {(1, None)}
    if include_loop:
        selected.update(jumps)
    profile = observed(total, 'result')
    code = total.__code__
    # Only a recoverable start in an offline object delegates the budget
    # to warm dispatch. Loop bodies and explicit compilation remain guarded.
    objects = typed.compile_typed(total, install=False, cache=tmp_path / "objects",
                                  _objects_only=True, _observed={id(code): selected},
                                  _feedback=profile)
    assert {(event, pc) for event, pc, _ in objects} == selected
    for event, _, lowered in objects:
        assert ('entry_budget' in lowered.module.globals) == (event != 1 or not include_loop)
    entries = typed.compile_typed(total, cache=tmp_path, _observed={id(code): selected},
                                  _feedback=profile)
    try:
        assert {(e, pc) for e, pc, _ in entries} == selected
        assert all('entry_budget' in lowered.module.globals for _, _, lowered in entries)
        assert 'WIDE_INT' in profile[id(code)].values()
        small = [1, 2, 3]
        before = runtime_stats()
        assert total(small, [0]) == 9
        assert runtime_stats()['deopts'] == before['deopts']
        record = [0]
        assert total(data, record) == expected
        assert record == [len(data)]
        after = runtime_stats()
        assert after['deopts'] - before['deopts'] == int(include_loop)
        assert after['completions'] - before['completions'] == 2
    finally:
        typed._HANDLES.pop(total).close()


def test_width_does_not_spread_from_product_to_range_copies():
    def weighted(xs):
        total = 0
        count = 0
        for i in range(len(xs)):
            j = i
            total += xs[j] * j
            count += i
        return total, count

    for _ in range(40):
        weighted([1 << 55] * 50)
    code = weighted.__code__
    plan = typed.Plan(weighted, feedback=observed(weighted, 'total'))
    assert {code.co_varnames[s] for s in plan.bigint_slots} == {'total'}
    for name in ('i', 'j', 'count'):
        assert plan.locals[code.co_varnames.index(name)] == typed.I64
    # Do not discard a direct observation even for a range-derived slot.
    explicit = typed.Plan(weighted, feedback=observed(weighted, 'total', 'j'))
    assert code.co_varnames.index('j') in explicit.bigint_slots


@pytest.mark.parametrize('sequence', [list, tuple])
@pytest.mark.parametrize('divisor', ['ys[i]', '97', '-64', '256'])
def test_indexed_remainder_recovers_in_loop(sequence, divisor):
    from recompyler.ir._fork_entry_native import runtime_stats

    scope = {}
    exec(f"""def total(xs, ys):
    n = 0
    for i in range(len(xs)):
        n += xs[i] % {divisor}
    return n
""", scope)
    total = scope['total']
    small = sequence(range(1, 87))
    xs = sequence(0 if i == 12 else ((i << (60 + i)) + 11) * (-1 if i % 2 else 1) for i in small)
    ys = [(-1 if i % 3 else 1) * (i + 3) for i in small]
    for _ in range(60):
        expected = total(xs, ys)
    narrow = total(small, ys)
    profile = observed(total)
    assert len(typed.Plan(total, feedback=profile).remainder_reads) == 1
    entries = typed.compile_typed(total, _feedback=profile)
    try:
        assert {event for event, _, _ in entries} == {1, 4}
        before = runtime_stats()
        assert total(small, ys) == narrow
        assert runtime_stats()['deopts'] == before['deopts']
        assert total(xs, ys) == expected
        # Keep the checked start. Resume after the first iteration and
        # complete the other 85 iterations in a single native entry.
        after = runtime_stats()
        assert after['deopts'] - before['deopts'] == 1
        assert after['completions'] - before['completions'] == 2
    finally:
        typed._HANDLES.pop(total).close()


def test_indexed_remainder_preserves_operands_and_fallback():
    from recompyler.ir._fork_entry_native import runtime_stats

    def total(xs, ys):
        n = 0
        for i in range(len(xs)):
            n += xs[i] % ys[i]
        return n

    events = []

    class Override(int):
        def __mod__(self, other):
            events.append(('left', other))
            return -41

        def __rmod__(self, other):
            events.append(('right', other))
            raise LookupError('reflected')

    def call(a, b):
        xs = [-(i << 120) + 5 for i in range(1, 80)]
        ys = list(range(4, 83))
        xs[21], ys[21] = a, b
        events.clear()
        try:
            result = total(xs, ys)
        except Exception as exc:
            result = type(exc), exc.args
        return result, events.copy()

    x = (1 << 225) - 1
    bound = 1 << 30
    fast = [(x, 1), (-x, -1), (x, bound - 1), (-x, 1 - bound),
            (1 << 60, -17), (-(1 << 60), 17), (13, bound + 1)]
    misses = [(x, 0), (x, bound), (x, -bound), (x, None), (x, True), (x, 3.5),
              (Override(1), 9), (x, Override(3)), (1 << 16600, 1 << 9470)]
    for _ in range(80):
        call(x, 7)
    expected = [call(a, b) for a, b in fast + misses]
    loops = {(4, op.offset) for op in dis.get_instructions(total) if op.opname == 'JUMP_BACKWARD'}
    profile = observed(total)
    for i, (a, b) in enumerate(fast + misses):
        # A float remainder changes the running sum and can retire the
        # loop during the rest of the call. Isolate each miss budget.
        entries = typed.compile_typed(total, _observed={id(total.__code__): loops},
                                      _feedback=profile)
        try:
            assert {event for event, _, _ in entries} == {4}
            before = runtime_stats()
            assert call(a, b) == expected[i]
            assert (runtime_stats()['deopts'] > before['deopts']) == (i >= len(fast))
        finally:
            typed._HANDLES.pop(total).close()


def test_indexed_remainder_borrow_does_not_span_calls_or_temporary_owners():
    def interrupted(xs, divisor):
        total = 0
        for i in range(len(xs)):
            total += xs[i] % divisor(i)
        return total

    def temporary(xs, ys):
        total = 0
        for i in range(len(xs)):
            total += xs[:][i] % ys[i]
        return total

    def divisor(i):
        return i + 2

    for _ in range(60):
        interrupted([10**35] * 20, divisor)
        temporary([10**35] * 20, list(range(3, 23)))
    for func in (interrupted, temporary):
        assert not typed.Plan(func, feedback=observed(func)).remainder_reads
