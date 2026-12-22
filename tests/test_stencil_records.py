"""Scalar replacement for temporary numeric records and single-use lists."""
import ctypes
from contextlib import contextmanager
from itertools import product
import struct

import pytest

from recompyler import _stencil_compile as st


pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires patched interpreter")


SOURCE = """
class Point:
    def __init__(self, x, y, z):
        self.z = z
        self.x = x
        self.y = y

    def norm2(self):
        return self.x * self.x + self.y * self.y + self.z * self.z

def energy(points):
    total = 0.0
    for p in points:
        total += p.norm2()
    return total

def run(n):
    points = [Point(i * 0.5, (i % 7) * 0.125, 1.0) for i in range(n)]
    return energy(points)
"""


def fixture(source=SOURCE):
    ns = {}
    exec(source, ns)
    return ns


@pytest.fixture(autouse=True)
def adapter():
    from _recompyler_adapter import adapter
    return adapter


@contextmanager
def installed(fn):
    from _recompyler_adapter import adapter
    spec = st.compile_stencil(fn, require_loop=True)
    assert spec
    # No materializing helper for the objects or a local list buffer.
    assert all(row[0] != st.ST_CALL_HELPER or row[4] != st.ST_HELPER_VOBJ_NEW for row in spec[2])
    assert not spec[5][3]
    handle = adapter.install_stencil(fn, *spec)
    try:
        yield handle.owner
    finally:
        handle.close()


@pytest.mark.parametrize("source", [
    SOURCE,
    SOURCE.replace("class Point:", "class Point:\n    __slots__ = ('x', 'y', 'z')"),
    SOURCE.replace("    points = [", "    return energy([").replace("]\n    return energy(points)", "])"),
    SOURCE.replace("    return energy(points)", "    total = 0.0\n    for p in points:\n        total += p.norm2()\n    return total"),
    SOURCE.split("def run")[0] + """
def run(n):
    total = 0.0
    for i in range(n):
        p = Point(i * 0.5, 0.25, 1.0)
        total += p.norm2()
    return total
""",
])
def test_non_escaping_records(source):
    fn = fixture(source)["run"]
    sizes = (-1, 0, 1, 7, 4800, 65000)
    expected = [fn(n) for n in sizes]
    with installed(fn) as owner:
        assert [fn(n) for n in sizes] == expected
        assert owner.hits == len(sizes) and owner.field_packs == 0


@pytest.mark.parametrize("change", [
    "Point.x = property(lambda self: 0.0, lambda self, val: events.append(val))",
    "Point.__getattribute__ = lambda self, name: 42.0 if name == 'x' else object.__getattribute__(self, name)",
    "Point.__setattr__ = lambda self, name, val: object.__setattr__(self, name, 3.0)",
    "Point.__new__ = staticmethod(lambda cls, *values: events.append(values) or object.__new__(cls))",
    "Point.__init__.__code__ = replacement.__code__",
    "Point.norm2.__code__ = (lambda self: 10.0).__code__",
    "Point.norm2 = lambda self: 8.0",
    "energy = lambda points: 2.0",
    "Point = Alternate",
])
def test_live_class_and_helper_guards(change):
    source = SOURCE + """
events = []
class Alternate:
    def __init__(self, *args): pass
    def norm2(self): return 101.0

def replacement(self, x, y, z):
    self.x, self.y, self.z = 0.0, 1.0, 2.0
"""
    ref, ns = fixture(source), fixture(source)
    exec(change, ref)
    expected = ref["run"](6)
    with installed(ns["run"]) as owner:
        ns["run"](6)
        assert owner.hits == 1
        exec(change, ns)
        assert ns["run"](6) == expected
        assert owner.hits == 1
        assert ns["events"] == ref["events"]


def test_layout_changes_before_install_are_rejected(adapter):
    ns = fixture()
    fn = ns["run"]
    spec = st.compile_stencil(fn)
    ns["Point"].x = property(lambda self: 1.0)
    with pytest.raises(TypeError):
        adapter.install_stencil(fn, *spec)


