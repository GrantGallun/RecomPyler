"""Reject redundant training before unpacking or planning the candidate job."""
import marshal
import sys
from contextlib import nullcontext

import pytest

import _recompyler_run as runner
from recompyler import _run_cache_worker as worker


def test_lease_loser_never_reads_feedback(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "_build_lease", lambda parent, create: False)
    monkeypatch.setattr(worker, "_read", lambda *a, **kw: pytest.fail("read before lease"))
    worker._publish_once(str(tmp_path / "123" / "feedback"))


def test_already_published_job_skips_screening(tmp_path, monkeypatch):
    task = tmp_path / "123" / "feedback"
    task.parent.mkdir()
    stamp = (1, 2, 3)
    task.write_bytes(marshal.dumps((stamp, [], {}, "auto")))
    (tmp_path / "ready").write_bytes(marshal.dumps((stamp, "456", (), (), 0)))
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(runner, "_build_lease", lambda parent, create: nullcontext())
    monkeypatch.setattr(worker, "_select_dependencies", lambda *a, **kw: pytest.fail("screened"))
    monkeypatch.setattr(worker, "publish", lambda *a, **kw: pytest.fail("republished"))
    worker._publish_once(str(task))


@pytest.mark.parametrize("policy", ["auto", "full"])
def test_stale_source_skips_planner_and_compiler(tmp_path, monkeypatch, policy):
    script = tmp_path / "module.py"
    script.write_bytes(b"value = 1")
    job = {"module": (str(script), runner.file_stamp(script), {}, {})}
    task = tmp_path / "feedback"
    task.write_bytes(marshal.dumps((None, sys.path, job, policy)))
    script.write_bytes(b"value = 123")
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, "recompyler.ir.typed_cache", None)
    monkeypatch.setattr(worker, "_select_dependencies", lambda *a, **kw: pytest.fail("screened"))
    assert worker.compile_module(str(task), "module") is False


def _observed(code, *, hot=True, synth=()):
    return (code, ((1, 0),) if hot else (), code.co_code, (), synth, ())


def test_worker_skips_empty_training_but_retains_dependency(tmp_path, monkeypatch):
    import subprocess

    task = tmp_path / "123" / "feedback"
    task.parent.mkdir()
    source = tmp_path / "helper.py"
    source.write_text("def identity(x): return x")
    stamp = runner.file_stamp(source)
    code = (lambda x: x).__code__
    functions = {1: (code, (_observed(code),))}
    job = {"helper": (str(source), stamp, functions, {})}
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("empty compile"))
    monkeypatch.setitem(sys.modules, "recompyler.ir.typed_cache", None)
    worker.publish(str(task), (1, 2, 3), job)
    assert runner._ready(str(tmp_path), (1, 2, 3)) == ((), str(task.parent))
    source.write_text("def identity(x): return x + 10")
    assert runner._ready(str(tmp_path), (1, 2, 3)) is None


def test_short_resume_publishes_without_dis_or_subprocess(tmp_path, monkeypatch):
    from recompyler._instruction_stream import _FAST

    if not _FAST:
        pytest.skip("other runtimes use dis")
    task = tmp_path / "123" / "feedback"
    task.parent.mkdir()
    source = tmp_path / "helper.py"
    source.write_bytes(b"value = 1")
    stamp = runner.file_stamp(source)
    code = (x + 1 for x in ()).gi_code
    functions = {1: (code, (_observed(code),))}
    job = {"helper": (str(source), stamp, functions, {})}
    for module in ("dis", "subprocess", "recompyler.ir.typed_cache"):
        monkeypatch.setitem(sys.modules, module, None)
    worker.publish(str(task), stamp, job)
    assert runner._ready(str(tmp_path), stamp) == ((), str(task.parent))


def test_worker_prioritizes_useful_modules_without_losing_nested_feedback(tmp_path, monkeypatch):
    import dis
    import subprocess

    task = tmp_path / "123" / "feedback"
    task.parent.mkdir()
    source = tmp_path / "main.py"
    source.write_text("x = 1")
    stamp = runner.file_stamp(source)
    code = (lambda x: x).__code__
    inner = (lambda x: x + 1).__code__
    off = next(op.offset for op in dis.get_instructions(inner) if op.opname == "BINARY_OP")
    synth = ((off, "BINARY_OP_ADD_INT"),)
    cold = _observed(inner, hot=False, synth=synth)
    hot = _observed(inner, synth=synth)
    funcs = {1: (code, (_observed(code), cold)), 2: (inner, (hot,))}
    empty = {1: (code, (_observed(code), cold))}
    job = {"__main__": (str(source), stamp, empty, {}),
           "model": (str(source), stamp, funcs, {"callee": (True, 2)})}
    before = marshal.dumps(job)
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd[-1])
        return subprocess.CompletedProcess(cmd, 2)

    monkeypatch.setattr(worker, "_MODULE_LIMIT", 1)
    monkeypatch.setattr(subprocess, "run", run)
    worker.publish(str(task), stamp, job)
    assert calls == ["model"]
    assert marshal.dumps(job) == before


