"""Compare identical array loop scripts with the experiment on in both builds."""
import argparse
import itertools
import os
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory

from bench import launch, wait_for_worker

CASES = {
    "original": (1000000, 80, "x = np.sin(x) + 0.02 * x", "x"),
    "logistic": (524288, 64, "x = 3.72 * x * (1.0 - x)", "x"),
    "nested": (524288, 64, "x = np.sin(x * 0.6 + x * 0.2) / (1.0 + x**2)", "x"),
    "coupled": (524288, 48, """proposal = np.tanh(0.5 * x + bias)
    x = np.maximum(-0.8, np.minimum(proposal + 0.1 * y, 0.8))
    y = 0.2 * np.sin(x - y) + proposal / 3.0""", "x, y, proposal"),
    "small": (2049, 80, "x = np.sin(x) + 0.02 * x", "x"),
}
BASE_CASES = list(CASES)
CASES.update({
    "roots": (524291, 64, "x = np.sqrt(x**2 + 0.5) * 0.75", "x"),
    "oscillator": (513 * 1021, 64, """x = x + dt * y
    y = y - dt * x""", "x, y"),
})
NATIVE_CASES = {"logistic", "roots", "oscillator"}
SIMD_CASES = list(CASES)
CASES.update({
    "polynomial": (524291, 64,
                   "x = np.maximum(-1.0, np.minimum(1.0, ((0.35*x - 0.2)*x + 0.5)*x + 0.125))", "x"),
    "filter": (513 * 1021, 48, """a = 0.75 * a + 0.25 * x
    b = 0.80 * b + 0.20 * a
    c = 0.85 * c + 0.15 * b
    d = 0.90 * d + 0.10 * c""", "a, b, c, d"),
    "quantize": (524291, 64, """x = np.rint(x * 255.0) / 255.0
    x = np.reciprocal(1.0 + np.abs(x * 0.8 - 0.1))""", "x"),
})
WIDE_NATIVE = NATIVE_CASES | {"polynomial", "filter", "quantize"}
WIDE_CASES = list(CASES)
PHASES = {
    "forcing": (524291, 64, "x = 0.9*x + np.sin(y)*0.1", "x"),
    "named": (524291, 64, """z = np.tanh(y + 0.25)
    x = np.maximum(x * 0.8, z)""", "x, z"),
    "mixed": (524291, 64, "x = np.tanh(x) + np.cos(y)*0.1", "x"),
    "short": (524291, 8, "x = 0.9*x + np.sin(y)*0.1", "x"),
    "arithmetic": (524291, 64, "x = 0.9*x + y*0.1", "x"),
    "wide_root": (524291, 64, "x = 0.9*x + np.sqrt(np.sqrt(y + 1.0))*0.1", "x"),
}
CASES.update(PHASES)


def driver(case):
    size, steps, body, outputs = CASES[case]
    setup = ""
    if case in PHASES:
        setup = "y = x"
    elif case == "coupled":
        setup = """x = x.reshape(512, 1024)
y = x
bias = x * 0.1"""
    elif case == "oscillator":
        setup = """x = x.reshape(513, 1021)
y = x * 0.5
dt = 0.025"""
    elif case == "filter":
        setup = """x = x.reshape(513, 1021)
a = b = c = d = x * 0.125"""
    return f"""import sys
from time import perf_counter_ns
import numpy as np
x = np.linspace(0.05, 0.95, {size})
{setup}
start = perf_counter_ns()
for i in range({steps}):
    {body}
elapsed = perf_counter_ns() - start
print("region", elapsed, file=sys.stderr)
print(i, flush=True)
for result in ({outputs},):
    print(result.shape, result.dtype, flush=True)
    sys.stdout.buffer.write(result.tobytes())
"""