@pytest.mark.parametrize("extra", [
    "    def __del__(self): pass",
    "    def __setattr__(self, name, value): pass",
    "    def __new__(cls, *args): return object.__new__(cls)",
    "    @property\n    def z(self): return 0.0",
    "    def __getattr__(self, name): return 0.0",
])
def test_observable_constructors_decline(extra):
    ns = fixture(SOURCE.replace("class Point:", "class Point:\n" + extra))
    assert st.compile_stencil(ns["run"]) is None


@pytest.mark.parametrize("tail", [
    "return points",
    "return 1.0 if n else energy(points)",
    "return 0.0",
    "for p in points:\n        return p.x\n    return 0.0",
    "for p in points:\n        p.x = 1.0\n    return 0.0",
])
def test_eager_list_exceptions_cannot_be_hidden(tail):
    ns = fixture(SOURCE.replace("return energy(points)", tail).replace("i * 0.5", "1.0 / (i - 2)"))
    fn = ns["run"]
    assert st.compile_stencil(fn) is None
    with pytest.raises(ZeroDivisionError):
        fn(10)


def test_eager_error_restarts_without_exposing_a_partial_result():
    ns = fixture(SOURCE.replace("i * 0.5", "1.0 / (i - 2)"))
    fn = ns["run"]
    expected = fn(2)
    with installed(fn) as owner:
        with pytest.raises(ZeroDivisionError):
            fn(10)
        assert owner.hits == 0
        assert fn(2) == expected and owner.hits == 1


def test_eager_record_storage_can_repeat_without_hiding_a_producer_error(adapter):
    source = SOURCE.replace("return energy(points)", "return energy(points) + energy(points)")
    fn = fixture(source.replace("i * 0.5", "1.0 / (i - 2)"))["run"]
    expected = [fn(n) for n in (0, 1, 2)]
    spec = st.compile_stencil(fn)
    assert spec is not None and len(spec[5][3]) == 3
    handle = adapter.install_stencil(fn, *spec)
    try:
        assert [fn(n) for n in (0, 1, 2)] == expected
        with pytest.raises(ZeroDivisionError):
            fn(10)
        assert handle.owner.hits == 3
    finally:
        handle.close()


def test_escaping_plain_record_and_mutation_decline():
    ns = fixture(SOURCE + """
def escape(x):
    return Point(x, 2.0, 3.0)
def update(x):
    p = Point(x, 2.0, 3.0)
    p.x += 2.0
    return p.x
""")
    for name in ("escape", "update"):
        assert st.compile_stencil(ns[name], arg_kinds=(st.ST_ARG_F64,)) is None


@pytest.mark.parametrize("body", [
    "return points[0].x",
    "for p in points:\n        return p.x\n    return 0.0",
    "if not points:\n        return 0.0\n    return 1.0",
    "for p in points:\n        p.x = 1.0\n    return 0.0",
    "return points",
])
def test_helper_must_consume_without_escape_or_early_exit(body):
    ns = fixture(SOURCE + "\ndef energy(points):\n    " + body)
    assert st.compile_stencil(ns["run"]) is None


def test_field_order_temporary_reuse_and_rounding():
    expressions = ("i * 0.125", "(i % 29 - 14) * 0.35", "1.0 / (i + 1)",
                   "0.0", "-0.0", "(i // 80 - 39) * 0.02")
    consumers = ("p.x - p.y", "p.m()", "p.x * p.y + p.x", "p.m() + p.x")
    sizes = (-13, 0, 1, 2, 3, 7, 11, 127, 1979)
    for x, y, body in product(expressions, expressions, consumers):
        fn = fixture(f"""
class P:
    def __init__(self, a, b):
        self.y = b
        self.x = a
    def m(self):
        return self.x * self.x - self.y * self.y

def total(points):
    s = 0.0
    for p in points:
        s += {body}
    return s

def run(n):
    return total([P({x}, {y}) for i in range(n)])
""")["run"]
        expected = [fn(n) for n in sizes]
        with installed(fn) as owner:
            for n, value in zip(sizes, expected):
                actual = fn(n)
                assert type(actual) is float
                assert struct.pack("d", actual) == struct.pack("d", value), (x, y, body, n)
            assert owner.hits == len(sizes)
