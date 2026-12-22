"""Verify cold planning, diagnostics and recovery in clean interpreters."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_cold_declines_and_recovery(tmp_path):
    # Other tests may already have imported the compiler. Observe a clean
    # interpreter and capture recipe bytes before their platform-specific seal.
    code = f"""
import os
import sys
from _sha2 import sha256
sys.path[:0] = {[str(ROOT / 'src'), str(ROOT / 'tools')]!r}
from _native_run import prepare
from recompyler import _stencil_cache

class Adapter:
    def run_cache_build(self):
        return True

os.environ['RECOMPYLER_LIBRARY_CACHE'] = os.getcwd()
os.environ.pop('PYTHONNOUSERSITE', None)
records = []
def publish(adapter, path, key, payload, *, retain):
    records.append((key, payload, retain))
    return True
_stencil_cache._publish_recipe = publish

def attempt(source):
    with open('app.py', 'wb') as script:
        script.write(source)
    return prepare(Adapter(), 'app.py', b'abi', handles)

handles = []
compiler = 'recompyler._stencil_compile'
assert compiler not in sys.modules
assert not attempt(b'import local_dependency\\nprint(1)')
assert not records
for source in (b'import os\\nprint(os.name)', b'print(1, flush=True)\\nprint(2)',
               b'import sys\\nprint(int(sys.argv[17]))'):
    assert not attempt(source)
    assert records.pop() == (sha256(b'abi' + source).digest(), b'\\0', None)
    assert compiler not in sys.modules

source = b'import sys\\ndef square(x): return x*x\\nprint(square(int(sys.argv[1])))'
assert attempt(source)
assert compiler in sys.modules
key, payload, retained = records.pop()
assert key == sha256(b'abi' + source).digest() and len(payload) > 16
assert retained is handles
"""
    subprocess.run([sys.executable, "-I", "-S", "-B", "-c", code],
                   cwd=tmp_path, check=True, timeout=20)


def test_cold_warning_scope_and_fallback(tmp_path):
    # Test both parser and compiler diagnostics before any warning helpers
    # have been imported. Recheck inside application-owned warning scopes.
    code = r"""
import _warnings, sys
from _native_run import prepare
class Adapter:
    def run_cache_build(self):
        return True

def diagnostics():
    result = []
    for source in (r"print('\q')", "print(1 is 2)"):
        with open("app.py", "w") as out:
            out.write(source)
        try:
            prepare(Adapter(), "app.py", b"abi")
        except SyntaxError as exc:
            result.append((exc.msg, exc.lineno, exc.offset))
        else:
            raise AssertionError("planner suppressed a syntax warning")
    return result

context = _warnings._warnings_context
assert "warnings" not in sys.modules
before = _warnings.filters[:]
cold = diagnostics()
assert _warnings.filters == before
if not sys.flags.context_aware_warnings:
    assert context.get(None) is None
    assert "warnings" not in sys.modules and "_py_warnings" not in sys.modules

import warnings
with warnings.catch_warnings(record=True) as shown:
    warnings.simplefilter("always")
    prior = context.get(None)
    filters = warnings.filters
    assert diagnostics() == cold and not shown
    assert context.get(None) is prior and warnings.filters is filters
    compile("print(1 is 2)", "app.py", "exec")
    assert len(shown) == 1 and shown[0].category is SyntaxWarning
"""
    paths = [str(ROOT / "src"), str(ROOT / "tools")]
    code = f"import sys\nsys.path[:0] = {paths!r}\n" + code
    for mode in (0, 1):
        subprocess.run([sys.executable, "-I", "-S", "-B", "-X",
                        f"context_aware_warnings={mode}", "-c", code],
                       cwd=tmp_path, check=True, timeout=20)


def test_launcher_preserves_warning_diagnostics(tmp_path):
    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires release launcher")
    python = Path(launcher).resolve().parent / "runtime/python.exe"
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "cache"))
    script = tmp_path / "check.py"
    for source in (r"print('\q')", "print(1 is 2)", "import warnings\nwarnings.warn('visible')"):
        script.write_text(source)
        expected = subprocess.run([python, script], env=env, capture_output=True, check=True, timeout=20)
        assert expected.stderr
        for attempt in range(2):
            result = subprocess.run([launcher, "run", "--native", script], env=env,
                                    capture_output=True, check=True, timeout=20)
            assert (result.stdout, result.stderr) == (expected.stdout, expected.stderr), attempt
