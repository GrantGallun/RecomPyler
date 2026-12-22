"""Repeated-script behavior, native guard rechecks and stream handling."""
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("options", [
    ["--repeat", "2", "job.py", "--", "--stats", "--native"],
    ["--jobs", "-", "--native", "--arrays", "--stats", "job.py", "arg"],
    ["--repeat", "3", "--native", "--library-package", "a.b", "--library-package", "c", "job.py"],
    ["--jobs", "jobs.txt", "--state", "local", "--preload-numpy", "job.py"],
    ["--repeat", "1", "--no-jit", "--state", "process", "job.py", "--help"],
    ["--state", "auto", "--repeat", "3", "a job.py", "-b"],
])
def test_quick_session_matches_parser(options, monkeypatch):
    from recompyler import __main__ as cli, _session

    argv = ["session", *options]
    monkeypatch.setattr(_session, "run_session", vars)
    fast = cli.quick_session(argv)
    assert fast is not None
    monkeypatch.setattr(cli, "quick_session", lambda argv: None)
    assert cli.main(argv) == vars(fast)


@pytest.mark.parametrize("options", [
    "--help", "--repeat 0 job", "--repeat 2 --jobs - job", "--jobs",
    "--repeat=1 job", "--repeat 2 --native --no-jit job",
    "--repeat 1 --library-package a job", "--repeat 1 --native --library-package a..b job",
    "--repeat 1 --native --library-package recompyler.ir job",
    "--jobs - --state unknown job", "--jobs - --state process --native job",
    "--repeat 1 --arrays --no-jit job", "--jobs - -- -job", "job",
])
def test_session_defers_nonstandard_and_invalid_arguments(options):
    from recompyler.__main__ import quick_session

    assert quick_session(["session", *options.split()]) is None


def invoke(tmp_path, source, *options, stdin=b"", arguments=()):
    script = tmp_path / "job with spaces.py"
    script.write_bytes(source if isinstance(source, bytes) else source.encode())
    env = dict(os.environ, PYTHON_JIT="0", RECOMPYLER_ARRAY_LOOPS="0",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"),
               PYTHONPATH=os.pathsep.join([str(ROOT / "src"), str(ROOT / ".cache/ir-fork-entry/lib")]))
    return subprocess.run([sys.executable, "-m", "recompyler", "session", *options,
                           script.name, *arguments], cwd=tmp_path, env=env, input=stdin,
                          capture_output=True, timeout=30)


def test_fresh_main_context_process_state_and_shared_imports(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "helper.py").write_text(
        "from contextvars import ContextVar\ncount = 0\nv = ContextVar('v', default=0)\n")
    result = invoke(tmp_path, """
import __main__, sys, os, helper
assert __main__.__dict__ is globals()
assert __name__ == '__main__' and os.path.isabs(__file__)
assert 'seen' not in globals() and helper.v.get() == 0
assert 'RP_SESSION_TEST_MARKER' not in os.environ
assert sys.path[0] == os.getcwd()
assert sys.argv == ['job with spaces.py', '--seed', '7']
seen = True
helper.v.set(2)
helper.count += 1
print(helper.count)
os.environ['RP_SESSION_TEST_MARKER'] = '1'
os.chdir('sub')
sys.path.clear()
sys.argv.clear()
sys.stdout = None
raise SystemExit(0)
""", "--repeat", "3", arguments=("--seed", "7"))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [b"1", b"2", b"3"]


def test_session_skips_unchanged_environment_decoding(monkeypatch):
    from recompyler._session import _run_one

    if type(os.environ) is not getattr(os, "_Environ", None):
        pytest.skip("requires CPython's environment mapping")
    decoded = []
    decode = os.environ.decodevalue
    monkeypatch.setattr(os.environ, "decodevalue", lambda value: decoded.append(1) or decode(value))
    _run_one(compile("pass", "app.py", "exec"), "app.py", [], False, False)
    assert not decoded


