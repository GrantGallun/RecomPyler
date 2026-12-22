"""Measure planning and changed-input worker reuse for private numeric streams.

Run with stock CPython 3.14 and a trusted portable release. The reference
executes only the deterministic programs generated here. No external corpus.
"""
import argparse
import contextlib
from hashlib import sha256
import io
from itertools import product
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


LAB = Path(__file__).resolve().parent
INPUTS = (31, 47, 18, 101)


def programs():
    helper = "def adjust(x, /, offset):\n    return (x * 9 + offset) % 31\n"
    ranges = {"up": "range(2, m, 3)", "down": "range(m, 0, -2)"}
    values = {"base": "i+4", "call": "adjust(i, offset=4)", "nested": "adjust(adjust(i, 1), 3)"}
    filters = {"all": "", "test": "i%4", "private": "adjust(i, 4)>2"}
    sinks = ("sum({})", "max({})", "min({})", "any({})", "all({})", "sum(list({}))",
             "sum(tuple({}))", "len(set({}))")
    for form, order, direction, body, predicate, sink in product(
            ("yield", "return", "yield from", "inline"), ("early", "late"), ranges, values, filters, sinks):
        if form == "inline" and order == "late":
            continue  # No producer declaration to move past the input.
        sequence, value, test = ranges[direction], values[body], filters[predicate]
        gen = f"({value} for i in {sequence}" + (" if " + test if test else "") + ")"
        if form == "inline":
            definition, arg, binding = "", gen, "m"
        else:
            if form == "yield":
                condition = f"if {test}: " if test else ""
                line = f"for i in {sequence}:\n        {condition}yield {value}"
            else:
                line = f"{form} {gen}"
            definition = f"def seq(m):\n    {line}\n"
            arg, binding = "seq(n)", "n"
        setup = f"{binding} = int(sys.argv[1])\n"
        prefix = setup + definition if order == "early" else definition + setup
        key = "|".join((form, order, direction, body, predicate, sink))
        yield key, "import sys\n" + helper + prefix + f"print({sink.format(arg)})\n"


def plans():
    """Run in the packaged runtime. No shared checkout modules on this path."""
    sys.path.insert(0, str(Path(sys.executable).parent / "Lib/site-packages"))
    from _native_run import plan

    records = {}
    for key, source in programs():
        try:
            recipe = plan(source)
        except ValueError:
            recipe = None
        records[key] = sha256(recipe).hexdigest() if recipe else None
    return records


def reference(code, n):
    out = io.StringIO()
    with patch.object(sys, "argv", ["sample.py", str(n)]), contextlib.redirect_stdout(out):
        exec(code, {})
    return out.getvalue().replace("\n", os.linesep).encode()


def observe(worker, path, key, source):
    path.write_bytes(source.encode())
    code = compile(source, str(path), "exec")
    routes = []
    for n in INPUTS:
        expected = reference(code, n)
        result = worker.run(path, [str(n)], timeout=30)
        if result.returncode or result.stderr or result.stdout != expected:
            raise ValueError(f"Mismatch for {key} on input {n}: {result!r}, expected {expected!r}")
        routes.append(result.route)
    return routes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 14):
        parser.error("Use stock CPython 3.14")
    if args.output.exists():
        parser.error("Choose a new output path")
    sys.path[:0] = [str(LAB), str(LAB.parents[1] / "src")]
    from native_coverage_loop import resident_history
    from native_operation_matrix import check_release
    from recompyler.engine import NativeEngine
    from semantic_routes import options

    exe, archive = check_release(args.release.resolve())
    runtime = exe.parent / "runtime/python.exe"
    recipes = json.loads(subprocess.check_output(
        [runtime, "-I", "-B", Path(__file__).resolve(), "--plans"], timeout=150))
    rows = {}
    cases = list(programs())
    for offset in range(0, len(cases), 48):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            with NativeEngine(exe, env=options(root)) as worker:
                for i, (key, source) in enumerate(cases[offset:offset + 48]):
                    routes = observe(worker, root / f"sample{i}.py", key, source)
                    rows[key] = dict(source=sha256(source.encode()).hexdigest(), plan=recipes[key], routes=routes)
        print("Checked", len(rows), flush=True)
    report = dict(archive=archive, stock=sys.version, inputs=INPUTS, rows=rows)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, sort_keys=True)
        stream.write("\n")
    print("Plans", sum(bool(p) for p in recipes.values()),
          "reused", sum(resident_history(r["routes"]) for r in rows.values()))


if __name__ == "__main__":
    if sys.argv[1:] == ["--plans"]:
        print(json.dumps(plans()))
    else:
        main()
