"""Private Counter semantics, terminal rendering and dependency revalidation."""
import ast
import os
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from recompyler._native_counts import normalize

api = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/_native_run.py"))
SOURCE = """from collections import Counter as Tally
def histogram(groups):
    bins = Tally()
    for group in groups:
        for key in zip(group, group[1:]):
            bins[key] += 3
    return sorted(bins.items())

samples = [[bytes([(key + current) & 255]) for key in range(256)] for current in range(3)]
print(histogram(2 * samples))
"""


def recipe(src):
    tree = ast.parse(src)
    before = ast.dump(tree, include_attributes=True)
    result = normalize(tree, literal=api["_literal_number"])
    assert ast.dump(tree, include_attributes=True) == before
    if result is not None:
        return api["_plan_tree"](result)


@pytest.mark.parametrize("before,after", [
    ("Tally()", "Tally(a=1)"), ("Tally()", "Tally([])"), ("Counter", "defaultdict"),
    ("from collections", "from .collections"), ("from collections", "from local"),
    ("def histogram", "@profile\ndef histogram"), ("histogram(groups)", "histogram(groups=None)"),
    ("bins = Tally()", "Tally = dict\n    bins = Tally()"),
    ("bins = Tally()", "bins = Tally()\n    print(bins)"),
    ("group in groups", "group in reversed(groups)"), ("group in groups", "group in bins"),
    ("group[1:]", "group[2:]"), ("group[1:]", "group[True:]"), ("group[1:]", "groups[1:]"),
    ("zip(group,", "zip(group[:-2],"), ("group[1:]", "group[1:], strict=True"),
    ("bins[key]", "bins[group]"), ("bins[key]", "groups[key]"),
    ("+= 3", "-= 3"), ("+= 3", "+= 0"), ("+= 3", "+= 1.5"),
    ("sorted(bins.items())", "sorted(bins.items(), reverse=True)"),
    ("sorted(bins.items())", "list(bins.items())"),
    ("& 255", "& 256"), ("& 255", "% 257"), ("& 255", "% -1"),
    ("key + current", "key / current"), ("key + current", "key + 1.0"),
    ("key + current", "key + missing"), ("key + current", "key + print(1)"),
    ("key in range", "current in range"), ("current in range", "bytes in range"),
    ("range(256)", "range(256) if key"), ("range(256)", "range(0, 20, 0)"),
    ("range(256)", "range(2_000_000)"), ("2 * samples", "samples * 2_000_000"),
    ("2 * samples", "samples[::-1]"), ("as Tally", "as bytes"),
    ("def histogram", "print = repr\ndef histogram"), ("histogram(groups)", "histogram(Tally)"),
    ("print(histogram", "samples.append([])\nprint(histogram"),
])
def test_unproven_count_declines(before, after):
    assert before in SOURCE
    assert recipe(SOURCE.replace(before, after)) is None


@pytest.mark.parametrize("imports,ctor", [
    ("import collections", "collections.Counter"), ("import collections as lib", "lib.Counter"),
    ("from collections import Counter", "Counter"), ("from collections import Counter as C", "C"),
])
@pytest.mark.parametrize("binary,pair,tag", [(False, False, 166), (True, False, 167),
                                             (False, True, 168), (True, True, 169)])
def test_source_only_declines_but_linked_observation_lowers(imports, ctor, binary, pair, tag):
    src = SOURCE.replace("from collections import Counter as Tally", imports).replace("Tally()", ctor + "()")
    if not binary:
        src = src.replace("bytes([(key + current) & 255])", "(key + current) % 256")
    if not pair:
        src = src.replace("zip(group, group[1:])", "group")
    assert api["plan"](src) is None
    assert recipe(src)[-2] == tag


def test_flat_repetition_would_introduce_boundary_pairs():
    src = SOURCE.replace("    for group in groups:\n    ", "").replace("histogram(groups)", "histogram(group)")
    src = src.replace("2 * samples", "samples")
    src = src.replace("[[bytes([(key + current) & 255]) for key in range(256)] for current in range(3)]",
                      "[bytes([key]) for key in range(255, -1, -1)]")
    assert recipe(src)[-2] == 169
    assert recipe(src.replace("histogram(samples)", "histogram(samples * 2)")) is None


def test_worker_checks_every_import_and_does_not_publish_partial_counts(tmp_path):
    from recompyler.engine import NativeEngine

    launcher = os.environ.get("RECOMPYLER_TEST_LAUNCHER")
    if not launcher:
        pytest.skip("requires portable Windows launcher")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               RECOMPYLER_LIBRARY_CACHE=str(tmp_path / "lib"), RECOMPYLER_CACHE=str(tmp_path / "cache"))
    path = tmp_path / "histogram.py"
    path.write_text(SOURCE, encoding="utf8")
    expected = subprocess.check_output([sys.executable, "-I", "-B", path])
    with NativeEngine(Path(launcher).resolve(), env=env) as worker:
        provider = tmp_path / "collections.py"
        provider.write_text("raise SystemExit(24)", encoding="utf8")
        first = worker.run(path, cwd=tmp_path, timeout=30)
        assert first.route == "child" and first.returncode == 24
        assert not first.stdout and not first.stderr
        provider.unlink()  # A shadow on first use cannot poison the source.
        for route in ("child", "native", "reused"):
            result = worker.run(path, cwd=tmp_path, timeout=30)
            assert result.route == route and result.returncode == 0, result.stderr
            assert result.stdout == expected and not result.stderr
        for name in ("collections", "keyword", "operator", "reprlib"):
            provider = tmp_path / (name + ".py")
            # A traceback can import collections again while formatting
            # the exception. SystemExit isolates the application's lookup.
            provider.write_text("print('shadow')\nraise SystemExit(23)", encoding="utf8")
            result = worker.run(path, cwd=tmp_path, timeout=30)
            assert result.route == "child" and result.returncode == 23, (name, result.stderr)
            assert result.stdout == b"shadow\r\n" and not result.stderr
            provider.unlink()
            result = worker.run(path, cwd=tmp_path, timeout=30)
            assert result.route == "reused" and result.stdout == expected and not result.stderr
        # Many distinct pairs exceed the private output buffer. Overflow
        # in a single bucket and errors in discarded rows also need replay.
        for src in (SOURCE.replace("key + current", "key * current").replace("range(3)", "range(50)"),
                    SOURCE.replace("+= 3", "+= 4000000000000000000"),
                    SOURCE.replace("2 * samples", "0 * samples").replace("key + current", "key // current")):
            path.write_text(src, encoding="utf8")
            stock = subprocess.run([sys.executable, "-I", "-B", path], capture_output=True)
            for _ in range(2):
                result = worker.run(path, cwd=tmp_path, timeout=30)
                assert result.route == "child" and result.returncode == stock.returncode
                assert result.stdout == stock.stdout
                assert result.stderr.splitlines()[-1:] == stock.stderr.splitlines()[-1:]
