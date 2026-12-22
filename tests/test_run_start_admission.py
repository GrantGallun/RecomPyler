"""Automatic training should leave later inputs discoverable after brief calls."""
import ctypes

import pytest

from test_typed_run_cli import invoke, wait_for_publication

pytestmark = pytest.mark.skipif(
    not hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative"),
    reason="requires fork native frames",
)


@pytest.fixture
def app(tmp_path, monkeypatch):
    for name in ("JIT", "DEPENDENCIES", "STENCIL_CACHE"):
        monkeypatch.delenv("RECOMPYLER_" + name, raising=False)
    monkeypatch.setenv("RECOMPYLER_ENTRY_STATS", "1")
    script = tmp_path / "work.py"
    script.write_text("""\
import sys

def adjust(x):
    return x * x - 3

def combine(x):
    return (x + 8) ^ x

def total(n):
    result = 0
    for i in range(n):
        result += (i * 3 + 5) ^ 7
    return result

a, b, c = map(int, sys.argv[1:])
answer = 0
for i in range(a):
    answer += adjust(i)
for i in range(b):
    answer += combine(i)
if c:
    answer += total(c)
print(answer)
""")

    def run(a, b=0, c=0):
        args = tuple(map(str, (a, b, c)))
        expected = invoke(tmp_path, script, *args, plain=True)
        result = invoke(tmp_path, "--stats", script, *args)
        assert result.returncode == expected.returncode == 0, result.stderr
        assert result.stdout == expected.stdout
        return result.stderr

    return run


def test_brief_calls_leave_discovery_open(tmp_path, app):
    for count in (15, 16, 17, 63, 23):
        stats = app(count)
        assert (b"training_deferred=1" in stats) == (count >= 16)
        for name in ("feedback", "ready", "use-tier0"):
            assert not list((tmp_path / "cache").rglob(name))
    assert b"training_deferred=" not in app(23, 0, 80000)
    wait_for_publication(tmp_path)
    warm = app(23, 0, 80000)
    assert b"entry='adjust'" in warm
    assert b"entry='total'" in warm or b"layout_hits=" in warm
    app(23)


@pytest.mark.parametrize("a,b", [(64, 16), (16, 64), (65, 17)])
def test_sustained_peer_keeps_both_entries(tmp_path, app, a, b):
    assert b"training_deferred=" not in app(a, b)
    wait_for_publication(tmp_path)
    warm = app(a, b)
    assert b"entry='adjust'" in warm and b"entry='combine'" in warm


@pytest.mark.parametrize("option,value", [("JIT", "0"), ("DEPENDENCIES", "full")])
def test_explicit_policy_retains_original_admission(tmp_path, app, monkeypatch, option, value):
    monkeypatch.setenv("RECOMPYLER_" + option, value)
    assert b"training_deferred=" not in app(16)
    wait_for_publication(tmp_path)
    assert b"entry='adjust'" in app(16)
