"""Alternate two portable releases. Check each full output against CPython."""
import argparse
import os
import sys
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from bench_stencil_fusion import session


CASES = {
    "sequential": """def apply(n, m):
    a = [1]*n
    for i in range(n):
        a[i] = a[i-1] + i
    total = a[-1]
    b = [2]*m
    for j in range(m):
        b[j] = b[j-1] + j
    return total + b[-1]
print(sum(apply(20000, 18000) for step in range(250)))
""",
    "coupled": """def apply(n):
    a = [1]*n
    b = [3]*n
    for i in range(n):
        a[i] = b[i-1] + i
        b[i] = (a[i] - a[i-2]) & 65535
    return a[-1] + b[-1]
print(sum(apply(20000) for step in range(250)))
""",
    "mixed": """def apply(n):
    a = [1]*n
    b = [3]*n
    for i in range(n):
        a[i] = i + 2
        b[i] = a[i] + i
    return a[-1] + b[n//2]
print(sum(apply(20000) for step in range(250)))
""",
    "result": """def apply(n):
    a = [0]*n
    for i in range(n):
        a[i] = i*i + 1
    return a
print(sum(sum(apply(20000)) for step in range(250)))
""",
    "numerical": """def apply(n):
    a = [0.0]*n
    for i in range(n):
        a[i] = i * -0.5
    return a
print(sum(sum(apply(20000)) for step in range(250)))
""",
    "staged": """def apply(n):
    a = [3]*n
    b = [0]*n
    for i in range(n):
        a[i] = a[i-1] + i
        b[i] = a[i] * 2
    return b
print(sum(sum(apply(20000)) for step in range(250)))
""",
    "delay": """def apply(n):
    a = [3] * n
    for i in range(n):
        a[i] = a[i-15] + i
    return a[-1]
print(sum(apply(20000) for step in range(1000)))
""",
    "long_delay": """def apply(n):
    a = [1] * n
    for i in range(n):
        a[i] = a[i-256] + i
    return a[-256] + a[-1]
print(sum(apply(2000000) for step in range(10)))
""",
    "mixed_delay": """def apply(n):
    a = [7] * n
    for i in range(n):
        a[i] = a[i-3] - a[i-17] + i & 65535
    return a[-7]
print(sum(apply(20000) for step in range(1000)))
""",
    "helper_read": """def step(a, i):
    return a[i-1] - a[i-2] + i
def helper_read(n):
    a = [3] * n
    for i in range(n):
        a[i] = step(a, i)
    return a[-1]
print(sum(helper_read(20000) for step in range(1000)))
""",
    "helper_write": """def put(a, i):
    a[i] = a[i-1] - a[i-2] + i
def helper_write(n):
    a = [3] * n
    for i in range(n):
        put(a, i)
    return a[-1]
print(sum(helper_write(20000) for step in range(1000)))
""",
    "pair": """def apply(n):
    a = [3] * n
    for i in range(n):
        a[i] = a[i-1] - a[i-2] + i
    return a[-1] + a[-2]
print(sum(apply(20000) for step in range(1000)))
""",
    "branch": """def apply(n):
    a = [1] * n
    for i in range(n):
        if i & 1:
            a[i] = a[i-1] + i
        else:
            a[i] = a[i-2] - i
    return a[-1]
print(sum(apply(20000) for step in range(1000)))
""",
    "both": """def apply(n):
    a = [1] * n
    for i in range(n):
        a[i] = i * 2
        if i & 1:
            a[i] += a[i-1]
    return a[-1]
print(sum(apply(20000) for step in range(1000)))
""",
    "cond": """def apply(n):
    a = [7] * n
    for i in range(n):
        p = a[i-1]
        if i & 1:
            t = p + 1
        else:
            t = i - 1
        a[i] = t
    return a[-1]
print(sum(apply(20000) for step in range(1000)))
""",
    "skip": """def apply(n):
    a = [7] * n
    for i in range(n):
        if i & 1:
            a[i] = a[i-1] + i
    return a[-1] + a[-2]
print(sum(apply(20000) for step in range(1000)))
""",
    "four": """def apply(n):
    a = [-0.0] * n
    for i in range(n):
        a[i] = a[i-4] * 0.5 - i
    return a[-4] + a[-1]
print(sum(apply(20000) for step in range(1000)))
""",
    "reread": """def apply(n):
    a = [2] * n
    total = 0
    for i in range(n):
        a[i] = i
        total += a[i-1]
    return total
print(sum(apply(20000) for step in range(1000)))
""",
    "rolling": """def apply(n):
    data = [7] * n
    for i in range(n):
        data[i] = data[i - 1] + i
    return data[-1]
print(sum(apply(20000) for step in range(1000)))
""",
    "previous_sum": """def apply(n):
    data = [3] * n
    total = 0
    for i in range(n):
        total += data[i - 1]
        data[i] = i + 1
    return total
print(sum(apply(20000) for step in range(1000)))
""",
    "computed_bounds": """def apply(n):
    prefix = str(n)
    total = 0
    for i in range(2 * n - 1, 0, -2):
        total += i * i
    return prefix, total, i
print(apply(1000000))
""",
    "two_stores": """from array import array
from hashlib import sha256
def apply(data):
    for i in range(len(data)):
        data[i] += 3.
        data[i] *= 0.5
data = array("d", range(20000))
for step in range(1000):
    apply(data)
print(sha256(data).hexdigest())
""",
    "read_back": """from array import array
from hashlib import sha256
def apply(data):
    total = 0.0
    for i in range(len(data)):
        data[i] += 1.0
        total += data[i]
    return total
data = array("d", range(20000))
print(sum(apply(data) for step in range(1000)), sha256(data).hexdigest())
""",
    "scratch": """def apply(n):
    data = [0]*n
    total = 0
    for i in range(n):
        data[i] = i + 1
        total += data[i] * data[i]
    return total
print(sum(apply(20000) for step in range(1000)))
""",
    "fields": """class Point:
    def __init__(self):
        self.x = 1.
        self.y = 2.
def apply(points, n):
    total = 0.
    for i in range(n):
        for p in points:
            p.x += 1.
            p.y += p.x
            total += p.x + p.y
    return total
points = [Point() for _ in range(40)]
print(apply(points, 250000), [(p.x, p.y) for p in points])
""",
}


