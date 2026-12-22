"""Range inputs share checked iteration with locally constructed ranges."""
import ctypes
import os
import random
import subprocess
import sys

import pytest

from recompyler import _stencil_compile as st

pytestmark = pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
                                reason="requires the Windows fork")


def compare(fn, calls, expected_hits):
    from _recompyler_adapter import adapter
    expected = [fn(*args) for args in calls]
    spec = st.compile_stencil(fn, arg0=calls[0][0])
    assert spec
    handle = st.install_numeric_variants(adapter, fn, spec)
    try:
        for args, value in zip(calls, expected):
            actual = fn(*args)
            assert type(actual) is type(value) and actual == value
        assert handle.owner.hits == expected_hits
    finally:
        handle.close()


@pytest.mark.parametrize('body', [
    'sum(a)', 'sum(x*x-2*x for x in a)', 'sum(z for z in a if z%2)',
    'sum(a) + len(a)', 'sum(a) * sum(a)', 'sum(i*x for i,x in enumerate(a))',
    'sum(x*y for x,y in zip(a,a))',
])
def test_fresh_cursors_and_signed_bounds(body):
    scope = {}
    exec(f'def reduce(a): return {body}', scope)
    randoms = random.Random(432)
    calls = [(range(0),), (range(5, 5, -3),), (range(13, -8, -7),)]
    calls.extend((range(randoms.randrange(-99, 100), randoms.randrange(-99, 100),
                        randoms.choice((-7, -2, -1, 1, 3, 11))),) for _ in range(32))
    compare(scope['reduce'], calls, len(calls))


def test_empty_sum_keeps_integer_identity():
    def halves(a):
        return sum(x * 0.5 for x in a)

    # The floating result layout must replay the untyped initial zero.
    compare(halves, [(range(4),), (range(0),), (range(5, -6, -3),),
                     (range(8, 8, -1),)], 2)


def test_reduction_switches_layouts():
    def maximum(a):
        return max(2*z + 1 for z in a)

    compare(maximum, [(v,) for v in ([2, 5], range(-21, 3, 5), (-0.25, 0.25),
                                      range(7, 0, -3), (4, 2), [2.5, 6.5])], 6)


def test_zip_stops_at_shorter_input():
    def dot(a, b):
        return sum(x*y for x, y in zip(a, b))

    a = range(-12, 50, 7)
    compare(dot, [(a, [1, 2]), ((1, 2), a), (a, range(20, -80, -2)),
                  (a, a), (range(0), a), ([2, 3], (0.5, 1.25))], 6)


def test_scale_with_alternate_scalar_kind():
    def scale(k, values):
        total = 0.0
        for x in values:
            total += k*x
        return total

    values = range(-18, 8, 3)
    compare(scale, [(2, values), (1.5, values), (3, [1, 2]), (-1.0, (3.5, 1.5))], 4)


def test_oversize_inputs_and_overflow_replay():
    def squares(a):
        return sum(x*x for x in a)

    compare(squares, [(range(10),), (range(2**80, 2**80+2),),
                      (range(0, 2**80, 2**79),), (range(2**31-8, 2**31-1),),
                      (range(3, -4, -2),)], 2)


def test_replay_keeps_empty_errors_and_iterator_callbacks():
    from _recompyler_adapter import adapter
    events = []

    class Source:
        def __iter__(self):
            events.append('iter')
            yield 9
            raise LookupError('tail')

    def minimum(a):
        return min(z-4 for z in a)

    spec = st.compile_stencil(minimum, arg0=range(10))
    handle = st.install_numeric_variants(adapter, minimum, spec)
    try:
        with pytest.raises(ValueError):
            minimum(range(2, 2))
        with pytest.raises(LookupError, match='tail'):
            minimum(Source())
        assert events == ['iter']
        assert minimum(range(8, 1, -3)) == -2
        assert handle.owner.hits == 1
    finally:
        handle.close()


def test_descriptor_must_fit_three_slots():
    from _recompyler_adapter import adapter

    def total(a):
        return sum(a)

    spec = st.compile_stencil(total, arg_kinds=(st.ST_ARG_RANGE,))
    args = ((0, st.ST_ARG_RANGE, spec[1]-2),)
    with pytest.raises(ValueError, match='invalid stencil arg spec'):
        adapter.install_stencil(total, args, *spec[1:])


def test_cached_range_rechecks_inputs_across_launches(tmp_path):
    from test_typed_run_cli import wait_for_publication

    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires the portable launcher")
    path = tmp_path / "changing.py"
    path.write_text("""import sys
def fold(a):
    return max(v * 3 - 7 for v in a)
kind = sys.argv[1]
values = range(5, 170, 3)
if kind == 'descending': values = range(206, 3, -3)
if kind == 'wide': values = range(1 << 75, (1 << 75) + 3)
if kind == 'list': values = list(values)
if kind == 'tuple': values = tuple(values)
if kind == 'float': values = [1.5, 2.0, -1.0]
print(sum(fold(values) for _ in range(33)))
""", encoding="utf8")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", PYTHON_JIT="0", PYTHONDONTWRITEBYTECODE="1",
               RECOMPYLER_CACHE=str(tmp_path / "objects"),
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    for i, kind in enumerate(("range", "descending", "list", "tuple", "float", "wide", "range")):
        expected = subprocess.check_output([sys.executable, "-I", "-B", path, kind], env=env)
        result = subprocess.run([launcher, "run", "--stats", path, kind], cwd=tmp_path,
                                env=env, capture_output=True, timeout=30, check=True)
        assert result.stdout == expected
        if not i:
            wait_for_publication(tmp_path)
            continue
        fields = result.stderr.split()
        assert b"stencil_reused=1" in fields
        assert (b"layout_hits=0" if kind == "wide" else b"layout_hits=33") in fields
