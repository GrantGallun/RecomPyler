"""Compare a script under CPython, ordinary run and run --native."""
import argparse
from itertools import permutations
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bench_external import wait_for_worker


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", required=True, type=Path)
    parser.add_argument("--rounds", type=int, default=4, help="six order permutations per round")
    parser.add_argument("--cold", action="store_true", help="give each process an empty cache")
    compare = parser.add_mutually_exclusive_group()
    compare.add_argument("--compare-simd", action="store_true",
                         help="replace ordinary run with the same native launcher with SIMD disabled")
    compare.add_argument("--compare-fallback", type=Path, metavar="PREVIOUS",
                         help="compare --native fallback to a previous launcher on the same arguments")
    parser.add_argument("script", type=Path)
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("need at least one round")
    if args.compare_fallback and args.cold:
        parser.error("cached fallback needs a warm run")
    launcher = args.launcher.resolve()
    commands = [[sys.executable], [launcher, "run"], [launcher, "run", "--native"]]
    baseline_label = "run"
    if args.compare_simd:
        commands[1] = commands[2]
        baseline_label = "scalar"
    elif args.compare_fallback:
        commands[1] = [args.compare_fallback.resolve(), "run", "--native"]
        baseline_label = "previous"
    env = dict(os.environ, PYTHON_JIT="0")
    for name in ("PYTHONPATH", "RECOMPYLER_NATIVE_RUN", "RECOMPYLER_STENCIL_CACHE", "RECOMPYLER_JIT"):
        env.pop(name, None)

    with TemporaryDirectory() as tmp:
        def launch(idx, sample=0, probe=False):
            cache = Path(tmp) / f"{idx}-{sample if args.cold else 0}"
            env["RECOMPYLER_LIBRARY_CACHE"] = str(cache)
            if args.compare_simd:
                env["RECOMPYLER_STENCIL_SIMD"] = str(int(idx == 2))
            flags = ["--stats"] if probe else []
            command = [*commands[idx], *flags, args.script, *args.args]
            start = perf_counter_ns()
            result = subprocess.run(command, env=env, capture_output=True, timeout=60, check=True)
            ms = (perf_counter_ns() - start) / 1e6
            if idx and (not sample or args.cold):
                wait_for_worker(cache)
            if probe and args.compare_fallback:
                if not any(marker in result.stderr for marker in
                           (b"native_plan=guard-fallback", b"native_plan=cached-unsupported")):
                    raise RuntimeError(f"expected a cached fallback: {result.stderr!r}")
                print(result.stderr.decode(errors="replace").strip())
            elif probe and b"mode=native-run" not in result.stderr:
                raise RuntimeError(f"native route unavailable: {result.stderr!r}")
            if probe and args.compare_simd:
                if (b"simd_loops=0 " in result.stderr) != (idx == 1):
                    raise RuntimeError(f"unexpected SIMD path: {result.stderr!r}")
                print(result.stderr.decode().strip())
            return result.stdout, ms

        expected = launch(0)[0]
        for idx, probe in ((1, False), (2, False), (2, True)):
            output, _ = launch(idx, probe=probe)
            if expected != output:
                raise ValueError(f"warmup mismatch for {commands[idx]}")
        if args.compare_simd and launch(1, probe=True)[0] != expected:
            raise ValueError("scalar probe mismatch")
        samples = [[], [], []]
        for i, order in enumerate(list(permutations(range(3))) * args.rounds, 1):
            for idx in order:
                output, ms = launch(idx, i)
                if expected != output:
                    raise ValueError(f"output mismatch for {commands[idx]}")
                samples[idx].append(ms)
        baseline, hosted, native = map(median, samples)
        wins = sum(a > b for a, b in zip(samples[1], samples[2]))
        route = "fallback" if args.compare_fallback else "native"
        print(f"{'cold' if args.cold else 'warm'} CPython={baseline:.2f} ms "
              f"{baseline_label}={hosted:.2f} ms {route}={native:.2f} ms "
              f"vs CPython={baseline/native:.2f}x vs {baseline_label}={hosted/native:.2f}x "
              f"wins vs {baseline_label}={wins}/{len(samples[1])}")


if __name__ == "__main__":
    main()
