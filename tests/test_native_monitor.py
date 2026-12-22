"""Foreground monitoring and numeric results crossing back into Python."""
import atexit
import os
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace

import pytest

from recompyler import _run_training as training, _stencil_compile as st
from recompyler.engine import NativeEngine


def _callbacks(tmp_path, monkeypatch, *, background=False, tier0_only=False, jit="auto"):
    events = sys.monitoring.events
    callbacks = {}
    exits = []
    noop = lambda *args: None
    monitor = SimpleNamespace(
        DISABLE=sys.monitoring.DISABLE, events=events, get_tool=noop, use_tool_id=noop,
        register_callback=lambda tool, event, callback: callbacks.update({event: callback}),
        set_events=noop, set_local_events=noop,
    )
    monkeypatch.setattr(atexit, "register", exits.append)
    monkeypatch.setattr(training, "sys", SimpleNamespace(monitoring=monitor, modules={}))
    script = str(tmp_path / "app.py")
    adapter = SimpleNamespace(install_stencil=noop, install_fused_np=noop)
    training.arm_training(adapter, script, [], str(tmp_path), None, cache_dir=None,
                          jit_mode=jit, policy="auto", use_recipes=False, tier0_only=tier0_only,
                          retrain=set(), show_stats=False, array_hits=None, t_start_ns=0,
                          background=background)
    start = callbacks[events.PY_START]
    start(compile("pass", script, "exec"), 0)
    return start, callbacks[events.JUMP], exits[0]


@pytest.mark.parametrize("background,tier0_only,jit,limited", [
    (False, False, "auto", True), (True, True, "off", True),
    (True, False, "auto", False), (False, False, "eager", False),
])
def test_only_foreground_stops_sampling_simple_calls(tmp_path, monkeypatch, background, tier0_only, jit, limited):
    start, jump, finish = _callbacks(tmp_path, monkeypatch, background=background,
                                     tier0_only=tier0_only, jit=jit)
    code = (lambda x: x + 1).__code__.replace(co_filename=str(tmp_path / "other.py"))
    assert start(code, 0) is None
    assert (start(code, 0) is sys.monitoring.DISABLE) is limited
    assert jump(code, 0, 8) is sys.monitoring.DISABLE
    assert jump(code, 8, 0) is None
    finish()


def test_live_candidates_keep_sampling_even_before_numpy_import(tmp_path, monkeypatch):
    start, _, finish = _callbacks(tmp_path, monkeypatch)
    for fn in (lambda a: a * 3 + 2, lambda a: [v * v for v in a]):
        code = fn.__code__.replace(co_filename=str(tmp_path / "other.py"))
        for _ in range(5):
            assert start(code, 0) is None
    finish()


def test_uncertain_screen_keeps_monitoring(tmp_path, monkeypatch):
    from recompyler import _native_discovery as discovery

    def uncertain(*args):
        raise RuntimeError("application replaced a scanner dependency")

    monkeypatch.setattr(discovery, "_may_have_stencil_loop", uncertain)
    start, _, finish = _callbacks(tmp_path, monkeypatch)
    code = (lambda x: x).__code__.replace(co_filename=str(tmp_path / "other.py"))
    assert start(code, 0) is None
    assert start(code, 0) is None
    finish()


@pytest.mark.parametrize("fn", [
    lambda a: [x for x in a],
    lambda a: [3.5 for x in a],
    lambda a: [x if x else x + 2.0 for x in a],
    lambda a: [max(2.0, x) for x in a],
])
def test_list_materialization_rejects_borrowed_results(fn):
    assert st.compile_stencil(fn, arg_kinds=[st.ST_ARG_F64_SEQ_RO]) is None


def test_numeric_intermediate_has_one_private_owner():
    def center(xs):
        shifted = [x - 1 for x in xs]
        offset = sum(shifted)
        return [v - offset for v in shifted]

    spec = st.compile_stencil(center, arg_kinds=[st.ST_ARG_I64_SEQ_RO])
    assert spec and len(spec[5][3]) == 1
    assert spec[2][-1][0] == st.ST_RET_PYOBJ
    assert sum(row[0] == st.ST_CALL_HELPER and row[4] == st.ST_HELPER_LOCAL_APPEND
               for row in spec[2]) == 1


def _engine(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable launcher")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(RECOMPYLER_CACHE=str(tmp_path / "cache"), RECOMPYLER_STATS="1",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "lib"), PYTHONNOUSERSITE="1", PYTHON_JIT="0")
    return NativeEngine(Path(launcher).resolve(), env=env)


@pytest.mark.parametrize("source", [
    """def compute(xs):
    return [x * x for x in xs if x]
data = [[0, 12, -30], [], [4, 2**43], [7, 9, -300], [True, False]]
""",
    """def compute(xs):
    return [10.0 / v for v in xs]
data = [[2., 0.5], [1., 0.], [], [-2., 5.]]
""",
    """def compute(xs):
    shifted = [x + 1.0 for x in xs]
    offset = sum(shifted)
    if offset:
        return [v - offset for v in shifted]
    return [2.75] * 3
data = [[1., 2.], [-1.], [-2., 0.], [0., 0.], []]
""",
])
def test_python_application_observes_exact_lists_and_exceptions(tmp_path, source):
    script = tmp_path / "app.py"
    script.write_text("import json\n" + source + """
answers = []
for values in [data[0]] * 50 + data:
    try:
        out = compute(values)
        answers.append((out, len(out) > 1 and out[0] is out[1]))
    except ArithmeticError as error:
        answers.append((type(error).__name__, str(error)))
print(json.dumps(answers))
""")
    expected = subprocess.check_output([sys.executable, "-I", "-B", script])
    with _engine(tmp_path) as engine:
        for _ in range(2):
            result = engine.run(script, timeout=20)
            assert result.route == "child" and result.returncode == 0, result.stderr
            assert result.stdout == expected
            assert b"compute" in result.stderr and re.search(rb"\bhits=[1-9]", result.stderr), result.stderr


def test_private_child_publishes_one_restorable_recipe(tmp_path):
    script = tmp_path / "app.py"
    script.write_text("""import json
def transform(data):
    return [x * 3 for x in data]
print(json.dumps(transform([5, 7, 11])))
""")
    with _engine(tmp_path) as engine:
        cold = engine.run(script, timeout=20)
        warm = engine.run(script, timeout=20)
    for result in (cold, warm):
        assert result.route == "child" and result.returncode == 0, result.stderr
        assert result.stdout.strip() == b"[15, 21, 33]"
        assert b"hits=1" in result.stderr
    assert b"stencil_reused=1" in warm.stderr
    assert len(list(tmp_path.rglob("*.rps"))) == 1
    assert not list(tmp_path.rglob("stencils/*"))


@pytest.mark.parametrize("consumer", [
    "return (col, sum(col))",
    "other = col\n    return sum(other) + sum(col)",
    "total = sum(col)\n    col = []\n    return total + sum(col)",
    "return sum(col)",
])
def test_private_multi_pass_analysis_excludes_escape_rebinding_and_single_use(consumer):
    from recompyler._stencil_analysis import _LocalUses

    namespace = {}
    exec("def read(data):\n    col = [x * x for x in data]\n    " + consumer, namespace)
    ops, _, _ = st._expand_bytecode(namespace["read"].__code__)
    store = next(i for i, (_, op, _, name) in enumerate(ops) if op == "STORE_FAST" and name == "col")
    assert not _LocalUses(ops).repeated_traversals("col", store)