def compare(root, args, name):
    script = root / (name + "_driver.py")
    script.write_text(driver(name), encoding="utf-8")
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHON_JIT="0", RECOMPYLER_ARRAY_LOOPS="1")
    env.pop("PYTHONPATH", None)
    env.pop("RECOMPYLER_ARRAY_SIMD", None)
    if args.compare_startup:
        env.pop("PYTHONOPTIMIZE", None)
        env.pop("RECOMPYLER_IMPORT_PACK", None)
    commands = [[sys.executable], [str(args.previous), "run"], [str(args.launcher), "run"]]
    _, expected, _ = launch(commands[0], script, env)
    samples = [[], [], []]
    compile_us = []
    check_stats = args.compare_simd or args.compare_wide or args.compare_startup or args.compare_phases
    if check_stats:
        for command in commands[1:]:
            command.append("--stats")
    orders = itertools.cycle(itertools.permutations(range(3)))
    for i in range(args.pairs):
        for side in next(orders):
            cache = root / f"{name}-{i}-{side}"
            settings = dict(env, RECOMPYLER_LIBRARY_CACHE=str(cache))
            if side and args.bundled_readonly:
                settings.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
            wall, _, stderr = launch(commands[side], script, settings, expected)
            wait_for_worker(cache)
            timing = next(s for s in stderr.splitlines() if s.startswith("region "))
            samples[side].append((wall, int(timing.split()[1]) / 1e6))
            if check_stats and side:
                expected_loop = name != "small" and not (
                    args.compare_wide and side == 1 and name == "quantize")
                if ("numpy_loop=" in stderr) != expected_loop:
                    raise RuntimeError(f"unexpected array loop on side {side}: {stderr}")
                native = side == 2 and name in NATIVE_CASES
                if args.compare_phases:
                    native = (name in WIDE_NATIVE or name in ("arithmetic", "wide_root")
                              or (side == 2 and name in ("forcing", "named", "short")))
                    lifted = {"forcing": 2, "named": 2, "short": 2, "mixed": 2,
                              "wide_root": 4}.get(name, 0)
                    if side == 2 and expected_loop and f"hoisted={lifted}" not in stderr:
                        raise RuntimeError(f"expected {lifted} invariant ops: {stderr}")
                if args.compare_wide:
                    native = name in (WIDE_NATIVE if side == 2 else NATIVE_CASES)
                if args.compare_startup:
                    native = name in WIDE_NATIVE
                    if side == 2 and ("numpy_imports=" not in stderr or "numpy_imports=0" in stderr):
                        raise RuntimeError(f"no checked NumPy imports: {stderr}")
                if ("backend=avx2" in stderr) != native:
                    raise RuntimeError(f"unexpected SIMD entry on side {side}: {stderr}")
                if side == 2 and native:
                    compile_us.append(float(stderr.split("native_compile_us=")[1].split()[0]))
    for col, label in enumerate(("wall", "region")):
        stock, old, new = (median(row[col] for row in series) for series in samples)
        wins = sum(a[col] > b[col] for a, b in zip(samples[1], samples[2]))
        print(f"{name:10} {label:6} {stock:8.2f} {old:8.2f} {new:8.2f} "
              f"{old/new:6.2f} {stock/new:6.2f} {wins}/{args.pairs}", flush=True)
    if check_stats:
        if compile_us:
            print(f"  median native compilation {median(compile_us):.2f} us", flush=True)
        return
    for side in (1, 2):
        cache = root / f"{name}-check-{side}"
        _, _, stats = launch([*commands[side], "--stats"], script,
                             dict(env, RECOMPYLER_LIBRARY_CACHE=str(cache)), expected)
        wait_for_worker(cache)
        hit = "numpy_loop=" in stats
        if hit != (name == "original" or (side == 2 and name != "small")):
            raise RuntimeError(f"unexpected entry on side {side}: {stats}")
        if side == 2:
            print(stats.strip().replace("\n", " "), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--launcher", type=Path, required=True)
    parser.add_argument("--pairs", type=int, default=6)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--compare-phases", action="store_true",
                       help="compare split invariant work, repeated math and controls")
    modes.add_argument("--compare-simd", action="store_true",
                       help="compare the schedule runner to the SIMD build with stats enabled")
    modes.add_argument("--compare-wide", action="store_true",
                       help="compare the original SIMD release with the wider allocator")
    modes.add_argument("--compare-startup", action="store_true",
                       help="require identical wide SIMD coverage and checked NumPy imports on the new build")
    parser.add_argument("--bundled-readonly", action="store_true",
                        help="disable user site and bytecode writes for both portable builds")
    parser.add_argument("--cases", nargs="+", choices=CASES)
    args = parser.parse_args()
    if args.cases is None:
        if args.compare_phases:
            args.cases = list(PHASES) + ["original", "logistic", "coupled"]
        else:
            args.cases = WIDE_CASES if args.compare_wide or args.compare_startup else SIMD_CASES if args.compare_simd else BASE_CASES
    if args.pairs < 1 or len(set(args.cases)) != len(args.cases):
        parser.error("use a positive pair count and distinct cases")
    print("case       timer     stock previous      new vs_old  vs_py wins")
    with TemporaryDirectory(prefix="rp-chains-") as tmp:
        for case in args.cases:
            compare(Path(tmp), args, case)
