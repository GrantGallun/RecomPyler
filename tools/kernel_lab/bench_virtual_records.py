"""Measure temporary record elimination through portable sessions and settled runs."""
import argparse
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

# Uses the ray fixture's direction calculation, reduced to one read-only
# consumer. This is a focused producer/consumer case, not a full ray trace.
POINTS = """
class Point:
    def __init__(self, x, y, z):
        self.x = x
        self.y = y
        self.z = z

    def norm2(self):
        return self.x * self.x + self.y * self.y + self.z * self.z

def energy(points):
    total = 0.0
    for point in points:
        total += point.norm2()
    return total

def run(n):
    points = [Point((i % 80 - 40) * 0.025, (i // 80 - 30) * 0.025, 1.0) for i in range(n)]
    return energy(points)
"""

# Alternate labels, field order and arithmetic. The caller consumes its
# own list without a helper boundary.
READINGS = """
class Reading:
    def __init__(self, value, weight):
        self.weight = weight
        self.value = value

def run(n):
    data = [Reading((i % 127) * 0.25, (i % 11) * 0.1) for i in range(n)]
    weighted = 0.0
    for r in data:
        weighted += r.weight * r.value
    return weighted
"""

DRIVER = """
import sys
from time import perf_counter_ns
n, repeats = int(sys.argv[1]), int(sys.argv[2])
if sys.argv[3] == 'peak':
    import tracemalloc
    print(run(n))
    tracemalloc.start()
    before = tracemalloc.get_traced_memory()[0]
    value = run(n)
    peak = tracemalloc.get_traced_memory()[1] - before
    tracemalloc.stop()
    print(value)
    print("peak", peak, file=sys.stderr)
else:
    print(run(n))
    first = perf_counter_ns()
    for i in range(repeats - 1):
        print(run(n))
    end = perf_counter_ns()
    print("steady", end - first, file=sys.stderr)
"""


def measure(launchers, name, script, size, calls, pairs, env, settled):
    caches = {launcher: script.parent / f"{name}-{i}" for i, launcher in enumerate(launchers)}

    def invoke(program, mode):
        args = [program]
        if program != sys.executable:
            env["RECOMPYLER_LIBRARY_CACHE"] = str(caches[program])
            args += ["run", "--stats"] if settled else ["session", "--native", "--stats", "--repeat", "1"]
        start = perf_counter_ns()
        result = subprocess.run([*args, script, str(size), str(calls), mode], capture_output=True,
                                timeout=60, env=env, check=True)
        return result, (perf_counter_ns() - start) / 1e6

    expected = invoke(sys.executable, "time")[0].stdout
    peaks = []
    samples = [[], []]
    for side, launcher in enumerate(launchers):
        if settled:
            result, _ = invoke(launcher, "time")
            if result.stdout != expected:
                raise ValueError("training output mismatch")
            wait_for_worker(caches[launcher])
            continue
        result, _ = invoke(launcher, "peak")
        if result.stdout != invoke(sys.executable, "peak")[0].stdout:
            raise ValueError("peak output mismatch")
        peaks.append(int(re.search(rb"peak (\d+)", result.stderr)[1]))
        if side and b"stencil_hits=2 " not in result.stderr:
            raise ValueError(result.stderr)
    for pair in range(pairs):
        for side in (pair % 2, 1 - pair % 2):
            result, ms = invoke(launchers[side], "time")
            if result.stdout != expected:
                raise ValueError((name, side, "timed output mismatch"))
            ns = int(re.search(rb"steady (\d+)", result.stderr)[1])
            match = re.search(rb"\bhits=(\d+)" if settled else rb"stencil_hits=(\d+)", result.stderr)
            hits = int(match[1]) if match else 0
            if side and (hits != calls or (settled and b"stencils=1(run)" not in result.stderr)):
                raise ValueError(result.stderr)
            samples[side].append((ms, ns / (calls - 1) / 1000, hits))
    print(f"{name} size={size} calls={calls} peak_bytes={peaks or 'unmeasured'} "
          f"hits={[sorted(set(s[2] for s in rows)) for rows in samples]}")
    for index, label in enumerate(("process_ms", "steady_us")):
        a, b = [[row[index] for row in panel] for panel in samples]
        wins = sum(x > y for x, y in zip(a, b))
        print(f"  {label} {median(a):.2f} -> {median(b):.2f} "
              f"{median(a)/median(b):.3f}x wins={wins}/{pairs}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("current", type=Path)
    parser.add_argument("--pairs", type=int, default=12)
    parser.add_argument("--size", type=int, default=4800)
    parser.add_argument("--calls", type=int, default=24)
    parser.add_argument("--settled", action="store_true", help="train each run cache before timing")
    parser.add_argument("--ray", action="store_true", help="run the full fixed-size ray fixture")
    args = parser.parse_args()
    if args.pairs < 1 or args.size < 1 or args.calls < 2:
        parser.error("positive size and pairs, at least two calls required")
    env = dict(os.environ, PYTHON_JIT="0", PYTHONNOUSERSITE="1")
    env.pop("PYTHONPATH", None)
    if args.settled or args.ray:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if args.settled:
        from bench_external import wait_for_worker
    if args.ray:
        from bench_suite import WORKLOADS
        if args.size != 4800:
            parser.error("the full ray fixture has a fixed size of 4800")
        cases = [("10_ray_oop", WORKLOADS["10_ray_oop"])]
        driver = DRIVER.replace("run(n)", "run()")
    else:
        cases = [("points", POINTS), ("readings", READINGS)]
        driver = DRIVER
    with TemporaryDirectory() as d:
        for name, source in cases:
            path = Path(d) / (name + ".py")
            path.write_text(source + driver, encoding="utf8")
            measure((args.previous.resolve(), args.current.resolve()), name, path,
                    args.size, args.calls, args.pairs, env, args.settled)
