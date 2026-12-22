"""Alternate previous and candidate Windows launchers. Check full stdout."""
import argparse
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from bench import CASES, wait_for_worker
from bench_session_auto import SCALAR


PROGRAMS = {
    "scalar": SCALAR,
    "partial": """def score(n):
    print('start')
    s = 0
    for i in range(n):
        s += i*i % 97
    print('done')
    return s, i
print(score(2000000))
""",
    "indexed": """def score(xs, i):
    return xs[i] * xs[i] + 1
def total(xs):
    s = 0
    for i in range(len(xs)):
        s += score(xs, i)
    return s
print(total(list(range(250000))))
""",
    "fields": """class Point:
    __slots__ = ('x', 'y')
    def __init__(self, x, y):
        self.x, self.y = x, y
def energy(row):
    return row.x * row.x + row.y * row.y
def total(rows):
    s = 0.0
    for row in rows:
        s += energy(row)
    return s
rows = [Point(i * 0.5, i * 0.25) for i in range(4000)]
print(total(rows * 64))
""",
    "quadratic": """def total(n):
    s = 0
    for i in range(n):
        s += i**2 - 3*i + 5
    return s
print(total(2000000))
""",
    "numpy": CASES["numpy"],
}


def compare(root, name, previous, candidate, pairs):
    script = root / (name + "_job.py")
    script.write_text(PROGRAMS[name], encoding="utf8")
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHON_JIT="0")
    for key in ("PYTHONPATH", "PYTHONOPTIMIZE", "RECOMPYLER_JIT", "RECOMPYLER_ARRAY_LOOPS"):
        env.pop(key, None)
    count = 12 if name == "scalar" else 6
    expected = subprocess.check_output([sys.executable, script], env=env, timeout=30) * count
    times = [[], []]
    repeat = [[], []]
    hits = 0
    for trial in range(pairs):
        for side in (trial % 2, 1 - trial % 2):
            cache = root / f"cache-{name}-{trial}-{side}"
            env["RECOMPYLER_LIBRARY_CACHE"] = str(cache)
            flags = ["--state", "shared"]
            if name in ("scalar", "numpy"):
                flags = ["--state", "auto"]
                if name == "numpy":
                    flags.append("--arrays")
            elif side:
                flags.append("--native")
            cmd = [(previous, candidate)[side], "session", *flags, "--stats", "--repeat", str(count), script]
            for panel in ([times, repeat] if name == "scalar" else [times]):
                start = perf_counter_ns()
                p = subprocess.run(cmd, env=env, capture_output=True, timeout=60)
                panel[side].append((perf_counter_ns() - start) / 1e6)
                wait_for_worker(cache)
                if p.returncode or p.stdout != expected:
                    raise RuntimeError((name, side, p.stderr))
                if side:
                    needle = (b"array_loops=1" if name == "numpy" else
                              b"closed_forms=1" if name == "quadratic" else b"native_hits=1")
                    hits += p.stderr.count(needle)
    for label, panel in [("fresh", times), ("repeat", repeat)]:
        if panel[0]:
            old, new = map(median, panel)
            wins = sum(a > b for a, b in zip(*panel))
            print(f"{name} {label} {old:.2f} -> {new:.2f} ms, {old/new:.2f}x, {wins}/{pairs}", flush=True)
    print(f"accelerated {hits}/{count * pairs * (1 + bool(repeat[0]))} candidate jobs", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--cases", nargs="+", choices=PROGRAMS, default=list(PROGRAMS))
    args = parser.parse_args()
    with TemporaryDirectory(prefix="rp-native-") as tmp:
        for name in args.cases:
            compare(Path(tmp), name, args.previous.resolve(), args.candidate.resolve(), args.pairs)
