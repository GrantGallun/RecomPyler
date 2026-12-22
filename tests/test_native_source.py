"""Cold source planning must work before a Python DLL can be loaded."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.fixture
def launch(tmp_path):
    release = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not release:
        pytest.skip("requires the Windows release")
    isolated = tmp_path / "alone"
    isolated.mkdir()
    exe = isolated / "runner.exe"
    shutil.copy2(release, exe)
    path = tmp_path / "script.py"
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "_RECOMPYLER", "RECOMPYLER"))}
    env["RECOMPYLER_LIBRARY_CACHE"] = str(tmp_path / "session/cache")

    def run(src, *args, mode="alone", settings=None):
        path.write_bytes(src.encode())
        cmd = ([sys.executable, "-I", "-S", "-B"] if mode == "stock" else
               [exe if mode == "alone" else release, "run", "--native", "--stats"])
        return subprocess.run([*cmd, path, *map(str, args)], cwd=tmp_path, env=env | (settings or {}),
                              capture_output=True, timeout=20)
    return run


def _same(actual, stock):
    assert actual.stdout == stock.stdout
    assert actual.returncode == stock.returncode == 0, actual.stderr


def _cold(launch, src, *args):
    first = launch(src, *args)
    _same(first, launch(src, *args, mode="stock"))
    assert b"frontend=source" in first.stderr and b"mode=native-cold" in first.stderr
    return first


@pytest.mark.parametrize("src", [
    "print(-83//6*7-10 % -7 + (15 ^ 7 | 1 & 9))",
    "x=1\ny=-7\nx<<=3\nx*=y\nx>>=1\nprint(x+y)",
    "x=6\nfor x in range(-2):\n    x+=8\nprint(x)",
    "x=2\ny=9\nfor x in range(x,y):\n    y-=1\nprint(x+y)",
    "def add(x,y):\n    x+=y\n    return x\nx=4\nprint(x+add(add(1,x),x))",
    "def run():\n    a=0\n    for i in range(4):\n        a+=i\n    return a\nprint(run())",
    "v = 17\r\n\r\nfor i in range(3):\r\n    v += i\r\nprint(v)\r\n",
])
def test_ordinary_integer_source(launch, src):
    _cold(launch, src)
    second = launch(src)
    _same(second, launch(src, mode="stock"))
    assert b"mode=native-run" in second.stderr and b"frontend=source" not in second.stderr


NESTED = """\
import sys
def term(a,b):
    return (a * b) ^ (a + 7)
def collect(n,x):
    s=x
    for i in range(-2,n):
        for j in range(i,n):
            s+=term(i,j)
    return s