def test_session_restores_environment_on_exception(monkeypatch):
    from recompyler._session import _run_one

    monkeypatch.setenv("RP_KEEP", "previous-\u03bb")
    monkeypatch.setenv("RP_REMOVE", "present")
    monkeypatch.setenv("RP_EMPTY", "")
    monkeypatch.delenv("RP_ADDED", raising=False)
    original = os.environ
    code = compile("""
import os
os.environ["RP_KEEP"] = "changed"
del os.environ["RP_REMOVE"]
del os.environ["RP_EMPTY"]
os.environ["RP_ADDED"] = "new"
os.environ = {}
raise RuntimeError("job failed")
""", "app.py", "exec")
    with pytest.raises(RuntimeError, match="job failed"):
        _run_one(code, "app.py", [], False, False)
    assert os.environ is original
    assert original["RP_KEEP"] == "previous-\u03bb"
    assert original["RP_REMOVE"] == "present"
    assert original["RP_EMPTY"] == ""
    assert "RP_ADDED" not in original
    # A child inherits the real process environment, not the mapping alone.
    subprocess.run([sys.executable, "-I", "-S", "-c", """
import os
assert os.environ["RP_KEEP"] == "previous-\\u03bb"
assert os.environ["RP_REMOVE"] == "present"
assert "RP_ADDED" not in os.environ
"""], check=True)


def test_session_handles_replacement_environment_mapping(monkeypatch):
    from recompyler._session import _run_one

    replacement = {"RP_FIRST": "prior"}
    monkeypatch.setattr(os, "environ", replacement)
    code = compile("import os; os.environ.clear(); os.environ['RP_OTHER'] = 'x'", "app.py", "exec")
    _run_one(code, "app.py", [], False, False)
    assert os.environ is replacement and replacement == {"RP_FIRST": "prior"}


def test_job_file_and_binary_output(tmp_path):
    jobs = tmp_path / "inputs.jsonl"
    jobs.write_bytes(b'["a b"]\n\n["\\u03bb"]\n[]')
    result = invoke(tmp_path, """
import sys
sys.stdout.buffer.write(('|'.join(sys.argv[1:])).encode() + b'\\x00')
""", "--jobs", str(jobs), arguments=("--flag",))
    assert result.returncode == 0, result.stderr
    assert result.stdout == b"--flag|a b\x00--flag|\xce\xbb\x00--flag\x00"


@pytest.mark.parametrize("mode", ["--native", "--no-jit"])
def test_fixed_repeat_only_collects_between_requests(tmp_path, mode):
    result = invoke(tmp_path, """
import gc
gc.disable()
def observe(phase, info):
    if phase == 'start' and info['generation'] == 0:
        print("collected")
if not any(getattr(f, '__name__', None) == 'observe' for f in gc.callbacks):
    gc.callbacks.append(observe)
def add(items):
    n = 0
    for x in items:
        if x is not None:
            n += x
    return n
print(add([1, None, 2]))
""", "--repeat", "2", mode)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [b"3", b"collected", b"3"]


def test_stream_input_reserved_and_compiled_once(tmp_path):
    result = invoke(tmp_path, """
import sys
assert not sys.stdin.read()
print(sys.argv[1])
with open(__file__, "w") as out:
    out.write("raise AssertionError")
""", "--jobs", "-", stdin=b'["one"]\n["two"]\n')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [b"one", b"two"]


@pytest.mark.parametrize("bad", [b'{"arg":2}', b'[true]', b'not json', b'["\\u0000"]', b'"\xff"'])
def test_invalid_request_stops_at_correct_line(tmp_path, bad):
    result = invoke(tmp_path, "print(1)", "--jobs", "-", stdin=b"[]\n\n" + bad + b"\n[]\n")
    assert result.returncode == 2
    assert b"line 3" in result.stderr and result.stdout.splitlines() == [b"1"]


@pytest.mark.parametrize("options", [(), ("--repeat", "0"), ("--repeat", "1", "--jobs", "-"),
                                     ("--jobs", "missing"), ("--arrays", "--no-jit", "--repeat", "1")])
def test_invalid_arguments_do_not_run(tmp_path, options):
    result = invoke(tmp_path, "print('unexpected')", *options)
    assert result.returncode == 2 and not result.stdout


