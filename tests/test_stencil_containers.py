"""Tier-0 coverage for growable vectors, nested rows and object layouts."""
import ctypes
from contextlib import contextmanager
import random
from pathlib import Path
import runpy

import pytest

pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires patched CPython")


@contextmanager
def native(fn, **kw):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st
    spec = st.compile_stencil(fn, **kw)
    assert spec is not None
    handle = adapter.install_stencil(fn, *spec)
    try:
        yield handle.owner
    finally:
        handle.close()


def workload(name):
    ns = {}
    suite = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/bench_suite.py"))
    exec(suite["WORKLOADS"][name], ns)
    return ns


def test_local_growth_and_repeated_calls():
    def calc(n):
        ints = [41]
        reals = [1.25]
        scratch = [7] * n
        for i in range(n):
            ints.append(i * 3)
            reals.append(i + 0.25)
            scratch[i] += ints[i]
        return ints[0] + reals[-1] + scratch[-1] + len(ints)

    sizes = (1, 1023, 1024, 1025, 2048, 9000, 5)
    expected = [calc(n) for n in sizes]
    with native(calc) as owner:
        assert [calc(n) for n in sizes] == expected
        assert owner.hits == len(sizes)
        with pytest.raises(IndexError):
            calc(0)


def test_nested_row_guards_and_negative_index():
    def read(rows, i, j):
        row = rows[i]
        return row[j] + len(row)

    rows = [[], (3, 5), [7, 11, 13]]
    with native(read) as owner:
        assert read(rows, -1, -2) == 14
        assert read(tuple(rows), 1, -1) == 7
        assert owner.hits == 2
        for i, j in ((-4, 0), (3, 0), (0, 0), (1, 2), (2, -4)):
            with pytest.raises(IndexError):
                read(rows, i, j)
        assert read([[2**80]], 0, 0) == 2**80 + 1
        assert read([[1.25]], 0, 0) == 2.25
        assert owner.hits == 2


def test_conditional_preserves_source_slots():
    def choose(x, y):
        result = y if x < y else x
        return x * 100 + y * 10 + result

    with native(choose) as owner:
        assert choose(1, 2) == 122 and choose(2, 1) == 212
        assert owner.hits == 2


def test_priority_queue_on_random_graphs():
    ns = workload("05_dijkstra")
    fn = ns["dijkstra"]
    rng = random.Random(174)
    cases = []
    for n in (3, 10, 50, 101, 1500):
        edges = [[rng.randrange(n) for _ in range(rng.randrange(1, 9))] for _ in range(n)]
        weights = [[rng.randrange(1, 99) for _ in row] for row in edges]
        cases.append((n, edges, weights, rng.randrange(n)))
    expected = [fn(*args) for args in cases]
    with native(fn) as owner:
        assert [fn(*args) for args in cases] == expected
        assert owner.hits == len(cases)


def test_multiple_layouts_and_method_invalidation():
    ns = workload("10_ray_oop")
    fn, vec, sphere = ns["trace_rays"], ns["Vec3"], ns["Sphere"]
    directions = [vec(0.01 * i, -0.25, 1.0) for i in range(-40, 40)]
    objects = [sphere(0.2, 0.25, 3.0, 1.3), sphere(0.4, -0.1, 2.5, 0.5)]
    expected = fn(directions, objects)
    with native(fn, arg0=directions) as owner:
        result = fn(directions, objects)
        assert result == expected and tuple(map(type, result)) == (int, float)
        assert fn([], objects) == (0, 0.0)
        assert fn(directions, []) == (0, 0.0)
        assert owner.hits == 3
        visits = []
        directions[-1].norm2 = lambda: visits.append(1) or 1.0
        fn(directions, objects)
        assert owner.hits == 3 and visits == [1]
        del directions[-1].norm2
        vec.norm2.__code__ = (lambda self: 0.0).__code__
        with pytest.raises(ZeroDivisionError):
            fn(directions, objects)
        assert owner.hits == 3
        vec.norm2 = lambda self: 1.0
        fn(directions, objects)
        assert owner.hits == 3


