"""Run unmodified CLI entry points with the same files, stdin and arguments.

The first launch uses an empty per-case cache. Check exit status and all stdout
bytes before recording any sample, including the diagnostic launch. Each pair
alternates execution order. With --with-runtime, cycle through all six orders
of stock Python, bundled Python and the launcher. Inputs come from this checkout.
"""
import argparse
from itertools import permutations
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

from bench_external import wait_for_worker

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "src/_recompyler_run.py"
DOC = "README.md"
CASES = {
    "base64": (DOC,),
    "json.tool": ("--sort-keys", "tests/support/language_matrix/verdicts.json"),
    "ast": ("--no-type-comments", "tools/bench_suite.py"),
    "tokenize": ("--exact", SOURCE),
    "markdown": ("-x", "tables", "-x", "fenced_code", DOC),
    "pygments": ("-l", "python", "-f", "html", SOURCE),
    "charset_normalizer": ("--minimal", DOC),
    "tqdm": ("--disable",),
}


def benchmark(name, launcher, pairs, root, reference=None, runtime=None):
    args = ["-m", name, *CASES[name]]
    data = (ROOT / DOC).read_bytes() if name == "tqdm" else b""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_"))}
    env.update(PYTHONHASHSEED="0", PYTHON_JIT="0")
    commands = [[reference, "run"] if reference else [sys.executable], [launcher, "run"]]
    if runtime:
        commands.append([runtime])
    caches = [root / (name + str(i)) for i in range(len(commands))]

    def launch(cmd, side=0):
        env["RECOMPYLER_LIBRARY_CACHE"] = str(caches[side])
        start = time.perf_counter()
        result = subprocess.run([*cmd, *args], cwd=ROOT, input=data, env=env,
                                capture_output=True, timeout=60)
        elapsed = 1000 * (time.perf_counter() - start)
        if result.returncode:
            raise RuntimeError(f"{cmd} exited {result.returncode}: {result.stderr[-500:]!r}")
        if expected is not None and result.stdout != expected:
            pos = next((i for i, (a, b) in enumerate(zip(expected, result.stdout)) if a != b),
                       min(len(expected), len(result.stdout)))
            raise ValueError(f"{cmd} differs from CPython at byte {pos}")
        return elapsed, result

    expected = None
    expected = launch([sys.executable])[1].stdout
    if not expected:
        raise ValueError("empty reference output")
    if reference:
        launch(commands[0])
        wait_for_worker(caches[0])
    if runtime:
        launch(commands[2], 2)
    first, _ = launch(commands[1], 1)
    wait_for_worker(caches[1])
    _, info = launch([*commands[1], "--stats"], 1)
    mode = next((s[5:] for s in info.stderr.decode(errors="replace").split()
                 if s.startswith("mode=")), "unmonitored")
    samples = [[] for _ in commands]
    orders = tuple(permutations(range(len(commands))))
    for i in range(pairs):
        for side in orders[i % len(orders)]:
            elapsed, _ = launch(commands[side], side)
            samples[side].append(elapsed)
    base, repeat = map(statistics.median, samples[:2])
    wins = sum(a > b for a, b in zip(*samples[:2]))
    row = (f"{name:19} {len(expected):8} {base:8.2f} {first:8.2f} {repeat:8.2f} "
           f"{base/repeat:6.3f}x {wins:2}/{pairs}")
    ratios = [base / repeat]
    if runtime:
        plain = statistics.median(samples[2])
        wins = sum(a > b for a, b in zip(samples[2], samples[1]))
        row += f" {plain:8.2f} {plain/repeat:6.3f}x {wins:2}/{pairs}"
        ratios.append(plain / repeat)
    print(f"{row} {mode}", flush=True)
    return ratios


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", required=True, type=Path)
    baseline = parser.add_mutually_exclusive_group()
    baseline.add_argument("--reference", type=Path, help="compare to an earlier module-capable launcher")
    baseline.add_argument("--with-runtime", action="store_true",
                          help="also compare to runtime/python.exe alongside the launcher")
    parser.add_argument("--pairs", type=int, help="samples per command, default 8 or 12 with runtime")
    parser.add_argument("--cases", choices=CASES, nargs="+", default=list(CASES))
    args = parser.parse_args()
    runtime = args.launcher.resolve().parent / "runtime/python.exe" if args.with_runtime else None
    if args.pairs is None:
        args.pairs = 12 if runtime else 8
    if runtime and (not runtime.is_file() or args.pairs % 6):
        parser.error("--with-runtime requires a portable bundle and a multiple of six samples")
    if args.pairs < 1 or len(args.cases) != len(set(args.cases)):
        parser.error("use a positive pair count and distinct cases")
    print(f"Reference: {args.reference or sys.executable}  Launcher: {args.launcher}")
    extra = "  Runtime   Ratio  Wins" if runtime else ""
    print(f"Module                 Bytes     Base    First   Repeat   Ratio  Wins{extra} Mode")
    ratios = []
    with tempfile.TemporaryDirectory(prefix="rp-mod-") as tmp:
        for name in args.cases:
            try:
                ratios.append(benchmark(name, args.launcher.resolve(), args.pairs, Path(tmp),
                                        args.reference.resolve() if args.reference else None, runtime))
            except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
                print(f"{name} FAILED: {exc}", flush=True)
    if len(ratios) != len(args.cases):
        raise SystemExit(1)
    for label, values in zip(("reference", "runtime"), zip(*ratios)):
        print(f"Repeat geomean vs {label} {statistics.geometric_mean(values):.3f}x")


if __name__ == "__main__":
    main()
