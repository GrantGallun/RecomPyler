"""The tree rewrite and closed frames must agree on Python call binding."""
import ast
import subprocess
import sys

import pytest

from recompyler import _native_closed_frames as closed
from recompyler import _native_programs as programs
from recompyler import _stencil_frames as frames
from test_native_opcode_worker import worker


CASES = [
    "def f(*, x, y): return x-y\nprint(f(y=2,x=7))\nprint(f(x=5,y=9))",
    "def f(a=3, /, *xs, k=2, **kw): return a, xs, k, kw\nprint(f(a=8,k=4,p=1))\nprint(f(9,3,1,z=2,a=4))",
    "def f(v, *, scale=3): return scale*v\ns={'scale':4}\nprint(f(*(5,),**s), f(2))",
    "def f(x, *, state=[1]):\n    state[0]=state[0]+x\n    return state[0]\nprint(f(2), f(4), f(5,state=[3]))",
    "def mark(x):\n    print(x)\n    return x\ndef f(*, a, b): return a-b\nprint(f(b=mark(4),a=mark(9)))",
    "def mark(x):\n    print('default')\n    return x\ndef f(*, y=mark(7)): return y+1\nprint(f(),f(y=3),f())",
    "class C:\n    def __init__(self, *, value): self.n=value\n    def get(self, *, k=2): return self.n*k\nc=C(value=5)\nprint(c.get(), c.get(k=4))",
    "def g(*, start=4):\n    yield start\n    yield start+1\nit=g(start=8)\nprint(next(it),next(it))",
    "def outer(n):\n    def f(*, k=n+1): return k+n\n    n=7\n    return f()\nd={}\nprint(outer(4))",
    "def f(a, /, *, b, **kw): return a,b,kw\nprint(f(2,a=7,z=5,b=3,y=4))",
    "def f(*xs, flag, **kw): return xs,flag,kw\nprint(f(1,2,**{'b':8,'flag':3,'a':4}))",
    "def f(*, v=None): return v\nd={}\nprint(f(), f(v=5))",
]
INVALID = [
    "def f(*, x): return x\nprint('first')\nprint(f(2))",
    "def f(*, x, y=5): return x\nprint('first')\nprint(f(y=3))",
    "def f(x, *, y): return x\nprint(f(1,x=2,y=3))",
    "def f(x, /, *, k=4): return k\nprint(f(x=1))",
    "def f(x, /, **kw): return kw\nprint(f(x=2))",
    "def f(*, x): return x\nprint(f(x=1,**{'x':3}))",
    "def f(*, x): return x\nprint(f(y=3,x=1))",
    "def f(**kw): return kw\nprint(f(**{1:3}))",
    "def g(*, x): yield x\nit=g()\nprint('after')",
]


@pytest.mark.parametrize("source", CASES)
def test_closed_signature(source):
    assert programs.lower(ast.parse(source))


@pytest.mark.parametrize("source", INVALID)
def test_invalid_signature(source):
    with pytest.raises(TypeError):
        exec(source, {})
    assert programs.lower(ast.parse(source)) is None


@pytest.mark.parametrize("source", CASES)
def test_binding_worker(source, worker, tmp_path):
    engine, env = worker
    path = tmp_path / "calls.py"
    path.write_text(source, encoding="utf8")
    expected = subprocess.check_output([sys.executable, "-I", "-B", path], env=env)
    for route in ("child", "native", "reused"):
        result = engine.run(path, [], timeout=20)
        assert result.route == route
        assert result.returncode == 0 and not result.stderr
        assert result.stdout == expected


def test_unbound_frame_rejects_keyword_layout():
    def f(*, x):
        return x
    with pytest.raises(frames.Decline):
        frames.Frame(frames.Compiler(), frames.Function(f.__code__), [3], 1)
    assert closed.lower(ast.parse("def f(*, x): return x+1\nprint(f(x=4))"))


def test_unrelated_keyword_declaration_cannot_open_single_print():
    prefix = "def adjust(*, x=2): return x+1\n"
    assert programs.lower(ast.parse(prefix + "print(8)")) is None
    assert programs.lower(ast.parse(prefix + "print(adjust() if False else 8)")) is None


def test_fixed_call_uses_evaluated_arguments_directly():
    def f(x, y=2):
        return x + y
    args = [3, 4]
    assert closed.bind(frames.Function(f.__code__), args, {}) is args
