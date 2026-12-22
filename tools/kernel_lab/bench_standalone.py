"""Compare fresh launches of the same checksum with a primed file cache."""
import argparse
from itertools import permutations
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--launcher', required=True, type=Path)
    parser.add_argument('--output', type=Path, required=True, help='new standalone executable')
    parser.add_argument('--rounds', type=int, default=3, help='six permutations per round')
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error('need at least one round')
    root = Path(__file__).resolve().parents[2]
    source = root / 'examples/scalar_kernel.py'
    exe = args.output.resolve()
    start = time.perf_counter()
    subprocess.run([sys.executable, root / 'tools/build_standalone.py', source, '-o', exe], check=True)
    print(f'build {time.perf_counter() - start:.3f} s')
    with TemporaryDirectory() as tmp:
        script = Path(tmp) / 'checksum.py'
        script.write_text(source.read_text() +
                          '\nimport sys\nprint(checksum(int(sys.argv[1]), int(sys.argv[2])))\n')
        env = dict(os.environ, PYTHON_JIT='0', RECOMPYLER_LIBRARY_CACHE=str(Path(tmp) / 'cache'))
        env.pop('PYTHONPATH', None)
        commands = [[sys.executable, script], [args.launcher.resolve(), 'run', script], [exe]]
        for n in (0, 10000, 1000000):
            def run(idx):
                start = time.perf_counter_ns()
                proc = subprocess.run([*commands[idx], str(n), '42'], cwd=tmp, env=env,
                                      capture_output=True, timeout=20, check=True)
                return (time.perf_counter_ns() - start) / 1e6, proc.stdout
            _, reference = run(0)
            samples = [[], [], []]
            for idx in (1, 2, 1):
                if run(idx)[1] != reference:
                    raise ValueError('warmup output mismatch')
            for _ in range(args.rounds):
                for order in permutations(range(3)):
                    for idx in order:
                        elapsed, stdout = run(idx)
                        if stdout != reference:
                            raise ValueError(f'output mismatch at {n} for {commands[idx]}')
                        samples[idx].append(elapsed)
            py, rp, native = map(median, samples)
            wins = sum(x < y for x, y in zip(samples[2], samples[1]))
            print(f'n={n:7d} CPython {py:7.2f} ms  RecomPyler {rp:7.2f} ms  standalone '
                  f'{native:6.2f} ms  {rp/native:.2f}x vs launcher ({wins}/{len(samples[1])})')


if __name__ == '__main__':
    main()
