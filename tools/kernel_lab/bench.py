"""Test explicit kernel substitutions with stock Python and a portable release.

Build packed_graph.pyx with build_graph.py first. No changes are made to any
installed library or to the default compiler. All times are milliseconds.
"""
import argparse
import os
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
from bench_external import CASES, launch, wait_for_worker

LIB = TOOLS.parent / ".cache" / "kernel_lab" / "lib"
PRELUDE = "import sys\nfrom time import perf_counter_ns as clock\n"
FINISH = """
print('timing', setup / 1e6, work / 1e6, file=sys.stderr)
"""


def driver(case, candidate, large, reuse=False):
    # Share setup and output with the established package drivers. Only the
    # region between clock calls changes. Check stock stdout independently.
    source = original(case, large)
    if case == "yaml":
        prefix = source.split("print(yaml.safe_dump", 1)[0]
        call = ("yaml.dump(yaml.load(config, Loader=yaml.CSafeLoader), Dumper=yaml.CSafeDumper)"
                if candidate else "yaml.safe_dump(yaml.safe_load(config))")
        return prefix + PRELUDE + f"""
setup = 0
t = clock()
output = {call}
work = clock() - t
print(output)
""" + FINISH
    if case == "networkx":
        prefix, rest = source.split("for i in range(", 1)
        queries = int(rest.split(")", 1)[0])
        prepare = (f"sys.path.insert(0, {str(LIB)!r})\nfrom _rp_graph import PackedGraph\n"
                   "snapshot = PackedGraph(graph)" if candidate else "")
        call = ("snapshot.distances((i, 0))" if candidate
                else "nx.single_source_dijkstra_path_length(graph, (i, 0))")
        return prefix + PRELUDE + f"""
t = clock()
{prepare}
setup = clock() - t
work = 0
for i in range({queries}):
    t = clock()
    distances = {call}
    work += clock() - t
    print(sorted(distances.items()))
""" + FINISH
    if case == "numpy":
        prefix, loop = source.split("for i in range(80):", 1)
        body = "for i in range(80):" + loop.split("print(x.tobytes()", 1)[0]
        if candidate:
            # Independent elements, no shared writes. Preserve NumPy's own
            # sin and arithmetic at every step, in the original order.
            body = """from concurrent.futures import ThreadPoolExecutor
def evolve(x):
    for i in range(80):
        x = np.sin(x) + 0.02 * x
    return x
with ThreadPoolExecutor(max_workers=4) as pool:
    x = np.concatenate(list(pool.map(evolve, np.array_split(x, 4))))
"""
            if reuse:
                # Two private arrays per worker. Read x for the final time
                # before overwriting it with the product on each iteration.
                body = """from concurrent.futures import ThreadPoolExecutor
def evolve(chunk):
    x = chunk.copy()
    y = np.empty_like(x)
    for i in range(80):
        np.sin(x, out=y)
        np.multiply(0.02, x, out=x)
        np.add(y, x, out=x)
    return x
workers = 8 if x.size >= 1000000 else 4
with ThreadPoolExecutor(max_workers=workers) as pool:
    x = np.concatenate(list(pool.map(evolve, np.array_split(x, workers))))
"""
        return prefix + PRELUDE + "setup = 0\nt = clock()\n" + body + """
work = clock() - t
print(x.tobytes().hex())
""" + FINISH
    raise ValueError(case)


def original(case, large):
    source = CASES[case]
    if not large:
        return source
    if case == "networkx":
        return source.replace("(38, 38)", "(96, 96)").replace("range(24)", "range(64)")
    if case == "yaml":
        return source.replace("range(300)", "range(1800)")
    return source.replace("100000)", "1000000)")


def compare(root, launcher, name, large, pairs, reuse=False):
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHON_JIT="0")
    env.pop("PYTHONPATH", None)
    script = root / "workload.py"
    script.write_text(original(name, large), encoding="utf-8")
    stock = [sys.executable]
    _, expected, _ = launch(stock, script, env)
    runner = [str(launcher), "run"]
    samples = [[], [], []]
    paths = []
    for side in range(3):
        path = root / f"sample_{side}.py"
        path.write_text(driver(name, side == 2, large, reuse), encoding="utf-8")
        paths.append(path)
    # Rotate all six orders. Every run, including setup and import, starts
    # a fresh process. Let its worker finish before launching the next one.
    orders = [(0, 1, 2), (2, 1, 0), (1, 2, 0), (0, 2, 1), (2, 0, 1), (1, 0, 2)]
    for i in range(pairs):
        for side in orders[i % len(orders)]:
            cache = root / f"{name}-{large}-{i}-{side}"
            env["RECOMPYLER_LIBRARY_CACHE"] = str(cache)
            ms, _, stderr = launch(stock if side == 0 else runner, paths[side], env, expected)
            wait_for_worker(cache)
            line = next(line for line in stderr.splitlines() if line.startswith("timing "))
            setup, body = map(float, line.split()[1:])
            samples[side].append((ms, setup + body, setup, body))
    baseline = [median(row[k] for row in samples[1]) for k in range(4)]
    for label, group in zip(("stock", "current", "candidate"), samples):
        wall, region, setup, body = [median(row[k] for row in group) for k in range(4)]
        wins = sum(new[0] < old[0] for old, new in zip(samples[1], group))
        print(f"{name:10} {'large' if large else 'base':5} {label:10} {wall:8.2f} "
              f"{region:8.2f} {setup:7.2f} {body:8.2f} {baseline[0]/wall:6.2f} "
              f"{baseline[1]/region:6.2f} {wins if label == 'candidate' else '-'}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", required=True, type=Path)
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--large", action="store_true", help="also run larger inputs")
    parser.add_argument("--reuse", action="store_true",
                        help="use private NumPy buffers and up to eight threads")
    parser.add_argument("--cases", nargs="+", choices=("yaml", "networkx", "numpy"),
                        default=["yaml", "networkx", "numpy"])
    args = parser.parse_args()
    if args.pairs < 1 or len(set(args.cases)) != len(args.cases):
        parser.error("use a positive pair count and distinct cases")
    print("case       size  mode           wall   region   setup     body  wallX regionX wins")
    with TemporaryDirectory(prefix="rp-kernels-") as tmp:
        for large in ([False, True] if args.large else [False]):
            for case in args.cases:
                compare(Path(tmp), args.launcher.resolve(strict=True), case, large,
                        args.pairs, args.reuse)


if __name__ == "__main__":
    main()