@pytest.mark.parametrize("failure,status", [("raise SystemExit(17)", 17), ("raise ValueError('oops')", 1)])
def test_fail_fast(tmp_path, failure, status):
    result = invoke(tmp_path, "import sys\nprint(sys.argv[1])\nif sys.argv[1]=='b': " + failure,
                    "--jobs", "-", stdin=b'["a"]\n["b"]\n["c"]\n')
    assert result.returncode == status
    assert result.stdout.splitlines() == [b"a", b"b"]
    if status == 1:
        assert b"job with spaces.py" in result.stderr and b"ValueError: oops" in result.stderr


def test_source_encoding(tmp_path):
    result = invoke(tmp_path, b"# coding: latin-1\nprint(ord('\xe9'))", "--repeat", "2")
    assert result.returncode == 0 and result.stdout.splitlines() == [b"233", b"233"]


@pytest.mark.skipif(not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"), reason="fork required")
def test_array_jobs_recheck_live_values_and_fallback(tmp_path):
    pytest.importorskip("numpy")
    source = """
import sys, numpy as np
assert np.geterr()['invalid'] == 'warn'
x = np.linspace(0.05, 0.95, int(sys.argv[1]))
for i in range(64):
    x = 3.72 * x * (1.0 - x)
sys.stdout.buffer.write(x.tobytes())
np.seterr(invalid='raise')
"""
    rows = b"".join(json.dumps([str(size)]).encode() + b"\n" for size in (65537, 128, 70001))
    expected = invoke(tmp_path, source, "--no-jit", "--jobs", "-", stdin=rows)
    run = invoke(tmp_path, source, "--arrays", "--stats", "--jobs", "-", stdin=rows)
    assert run.returncode == expected.returncode == 0, run.stderr
    assert len(expected.stdout) == (65537 + 128 + 70001) * 8
    assert run.stdout == expected.stdout
    assert run.stderr.count(b"numpy_loop=") == 2
    assert b"job=2 array_loops=0" in run.stderr
    assert b"job=3 array_loops=1" in run.stderr


@pytest.mark.parametrize("package", [True, False])
def test_local_resets_helpers_and_nested_modules(tmp_path, package):
    pkg = tmp_path / "my_project"
    pkg.mkdir()
    if package:
        (pkg / "__init__.py").write_text("from . import counter\n")
    (pkg / "counter.py").write_text("value = 0\n")
    (tmp_path / "another.py").write_text("value = 0\n")
    result = invoke(tmp_path, """
import another, os
from my_project import counter
another.value += 1
counter.value += 1
print(os.getpid(), another.value, counter.value)
""", "--repeat", "4", "--state", "local")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert len(lines) == 4 and len(set(lines)) == 1
    assert lines[0].endswith(b" 1 1")


def test_local_keeps_external_dependencies_and_imports_once(tmp_path):
    external = tmp_path / "site-packages"
    external.mkdir()
    (external / "retained.py").write_text("x = 0\n")
    result = invoke(tmp_path, """
import os, sys
sys.path.insert(0, os.path.abspath('site-packages'))
import retained
retained.x += 1
print(retained.x)
""", "--repeat", "3", "--state", "local")
    assert result.returncode == 0 and result.stdout.splitlines() == [b"1", b"2", b"3"]


def test_process_resets_globals_and_finishes_handlers_before_next_input(tmp_path):
    result = invoke(tmp_path, """
import atexit, sys, os
assert not hasattr(sys, '_job_marker')
assert not sys.stdin.read()
sys._job_marker = 1
print(sys.argv, os.getpid(), flush=True)
atexit.register(print, 'exit', sys.argv[-1])
""", "--jobs", "-", "--state", "process", "--no-jit",
                    arguments=("--option",), stdin=b'["a"]\n["b"]\n')
    assert result.returncode == 0, result.stderr
    a, done_a, b, done_b = result.stdout.splitlines()
    assert a.startswith(b"['job with spaces.py', '--option', 'a']")
    assert b.startswith(b"['job with spaces.py', '--option', 'b']")
    assert (done_a, done_b) == (b"exit a", b"exit b")


def test_mixed_jobs_keep_parent_state_and_binary_order(tmp_path):
    result = invoke(tmp_path, """
import sys
sys._counter = getattr(sys, '_counter', 0) + 1
sys.stdout.buffer.write(bytes([sys._counter, int(sys.argv[-1]), 0]))
""", "--jobs", "-", "--stats", stdin=b'["10"]\n{"state":"process","args":["20"]}\n["30"]\n')
    assert result.returncode == 0, result.stderr
    assert result.stdout == bytes([1,10,0, 1,20,0, 2,30,0])
    assert b"job=2 state=process status=0" in result.stderr


def test_process_failure_stops_stream_without_replay(tmp_path):
    result = invoke(tmp_path, """
import sys
print(sys.argv[1])
if sys.argv[1]=='b': raise SystemExit(23)
""", "--jobs", "-", stdin=b'["a"]\n{"state":"process","args":["b"]}\n["c"]\n')
    assert result.returncode == 23 and result.stdout.splitlines() == [b"a", b"b"]


@pytest.mark.parametrize("row", [b'{"state":"shared","args":[]}', b'{"state":"local","args":[]}',
                                 b'{"state":"process","args":[10]}', b'{"state":"process","args":[],"other":1}'])
def test_requested_isolation_cannot_be_downgraded(tmp_path, row):
    result = invoke(tmp_path, "print(1)", "--jobs", "-", "--state", "process", stdin=row)
    assert result.returncode == 2 and result.stdout == b""


def test_preload_imports_before_jobs_and_reports_ready(tmp_path):
    pytest.importorskip("numpy")
    result = invoke(tmp_path, "import sys; print('numpy' in sys.modules)", "--state", "local",
                    "--preload-numpy", "--stats", "--repeat", "2")
    assert result.returncode == 0 and result.stdout.splitlines() == [b"True", b"True"]
    assert result.stderr.index(b"session=ready") < result.stderr.index(b"job=1")


def test_preload_does_not_execute_local_shadow(tmp_path):
    (tmp_path / "numpy.py").write_text("print('unexpected')")
    result = invoke(tmp_path, "print('unexpected')", "--preload-numpy", "--jobs", "-")
    assert result.returncode == 2 and result.stdout == b""
    assert b"script-local" in result.stderr


def test_preload_incompatible_with_process(tmp_path):
    result = invoke(tmp_path, "print('unexpected')", "--preload-numpy", "--repeat", "1", "--state", "process")
    assert result.returncode == 2 and result.stdout == b""


def test_auto_routes_in_request_order_and_honors_process_override(tmp_path):
    (tmp_path / "mycounter.py").write_text("value = 0")
    source = """
import sys
if sys.argv[1] == 'close':
    import atexit
    atexit.register(print, 'finished')
if sys.argv[1] == 'counter':
    import mycounter
    mycounter.value += 1
    print(mycounter.value)
print(sys.argv[1])
"""
    rows = b'["simple"]\n["counter"]\n["close"]\n["counter"]\n{"state":"process","args":["simple"]}\n'
    run = invoke(tmp_path, source, "--state", "auto", "--stats", "--jobs", "-", stdin=rows)
    assert run.returncode == 0, run.stderr
    assert run.stdout.splitlines() == [b"simple", b"1", b"counter", b"close", b"finished",
                                      b"1", b"counter", b"simple"]
    logs = [line for line in run.stderr.splitlines() if line.startswith(b"[recompyler] job=")]
    assert [line.split(b"state=")[1].split()[0] for line in logs] == [
        b"shared", b"local", b"process", b"local", b"process"]
    assert b"reason=explicit" in logs[-1]


def test_auto_does_not_replay_external_effects(tmp_path):
    source = "with open('writes.txt', 'a') as out:\n    out.write('!')"
    run = invoke(tmp_path, source, "--state", "auto", "--stats", "--repeat", "3")
    assert run.returncode == 0, run.stderr
    assert run.stderr.count(b"state=process status=0") == 3
    assert (tmp_path / "writes.txt").read_text() == "!!!"
