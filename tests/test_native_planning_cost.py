"""Checks for shared syntax facts and deterministic virtual slot assignment."""
import ast
import builtins
import subprocess
import sys
from random import Random
from types import SimpleNamespace

import pytest

from recompyler import _native_graphs as graph
from recompyler import _native_nested as nested
from recompyler import _native_records as records
from recompyler import _native_tree as syntax
from recompyler import _stencil_ops as st
from test_native_nested import BASE, pipeline
from test_native_run import launch, plan
from test_native_graphs import check


def test_walk_reads_edits_after_yield_and_preserves_order():
    tree = ast.parse('a = 3\nclass Bar: pass')
    it = syntax.walk(tree)
    assert next(it) is tree
    # Mutations after yielding the parent must be visited in field order.
    tree.body.extend([tree.body[0], ast.parse('f(z, a=4)').body[0]])
    assert list(it) == list(ast.walk(tree))[1:]


def test_single_inventory_across_nested_retry(monkeypatch):
    source = pipeline(BASE, 'print(pipeline(17, Counter(5)))', 13)
    tree = ast.parse(source)
    before = ast.dump(tree)
    visits = []
    walk = records.walk

    def traced(node):
        visits.append(node)
        return walk(node)

    monkeypatch.setattr(records, 'walk', traced)
    first = graph.Program()
    with pytest.raises(syntax.Decline):
        first.build(tree)
    assert first.words >= st.STENCIL_MAX_SLOTS
    visits.clear()
    assert graph.lower(tree, allow_records=True) is not None
    assert visits == [tree]
    assert ast.dump(tree) == before
    tree.body.insert(0, ast.parse('int = 3').body[0])
    assert graph.lower(tree) is None
    assert visits == [tree, tree]


def test_graph_fallback_does_not_reuse_mutable_layout(monkeypatch):
    source = '''class Pair:
    def __init__(self, n):
        self.value = n
def run(n):
    data = [0]*3
    item = Pair(n)
    return item.value
print(run(5))
'''
    tree = ast.parse(source)
    original = records.lower(tree)
    assert original
    seen = []
    build = records.Program.build

    def tracking(self, tree):
        seen.append(self.syntax)
        if isinstance(self, graph.Program):
            self.layout(tree)
            self.offsets.clear()
            self.mutable_names.add('data')
            self.kinds['value'] = object()
            raise syntax.Decline
        return build(self, tree)

    monkeypatch.setattr(records.Program, 'build', tracking)
    assert graph.lower(tree, allow_records=True) == original
    assert len(seen) == 2 and seen[0] is seen[1]


@pytest.mark.parametrize('binding', [
    'int = 7', 'class int: pass', 'def int(a): return a', 'def f(int): return int',
])
def test_int_binding_and_ordered_facts(binding):
    source = binding + """
def foo(t):
    global x, y
    t.a = 1
    t.b = []
    t.b.remove(x)
    t.a = t.b.pop()
    return t.a
"""
    tree = ast.parse(source)
    facts = records.RecordSyntax(tree)
    assert facts.shadows_int and facts.removals and facts.globals == {'x', 'y'}
    assert facts.fields == {'a', 'b'}
    assert facts.calls == [n.func for n in ast.walk(tree) if isinstance(n, ast.Call)]
    assert [v for k, v in facts.assignments] == [n.value for n in ast.walk(tree) if isinstance(n, ast.Assign)
                                                 and isinstance(n.targets[0], ast.Attribute)]


def test_budget_includes_repeated_nodes():
    node = ast.Pass()
    tree = ast.Module(body=[node] * 8191, type_ignores=[])
    records.RecordSyntax(tree)
    tree.body.append(node)
    with pytest.raises(syntax.Decline):
        records.RecordSyntax(tree)