@pytest.mark.parametrize("slotted", [False, True])
def test_read_only_pack_resolves_current_layout_and_values(slotted):
    class Point:
        if slotted:
            __slots__ = ("x", "y")

        def __init__(self, x, y):
            self.y = y
            self.x = x

    class Other:
        __slots__ = ("a", "x", "y")

        def __init__(self, x, y):
            self.x = y
            self.y = x

    def project(points):
        total = 0.0
        for p in points:
            total += p.x - p.y
        return total

    points = [Point(float(i), 1.0) for i in range(16)]
    others = [Other(float(i), 1.0) for i in range(16)]
    with native(project, arg0=points) as owner:
        assert project(points[:7]) == 14.0 and owner.field_packs == 0
        assert project(points) == 104.0 and owner.field_packs == 1
        assert project(others) == -104.0 and owner.field_packs == 2
        points[-1].x = 25.0
        assert project(points) == 114.0 and owner.field_packs == 3
        assert project([points[0]] * 16) == -16.0 and owner.field_packs == 4
        assert project(points[:-1] + [others[-1]]) == 76.0
        points[-1].x = 25
        assert project(points) == 114.0
        del points[-1].x
        with pytest.raises(AttributeError):
            project(points)
        assert owner.field_packs == 4


def test_inline_pack_rechecks_dictionaries_and_descriptors():
    class Record:
        def __init__(self, x):
            self.x = x

    def total(records):
        s = 0.0
        for r in records:
            s += r.x
        return s

    rows = [Record(float(i)) for i in range(32)]
    with native(total, arg0=rows) as owner:
        assert total(rows) == 496.0 and owner.field_packs == 1
        vars(rows[-1])["x"] = 32.0
        assert total(rows) == 497.0 and owner.field_packs == 2
        rows[-1].__dict__ = {"x": 100.0}
        assert total(rows) == 565.0 and owner.field_packs == 2
        assert owner.hits == 3  # Ordinary attribute packing still works.
        visits = []
        Record.x = property(lambda obj: visits.append(obj) or 2.0)
        assert total(rows) == 64.0 and visits == rows
        assert owner.hits == 3 and owner.field_packs == 2


def test_inline_method_pack_checks_late_instance_shadows():
    ns = workload("10_ray_oop")
    fn, vec = ns["trace_rays"], ns["Vec3"]
    points = [vec(0.5, 0.25, 1.0) for _ in range(64)]
    with native(fn, arg0=points) as owner:
        assert fn(points, []) == (0, 0.0) and owner.field_packs == 1
        calls = []
        name = "".join(("norm", "2"))
        setattr(points[-1], name, lambda: calls.append(1) or 1.0)
        fn(points, [])
        assert calls == [1] and owner.field_packs == 1
        delattr(points[-1], name)
        assert fn(points, []) == (0, 0.0) and owner.field_packs == 2
        points[-1].__dict__ = dict(vars(points[-1]), norm2=lambda: calls.append(2) or 1.0)
        fn(points, [])
        assert calls == [1, 2] and owner.field_packs == 2


def test_per_argument_offsets_and_descriptor_fallback():
    class First:
        __slots__ = ("value",)

        def __init__(self, value):
            self.value = value

    class Second:
        __slots__ = ("bias", "value")

        def __init__(self):
            self.bias, self.value = 1.0, 3.0

    class Dynamic:
        bias = 1.0

        @property
        def value(self):
            visits.append(1)
            return 3.0

    def cross(xs, ys):
        total = 0.0
        for x in xs:
            for y in ys:
                total += x.value * y.value + y.bias
        return total

    visits = []
    xs = [First(2.0), First(4.0)]
    with native(cross, arg0=xs) as owner:
        assert cross(xs, [Second()]) == 20.0 and owner.hits == 1
        assert cross(xs, [Dynamic()]) == 20.0 and owner.hits == 1
        assert visits == [1, 1]


def test_mixed_numeric_returns_preserve_types():
    def convert(x):
        return x * -0.0, x + 2

    def two(x):
        return x * 0.25, x * -1.5

    for fn in (convert, two):
        expected = fn(5)
        with native(fn, arg_kinds=(0,)) as owner:
            got = fn(5)
            assert repr(got) == repr(expected) and owner.hits == 1


def test_irreconcilable_layouts_and_pair_types_decline():
    from recompyler import _stencil_compile as st

    def mutate(xs, ys):
        for x in xs:
            for y in ys:
                x.a = y.b
        return 0

    def inconsistent(x):
        if x < 0:
            return x, 1.0
        return x, 1

    assert st.compile_stencil(mutate) is None
    assert st.compile_stencil(inconsistent) is None
