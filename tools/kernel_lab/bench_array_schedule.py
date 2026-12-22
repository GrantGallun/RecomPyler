"""Paired end-to-end NumPy session benchmark including CUDA startup."""
import argparse
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter_ns

SOURCE = """import numpy as np
import hashlib, sys
n = int(sys.argv[1])
steps = int(sys.argv[2])
x = np.linspace(-2.0, 2.0, n)
for i in range(steps):
    x = x * 0.999 + 0.01
print(hashlib.sha256(x).hexdigest(), i)
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("launcher", type=Path)
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--repeat", type=int, default=12)
    parser.add_argument("--size", type=int, default=1048576)
    parser.add_argument("--steps", type=int, default=2048)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as root:
        script = Path(root) / "array_test.py"
        script.write_text(SOURCE, encoding="utf8")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_"))}
        env.update(PYTHON_JIT="0", PYTHONHASHSEED="0")
        argv = [script, str(args.size), str(args.steps)]
        expected = subprocess.check_output([sys.executable, *argv], env=env) * args.repeat
        command = [args.launcher.resolve(), "session", "--arrays", "--stats",
                   "--repeat", str(args.repeat), *argv]
        samples = [[], []]
        for k in range(args.pairs + 1):
            for side in (k % 2, 1 - k % 2):
                env["RECOMPYLER_ARRAY_CUDA"] = str(side)
                start = perf_counter_ns()
                p = subprocess.run(command, env=env, capture_output=True, timeout=120)
                ms = (perf_counter_ns() - start) / 1.e6
                if p.returncode or p.stdout != expected or p.stderr.count(b"array_loops=1") != args.repeat:
                    raise RuntimeError((side, p.stderr[:600]))
                if not k:
                    print(side, p.stderr.count(b"backend=cuda"), "CUDA jobs",
                          p.stderr.count(b"backend=avx2"), "AVX2 jobs", flush=True)
                else:
                    samples[side].append(ms)
        before, after = map(median, samples)
        wins = sum(a > b for a, b in zip(*samples))
        print(f"CPU {before:.3f} ms auto {after:.3f} ms {before/after:.3f}x {wins}/{args.pairs}")


if __name__ == "__main__":
    main()
