"""Bounded output for closed traces with more computed integers than fields."""
import ast
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler import _native_programs as programs
from recompyler import _stencil_ops as st
from test_native_opcode_worker import worker


planner = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))
CASES = [
    "d={3: 2}\nx=7\nfor i in range(13):\n    print(i+x)\n",
    "d={}\nx=-9\nfor i in range(19): print(f'value={x-i}')",
    "d={1:8}\nx=d[1]\nprint([x*2]*32)",
    "d={}\nx=3\nfor i in range(20): print(x*i, x-i)",
    "d={1:4}\nx=d[1]\nprint([x+1]*14)\nprint(x >> 64)",
    "d={2:9}\nx=d[2]\nprint(x >> 64)\nprint([x-1]*14)",
    "d={1:3}\nx=d[1]\nfor i in range(12): print(i+x)\nprint(x%2, True, 'end')",
    "d={1:3}\nx=d[1]\nprint([x+1]*60, [x-1]*60)",
]
FAILURE = "d={}\nx=1 << 34\nfor i in range(14): print(x+i)\nprint(x*x)"


@pytest.mark.parametrize("source", CASES)
def test_multi_field_plan(source):
    spec, _ = programs.lower(ast.parse(source))
    parts = spec[2][-1][4]
    assert sum(type(p) is tuple for p in parts) == 12
    assert planner["_closed_script"](ast.parse(source))
    assert planner["plan"](source)


@pytest.mark.parametrize("source", CASES)
def test_output_routes(source, worker, tmp_path):
    path = tmp_path / "fields.py"
    path.write_text(source, encoding="utf8")
    engine, env = worker
    expected = subprocess.check_output([sys.executable, "-I", "-B", path], env=env)
    for route in ("child", "native", "reused"):
        result = engine.run(path, [], timeout=20)
        assert result.route == route
        assert result.returncode == 0 and not result.stderr
        assert result.stdout == expected


@pytest.mark.parametrize("count", [0, 62, 63, 64, 65, 128, (1 << 63) - 1, -1])
def test_signed_right_shift_routes(count, worker, tmp_path):
    path = tmp_path / "shift.py"
    path.write_text(f"""d={{1: {count}, 2: 4611686018427387905, 3: -4611686018427387905}}
n=d[1]
print('before')
print(d[2] >> n, d[3] >> n)
""", encoding="utf8")
    engine, env = worker
    expected = subprocess.run([sys.executable, "-I", "-B", path], capture_output=True, env=env)
    for route in ("child", "native", "reused"):
        result = engine.run(path, [], timeout=20)
        assert result.stdout == expected.stdout
        assert result.returncode == expected.returncode
        if count < 0:
            assert result.route == "child"
            assert b"ValueError: negative shift count" in result.stderr
        else:
            assert result.route == route
            assert not result.stderr


def test_keep_late_failure():
    spec, _ = programs.lower(ast.parse(FAILURE))
    rows = spec[2]
    assert rows[-2][0] == st.ST_IMUL
    assert rows[-1][4][-1] == (st.T_I64, rows[-2][3] // 8, 0)
    assert planner["plan"](FAILURE)


def test_replay_after_many_fields(worker, tmp_path):
    path = tmp_path / "failure.py"
    path.write_text(FAILURE, encoding="utf8")
    engine, env = worker
    expected = subprocess.check_output([sys.executable, "-I", "-B", path], env=env)
    for _ in range(3):
        result = engine.run(path, [], timeout=20)
        assert result.route == "child"
        assert result.returncode == 0 and not result.stderr
        assert result.stdout == expected


def test_unknown_fields_and_oversize_text_decline():
    for source in ("d={}\nx=4\nfor i in range(13): print((x+i)>>64)",
                   "d={}\nx=7\nprint('a'*512)\nprint([x+1]*15)"):
        assert planner["_closed_script"](ast.parse(source)) is None
        try:
            payload = planner["plan"](source)
        except ValueError:
            # prepare() treats an unsupported scalar driver as a decline.
            payload = None
        assert payload is None


@pytest.mark.parametrize("source", [
    "d={}\nx=4\nprint([x>>64]*13)",
    "d={}\nx=7\nprint('a'*500)\nprint([x+1]*15)",
])
def test_owned_sequence_remains_available(source):
    assert planner["_closed_script"](ast.parse(source)) is None
    assert planner["plan"](source)
