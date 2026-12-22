"""The main script owns call probes but has no function entry to train."""
import _thread
import atexit
import sys
from types import SimpleNamespace

import pytest
from recompyler import _run_training as training


@pytest.fixture
def execute(tmp_path, monkeypatch):
    if not hasattr(sys, "monitoring") or all(sys.monitoring.get_tool(i) for i in (3, 4)):
        pytest.skip("requires a free CPython monitoring slot")
    script = str(tmp_path / "example.py")
    widths, timers, pending, snapshots, attempts = [], [], [], [], []
    clock = [2.0]
    monkeypatch.setattr(atexit, "register", pending.append)
    monkeypatch.setattr(_thread, "start_new_thread", lambda fn, args: timers.append(args))
    monkeypatch.setattr(training, "monotonic", lambda: clock[0], raising=False)
    monkeypatch.setattr(training, "_build_in_progress", lambda path: snapshots.append(path) or True)
    monkeypatch.setattr(training, "_find_function", lambda code, *a: attempts.append(code.co_name))
    adapter = SimpleNamespace(wide_locals=lambda code: widths.append(code.co_name) or 0)

    def run(body, mode="auto", background=True):
        code = compile(body, script, "exec")
        namespace = {"clock": clock}
        training.arm_training(adapter, script, (), str(tmp_path), (0, 0, 0),
                              cache_dir=None, jit_mode=mode, policy="auto", use_recipes=False,
                              tier0_only=False, retrain=set(), show_stats=False, array_hits=None,
                              t_start_ns=0, background=background)
        try:
            exec(code, namespace)
        finally:
            pending.pop()()
        return SimpleNamespace(widths=widths, timers=timers, snapshots=snapshots,
                               attempts=attempts, ns=namespace)

    return run


@pytest.mark.parametrize("mode", ["off", "auto", "eager"])
@pytest.mark.parametrize("background", [True, False])
def test_root_loops_need_no_entry(execute, mode, background):
    result = execute("""import sys
v = 0
for i in range(1200):
    if i % 2:
        continue
    v += 1
while v < 700:
    v += 1
""", mode, background)
    assert result.ns["v"] == 700
    assert not (result.widths or result.timers or result.snapshots or result.attempts)


@pytest.mark.parametrize("delay", [0.0, 0.125, 0.5])
def test_root_keeps_elapsed_time_for_next_loop(execute, delay):
    result = execute(f"""
for i in range(48):
    pass
clock[0] += {delay}
def work():
    s = 0
    for k in range(1100):
        s += k
    return s
v = work()
""")
    assert result.ns["v"] == sum(range(1100))
    assert result.widths == ["work"] and len(result.snapshots) == 1
    assert result.attempts == (["work"] if delay >= 0.25 else [])
    assert result.timers == ([] if delay >= 0.25 else [(0.25 - delay,)])


def test_separate_short_loops_do_not_start_delay(execute):
    result = execute("""
for i in range(12): pass
for j in range(12): pass
clock[0] += 1
def work():
    for i in range(72): pass
work()
""")
    assert result.timers == [(0.25,)]
    assert result.widths == ["work"]


def test_late_calls_and_resumes_still_train(execute):
    result = execute("""
def unit(x): return x + 1
def stream(n):
    for i in range(n):
        yield i
s = 0
for i in range(72):
    if i >= 24: s += unit(i)
v = s + sum(stream(48))
""")
    assert result.ns["v"] == sum(range(25, 73)) + sum(range(48))
    assert result.widths == ["unit", "stream"]
    assert len(result.timers) == len(result.snapshots) == 1


def test_identity_not_code_name(execute):
    result = execute("""
def work():
    for i in range(40): pass
work.__code__ = work.__code__.replace(co_name="<module>")
work()
""")
    assert result.widths == ["<module>"]
    assert len(result.timers) == len(result.snapshots) == 1