print(collect(int(sys.argv[1]),int(sys.argv[2])))
"""


def test_changed_inputs_and_twice_revalidated_recipe(launch, tmp_path):
    _cold(launch, NESTED, 6, 3)
    cache = tmp_path / "session/cache/native-run"
    recipe, = cache.iterdir()
    blob = recipe.read_bytes()
    for n in (-2, 0, 10):
        result = launch(NESTED, n, -11)
        _same(result, launch(NESTED, n, -11, mode="stock"))
        assert b"mode=native-run" in result.stderr
    assert blob == recipe.read_bytes()
    recipe.write_bytes(blob[:-1] + bytes([blob[-1] ^ 1]))
    _cold(launch, NESTED, 13, 2)
    _cold(launch, NESTED.replace("a + 7", "a - 7"), 13, 2)
    assert len(list(cache.iterdir())) == 2


@pytest.mark.parametrize("arg", ["1_000", 2**40, 2**100, -2**63])
def test_runtime_decline_is_not_a_source_rejection(launch, arg):
    src = "import sys\nx=int(sys.argv[1])\nprint(x*x)"
    result = launch(src, arg, mode="package")
    _same(result, launch(src, arg, mode="stock"))
    assert b"frontend=source" in result.stderr and b"mode=native-" not in result.stderr
    warm = launch(src, -9)
    assert warm.stdout.strip() == b"81" and b"mode=native-run" in warm.stderr


def test_error_after_iterations_falls_back_once(launch):
    src = "import sys\nx=int(sys.argv[1])\ns=2\nfor i in range(6):\n    s+=7//(x-i)\nprint(s)"
    result = launch(src, 4, mode="package")
    assert b"frontend=source" in result.stderr and b"mode=native-" not in result.stderr
    assert result.returncode and not result.stdout
    assert result.stderr.count(b"ZeroDivisionError:") == 1
    _same(launch(src, 7), launch(src, 7, mode="stock"))


def _nested_blocks(n):
    return ("s=1\n" + "".join(" " * i + "for j in range(1):\n" for i in range(n)) +
            " " * n + "s+=1\nprint(s)")


@pytest.mark.parametrize("src", [
    "print(1)\nprint(2)",
    "print = lambda v: None\nprint(7)",
    "def f(x):\n    return x+3\nprint(f(x=5))",
    "x=6\ndef f():\n    return x\nprint(f())",
    "def f(a):\n    return a\nprint(3)",
    "n=7\nfor j in range(n):\n    x=j\nprint(x)",
    "x=1\nfor i in range(2):\n\tx+=i\nprint(x)",
    "x=1\n# coding: utf-8\nprint(x)",
    "print(" + "(" * 35 + "2" + ")" * 35 + ")",
    "v=2\n" * 550 + "print(v)",
    _nested_blocks(21),
])
def test_unproven_source_reaches_prior_path(launch, src):
    result = launch(src, mode="package")
    assert b"frontend=source" not in result.stderr
    _same(result, launch(src, mode="stock"))


@pytest.mark.parametrize("src,error", [
    ("def f(x,x):\n    return x\nprint(f(2,3))", b"SyntaxError"),
    ("print(01)", b"SyntaxError"),
    ("def broken(x):\n  x=1\n   return x\nprint(broken(3))", b"IndentationError"),
    ("__builtins__=0\ndef f():\n    for i in range(1):\n        i+=1\n    return 2\nprint(f())", b"TypeError"),
    ("for x in range(0):\n    a=7\nprint(a)", b"NameError"),
    (_nested_blocks(22), b"SyntaxError"),
])
def test_binding_and_syntax_failures(launch, src, error):
    actual = launch(src, mode="package")
    stock = launch(src, mode="stock")
    assert actual.returncode and stock.returncode and not actual.stdout and not stock.stdout
    assert error in actual.stderr and error in stock.stderr
    assert b"frontend=source" not in actual.stderr


@pytest.mark.parametrize("key,value", [("RECOMPYLER_STENCIL_CACHE", "0"), ("PYTHONPATH", ".")])
def test_disabled_native_launch(launch, key, value):
    result = launch("print(17)", mode="package", settings={key: value})
    assert result.returncode == 0 and result.stdout.strip() == b"17"
    assert b"frontend=source" not in result.stderr and b"mode=native-" not in result.stderr


@pytest.mark.parametrize("suffix", [
    "print()", "print(sep='-')", "print(None)", "print()\nprint(a)", "print(a)\nprint()",
])
def test_empty_capture_is_distinct_from_none(launch, suffix):
    src = "a=1\nfor i in range(-1,7):\n    a+=i*3\n" + suffix
    stock = launch(src, mode="stock")
    fresh = launch(src, mode="package")
    _same(fresh, stock)
    assert b"mode=native-cold" in fresh.stderr
    repeat = launch(src)
    _same(repeat, stock)
    assert b"mode=native-run" in repeat.stderr


@pytest.mark.parametrize("source", [
    "a=list(range(-2,8))\nprint(a[-1]+a[0]+sum(a))",
    "a=tuple(range(8,2,-2))\nprint(len(a)*max(a)-min(a))",
    "x=7\na=[x*x for x in range(x)]\nprint(x+sum(a[1:-1]))",
    "a=[k+4 for k in range(3)]\nprint(sum(3*a)+len(a*-3))",
    "xs=tuple(i-2 for i in range(7))\nprint(all(xs) | any(xs[:0]))",
    "xs=list(2*j for j in range(4))\nprint(any(xs[1:]))",
    "xs=list(range(4))\nprint(all(xs[3:2]))",
    "xs=list(range(4))\nprint(sum(xs[::1]))",
    "a=list(range(7))\nprint(sum(a[1:][1:]))",
    "a=list(range(10))\ni=4\nv=a[i:i+2]\ni+=2\nprint(sum(v)+len(v))",
    "def f(xs,b):\n    return xs[b:-1]\nprint(sum(f(list(range(10)),3)))",
    "def f(xs):\n    t=0\n    for n in xs:\n        t+=n*n\n    return t\n"
    "a=list(range(-8,10))\nprint(f(a[2:9])+f(a[-8:])+f(a))",
    "k=11\nt=0\nfor k in list(range(-4)):\n    t+=k\nprint(k+t)",
    "n=5\nt=0\nfor i in range(n):\n    w=[i*j for j in range(i)]\n    t+=sum(w)\nprint(t)",
    "t=0\nfor n in list(range(1,9)):\n    t+=all(tuple(range(n)))\nprint(t)",
])
def test_read_only_integer_sequences(launch, source):
    _cold(launch, source)
    repeat = launch(source)
    _same(repeat, launch(source, mode="stock"))
    assert b"mode=native-run" in repeat.stderr


@pytest.mark.parametrize("op", ["sum", "len", "all", "any", "min", "max"])
def test_bounds_and_guard_replay(launch, op):
    src = ("import sys\na=[i-3 for i in range(8)]\n"
           "lo=int(sys.argv[1])\nhi=int(sys.argv[2])\nv=a[lo:hi]\n"
           f"print({op}(v))")
    _cold(launch, src, 1, -1)
    for lo, hi in [(-100, 90), (-2, -5), (1, 1), (-2**63, 2**63-1), (2, 7)]:
        stock = launch(src, lo, hi, mode="stock")
        run = launch(src, lo, hi, mode="package")
        if stock.returncode:
            assert run.returncode and not run.stdout and b"ValueError" in run.stderr
            assert b"mode=native-" not in run.stderr
        else:
            _same(run, stock)
            assert b"mode=native-run" in run.stderr


@pytest.mark.parametrize("expr", [
    "a", "a+a", "a[1:]*3",
    "sum(a, 8)", "max(a, default=0)", "sum(x for x in a if x)",
])
def test_unsupported_sequence_expression_declines(launch, expr):
    src = f"a=list(range(7))\nprint({expr})"
    actual = launch(src, mode="package")
    assert b"frontend=source" not in actual.stderr
    _same(actual, launch(src, mode="stock"))


@pytest.mark.parametrize("source", [
    "x=7\nimport sys\nprint(x+int(sys.argv[1]))",
    "def f(n):\n    return n*n\nimport sys\nprint(f(int(sys.argv[1])))",
    "def read():\n    return int(sys.argv[1])\n"
    "def use():\n    return read()*3\nimport sys\nprint(use())",
    "a=0\nfor i in range(5):\n    a+=i\nimport sys\nimport sys\nprint(a*int(sys.argv[1]))",
    "def add(n):\n    return n+2\nx=add(6)\nimport sys\n"
    "n=int(sys.argv[1])\nimport sys\nprint(add(n)+x)",
])
def test_module_import_in_execution_order(launch, source):
    _cold(launch, source, 8)
    for n in (-7, 0, 111):
        result = launch(source, n)
        _same(result, launch(source, n, mode="stock"))
        assert b"mode=native-run" in result.stderr


@pytest.mark.parametrize("source", [
    "def read():\n    return int(sys.argv[1])\nx=read()\nimport sys\nprint(x)",
    "x=int(sys.argv[1])\nimport sys\nprint(x)",
    "def read():\n    import sys\n    return int(sys.argv[1])\nprint(read())",
    "def read(sys):\n    return int(sys.argv[1])\nimport sys\nprint(read(2))",
    "def read():\n    x=int(sys.argv[1])\n    sys=0\n    return x\nimport sys\nprint(read())",
    "a=1\nimport sys as s\nprint(int(s.argv[1]))",
    "sys=7\nimport sys\nprint(int(sys.argv[1]))",
    "import sys\nsys=1\nprint(int(sys.argv[1]))",
    "import sys\nint=3\nprint(int(sys.argv[1]))",
    "for j in range(1):\n    import sys\nprint(int(sys.argv[1]))",
])
def test_import_order_and_binding_declines(launch, source):
    stock = launch(source, 5, mode="stock")
    actual = launch(source, 5, mode="package")
    assert b"frontend=source" not in actual.stderr
    assert (actual.returncode, actual.stdout) == (stock.returncode, stock.stdout)
    if stock.returncode:
        assert stock.stderr.splitlines()[-1].split(b":")[0] in actual.stderr


@pytest.mark.parametrize("expr", [
    "sum(a[::2])", "sum(a[::-1])", "sum(a[::])", "max(a[12::-2])",
    "min(a[-99:99:4])", "len(a[None:None:None])", "len(a[::-3][::-1])",
    "all(a[2:0:-1])", "any(a[2:0:1])", "a[::-3][-2]", "a[::-3][1:][-1]",
    "sum(i*i for i in a[::-3])", "sum([i+3 for i in a[-2::-2]])",
    "sum(tuple(a[::-4])[::-2])", "list(a[2:])[2]", "tuple(a[1:-1:3])[1]",
    "sum(a[::3][::-1][1:9:2])", "sum(a[None:-1:-1])", "len(a[3::1+2])",
])
def test_signed_views_in_consumers(launch, expr):
    _cold(launch, f"a=list(range(-4,15))\nprint({expr})")


@pytest.mark.parametrize("body", [
    "print(sum(v)+len(v))", "print(sum(v[::-2]))", "print(max(v))", "print(v[-1])",
    "s=0\nfor i in v:\n    s+=i\nprint(s)",
    "s=1\nfor i in v:\n    s+=i*i\nprint(s)",
])
def test_changed_stride_captures_bounds_and_replays(launch, body):
    src = ("def clip(a,x,y,s):\n    return a[x:y:s]\nimport sys\n"
           "b=int(sys.argv[1])\ne=int(sys.argv[2])\nd=int(sys.argv[3])\n"
           "v=clip(tuple(range(-9,24)),b,e,d)\nb=3\ne=9\nd=0\n" + body)
    _cold(launch, src, -1, -25, -3)
    for args in [(3, 31, 2), (-7, 3, 0), (-2**63, 2**63-1, 2**63-1),
                 (2**63-1, -2**63, -2**63), (-11, 9, 5), (8, 8, -4), (27, -29, -2)]:
        actual = launch(src, *args, mode="package")
        stock = launch(src, *args, mode="stock")
        if stock.returncode:
            assert actual.returncode and not actual.stdout and b"mode=native-" not in actual.stderr
            assert stock.stderr.splitlines()[-1] in actual.stderr
        else:
            _same(actual, stock)
            assert b"mode=native-run" in actual.stderr


@pytest.mark.parametrize("expr", ["a[None]", "sum(None)", "len(None)", "None[0]", "1+None",
                                  "sum(a[::a])", "len(a[a:])", "len(a[::None*2])"])
def test_none_and_invalid_bounds_cannot_become_values(launch, expr):
    src = f"a=list(range(5))\nprint({expr})"
    actual = launch(src, mode="package")
    assert actual.returncode and not actual.stdout and b"TypeError" in actual.stderr
    assert b"frontend=source" not in actual.stderr


def test_stateful_periods_do_not_scale_or_lose_their_position(launch):
    src = ("import sys\nn=int(sys.argv[1])\ncount=int(sys.argv[2])\n"
           "a=[list(range(i,i+6)) for i in range(n)]\n"
           "s=3\nfor row in a*count:\n    s=(s*7+row[s%6])%107\nprint(s)")
    _cold(launch, src, 5, 7)
    for args in [(0, 2**62), (3, -2), (7, 0), (1, 6), (8, 9)]:
        _same(launch(src, *args), launch(src, *args, mode="stock"))


@pytest.mark.parametrize("source", [
    "xs=[list(range(i)) for i in range(7)]\nprint(len(xs[0])+sum(xs[-1])+xs[2][-1])",
    "xs=tuple([j*i for j in range(i)] for i in range(8,1,-2))\nprint(xs[-2][1])",
    "xs=[[j+2*i for j in range(i,7)] for i in range(5)]\n"
    "a=xs[1][1:-1]\nb=xs[-1]\nprint(a[-1]+b[0]+sum(a[-8:4]))",
    "def f(i):\n    return tuple(range(i,2*i))\n"
    "t=0\nfor n in range(8):\n    rows=[f(k) for k in range(n)]\n"
    "    for row in rows:\n        t+=sum(row)\nprint(t)",
    "a=[tuple(range(i+9)) for i in range(3)]\nb=3*a\nc=b[-4]\n"
    "print(len(b)+len(a)+sum(c[1:][-4:-1]))",
    "a=list(range(11))\nb=[i*i for i in a]\nc=tuple(i-1 for i in b[2:6])\n"
    "print(sum(c)+sum(b)+sum(a))",
    "k=5\nr=range(k,-7,-2)\nk=0\nprint(sum(i*i for i in r)+sum(list(r))+len(r))",
    "xs=[list(range(i,i+5)) for i in range(3)]\n"
    "s=2\nfor row in xs*7:\n    for x in row:\n        s+=x\nprint(s)",
    "xs=[tuple(range(i)) for i in range(2,8)]\n"
    "s=0\nfor row in xs:\n    s+=sum(x*x for x in row)\nprint(s)",
])
def test_private_rows_and_composed_views(launch, source):
    _cold(launch, source)
    _same(launch(source), launch(source, mode="stock"))


@pytest.mark.parametrize("body", [
    "s+=sum(r[1:-1])",
    "tmp=tuple(pool[i] for i in r)\n    s+=tmp[-1]-tmp[0]",
    "s+=sum(r[k]*k for k in order)",
    "s+=s%7+r[0]",
    "v=s%3\n    s+=r[v]",
    "j+=1\n    s+=j*r[-1]",
    "for j in r:\n        s+=j\n    s+=1",
    "s+=1\n    s+=r[1]",
    "s*=2\n    s+=r[-2]",
])
def test_repeated_row_dependencies_and_changed_counts(launch, body):
    src = ("import sys\nc=int(sys.argv[1])\norder=range(2,-1,-1)\npool=tuple(range(-7,40))\n"
           "j=3\ns=-2\nrows=[list(range(i,i+5)) for i in range(4)]\n"
           "items=rows*c\nc=1\nfor r in items:\n    " + body + "\nprint(s+j+len(items))")
    _cold(launch, src, 3)
    for n in (0, -7, 1, 6):
        actual = launch(src, n)
        _same(actual, launch(src, n, mode="stock"))
        assert b"mode=native-run" in actual.stderr


@pytest.mark.parametrize("expr", ["(a*2)[k][0]", "a[1][k]", "a[2][1:3][k]", "a[1][:][k]"])
def test_index_must_stay_inside_selected_row(launch, expr):
    src = ("import sys\nk=int(sys.argv[1])\na=[tuple(range(i,i+3)) for i in range(4)]\n"
           f"print({expr})")
    _cold(launch, src, 0)
    for k in (2, -3, -4, 3, 8, -9, -2**63, 2**63-1, -1):
        stock = launch(src, k, mode="stock")
        actual = launch(src, k, mode="package")
        if stock.returncode:
            assert actual.returncode and not actual.stdout and b"IndexError" in actual.stderr
            assert b"mode=native-" not in actual.stderr
        else:
            _same(actual, stock)
            assert b"mode=native-run" in actual.stderr


def test_empty_repetition_suppresses_late_failure(launch):
    src = ("import sys\nn=int(sys.argv[1])\nt=8\n"
           "for row in [list(range(i)) for i in range(7,-1,-1)]*n:\n"
           "    t+=row[0]\nprint(t)")
    _cold(launch, src, 0)
    failed = launch(src, 4, mode="package")
    assert failed.returncode and not failed.stdout and failed.stderr.count(b"IndexError:") == 1
    _same(launch(src, -1), launch(src, -1, mode="stock"))


def test_virtual_repeat_cannot_hide_impossible_allocation(launch):
    src = ("import sys\nn=int(sys.argv[1])\n"
           "a=[tuple(range(i)) for i in range(1)]\nprint(len(a*n))")
    _cold(launch, src, 9)
    for n in (1 << 20, (1 << 20) + 1, 10**18, 0, 3):
        stock = launch(src, n, mode="stock")
        actual = launch(src, n, mode="package")
        if stock.returncode:
            assert actual.returncode and not actual.stdout and b"MemoryError" in actual.stderr
        else:
            _same(actual, stock)
        assert (b"mode=native-run" in actual.stderr) == (n <= 1 << 20)


def test_streaming_sum_preserves_source_and_replays_errors(launch):
    src = ("import sys\nn=int(sys.argv[1])\nxs=list(range(11))\n"
           "s=sum(11//(n-i) for i in xs[2:-1])\n"
           "print(s+sum(xs)+sum(any(xs[:i]) for i in range(n)))")
    _cold(launch, src, 12)
    failed = launch(src, 8, mode="package")
    assert failed.returncode and not failed.stdout and b"ZeroDivisionError" in failed.stderr
    _same(launch(src, 23), launch(src, 23, mode="stock"))


@pytest.mark.parametrize("body", [
    "a[0].append(1)\nprint(len(a[0]))",
    "b=a*2\nb[0][0]=9\nprint(a[0][0])",
    "r=9\nfor r in a:\n    s=0\nprint(r)",
    "print(a[0] is (a*2)[0])",
    "print(sum(a))",
    "print(range(5)*3)",
    "print(len([a[1] for i in range(5)]))",
])
def test_unproven_row_effects_and_types_decline(launch, body):
    src = "a=[list(range(3)) for k in range(2)]\n" + body
    stock = launch(src, mode="stock")
    actual = launch(src, mode="package")
    assert b"frontend=source" not in actual.stderr
    assert (actual.stdout, actual.returncode) == (stock.stdout, stock.returncode)
    if stock.returncode:
        assert b"TypeError" in actual.stderr


@pytest.mark.parametrize("body", [
    "a.append(1)", "a[0]=9", "a+=a", "a=4", "for a in range(2):\n    x=a",
    "a*=2", "b=a\nb[1]=11", "sum=abs", "list=7", "for list in range(3):\n    v=list",
])
def test_mutation_and_builtin_rebinding_decline(launch, body):
    src = f"a=list(range(3))\n{body}\nprint(7)"
    actual = launch(src, mode="package")
    assert b"frontend=source" not in actual.stderr
    _same(actual, launch(src, mode="stock"))


def test_unrelated_builtin_spellings_remain_scalar(launch):
    _cold(launch, "sum=1\nfor i in range(8):\n    sum+=i\nprint(sum)")
    _cold(launch, "def len(n):\n    return n*9\nprint(len(3))")


def test_later_assignment_makes_reducer_local(launch):
    src = "def f(a):\n    n=sum(a)\n    sum=0\n    return n\nprint(f(list(range(7))))"
    result = launch(src, mode="package")
    assert result.returncode and not result.stdout and b"UnboundLocalError" in result.stderr
    assert b"frontend=source" not in result.stderr


@pytest.mark.parametrize("loop", [
    "for x in a:\n    t+=x",
    "for x in a[-4:]:\n    t+=x",
    "for j in range(len(a)):\n    t+=a[j]",
    "for j in range(len(a)):\n    t+=a[-j]",
    "for j in range(len(a)-1):\n    t+=a[j]",
    "for j in range(len(b)):\n    t+=a[j]",
    "for x in a:\n    x+=x",
    "for x in a:\n    x+=2\n    t+=x",
    "for x in a:\n    t-=x",
])
def test_sequence_accumulator_and_neighbors(launch, loop):
    src = "a=list(range(-3,11))\nb=tuple(range(5))\nt=-3\n" + loop + "\nprint(t)"
    _cold(launch, src)


@pytest.mark.parametrize("expr", ["a", "a[1:-1]", "range(len(a))"])
def test_live_iteration_variable_survives(launch, expr):
    term = "a[x]" if expr == "range(len(a))" else "x"
    src = ("import sys\na=list(range(int(sys.argv[1])))\nx=42\nt=7\n"
           f"for x in {expr}:\n    t+={term}\nprint(100*x+t)")
    _cold(launch, src, 8)
    _same(launch(src, 0), launch(src, 0, mode="stock"))


def test_reduction_overflow_replays_before_output(launch):
    src = ("import sys\nn=int(sys.argv[1])\na=[n for i in range(4)]\nt=-1\n"
           "for x in a:\n    t+=x\nprint(t)")
    _cold(launch, src, 10)
    result = launch(src, 2**62, mode="package")
    _same(result, launch(src, 2**62, mode="stock"))
    assert b"mode=native-" not in result.stderr
    _same(launch(src, -12), launch(src, -12, mode="stock"))


@pytest.mark.parametrize("ctor", ["bytes", "bytearray"])
@pytest.mark.parametrize("body", [
    "a=C()\nprint(len(a))",
    "a=C(17)\nprint(len(a)+sum(a))",
    "a=C(range(256))\nprint(a[0]+a[-1]+sum(a[::3]))",
    "x=list(range(80))\na=C(x[70:3:-5])\nprint(sum(a[::-2])+x[-1])",
    "x=tuple(range(43))\na=C(255-j for j in x)\nprint(sum(a)+sum(x))",
    "a=C(any(range(j)) for j in range(5))\nprint(a[3])",
    "a=[C(j for j in range(i)) for i in range(11)]\nprint(sum(a[-2]))",
    "a=C(i%9 for i in range(64))\nprint(len(set(a*3)))",
])
def test_private_byte_sequences(launch, ctor, body):
    _cold(launch, body.replace("C(", ctor+"("))


@pytest.mark.parametrize("ctor", ["bytes", "bytearray"])
@pytest.mark.parametrize("expr,bad", [
    ("n", -1), ("i+n for i in range(12)", 245), ("i+n for i in range(12)", -1),
    ("[i+n for i in range(12)][::-1]", 255),
])
def test_unused_byte_constructor_replays_and_recovers(launch, ctor, expr, bad):
    src = f"import sys\nn=int(sys.argv[1])\nx={ctor}({expr})\nprint(9)"
    _cold(launch, src, 13)
    result = launch(src, bad, mode="package")
    assert result.returncode and not result.stdout and b"ValueError" in result.stderr
    assert b"mode=native-" not in result.stderr
    _same(launch(src, 0), launch(src, 0, mode="stock"))


def test_byte_count_budget_replays(launch):
    src = "import sys\nn=int(sys.argv[1])\nprint(len(bytes(n)))"
    _cold(launch, src, 1)
    result = launch(src, 1048577, mode="package")
    _same(result, launch(src, 1048577, mode="stock"))
    assert b"mode=native-" not in result.stderr


@pytest.mark.parametrize("src", [
    "print(len(set())+len(set(range(0))))",
    "data=list(range(-500,500))\nprint(len(set(j*65536 for j in data[::-3])))",
    "print(len(set([k%37 for k in range(-3000,3000)])))",
    "print(len(set(any(range(i)) for i in range(8))))",
    "a=set(range(17))\nb=a\ns=len(b)\ns+=5\nprint(len(a)+s)",
    "a=list(range(55))\nprint(len(set(len(set(a[:i]))%9 for i in a)))",
    "s=4\nfor i in range(55):\n    t=set(j%7 for j in range(i))\n    s+=len(t)\nprint(s)",
    "a=list(range(44))\n" + "".join(f"s{i}=set(a[:{i}])\n" for i in range(6)) +
    "print(len(s0)+len(s1)+len(s3)+len(s5))",
    "def count(t):\n    return len(t)\nx=tuple(range(-77,3))\nprint(count(set(x[2:-9])))",
])
def test_private_set_lifetimes(launch, src):
    _cold(launch, src)


@pytest.mark.parametrize("src", [
    "a=set(range(4))\na.add(7)\nprint(len(a))",
    "a=set(range(4))\nprint(sum(a))",
    "print(set(range(4)))", "print(set(range(4))+2)", "print(len(set(3)))",
    "print(len(set([list(range(1)) for i in range(2)])))",
    "a=bytearray(4)\nb=a\nb[0]=20\nprint(a[0])",
    "print(bytes(3))", "print(bytearray(5)[1:])",
    "def f(set):\n    return len(set(range(3)))\nprint(f(tuple))",
    "bytearray=list\nprint(len(bytearray(range(258))))",
    "bytes=tuple\nprint(sum(bytes(range(-8,2))))",
])
def test_unproven_collection_uses_decline(launch, src):
    stock = launch(src, mode="stock")
    result = launch(src, mode="package")
    assert b"frontend=source" not in result.stderr
    assert (result.stdout, result.returncode) == (stock.stdout, stock.returncode)
    if stock.returncode:
        assert b"TypeError" in result.stderr


@pytest.mark.parametrize("consumer", [
    "sum({})", "min({})", "max({})", "all({})", "any({})", "sum(list({}))",
    "sum(tuple({}))", "sum(bytes({}))", "sum(bytearray({}))", "len(set({}))",
])
@pytest.mark.parametrize("named", [False, True])
def test_stream_consumers_share_evaluation(launch, consumer, named):
    setup = "import sys\nn=int(sys.argv[1])\na=list(range(-7,21))\n"
    if named:
        setup += "def items(a,n):\n    for i in a[::n]:\n        yield (~i)%17\n"
        stream = "items(a,n)"
    else:
        stream = "(~i)%17 for i in a[::n]"
    src = setup + "print(" + consumer.format(stream) + ")"
    _cold(launch, src, 3)
    _same(launch(src, -2), launch(src, -2, mode="stock"))


@pytest.mark.parametrize("call", [
    "any(1//(i-1) for i in range(1000000000))",
    "all(i//(i-1) for i in range(1000000000))",
    "any(i for i in range(12,2))", "all(i for i in range(2,2))",
    "min(any(range(i)) for i in range(3))", "max(all(range(i)) for i in range(3))",
    "sum(~i for i in range(-11,12,3))",
    "sum(min(j for j in range(i,8)) for i in range(6))",
])
def test_lazy_scalar_generator_consumers(launch, call):
    _cold(launch, f"print({call})")


@pytest.mark.parametrize("op", ["min", "max", "sum", "any", "all"])
def test_late_generator_failure_and_cached_recovery(launch, op):
    expr = {"any": "0//(n-i)", "all": "1+0//(n-i)"}.get(op, "11//(n-i)")
    src = ("import sys\ndef values(n):\n    for i in range(6):\n"
           f"        yield {expr}\nprint({op}(values(int(sys.argv[1]))))")
    _cold(launch, src, 7)
    error = launch(src, 5, mode="package")
    assert error.returncode and not error.stdout and b"ZeroDivisionError" in error.stderr
    _same(launch(src, -1), launch(src, -1, mode="stock"))


@pytest.mark.parametrize("op", ["min", "max"])
def test_stream_extremum_resets_inside_loop(launch, op):
    src = ("import sys\ndef values(k):\n    for k in range(k,6):\n        yield k*3\n"
           f"t=0\nfor i in range(int(sys.argv[1])):\n    t+={op}(values(i))\nprint(t)")
    _cold(launch, src, 6)
    error = launch(src, 7, mode="package")
    assert error.returncode and not error.stdout and b"ValueError" in error.stderr
    _same(launch(src, 4), launch(src, 4, mode="stock"))


@pytest.mark.parametrize("body", [
    "a=x\n    del x\n    return ~a+1",
    "y=~x\n    del x\n    x=y*3\n    return x+y",
    "a=tuple(range(x))\n    b=a\n    del a\n    return sum(b)",
    "a=bytes(x)\n    del a\n    a=x*7\n    return a",
    "a=set(range(x))\n    b=a\n    del a\n    return len(b)",
])
def test_private_deletion_retains_other_bindings(launch, body):
    src = f"def f(x):\n    {body}\ndef g(k):\n    for i in range(k):\n        yield f(i)\nprint(sum(g(11)))"
    _cold(launch, src)


@pytest.mark.parametrize("body", [
    "a=values(8)\nprint(sum(a)+sum(a))",
    "print(next(values(2)))", "print(len(values(3)))",
    "print(sum(values(3),9))", "print(sum(values(5)[1:]))",
    "print(sum(values(2) for i in range(4)))",
    "print(sum(values(2)))\nsum=0",
])
def test_unproven_generator_consumers_decline(launch, body):
    src = "def values(n):\n    for i in range(n):\n        yield i\n" + body
    result = launch(src, mode="package")
    stock = launch(src, mode="stock")
    assert b"frontend=source" not in result.stderr
    assert (result.stdout, result.returncode) == (stock.stdout, stock.returncode)


@pytest.mark.parametrize("body", [
    "del x\n    return x", "del x\n    del x\n    return 8",
    "for i in range(x):\n        del x\n    return 1",
    "return ~any(range(x))",
    "for i in range(x):\n        yield i\n        yield i+1",
    "yield from range(x)", "yield x\n    return 2",
])
def test_unsupported_lifetimes_and_inversion_decline(launch, body):
    call = "sum(f(5))" if "yield" in body else "f(5)"
    src = f"def f(x):\n    {body}\nprint({call})"
    result = launch(src, mode="package")
    stock = launch(src, mode="stock")
    assert b"frontend=source" not in result.stderr
    assert (result.stdout, result.returncode) == (stock.stdout, stock.returncode)
    if stock.returncode:
        assert b"UnboundLocalError" in result.stderr


def test_invert_signed_limits_and_precedence(launch):
    src = "import sys\nx=int(sys.argv[1])\nprint(~x ^ ~3+1)"
    _cold(launch, src, 2**63-1)
    _same(launch(src, -(2**63)), launch(src, -(2**63), mode="stock"))
