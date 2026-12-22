"""Paired portable-launch measurements with independent persistent caches."""
import argparse
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter_ns

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bench_external import wait_for_worker
from bench_suite import WORKLOADS


def measure(root, key, programs, pairs, cold, *, user_site=False):
    session = key.startswith("session")
    script = root / (key + ".py")
    source = "print(1)" if key == "session_empty" else WORKLOADS[key.removeprefix("session_")] + "\nprint(run())"
    script.write_text(source, encoding="utf8")
    options = ["session", "--native", "--repeat", "1"] if session else ["run"]
    env = dict(os.environ, PYTHON_JIT="0", PYTHONNOUSERSITE="1")
    if user_site:
        env.pop("PYTHONNOUSERSITE", None)
    env.pop("PYTHONPATH", None)
    env.pop("RECOMPYLER_JIT", None)
    env.pop("RECOMPYLER_STENCIL_CACHE", None)
    expected = subprocess.check_output([sys.executable, str(script)], env=env, timeout=30)
    samples = [[], []]
    for i in range(pairs + (not cold)):
        for side in (i % 2, 1 - i % 2):
            cache = root / f"{key}-{side}-{i if cold else 0}"
            env["RECOMPYLER_LIBRARY_CACHE"] = str(cache)
            start = perf_counter_ns()
            result = subprocess.run([programs[side], *options, "--stats", str(script)],
                                    env=env, capture_output=True, timeout=60, check=True)
            elapsed = (perf_counter_ns() - start) / 1e6
            if result.stdout != expected:
                raise RuntimeError((key, side, result.stdout, expected))
            if not session and (cold or i == 0):
                wait_for_worker(cache)
            if not cold and i == 0:
                continue
            match = re.search(rb"\bcompile(?:_ms)?=([0-9.]+)", result.stderr)
            samples[side].append((elapsed, float(match[1]) if match else None,
                                  b"stencil_reused=" in result.stderr))
    before, after = samples
    def summarize(rows):
        wall = f"{median(r[0] for r in rows):.2f}ms"
        if any(row[1] is None for row in rows):
            return wall
        return f"{wall} (compile {median(r[1] for r in rows):.2f}ms)"
    wins = sum(a[0] > b[0] for a, b in zip(before, after))
    print(f"{key:23} {summarize(before)} -> {summarize(after)} "
          f"wins={wins}/{pairs} reused={sum(r[2] for r in after)}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("current", type=Path)
    parser.add_argument("--pairs", type=int, default=12)
    parser.add_argument("--cold", action="store_true")
    parser.add_argument("--user-site", action="store_true",
                        help="include installed user-site packages and their startup hooks")
    parser.add_argument("--cases", nargs="+", default=["session_empty", "session_12_array_math",
                        "08_word_score", "11_dict_int_dp", "05_dijkstra", "10_ray_oop"])
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("--pairs must be positive")
    with tempfile.TemporaryDirectory() as d:
        for case in args.cases:
            measure(Path(d), case, (args.previous.resolve(), args.current.resolve()), args.pairs, args.cold,
                    user_site=args.user_site)
