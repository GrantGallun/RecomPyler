"""A later assignment target can still need a local's old value."""
import itertools
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler import _stencil_compile as st
from recompyler.engine import NativeEngine


plan = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))["plan"]


@pytest.mark.parametrize("kind", [st.ST_ARG_I64, st.ST_ARG_F64])
@pytest.mark.parametrize("size", [2, 3])
def test_parallel_moves_preserve_every_input(kind, size):
    names = "abc"[:size]
    params = ",".join(names)
    for sources in itertools.product(names, repeat=size):
        ns = {}
        exec(f"def move({params}):\n    {params} = {','.join(sources)}\n    return {params}", ns)
        inputs, _, rows, _ = st.compile_print_entry(ns["move"], (kind,) * size)
        # Label each argument by its original name and follow the emitted
        # moves up to the terminal output slots, independently of CPython.
        slots = {slot: names[index] for index, _, slot in inputs}
        for op, src, _, dst, _, _ in rows[:-1]:
            assert op == st.ST_MOV
            slots[dst // 8] = slots[src // 8]
        assert rows[-1][0] == st.ST_RET_NONE
        fields = [part for part in rows[-1][4] if isinstance(part, tuple)]
        assert tuple(slots[s] for _, s, _ in fields) == sources


ROTATE = """\
import sys
def rotate(a, b, c, n):
    for k in range(n):
        if k % 2:
            a, b, c = b, c, a
        else:
            a, c = c, a
    return a * 100 + b * 10 + c
n = int(sys.argv[1])
print(rotate(1, 2, 3, n))
"""


@pytest.mark.parametrize("source", [
    "x = 17\ny, x = [x], 3\nprint(y)",
    "xs = list(range(6))\ni = 2\ni, xs[0] = xs[0], i\nprint(xs)",
    "a = (2, 3)\nb = (4, 5)\na, b = b, a\nprint(a[0], a[1], b[0], b[1])",
    "xs = list(range(5))\na = (2, 3)\nb = (4, 5)\na, xs[1] = b, a[0]\nprint(xs)",
    "a = True\nb = False\na, b = b, a\nprint(a, b)",
    ROTATE,
])
def test_multiple_assignment_matches_python(tmp_path, source):
    assert plan(source)
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    app = tmp_path / "assignment.py"
    app.write_text(source)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    with NativeEngine(Path(launcher).resolve(), env=env) as engine:
        for i, count in enumerate([3, 4, 0, 1, 2, 15] if source == ROTATE else [0, 0]):
            args = [str(count)]
            expected = subprocess.check_output([sys.executable, app, *args], env=env, timeout=15)
            result = engine.run(app, args, timeout=15)
            assert result.route == ("child" if i == 0 else "native" if i == 1 else "reused")
            assert result.stdout == expected and not result.stderr and not result.returncode