def trained(path, launchers):
    """Populate separate caches before timing ordinary 'run' repeat launches."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from bench_external import launch, wait_for_worker

    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_"))}
    env.update(PYTHONHASHSEED="0", PYTHON_JIT="0")
    expected = launch([sys.executable], path, env)[1]
    caches = [path.parent / (path.stem + str(i)) for i in range(2)]
    for side, exe in enumerate(launchers):
        env["RECOMPYLER_LIBRARY_CACHE"] = str(caches[side])
        launch([exe, "run"], path, env, expected)
        wait_for_worker(caches[side])
        _, _, stats = launch([exe, "run", "--stats"], path, env, expected)
        print(path.stem, side, stats.strip(), flush=True)

    def measure(side):
        env["RECOMPYLER_LIBRARY_CACHE"] = str(caches[side])
        ms, _, _ = launch([launchers[side], "run"], path, env, expected)
        return ms

    return measure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("current", type=Path)
    parser.add_argument("--pairs", type=int, default=12)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=list(CASES))
    parser.add_argument("--warm", action="store_true", help="time ordinary launches after cache publication")
    parser.add_argument("--elements", type=int, help="set history length, keeping about 20 million iterations")
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("positive pair count required")
    if args.elements is not None and (
            not 256 <= args.elements <= 20000000
            or set(args.cases) - {"four", "delay", "mixed_delay", "long_delay"}):
        parser.error("--elements requires 256 to 20000000 and explicit long-history cases")
    with TemporaryDirectory() as root:
        for name in args.cases:
            path = Path(root) / (name + ".py")
            source = CASES[name]
            if args.elements is not None:
                source = source.split("print(sum(", 1)[0]
                source += f"print(sum(apply({args.elements}) for step in range({20000000 // args.elements})))\n"
            path.write_text(source, encoding="utf8")
            if args.warm:
                measure = trained(path, (args.previous.resolve(), args.current.resolve()))
            else:
                measure = session(path, args.current.resolve(), 1, False, args.previous.resolve())
            samples = [[], []]
            counts = {}
            for pair in range(args.pairs + 1):
                for side in (pair % 2, 1 - pair % 2):
                    if args.warm:
                        elapsed = measure(side)
                        if pair:
                            samples[side].append((elapsed,))
                        continue
                    elapsed, job, stats = measure(side)
                    if (side and not stats[1]) or counts.setdefault(side, stats) != stats:
                        raise RuntimeError((name, side, stats))
                    if pair:
                        samples[side].append((elapsed, job))
            if counts:
                print(name, counts, flush=True)
            for i, label in enumerate(("process",) if args.warm else ("process", "job")):
                a, b = [[sample[i] for sample in series] for series in samples]
                wins = sum(x > y for x, y in zip(a, b))
                print(f"{label} {median(a):.3f} -> {median(b):.3f} ms "
                      f"{median(a)/median(b):.3f}x {wins}/{args.pairs}", flush=True)


if __name__ == "__main__":
    main()
