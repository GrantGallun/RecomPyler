"""Compare fresh native and hosted launches with a primed file cache."""
import argparse
from array import array
from itertools import permutations
import os
from pathlib import Path
from random import Random
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


_ARRAY_DRIVER = """
import array
import os
import sys

def load(path):
    data = array.array('d')
    with open(path, 'rb') as f:
        data.fromfile(f, os.path.getsize(path) // 8)
    return data

print(format(main(load(sys.argv[1]), load(sys.argv[2]), float(sys.argv[3])), '.17g'))
"""


def inputs(workload, tmp, n):
    if workload == 'prime_sieve':
        return [str(n)]
    if workload != 'weighted_sum':
        return [str(n), '42']
    rng = Random(42)
    names = ['values.bin', 'weights.bin']
    for name in names:
        with (Path(tmp) / name).open('wb') as f:
            array('d', (rng.uniform(-1.0, 1.0) for _ in range(n))).tofile(f)
    return [*names, '0.125']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--launcher', required=True, type=Path)
    parser.add_argument('--native-run', action='store_true', help='measure run --native as the hosted command')
    parser.add_argument('--output', type=Path, required=True, help='new standalone executable')
    parser.add_argument('--rounds', type=int, default=3, help='six permutations per round')
    parser.add_argument('--workload', choices=('scalar_kernel', 'linked_checksum', 'weighted_sum', 'prime_sieve'),
                        default='scalar_kernel')
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error('need at least one round')
    root = Path(__file__).resolve().parents[2]
    source = root / 'examples' / f'{args.workload}.py'
    exe = args.output.resolve()
    start = time.perf_counter()
    subprocess.run([sys.executable, root / 'tools/build_standalone.py', source, '-o', exe], check=True)
    print(f'build {time.perf_counter() - start:.3f} s')
    with TemporaryDirectory() as tmp:
        script = Path(tmp) / source.name
        entry = 'checksum' if args.workload == 'scalar_kernel' else 'main'
        driver = (_ARRAY_DRIVER if args.workload == 'weighted_sum' else
                  f'\nimport sys\nprint({entry}(int(sys.argv[1]), int(sys.argv[2])))\n')
        if args.workload == 'prime_sieve':
            driver = '\nimport sys\nprint(main(int(sys.argv[1])))\n'
        script.write_text(source.read_text() + driver)
        env = dict(os.environ, PYTHON_JIT='0', RECOMPYLER_LIBRARY_CACHE=str(Path(tmp) / 'cache'))
        env.pop('PYTHONPATH', None)
        env.pop('RECOMPYLER_NATIVE_RUN', None)
        env.pop('RECOMPYLER_STENCIL_CACHE', None)
        flags = ['--native'] if args.native_run else []
        commands = [[sys.executable, script], [args.launcher.resolve(), 'run', *flags, script], [exe]]
        for n in (0, 10000, 1000000):
            argv = inputs(args.workload, tmp, n)
            def run(idx):
                start = time.perf_counter_ns()
                proc = subprocess.run([*commands[idx], *argv], cwd=tmp, env=env,
                                      capture_output=True, timeout=20, check=True)
                return (time.perf_counter_ns() - start) / 1e6, proc.stdout
            _, reference = run(0)
            samples = [[], [], []]
            for idx in (1, 2, 1):
                if run(idx)[1] != reference:
                    raise ValueError('warmup output mismatch')
            if args.native_run:
                probe = subprocess.run([args.launcher.resolve(), 'run', '--native', '--stats', script, *argv],
                                       cwd=tmp, env=env, capture_output=True, timeout=20, check=True)
                if b'mode=native-run' not in probe.stderr or probe.stdout != reference:
                    raise ValueError(f'no native hit for {n}: {probe.stderr!r}')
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
