"""Membership has boolean value semantics and observes the current collection."""
import ast
import subprocess
import sys

import pytest

from recompyler import _native_closed_frames as closed
from recompyler import _native_programs as programs
from recompyler import _stencil_frames as frames
from recompyler import _stencil_ops as st
from test_native_opcode_worker import worker


CASES = [
    "d = {2: 0, 4: 1}\nprint(2 in d, 0 not in d, 4 not in d, 1 in d)",
    "d = {}\nprint(1 in d, 'a' not in d)",
    "d = {'red': 1, 'blue': 0}\na = d\nprint('blue' in a)\nd.popitem()\nprint('blue' in a)",
    "x = -7\nd = {-3: 8}\nk = x // 3\nif k in d:\n    print(d[k], k)\nelse:\n    print('miss')",
    "x = 22\nd = {8: 3}\nif x % 5 not in d:\n    print('missing')",
    "d = {1: 0}\nprint(True in d, False not in d, '1' in d)",
    "s = {1, 4}\na = s\nprint(3 in a)\ns.add(3)\nprint(3 in a, 1 not in a)",
    "x = 5\nd = {2: x}\nprint(x in {3, 4, 5}, x not in {1, 4, 6})",
    "def has(key, d):\n    return key in d\nd = {'a': 3}\nprint(has('a', d), has('b', d))",
    "d = {1: 2, 3: 4}\nfor i in range(5):\n    if i in d:\n        print(i, d[i])",
    "x = 6\nd = {1: x // 2}\na = [1, d[1]]\nprint(3 in a)\na[1] = 2\nprint(3 in a)",
    "d = {'size': 5}\nx = d['size']\nprint(4 in (x-1, x+1), '4' not in (x-1, x+1))",
    "d = {2: 7}\nx = d[2]\nprint(x in range(-3, x+1), x not in range(x))",
    "d = {'name': 'abc'}\nprint('bc' in d['name'], '' in d['name'], 'ca' not in d['name'])",
    "d = {2: 5}\nx = d[2]\nprint(True in [x-4], x in range(10, -10))",
    "x = -8\nd = {x // 3: 'a', x % 3: 'b'}\nprint(-3 in d, d[1], d)",
    "x = 3\nd = {True: 4, x // 3: 8}\nprint(1 in d, d[True], d)",
    "x = 3\nd = {x // 3: 8, True: 4}\nprint(True in d, d[1], d)",
]


@pytest.mark.parametrize("source", CASES)
def test_closed_membership(source):
    assert programs.lower(ast.parse(source))


@pytest.mark.parametrize("source", CASES)
def test_worker_membership(source, worker, tmp_path):
    engine, env = worker
    path = tmp_path / "membership.py"
    path.write_text(source, encoding="utf8")
    expected = subprocess.check_output([sys.executable, "-I", "-B", path], env=env)
    for route in ("child", "native", "reused"):
        response = engine.run(path, [], timeout=20)
        assert response.route == route
        assert response.returncode == 0 and not response.stderr
        assert response.stdout == expected


@pytest.mark.parametrize("source", [
    "d = {0: 4}\nprint('before')\nprint([] in d)",
    "d = {0: 4}\nx = 1 << 34\nprint(x * x in d)",
    "d = {0: 4}\nx = 0\nprint(1 // x not in d)",
    "class K:\n    def __hash__(self): print('hash'); return 1\nd = {1: 3}\nprint(K() in d)",
    "d = {0: 4}\nprint('first')\nprint(d[2])",
    "x = 1 << 34\nd = {1: x * x}\nprint(0 in [d[1]])",
    "d = {2: 7}\nx = 0\nprint(3 in range(9 // x))",
    "d = {'a': 'abc'}\nprint(1 in d['a'])",
    "x = 1 << 34\nd = {x * x: 3}\nprint(0 in d)",
    "class K:\n    def __eq__(self, key): print('eq'); return False\nd = {1: K()}\nprint(1 in [d[1]])",
])
def test_unsafe_membership_or_subscription_declines(source):
    assert programs.lower(ast.parse(source)) is None


def test_loop_still_emits_runtime_lookup():
    c = closed.Compiler(True, False)
    hit = c.lookup({1: 0}, c.alloc(), contains=True)
    assert type(hit) is frames.Slot and hit not in c.known
    assert st.ST_BR_INE in [row[0] for row in c.rows]