def test_worker_does_not_import_compiler_for_empty_live_request(monkeypatch):
    code = (lambda x: -x).__code__
    funcs = {1: (code, (_observed(code),))}
    monkeypatch.setitem(sys.modules, "recompyler.ir.typed_cache", None)
    assert worker._compile_snapshot("test_empty", funcs, {}, sink=pytest.fail) is False


def test_feedback_uses_instruction_boundaries_and_respects_specialization():
    import dis
    from recompyler.ir._adaptive import snapshot_feedback

    code = (lambda x: x + 2).__code__
    offset = next(op.offset for op in dis.get_instructions(code) if op.opname == "BINARY_OP")
    raw = bytearray(code.co_code)
    raw[offset + 2] = dis._all_opmap["BINARY_OP_ADD_INT"]
    # A cache byte or a synthetic hint at an invalid position is not an operation.
    observation = (code, ((1, 0),), raw, (), ((offset + 2, "BINARY_OP_ADD_INT"),))
    functions = {1: (code, (observation,))}
    assert not worker._has_training_input(functions)
    raw[offset] = dis._all_opmap["BINARY_OP_ADD_FLOAT"]
    assert worker._has_training_input(functions)
    feedback = snapshot_feedback(code, raw, ((offset, "BINARY_OP_ADD_INT"),))
    assert feedback[offset] == "BINARY_OP_ADD_FLOAT"
    assert offset + 2 not in feedback


def test_same_code_can_qualify_after_empty_observation():
    def add(x):
        return x + 3

    code = add.__code__
    assert not worker._has_training_input({1: (code, (_observed(code),))})
    for i in range(100):
        add(i)
    trained = (code, ((1, 0),), code._co_code_adaptive)
    assert worker._has_training_input({1: (code, (trained,))})


def _trained(code, locations):
    return code, locations, code._co_code_adaptive, (), (), ()


def _short_reduction(n):
    return sum(i * i for i in range(n))


def _long_steps(n):
    for i in range(n):
        x = i * 3 + 1
        y = i * 2 - x
        yield (x * y + i) ^ (x - y)


def test_short_generator_and_factory_do_not_start_compiler(tmp_path, monkeypatch):
    import dis
    import subprocess

    for _ in range(30):
        _short_reduction(17)
    root = _short_reduction.__code__
    inner = next(c for c in root.co_consts if hasattr(c, "co_code"))
    locations = tuple((2 if op.arg else 1, op.offset) for op in dis.get_instructions(inner)
                      if op.opname == "RESUME")
    obs = (_trained(root, ((1, None),)), _trained(inner, locations))
    funcs = {1: (root, obs)}
    for item in obs:
        assert not worker._has_training_input({1: (root, (item,))})
    monkeypatch.setitem(sys.modules, "recompyler.ir.typed_cache", None)
    assert worker._compile_snapshot("short", funcs, {}, sink=pytest.fail) is False

    source = tmp_path / "dependency.py"
    source.write_text("def f(n): return sum(i*i for i in range(n))")
    task = tmp_path / "123" / "feedback"
    task.parent.mkdir()
    job = {"dependency": (str(source), runner.file_stamp(source), funcs, {})}
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("empty compiler job"))
    worker.publish(str(task), (1, 2, 3), job)
    assert runner._ready(str(tmp_path), (1, 2, 3)) == ((), str(task.parent))
    source.write_text("def f(n): return n")
    assert runner._ready(str(tmp_path), (1, 2, 3)) is None


def test_jump_only_generator_can_later_qualify_on_resume():
    import dis

    list(_long_steps(100))
    code = _long_steps.__code__
    ops = list(dis.get_instructions(code))
    jump = next(op.offset for op in ops if op.opname == "JUMP_BACKWARD")
    resume = next(op.offset for op in ops if op.opname == "RESUME" and op.arg)
    cold = _trained(code, ((4, jump),))
    hot = _trained(code, ((2, resume), (4, jump)))
    assert not worker._has_training_input({1: (code, (cold,))})
    assert worker._has_training_input({1: (code, (hot,))})
    root = _short_reduction.__code__
    assert worker._has_training_input({1: (root, (_trained(root, ((1, None),)), hot))})


def test_short_factory_keeps_bypass_and_loop_entries():
    import dis

    def conditional(n):
        if n > 1:
            return n * 2
        return sum(i for i in range(n))

    def with_loop(n):
        x = sum(i for i in range(n))
        for i in range(n):
            x += i
        return x

    for _ in range(50):
        conditional(10)
        with_loop(10)
    branch = conditional.__code__
    loop = with_loop.__code__
    jump = next(op.offset for op in dis.get_instructions(loop) if op.opname == "JUMP_BACKWARD")
    assert worker._has_training_input({1: (branch, (_trained(branch, ((1, None),)),))})
    assert worker._has_training_input({1: (loop, (_trained(loop, ((1, None), (4, jump))),))})
