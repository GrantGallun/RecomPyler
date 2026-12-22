"""Watch-only observations must not duplicate source literals in compiler jobs."""
import dis
import marshal
from types import CodeType

import pytest

import _recompyler_run as runner
from recompyler import _instruction_stream as decoder
from recompyler import _run_cache_worker as worker
from recompyler import _run_training as train


pytestmark = pytest.mark.skipif(not decoder._FAST, reason="CPython 3.14 bytecode")


def body(literal):
    source = ("def steps(n):\n    for i in range(n):\n        x = i*i + 3*i + 17\n"
              f"        yield (i ^ x) + x, {literal!r}\n")
    return next(c for c in compile(source, "test.py", "exec").co_consts if type(c) is CodeType)


def record():
    return (1, 2, 3), (), {}, "auto", (), False


def test_constants_do_not_enter_advisory_record(tmp_path):
    task = tmp_path / "feedback"
    sizes = []
    for value in ("q", "q" * 65536):
        code = body(value)
        with task.open("wb") as stream:
            train._write_feedback(stream, record(), [code])
        data = task.read_bytes()
        sizes.append(len(data))
        assert b"q" * 32 not in data
        *header, advice = worker._read(task)
        assert tuple(header) == record()[:3] + (True, (), False)
        assert advice == ((runner._generator_key(code), code.co_flags, code.co_code),)
        assert decoder.pending_generators({}, runner._generator_key, advice) == (runner._generator_key(code),)
        assert worker._read(task, compiler=True) == (*header, ())
    assert sizes[0] == sizes[1]


def test_child_never_decodes_scheduler_tail(tmp_path, monkeypatch):
    task = tmp_path / "feedback"
    source = tmp_path / "helper.py"
    source.write_text("x = 1")
    job = {"helper": (str(source), runner.file_stamp(source), {}, {})}
    payload = record()[:2] + (job,) + record()[3:]
    with task.open("wb") as stream:
        train._write_feedback(stream, payload, [body("unused")])
    with task.open("rb") as stream:
        assert marshal.load(stream)[:-1] == payload
        prefix = stream.tell()
    # A corrupt or missing tail prevents publication, but a child takes
    # only its typed inputs from the first record.
    task.write_bytes(task.read_bytes()[:prefix])
    with pytest.raises(EOFError):
        worker._read(task)
    import sys
    monkeypatch.setattr(sys, "path", list(sys.path))
    calls = []
    monkeypatch.setattr(worker, "_compile_snapshot", lambda name, *a, **k: calls.append(name) or True)
    assert worker.compile_module(str(task), "helper")
    assert calls == ["helper"]
    with task.open("ab") as stream:
        marshal.dump((body("ignored"),), stream)
    with pytest.raises(ValueError):
        worker._read(task)


def test_old_feedback_and_unwatched_bytes(tmp_path):
    code = body("x")
    task = tmp_path / "feedback"
    header = record()
    with task.open("wb") as stream:
        train._write_feedback(stream, header, [])
    assert task.read_bytes() == marshal.dumps(header)
    for payload in (header[:3], header[:5], header):
        task.write_bytes(marshal.dumps(payload))
        assert not worker._read(task)[-1]
    task.write_bytes(marshal.dumps(header + ((code,),)))
    legacy = worker._read(task)[-1]
    assert decoder.pending_generators({}, runner._generator_key, legacy) == (runner._generator_key(code),)
    assert not worker._read(task, compiler=True)[-1]


def reference_step(code):
    ops = list(dis.get_instructions(code))
    loops = [(op.argval, op.offset) for op in ops if op.opname.startswith("JUMP_BACKWARD")]
    lengths = []
    for op in ops:
        if op.opname != "YIELD_VALUE":
            continue
        containing = [(lo, hi) for lo, hi in loops if lo <= op.offset < hi]
        if not containing:
            return None
        lo, hi = max(containing)
        lengths.append(sum(lo <= item.offset <= hi for item in ops))
    return min(lengths, default=None)


def extended(n):
    for i in range(n):
        for j in range(i):
            if j % 3:
                yield (i + j, repr(i))
            yield j * j + 3


def overlapping(n):
    for i in range(n):
        if i % 2:
            yield i
            continue
        for j in range(n):
            if j > i:
                yield j + 1
                continue
            yield i * j + 1
        yield i - 1
    for k in range(n):
        yield k + 2


def partly_outside(n):
    for i in range(n):
        yield i
    yield -1


@pytest.mark.parametrize("code", [
    extended.__code__, overlapping.__code__, partly_outside.__code__,
    compile("def f(n):\n    for i in range(n):\n" +
            "".join(f"        yield i * {i} + 2\n" for i in range(40)),
            "<many>", "exec").co_consts[0],
    (i + 1 for i in ()).gi_code,
    body("long"),
    compile("def f(n):\n    for i in range(n):\n" +
            "".join(f"        v{i} = i + {i+300}\n" for i in range(280)) +
            "        yield v279\n", "<wide>", "exec").co_consts[0],
    compile("def f():\n    yield 5\n", "<outside>", "exec").co_consts[0],
    compile("async def f():\n    yield 5\n", "<async>", "exec").co_consts[0],
])
def test_raw_and_resolved_generator_rules_agree(code):
    expected = reference_step(code)
    assert decoder._generator_step(code) == decoder._generator_step(code.co_code) == expected
    actual = [(x.offset, x.opname, x.arg, x.argval) for x in dis.get_instructions(code)]
    assert list(decoder.instructions(code)) == actual
    key = runner._generator_key(code)
    compact = (key, code.co_flags, code.co_code)
    wanted = (key,) if decoder.generator_entry_eligible(code) else ()
    for cold in ((code,), (compact,), (code, compact)):
        assert decoder.pending_generators({}, runner._generator_key, cold) == wanted
