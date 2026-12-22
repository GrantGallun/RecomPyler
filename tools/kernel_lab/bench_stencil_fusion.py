"""Toggle Tier-0 register forwarding or compare two launchers with fusion enabled."""
import argparse
import inspect
import os
from pathlib import Path
import re
from statistics import geometric_mean, median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns


def logistic(n):
    x = 0.22
    for i in range(n):
        x = 3.72 * x * (1.0 - x)
    return x


def weighted(n):
    total = 1
    for i in range(n):
        total += (i * 3 + 7) * (i ^ 5)
    return total


def masked(n):
    x = 42
    for i in range(n):
        x = ((x ^ i) + 21) * 17 & 0x7fffffff
    return x


def ratios(n):
    total = 0.0
    for i in range(n):
        total += (i * 0.25 + 0.125) / (i + 1.0)
    return total


def dot(xs, ys):
    total = 0.0
    for i in range(len(xs)):
        total += xs[i] * ys[i]
    return total


CASES = ((logistic, "1200000"), (weighted, "1200000"), (masked, "1200000"),
         (ratios, "1200000"), (dot, "[1.5]*300000, [2.0]*300000"))
FLAG = "RECOMPYLER_STENCIL_FUSION"


def kernel(fn, args):
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import compile_stencil

    expected = fn(*args)
    spec = compile_stencil(fn)
    if not spec:
        raise RuntimeError(fn.__name__)

    def measure(side):
        os.environ[FLAG] = str(side)
        start = perf_counter_ns()
        handle = adapter.install_stencil(fn, *spec)
        setup = perf_counter_ns() - start
        try:
            start = perf_counter_ns()
            value = fn(*args)
            elapsed = perf_counter_ns() - start
            owner = handle.owner
            if value != expected or owner.hits != 1 or bool(owner.fusion[0]) != bool(side):
                raise RuntimeError((fn.__name__, value, expected, owner.hits, owner.fusion))
            return elapsed / 1e6, setup / 1e3, owner.fusion
        finally:
            handle.close()

    return measure


def session(script, launcher, count, require_fusion, previous=None):
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHON_JIT="0")
    for key in ("PYTHONPATH", "PYTHONOPTIMIZE", "RECOMPYLER_JIT"):
        env.pop(key, None)
    expected = subprocess.check_output([sys.executable, script], env=env, timeout=30) * count
    flags = ["session", "--native", "--stats", "--repeat", str(count), script]

    def measure(side):
        enabled = bool(side or previous)
        env[FLAG] = str(int(enabled))
        command = [launcher if side or not previous else previous, *flags]
        start = perf_counter_ns()
        run = subprocess.run(command, env=env, capture_output=True, timeout=60)
        elapsed = perf_counter_ns() - start
        groups = re.findall(rb"fusion_groups=(\d+)", run.stderr)
        jobs = re.findall(rb"wall_ms=([\d.]+)", run.stderr)
        if (run.returncode or run.stdout != expected or len(jobs) != count or len(groups) != count
                or (not enabled and any(map(int, groups)))
                or (require_fusion and (run.stderr.count(b"native_hits=1 ") != count
                    or any(bool(int(g)) != enabled for g in groups)))):
            raise RuntimeError((script.name, side, run.stderr[:600]))
        hits = re.findall(rb"native_hits=(\d+)", run.stderr)
        loops = re.findall(rb"carried_loops=(\d+)", run.stderr)
        vectors = re.findall(rb"simd_hits=(\d+)", run.stderr)
        return elapsed / 1e6, sum(map(float, jobs)), (sum(map(int, groups)),
                                                      sum(map(int, hits)), sum(map(int, loops)),
                                                      sum(map(int, vectors)))

    return measure


def suite(root, args):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if args.planner:
        from _planner_cases import WORKLOADS
    else:
        from bench_suite import WORKLOADS

    process, job = [], []
    for name in (args.cases or WORKLOADS):
        source = WORKLOADS[name]
        script = root / (name + ".py")
        script.write_text(source + "\nprint(run())\n")
        measure = session(script, args.launcher, args.repeat, False, args.previous)
        counters = [measure(side)[2] for side in (0, 1)]
        samples = [[], []]
        for pair in range(args.pairs):
            for side in (pair % 2, 1 - pair % 2):
                row = measure(side)
                if row[2] != counters[side]:
                    raise RuntimeError((name, side, counters, row))
                samples[side].append(row)
        a, b = (median(row[0] for row in panel) for panel in samples)
        x, y = (median(row[1] for row in panel) for panel in samples)
        wins = sum(old[1] > new[1] for old, new in zip(*samples))
        process.append(a / b)
        job.append(x / y)
        print(f"{name} counters={counters} process {a:.3f} -> {b:.3f} ms {a/b:.3f}x"
              f" job {x:.3f} -> {y:.3f} ms {x/y:.3f}x {wins}/{args.pairs}", flush=True)
    print(f"geomean process {geometric_mean(process):.3f}x job {geometric_mean(job):.3f}x")


