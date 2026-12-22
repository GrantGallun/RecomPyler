"""Compare guarded reductions on third-party function bodies with stock Python.

Use an existing pyperformance checkout and installed FontTools. No downloads.
Each process runs a deterministic driver and must match complete stock stdout.
"""
import argparse
import ast
import importlib.util
import os
from pathlib import Path
import re
from statistics import median
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bench_external import launch, wait_for_worker


def definitions(path, names):
    source = path.read_text(encoding="utf8")
    found = {node.name: ast.get_source_segment(source, node)
             for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)}
    return "\n\n".join(found[name] for name in names)


def sources(corpus, installed=False):
    if installed:
        yield "installed_font", font_driver("from fontTools.varLib.interpolatableHelpers import vdiff_hypot2",
                                            32768, 300)
        return
    path = corpus / "bm_spectral_norm" / "run_benchmark.py"
    yield "spectral", definitions(path, ("eval_A", "eval_times_u", "eval_AtA_times_u",
                                         "part_A_times_u", "part_At_times_u")) + """

def job():
    u = [1] * 130
    for _ in range(10):
        v = eval_AtA_times_u(u)
        u = eval_AtA_times_u(v)
    return u, v
print(job())
"""
    path = Path(importlib.util.find_spec("fontTools").origin).parent
    path = path / "varLib" / "interpolatableHelpers.py"
    fn = definitions(path, ("vdiff_hypot2",))
    for n, reps in ((8, 100000), (32768, 100)):
        yield f"font_{n}", font_driver(fn, n, reps)


def font_driver(fn, n, reps):
    return fn + f"""

a = [0.25, 0.5, 0.125, 0.375] * {n // 4}
b = [2., -0.1, 1., 3.] * {n // 4}
s = 0.0
for i in range({reps}):
    b[0] = float(i % 11)
    s += vdiff_hypot2(a, b)
print(s.hex())
"""


def compare(script, exes, mode, pairs):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_"))}
    env.update(PYTHON_JIT="0", PYTHONHASHSEED="0")
    stock = [sys.executable]
    expected = launch(stock, script, env)[1]
    caches = [script.parent / f"{script.stem}-{mode}-{i}" for i in range(3)]
    flags = ["run"] if mode == "warm" else ["session", "--native", "--repeat", "1"]
    commands = [stock] + [[exe, *flags] for exe in exes]
    for side in (1, 2):
        env["RECOMPYLER_LIBRARY_CACHE"] = str(caches[side])
        if mode == "warm":
            launch(commands[side], script, env, expected)
            wait_for_worker(caches[side])
        _, _, stats = launch([*commands[side], "--stats"], script, env, expected)
        print(script.stem, mode, side, re.findall(r"\b(?:mode|native_hits|hits|stencils)=[\w-]+", stats),
              flush=True)
    samples = [[], [], []]
    for i in range(pairs):
        order = [i % 3, (i+1) % 3, (i+2) % 3]
        for side in (reversed(order) if i % 2 else order):
            env["RECOMPYLER_LIBRARY_CACHE"] = str(caches[side])
            samples[side].append(launch(commands[side], script, env, expected)[0])
    stock_ms, old, new = map(median, samples)
    wins = sum(a > b for a, b in zip(samples[1], samples[2]))
    print(f"{script.stem} {mode} stock={stock_ms:.3f} old={old:.3f} new={new:.3f} "
          f"vs_old={old/new:.3f}x vs_stock={stock_ms/new:.3f}x {wins}/{pairs}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("current", type=Path)
    parser.add_argument("corpus", type=Path, help="pyperformance benchmarks directory")
    parser.add_argument("--installed", action="store_true", help="time full FontTools imports with run")
    parser.add_argument("--pairs", type=int, default=12)
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("need at least one pair")
    with TemporaryDirectory() as tmp:
        for name, source in sources(args.corpus, args.installed):
            script = Path(tmp) / (name + ".py")
            script.write_text(source, encoding="utf8")
            for mode in (("warm",) if args.installed else ("session", "warm")):
                compare(script, [args.previous.resolve(), args.current.resolve()], mode, args.pairs)


if __name__ == "__main__":
    main()
