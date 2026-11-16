"""Complete workloads for S92; compare only with wave20 TIMING.lock held."""
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time


def arithmetic(n):
    i = 0
    value = 0
    while i < n:
        value = value + i
        i = i + 1
    return value


def recurrence(n):
    i = 0
    value = 7
    while i < n:
        value = (value * 17 + i) % 1000000007
        i = i + 1
    return value


def squares(n):
    i = 0
    while i < n:
        yield i * i
        i += 1


WORK = {'arithmetic': 100000, 'recurrence': 20000, 'squares': 100000}


def exercise(name, n, functions):
    value = functions[name](n)
    return sum(value) if name == 'squares' else value


def worker(mode):
    functions = {name: globals()[name] for name in WORK}
    expected = {name: exercise(name, n, functions) for name, n in WORK.items()}
    assert expected['arithmetic'] == 4999950000
    assert expected['squares'] == 333328333350000
    handles = []
    proof = {}
    if mode in ('generic', 'tagged'):
        from recompyler.ir.fork_entry import install_function, stats
        from recompyler.ir.numeric_ops import TaggedIntOps
        options = {'numeric_ops': TaggedIntOps()} if mode == 'tagged' else {}
        for name, fn in functions.items():
            probe = install_function(fn, count=True, **options)
            exercise(name, 20, functions)
            proof[name] = stats(probe)
            assert proof[name]['calls'] > 0
            probe.close()
            handles.append(install_function(fn, **options))
    elif mode == 'typed':
        import _testinternalcapi
        handles.append(_testinternalcapi.rp_native_install(squares, 'squares-reuse', None))
        functions = {'squares': squares}
    samples = {}
    for name in functions:
        n = WORK[name]
        for _ in range(12):
            assert exercise(name, n, functions) == expected[name]
        times = []
        for _ in range(5):
            begin = time.perf_counter_ns()
            actual = exercise(name, n, functions)
            times.append(time.perf_counter_ns() - begin)
            assert type(actual) is int and actual == expected[name]
        samples[name] = {'ns': min(times), 'samples_ns': times, 'result': actual}
    for handle in handles:
        handle.close()
    jit = getattr(sys, '_jit', None)
    return {'mode': mode, 'samples': samples, 'counted_proof': proof,
            'jit': bool(jit and jit.is_enabled()), 'executable': sys.executable}


def compare(stock, fork, pypy):
    root = Path(__file__).resolve().parents[2]
    if 'wave20' not in (root / 'TIMING.lock/owner.txt').read_text():
        raise RuntimeError('wave20 timing lock required')
    variants = [('stock_off', stock, 'plain', '0'), ('stock_on', stock, 'plain', '1'),
                ('fork_off', fork, 'plain', '0'), ('fork_on', fork, 'plain', '1'),
                ('generic', fork, 'generic', '0'), ('tagged', fork, 'tagged', '0'),
                ('typed', fork, 'typed', '0'), ('pypy', pypy, 'plain', '0')]
    pairs = []
    for index in range(3):
        row = {}
        for name, exe, mode, jit in variants[index:] + variants[:index]:
            env = dict(os.environ, PYTHON_JIT=jit,
                       PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))
            output = subprocess.check_output([exe, __file__, 'worker', mode], env=env,
                text=True, creationflags=0x08004000 if sys.platform == 'win32' else 0)
            row[name] = json.loads(output)
        for work in WORK:
            assert len({item['samples'][work]['result'] for item in row.values()
                        if work in item['samples']}) == 1
        pairs.append(row)
    medians = {name: {work: statistics.median(row[name]['samples'][work]['ns'] for row in pairs)
                    for work in pairs[0][name]['samples']} for name, *_ in variants}
    ratios = {base: {work: statistics.median(row['tagged']['samples'][work]['ns'] /
                    row[base]['samples'][work]['ns'] for row in pairs) for work in WORK}
              for base in ('stock_off', 'stock_on', 'generic', 'pypy')}
    return {'pairs': pairs, 'median_ns': medians, 'tagged_ratios': ratios,
            'source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'protocol': '3 rotated fresh-process rounds; 12 full-workload warmups; minimum of 5; counted probe separate; counters off; exact int outputs'}


if __name__ == '__main__':
    print(json.dumps(worker(sys.argv[2]) if sys.argv[1] == 'worker' else compare(*sys.argv[2:5]), indent=2))