def storage(size):
    p = SimpleNamespace(fuel=0, buffers=[], constants={}, tags=[], globals={},
                        rows=[], edges={}, words=size, pinned={size // 2})
    result = nested.Storage(p)
    result.analyze = lambda body: None
    return result


def reference(fixed, conflicts, preferred):
    colors = {slot: i for i, slot in enumerate(sorted(fixed))}
    for slot in sorted(conflicts, key=lambda i: -len(conflicts[i])):
        if slot in colors:
            continue
        used = {colors[k] for k in conflicts[slot] if k in colors}
        possible = [colors[k] for k in sorted(preferred[slot])
                    if k in colors and colors[k] >= len(fixed) and colors[k] not in used]
        index = len(fixed)
        while index in used:
            index += 1
        colors[slot] = possible[0] if possible else index
    return colors


@pytest.mark.parametrize('size', [4, 17, 31, 63, 128, 259, 512])
def test_conflict_intersections_match_reference(size):
    rng = Random(1700 + size)
    layout = storage(size)
    conflicts = {i: set() for i in range(size)}
    preferred = {i: set() for i in range(size)}
    for _ in range(3 * size):
        writes = set(rng.choices(range(size), k=rng.randrange(5)))
        live = set(rng.choices(range(size), k=rng.randrange(8)))
        layout.conflict(sum(1 << i for i in writes), sum(1 << i for i in live))
        for i in writes:
            conflicts[i].update(live)
        for i in live:
            conflicts[i].update(writes)
        x, y = rng.randrange(size), rng.randrange(size)
        preferred[x].add(y)
        layout.preferred[x] |= 1 << y
    assert layout.conflicts == [sum(1 << i for i in edges) for edges in conflicts.values()]
    assert layout.assign() == reference(layout.fixed, conflicts, preferred)


def test_no_color_available():
    size = st.STENCIL_MAX_SLOTS + 1
    layout = storage(size)
    layout.conflict((1 << size) - 1, (1 << size) - 1)
    with pytest.raises(syntax.Decline):
        layout.assign()


@pytest.mark.parametrize('seed,depth', [(11, 12), (-27, 13), (97, 14)])
def test_different_live_continuations(launch, seed, depth):
    source = pipeline(BASE, f"""
def run(n):
    a = Counter(13)
    b = Reverse(21)
    total = 0
    for j in range(17):
        a0 = a.n
        b0 = b.n
        x = pipeline(j + n, a)
        y = pipeline(j - n, b)
        total += x + y + a0 * b0
    return total
print(run({seed}))
""", depth)
    if depth < 14:
        check(launch, source)
    else:
        # This larger call chain exceeds the previous lowering budget.
        # It must still run through Python with its original effects.
        assert graph.lower(ast.parse(source)) is None
        expected = subprocess.check_output([sys.executable, '-I', '-c', source])
        for code in (source, None):
            result = launch(code)
            assert result.returncode == 0 and result.stdout == expected
            assert b'mode=native-' not in result.stderr

_RECORD = """class Counter:
    def __init__(self, n):
        self.value = n
    def bump(self):
        self.value += 1
item = Counter(3)
"""


@pytest.mark.parametrize("body,expected", [
    ("for i in range(4):\n    item.value += i\nprint(item.value)", True),
    ("for i in [3, 4]:\n    item.bump()\nprint(item.value)", True),
    ("for i, j in [(0, 1)]:\n    item.bump()\nprint(item.value)", True),
    ("print([item.value + x for x in range(3)])", True),
    ("print({x: item.value for x in range(3)})", False),
    ("print(item.value, end='!')", ValueError),
    ("print()", True),
])
def test_impossible_record_drivers_skip_imports(monkeypatch, body, expected):
    source = _RECORD + body
    real = builtins.__import__

    def checking(name, *args, **kwargs):
        assert name not in ("recompyler._native_records", "recompyler._native_graphs",
                            "recompyler._native_comprehensions")
        return real(name, *args, **kwargs)

    with monkeypatch.context() as ctx:
        ctx.setattr(builtins, "__import__", checking)
        if expected is ValueError:
            with pytest.raises(ValueError, match="nonstandard terminal newline"):
                plan(source)
        else:
            assert bool(plan(source)) is expected


@pytest.mark.parametrize("binding", [
    "labels = (3, 4)", "a = b = 5", "a, b = 4, 9", "table = [0, 1]", "size = len([1])",
])
def test_direct_field_shape_preserves_later_import_checks(binding):
    src = f"class Holder:\n    {binding}\n" + _RECORD + "if False: import local_child\nprint(item.value)"
    tree = ast.parse(src)
    facts = plan.__globals__["_PlanFacts"](tree)
    assert not facts.record_declarations and facts.local_imports
    assert graph.lower(tree, allow_records=True) is None


def test_record_driver_retains_nested_loops_and_scalar_consumers(monkeypatch):
    src = _RECORD.replace("    def bump(self):", """    multiple = -2
    def unused(self):
        for key in [1, 2]:
            value = key * 3
    def bump(self):""")
    src += "for i in range(4):\n    item.bump()\nprint(item.value)"
    visits = []
    lower = graph.lower

    def observe(tree, **options):
        result = lower(tree, **options)
        visits.append(result is not None)
        return result

    monkeypatch.setattr(graph, "lower", observe)
    assert plan(src) and visits == [True]
    assert syntax.record_output(ast.parse("print(len([v for v in seq]))").body[0].value)
    assert syntax.record_output(ast.parse("print(hash(tuple(seq)))").body[0].value)


@pytest.mark.parametrize("suffix", [
    "for i in range(6):\n    item.value += i\nprint(item.value)",
    "for i in [(4, 7)]:\n    item.bump()\nprint([item.value, i])",
    "print({i: item.value for i in range(6)})",
    "print([item.value // i for i in (3, 2, 0)])",
])
def test_record_declines_match_stock_on_both_launches(launch, suffix):
    source = _RECORD + suffix
    stock = subprocess.run([sys.executable, "-I", "-B", "-c", source], capture_output=True, timeout=15)
    for code in (source, None):
        result = launch(code)
        assert result.stdout == stock.stdout and result.returncode == stock.returncode
        if stock.returncode:
            assert result.stderr.count(b"ZeroDivisionError:") == 1