def compare_runs(root, args):
    """Time normal CLI launches with isolated caches, including their repeat paths."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from bench_external import launch, wait_for_worker
    from bench_suite import WORKLOADS

    env = dict(os.environ, PYTHONHASHSEED="0", PYTHON_JIT="0")
    for key in ("PYTHONPATH", "PYTHONOPTIMIZE", "RECOMPYLER_JIT", FLAG):
        env.pop(key, None)
    for name in args.runs:
        script = root / (name + ".py")
        script.write_text(WORKLOADS[name] + "\nprint(run())\n")
        expected = launch([sys.executable], script, env)[1]
        cold, repeat = [[], []], [[], []]
        if args.settled:
            for side, launcher in enumerate((args.previous, args.launcher)):
                cache = root / f"{name}-0-{side}"
                env["RECOMPYLER_LIBRARY_CACHE"] = str(cache)
                launch([launcher, "run"], script, env, expected)
                wait_for_worker(cache)
        series = (("repeat", repeat),) if args.settled else (("first", cold), ("repeat", repeat))
        for pair in range(args.pairs):
            for side in (pair % 2, 1 - pair % 2):
                cmd = [(args.previous, args.launcher)[side], "run"]
                cache = root / f"{name}-{0 if args.settled else pair}-{side}"
                env["RECOMPYLER_LIBRARY_CACHE"] = str(cache)
                for _, samples in series:
                    samples[side].append(launch(cmd, script, env, expected)[0])
                    wait_for_worker(cache)
        for label, samples in series:
            a, b = map(median, samples)
            wins = sum(old > new for old, new in zip(*samples))
            print(f"{name} {label} {a:.3f} -> {b:.3f} ms {a/b:.3f}x {wins}/{args.pairs}",
                  flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", type=Path)
    parser.add_argument("--previous", type=Path, help="use this launcher as baseline with fusion on")
    parser.add_argument("--pairs", type=int, default=12)
    parser.add_argument("--repeat", type=int, help="jobs per session, default 1 for suite and 8 for kernels")
    parser.add_argument("--cases", nargs="+", metavar="NAME", help="restrict --suite to these workloads")
    parser.add_argument("--settled", action="store_true", help="reuse one trained cache per launcher in --runs")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--suite", action="store_true", help="compare bench_suite session workloads")
    mode.add_argument("--planner", action="store_true", help="compare focused planner workloads")
    mode.add_argument("--runs", nargs="+", metavar="NAME", help="compare first and repeat run by workload")
    args = parser.parse_args()
    if args.planner:
        if not args.previous:
            parser.error("--planner requires --previous and --launcher")
        args.suite = True
    if args.cases and not args.suite:
        parser.error("--cases requires --suite")
    if args.settled and not args.runs:
        parser.error("--settled requires --runs")
    if args.runs and args.repeat is not None:
        parser.error("--repeat only applies to session benchmarks")
    if args.repeat is None:
        args.repeat = 1 if args.suite else 8
    if args.pairs < 1 or args.repeat < 1 or ((args.suite or args.previous) and not args.launcher):
        parser.error("positive counts required, --suite and --previous require --launcher")
    with TemporaryDirectory() as directory:
        if args.runs:
            if not args.previous:
                parser.error("--runs requires --previous and --launcher")
            return compare_runs(Path(directory), args)
        if args.suite:
            return suite(Path(directory), args)
        for fn, arguments in CASES:
            if args.launcher:
                script = Path(directory) / (fn.__name__ + ".py")
                script.write_text(inspect.getsource(fn) + f"\nprint({fn.__name__}({arguments}))\n")
                measure = session(script, args.launcher, args.repeat, True, args.previous)
            else:
                inputs = ([1.5]*300000, [2.0]*300000) if fn is dot else (int(arguments),)
                measure = kernel(fn, inputs)
            times, installs = [[], []], [[], []]
            measure(0)
            _, _, stats = measure(1)
            for i in range(args.pairs):
                for side in (i % 2, 1 - i % 2):
                    elapsed, setup, _ = measure(side)
                    times[side].append(elapsed)
                    installs[side].append(setup)
            off, on = map(median, times)
            wins = sum(a > b for a, b in zip(*times))
            if args.launcher:
                a, b = map(median, installs)
                extra = f" job total {a:.3f} -> {b:.3f} ms {a/b:.3f}x counters={stats}"
            else:
                a, b = map(median, installs)
                extra = f" install {a:.1f} -> {b:.1f} us, fusion={stats}"
            print(f"{fn.__name__} {off:.4f} -> {on:.4f} ms {off/on:.3f}x {wins}/{args.pairs}{extra}",
                  flush=True)


if __name__ == "__main__":
    main()
