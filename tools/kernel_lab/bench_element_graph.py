"""Compare installed scalar and automatic AVX2 stencils on identical inputs.

Run with the patched interpreter and PYTHONPATH=src. Both installations use
different code objects. Timings include native guards and transactional copies.
"""
from argparse import ArgumentParser
from array import array
import math
import os
from statistics import median
from time import perf_counter_ns

CASES = (
    ("argument", "a,x,y", "a*x[i] + y[i]"),
    ("literal", "x,y", "0.25*x[i] + y[i]"),
    ("coefficients", "a,x,y,b", "a*x[i] + b*y[i]"),
    ("three_arrays", "a,x,y,z", "a*x[i] + y[i] + z[i]"),
    ("negation", "a,x,y", "-x[i]*a + y[i]"),
    ("blend", "a,x,y", "(x[i] - y[i])*a + y[i]"),
    ("sqrt_abs", "x,y", "math.sqrt(abs(x[i]))"),
    ("affine", "y", "y[i]*0.5 + 0.125"),
)


def measure(case, n, pairs):
    from _recompyler_adapter import adapter
    from recompyler import _stencil_compile as st

    label, params, expr = case
    source = f"def step({params}):\n    for i in range(len(x)):\n        y[i] = {expr}"
    if "x" not in params:
        source = source.replace("len(x)", "len(y)")

    def fresh():
        ns = {"math": math}
        exec(source, ns)
        return ns["step"]

    data = {"a": 0.25, "b": -0.5}
    for k, key in enumerate("xyz"):
        data[key] = array("d", ((i % (51 + k) - 25) / 32 for i in range(n)))
    args = tuple(data[key] for key in params.split(","))
    y = data["y"]
    before = y[:]
    fresh()(*args)
    expected = y.tobytes()
    functions = [fresh(), fresh()]
    handles = []
    samples = [[], []]
    original = os.environ.get("RECOMPYLER_STENCIL_SIMD")
    try:
        for side, fn in enumerate(functions):
            os.environ["RECOMPYLER_STENCIL_SIMD"] = str(side)
            spec = st.compile_stencil(fn, require_loop=True, arg0=args[0])
            if spec is None:
                raise RuntimeError(f"{label} did not compile")
            handles.append(adapter.install_stencil(fn, *spec))
        for pair in range(pairs + 2):
            for side in (pair % 2, 1 - pair % 2):
                y[:] = before
                start = perf_counter_ns()
                functions[side](*args)
                elapsed = perf_counter_ns() - start
                if y.tobytes() != expected:
                    raise RuntimeError(f"{label} output mismatch at pair {pair}")
                if pair >= 2:
                    samples[side].append(elapsed)
        hits = [h.owner.simd_hits for h in handles]
        if hits != [0, (pairs + 2 if n >= 8192 else 0)] or any(
                h.owner.hits != pairs + 2 for h in handles):
            raise RuntimeError(f"{label} unexpected vector counts {hits}")
    finally:
        for handle in handles:
            handle.close()
        if original is None:
            os.environ.pop("RECOMPYLER_STENCIL_SIMD", None)
        else:
            os.environ["RECOMPYLER_STENCIL_SIMD"] = original
    a, b = map(median, samples)
    wins = sum(x > y for x, y in zip(*samples))
    print(f"{label:14} {n:7} {a/1000:8.2f} {b/1000:8.2f} {a/b:6.3f}x {wins}/{pairs}")


def compare_runs(script, launchers, pairs):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from bench_external import launch, wait_for_worker

    env = dict(os.environ, PYTHONHASHSEED="0", PYTHON_JIT="0")
    for key in ("PYTHONPATH", "PYTHONOPTIMIZE", "RECOMPYLER_STENCIL_SIMD"):
        env.pop(key, None)
    expected = launch([sys.executable], script, env)[1]
    samples = {"cold": [[], []], "warm-cache": [[], []]}
    for pair in range(pairs):
        for side in (pair % 2, 1 - pair % 2):
            cache = script.parent / f"cache-{pair}-{side}"
            env["RECOMPYLER_LIBRARY_CACHE"] = str(cache)
            for mode, times in samples.items():
                ms, _, stats = launch([launchers[side], "run", "--stats"], script, env, expected)
                if (f"mode={mode} " not in stats or " hits=1000 " not in stats
                        or (mode == "cold" and (" simd_hits=1000 " in stats) != bool(side))):
                    raise RuntimeError(stats)
                times[side].append(ms)
                wait_for_worker(cache)
    for mode, (a, b) in samples.items():
        wins = sum(x > y for x, y in zip(a, b))
        print(f"{mode} {median(a):.3f} -> {median(b):.3f} ms "
              f"{median(a)/median(b):.3f}x {wins}/{pairs}")


def compare_launchers(previous, launcher, pairs, runs):
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from bench_stencil_fusion import session

    with TemporaryDirectory() as folder:
        script = Path(folder) / "literal.py"
        script.write_text("""from array import array
from hashlib import sha256
def apply(x,y):
    for i in range(len(x)):
        y[i] = 0.25*x[i] + y[i]
x=array('d',[1.0,-2.0])*10000
y=array('d',[2.0])*20000
for _ in range(1000):
    apply(x,y)
print(sha256(y).hexdigest())
""")
        if runs:
            return compare_runs(script, (previous, launcher), pairs)
        probe = session(script, Path(launcher).resolve(), 1, False, Path(previous).resolve())
        times = [[], []]
        for pair in range(pairs + 1):
            for side in (pair % 2, 1 - pair % 2):
                elapsed, job, counts = probe(side)
                if counts[1] != 1000 or counts[3] != 1000 * side:
                    raise RuntimeError(f"unexpected native/SIMD counts on side {side}: {counts}")
                if pair:
                    times[side].append((elapsed, job))
        for i, label in enumerate(("process", "job")):
            a, b = [[sample[i] for sample in series] for series in times]
            wins = sum(x > y for x, y in zip(a, b))
            print(f"{label} {median(a):.3f} -> {median(b):.3f} ms "
                  f"{median(a)/median(b):.3f}x {wins}/{pairs}")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, default=[8191, 8192, 20000, 65537])
    parser.add_argument("--pairs", type=int, default=64)
    parser.add_argument("--launchers", nargs=2, metavar=("PREVIOUS", "NEW"),
                        help="compare native sessions before and after literal SIMD support")
    parser.add_argument("--runs", action="store_true",
                        help="compare normal run with cold and warm caches for --launchers")
    options = parser.parse_args()
    if options.runs and not options.launchers:
        parser.error("--runs requires --launchers")
    if options.pairs < 1 or min(options.sizes) < 1:
        parser.error("positive sizes and pair count required")
    if options.launchers:
        compare_launchers(*options.launchers, options.pairs, options.runs)
        raise SystemExit
    print("case              size   scalar     auto    ratio wins (microseconds)")
    for size in options.sizes:
        for case in CASES:
            measure(case, size, options.pairs)
