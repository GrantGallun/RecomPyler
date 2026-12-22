import pytest

from test_native_opcode_worker import worker
from test_native_private_protocols import example, plan


@pytest.mark.parametrize("name", "match_class match_keys positive import_name import_from template invert".split())
def test_supported(name):
    assert plan(example(name))


@pytest.mark.parametrize("name,before,after", [
    ("match_class", "int(index)", "Custom(index)"),
    ("match_class", "int(index)", "int(x=index)"),
    ("match_keys", '"reply": value', '"reply": value, **rest'),
    ("positive", "+(i % 23)", "+[i]"),
    ("import_name", "math as m", "decimal as m"),
    ("import_from", "log as _log", "factorial as _log"),
    ("import_name", "math as m", "math as len"),
    ("import_name", "angle = i", "m = i\n        angle = i"),
    ("import_from", "u = (i", "alias = _log\n        u = (i"),
    ("template", ".interpolations[1].value", ".interpolations[1].conversion"),
    ("template", "i % 17!r:>4", "unknown(i)"),
    ("invert", "~mask", "~1.5"),
])
def test_guarded(name, before, after):
    try:
        assert not plan(example(name).replace(before, after))
    except ValueError:
        pass



@pytest.mark.parametrize("body", [
    "match n:\n        case float(x): return x\n        case int(x): return x + 1\n        case _: return 0",
    "match n:\n        case bool(): return 5\n        case _: return 7",
    "d = {1: n, 2: n+1}\n    match d:\n        case {2: b, 1: a}: return b-a\n        case _: return 0",
    "d = {1: n, 2: n+1}\n    match d:\n        case {1: a, 3: b}: return b-a\n        case _: return 0",
    "d = {1: n}\n    match d:\n        case {1: a, 3: b}: return b-a\n        case _: return 0",
    "d = {1: n}\n    match d:\n        case [a]: return a\n        case {}: return 5",
    "return +True, +n, +(-0.0)",
    "return ~n, ~(-n), ~(n - 17 - 9223372036854775807 - 1)",
    'return t"{n+1} {n+2}".values[0]',
    'return t"{n+1} {n+2}".interpolations[-1].value',
    'return t"{n+1} {n//0}".values[0]',
    "try:\n        if n > 0: raise ValueError\n    except TypeError: return 0",
])
def test_portable(worker, tmp_path, body):
    import subprocess
    import sys
    engine, env = worker
    path = tmp_path / "case.py"
    path.write_text(f"def f(n):\n    {body}\nprint(f(17))")
    expected = subprocess.run([sys.executable, "-I", "-B", path], capture_output=True, env=env)
    for _ in range(3):
        actual = engine.run(path, [], timeout=30)
        assert (actual.returncode, actual.stdout) == (expected.returncode, expected.stdout)
        if expected.returncode:
            assert actual.stderr.splitlines()[-1] == expected.stderr.splitlines()[-1]
        else:
            assert not actual.stderr
    assert actual.route == ("child" if expected.returncode else "reused")


def check_inputs(worker, path, source, requests):
    """Compare stdout and errors, including on the first reuse after a miss."""
    import subprocess
    import sys
    engine, env = worker
    path.write_text(source)
    for value, route in requests:
        args = [str(value)]
        expected = subprocess.run([sys.executable, "-I", "-B", path, *args], capture_output=True, env=env)
        actual = engine.run(path, args, timeout=30)
        assert (actual.returncode, actual.stdout) == (expected.returncode, expected.stdout)
        assert actual.stderr.splitlines()[-1:] == expected.stderr.splitlines()[-1:]
        assert actual.route == route, actual


@pytest.mark.parametrize("early", [False, True])
@pytest.mark.parametrize("subject,pattern", [
    ("[x]", "[v]"), ("(x,)", "(v,)"), ("{1: x}", "{1: v}"), ("{'a': x}", "{'a': v}"),
])
@pytest.mark.parametrize("driver", [
    "print(f(n))", "print(sum(f(i) for i in range(n)))",
    "s=0\nfor i in range(n):\n    s+=f(i)\nprint(s)",
])
def test_numeric_pattern_without_default(worker, tmp_path, subject, pattern, driver, early):
    source = f"""import sys
def f(x):
    match {subject}:
        case {pattern}:
            return v + 3
n = int(sys.argv[1])
{driver}
"""
    if early:
        binding = "n = int(sys.argv[1])\n"
        source = source.replace(binding, "").replace("def f(x):", binding + "def f(x):")
    assert plan(source)
    check_inputs(worker, tmp_path / "pattern.py", source,
                 [(5, "child"), (9, "native"), (0, "reused"), (23, "reused")])


@pytest.mark.parametrize("body", [
    "if n > 0: return n + 4",
    "if n < 1: return None\n    return n - 2",
    "if n < 0: return\n    if n == 0: return None\n    return 0.25 * n",
    "if n > 0: return n % 2 == 1\n    return None",
    "if n > 5: return n - 1\n    if n > 0: return n * 0.5",
    "if n > 5: return n\n    if n == 0: return None\n    return n * 0.25",
    "match {n: 6, 1: n}:\n        case {1: v} if v > 0: return v",
    "match [n]:\n        case [x] if x > 0: return x - 4",
    "for x in range(n):\n        if x > 0: return x + n",
])
def test_optional_result_replays_and_recovers(worker, tmp_path, body):
    source = f"""import sys
def f(n):
    {body}
n = int(sys.argv[1])
print(f(n))
"""
    assert plan(source)
    check_inputs(worker, tmp_path / "optional.py", source,
                 [(3, "child"), (7, "native"), (8, "reused"), (0, "child"), (4, "reused")])


@pytest.mark.parametrize("driver", [
    "s = 0\nfor i in range(n):\n    s += f(i)\nprint(s)",
    "print(sum(f(i) for i in range(n)))",
    "print(any(f(i) for i in range(n)))",
])
def test_late_none_cannot_forward_a_previous_result(worker, tmp_path, driver):
    source = f"""import sys
def f(i):
    if i != 19:
        return i + 7
n = int(sys.argv[1])
{driver}
"""
    assert plan(source)
    late = "reused" if "any(" in driver else "child"
    check_inputs(worker, tmp_path / "late.py", source,
                 [(7, "child"), (14, "native"), (19, "reused"), (20, late), (4, "reused")])
