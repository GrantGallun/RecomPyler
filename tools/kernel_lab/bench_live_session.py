"""Send one argument list at a time and verify the entire reply before sending more."""
import argparse
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

import numpy as np


SCRIPT = """import sys
import numpy as np
def inputs():
    return int(sys.argv[1]), float(sys.argv[2])
n, low = inputs()
x = np.linspace(low, 0.95, n)
for i in range(64):
    x = 3.72 * x * (1.0 - x)
sys.stdout.buffer.write(x.tobytes())
"""


def probe(launcher, root, count):
    script = root / "live case.py"
    script.write_text(SCRIPT, encoding="utf-8")
    env = dict(os.environ, PYTHONHASHSEED="0", PYTHON_JIT="0", RECOMPYLER_ARRAY_LOOPS="1")
    for key in ("PYTHONPATH", "RECOMPYLER_ARRAY_SIMD", "PYTHONOPTIMIZE"):
        env.pop(key, None)
    try:
        import psutil
    except ImportError:
        psutil = None
    command = [str(launcher), "session", "--arrays", "--stats", "--jobs", "-", str(script)]
    timings, rss = [], []
    with (root / "stats.txt").open("w+b") as log:
        started = perf_counter_ns()
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=log, env=env) as child:
            process = psutil.Process(child.pid) if psutil else None
            try:
                for i in range(count):
                    n = 512 if i % 8 == 7 else 65537 + i % 31
                    low = 0.05 + i / (10 * count)
                    request = (json.dumps([str(n), str(low)]) + "\n").encode()
                    start = perf_counter_ns()
                    child.stdin.write(request)
                    child.stdin.flush()
                    data = child.stdout.read(n * 8)
                    end = perf_counter_ns()
                    timings.append((end - start) / 1e6)
                    if not i:
                        print(f"First reply including launch {(end - started)/1e6:.2f} ms")
                    if process:
                        rss.append(process.memory_info().rss / 2**20)
                    x = np.linspace(low, 0.95, n)
                    for _ in range(64):
                        x = 3.72 * x * (1.0 - x)
                    if data != x.tobytes():
                        raise ValueError(f"incorrect result on job {i+1}")
                child.stdin.close()
                if child.wait(timeout=20) or child.stdout.read():
                    raise RuntimeError("session failed or wrote unexpected data")
            finally:
                if child.poll() is None:
                    child.kill()
        log.seek(0)
        stats = log.read()
    if (stats.count(b"backend=avx2") != count - count // 8
            or stats.count(b"array_loops=0") != count // 8):
        raise RuntimeError("unexpected number of accelerated or fallback jobs")
    warm = sorted(t for i, t in enumerate(timings) if i and i % 8 != 7)
    print(f"{count} replies verified, {count - count//8} AVX2, {count//8} fallback")
    print(f"Warm large replies median {median(warm):.3f} ms, p95 {warm[(95*len(warm)-1)//100]:.3f} ms")
    if rss:
        print(f"RSS MiB, first 32 median {median(rss[:32]):.2f}, "
              f"last 32 median {median(rss[-32:]):.2f}, peak sampled {max(rss):.2f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("launcher", type=Path)
    parser.add_argument("--jobs", type=int, default=256)
    args = parser.parse_args()
    if args.jobs < 2:
        parser.error("use at least two jobs")
    with TemporaryDirectory(prefix="rp live ") as tmp:
        probe(args.launcher, Path(tmp), args.jobs)
